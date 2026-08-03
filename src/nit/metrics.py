"""Append-only metrics.jsonl. One event per line. Falsification-first."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import now_iso
from .paths import ensure_parents, metrics_path


def record(repo_root: Path, event: str, **fields: Any) -> None:
    p = metrics_path(repo_root)
    ensure_parents(p)
    row = {"at": now_iso(), "event": event, **fields}
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")
