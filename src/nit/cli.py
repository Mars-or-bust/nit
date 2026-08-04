"""nit v2 CLI. Human surface is small: init, show, find, mcp, hook, metrics, migrate."""
from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path

import click

from .paths import (
    SCHEMA_VERSION,
    config_path,
    entries_dir,
    find_repo_root,
    metrics_path,
    nit_dir,
    prompts_dir,
)


def _root(path: str | None = None) -> Path:
    return find_repo_root(Path(path) if path else None)


def _read_config(root: Path) -> dict[str, object]:
    p = config_path(root)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _write_config(root: Path, cfg: dict[str, object]) -> None:
    p = config_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2) + "\n")


@click.group()
@click.option("-v", "--verbose", is_flag=True, help="Enable debug logging.")
def main(verbose: bool) -> None:
    """nit — harness-owned provenance."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


@main.command()
@click.option("--path", default=None, help="Directory to initialize (default: cwd).")
def init(path: str | None) -> None:
    """Create .nit/ layout in the current repo and validate anchor backends."""
    from .anchor import ast_available, ast_unavailable_reason

    root = Path(path).resolve() if path else Path.cwd().resolve()
    nd = nit_dir(root)
    nd.mkdir(parents=True, exist_ok=True)
    entries_dir(root).mkdir(parents=True, exist_ok=True)
    prompts_dir(root).mkdir(parents=True, exist_ok=True)
    gi = nd / ".gitignore"
    if not gi.exists():
        gi.write_text(".lock\n.current_prompt\nmetrics.jsonl\n")

    cfg = _read_config(root)
    cfg.setdefault("schema_version", SCHEMA_VERSION)
    _write_config(root, cfg)

    click.echo(f"Initialized .nit at {nd} (schema_version={cfg['schema_version']})")
    if not ast_available():
        click.echo(
            f"WARNING: {ast_unavailable_reason()}\n"
            "AST-based Python anchors are disabled; nit will fall back to content-hash anchors.",
            err=True,
        )
    click.echo("Next: wire the Claude Code hooks (see README) and start the MCP server: nit mcp")


@main.command()
@click.argument("file_rel")
def show(file_rel: str) -> None:
    """Show all entries for a file (human debug view)."""
    from .store import entries_for_file
    from .anchor import read_file, resolve

    root = _root()
    source = read_file(root, file_rel)
    rows = []
    for e in entries_for_file(root, file_rel):
        r = resolve(e.anchor, source)
        rows.append({
            "id": e.id,
            "kind": e.kind,
            "at": e.created_at,
            "by": e.created_by,
            "anchor": e.anchor.to_dict(),
            "status": r["status"],
            "text": e.text,
        })
    click.echo(json.dumps(rows, indent=2, default=str))


@main.command()
@click.argument("query")
@click.option("--limit", type=int, default=50)
def find(query: str, limit: int) -> None:
    """Substring search over all entry text (grep, no index)."""
    from .store import iter_all_sidecars, read_sidecar, sidecar_to_source_rel

    root = _root()
    q = query.lower()
    hits: list[dict[str, object]] = []
    for sc in iter_all_sidecars(root):
        file_rel = sidecar_to_source_rel(root, sc)
        for e in read_sidecar(sc):
            if q in e.text.lower():
                hits.append({"file": file_rel, "id": e.id, "kind": e.kind, "text": e.text})
                if len(hits) >= limit:
                    break
        if len(hits) >= limit:
            break
    click.echo(json.dumps(hits, indent=2, default=str))


@main.command()
def mcp() -> None:
    """Run the MCP server (stdio). Only exposes nit.override."""
    from .mcp_server import run_stdio
    run_stdio()


@main.command()
@click.option("--since", default=None, help="ISO timestamp; only count events at or after this time.")
def metrics(since: str | None) -> None:
    """Summarize .nit/metrics.jsonl by event type."""
    root = _root()
    p = metrics_path(root)
    if not p.exists():
        click.echo("no metrics recorded yet")
        return
    counts: Counter[str] = Counter()
    total = 0
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if since and str(row.get("at", "")) < since:
            continue
        counts[str(row.get("event", "?"))] += 1
        total += 1
    out = {"total": total, "by_event": dict(counts.most_common())}
    click.echo(json.dumps(out, indent=2))


@main.command()
def migrate() -> None:
    """Upgrade .nit/ layout to the current schema version. Idempotent."""
    root = _root()
    cfg = _read_config(root)
    raw = cfg.get("schema_version", 0)
    current = int(raw) if isinstance(raw, (int, str)) else 0
    if current > SCHEMA_VERSION:
        raise click.ClickException(
            f"repo schema_version={current} is newer than this nit ({SCHEMA_VERSION}); upgrade nit"
        )
    if current == SCHEMA_VERSION:
        click.echo(f"already at schema_version={SCHEMA_VERSION}, nothing to do")
        return
    # future: if current < SCHEMA_VERSION: run migrations 0→1, 1→2, ...
    cfg["schema_version"] = SCHEMA_VERSION
    _write_config(root, cfg)
    click.echo(f"migrated schema_version {current} → {SCHEMA_VERSION}")


@main.group()
def hook() -> None:
    """Claude Code hook handlers (stdin JSON in, stdout JSON out)."""


@hook.command("pre")
def hook_pre() -> None:
    from .hooks import cli_entry
    cli_entry("pre")


@hook.command("post")
def hook_post() -> None:
    from .hooks import cli_entry
    cli_entry("post")


if __name__ == "__main__":  # pragma: no cover
    main()
