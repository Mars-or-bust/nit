"""Tests for the v2 MCP server surface."""
from __future__ import annotations

from pathlib import Path

import pytest

from nit.ids import entry_id, prompt_id
from nit.mcp_server import _dispatch, _tool_defs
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


def test_tool_defs_expose_expected_surface() -> None:
    names = {t["name"] for t in _tool_defs()}
    assert names == {"nit.override", "nit.backfill_rationale"}


def test_tool_defs_require_file_and_justification() -> None:
    override = next(t for t in _tool_defs() if t["name"] == "nit.override")
    schema = override["inputSchema"]
    assert set(schema["required"]) == {"file", "justification"}
    assert schema["properties"]["justification"]["minLength"] == 1


def test_backfill_tool_schema() -> None:
    bf = next(t for t in _tool_defs() if t["name"] == "nit.backfill_rationale")
    schema = bf["inputSchema"]
    assert set(schema["required"]) == {"entry_id", "rationale"}
    assert schema["properties"]["rationale"]["minLength"] == 20


def test_override_records_entry(repo: Path) -> None:
    result = _dispatch("nit.override", {
        "file": "src/a.py",
        "justification": "compliance requires this",
        "prior_entry_ids": ["nit_prev1", "nit_prev2"],
    })
    assert result["ok"] is True
    assert result["entry_id"].startswith("nit_")

    entries = entries_for_file(repo, "src/a.py")
    assert len(entries) == 1
    e = entries[0]
    assert e.kind == "decision"
    assert "compliance requires this" in e.text
    assert e.rationale_source == "user"
    assert e.supersedes == ["nit_prev1", "nit_prev2"]


def test_override_writes_metric(repo: Path) -> None:
    _dispatch("nit.override", {"file": "src/a.py", "justification": "x"})
    metrics_file = repo / ".nit" / "metrics.jsonl"
    assert metrics_file.exists()
    assert "override_accepted" in metrics_file.read_text()


def test_dispatch_unknown_tool_raises(repo: Path) -> None:
    with pytest.raises(ValueError, match="unknown tool"):
        _dispatch("nit.record", {})


def test_backfill_rationale_appends_superseding_decision(repo: Path) -> None:
    original = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="decision", file="src/a.py",
        text="(no rationale captured)", anchor=Anchor(type="file"),
        created_by="harness", created_at=now_iso(), rationale_source="missing",
    )
    append_entry(repo, original)

    result = _dispatch("nit.backfill_rationale", {
        "entry_id": original.id,
        "rationale": "callers depend on parse_url returning None for empty input since PR #123",
    })
    assert result["ok"] is True
    assert result["superseded"] == original.id
    assert result["entry_id"].startswith("nit_")

    entries = entries_for_file(repo, "src/a.py")
    assert len(entries) == 2
    backfilled = entries[1]
    assert backfilled.supersedes == [original.id]
    assert backfilled.rationale_source == "user"
    assert "parse_url" in backfilled.text
    assert backfilled.anchor.type == original.anchor.type


def test_backfill_unknown_entry_raises(repo: Path) -> None:
    with pytest.raises(ValueError, match="entry not found"):
        _dispatch("nit.backfill_rationale", {
            "entry_id": "nit_doesnotexist",
            "rationale": "x" * 30,
        })


def test_override_missing_file_raises(repo: Path) -> None:
    with pytest.raises(KeyError):
        _dispatch("nit.override", {"justification": "x"})
