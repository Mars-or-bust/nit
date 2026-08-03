"""Sidecar JSONL and session-record storage."""
from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .models import Entry, Session
from .paths import nit_dir, sessions_dir, session_path, sidecar_path


class StoreError(Exception):
    pass


@contextmanager
def repo_lock(repo_root: Path):
    """Advisory in-process file lock at .nit/.lock. Serializes writes."""
    p = nit_dir(repo_root) / ".lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def load_session(repo_root: Path, sid: str) -> Session | None:
    p = session_path(repo_root, sid)
    if not p.exists():
        return None
    return Session.from_dict(json.loads(p.read_text()))


def save_session(repo_root: Path, sess: Session) -> None:
    sessions_dir(repo_root).mkdir(parents=True, exist_ok=True)
    session_path(repo_root, sess.id).write_text(
        json.dumps(sess.to_dict(), indent=2) + "\n"
    )


def iter_sessions(repo_root: Path) -> Iterator[Session]:
    sd = sessions_dir(repo_root)
    if not sd.exists():
        return
    for p in sorted(sd.glob("*.json")):
        try:
            yield Session.from_dict(json.loads(p.read_text()))
        except (json.JSONDecodeError, KeyError):
            continue


def append_entry(repo_root: Path, entry: Entry) -> None:
    if entry.anchor is None:
        # sessionless / no anchor — keep in an unanchored bucket per session
        p = nit_dir(repo_root) / "unanchored" / f"{entry.session_id}.jsonl"
    else:
        p = sidecar_path(repo_root, entry.anchor.file)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry.to_dict(), separators=(",", ":")) + "\n")


def read_sidecar(path: Path) -> list[Entry]:
    if not path.exists():
        return []
    out: list[Entry] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(Entry.from_dict(json.loads(line)))
        except (json.JSONDecodeError, KeyError):
            continue
    return out


def rewrite_sidecar(path: Path, entries: list[Entry]) -> None:
    """Rewrite a sidecar (used by hook to update stamps/orphaning in place).

    Append-only content is preserved; only stamp/orphan/last_known_snippet
    fields on existing entries change. Callers are responsible for that discipline.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(e.to_dict(), separators=(",", ":")) for e in entries]
    path.write_text("\n".join(lines) + ("\n" if lines else ""))


def iter_all_sidecars(repo_root: Path) -> Iterator[Path]:
    root = nit_dir(repo_root)
    if not root.exists():
        return
    for p in root.rglob("*.jsonl"):
        # skip internal buckets like unanchored/*.jsonl
        rel = p.relative_to(root)
        if rel.parts and rel.parts[0] in {"unanchored"}:
            continue
        yield p


def iter_entries_for_file(repo_root: Path, file_rel: str) -> list[Entry]:
    return read_sidecar(sidecar_path(repo_root, file_rel))


def sidecar_to_source_rel(repo_root: Path, sidecar: Path) -> str:
    """Given .nit/foo/bar.ts.jsonl -> foo/bar.ts"""
    rel = sidecar.relative_to(nit_dir(repo_root))
    s = str(rel)
    if s.endswith(".jsonl"):
        s = s[:-6]
    return s
