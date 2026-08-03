"""Post-commit hook: re-resolve anchors, stamp commit metadata, handle rename/delete."""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import anchor as anchor_mod
from . import index as index_mod
from . import store
from .paths import find_repo_root, nit_dir, sidecar_path


def _git(repo_root: Path, *args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=str(repo_root), stderr=subprocess.DEVNULL
        ).decode("utf-8", errors="replace")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""


def current_head(repo_root: Path) -> str:
    return _git(repo_root, "rev-parse", "HEAD").strip()


def changed_files_last_commit(repo_root: Path) -> list[tuple[str, str, str | None]]:
    """Return [(status, path, old_path_if_rename)] for the last commit.

    status is one of: A/M/D/R/C/T. old_path is set for renames/copies.
    """
    out = _git(repo_root, "show", "--name-status", "--pretty=format:", "-M", "HEAD")
    changes: list[tuple[str, str, str | None]] = []
    for line in out.splitlines():
        line = line.rstrip("\n")
        if not line.strip():
            continue
        parts = line.split("\t")
        code = parts[0]
        if code.startswith(("R", "C")) and len(parts) >= 3:
            changes.append((code[0], parts[2], parts[1]))
        elif len(parts) >= 2:
            changes.append((code[0], parts[1], None))
    return changes


def run_post_commit(repo_root: Path | None = None) -> dict:
    """Run post-commit maintenance. Safe to call multiple times."""
    if repo_root is None:
        repo_root = find_repo_root()
    head = current_head(repo_root)
    if not head:
        # not a git repo or no commits yet — still rebuild the index
        n = index_mod.rebuild(repo_root)
        return {"head": None, "processed": 0, "reindexed": n}

    changes = changed_files_last_commit(repo_root)
    processed = 0

    for code, path, old_path in changes:
        # Rename: move sidecar and rewrite file field
        if code == "R" and old_path is not None:
            _handle_rename(repo_root, old_path, path, head)
            processed += 1
            continue
        # Delete: orphan every entry in the sidecar
        if code == "D":
            _handle_delete(repo_root, path)
            processed += 1
            continue
        # Add/Modify: re-resolve anchors and stamp
        _handle_modify(repo_root, path, head)
        processed += 1

    # stamp any entries created since the last commit that lack introduced_at_commit
    _stamp_new_entries(repo_root, head)

    n = index_mod.rebuild(repo_root)
    return {"head": head, "processed": processed, "reindexed": n}


def _handle_rename(repo_root: Path, old: str, new: str, head: str) -> None:
    old_sc = sidecar_path(repo_root, old)
    new_sc = sidecar_path(repo_root, new)
    if not old_sc.exists():
        return
    new_sc.parent.mkdir(parents=True, exist_ok=True)
    entries = store.read_sidecar(old_sc)
    for e in entries:
        if e.anchor:
            e.anchor.file = new
    store.rewrite_sidecar(new_sc, entries)
    old_sc.unlink()
    _handle_modify(repo_root, new, head)


def _handle_delete(repo_root: Path, path: str) -> None:
    sc = sidecar_path(repo_root, path)
    entries = store.read_sidecar(sc)
    changed = False
    for e in entries:
        if e.anchor and not e.orphaned:
            e.orphaned = True
            if e.last_known_snippet is None:
                # anchor snapshot is best we have
                e.last_known_snippet = None  # nothing to reconstruct
            changed = True
    if changed:
        store.rewrite_sidecar(sc, entries)


def _handle_modify(repo_root: Path, path: str, head: str) -> None:
    sc = sidecar_path(repo_root, path)
    entries = store.read_sidecar(sc)
    if not entries:
        return
    file_text = anchor_mod.read_file_text(repo_root, path)
    changed = False
    for e in entries:
        if e.anchor is None:
            continue
        res = anchor_mod.resolve_anchor(e.anchor, file_text)
        if res["status"] == "drifted":
            e.anchor.range = res["range"]
            e.anchor.commit_snapshot = head
            changed = True
        elif res["status"] == "orphaned":
            if not e.orphaned:
                e.orphaned = True
                # try to preserve the last-known snippet from the anchor's prior state
                if e.last_known_snippet is None and file_text is not None:
                    prior = anchor_mod.snippet_for_range(
                        file_text, e.anchor.range["start"], e.anchor.range["end"]
                    )
                    e.last_known_snippet = prior or None
                changed = True
        else:  # ok
            if e.anchor.commit_snapshot != head:
                e.anchor.commit_snapshot = head
                changed = True
            if e.orphaned:
                e.orphaned = False
                changed = True
    if changed:
        store.rewrite_sidecar(sc, entries)


def _stamp_new_entries(repo_root: Path, head: str) -> None:
    """Set introduced_at_commit on any entry missing it."""
    for sc in store.iter_all_sidecars(repo_root):
        entries = store.read_sidecar(sc)
        changed = False
        for e in entries:
            if not e.introduced_at_commit:
                e.introduced_at_commit = head
                changed = True
            if e.anchor and not e.anchor.commit_snapshot:
                e.anchor.commit_snapshot = head
                changed = True
        if changed:
            store.rewrite_sidecar(sc, entries)


HOOK_TEMPLATE = """#!/bin/sh
# Installed by `nit init` — invokes the nit post-commit maintenance.
# Falls back to PATH lookup if the recorded binary is unavailable.
NIT_BIN={nit_bin}
if [ -x "$NIT_BIN" ]; then
    exec "$NIT_BIN" __post_commit__
fi
exec nit __post_commit__
"""


def _resolve_nit_bin() -> str:
    import shutil
    import sys

    # Prefer the `nit` on PATH from the same env we're running in
    found = shutil.which("nit")
    if found:
        return found
    # Fallback: sibling of current python interpreter (venv layout)
    cand = Path(sys.executable).parent / "nit"
    if cand.exists():
        return str(cand)
    return "nit"


def install_hook(repo_root: Path) -> Path:
    hooks_dir = repo_root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    p = hooks_dir / "post-commit"
    p.write_text(HOOK_TEMPLATE.format(nit_bin=_resolve_nit_bin()))
    p.chmod(0o755)
    return p
