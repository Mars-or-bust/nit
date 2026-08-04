"""Minimal MCP server. Two tools: nit.override, nit.backfill_rationale.

Everything else (record/explain/find/list/confirm/session.*) is deleted from
the agent surface. Humans debug via `nit show` / `nit find` on the CLI.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from . import metrics
from .ids import entry_id
from .models import Anchor, Entry, now_iso
from .paths import find_repo_root
from .store import append_entry, iter_all_sidecars, read_sidecar, sidecar_to_source_rel


def _tool_defs() -> list[dict[str, Any]]:
    return [
        {
            "name": "nit.override",
            "description": (
                "Unblock an Edit/Write against a previously reverted range. "
                "Writes a decision entry whose `supersedes` includes the offending "
                "revert ids so the retry succeeds."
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
        },
        {
            "name": "nit.backfill_rationale",
            "description": (
                "Attach a rationale to a decision entry that was recorded as "
                "MISSING or VAGUE. Appends a new decision that supersedes the "
                "flagged one, carrying the same anchor. Call this in reply to a "
                "[nit] ⚠ warning from the post-hook."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entry_id": {"type": "string"},
                    "rationale": {"type": "string", "minLength": 20},
                },
                "required": ["entry_id", "rationale"],
            },
        },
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


def _backfill_rationale(args: dict[str, Any]) -> dict[str, Any]:
    root = find_repo_root()
    target_id: str = args["entry_id"]
    rationale: str = args["rationale"]
    target: Optional[Entry] = None
    for sc in iter_all_sidecars(root):
        for e in read_sidecar(sc):
            if e.id == target_id:
                target = e
                break
        if target is not None:
            break
    if target is None:
        raise ValueError(f"entry not found: {target_id}")
    new_e = Entry(
        id=entry_id(),
        prompt_id=target.prompt_id,
        kind="decision",
        file=target.file,
        text=rationale,
        anchor=target.anchor,
        created_by=args.get("created_by", "agent"),
        created_at=now_iso(),
        rationale_source="user",
        supersedes=[target.id],
        normalized_hash=target.normalized_hash,
    )
    append_entry(root, new_e)
    metrics.record(root, "rationale_backfilled", file=target.file,
                   entry_id=new_e.id, superseded=target.id)
    return {"ok": True, "entry_id": new_e.id, "superseded": target.id}


def _dispatch(name: str, args: dict[str, Any]) -> Any:
    if name == "nit.override":
        return _override(args)
    if name == "nit.backfill_rationale":
        return _backfill_rationale(args)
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
