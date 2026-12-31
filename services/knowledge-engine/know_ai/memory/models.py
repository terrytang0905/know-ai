"""Data models for Know AI's Layered Agent Memory Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import re
from typing import Any
import uuid

DEFAULT_AGENT_ID = "default-agent"
VALID_MEMORY_TYPES = {"episodic", "semantic", "profile"}
VALID_MEMORY_STATUSES = {"active", "superseded", "expired", "forgotten"}

_WS_RE = re.compile(r"\s+")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def compute_memory_content_hash(content: str) -> str:
    """Compute a deterministic SHA-256 hash of normalized memory content."""
    normalized = _WS_RE.sub(" ", (content or "").strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def normalize_memory_key(key: str | None) -> str | None:
    if key is None:
        return None
    cleaned = key.strip().lower()
    return cleaned if cleaned else None


@dataclass
class MemoryItem:
    """A layered agent memory item scoped strictly to (tenant_id, user_id)."""

    tenant_id: str
    user_id: str
    content: str
    memory_type: str = "episodic"
    memory_id: str = ""
    agent_id: str = DEFAULT_AGENT_ID
    session_id: str | None = None
    memory_key: str | None = None
    summary: str = ""
    content_hash: str = ""
    importance: float = 0.5
    ttl_seconds: int | None = None
    expires_at: str | None = None
    status: str = "active"
    superseded_by: str | None = None
    created_at: str = ""
    updated_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tenant_id = (self.tenant_id or "").strip()
        self.user_id = (self.user_id or "").strip()
        self.agent_id = (self.agent_id or DEFAULT_AGENT_ID).strip() or DEFAULT_AGENT_ID
        self.session_id = (self.session_id.strip() if isinstance(self.session_id, str) and self.session_id.strip() else None)
        self.memory_type = (self.memory_type or "episodic").strip().lower()
        if self.memory_type not in VALID_MEMORY_TYPES:
            raise ValueError(
                f"Unsupported memory_type {self.memory_type!r}; expected one of {sorted(VALID_MEMORY_TYPES)}"
            )
        self.memory_key = normalize_memory_key(self.memory_key)
        self.content = (self.content or "").strip()
        if not self.content:
            raise ValueError("memory content must not be empty")
        if not self.summary or not self.summary.strip():
            compact = _WS_RE.sub(" ", self.content)
            self.summary = compact[:180] + ("..." if len(compact) > 180 else "")
        else:
            self.summary = self.summary.strip()
        self.content_hash = (self.content_hash or "").strip() or compute_memory_content_hash(self.content)

        try:
            imp = float(self.importance)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid importance value: {self.importance!r}") from exc
        if imp < 0.0 or imp > 1.0:
            raise ValueError(f"importance must be in [0.0, 1.0], got {imp}")
        self.importance = round(imp, 4)

        if self.ttl_seconds is not None:
            ttl = int(self.ttl_seconds)
            if ttl <= 0:
                raise ValueError("ttl_seconds must be a positive integer")
            self.ttl_seconds = ttl

        self.status = (self.status or "active").strip().lower()
        if self.status not in VALID_MEMORY_STATUSES:
            raise ValueError(
                f"Unsupported memory status {self.status!r}; expected one of {sorted(VALID_MEMORY_STATUSES)}"
            )

        if not self.memory_id or not self.memory_id.strip():
            self.memory_id = f"mem_{uuid.uuid4().hex[:16]}"
        else:
            self.memory_id = self.memory_id.strip()

        now_dt = utc_now()
        if not self.created_at or not self.created_at.strip():
            self.created_at = format_iso_utc(now_dt)
        if not self.updated_at or not self.updated_at.strip():
            self.updated_at = self.created_at

        if self.ttl_seconds is not None and not self.expires_at:
            base_dt = parse_iso_utc(self.created_at) or now_dt
            self.expires_at = format_iso_utc(base_dt + timedelta(seconds=self.ttl_seconds))
        elif self.expires_at is not None and not str(self.expires_at).strip():
            self.expires_at = None

        if self.superseded_by is not None and not str(self.superseded_by).strip():
            self.superseded_by = None

        self.metadata = dict(self.metadata or {})

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.status == "expired":
            return True
        exp_dt = parse_iso_utc(self.expires_at)
        if exp_dt is None:
            return False
        ref = now or utc_now()
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        return exp_dt <= ref

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MemoryItem":
        raw_ttl = data.get("ttl_seconds")
        ttl_val = int(raw_ttl) if raw_ttl is not None and str(raw_ttl).strip() != "" else None
        raw_imp = data.get("importance")
        imp_val = float(raw_imp) if raw_imp is not None and str(raw_imp).strip() != "" else 0.5
        return cls(
            memory_id=str(data.get("memory_id", "")),
            tenant_id=str(data.get("tenant_id", "")),
            user_id=str(data.get("user_id", "")),
            agent_id=str(data.get("agent_id") or DEFAULT_AGENT_ID),
            session_id=(str(data["session_id"]) if data.get("session_id") else None),
            memory_type=str(data.get("memory_type") or "episodic"),
            memory_key=(str(data["memory_key"]) if data.get("memory_key") else None),
            content=str(data.get("content", "")),
            summary=str(data.get("summary", "")),
            content_hash=str(data.get("content_hash", "")),
            importance=imp_val,
            ttl_seconds=ttl_val,
            expires_at=(str(data["expires_at"]) if data.get("expires_at") else None),
            status=str(data.get("status") or "active"),
            superseded_by=(str(data["superseded_by"]) if data.get("superseded_by") else None),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
            metadata=dict(data.get("metadata") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "memory_type": self.memory_type,
            "memory_key": self.memory_key,
            "content": self.content,
            "summary": self.summary,
            "content_hash": self.content_hash,
            "importance": self.importance,
            "ttl_seconds": self.ttl_seconds,
            "expires_at": self.expires_at,
            "status": self.status,
            "superseded_by": self.superseded_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }


@dataclass
class MemorySearchHit:
    """A scored memory hit with explicit per-component breakdown."""

    memory: MemoryItem
    lexical_score: float = 0.0
    vector_score: float = 0.0
    recency_score: float = 0.0
    importance_score: float = 0.0
    final_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        payload = self.memory.to_dict()
        payload["lexical_score"] = round(self.lexical_score, 6)
        payload["vector_score"] = round(self.vector_score, 6)
        payload["recency_score"] = round(self.recency_score, 6)
        payload["importance_score"] = round(self.importance_score, 6)
        payload["final_score"] = round(self.final_score, 6)
        payload["scores"] = {
            "lexical_score": round(self.lexical_score, 6),
            "vector_score": round(self.vector_score, 6),
            "recency_score": round(self.recency_score, 6),
            "importance_score": round(self.importance_score, 6),
            "final_score": round(self.final_score, 6),
        }
        return payload
