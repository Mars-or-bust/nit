"""CLI surface for nit."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from . import api, doctor as doctor_mod
from . import index as index_mod
from . import store
from .config import write_default_config
from .hooks import install_hook, run_post_commit
from .paths import find_repo_root, nit_dir


def _root(path: str | None = None) -> Path:
    return find_repo_root(Path(path) if path else None)


@click.group()
def main() -> None:
    """nit — git-adjacent provenance layer."""


@main.command()
@click.option("--path", default=None, help="Directory to initialize (default: cwd).")
def init(path: str | None) -> None:
    """Bootstrap a repo: create .nit/, install hooks, write default config."""
    root = Path(path).resolve() if path else Path.cwd().resolve()
    (root / ".nit").mkdir(parents=True, exist_ok=True)
    (root / ".nit" / "sessions").mkdir(parents=True, exist_ok=True)
    cfg = root / ".nit" / "config.json"
    if not cfg.exists():
        write_default_config(root)
    gi = root / ".nit" / ".gitignore"
    if not gi.exists():
        gi.write_text("index.db\n.lock\nconfig.local.json\n")
    index_mod.rebuild(root)
    hook_path: Path | None = None
    if (root / ".git").exists():
        hook_path = install_hook(root)
    click.echo(f"Initialized .nit at {root / '.nit'}")
    if hook_path:
        click.echo(f"Installed post-commit hook: {hook_path}")
    else:
        click.echo("Note: no .git directory found; hooks not installed.")


@main.command()
@click.argument("target")
@click.option("--full", is_flag=True, help="Return full unfiltered decision log.")
def explain(target: str, full: bool) -> None:
    """Explain a file line or range: nit explain path/to/file.ts:42 [--full]"""
    if ":" not in target:
        raise click.UsageError("target must be file:line or file:start-end")
    file, spec = target.rsplit(":", 1)
    if "-" in spec:
        s, e = spec.split("-", 1)
        line_start, line_end = int(s), int(e)
    else:
        line_start = int(spec)
        line_end = line_start
    root = _root()
    result = api.explain(root, file, line_start, line_end, mode="full" if full else "current")
    click.echo(json.dumps(result, indent=2, default=str))


@main.command()
@click.argument("query")
@click.option("--author", type=click.Choice(["human", "agent"]), default=None)
@click.option("--file", "file_", default=None)
@click.option("--orphaned/--not-orphaned", default=None)
@click.option("--limit", type=int, default=50)
def find(query: str, author: str | None, file_: str | None, orphaned: bool | None, limit: int) -> None:
    """Substring search over entry text with optional filters."""
    root = _root()
    rows = api.find(root, query, author_kind=author, file=file_, orphaned=orphaned, limit=limit)
    click.echo(json.dumps(rows, indent=2, default=str))


@main.command("list")
@click.argument("file")
def list_cmd(file: str) -> None:
    """Enumerate entries anchored in a file."""
    root = _root()
    rows = api.list_file(root, file)
    click.echo(json.dumps(rows, indent=2, default=str))


@main.command()
@click.argument("entry_id")
def recover(entry_id: str) -> None:
    """Print original snippet for an orphaned/drifted entry alongside current file state."""
    root = _root()
    e = api._find_entry_local(root, entry_id)
    if e is None:
        raise click.ClickException(f"unknown entry {entry_id}")
    result: dict = {"entry_id": e.id, "text": e.text, "orphaned": e.orphaned}
    if e.anchor:
        result["file"] = e.anchor.file
        result["recorded_range"] = e.anchor.range
        result["commit_snapshot"] = e.anchor.commit_snapshot
        result["original_snippet"] = e.last_known_snippet
        from . import anchor as anchor_mod

        ftext = anchor_mod.read_file_text(root, e.anchor.file)
        if ftext is not None:
            result["current_snippet_at_recorded_range"] = anchor_mod.snippet_for_range(
                ftext, e.anchor.range["start"], e.anchor.range["end"]
            )
        else:
            result["current_snippet_at_recorded_range"] = None
    click.echo(json.dumps(result, indent=2, default=str))


@main.command()
@click.option("--strict", is_flag=True, help="Exit non-zero on any finding.")
def doctor(strict: bool) -> None:
    """Health check: verbatim/anchor invariants, dangling refs, drift."""
    root = _root()
    findings = doctor_mod.run(root)
    click.echo(json.dumps(findings, indent=2, default=str))
    if strict and findings:
        sys.exit(1)


@main.command()
def reindex() -> None:
    """Rebuild the derived SQLite index from sidecar files."""
    root = _root()
    n = index_mod.rebuild(root)
    click.echo(f"Reindexed {n} entries.")


@main.command()
def mcp() -> None:
    """Start the MCP server over stdio."""
    from .mcp_server import run_stdio

    run_stdio()


@main.command("__post_commit__", hidden=True)
def _post_commit() -> None:
    root = _root()
    res = run_post_commit(root)
    click.echo(json.dumps(res, default=str))


if __name__ == "__main__":  # pragma: no cover
    main()
