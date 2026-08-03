"""Anchor resolution: content hash + range with drift recovery.

Symbol-aware anchoring is deferred (spec allows graceful degradation).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

from .models import Anchor


def hash_snippet(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def snippet_for_range(file_text: str, start: int, end: int) -> str:
    """Return lines [start..end] (1-indexed, inclusive)."""
    lines = file_text.splitlines()
    s = max(1, start) - 1
    e = min(len(lines), end)
    return "\n".join(lines[s:e])


def make_anchor(
    file_rel: str,
    file_text: str,
    start: int,
    end: int,
    symbol: Optional[str] = None,
    commit_snapshot: Optional[str] = None,
) -> Anchor:
    snippet = snippet_for_range(file_text, start, end)
    return Anchor(
        file=file_rel,
        symbol=symbol,
        range={"start": start, "end": end},
        content_hash=hash_snippet(snippet),
        commit_snapshot=commit_snapshot,
    )


def resolve_anchor(anchor: Anchor, file_text: Optional[str]) -> dict:
    """Return {'status': 'ok'|'drifted'|'orphaned', 'range': {...}, 'snippet': str|None}.

    - 'ok'       : content_hash matches at recorded range.
    - 'drifted'  : content_hash matches at a different range (moved within file).
    - 'orphaned' : file missing or snippet no longer present.
    """
    if file_text is None:
        return {"status": "orphaned", "range": anchor.range, "snippet": None}

    start = anchor.range.get("start", 1)
    end = anchor.range.get("end", start)
    current = snippet_for_range(file_text, start, end)
    if hash_snippet(current) == anchor.content_hash:
        return {"status": "ok", "range": anchor.range, "snippet": current}

    # try fuzzy: find snippet by hash elsewhere in the file
    lines = file_text.splitlines()
    span = end - start + 1
    if 0 < span <= len(lines):
        for i in range(len(lines) - span + 1):
            candidate = "\n".join(lines[i : i + span])
            if hash_snippet(candidate) == anchor.content_hash:
                return {
                    "status": "drifted",
                    "range": {"start": i + 1, "end": i + span},
                    "snippet": candidate,
                }
    return {"status": "orphaned", "range": anchor.range, "snippet": None}


def read_file_text(root: Path, rel: str) -> Optional[str]:
    p = root / rel
    if not p.exists() or not p.is_file():
        return None
    try:
        return p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None
