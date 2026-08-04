"""Minimal MCP server. One tool: nit.override.

Everything else (record/explain/find/list/confirm/session.*) is deleted from
the agent surface. Humans debug via `nit show` / `nit find` on the CLI.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from . import metrics
from .ids import entry_id
from .models import Anchor, Entry, now_iso
from .paths import find_repo_root
from .store import append_entry


def _tool_defs() -> list[dict[str, Any]]:
    return [
        {
            "name": "nit.override",
            "description": (
                "Acknowledge a blocked edit against a previously reverted range. "
                "Records the justification and permits the follow-up edit."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "justification": {"type": "string", "minLength": 1},
                    "prior_entry_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["file", "justification"],
            },
        }
    ]


def _override(args: dict[str, Any]) -> dict[str, Any]:
    root = find_repo_root()
    file_rel = args["file"]
    e = Entry(
        id=entry_id(),
        prompt_id=args.get("prompt_id", "prm_manual"),
        kind="decision",
        file=file_rel,
        text=f"override: {args['justification']}",
        anchor=Anchor(type="file"),
        created_by=args.get("created_by", "agent"),
        created_at=now_iso(),
        rationale_source="user",
        supersedes=list(args.get("prior_entry_ids") or []),
    )
    append_entry(root, e)
    metrics.record(root, "override_accepted", file=file_rel, entry_id=e.id)
    return {"ok": True, "entry_id": e.id}


def _dispatch(name: str, args: dict[str, Any]) -> Any:
    if name == "nit.override":
        return _override(args)
    raise ValueError(f"unknown tool: {name}")


def run_stdio() -> None:
    try:
        from mcp.server import Server
        from mcp.server.stdio import stdio_server
        from mcp.types import TextContent, Tool
    except ImportError as ex:  # pragma: no cover
        raise SystemExit("mcp package not installed") from ex

    server: Server = Server("nit")

    @server.list_tools()  # type: ignore[untyped-decorator,no-untyped-call]
    async def _list_tools() -> list[Tool]:
        return [Tool(**t) for t in _tool_defs()]

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def _call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
        try:
            result = _dispatch(name, arguments or {})
        except Exception as ex:
            result = {"error": str(ex)}
        return [TextContent(type="text", text=json.dumps(result, default=str))]

    async def _run() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    asyncio.run(_run())
