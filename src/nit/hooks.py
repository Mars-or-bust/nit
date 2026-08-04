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
    messages: list[Message]
    assistant_message: str
    context: str
    transcript: str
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
    for k in ("tool_name", "tool", "assistant_message", "context", "transcript", "user"):
        v = raw.get(k)
        if isinstance(v, str):
            out[k] = v
    ti = raw.get("tool_input")
    out["tool_input"] = ti if isinstance(ti, dict) else {}
    tr = raw.get("tool_result")
    if isinstance(tr, dict):
        out["tool_result"] = tr
    msgs = raw.get("messages")
    if isinstance(msgs, list):
        out["messages"] = [m for m in msgs if isinstance(m, dict)]
    return cast(HookPayload, out)

_RATIONALE_RE = re.compile(r"<nit-rationale>(.*?)</nit-rationale>", re.DOTALL)
_OVERRIDE_RE = re.compile(r"<nit-override>(.*?)</nit-override>", re.DOTALL)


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
    msgs = p.get("messages") or []
    for m in reversed(msgs):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        c = m.get("content")
        if isinstance(c, str):
            return c
        if isinstance(c, list):
            parts: list[str] = []
            for part in c:
                if isinstance(part, dict):
                    t = part.get("text", "")
                    if isinstance(t, str):
                        parts.append(t)
            return "\n".join(parts)
    return ""


def _current_prompt_id(repo_root: Path, payload: HookPayload) -> str:
    """Get or create the prompt_id for the active user turn.

    Kept simple: stored in .nit/.current_prompt. Overwritten by pre-hook when a
    fresh user message text is observed.
    """
    marker = nit_dir(repo_root) / ".current_prompt"
    user_text = ""
    for m in reversed(payload.get("messages") or []):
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
    file_path = tool_input.get("file_path") or ""
    rel = _rel(repo_root, file_path)
    if rel is None:
        return _allow()
    source = read_file(repo_root, rel) or b""

    br: Optional[tuple[int, int]] = None
    if tool == "Edit":
        old = tool_input.get("old_string") or ""
        br = _byte_range_for_edit(source, old)

    assistant = _last_assistant_text(payload)
    override = _extract(_OVERRIDE_RE, assistant)
    reverted_hits = find_active_reverted_on_range(repo_root, rel, br)
    if reverted_hits and not override:
        prior = "\n".join(f"  - {e.text[:200]}" for e in reverted_hits[:3])
        metrics.record(repo_root, "edit_blocked", file=rel, reverted_ids=[e.id for e in reverted_hits])
        return _block(
            f"nit: this range was previously reverted. Prior reasoning:\n{prior}\n\n"
            "If you still want to proceed, add <nit-override>your justification</nit-override> "
            "to your message and retry."
        )

    rationale = _extract(_RATIONALE_RE, assistant) or override
    if rationale is None:
        return _block(
            "nit: Edit/Write requires a rationale. Add <nit-rationale>1-3 sentences on WHY "
            "this change</nit-rationale> to your message and retry."
        )

    return _allow()


# ── post-tool-use ─────────────────────────────────────────────────────────────

def handle_post_tool_use(raw_payload: object) -> HookResponse:
    payload = _coerce_payload(raw_payload)
    tool = payload.get("tool_name") or payload.get("tool") or ""
    if tool not in ("Edit", "Write"):
        return _allow()
    tool_input = payload.get("tool_input") or {}
    result = payload.get("tool_result") or {}
    if isinstance(result, dict) and result.get("is_error"):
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
    rationale = _extract(_RATIONALE_RE, assistant) or "(no rationale captured)"
    override = _extract(_OVERRIDE_RE, assistant)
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

    decision = Entry(
        id=entry_id(),
        prompt_id=pid,
        kind="decision",
        file=rel,
        text=rationale,
        anchor=anchor,
        created_by=str(cast(dict[str, Any], payload).get("user", "harness")),
        created_at=now_iso(),
        normalized_hash=normalized_hash(slice_.decode("utf-8", errors="replace")),
    )
    append_entry(repo_root, decision)
    metrics.record(repo_root, "anchor_resolution", file=rel, anchor_type=anchor.type)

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
            text=(override or f"revert of {prior.id}: {prior.text[:200]}"),
            anchor=anchor,
            created_by=str(cast(dict[str, Any], payload).get("user", "harness")),
            created_at=now_iso(),
            rationale_source="user" if override else "harness",
            supersedes=[prior.id],
            normalized_hash=decision.normalized_hash,
        )
        append_entry(repo_root, rev)
        metrics.record(
            repo_root,
            "revert_detected_confirmed" if override else "revert_detected_dismissed",
            file=rel,
            prior_id=prior.id,
        )

    return _allow()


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
