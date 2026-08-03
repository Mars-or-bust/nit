"""End-to-end tests for nit: sessions, verbatim invariant, explain, find, confirm,
status derivation, and post-commit hook (rename/delete)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from nit import api, index as index_mod, store
from nit.config import write_default_config
from nit.hooks import run_post_commit


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "T"], check=True)
    (root / ".nit").mkdir()
    (root / ".nit" / "sessions").mkdir()
    write_default_config(root)
    return root


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True)


HUMAN = {"kind": "human", "id": "user@example.com"}
AGENT = {"kind": "agent", "id": "claude-opus-4-7"}


def test_session_start_and_verbatim(repo: Path) -> None:
    sess = api.session_start(
        repo, "Add rate limiting to login and a password strength check", HUMAN
    )
    assert sess.id.startswith("sess_")

    # human entry: verbatim must be a substring of the utterance
    e = api.record(
        repo,
        session_id_=sess.id,
        text="Add rate limiting to login",
        text_source="verbatim",
        created_by=HUMAN,
    )
    assert e.id.startswith("nit_")

    # non-substring is rejected
    with pytest.raises(api.ApiError):
        api.record(
            repo,
            session_id_=sess.id,
            text="Add SSO",  # not in utterance
            text_source="verbatim",
            created_by=HUMAN,
        )


def test_agent_record_with_anchor_and_explain(repo: Path) -> None:
    (repo / "src").mkdir()
    src = repo / "src" / "app.py"
    src.write_text("def foo():\n    return 1\n\ndef bar():\n    return 2\n")
    sess = api.session_start(repo, "Add foo function", HUMAN)
    top = api.record(
        repo, session_id_=sess.id, text="Add foo function", text_source="verbatim", created_by=HUMAN
    )
    sub = api.record(
        repo,
        session_id_=sess.id,
        text="implemented foo() returning constant 1",
        text_source="authored",
        created_by=AGENT,
        anchor={"file": "src/app.py", "range": {"start": 1, "end": 2}},
        parent_id=top.id,
    )
    assert sub.anchor is not None and sub.anchor.content_hash.startswith("sha256:")

    out = api.explain(repo, "src/app.py", 1, 2)
    assert out["chain"], out
    assert out["chain"][0]["status"] == "canonical"
    # parent walk should include the top-level human entry
    parents = out["chain"][0]["parents"]
    assert parents and parents[0]["id"] == top.id


def test_cross_session_parent_rejected(repo: Path) -> None:
    s1 = api.session_start(repo, "one", HUMAN)
    s2 = api.session_start(repo, "two", HUMAN)
    p = api.record(
        repo, session_id_=s1.id, text="one", text_source="verbatim", created_by=HUMAN
    )
    with pytest.raises(api.ApiError):
        api.record(
            repo,
            session_id_=s2.id,
            text="two",
            text_source="verbatim",
            created_by=HUMAN,
            parent_id=p.id,
        )


def test_confirm_flow(repo: Path) -> None:
    (repo / "f.py").write_text("x = 1\ny = 2\n")
    sess = api.session_start(repo, "use sliding window. yes, use sliding window", HUMAN)
    agent_entry = api.record(
        repo,
        session_id_=sess.id,
        text="proposal: use sliding window rate limiter",
        text_source="authored",
        created_by=AGENT,
        anchor={"file": "f.py", "range": {"start": 1, "end": 2}},
    )
    confirmed = api.confirm(
        repo, agent_entry.id, sess.id, "yes, use sliding window"
    )
    assert confirmed.confirmed_by is not None
    assert confirmed.confirmed_by.utterance_span == "yes, use sliding window"

    # set-once
    with pytest.raises(api.ApiError):
        api.confirm(repo, agent_entry.id, sess.id, "yes, use sliding window")


def test_confirm_rejects_non_verbatim_and_non_agent(repo: Path) -> None:
    (repo / "f.py").write_text("x = 1\n")
    sess = api.session_start(repo, "only this text", HUMAN)
    human_entry = api.record(
        repo,
        session_id_=sess.id,
        text="only this text",
        text_source="verbatim",
        created_by=HUMAN,
        anchor={"file": "f.py", "range": {"start": 1, "end": 1}},
    )
    with pytest.raises(api.ApiError):
        api.confirm(repo, human_entry.id, sess.id, "only this text")

    agent_entry = api.record(
        repo,
        session_id_=sess.id,
        text="proposal",
        text_source="authored",
        created_by=AGENT,
        anchor={"file": "f.py", "range": {"start": 1, "end": 1}},
    )
    with pytest.raises(api.ApiError):
        api.confirm(repo, agent_entry.id, sess.id, "not in utterance")


def test_status_derivation_supersedes_and_confirmed_precedence(repo: Path) -> None:
    (repo / "f.py").write_text("a\nb\nc\n")
    sess = api.session_start(repo, "confirmed", HUMAN)
    old = api.record(
        repo,
        session_id_=sess.id,
        text="old approach",
        text_source="authored",
        created_by=AGENT,
        anchor={"file": "f.py", "range": {"start": 1, "end": 3}},
    )
    api.confirm(repo, old.id, sess.id, "confirmed")

    # A later *unconfirmed* agent decision conflicting with a confirmed entry
    # should not silently supersede it.
    new = api.record(
        repo,
        session_id_=sess.id,
        text="new approach",
        text_source="authored",
        created_by=AGENT,
        anchor={"file": "f.py", "range": {"start": 1, "end": 3}},
    )
    out = api.explain(repo, "f.py", 1, 3)
    statuses = {c["entry"]["id"]: c["status"] for c in out["chain"]}
    assert statuses[old.id] == "canonical"
    assert statuses[new.id] == "canonical"  # not superseding a confirmed peer

    # Explicit supersedes overrides
    _ = api.record(
        repo,
        session_id_=sess.id,
        text="explicit replacement",
        text_source="authored",
        created_by=AGENT,
        anchor={"file": "f.py", "range": {"start": 1, "end": 3}},
        supersedes=[old.id],
    )
    out2 = api.explain(repo, "f.py", 1, 3)
    statuses2 = {c["entry"]["id"]: c["status"] for c in out2["chain"]}
    assert statuses2[old.id] == "superseded"


def test_find_substring_and_filter(repo: Path) -> None:
    (repo / "a.py").write_text("aaa\n")
    sess = api.session_start(repo, "matchme in utterance", HUMAN)
    api.record(
        repo,
        session_id_=sess.id,
        text="matchme in utterance",
        text_source="verbatim",
        created_by=HUMAN,
        anchor={"file": "a.py", "range": {"start": 1, "end": 1}},
    )
    api.record(
        repo,
        session_id_=sess.id,
        text="some agent commentary about matchme",
        text_source="authored",
        created_by=AGENT,
        anchor={"file": "a.py", "range": {"start": 1, "end": 1}},
    )
    all_hits = api.find(repo, "matchme")
    assert len(all_hits) == 2
    only_human = api.find(repo, "matchme", author_kind="human")
    assert len(only_human) == 1
    assert only_human[0]["created_by"]["kind"] == "human"


def test_session_append_extends_corpus(repo: Path) -> None:
    sess = api.session_start(repo, "first message", HUMAN)
    with pytest.raises(api.ApiError):
        api.record(
            repo,
            session_id_=sess.id,
            text="second bit",
            text_source="verbatim",
            created_by=HUMAN,
        )
    api.session_append(repo, sess.id, "second bit added later", HUMAN)
    e = api.record(
        repo,
        session_id_=sess.id,
        text="second bit",
        text_source="verbatim",
        created_by=HUMAN,
    )
    assert e.session_id == sess.id


def test_post_commit_stamps_and_rename(repo: Path) -> None:
    src = repo / "app.py"
    src.write_text("line1\nline2\n")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "init")

    sess = api.session_start(repo, "app change", HUMAN)
    api.record(
        repo,
        session_id_=sess.id,
        text="app change",
        text_source="verbatim",
        created_by=HUMAN,
        anchor={"file": "app.py", "range": {"start": 1, "end": 2}},
    )
    # Add the sidecar and session to git so subsequent commits touch source only
    _git(repo, "add", ".nit")
    _git(repo, "commit", "-q", "-m", "nit")

    res = run_post_commit(repo)
    assert res["head"]
    # entry should now have introduced_at_commit and anchor.commit_snapshot set
    entries = store.iter_entries_for_file(repo, "app.py")
    assert entries and entries[0].anchor.commit_snapshot == res["head"]

    # Rename the source file via git mv
    _git(repo, "mv", "app.py", "renamed.py")
    _git(repo, "commit", "-q", "-m", "rename")
    run_post_commit(repo)
    # sidecar should have moved and entries retargeted
    old_sc = repo / ".nit" / "app.py.jsonl"
    new_sc = repo / ".nit" / "renamed.py.jsonl"
    assert not old_sc.exists()
    assert new_sc.exists()
    entries = store.read_sidecar(new_sc)
    assert entries and entries[0].anchor.file == "renamed.py"


def test_post_commit_delete_orphans(repo: Path) -> None:
    src = repo / "gone.py"
    src.write_text("x\n")
    _git(repo, "add", "gone.py")
    _git(repo, "commit", "-q", "-m", "init")
    sess = api.session_start(repo, "orphan this", HUMAN)
    api.record(
        repo,
        session_id_=sess.id,
        text="orphan this",
        text_source="verbatim",
        created_by=HUMAN,
        anchor={"file": "gone.py", "range": {"start": 1, "end": 1}},
    )
    _git(repo, "add", ".nit")
    _git(repo, "commit", "-q", "-m", "nit")
    src.unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "delete")
    run_post_commit(repo)
    entries = store.iter_entries_for_file(repo, "gone.py")
    assert entries and entries[0].orphaned is True


def test_drifted_anchor_updates_range(repo: Path) -> None:
    src = repo / "d.py"
    src.write_text("A\nB\nC\n")
    _git(repo, "add", "d.py")
    _git(repo, "commit", "-q", "-m", "init")
    sess = api.session_start(repo, "drift", HUMAN)
    api.record(
        repo,
        session_id_=sess.id,
        text="drift",
        text_source="verbatim",
        created_by=HUMAN,
        anchor={"file": "d.py", "range": {"start": 2, "end": 2}},
    )
    _git(repo, "add", ".nit")
    _git(repo, "commit", "-q", "-m", "nit")
    src.write_text("prelude\nA\nB\nC\n")  # B moved from 2 to 3
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "shift")
    run_post_commit(repo)
    entries = store.iter_entries_for_file(repo, "d.py")
    assert entries and entries[0].anchor.range == {"start": 3, "end": 3}
    assert entries[0].orphaned is False
