"""Extra hook coverage: cli_entry, malformed payload, revert reintroduction path."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from nit.hooks import (
    _coerce_payload,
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
        "tool_result": {"is_error": True},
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
            {"role": "assistant", "content": "<nit-override>ok because reasons</nit-override>"},
        ],
        "tool_result": {"is_error": False},
    }
    handle_post_tool_use(payload)
    kinds = [e.kind for e in entries_for_file(repo, file_rel)]
    assert "reverted" in kinds
