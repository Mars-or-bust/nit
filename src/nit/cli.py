"""nit v2 CLI. Human surface is small: init, show, find, mcp, hook."""
from __future__ import annotations

import json
from pathlib import Path

import click

from .paths import find_repo_root, nit_dir, entries_dir, prompts_dir


def _root(path: str | None = None) -> Path:
    return find_repo_root(Path(path) if path else None)


@click.group()
def main() -> None:
    """nit — harness-owned provenance."""


@main.command()
@click.option("--path", default=None, help="Directory to initialize (default: cwd).")
def init(path: str | None) -> None:
    """Create .nit/ layout in the current repo."""
    root = Path(path).resolve() if path else Path.cwd().resolve()
    nd = nit_dir(root)
    nd.mkdir(parents=True, exist_ok=True)
    entries_dir(root).mkdir(parents=True, exist_ok=True)
    prompts_dir(root).mkdir(parents=True, exist_ok=True)
    gi = nd / ".gitignore"
    if not gi.exists():
        gi.write_text(".lock\n.current_prompt\nmetrics.jsonl\n")
    click.echo(f"Initialized .nit at {nd}")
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
    hits: list[dict] = []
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
