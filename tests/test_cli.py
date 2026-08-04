"""Tests for the v2 CLI: init, metrics, migrate, show, find."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nit.cli import main
from nit.ids import entry_id, prompt_id
from nit.models import Anchor, Entry, now_iso
from nit.paths import SCHEMA_VERSION, config_path, metrics_path
from nit.store import append_entry


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_init_creates_layout_and_config(repo: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["init"])
    assert result.exit_code == 0, result.output
    assert (repo / ".nit" / "entries").is_dir()
    assert (repo / ".nit" / "prompts").is_dir()
    cfg = json.loads(config_path(repo).read_text())
    assert cfg["schema_version"] == SCHEMA_VERSION


def test_migrate_is_idempotent(repo: Path) -> None:
    runner = CliRunner()
    runner.invoke(main, ["init"])
    result = runner.invoke(main, ["migrate"])
    assert result.exit_code == 0
    assert "already at schema_version" in result.output


def test_migrate_upgrades_missing_version(repo: Path) -> None:
    (repo / ".nit").mkdir()
    config_path(repo).write_text("{}")
    runner = CliRunner()
    result = runner.invoke(main, ["migrate"])
    assert result.exit_code == 0
    assert f"→ {SCHEMA_VERSION}" in result.output
    cfg = json.loads(config_path(repo).read_text())
    assert cfg["schema_version"] == SCHEMA_VERSION


def test_migrate_rejects_newer_schema(repo: Path) -> None:
    (repo / ".nit").mkdir()
    config_path(repo).write_text(json.dumps({"schema_version": SCHEMA_VERSION + 5}))
    runner = CliRunner()
    result = runner.invoke(main, ["migrate"])
    assert result.exit_code != 0
    assert "newer than this nit" in result.output


def test_metrics_no_file(repo: Path) -> None:
    (repo / ".nit").mkdir()
    runner = CliRunner()
    result = runner.invoke(main, ["metrics"])
    assert result.exit_code == 0
    assert "no metrics recorded" in result.output


def test_metrics_summarizes_events(repo: Path) -> None:
    (repo / ".nit").mkdir()
    p = metrics_path(repo)
    p.write_text(
        json.dumps({"at": "2026-01-01T00:00:00Z", "event": "edit_blocked"}) + "\n"
        + json.dumps({"at": "2026-01-02T00:00:00Z", "event": "edit_blocked"}) + "\n"
        + json.dumps({"at": "2026-01-03T00:00:00Z", "event": "override_accepted"}) + "\n"
    )
    runner = CliRunner()
    result = runner.invoke(main, ["metrics"])
    assert result.exit_code == 0
    parsed = json.loads(result.output)
    assert parsed["total"] == 3
    assert parsed["by_event"]["edit_blocked"] == 2
    assert parsed["by_event"]["override_accepted"] == 1


def test_metrics_since_filter(repo: Path) -> None:
    (repo / ".nit").mkdir()
    p = metrics_path(repo)
    p.write_text(
        json.dumps({"at": "2026-01-01T00:00:00Z", "event": "a"}) + "\n"
        + json.dumps({"at": "2026-06-01T00:00:00Z", "event": "b"}) + "\n"
    )
    runner = CliRunner()
    result = runner.invoke(main, ["metrics", "--since", "2026-03-01T00:00:00Z"])
    assert result.exit_code == 0
    parsed = json.loads(result.output)
    assert parsed["total"] == 1
    assert parsed["by_event"] == {"b": 1}


def test_show_and_find_smoke(repo: Path) -> None:
    (repo / ".nit" / "entries").mkdir(parents=True)
    (repo / ".nit" / "prompts").mkdir(parents=True)
    e = Entry(
        id=entry_id(), prompt_id=prompt_id(), kind="decision", file="src/x.py",
        text="unique-marker-abc", anchor=Anchor(type="file"),
        created_by="h", created_at=now_iso(),
    )
    append_entry(repo, e)
    runner = CliRunner()
    result = runner.invoke(main, ["show", "src/x.py"])
    assert result.exit_code == 0
    assert "unique-marker-abc" in result.output

    result = runner.invoke(main, ["find", "unique-marker"])
    assert result.exit_code == 0
    assert e.id in result.output
