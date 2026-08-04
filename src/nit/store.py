"""JSONL sidecar and prompt storage. No index — grep + parse."""
from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .models import Entry, Prompt
from .paths import (
    ensure_parents,
    entries_dir,
    nit_dir,
    prompt_path,
    prompts_dir,
    sidecar_path,
)


class StoreError(Exception):
    pass


@contextmanager
def repo_lock(repo_root: Path) -> Iterator[None]:
    p = nit_dir(repo_root) / ".lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def save_prompt(repo_root: Path, prompt: Prompt) -> Path:
    p = prompt_path(repo_root, prompt.id)
    ensure_parents(p)
    p.write_text(json.dumps(prompt.to_dict(), indent=2) + "\n")
    return p


def load_prompt(repo_root: Path, pid: str) -> Prompt | None:
    for p in prompts_dir(repo_root).rglob(f"{pid}.json"):
        return Prompt.from_dict(json.loads(p.read_text()))
    return None


def append_entry(repo_root: Path, entry: Entry) -> None:
    p = sidecar_path(repo_root, entry.file)
    ensure_parents(p)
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


def entries_for_file(repo_root: Path, file_rel: str) -> list[Entry]:
    return read_sidecar(sidecar_path(repo_root, file_rel))


def iter_all_sidecars(repo_root: Path) -> Iterator[Path]:
    ed = entries_dir(repo_root)
    if not ed.exists():
        return
    for p in ed.rglob("*.jsonl"):
        yield p


def sidecar_to_source_rel(repo_root: Path, sidecar: Path) -> str:
    rel = sidecar.relative_to(entries_dir(repo_root))
    s = str(rel)
    if s.endswith(".jsonl"):
        s = s[:-6]
    return s
