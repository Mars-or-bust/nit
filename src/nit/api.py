"""Core API used by both the CLI and the MCP server.

All write operations validate invariants (verbatim human entries, session
existence, same-session parenting, confirmation rules) and hard-reject
violations by raising ApiError.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from . import anchor as anchor_mod
from . import index as index_mod
from . import store
from .config import load_config
from .ids import entry_id, session_id
from .models import Actor, Anchor, Confirmation, Entry, Session, now_iso
from .paths import find_repo_root
from .status import derive_status


class ApiError(Exception):
    pass


# ---------- helpers ----------


def _parse_actor(d: dict[str, Any] | Actor) -> Actor:
    if isinstance(d, Actor):
        return d
    if not isinstance(d, dict) or "kind" not in d or "id" not in d:
        raise ApiError("created_by must be {kind, id}")
    if d["kind"] not in {"human", "agent"}:
        raise ApiError("created_by.kind must be 'human' or 'agent'")
    if not isinstance(d["id"], str) or not d["id"]:
        raise ApiError("created_by.id must be a non-empty string")
    return Actor(kind=d["kind"], id=d["id"])


def _require_verbatim(text: str, corpus: str) -> None:
    if text not in corpus:
        raise ApiError(
            "Verbatim requirement: text must be an exact substring of the session utterance corpus"
        )


# ---------- sessions ----------


def session_start(
    repo_root: Path,
    raw_utterance: str,
    created_by: dict[str, Any] | Actor,
) -> Session:
    actor = _parse_actor(created_by)
    if not isinstance(raw_utterance, str) or not raw_utterance:
        raise ApiError("raw_utterance must be a non-empty string")
    sess = Session(
        id=session_id(),
        created_at=now_iso(),
        created_by=actor,
        raw_utterance=raw_utterance,
    )
    with store.repo_lock(repo_root):
        store.save_session(repo_root, sess)
    return sess


def session_append(
    repo_root: Path,
    sid: str,
    utterance: str,
    created_by: dict[str, Any] | Actor,
) -> Session:
    _parse_actor(created_by)  # validate shape
    if not isinstance(utterance, str) or not utterance:
        raise ApiError("utterance must be a non-empty string")
    with store.repo_lock(repo_root):
        sess = store.load_session(repo_root, sid)
        if sess is None:
            raise ApiError(f"unknown session_id: {sid}")
        sess.appended_utterances.append(utterance)
        store.save_session(repo_root, sess)
    return sess


# ---------- records ----------


def record(
    repo_root: Path,
    session_id_: str,
    text: str,
    text_source: str,
    created_by: dict[str, Any] | Actor,
    anchor: Optional[dict[str, Any]] = None,
    parent_id: Optional[str] = None,
    supersedes: Optional[list[str]] = None,
    reverts: Optional[list[str]] = None,
) -> Entry:
    actor = _parse_actor(created_by)
    if text_source not in {"verbatim", "authored"}:
        raise ApiError("text_source must be 'verbatim' or 'authored'")
    if not isinstance(text, str) or not text:
        raise ApiError("text must be non-empty")

    with store.repo_lock(repo_root):
        sess = store.load_session(repo_root, session_id_)
        if sess is None:
            raise ApiError(f"unknown session_id: {session_id_}")

        if actor.kind == "human":
            if text_source != "verbatim":
                raise ApiError("human entries require text_source='verbatim'")
            _require_verbatim(text, sess.corpus())
        else:  # agent
            if text_source == "verbatim":
                # agents may also quote verbatim — validate if so
                _require_verbatim(text, sess.corpus())

        if parent_id is not None:
            # same-session parenting only in v1
            parent = _find_entry_local(repo_root, parent_id)
            if parent is None:
                raise ApiError(f"unknown parent_id: {parent_id}")
            if parent.session_id != session_id_:
                raise ApiError("cross-session parenting not allowed in v1")

        anchor_obj: Optional[Anchor] = None
        if anchor is not None:
            anchor_obj = _build_anchor_from_dict(repo_root, anchor)

        e = Entry(
            id=entry_id(),
            session_id=session_id_,
            parent_id=parent_id,
            created_at=now_iso(),
            created_by=actor,
            text=text,
            text_source=text_source,
            anchor=anchor_obj,
            supersedes=supersedes or [],
            reverts=reverts or [],
        )
        # validate supersedes/reverts targets exist
        for sid in e.supersedes + e.reverts:
            if _find_entry_local(repo_root, sid) is None:
                raise ApiError(f"unknown entry referenced in supersedes/reverts: {sid}")

        store.append_entry(repo_root, e)
        conn = index_mod.connect(repo_root)
        try:
            index_mod.upsert_entry(conn, e)
            conn.commit()
        finally:
            conn.close()
    return e


def _build_anchor_from_dict(repo_root: Path, d: dict[str, Any]) -> Anchor:
    if "file" not in d or "range" not in d:
        raise ApiError("anchor requires file and range")
    file_rel = d["file"]
    r = d["range"]
    if not isinstance(r, dict) or "start" not in r or "end" not in r:
        raise ApiError("anchor.range requires start and end")
    start, end = int(r["start"]), int(r["end"])
    if start < 1 or end < start:
        raise ApiError("anchor.range must satisfy 1 <= start <= end")
    file_text = anchor_mod.read_file_text(repo_root, file_rel)
    if file_text is None:
        raise ApiError(f"anchor file not readable: {file_rel}")
    return anchor_mod.make_anchor(
        file_rel=file_rel,
        file_text=file_text,
        start=start,
        end=end,
        symbol=d.get("symbol"),
    )


def _find_entry_local(repo_root: Path, eid: str) -> Optional[Entry]:
    """Slow-path lookup by id. Uses index if present, falls back to sidecar scan."""
    try:
        conn = index_mod.connect(repo_root)
        row = index_mod.get_entry(conn, eid)
        conn.close()
        if row is not None:
            # Reload the true entry from sidecar to keep field parity
            file_rel = row["file"]
            if file_rel:
                for e in store.iter_entries_for_file(repo_root, file_rel):
                    if e.id == eid:
                        return e
            # unanchored bucket
            un_dir = repo_root / ".nit" / "unanchored"
            if un_dir.exists():
                for p in un_dir.glob("*.jsonl"):
                    for e in store.read_sidecar(p):
                        if e.id == eid:
                            return e
    except Exception:
        pass
    # last-resort full scan
    for sc in store.iter_all_sidecars(repo_root):
        for e in store.read_sidecar(sc):
            if e.id == eid:
                return e
    return None


# ---------- confirm ----------


def confirm(
    repo_root: Path, entry_id_: str, session_id_: str, utterance_span: str
) -> Entry:
    if not isinstance(utterance_span, str) or not utterance_span:
        raise ApiError("utterance_span required")
    with store.repo_lock(repo_root):
        e = _find_entry_local(repo_root, entry_id_)
        if e is None:
            raise ApiError(f"unknown entry_id: {entry_id_}")
        if e.created_by.kind != "agent":
            raise ApiError("confirm target must be an agent-authored entry")
        if e.confirmed_by is not None:
            raise ApiError("entry is already confirmed (set-once)")
        if session_id_ != e.session_id:
            raise ApiError("v1: confirmation must be same-session")
        sess = store.load_session(repo_root, session_id_)
        if sess is None:
            raise ApiError(f"unknown session_id: {session_id_}")
        _require_verbatim(utterance_span, sess.corpus())

        # write confirmation in-place by rewriting the sidecar
        # (this is a supported hook-adjacent mutation: confirmations are set-once)
        e.confirmed_by = Confirmation(
            user_id=sess.created_by.id,
            session_id=session_id_,
            utterance_span=utterance_span,
            at=now_iso(),
        )
        _rewrite_entry(repo_root, e)
    return e


def _rewrite_entry(repo_root: Path, updated: Entry) -> None:
    """Rewrite a single entry in place within its sidecar."""
    from .paths import sidecar_path

    if updated.anchor is None:
        target = repo_root / ".nit" / "unanchored" / f"{updated.session_id}.jsonl"
    else:
        target = sidecar_path(repo_root, updated.anchor.file)
    entries = store.read_sidecar(target)
    for i, e in enumerate(entries):
        if e.id == updated.id:
            entries[i] = updated
            break
    store.rewrite_sidecar(target, entries)
    conn = index_mod.connect(repo_root)
    try:
        index_mod.upsert_entry(conn, updated)
        conn.commit()
    finally:
        conn.close()


# ---------- read: explain / find / list ----------


def explain(
    repo_root: Path,
    file: str,
    line_start: int,
    line_end: Optional[int] = None,
    mode: str = "current",
) -> dict:
    if line_end is None:
        line_end = line_start
    if line_end < line_start:
        raise ApiError("line_end must be >= line_start")
    cfg = load_config(repo_root)
    lookback = int(cfg.get("lookback_window", 10))

    file_text = anchor_mod.read_file_text(repo_root, file)
    entries = store.iter_entries_for_file(repo_root, file)

    # resolve anchors on read
    resolved: list[dict] = []
    for e in entries:
        if e.anchor is None:
            continue
        res = anchor_mod.resolve_anchor(e.anchor, file_text)
        resolved.append({"entry": e, "resolve": res})

    if mode == "full":
        chain = [
            {"entry": _entry_view(r["entry"]), "resolve": r["resolve"]}
            for r in resolved
        ]
        return {"file": file, "range": {"start": line_start, "end": line_end}, "chain": chain}

    # current mode: derive status against target range
    all_entries = [r["entry"] for r in resolved]
    windowed = derive_status(line_start, line_end, file, all_entries, lookback_window=lookback)
    chain: list[dict] = []
    for w in windowed:
        e = w["entry"]
        res = next((r["resolve"] for r in resolved if r["entry"].id == e.id), None)
        chain.append(
            {
                "entry": _entry_view(e),
                "status": w["status"],
                "resolve": res,
                "parents": _walk_parents(repo_root, e),
            }
        )
    return {"file": file, "range": {"start": line_start, "end": line_end}, "chain": chain}


def _walk_parents(repo_root: Path, e: Entry, depth: int = 5) -> list[dict]:
    out: list[dict] = []
    cur = e
    for _ in range(depth):
        if not cur.parent_id:
            break
        parent = _find_entry_local(repo_root, cur.parent_id)
        if parent is None:
            out.append({"id": cur.parent_id, "dangling": True})
            break
        out.append(_entry_view(parent))
        cur = parent
    return out


def _entry_view(e: Entry) -> dict:
    d = e.to_dict()
    return d


def find(
    repo_root: Path,
    query: str,
    author_kind: Optional[str] = None,
    file: Optional[str] = None,
    orphaned: Optional[bool] = None,
    limit: int = 100,
) -> list[dict]:
    conn = index_mod.connect(repo_root)
    try:
        rows = index_mod.query_find(
            conn, query, author_kind=author_kind, file=file, orphaned=orphaned, limit=limit
        )
    finally:
        conn.close()
    results: list[dict] = []
    for r in rows:
        e = _find_entry_local(repo_root, r["id"])
        if e is not None:
            results.append(_entry_view(e))
    return results


def list_file(repo_root: Path, file: str) -> list[dict]:
    return [_entry_view(e) for e in store.iter_entries_for_file(repo_root, file)]
