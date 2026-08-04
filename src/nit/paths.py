"""Path helpers for the v2 sidecar layout."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1


class RepoError(Exception):
    pass


def config_path(repo_root: Path) -> Path:
    return repo_root / ".nit" / "config.json"


def find_repo_root(start: Path | None = None) -> Path:
    p = (start or Path.cwd()).resolve()
    for cand in [p, *p.parents]:
        if (cand / ".git").exists() or (cand / ".nit").exists():
            return cand
    raise RepoError("Not inside a git or nit repository")


def nit_dir(repo_root: Path) -> Path:
    return repo_root / ".nit"


def entries_dir(repo_root: Path) -> Path:
    return nit_dir(repo_root) / "entries"


def prompts_dir(repo_root: Path) -> Path:
    return nit_dir(repo_root) / "prompts"


def sidecar_path(repo_root: Path, file_rel: str) -> Path:
    return entries_dir(repo_root) / (file_rel + ".jsonl")


def prompt_path(repo_root: Path, prompt_id: str, when: datetime | None = None) -> Path:
    dt = when or datetime.now(timezone.utc)
    return prompts_dir(repo_root) / f"{dt.year:04d}" / f"{dt.month:02d}" / f"{prompt_id}.json"


def metrics_path(repo_root: Path) -> Path:
    return nit_dir(repo_root) / "metrics.jsonl"


def ensure_parents(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
