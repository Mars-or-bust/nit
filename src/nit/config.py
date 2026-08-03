"""Config resolution: committed + local shallow merge."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "version": 1,
    "lookback_window": 10,
    "languages": ["typescript", "javascript", "python", "go"],
    "hooks": {"post_commit": True},
    "doctor": {"strict_in_ci": False},
}


def load_config(repo_root: Path) -> dict[str, Any]:
    committed = _load_json(repo_root / ".nit" / "config.json")
    local = _load_json(repo_root / ".nit" / "config.local.json")
    merged = {**DEFAULTS, **committed, **local}
    return merged


def _load_json(p: Path) -> dict[str, Any]:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def write_default_config(repo_root: Path) -> None:
    p = repo_root / ".nit" / "config.json"
    p.write_text(json.dumps(DEFAULTS, indent=2) + "\n")
