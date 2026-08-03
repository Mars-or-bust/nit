"""Status derivation. Pure function over a set of entries and a target range."""
from __future__ import annotations

from typing import Iterable

from .models import Entry


def _conflicts(a: Entry, b: Entry) -> bool:
    """Two entries conflict if their anchors overlap in the same file, or share a symbol."""
    if not a.anchor or not b.anchor:
        return False
    if a.anchor.file != b.anchor.file:
        return False
    if a.anchor.symbol and b.anchor.symbol and a.anchor.symbol == b.anchor.symbol:
        return True
    as_, ae = a.anchor.range["start"], a.anchor.range["end"]
    bs, be = b.anchor.range["start"], b.anchor.range["end"]
    return not (ae < bs or as_ > be)


def _tier(e: Entry) -> int:
    """Precedence tier: higher wins. Human top-level > confirmed agent > agent."""
    if e.created_by.kind == "human" and e.parent_id is None:
        return 3
    if e.confirmed_by is not None:
        return 2
    if e.created_by.kind == "human":
        return 2  # non-top-level human treated same tier as confirmed agent
    return 1


def derive_status(
    target_start: int,
    target_end: int,
    file: str,
    entries: Iterable[Entry],
    lookback_window: int = 10,
) -> list[dict]:
    """Return list of {entry, status} dicts for entries overlapping target range.

    Status is one of: 'canonical' | 'superseded' | 'reverted'.
    Entries returned in chronological order.
    """
    # collect overlapping entries in the same file
    covering: list[Entry] = []
    for e in entries:
        if not e.anchor or e.anchor.file != file:
            continue
        s, ee = e.anchor.range["start"], e.anchor.range["end"]
        if ee < target_start or s > target_end:
            continue
        covering.append(e)

    covering.sort(key=lambda e: e.created_at)
    windowed = covering[-lookback_window:]

    # First pass: apply status_hint overrides
    statuses: dict[str, str] = {}
    for e in windowed:
        if e.status_hint in {"canonical", "superseded", "reverted"}:
            statuses[e.id] = e.status_hint

    # Explicit supersedes/reverts (from any windowed entry, applied to targets in window)
    id_set = {e.id for e in windowed}
    for e in windowed:
        for sid in e.supersedes:
            if sid in id_set and sid not in statuses:
                statuses[sid] = "superseded"
        for rid in e.reverts:
            if rid in id_set and rid not in statuses:
                statuses[rid] = "reverted"

    # Orphaned entries: within window and orphaned → treat as reverted-candidate
    for e in windowed:
        if e.id in statuses:
            continue
        if e.orphaned:
            # if a later entry conflicts and is not itself a restoration, mark reverted
            later = [x for x in windowed if x.created_at > e.created_at and _conflicts(e, x)]
            if later:
                statuses[e.id] = "reverted"

    # Implicit supersession: for each pair (earlier, later) that conflict and
    # neither has an explicit relationship recorded, later implicitly supersedes earlier.
    # But precedence rules constrain: an unconfirmed agent cannot supersede a
    # confirmed/human entry unless it itself is confirmed/human.
    for i, later in enumerate(windowed):
        for earlier in windowed[:i]:
            if earlier.id in statuses and statuses[earlier.id] == "reverted":
                continue
            if not _conflicts(earlier, later):
                continue
            if earlier.id in statuses:
                continue
            if _tier(later) < _tier(earlier):
                # unconfirmed agent can't silently supersede a higher-tier entry
                continue
            statuses[earlier.id] = "superseded"

    # Remaining unmarked entries are canonical
    out: list[dict] = []
    for e in windowed:
        out.append({"entry": e, "status": statuses.get(e.id, "canonical")})
    return out
