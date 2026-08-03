"""Path helpers for locating .nit/ and sidecar files."""
from __future__ import annotations

from pathlib import Path


class RepoError(Exception):
    pass


def find_repo_root(start: Path | None = None) -> Path:
    p = (start or Path.cwd()).resolve()
    for cand in [p, *p.parents]:
        if (cand / ".git").exists() or (cand / ".nit").exists():
            return cand
    raise RepoError("Not inside a git or nit repository")


def nit_dir(repo_root: Path) -> Path:
    return repo_root / ".nit"


def sidecar_path(repo_root: Path, file_rel: str) -> Path:
    return nit_dir(repo_root) / (file_rel + ".jsonl")


def sessions_dir(repo_root: Path) -> Path:
    return nit_dir(repo_root) / "sessions"


def session_path(repo_root: Path, session_id: str) -> Path:
    return sessions_dir(repo_root) / f"{session_id}.json"


def index_path(repo_root: Path) -> Path:
    return nit_dir(repo_root) / "index.db"


def lock_path(repo_root: Path) -> Path:
    return nit_dir(repo_root) / ".lock"
