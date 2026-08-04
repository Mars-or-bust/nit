"""Read-side injection block. Cap: 500 tokens (~2000 chars). Spec §9.3."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from .anchor import resolve
from .models import Entry
from .store import entries_for_file, read_sidecar
from .paths import sidecar_path

MAX_CHARS = 2000        # ~500 tokens
TEXT_TRUNC = 200
OVERLAP_PAD = 20 * 80   # ±20 lines * ~80 char/line, in bytes; heuristic


def _kind_rank(kind: str) -> int:
    return {"reverted": 0, "decision": 1, "requirement": 2}.get(kind, 3)


def _overlaps(anchor_range: Optional[tuple[int, int]], view: Optional[tuple[int, int]]) -> bool:
    if view is None:
        return True
    if anchor_range is None:
        return True  # orphaned entries always considered — user asked for the file
    a0, a1 = anchor_range
    v0, v1 = view
    return not (a1 + OVERLAP_PAD < v0 or a0 - OVERLAP_PAD > v1)


def build_block(
    repo_root: Path,
    file_rel: str,
    source: Optional[bytes],
    view_bytes: Optional[tuple[int, int]] = None,
) -> str:
    entries = entries_for_file(repo_root, file_rel)
    if not entries:
        return ""

    scored: list[tuple[int, str, Entry, dict[str, Any]]] = []
    for e in entries:
        r = resolve(e.anchor, source)
        # skip orphaned entries only if the file itself resolved (not None)
        # — this lets orphaned entries still surface as file-scoped notes.
        if r["status"] != "orphaned" and not _overlaps(r["byte_range"], view_bytes):
            continue
        scored.append((_kind_rank(e.kind), e.created_at, e, r))

    if not scored:
        return ""

    # rank: reverted first, then most recent within kind (desc created_at)
    scored.sort(key=lambda t: (t[0], _neg(t[1])))

    lines = [f"[nit] provenance for {file_rel}:"]
    used = len(lines[0])
    shown = 0
    for _rank, _at, e, r in scored:
        text = e.text.replace("\n", " ").strip()
        if len(text) > TEXT_TRUNC:
            text = text[: TEXT_TRUNC - 1] + "…"
        marker = f"[{e.kind}]"
        loc = ""
        if r["status"] == "orphaned":
            loc = " (orphaned)"
        elif r["byte_range"] is not None and source is not None:
            line_no = source[: r["byte_range"][0]].count(b"\n") + 1
            loc = f" @L{line_no}"
        line = f"  {marker}{loc} {text}"
        if used + len(line) + 1 > MAX_CHARS:
            remaining = len(scored) - shown
            lines.append(f"  … {remaining} more — run 'nit show {file_rel}' to see all")
            break
        lines.append(line)
        used += len(line) + 1
        shown += 1
    return "\n".join(lines) + "\n"


def _neg(iso: str) -> str:
    # invert lexicographic order for a desc sort by created_at strings
    return "".join(chr(255 - ord(c)) if ord(c) < 255 else c for c in iso)


__all__ = ["build_block", "MAX_CHARS", "TEXT_TRUNC"]
