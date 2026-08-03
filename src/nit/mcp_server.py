"""MCP server exposing nit's write and read tools over stdio.

Uses the low-level `mcp` python package.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from . import api
from .paths import find_repo_root


def _repo() -> Path:
    return find_repo_root()


def _tool_defs() -> list[dict[str, Any]]:
    """The tool surface defined by the spec (§7.2)."""
    return [
        {
            "name": "nit.session.start",
            "description": "Create a new session bundling entries that originate from one human query. Returns session_id.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "raw_utterance": {"type": "string"},
                    "created_by": {
                        "type": "object",
                        "properties": {
                            "kind": {"enum": ["human", "agent"]},
                            "id": {"type": "string"},
                        },
                        "required": ["kind", "id"],
                    },
                },
                "required": ["raw_utterance", "created_by"],
            },
        },
        {
            "name": "nit.session.append",
            "description": "Append a human utterance to an existing session. Extends the verbatim corpus.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "utterance": {"type": "string"},
                    "created_by": {
                        "type": "object",
                        "properties": {
                            "kind": {"enum": ["human", "agent"]},
                            "id": {"type": "string"},
                        },
                        "required": ["kind", "id"],
                    },
                },
                "required": ["session_id", "utterance", "created_by"],
            },
        },
        {
            "name": "nit.record",
            "description": "Append a provenance entry. Human entries must quote the session utterance verbatim.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "text": {"type": "string"},
                    "text_source": {"enum": ["verbatim", "authored"]},
                    "created_by": {"type": "object"},
                    "anchor": {"type": ["object", "null"]},
                    "parent_id": {"type": ["string", "null"]},
                    "supersedes": {"type": "array", "items": {"type": "string"}},
                    "reverts": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["session_id", "text", "text_source", "created_by"],
            },
        },
        {
            "name": "nit.explain",
            "description": "Bottom-up lookup: return provenance chains for a file line or range.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line_start": {"type": "integer"},
                    "line_end": {"type": ["integer", "null"]},
                    "mode": {"enum": ["current", "full"]},
                },
                "required": ["file", "line_start"],
            },
        },
        {
            "name": "nit.find",
            "description": "Top-down search: substring match over entry text with optional filters.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "author_kind": {"enum": ["human", "agent"]},
                    "file": {"type": "string"},
                    "orphaned": {"type": "boolean"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
        {
            "name": "nit.confirm",
            "description": "Elevate an agent entry with a verbatim human confirmation.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entry_id": {"type": "string"},
                    "session_id": {"type": "string"},
                    "utterance_span": {"type": "string"},
                },
                "required": ["entry_id", "session_id", "utterance_span"],
            },
        },
        {
            "name": "nit.list",
            "description": "Enumerate all entries anchored in a file.",
            "inputSchema": {
                "type": "object",
                "properties": {"file": {"type": "string"}},
                "required": ["file"],
            },
        },
    ]


def _dispatch(name: str, args: dict[str, Any]) -> Any:
    root = _repo()
    if name == "nit.session.start":
        return api.session_start(root, args["raw_utterance"], args["created_by"]).to_dict()
    if name == "nit.session.append":
        return api.session_append(
            root, args["session_id"], args["utterance"], args["created_by"]
        ).to_dict()
    if name == "nit.record":
        e = api.record(
            root,
            session_id_=args["session_id"],
            text=args["text"],
            text_source=args["text_source"],
            created_by=args["created_by"],
            anchor=args.get("anchor"),
            parent_id=args.get("parent_id"),
            supersedes=args.get("supersedes"),
            reverts=args.get("reverts"),
        )
        return e.to_dict()
    if name == "nit.explain":
        return api.explain(
            root,
            args["file"],
            args["line_start"],
            args.get("line_end"),
            mode=args.get("mode", "current"),
        )
    if name == "nit.find":
        return api.find(
            root,
            args["query"],
            author_kind=args.get("author_kind"),
            file=args.get("file"),
            orphaned=args.get("orphaned"),
            limit=int(args.get("limit", 100)),
        )
    if name == "nit.confirm":
        return api.confirm(
            root, args["entry_id"], args["session_id"], args["utterance_span"]
        ).to_dict()
    if name == "nit.list":
        return api.list_file(root, args["file"])
    raise api.ApiError(f"unknown tool: {name}")


def run_stdio() -> None:
    """Serve MCP over stdio using the `mcp` low-level server."""
    try:
        from mcp.server import Server
        from mcp.server.stdio import stdio_server
        from mcp.types import TextContent, Tool
    except ImportError as ex:  # pragma: no cover
        raise SystemExit(
            "mcp package not installed. Install with: pip install 'mcp>=1.0'"
        ) from ex

    server: Server = Server("nit")

    @server.list_tools()
    async def _list_tools() -> list[Tool]:
        return [Tool(**t) for t in _tool_defs()]

    @server.call_tool()
    async def _call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
        try:
            result = _dispatch(name, arguments or {})
        except api.ApiError as ex:
            return [TextContent(type="text", text=json.dumps({"error": str(ex)}))]
        return [TextContent(type="text", text=json.dumps(result, default=str))]

    async def _run() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    asyncio.run(_run())
