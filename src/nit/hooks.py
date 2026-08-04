"""Claude Code hook handlers.

Two entry points, both stdin JSON -> stdout JSON:
  - pre_tool_use:  intercepts Read/Edit/Write. Blocks Edit/Write on reverted
                   ranges unless overridden; injects nit block on Read.
  - post_tool_use: on successful Edit/Write, writes a `decision` entry and
                   flags reverts via normalized-hash reintroduction.

Rationale is required on Edit/Write. The harness expects the assistant message
to include a `<nit-rationale>...</nit-rationale>` tag; if missing, the pre-hook
blocks with an actionable error. This is the enforcement point for spec §9.2.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal, Optional, TypedDict, cast

from . import metrics
from .anchor import make_anchor, normalized_hash, read_file
from .ids import entry_id, prompt_id as new_prompt_id
from .models import Anchor, Entry, Prompt, now_iso
from .paths import find_repo_root, nit_dir
from .revert import detect_reintroduction, find_active_reverted_on_range
from .store import append_entry, entries_for_file, save_prompt

log = logging.getLogger(__name__)


class ToolInput(TypedDict, total=False):
    file_path: str
    old_string: str
    new_string: str
    content: str


class Message(TypedDict, total=False):
    role: str
    content: Any


class HookPayload(TypedDict, total=False):
    tool_name: str
    tool: str
    tool_input: ToolInput
    tool_result: dict[str, Any]
    tool_response: dict[str, Any]
    messages: list[Message]
    assistant_message: str
    context: str
    transcript: str
    transcript_path: str
    user: str


class HookResponse(TypedDict, total=False):
    decision: Literal["allow", "block"]
    reason: str
    additional_context: str


def _coerce_payload(raw: object) -> HookPayload:
    """Best-effort coerce raw JSON to HookPayload shape. Never raises."""
    if not isinstance(raw, dict):
        log.warning("hook payload was not an object; got %s", type(raw).__name__)
        return {}
    out: dict[str, Any] = {}
    for k in ("tool_name", "tool", "assistant_message", "context", "transcript",
              "transcript_path", "user"):
        v = raw.get(k)
        if isinstance(v, str):
            out[k] = v
    ti = raw.get("tool_input")
    out["tool_input"] = ti if isinstance(ti, dict) else {}
    for rk in ("tool_result", "tool_response"):
        v = raw.get(rk)
        if isinstance(v, dict):
            out[rk] = v
    msgs = raw.get("messages")
    if isinstance(msgs, list):
        out["messages"] = [m for m in msgs if isinstance(m, dict)]
    return cast(HookPayload, out)


def _read_transcript(path: str) -> list[dict[str, Any]]:
    """Parse a Claude Code JSONL transcript. Returns [] on any error."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            rows: list[dict[str, Any]] = []
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
            return rows
    except OSError:
        return []


def _text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, dict) and isinstance(p.get("text"), str):
                parts.append(p["text"])
        return "\n".join(parts)
    return ""


def _assistant_before_last_user(rows: list[dict[str, Any]]) -> str:
    """Return the last assistant message text that appears *before* the most
    recent user message. This is the referent for terse user turns like
    "yes" / "build it" — the plan the user is responding to.
    """
    # find index of the most recent user message
    def _role_of(row: dict[str, Any]) -> Optional[str]:
        if row.get("role") in ("user", "assistant"):
            r = row.get("role")
            return r if isinstance(r, str) else None
        msg = row.get("message")
        if isinstance(msg, dict) and msg.get("role") in ("user", "assistant"):
            r = msg.get("role")
            return r if isinstance(r, str) else None
        t = row.get("type")
        if t in ("user", "assistant"):
            return t if isinstance(t, str) else None
        return None

    def _content_of(row: dict[str, Any]) -> Any:
        if "content" in row:
            return row.get("content")
        msg = row.get("message")
        if isinstance(msg, dict):
            return msg.get("content")
        return None

    last_user_idx = -1
    for i in range(len(rows) - 1, -1, -1):
        if _role_of(rows[i]) == "user":
            last_user_idx = i
            break
    if last_user_idx <= 0:
        return ""
    for j in range(last_user_idx - 1, -1, -1):
        if _role_of(rows[j]) == "assistant":
            text = _text_from_content(_content_of(rows[j]))
            if text:
                return text
    return ""


def _last_role_text_from_transcript(rows: list[dict[str, Any]], role: str) -> str:
    """Walk a Claude Code JSONL transcript in reverse; return latest text for `role`.

    Handles both {"role":..., "content":...} and
    {"type":"user"|"assistant", "message":{"role":..., "content":...}} shapes.
    """
    for row in reversed(rows):
        content: Any = None
        if row.get("role") == role:
            content = row.get("content")
        else:
            msg = row.get("message")
            if isinstance(msg, dict):
                if msg.get("role") == role or row.get("type") == role:
                    content = msg.get("content")
        if content is not None:
            text = _text_from_content(content)
            if text:
                return text
    return ""

_RATIONALE_RE = re.compile(r"<nit-rationale>(.*?)</nit-rationale>", re.DOTALL)

_MIN_RATIONALE_CHARS = 20
_VAGUE_STARTERS = (
    "update", "updates", "fix", "fixes", "change", "changes", "modify",
    "modifies", "edit", "edits", "refactor", "cleanup", "clean up", "tweak",
    "small change", "quick fix", "wip", "todo",
)


def _grade_rationale(rationale_source: str, rationale: str) -> tuple[str, str]:
    """Classify rationale quality. Returns (grade, note).

    grade in {"ok", "missing", "vague"}. Heuristic-only — biased to nag on
    the obvious cases (blank, one-word, generic verb).
    """
    if rationale_source != "user":
        return "missing", "no <nit-rationale> tag in the assistant message"
    r = rationale.strip()
    if len(r) < _MIN_RATIONALE_CHARS:
        return "vague", f"rationale is {len(r)} chars — say WHY, not just WHAT"
    lower = r.lower().rstrip(".!:; ")
    for pat in _VAGUE_STARTERS:
        if lower == pat or lower.startswith(pat + " "):
            return "vague", f"starts with '{pat}' — name the caller, spec, or bug that drove this"
    return "ok", ""


def _identifier_for_edit(anchor: Anchor, source: bytes) -> str:
    """Short human-readable pointer for a just-recorded entry."""
    if anchor.node_path:
        return anchor.node_path
    if anchor.byte_range:
        line = source[: anchor.byte_range[0]].count(b"\n") + 1
        return f"L{line}"
    return "file"


def _rel(repo_root: Path, path: str) -> Optional[str]:
    try:
        return str(Path(path).resolve().relative_to(repo_root.resolve()))
    except ValueError:
        return None


def _byte_range_for_edit(source: bytes, old_string: str) -> Optional[tuple[int, int]]:
    if not old_string:
        return None
    b = old_string.encode("utf-8")
    i = source.find(b)
    if i < 0 or source.find(b, i + 1) >= 0:
        return None  # not unique / not present
    return (i, i + len(b))


def _extract(tag_re: re.Pattern[str], text: str) -> Optional[str]:
    m = tag_re.search(text or "")
    if not m:
        return None
    return m.group(1).strip() or None


def _last_assistant_text(payload: HookPayload) -> str:
    p = cast(dict[str, Any], payload)
    for key in ("assistant_message", "context", "transcript"):
        v = p.get(key)
        if isinstance(v, str):
            return v
    tp = p.get("transcript_path")
    if isinstance(tp, str) and tp:
        text = _last_role_text_from_transcript(_read_transcript(tp), "assistant")
        if text:
            return text
    for m in reversed(p.get("messages") or []):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        text = _text_from_content(m.get("content"))
        if text:
            return text
    return ""


def _current_prompt_id(repo_root: Path, payload: HookPayload) -> str:
    """Get or create the prompt_id for the active user turn.

    Kept simple: stored in .nit/.current_prompt. Overwritten by pre-hook when a
    fresh user message text is observed.
    """
    marker = nit_dir(repo_root) / ".current_prompt"
    p = cast(dict[str, Any], payload)
    user_text = ""
    prior_assistant = ""
    tp = p.get("transcript_path")
    if isinstance(tp, str) and tp:
        rows = _read_transcript(tp)
        user_text = _last_role_text_from_transcript(rows, "user")
        # capture the assistant message immediately preceding this user turn —
        # gives short user turns like "yes"/"build it" a resolvable referent
        prior_assistant = _assistant_before_last_user(rows)
    if not user_text:
        for m in reversed(p.get("messages") or []):
            if isinstance(m, dict) and m.get("role") == "user":
                c = m.get("content")
                user_text = c if isinstance(c, str) else json.dumps(c)
                break

    existing_id = None
    existing_text = ""
    if marker.exists():
        try:
            data = json.loads(marker.read_text())
            existing_id = data.get("id")
            existing_text = data.get("text", "")
        except json.JSONDecodeError:
            pass

    if isinstance(existing_id, str) and (not user_text or user_text == existing_text):
        return existing_id

    pid = new_prompt_id()
    save_prompt(
        repo_root,
        Prompt(
            id=pid,
            text=user_text or "(unknown user turn)",
            created_by=str(cast(dict[str, Any], payload).get("user", "unknown")),
            created_at=now_iso(),
            context=prior_assistant or None,
        ),
    )
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"id": pid, "text": user_text}))
    return pid


def _allow() -> HookResponse:
    return {"decision": "allow"}


def _block(reason: str) -> HookResponse:
    return {"decision": "block", "reason": reason}


def _context(text: str) -> HookResponse:
    return {"decision": "allow", "additional_context": text}


# ── pre-tool-use ──────────────────────────────────────────────────────────────

def handle_pre_tool_use(raw_payload: object) -> HookResponse:
    payload = _coerce_payload(raw_payload)
    tool = payload.get("tool_name") or payload.get("tool") or ""
    tool_input = payload.get("tool_input") or {}
    try:
        repo_root = find_repo_root()
    except Exception:
        return _allow()

    if tool == "Read":
        return _pre_read(repo_root, tool_input)
    if tool in ("Edit", "Write"):
        return _pre_edit(repo_root, tool_input, payload, tool)
    return _allow()


def _pre_read(repo_root: Path, tool_input: ToolInput) -> HookResponse:
    file_path = tool_input.get("file_path") or ""
    rel = _rel(repo_root, file_path)
    if rel is None:
        return _allow()
    source = read_file(repo_root, rel)
    if source is None:
        return _allow()
    entries = entries_for_file(repo_root, rel)
    if not entries:
        return _allow()
    from .inject import build_block
    block = build_block(repo_root, rel, source)
    if not block:
        return _allow()
    metrics.record(repo_root, "file_read_with_nits", file=rel, entries=len(entries), chars=len(block))
    return _context(block)


def _pre_edit(repo_root: Path, tool_input: ToolInput, payload: HookPayload, tool: str) -> HookResponse:
    """Block only if the target range is under an active (not-superseded) revert.

    Rationale capture is handled entirely by post_tool_use; pre_tool_use no
    longer inspects assistant text, because Claude Code fires PreToolUse before
    the assistant response is persisted to the transcript.
    """
    file_path = tool_input.get("file_path") or ""
    rel = _rel(repo_root, file_path)
    if rel is None:
        return _allow()
    source = read_file(repo_root, rel) or b""

    br: Optional[tuple[int, int]] = None
    if tool == "Edit":
        old = tool_input.get("old_string") or ""
        br = _byte_range_for_edit(source, old)

    reverted_hits = find_active_reverted_on_range(repo_root, rel, br)
    if reverted_hits:
        prior = "\n".join(f"  - {e.id}: {e.text[:200]}" for e in reverted_hits[:3])
        ids = [e.id for e in reverted_hits]
        metrics.record(repo_root, "edit_blocked", file=rel, reverted_ids=ids)
        return _block(
            f"nit: this range was previously reverted. Prior reasoning:\n{prior}\n\n"
            "To proceed, call the MCP tool `nit.override` with:\n"
            f"  file={rel!r}\n"
            f"  prior_entry_ids={ids}\n"
            "  justification=<why this time it is correct>\n"
            "Then retry the edit."
        )
    return _allow()


# ── post-tool-use ─────────────────────────────────────────────────────────────

def handle_post_tool_use(raw_payload: object) -> HookResponse:
    payload = _coerce_payload(raw_payload)
    tool = payload.get("tool_name") or payload.get("tool") or ""
    if tool not in ("Edit", "Write"):
        return _allow()
    tool_input = payload.get("tool_input") or {}
    for rk in ("tool_response", "tool_result"):
        r = cast(dict[str, Any], payload).get(rk) or {}
        if isinstance(r, dict) and r.get("is_error"):
            return _allow()

    try:
        repo_root = find_repo_root()
    except Exception:
        return _allow()

    file_path = tool_input.get("file_path") or ""
    rel = _rel(repo_root, file_path)
    if rel is None:
        return _allow()

    source = read_file(repo_root, rel)
    if source is None:
        return _allow()

    assistant = _last_assistant_text(payload)
    parsed = _extract(_RATIONALE_RE, assistant)
    rationale = parsed or "(no rationale captured)"
    rationale_source = "user" if parsed else "missing"
    pid = _current_prompt_id(repo_root, payload)

    if tool == "Edit":
        new_string = tool_input.get("new_string") or ""
        br = _byte_range_for_edit(source, new_string)
    else:  # Write — whole-file replacement
        br = (0, len(source))

    if br is not None:
        anchor = make_anchor(rel, source, br)
        slice_ = source[br[0]:br[1]]
    else:
        anchor = Anchor(type="file")
        slice_ = source

    user_id = str(cast(dict[str, Any], payload).get("user", "harness"))
    decision = Entry(
        id=entry_id(),
        prompt_id=pid,
        kind="decision",
        file=rel,
        text=rationale,
        anchor=anchor,
        created_by=user_id,
        created_at=now_iso(),
        rationale_source=rationale_source,
        normalized_hash=normalized_hash(slice_.decode("utf-8", errors="replace")),
    )
    append_entry(repo_root, decision)
    metrics.record(
        repo_root, "anchor_resolution", file=rel,
        anchor_type=anchor.type, rationale_source=rationale_source,
    )

    # revert detection: was any prior-superseded content reintroduced?
    if tool == "Edit":
        added = [tool_input.get("new_string") or ""]
    else:
        added = [source.decode("utf-8", errors="replace")]
    reintros = detect_reintroduction(repo_root, rel, added)
    for prior in reintros:
        rev = Entry(
            id=entry_id(),
            prompt_id=pid,
            kind="reverted",
            file=rel,
            text=f"revert of {prior.id}: {prior.text[:200]}",
            anchor=anchor,
            created_by=user_id,
            created_at=now_iso(),
            rationale_source="harness",
            supersedes=[prior.id],
            normalized_hash=decision.normalized_hash,
        )
        append_entry(repo_root, rev)
        metrics.record(repo_root, "revert_detected", file=rel, prior_id=prior.id)

    grade, note = _grade_rationale(rationale_source, rationale)
    metrics.record(repo_root, "rationale_grade", file=rel, grade=grade, entry_id=decision.id)
    ident = _identifier_for_edit(anchor, source)
    if grade == "ok":
        ctx = f"[nit] ✓ recorded {decision.id} @ {rel}:{ident}"
    else:
        ctx = (
            f"[nit] ⚠ recorded {decision.id} @ {rel}:{ident} — {note}.\n"
            f"To backfill, call MCP `nit.backfill_rationale(entry_id={decision.id!r}, "
            f"rationale=<1-3 sentences on WHY this edit>)` in your next reply, "
            f"or include <nit-rationale>...</nit-rationale> in your next Edit message."
        )
    return _context(ctx)


# ── CLI entry ─────────────────────────────────────────────────────────────────

def cli_entry(kind: str) -> None:
    """Read stdin JSON, dispatch, write result JSON to stdout, exit 0."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        payload = {}
    if kind == "pre":
        out = handle_pre_tool_use(payload)
    elif kind == "post":
        out = handle_post_tool_use(payload)
    else:
        out = _allow()
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
