"""Same-file revert detection via normalized-hash reintroduction.

Fires only when a `decision` entry's normalized_hash was previously superseded
(removed by a later decision) and the current edit reintroduces bytes with the
same normalized_hash. Biased toward false negatives per spec §9.1.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .anchor import normalized_hash
from .models import Entry
from .store import entries_for_file


def _removed_entries(entries: list[Entry]) -> list[Entry]:
    """Entries that were superseded by a later decision (i.e., their content was removed)."""
    removed_ids: set[str] = set()
    for e in entries:
        if e.kind == "decision":
            removed_ids.update(e.supersedes)
    return [e for e in entries if e.id in removed_ids]


def detect_reintroduction(
    repo_root: Path,
    file_rel: str,
    added_blocks: list[str],
) -> list[Entry]:
    """Return removed entries whose normalized_hash matches any added block."""
    entries = entries_for_file(repo_root, file_rel)
    removed = _removed_entries(entries)
    if not removed:
        return []
    added_hashes = {normalized_hash(b) for b in added_blocks if b.strip()}
    hits: list[Entry] = []
    for e in removed:
        if e.normalized_hash and e.normalized_hash in added_hashes:
            hits.append(e)
    return hits


def find_active_reverted_on_range(
    repo_root: Path,
    file_rel: str,
    byte_range: Optional[tuple[int, int]],
) -> list[Entry]:
    """Return `reverted` entries whose anchor overlaps the given byte_range
    AND which have not been superseded by a later decision entry.

    Used pre-edit to block. If byte_range is None, matches nothing (edits
    with unknown targets aren't blocked). An override via the MCP
    `nit.override` tool writes a decision whose `supersedes` includes the
    revert id, which removes it from this set."""
    if byte_range is None:
        return []
    entries = entries_for_file(repo_root, file_rel)
    superseded: set[str] = set()
    for e in entries:
        if e.kind == "decision":
            superseded.update(e.supersedes)
    out: list[Entry] = []
    for e in entries:
        if e.kind != "reverted" or e.id in superseded:
            continue
        br = e.anchor.byte_range
        if br and not (br[1] < byte_range[0] or br[0] > byte_range[1]):
            out.append(e)
    return out
