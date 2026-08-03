"""SQLite derived index. Rebuildable from sidecar files."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterable, Optional

from .models import Entry
from .paths import index_path
from . import store


SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    parent_id TEXT,
    created_at TEXT NOT NULL,
    author_kind TEXT NOT NULL,
    author_id TEXT NOT NULL,
    text TEXT NOT NULL,
    text_source TEXT NOT NULL,
    file TEXT,
    symbol TEXT,
    range_start INTEGER,
    range_end INTEGER,
    content_hash TEXT,
    commit_snapshot TEXT,
    introduced_at_commit TEXT,
    supersedes TEXT,      -- comma-joined
    reverts TEXT,         -- comma-joined
    confirmed INTEGER NOT NULL DEFAULT 0,
    confirmed_user TEXT,
    orphaned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_entries_file ON entries(file);
CREATE INDEX IF NOT EXISTS idx_entries_session ON entries(session_id);
CREATE INDEX IF NOT EXISTS idx_entries_text ON entries(text);
CREATE INDEX IF NOT EXISTS idx_entries_file_range ON entries(file, range_start, range_end);
"""


def connect(repo_root: Path) -> sqlite3.Connection:
    p = index_path(repo_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    with closing(conn.cursor()) as cur:
        cur.executescript(SCHEMA)
    conn.commit()
    return conn


def upsert_entry(conn: sqlite3.Connection, e: Entry) -> None:
    a = e.anchor
    row = (
        e.id,
        e.session_id,
        e.parent_id,
        e.created_at,
        e.created_by.kind,
        e.created_by.id,
        e.text,
        e.text_source,
        a.file if a else None,
        a.symbol if a else None,
        a.range.get("start") if a else None,
        a.range.get("end") if a else None,
        a.content_hash if a else None,
        a.commit_snapshot if a else None,
        e.introduced_at_commit,
        ",".join(e.supersedes),
        ",".join(e.reverts),
        1 if e.confirmed_by else 0,
        e.confirmed_by.user_id if e.confirmed_by else None,
        1 if e.orphaned else 0,
    )
    with closing(conn.cursor()) as cur:
        cur.execute(
            """INSERT OR REPLACE INTO entries VALUES
            (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            row,
        )


def rebuild(repo_root: Path) -> int:
    """Rebuild the whole index from sidecars. Returns entry count."""
    conn = connect(repo_root)
    with closing(conn.cursor()) as cur:
        cur.execute("DELETE FROM entries")
    conn.commit()
    n = 0
    for sc in store.iter_all_sidecars(repo_root):
        for e in store.read_sidecar(sc):
            upsert_entry(conn, e)
            n += 1
    # also index unanchored bucket
    unroot = repo_root / ".nit" / "unanchored"
    if unroot.exists():
        for sc in unroot.glob("*.jsonl"):
            for e in store.read_sidecar(sc):
                upsert_entry(conn, e)
                n += 1
    conn.commit()
    conn.close()
    return n


def query_file(conn: sqlite3.Connection, file: str) -> list[sqlite3.Row]:
    with closing(conn.cursor()) as cur:
        cur.execute(
            "SELECT * FROM entries WHERE file = ? ORDER BY created_at", (file,)
        )
        return cur.fetchall()


def query_overlap(
    conn: sqlite3.Connection, file: str, start: int, end: int
) -> list[sqlite3.Row]:
    with closing(conn.cursor()) as cur:
        cur.execute(
            """SELECT * FROM entries
               WHERE file = ?
                 AND range_start IS NOT NULL
                 AND range_end IS NOT NULL
                 AND NOT (range_end < ? OR range_start > ?)
               ORDER BY created_at""",
            (file, start, end),
        )
        return cur.fetchall()


def query_find(
    conn: sqlite3.Connection,
    query: str,
    author_kind: Optional[str] = None,
    file: Optional[str] = None,
    orphaned: Optional[bool] = None,
    limit: int = 100,
) -> list[sqlite3.Row]:
    clauses = ["text LIKE ?"]
    args: list = [f"%{query}%"]
    if author_kind:
        clauses.append("author_kind = ?")
        args.append(author_kind)
    if file:
        clauses.append("file = ?")
        args.append(file)
    if orphaned is not None:
        clauses.append("orphaned = ?")
        args.append(1 if orphaned else 0)
    sql = "SELECT * FROM entries WHERE " + " AND ".join(clauses) + " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with closing(conn.cursor()) as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def get_entry(conn: sqlite3.Connection, entry_id: str) -> Optional[sqlite3.Row]:
    with closing(conn.cursor()) as cur:
        cur.execute("SELECT * FROM entries WHERE id = ?", (entry_id,))
        return cur.fetchone()


def all_files(conn: sqlite3.Connection) -> list[str]:
    with closing(conn.cursor()) as cur:
        cur.execute("SELECT DISTINCT file FROM entries WHERE file IS NOT NULL")
        return [r[0] for r in cur.fetchall()]
