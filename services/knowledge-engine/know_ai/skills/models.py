"""Data models for Know AI's ACL-gated Skill Registry (SKILL.md)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any

VALID_SKILL_STATUSES = {"active", "disabled"}
_SKILL_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_SLUG_SUB_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_skill_id(raw_id: str | None, fallback_name: str = "") -> str:
    candidate = (raw_id or "").strip()
    if not candidate and fallback_name:
        slug = _SLUG_SUB_RE.sub("-", fallback_name.strip().lower()).strip("-._")
        candidate = slug[:64] if slug else "skill"
    if not candidate:
        raise ValueError("skill_id or name is required")
    if not _SKILL_ID_RE.match(candidate):
        raise ValueError(
            f"Invalid skill_id {candidate!r}: must start with alphanumeric and contain only [a-zA-Z0-9._-] (max 64 chars)"
        )
    return candidate


def compute_skill_content_hash(
    *,
    name: str,
    description: str,
    triggers: list[str],
    tags: list[str],
    instructions: str,
    acl_scopes: list[str],
    version: str,
    status: str,
    input_schema: dict[str, Any] | None = None,
) -> str:
    canonical = json.dumps(
        {
            "name": name.strip(),
            "description": description.strip(),
            "triggers": sorted(t.strip() for t in triggers if t and t.strip()),
            "tags": sorted(t.strip().lower() for t in tags if t and t.strip()),
            "instructions": instructions.strip(),
            "acl_scopes": sorted(s.strip() for s in acl_scopes if s and s.strip() and s.strip() != "*"),
            "version": version.strip(),
            "status": status.strip().lower(),
            "input_schema": input_schema or {},
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class SkillSpec:
    """Retrievable, ACL-gated context instruction package (compatible with SKILL.md)."""

    tenant_id: str
    name: str
    description: str
    instructions: str
    skill_id: str = ""
    triggers: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    input_schema: dict[str, Any] = field(default_factory=dict)
    version: str = "1.0.0"
    acl_scopes: list[str] = field(default_factory=lambda: ["public"])
    status: str = "active"
    content_hash: str = ""
    created_at: str = ""
    updated_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tenant_id = (self.tenant_id or "").strip()
        self.name = (self.name or "").strip()
        self.description = (self.description or "").strip()
        self.instructions = (self.instructions or "").strip()
        if not self.name:
            raise ValueError("skill name is required")
        if not self.description:
            raise ValueError("skill description is required")
        if not self.instructions:
            raise ValueError("skill instructions body must not be empty")

        self.skill_id = normalize_skill_id(self.skill_id, fallback_name=self.name)
        self.version = (self.version or "1.0.0").strip() or "1.0.0"
        self.status = (self.status or "active").strip().lower()
        if self.status not in VALID_SKILL_STATUSES:
            raise ValueError(
                f"Unsupported skill status {self.status!r}; expected one of {sorted(VALID_SKILL_STATUSES)}"
            )

        self.triggers = list(dict.fromkeys(str(t).strip() for t in (self.triggers or []) if str(t).strip()))
        self.tags = sorted({str(t).strip().lower() for t in (self.tags or []) if str(t).strip()})
        # Strictly strip wildcard "*" from ACL scopes
        clean_scopes = sorted(
            {str(s).strip() for s in (self.acl_scopes or []) if str(s).strip() and str(s).strip() != "*"}
        )
        self.acl_scopes = clean_scopes or ["public"]
        self.input_schema = dict(self.input_schema or {})
        self.metadata = dict(self.metadata or {})

        now = utc_now_iso()
        if not self.created_at or not self.created_at.strip():
            self.created_at = now
        if not self.updated_at or not self.updated_at.strip():
            self.updated_at = self.created_at

        if not self.content_hash or not self.content_hash.strip():
            self.content_hash = compute_skill_content_hash(
                name=self.name,
                description=self.description,
                triggers=self.triggers,
                tags=self.tags,
                instructions=self.instructions,
                acl_scopes=self.acl_scopes,
                version=self.version,
                status=self.status,
                input_schema=self.input_schema,
            )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SkillSpec":
        raw_triggers = data.get("triggers") or []
        if isinstance(raw_triggers, str):
            raw_triggers = [t.strip() for t in raw_triggers.split(",") if t.strip()]
        raw_tags = data.get("tags") or []
        if isinstance(raw_tags, str):
            raw_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
        raw_scopes = data.get("acl_scopes")
        if isinstance(raw_scopes, str):
            raw_scopes = [s.strip() for s in raw_scopes.split(",") if s.strip()]
        elif raw_scopes is None:
            raw_scopes = ["public"]
        return cls(
            skill_id=str(data.get("skill_id", "")),
            tenant_id=str(data.get("tenant_id", "")),
            name=str(data.get("name", "")),
            description=str(data.get("description", "")),
            triggers=list(raw_triggers),
            tags=list(raw_tags),
            input_schema=dict(data.get("input_schema") or {}),
            instructions=str(data.get("instructions", "")),
            version=str(data.get("version") or "1.0.0"),
            acl_scopes=list(raw_scopes),
            status=str(data.get("status") or "active"),
            content_hash=str(data.get("content_hash", "")),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
            metadata=dict(data.get("metadata") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "tenant_id": self.tenant_id,
            "name": self.name,
            "description": self.description,
            "triggers": list(self.triggers),
            "tags": list(self.tags),
            "input_schema": dict(self.input_schema),
            "instructions": self.instructions,
            "version": self.version,
            "acl_scopes": list(self.acl_scopes),
            "status": self.status,
            "content_hash": self.content_hash,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }


@dataclass
class SkillRouteHit:
    """Explainable intent routing hit for a matched Skill."""

    skill: SkillSpec
    trigger_score: float = 0.0
    lexical_score: float = 0.0
    vector_score: float = 0.0
    final_score: float = 0.0
    matched_triggers: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill.skill_id,
            "name": self.skill.name,
            "description": self.skill.description,
            "version": self.skill.version,
            "acl_scopes": list(self.skill.acl_scopes),
            "tags": list(self.skill.tags),
            "triggers": list(self.skill.triggers),
            "matched_triggers": list(self.matched_triggers),
            "trigger_score": round(self.trigger_score, 6),
            "lexical_score": round(self.lexical_score, 6),
            "vector_score": round(self.vector_score, 6),
            "final_score": round(self.final_score, 6),
            "instructions": self.skill.instructions,
        }
