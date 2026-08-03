"""Dataclass models for sessions and entries; JSON (de)serialization."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Optional


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Actor:
    kind: str  # "human" | "agent"
    id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Actor":
        return cls(kind=d["kind"], id=d["id"])


@dataclass
class Anchor:
    file: str
    range: dict[str, int]  # {"start": int, "end": int}
    content_hash: str
    symbol: Optional[str] = None
    commit_snapshot: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Anchor":
        return cls(
            file=d["file"],
            range=d["range"],
            content_hash=d["content_hash"],
            symbol=d.get("symbol"),
            commit_snapshot=d.get("commit_snapshot"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "symbol": self.symbol,
            "range": self.range,
            "content_hash": self.content_hash,
            "commit_snapshot": self.commit_snapshot,
        }


@dataclass
class Confirmation:
    user_id: str
    session_id: str
    utterance_span: str
    at: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Confirmation":
        return cls(**d)


@dataclass
class Session:
    id: str
    created_at: str
    created_by: Actor
    raw_utterance: str
    appended_utterances: list[str] = field(default_factory=list)

    def corpus(self) -> str:
        # concat with newlines so verbatim spans within one utterance work,
        # and cross-utterance spans still work via full-text substring
        return "\n".join([self.raw_utterance, *self.appended_utterances])

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "created_at": self.created_at,
            "created_by": asdict(self.created_by),
            "raw_utterance": self.raw_utterance,
            "appended_utterances": self.appended_utterances,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Session":
        return cls(
            id=d["id"],
            created_at=d["created_at"],
            created_by=Actor.from_dict(d["created_by"]),
            raw_utterance=d["raw_utterance"],
            appended_utterances=d.get("appended_utterances", []),
        )


@dataclass
class Entry:
    id: str
    session_id: str
    parent_id: Optional[str]
    created_at: str
    created_by: Actor
    text: str
    text_source: str  # "verbatim" | "authored"
    anchor: Optional[Anchor]
    introduced_at_commit: Optional[str] = None
    supersedes: list[str] = field(default_factory=list)
    reverts: list[str] = field(default_factory=list)
    confirmed_by: Optional[Confirmation] = None
    status_hint: Optional[str] = None
    orphaned: bool = False
    last_known_snippet: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "parent_id": self.parent_id,
            "created_at": self.created_at,
            "created_by": asdict(self.created_by),
            "text": self.text,
            "text_source": self.text_source,
            "anchor": self.anchor.to_dict() if self.anchor else None,
            "introduced_at_commit": self.introduced_at_commit,
            "supersedes": self.supersedes,
            "reverts": self.reverts,
            "confirmed_by": asdict(self.confirmed_by) if self.confirmed_by else None,
            "status_hint": self.status_hint,
            "orphaned": self.orphaned,
            "last_known_snippet": self.last_known_snippet,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Entry":
        anchor = Anchor.from_dict(d["anchor"]) if d.get("anchor") else None
        conf = Confirmation.from_dict(d["confirmed_by"]) if d.get("confirmed_by") else None
        return cls(
            id=d["id"],
            session_id=d["session_id"],
            parent_id=d.get("parent_id"),
            created_at=d["created_at"],
            created_by=Actor.from_dict(d["created_by"]),
            text=d["text"],
            text_source=d["text_source"],
            anchor=anchor,
            introduced_at_commit=d.get("introduced_at_commit"),
            supersedes=d.get("supersedes", []),
            reverts=d.get("reverts", []),
            confirmed_by=conf,
            status_hint=d.get("status_hint"),
            orphaned=d.get("orphaned", False),
            last_known_snippet=d.get("last_known_snippet"),
        )
