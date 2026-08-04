"""Extra hook coverage: cli_entry, malformed payload, revert reintroduction path."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from nit.hooks import (
    _assistant_before_last_user,
    _coerce_payload,
    _grade_rationale,
    _identifier_for_edit,
    _last_role_text_from_transcript,
    _read_transcript,
    _text_from_content,
    cli_entry,
    handle_post_tool_use,
    handle_pre_tool_use,
)
from nit.ids import entry_id, prompt_id
from nit.models import Anchor, Entry, now_iso
from nit.paths import entries_dir, prompts_dir
from nit.store import append_entry, entries_for_file


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".nit").mkdir()
    entries_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    prompts_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_grade_rationale_missing() -> None:
    grade, note = _grade_rationale("missing", "(no rationale captured)")
    assert grade == "missing"
    assert "no <nit-rationale>" in note


def test_grade_rationale_vague_too_short() -> None:
    grade, _ = _grade_rationale("user", "fix bug")
    assert grade == "vague"


def test_grade_rationale_vague_generic_starter() -> None:
    grade, _ = _grade_rationale("user", "update the file to be correct")
    assert grade == "vague"


def test_grade_rationale_ok() -> None:
    grade, note = _grade_rationale("user", "callers depend on non-null return since PR #123")
    assert grade == "ok"
    assert note == ""


def test_identifier_uses_node_path_then_line_then_file() -> None:
    src = b"def foo():\n    return 1\n"
    assert _identifier_for_edit(Anchor(type="ast", node_path="foo"), src) == "foo"
    assert _identifier_for_edit(Anchor(type="hash", byte_range=(11, 22)), src) == "L2"
    assert _identifier_for_edit(Anchor(type="file"), src) == "file"


def test_assistant_before_last_user_gives_referent() -> None:
    rows = [
        {"role": "user", "content": "how should we do X?"},
        {"role": "assistant", "content": "here's a plan: A, B, C"},
        {"role": "user", "content": "build it"},
    ]
    assert _assistant_before_last_user(rows) == "here's a plan: A, B, C"


def test_assistant_before_last_user_handles_nested_message_shape() -> None:
    rows = [
        {"type": "user", "message": {"role": "user", "content": "?"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"text": "the plan"}]}},
        {"type": "user", "message": {"role": "user", "content": "yes"}},
    ]
    assert _assistant_before_last_user(rows) == "the plan"


def test_assistant_before_last_user_empty_when_no_prior() -> None:
    rows = [{"role": "user", "content": "first thing i said"}]
    assert _assistant_before_last_user(rows) == ""


def test_current_prompt_saves_context_from_transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nit.hooks import _current_prompt_id
    from nit.store import load_prompt

    (tmp_path / ".git").mkdir()
    (tmp_path / ".nit" / "prompts").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps({"role": "user", "content": "how should we improve nit?"}) + "\n"
        + json.dumps({"role": "assistant", "content": "proposal: add grading + backfill tool"}) + "\n"
        + json.dumps({"role": "user", "content": "build it"}) + "\n"
    )
    pid = _current_prompt_id(tmp_path, {"transcript_path": str(transcript)})
    p = load_prompt(tmp_path, pid)
    assert p is not None
    assert p.text == "build it"
    assert p.context is not None
    assert "grading + backfill" in p.context


def test_post_hook_returns_grade_feedback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".nit" / "entries").mkdir(parents=True)
    (tmp_path / ".nit" / "prompts").mkdir(parents=True)
    (tmp_path / "a.py").write_text("def foo():\n    return 2\n")
    monkeypatch.chdir(tmp_path)

    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(tmp_path / "a.py"),
                       "old_string": "return 1", "new_string": "return 2"},
        "messages": [{"role": "assistant", "content": "no tag"}],
        "tool_response": {"is_error": False},
    }
    result = handle_post_tool_use(payload)
    assert result["decision"] == "allow"
    ctx = result["additional_context"]
    assert "⚠" in ctx
    assert "nit.backfill_rationale" in ctx
    assert "foo" in ctx


def test_text_from_content_str_and_list() -> None:
    assert _text_from_content("plain") == "plain"
    assert _text_from_content([{"text": "a"}, {"text": "b"}, {"nope": 1}]) == "a\nb"
    assert _text_from_content(None) == ""


def test_read_transcript_missing_file() -> None:
    assert _read_transcript("/nonexistent/path.jsonl") == []


def test_read_transcript_skips_bad_lines(tmp_path: Path) -> None:
    p = tmp_path / "t.jsonl"
    p.write_text('{"role":"user","content":"hi"}\nnot json\n{"role":"assistant","content":"ok"}\n')
    rows = _read_transcript(str(p))
    assert len(rows) == 2
    assert rows[1]["role"] == "assistant"


def test_last_role_text_handles_flat_and_nested() -> None:
    rows = [
        {"role": "user", "content": "first"},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"text": "hello"}]}},
        {"role": "user", "content": "second"},
    ]
    assert _last_role_text_from_transcript(rows, "user") == "second"
    assert _last_role_text_from_transcript(rows, "assistant") == "hello"
    assert _last_role_text_from_transcript(rows, "system") == ""


def test_pre_edit_reads_rationale_from_transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".nit").mkdir()
    (tmp_path / ".nit" / "entries").mkdir()
    (tmp_path / ".nit" / "prompts").mkdir()
    (tmp_path / "a.py").write_text("x = 1\n")
    monkeypatch.chdir(tmp_path)

    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps({"role": "user", "content": "change it"}) + "\n"
        + json.dumps({"role": "assistant", "content": [
            {"type": "text", "text": "sure, <nit-rationale>because tests</nit-rationale>"}
        ]}) + "\n"
    )
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(tmp_path / "a.py"), "old_string": "x = 1", "new_string": "x = 2"},
        "transcript_path": str(transcript),
    }
    result = handle_pre_tool_use(payload)
    assert result["decision"] == "allow"


def test_coerce_payload_handles_non_dict() -> None:
    assert _coerce_payload("not a dict") == {}
    assert _coerce_payload(None) == {}


def test_coerce_payload_drops_bad_message_types() -> None:
    out = _coerce_payload({"messages": ["str-not-dict", {"role": "user"}, 42]})
    assert out["messages"] == [{"role": "user"}]


def test_handle_pre_ignores_unrelated_tools(repo: Path) -> None:
    assert handle_pre_tool_use({"tool_name": "Bash", "tool_input": {}})["decision"] == "allow"


def test_handle_post_ignores_errors(repo: Path) -> None:
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repo / "x.py")},
        "tool_response": {"is_error": True},
    }
    assert handle_post_tool_use(payload)["decision"] == "allow"


def test_cli_entry_pre_reads_stdin(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    cli_entry("pre")
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "allow"


def test_cli_entry_handles_bad_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("not-json{"))
    cli_entry("post")
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "allow"


def test_cli_entry_unknown_kind(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    cli_entry("weird")
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "allow"


def test_post_write_records_reverted_when_reintroduced(repo: Path) -> None:
    file_rel = "src/m.py"
    body = "return 1"
    prior = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="decision", file=file_rel,
        text="original impl", anchor=Anchor(type="file"),
        created_by="h", created_at=now_iso(),
        normalized_hash=__import__("nit.anchor", fromlist=["normalized_hash"]).normalized_hash(body),
    )
    supersede = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="decision", file=file_rel,
        text="removed it", anchor=Anchor(type="file"),
        created_by="h", created_at=now_iso(),
        supersedes=[prior.id],
    )
    append_entry(repo, prior)
    append_entry(repo, supersede)
    src_file = repo / file_rel
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text(f"def foo():\n    {body}\n")

    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(src_file), "old_string": "pass", "new_string": body},
        "messages": [
            {"role": "user", "content": "put it back"},
            {"role": "assistant", "content": "<nit-rationale>ok because reasons</nit-rationale>"},
        ],
        "tool_response": {"is_error": False},
    }
    handle_post_tool_use(payload)
    kinds = [e.kind for e in entries_for_file(repo, file_rel)]
    assert "reverted" in kinds
