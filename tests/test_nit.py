"""v2 tests: storage, anchor ladder, revert detection, injection, hooks."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from nit.anchor import make_anchor, normalize, normalized_hash, resolve, python_defs
from nit.hooks import handle_post_tool_use, handle_pre_tool_use
from nit.ids import entry_id, prompt_id
from nit.inject import build_block
from nit.models import Anchor, Entry, Prompt, now_iso
from nit.paths import entries_dir, nit_dir, prompts_dir
from nit.revert import detect_reintroduction, find_active_reverted_on_range
from nit.store import append_entry, entries_for_file, save_prompt


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".nit").mkdir()
    entries_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    prompts_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


# ── storage ────────────────────────────────────────────────────────────────

def test_append_and_read_entry(repo: Path) -> None:
    e = Entry(
        id=entry_id(),
        prompt_id=prompt_id(),
        kind="decision",
        file="src/foo.py",
        text="do the thing",
        anchor=Anchor(type="file"),
        created_by="harness",
        created_at=now_iso(),
    )
    append_entry(repo, e)
    got = entries_for_file(repo, "src/foo.py")
    assert len(got) == 1
    assert got[0].id == e.id
    assert got[0].text == "do the thing"


def test_prompt_save_load(repo: Path) -> None:
    p = Prompt(id=prompt_id(), text="build v2", created_by="ben", created_at=now_iso())
    saved = save_prompt(repo, p)
    assert saved.exists()
    data = json.loads(saved.read_text())
    assert data["id"] == p.id and data["text"] == "build v2"


def test_prompt_roundtrip_preserves_context(repo: Path) -> None:
    from nit.store import load_prompt
    p = Prompt(
        id=prompt_id(), text="build it",
        created_by="ben", created_at=now_iso(),
        context="proposal: add rationale grading + backfill tool",
    )
    save_prompt(repo, p)
    got = load_prompt(repo, p.id)
    assert got is not None
    assert got.context == p.context


def test_build_block_surfaces_prompt_excerpt(repo: Path) -> None:
    pid = prompt_id()
    save_prompt(repo, Prompt(
        id=pid, text="build it",
        created_by="ben", created_at=now_iso(),
        context="proposal: add rationale grading and backfill",
    ))
    src = b"x = 1\n"
    e = Entry(
        id=entry_id(), prompt_id=pid, kind="decision", file="src/m.py",
        text="wire post-hook grading",
        anchor=Anchor(type="hash", content_hash="sha256:x", byte_range=(0, 5)),
        created_by="agent", created_at=now_iso(),
    )
    append_entry(repo, e)
    block = build_block(repo, "src/m.py", src)
    assert "↳ ask: build it" in block
    assert "re: proposal: add rationale grading" in block


# ── anchor ladder ──────────────────────────────────────────────────────────

PY_SOURCE = b"""\
def foo(x):
    return x + 1

class Bar:
    def baz(self):
        return 42
"""


def test_python_defs_finds_nested() -> None:
    defs = {p for p, _ in python_defs(PY_SOURCE)}
    assert "foo" in defs
    assert "Bar" in defs
    assert "Bar.baz" in defs


def test_make_anchor_prefers_ast_for_python() -> None:
    i = PY_SOURCE.index(b"return x + 1")
    a = make_anchor("m.py", PY_SOURCE, (i, i + len(b"return x + 1")))
    assert a.type == "ast"
    assert a.node_path == "foo"


def test_make_anchor_falls_back_to_hash_for_nonpython() -> None:
    src = b"line1\nline2\nline3\n"
    a = make_anchor("readme.txt", src, (0, 5))
    assert a.type == "hash"


def test_resolve_ok_after_no_change() -> None:
    i = PY_SOURCE.index(b"return x + 1")
    a = make_anchor("m.py", PY_SOURCE, (i, i + len(b"return x + 1")))
    r = resolve(a, PY_SOURCE)
    assert r["status"] == "ok"


def test_resolve_ast_after_body_edit_is_drifted_not_orphaned() -> None:
    i = PY_SOURCE.index(b"return x + 1")
    a = make_anchor("m.py", PY_SOURCE, (i, i + len(b"return x + 1")))
    edited = PY_SOURCE.replace(b"return x + 1", b"return x + 99")
    r = resolve(a, edited)
    assert r["status"] == "drifted"
    assert r["byte_range"] is not None
    assert b"def foo" in edited[r["byte_range"][0] : r["byte_range"][0] + 20]


def test_resolve_orphaned_when_symbol_removed() -> None:
    i = PY_SOURCE.index(b"return x + 1")
    a = make_anchor("m.py", PY_SOURCE, (i, i + len(b"return x + 1")))
    stripped = b"class Bar:\n    def baz(self):\n        return 42\n"
    r = resolve(a, stripped)
    assert r["status"] == "orphaned"
    assert r["byte_range"] is None


def test_resolve_hash_recovers_after_move() -> None:
    src = b"one\n\ntwo\n\nthree\n"
    a = make_anchor("t.txt", src, (0, 3))
    moved = b"prefix\n\none\n\ntwo\n"
    r = resolve(a, moved)
    assert r["status"] == "drifted"
    assert moved[r["byte_range"][0]:r["byte_range"][1]] == b"one"


# ── normalization / revert ─────────────────────────────────────────────────

def test_normalize_collapses_inter_token_ws() -> None:
    assert normalize("x =    1") == normalize("x = 1")


def test_revert_detection_fires_on_reintroduction(repo: Path) -> None:
    file_rel = "src/m.py"
    pid = prompt_id()
    body = "print('hello')"
    e1 = Entry(
        id=entry_id(), prompt_id=pid, kind="decision", file=file_rel,
        text="add greeting", anchor=Anchor(type="file"),
        created_by="harness", created_at=now_iso(),
        normalized_hash=normalized_hash(body),
    )
    e2 = Entry(
        id=entry_id(), prompt_id=pid, kind="decision", file=file_rel,
        text="remove greeting", anchor=Anchor(type="file"),
        created_by="harness", created_at=now_iso(),
        supersedes=[e1.id],
    )
    append_entry(repo, e1)
    append_entry(repo, e2)
    hits = detect_reintroduction(repo, file_rel, [body])
    assert len(hits) == 1
    assert hits[0].id == e1.id


def test_revert_detection_no_false_positive_without_supersede(repo: Path) -> None:
    file_rel = "src/m.py"
    e1 = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="decision", file=file_rel,
        text="add greeting", anchor=Anchor(type="file"),
        created_by="harness", created_at=now_iso(),
        normalized_hash=normalized_hash("print('hello')"),
    )
    append_entry(repo, e1)
    assert detect_reintroduction(repo, file_rel, ["print('hello')"]) == []


def test_find_active_reverted_overlaps_range(repo: Path) -> None:
    file_rel = "src/m.py"
    rev = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="reverted", file=file_rel,
        text="don't put this back", anchor=Anchor(type="hash", byte_range=(10, 40)),
        created_by="harness", created_at=now_iso(),
    )
    append_entry(repo, rev)
    assert [e.id for e in find_active_reverted_on_range(repo, file_rel, (30, 50))] == [rev.id]
    assert find_active_reverted_on_range(repo, file_rel, (100, 120)) == []
    assert find_active_reverted_on_range(repo, file_rel, None) == []


# ── injection block ────────────────────────────────────────────────────────

def test_build_block_empty_when_no_entries(repo: Path) -> None:
    assert build_block(repo, "src/nope.py", b"whatever") == ""


def test_build_block_ranks_reverted_first(repo: Path) -> None:
    file_rel = "src/m.py"
    src = b"x = 1\n"
    dec = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="decision", file=file_rel,
        text="normal decision", anchor=Anchor(type="hash", content_hash="sha256:x", byte_range=(0, 5)),
        created_by="h", created_at="2026-01-01T00:00:00Z",
    )
    rev = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="reverted", file=file_rel,
        text="do not reintroduce", anchor=Anchor(type="hash", content_hash="sha256:y", byte_range=(0, 5)),
        created_by="h", created_at="2026-01-02T00:00:00Z",
    )
    append_entry(repo, dec)
    append_entry(repo, rev)
    block = build_block(repo, file_rel, src)
    assert block.index("do not reintroduce") < block.index("normal decision")


def test_build_block_respects_budget(repo: Path) -> None:
    file_rel = "src/m.py"
    src = b"z"
    long_text = "x" * 500
    for _ in range(50):
        append_entry(repo, Entry(
            id=entry_id(), prompt_id=prompt_id(), kind="decision", file=file_rel,
            text=long_text, anchor=Anchor(type="file"),
            created_by="h", created_at=now_iso(),
        ))
    block = build_block(repo, file_rel, src)
    assert len(block) <= 2200
    assert "more" in block


# ── hooks ──────────────────────────────────────────────────────────────────

def test_pre_edit_allows_without_rationale(repo: Path) -> None:
    """v2 restructure: pre-hook no longer enforces rationale; post-hook records
    it (or marks it missing) after the tool has run."""
    (repo / "a.py").write_text("x = 1\n")
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repo / "a.py"), "old_string": "x = 1", "new_string": "x = 2"},
        "messages": [{"role": "assistant", "content": "just doing the thing"}],
    }
    result = handle_pre_tool_use(payload)
    assert result["decision"] == "allow"


def test_pre_edit_allows_with_or_without_rationale_tag(repo: Path) -> None:
    (repo / "a.py").write_text("x = 1\n")
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repo / "a.py"), "old_string": "x = 1", "new_string": "x = 2"},
        "messages": [{"role": "assistant", "content": "<nit-rationale>bump to two</nit-rationale>"}],
    }
    result = handle_pre_tool_use(payload)
    assert result["decision"] == "allow"


def test_pre_edit_blocks_reverted_range_without_override(repo: Path) -> None:
    (repo / "a.py").write_text("x = 1\n")
    src = (repo / "a.py").read_bytes()
    old = "x = 1"
    i = src.find(old.encode())
    rev = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="reverted", file="a.py",
        text="stop putting x=1 back", anchor=Anchor(type="hash", byte_range=(i, i + len(old))),
        created_by="harness", created_at=now_iso(),
    )
    append_entry(repo, rev)
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repo / "a.py"), "old_string": old, "new_string": "x = 1  # again"},
        "messages": [{"role": "assistant", "content": "<nit-rationale>fine reason</nit-rationale>"}],
    }
    result = handle_pre_tool_use(payload)
    assert result["decision"] == "block"
    assert "previously reverted" in result["reason"]
    assert "nit.override" in result["reason"]


def test_pre_edit_reverted_range_unblocked_by_supersede(repo: Path) -> None:
    """Override flow: a decision entry whose `supersedes` includes the revert id
    removes it from the active-revert set, unblocking the range. This is what
    the MCP `nit.override` tool writes."""
    (repo / "a.py").write_text("x = 1\n")
    src = (repo / "a.py").read_bytes()
    old = "x = 1"
    i = src.find(old.encode())
    rev = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="reverted", file="a.py",
        text="stop", anchor=Anchor(type="hash", byte_range=(i, i + len(old))),
        created_by="harness", created_at=now_iso(),
    )
    append_entry(repo, rev)
    override_decision = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="decision", file="a.py",
        text="override: compliance requires it now",
        anchor=Anchor(type="file"),
        created_by="agent", created_at=now_iso(),
        rationale_source="user", supersedes=[rev.id],
    )
    append_entry(repo, override_decision)
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repo / "a.py"), "old_string": old, "new_string": "x = 1  # again"},
    }
    result = handle_pre_tool_use(payload)
    assert result["decision"] == "allow"


def test_post_edit_writes_decision(repo: Path) -> None:
    (repo / "a.py").write_text("def foo():\n    return 2\n")
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repo / "a.py"), "old_string": "return 1", "new_string": "return 2"},
        "messages": [
            {"role": "user", "content": "bump return to 2"},
            {"role": "assistant", "content": "<nit-rationale>callers expect 2 now</nit-rationale>"},
        ],
        "tool_response": {"is_error": False},
    }
    handle_post_tool_use(payload)
    entries = entries_for_file(repo, "a.py")
    assert len(entries) == 1
    assert entries[0].kind == "decision"
    assert entries[0].text == "callers expect 2 now"
    assert entries[0].rationale_source == "user"
    assert entries[0].anchor.type == "ast"
    assert entries[0].anchor.node_path == "foo"


def test_post_edit_marks_missing_rationale(repo: Path) -> None:
    (repo / "a.py").write_text("def foo():\n    return 2\n")
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repo / "a.py"), "old_string": "return 1", "new_string": "return 2"},
        "messages": [{"role": "assistant", "content": "no tag here"}],
        "tool_response": {"is_error": False},
    }
    handle_post_tool_use(payload)
    entries = entries_for_file(repo, "a.py")
    assert len(entries) == 1
    assert entries[0].rationale_source == "missing"
    assert entries[0].text == "(no rationale captured)"
