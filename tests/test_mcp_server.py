"""Tests for the v2 MCP server surface."""
from __future__ import annotations

from pathlib import Path

import pytest

from nit.mcp_server import _dispatch, _tool_defs
from nit.paths import entries_dir, prompts_dir
from nit.store import entries_for_file


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".nit").mkdir()
    entries_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    prompts_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_tool_defs_only_expose_override() -> None:
    names = {t["name"] for t in _tool_defs()}
    assert names == {"nit.override"}


def test_tool_defs_require_file_and_justification() -> None:
    (tool,) = _tool_defs()
    schema = tool["inputSchema"]
    assert set(schema["required"]) == {"file", "justification"}
    assert schema["properties"]["justification"]["minLength"] == 1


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


def test_override_missing_file_raises(repo: Path) -> None:
    with pytest.raises(KeyError):
        _dispatch("nit.override", {"justification": "x"})
