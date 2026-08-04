"""Anchor resolution: AST node_path (tree-sitter Python) -> content-hash -> file.

Never returns a range if it can't verify — degrades to file-scoped orphan.
"""
from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any, Optional

from .models import Anchor

log = logging.getLogger(__name__)

_PY_PARSER: Any = None
_PY_IMPORT_ERROR: Optional[str] = None
try:
    import tree_sitter_python as tspython
    from tree_sitter import Language, Parser

    _PY_LANG = Language(tspython.language())
    _PY_PARSER = Parser(_PY_LANG)
except ImportError as _ex:
    _PY_IMPORT_ERROR = f"tree-sitter Python bindings unavailable: {_ex}"
    log.warning("%s — AST anchors disabled, falling back to content hashes", _PY_IMPORT_ERROR)


def ast_available() -> bool:
    """True when tree-sitter Python bindings loaded and AST anchors work."""
    return _PY_PARSER is not None


def ast_unavailable_reason() -> Optional[str]:
    return _PY_IMPORT_ERROR


def _sha(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


def hash_bytes(text: str) -> str:
    return _sha(text.encode("utf-8"))


_WS = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n\s*\n\s*\n+")


def normalize(text: str) -> str:
    """Whitespace-tolerant form for revert-detection hashing."""
    lines = [_WS.sub(" ", ln).rstrip() for ln in text.splitlines()]
    joined = "\n".join(lines)
    return _BLANKS.sub("\n\n", joined).strip()


def normalized_hash(text: str) -> str:
    return _sha(normalize(text).encode("utf-8"))


def read_file(root: Path, rel: str) -> Optional[bytes]:
    p = root / rel
    if not p.exists() or not p.is_file():
        return None
    try:
        return p.read_bytes()
    except OSError:
        return None


def _named_defs(node: Any, parents: list[str], out: list[tuple[str, tuple[int, int]]]) -> None:
    """Walk tree-sitter Python tree; emit (dotted_path, (start_byte, end_byte)) for
    every named def/class."""
    if node.type in ("function_definition", "class_definition"):
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            name = name_node.text.decode("utf-8", errors="replace")
            path = ".".join([*parents, name])
            out.append((path, (node.start_byte, node.end_byte)))
            parents = [*parents, name]
    for child in node.children:
        _named_defs(child, parents, out)


def python_defs(source: bytes) -> list[tuple[str, tuple[int, int]]]:
    """List of (node_path, byte_range) for all named defs/classes."""
    if _PY_PARSER is None:
        return []
    tree = _PY_PARSER.parse(source)
    out: list[tuple[str, tuple[int, int]]] = []
    _named_defs(tree.root_node, [], out)
    return out


def _enclosing_def(source: bytes, byte_range: tuple[int, int]) -> Optional[tuple[str, tuple[int, int]]]:
    s, e = byte_range
    best: Optional[tuple[str, tuple[int, int]]] = None
    best_size = 10**18
    for path, (ns, ne) in python_defs(source):
        if ns <= s and ne >= e:
            size = ne - ns
            if size < best_size:
                best = (path, (ns, ne))
                best_size = size
    return best


def make_anchor(file_rel: str, source: bytes, byte_range: tuple[int, int]) -> Anchor:
    """Prefer AST anchor when the range fits inside a named def/class; else hash."""
    if file_rel.endswith(".py") and _PY_PARSER is not None:
        enclosing = _enclosing_def(source, byte_range)
        if enclosing is not None:
            node_path, (ns, ne) = enclosing
            return Anchor(
                type="ast",
                node_path=node_path,
                content_hash=_sha(source[ns:ne]),
                byte_range=(ns, ne),
            )
    slice_ = source[byte_range[0] : byte_range[1]]
    return Anchor(
        type="hash",
        content_hash=_sha(slice_),
        byte_range=byte_range,
    )


def resolve(anchor: Anchor, source: Optional[bytes]) -> dict[str, Any]:
    """Return {status, byte_range|None, snippet|None}.

    status ∈ {ok, drifted, orphaned}. Never returns a byte_range unless verified.
    """
    if source is None:
        return {"status": "orphaned", "byte_range": None, "snippet": None}

    if anchor.type == "ast" and anchor.node_path:
        if _PY_PARSER is None:
            log.warning(
                "resolve: AST anchor %s cannot be verified (tree-sitter unavailable); "
                "falling back to content hash",
                anchor.node_path,
            )
        else:
            for path, (ns, ne) in python_defs(source):
                if path == anchor.node_path:
                    snippet = source[ns:ne]
                    status = "ok" if _sha(snippet) == anchor.content_hash else "drifted"
                    return {"status": status, "byte_range": (ns, ne), "snippet": snippet}
            log.debug("resolve: AST node_path %s not found; falling back to content hash", anchor.node_path)

    if not anchor.node_path and not anchor.content_hash and anchor.type != "file":
        log.error(
            "resolve: anchor has neither node_path nor content_hash (type=%s) — cannot recover",
            anchor.type,
        )

    if anchor.content_hash:
        # try recorded byte_range first (fast path)
        br = anchor.byte_range
        if br and 0 <= br[0] < br[1] <= len(source):
            snippet = source[br[0]:br[1]]
            if _sha(snippet) == anchor.content_hash:
                return {"status": "ok", "byte_range": br, "snippet": snippet}

        # single-occurrence search over normalized bytes
        target = anchor.content_hash
        span = (br[1] - br[0]) if br else 0
        if span > 0 and span <= len(source):
            hits = []
            for i in range(0, len(source) - span + 1):
                if _sha(source[i:i + span]) == target:
                    hits.append(i)
                    if len(hits) > 1:
                        break
            if len(hits) == 1:
                i = hits[0]
                return {"status": "drifted", "byte_range": (i, i + span), "snippet": source[i:i + span]}

    return {"status": "orphaned", "byte_range": None, "snippet": None}
