"""nit doctor / fsck: validate invariants and report drift/orphans."""
from __future__ import annotations

import json
from pathlib import Path

from . import anchor as anchor_mod
from . import store
from .paths import nit_dir


def run(repo_root: Path) -> list[dict]:
    findings: list[dict] = []
    session_ids: set[str] = set()
    sessions: dict[str, "object"] = {}
    for sess in store.iter_sessions(repo_root):
        session_ids.add(sess.id)
        sessions[sess.id] = sess

    entries_by_id: dict[str, object] = {}
    un_root = repo_root / ".nit" / "unanchored"
    sidecar_iter = list(store.iter_all_sidecars(repo_root))
    if un_root.exists():
        sidecar_iter += list(un_root.glob("*.jsonl"))
    for sc in sidecar_iter:
        try:
            entries = store.read_sidecar(sc)
        except Exception as ex:
            findings.append({"kind": "malformed_sidecar", "path": str(sc), "error": str(ex)})
            continue
        for e in entries:
            entries_by_id[e.id] = e

            # verbatim invariant
            if e.created_by.kind == "human":
                if e.text_source != "verbatim":
                    findings.append(
                        {"kind": "human_not_verbatim", "entry_id": e.id, "file": e.anchor.file if e.anchor else None}
                    )
                else:
                    sess = sessions.get(e.session_id)
                    if sess is None:
                        findings.append(
                            {"kind": "unknown_session", "entry_id": e.id, "session_id": e.session_id}
                        )
                    elif e.text not in sess.corpus():
                        findings.append(
                            {"kind": "verbatim_text_missing", "entry_id": e.id}
                        )

            # anchor resolution
            if e.anchor is not None:
                ftext = anchor_mod.read_file_text(repo_root, e.anchor.file)
                res = anchor_mod.resolve_anchor(e.anchor, ftext)
                if res["status"] == "orphaned" and not e.orphaned:
                    findings.append(
                        {"kind": "unmarked_orphan", "entry_id": e.id, "file": e.anchor.file}
                    )
                elif res["status"] == "drifted":
                    findings.append(
                        {
                            "kind": "drift_unstamped",
                            "entry_id": e.id,
                            "file": e.anchor.file,
                            "current_range": res["range"],
                            "recorded_range": e.anchor.range,
                        }
                    )

    # cross-session parenting and dangling references
    for e in entries_by_id.values():
        if e.parent_id and e.parent_id not in entries_by_id:
            findings.append({"kind": "dangling_parent", "entry_id": e.id, "parent_id": e.parent_id})
        elif e.parent_id:
            parent = entries_by_id[e.parent_id]
            if parent.session_id != e.session_id:
                findings.append(
                    {"kind": "cross_session_parent", "entry_id": e.id, "parent_id": e.parent_id}
                )
        for sid in e.supersedes:
            if sid not in entries_by_id:
                findings.append({"kind": "dangling_supersedes", "entry_id": e.id, "target": sid})
        for rid in e.reverts:
            if rid not in entries_by_id:
                findings.append({"kind": "dangling_reverts", "entry_id": e.id, "target": rid})

    return findings
