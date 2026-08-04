"""v2 dataclass models. Flat entries, harness-owned identity."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional


EntryKind = Literal["requirement", "decision", "reverted"]
AnchorType = Literal["ast", "hash", "file"]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Anchor:
    type: AnchorType
    node_path: Optional[str] = None      # ast only
    content_hash: Optional[str] = None   # hash / ast
    byte_range: Optional[tuple[int, int]] = None  # advisory only

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "node_path": self.node_path,
            "content_hash": self.content_hash,
            "byte_range": list(self.byte_range) if self.byte_range else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Anchor":
        br = d.get("byte_range")
        return cls(
            type=d["type"],
            node_path=d.get("node_path"),
            content_hash=d.get("content_hash"),
            byte_range=tuple(br) if br else None,
        )


@dataclass
class Entry:
    id: str
    prompt_id: str
    kind: EntryKind
    file: str                       # relative path
    text: str
    anchor: Anchor
    created_by: str                 # harness-supplied identity
    created_at: str
    rationale_source: str = "harness"   # "harness" | "git" | "user"
    supersedes: list[str] = field(default_factory=list)
    normalized_hash: Optional[str] = None  # for revert detection

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "prompt_id": self.prompt_id,
            "kind": self.kind,
            "file": self.file,
            "text": self.text,
            "anchor": self.anchor.to_dict(),
            "created_by": self.created_by,
            "created_at": self.created_at,
            "rationale_source": self.rationale_source,
            "supersedes": self.supersedes,
            "normalized_hash": self.normalized_hash,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Entry":
        return cls(
            id=d["id"],
            prompt_id=d["prompt_id"],
            kind=d["kind"],
            file=d["file"],
            text=d["text"],
            anchor=Anchor.from_dict(d["anchor"]),
            created_by=d["created_by"],
            created_at=d["created_at"],
            rationale_source=d.get("rationale_source", "harness"),
            supersedes=d.get("supersedes", []),
            normalized_hash=d.get("normalized_hash"),
        )


@dataclass
class Prompt:
    id: str
    text: str
    created_by: str
    created_at: str
    context: Optional[str] = None  # last assistant message preceding `text`

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "context": self.context,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Prompt":
        return cls(
            id=d["id"],
            text=d["text"],
            created_by=d["created_by"],
            created_at=d["created_at"],
            context=d.get("context"),
        )
