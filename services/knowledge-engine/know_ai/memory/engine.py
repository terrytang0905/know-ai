"""Layered Agent Memory Engine: dedup, preference superseding, hybrid decay search, consolidation, forgetting & hydration."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import math
import threading
import time
from typing import Any, Callable

from know_ai.compiler.ontology import GraphStore, InMemoryGraphStore
from know_ai.memory.models import (
    DEFAULT_AGENT_ID,
    MemoryItem,
    MemorySearchHit,
    VALID_MEMORY_STATUSES,
    VALID_MEMORY_TYPES,
    compute_memory_content_hash,
    format_iso_utc,
    normalize_memory_key,
    parse_iso_utc,
    utc_now,
)
from know_ai.memory.store import InMemoryMemoryVectorStore, MemoryVectorStore
from know_ai.retrieval.vector import DeterministicDenseEmbedder, Embedder
from know_ai.text import tokenize


class MemoryEngine:
    """Thread-safe layered agent memory engine with strict (tenant_id, user_id) isolation."""

    def __init__(
        self,
        *,
        embedder: Embedder | None = None,
        vector_store: MemoryVectorStore | None = None,
        graph_store: GraphStore | None = None,
        now_fn: Callable[[], datetime] | None = None,
        recency_half_life_days: float = 30.0,
    ) -> None:
        self._lock = threading.RLock()
        self.embedder: Embedder = embedder or getattr(vector_store, "embedder", None) or DeterministicDenseEmbedder()
        self.vector_store: MemoryVectorStore = vector_store or InMemoryMemoryVectorStore(self.embedder)
        self.graph_store: GraphStore = graph_store or InMemoryGraphStore()
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self.recency_half_life_days = max(1.0, float(recency_half_life_days))

        self._memories: dict[str, MemoryItem] = {}
        self._write_count: int = 0
        self._dedup_count: int = 0
        self._hydrated_count: int = 0

    def _current_time(self, override: datetime | str | None = None) -> datetime:
        if isinstance(override, datetime):
            return override.astimezone(timezone.utc) if override.tzinfo else override.replace(tzinfo=timezone.utc)
        if isinstance(override, str) and override.strip():
            parsed = parse_iso_utc(override)
            if parsed is not None:
                return parsed
        now = self._now_fn()
        return now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)

    def write_memory(
        self,
        payload: dict[str, Any] | MemoryItem,
        *,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Idempotently write a memory with dedup and canonical memory_key superseding."""
        ref_now = self._current_time(now)
        now_iso = format_iso_utc(ref_now)

        if isinstance(payload, MemoryItem):
            item = MemoryItem.from_dict(payload.to_dict())
        else:
            raw = dict(payload or {})
            if not raw.get("created_at"):
                raw["created_at"] = now_iso
            if not raw.get("updated_at"):
                raw["updated_at"] = raw["created_at"]
            item = MemoryItem.from_dict(raw)

        if not item.tenant_id:
            raise ValueError("tenant_id is required")
        if not item.user_id:
            raise ValueError("user_id is required")
        if item.ttl_seconds is not None and not item.expires_at:
            base_dt = parse_iso_utc(item.created_at) or ref_now
            item.expires_at = format_iso_utc(base_dt + timedelta(seconds=item.ttl_seconds))

        with self._lock:
            # 1. Idempotent dedup on active, non-expired (tenant_id, user_id, memory_type, content_hash)
            for existing in self._memories.values():
                if (
                    existing.tenant_id == item.tenant_id
                    and existing.user_id == item.user_id
                    and existing.memory_type == item.memory_type
                    and existing.content_hash == item.content_hash
                    and existing.status == "active"
                    and not existing.is_expired(ref_now)
                ):
                    if item.memory_key and existing.memory_key != item.memory_key:
                        continue
                    self._dedup_count += 1
                    return {
                        "status": "deduplicated",
                        "deduplicated": True,
                        "superseded_memory_ids": [],
                        "memory": existing.to_dict(),
                    }

            # 2. Prepare preference / fact superseding copies (do not mutate live RAM before stores succeed)
            superseded_pairs: list[tuple[MemoryItem, MemoryItem]] = []
            if item.memory_key:
                for existing in list(self._memories.values()):
                    if (
                        existing.tenant_id == item.tenant_id
                        and existing.user_id == item.user_id
                        and existing.memory_key == item.memory_key
                        and existing.status == "active"
                        and existing.memory_id != item.memory_id
                        and existing.content_hash != item.content_hash
                    ):
                        updated_copy = MemoryItem.from_dict(existing.to_dict())
                        updated_copy.status = "superseded"
                        updated_copy.superseded_by = item.memory_id
                        updated_copy.updated_at = now_iso
                        superseded_pairs.append((existing, updated_copy))

            # 3. Persist to external stores FIRST; commit RAM/dedup only after all writes succeed
            superseded_ids = [updated.memory_id for _, updated in superseded_pairs]
            for _, updated_copy in superseded_pairs:
                self.vector_store.upsert_memory(updated_copy)
                self.graph_store.upsert_memory(updated_copy.to_dict())

            self.vector_store.upsert_memory(item)
            self.graph_store.upsert_memory(item.to_dict())
            for old_id in superseded_ids:
                self.graph_store.link_memory_supersedes(item.tenant_id, item.user_id, item.memory_id, old_id)

            for _, updated_copy in superseded_pairs:
                self._memories[updated_copy.memory_id] = updated_copy
            self._memories[item.memory_id] = item
            self._write_count += 1

            return {
                "status": "created",
                "deduplicated": False,
                "superseded_memory_ids": superseded_ids,
                "memory": item.to_dict(),
            }

    def list_memories(
        self,
        *,
        tenant_id: str,
        user_id: str,
        memory_type: str | None = None,
        status: str | None = None,
        agent_id: str | None = None,
        session_id: str | None = None,
        now: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        tid = (tenant_id or "").strip()
        uid = (user_id or "").strip()
        if not tid or not uid:
            raise ValueError("tenant_id and user_id are required")

        mtype = (memory_type or "").strip().lower() or None
        if mtype and mtype != "all" and mtype not in VALID_MEMORY_TYPES:
            raise ValueError(f"Unsupported memory_type {mtype!r}")
        st = (status or "").strip().lower() or None
        if st and st != "all" and st not in VALID_MEMORY_STATUSES:
            raise ValueError(f"Unsupported memory status {st!r}")
        ref_now = self._current_time(now)

        with self._lock:
            out: list[dict[str, Any]] = []
            for item in self._memories.values():
                if item.tenant_id != tid or item.user_id != uid:
                    continue
                if agent_id and item.agent_id != agent_id.strip():
                    continue
                if session_id and item.session_id != session_id.strip():
                    continue
                if mtype and mtype != "all" and item.memory_type != mtype:
                    continue
                effective_status = "expired" if (item.status == "active" and item.is_expired(ref_now)) else item.status
                if st and st != "all" and effective_status != st:
                    continue
                d = item.to_dict()
                d["status"] = effective_status
                out.append(d)
            out.sort(key=lambda m: (m.get("updated_at") or "", m.get("memory_id") or ""), reverse=True)
            return out

    def search_memories(
        self,
        *,
        query: str,
        tenant_id: str,
        user_id: str,
        top_k: int = 5,
        agent_id: str | None = None,
        session_id: str | None = None,
        memory_types: list[str] | None = None,
        include_inactive: bool = False,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Hybrid lexical + vector + exponential recency decay + importance search scoped strictly to (tenant_id, user_id)."""
        q = (query or "").strip()
        tid = (tenant_id or "").strip()
        uid = (user_id or "").strip()
        if not q:
            raise ValueError("query is required")
        if not tid or not uid:
            raise ValueError("tenant_id and user_id are required")

        k = max(1, min(int(top_k or 5), 50))
        ref_now = self._current_time(now)
        type_set = {m.strip().lower() for m in (memory_types or []) if m and m.strip()}
        for mt in type_set:
            if mt not in VALID_MEMORY_TYPES:
                raise ValueError(f"Unsupported memory_type {mt!r}")

        t0 = time.perf_counter()
        with self._lock:
            # 1. Gather strictly authorized candidate memories for (tenant_id, user_id)
            eligible: dict[str, MemoryItem] = {}
            for mid, item in self._memories.items():
                if item.tenant_id != tid or item.user_id != uid:
                    continue
                if agent_id and item.agent_id != agent_id.strip():
                    continue
                if session_id and item.session_id != session_id.strip():
                    continue
                if type_set and item.memory_type not in type_set:
                    continue
                if not include_inactive:
                    if item.status != "active" or item.is_expired(ref_now):
                        continue
                eligible[mid] = item

            if not eligible:
                return {
                    "query": q,
                    "tenant_id": tid,
                    "user_id": uid,
                    "hits": [],
                    "total_candidates": 0,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                }

            # 2. Dense vector similarity from dedicated memory vector store
            vec_raw = self.vector_store.search(
                q,
                tenant_id=tid,
                user_id=uid,
                top_k=max(k * 4, len(eligible)),
                agent_id=agent_id,
                session_id=session_id,
                memory_types=sorted(type_set) if type_set else None,
                include_inactive=include_inactive,
            )
            vector_scores: dict[str, float] = {}
            for item, sim in vec_raw:
                if item.memory_id in eligible:
                    vector_scores[item.memory_id] = max(0.0, min(1.0, float(sim)))

            # 3. Lexical BM25-weighted overlap across eligible memories
            q_tokens = tokenize(q, include_subtokens=True)
            q_set = set(q_tokens)
            doc_tokens: dict[str, list[str]] = {}
            df: Counter[str] = Counter()
            for mid, item in eligible.items():
                haystack = f"{item.memory_key or ''} {item.memory_type} {item.content} {item.summary}"
                toks = tokenize(haystack, include_subtokens=True)
                doc_tokens[mid] = toks
                for tok in set(toks):
                    df[tok] += 1

            n_docs = max(1, len(eligible))
            avgdl = max(1.0, sum(len(t) for t in doc_tokens.values()) / n_docs)
            raw_bm25: dict[str, float] = {}
            q_counts = Counter(q_tokens)
            for mid, toks in doc_tokens.items():
                tf_map = Counter(toks)
                dl = max(1, len(toks))
                score = 0.0
                for term, qf in q_counts.items():
                    tf = tf_map.get(term, 0)
                    if tf == 0:
                        continue
                    idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                    denom = tf + 1.5 * (0.25 + 0.75 * (dl / avgdl))
                    score += idf * ((tf * 2.5) / denom) * (1.0 + 0.15 * (qf - 1))
                # Token coverage boost & canonical key match
                overlap = len(q_set & set(toks)) / max(1, len(q_set))
                key_bonus = 0.0
                if eligible[mid].memory_key:
                    key_toks = set(tokenize(eligible[mid].memory_key.replace("_", " ")))
                    if key_toks and (key_toks & q_set):
                        key_bonus = 0.25
                raw_bm25[mid] = score + overlap * 1.5 + key_bonus

            max_lex = max(raw_bm25.values()) if raw_bm25 else 0.0

            # 4. Combine lexical + vector + exponential recency decay + importance
            hits: list[MemorySearchHit] = []
            for mid, item in eligible.items():
                lex = (raw_bm25[mid] / max_lex) if max_lex > 1e-9 else 0.0
                if raw_bm25[mid] <= 0.0:
                    lex = 0.0
                vec = vector_scores.get(mid, 0.0)
                if lex <= 0.0 and vec < 0.05:
                    continue

                item_dt = parse_iso_utc(item.updated_at) or parse_iso_utc(item.created_at) or ref_now
                age_days = max(0.0, (ref_now - item_dt).total_seconds() / 86400.0)
                recency = math.exp(-age_days / self.recency_half_life_days)
                importance = max(0.0, min(1.0, float(item.importance)))

                final = 0.45 * lex + 0.35 * vec + 0.10 * recency + 0.10 * importance
                hits.append(
                    MemorySearchHit(
                        memory=item,
                        lexical_score=lex,
                        vector_score=vec,
                        recency_score=recency,
                        importance_score=importance,
                        final_score=final,
                    )
                )

            hits.sort(
                key=lambda h: (
                    -h.final_score,
                    -(h.lexical_score + h.vector_score),
                    h.memory.updated_at,
                    h.memory.memory_id,
                )
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return {
                "query": q,
                "tenant_id": tid,
                "user_id": uid,
                "hits": [h.to_dict() for h in hits[:k]],
                "total_candidates": len(eligible),
                "latency_ms": elapsed_ms,
            }

    def consolidate_memories(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str | None = None,
        max_episodic_before_rollup: int = 3,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Expire TTL-elapsed items, dedup active records, and idempotently roll up older episodic sessions."""
        tid = (tenant_id or "").strip()
        uid = (user_id or "").strip()
        if not tid or not uid:
            raise ValueError("tenant_id and user_id are required")

        ref_now = self._current_time(now)
        now_iso = format_iso_utc(ref_now)
        threshold = max(2, int(max_episodic_before_rollup))

        expired_ids: list[str] = []
        deduped_ids: list[str] = []
        rolled_up_ids: list[str] = []
        created_summary_ids: list[str] = []

        with self._lock:
            user_active = [
                m
                for m in self._memories.values()
                if m.tenant_id == tid and m.user_id == uid and m.status == "active"
            ]

            # 1. Expire TTL-elapsed memories
            still_active: list[MemoryItem] = []
            for item in user_active:
                if item.is_expired(ref_now):
                    item.status = "expired"
                    item.updated_at = now_iso
                    self.vector_store.upsert_memory(item)
                    self.graph_store.upsert_memory(item.to_dict())
                    expired_ids.append(item.memory_id)
                else:
                    still_active.append(item)

            # 2. Deduplicate identical active (memory_type, content_hash) keeping newest
            by_sig: dict[tuple[str, str], list[MemoryItem]] = defaultdict(list)
            for item in still_active:
                by_sig[(item.memory_type, item.content_hash)].append(item)

            post_dedup: list[MemoryItem] = []
            for group in by_sig.values():
                group.sort(key=lambda m: (m.updated_at, m.memory_id), reverse=True)
                winner = group[0]
                post_dedup.append(winner)
                for dup in group[1:]:
                    dup.status = "superseded"
                    dup.superseded_by = winner.memory_id
                    dup.updated_at = now_iso
                    self.vector_store.upsert_memory(dup)
                    self.graph_store.upsert_memory(dup.to_dict())
                    self.graph_store.link_memory_supersedes(tid, uid, winner.memory_id, dup.memory_id)
                    deduped_ids.append(dup.memory_id)

            # 3. Roll up episodic memories per session when count >= threshold
            ep_by_session: dict[str, list[MemoryItem]] = defaultdict(list)
            for item in post_dedup:
                if item.memory_type != "episodic":
                    continue
                if session_id and item.session_id != session_id.strip():
                    continue
                ep_by_session[item.session_id or "general"].append(item)

            for sess_key, items in sorted(ep_by_session.items()):
                if len(items) < threshold:
                    continue
                items.sort(key=lambda m: (m.created_at, m.memory_id))
                bullet_lines = [f"- {m.summary}" for m in items]
                summary_content = (
                    f"Consolidated session summary ({sess_key}, {len(items)} episodic records):\n"
                    + "\n".join(bullet_lines)
                )
                max_imp = max(m.importance for m in items)
                res = self.write_memory(
                    {
                        "tenant_id": tid,
                        "user_id": uid,
                        "agent_id": items[-1].agent_id,
                        "session_id": None if sess_key == "general" else sess_key,
                        "memory_type": "semantic",
                        "content": summary_content,
                        "importance": min(1.0, round(max_imp + 0.05, 4)),
                        "metadata": {
                            "consolidated_from": [m.memory_id for m in items],
                            "consolidated_session": sess_key,
                        },
                    },
                    now=ref_now,
                )
                summary_id = res["memory"]["memory_id"]
                if not res["deduplicated"]:
                    created_summary_ids.append(summary_id)

                for old_ep in items:
                    old_ep.status = "superseded"
                    old_ep.superseded_by = summary_id
                    old_ep.updated_at = now_iso
                    self.vector_store.upsert_memory(old_ep)
                    self.graph_store.upsert_memory(old_ep.to_dict())
                    self.graph_store.link_memory_supersedes(tid, uid, summary_id, old_ep.memory_id)
                    rolled_up_ids.append(old_ep.memory_id)

        return {
            "status": "consolidated",
            "tenant_id": tid,
            "user_id": uid,
            "expired_count": len(expired_ids),
            "expired_memory_ids": expired_ids,
            "deduped_count": len(deduped_ids),
            "rolled_up_count": len(rolled_up_ids),
            "created_summary_ids": created_summary_ids,
        }

    def forget_memory(self, *, tenant_id: str, user_id: str, memory_id: str) -> dict[str, Any]:
        """Explicitly forget a memory after strict (tenant_id, user_id) ownership verification."""
        tid = (tenant_id or "").strip()
        uid = (user_id or "").strip()
        mid = (memory_id or "").strip()
        if not tid or not uid or not mid:
            raise ValueError("tenant_id, user_id, and memory_id are required")

        with self._lock:
            existing = self._memories.get(mid)
            if existing is not None:
                if existing.tenant_id != tid or existing.user_id != uid:
                    raise PermissionError(f"Forbidden: memory {mid} does not belong to ({tid}, {uid})")
                self._memories.pop(mid, None)
                self.vector_store.delete_memory(tid, uid, mid)
                self.graph_store.delete_memory(tid, uid, mid)
                return {
                    "status": "forgotten",
                    "memory_id": mid,
                    "tenant_id": tid,
                    "user_id": uid,
                }

            # Even if absent in RAM, check persisted graph records for ownership before deleting
            persisted = self.graph_store.list_memories()
            for row in persisted:
                if str(row.get("memory_id") or "") == mid:
                    if str(row.get("tenant_id") or "") != tid or str(row.get("user_id") or "") != uid:
                        raise PermissionError(f"Forbidden: memory {mid} does not belong to ({tid}, {uid})")
                    self.vector_store.delete_memory(tid, uid, mid)
                    self.graph_store.delete_memory(tid, uid, mid)
                    return {
                        "status": "forgotten",
                        "memory_id": mid,
                        "tenant_id": tid,
                        "user_id": uid,
                        "persisted_only": True,
                    }

            self.vector_store.delete_memory(tid, uid, mid)
            self.graph_store.delete_memory(tid, uid, mid)
            return {
                "status": "not_found",
                "memory_id": mid,
                "tenant_id": tid,
                "user_id": uid,
            }

    def hydrate_from_stores(self) -> int:
        """Rebuild in-memory memory registry from Neo4j :Memory nodes and Milvus memory collection."""
        with self._lock:
            self._memories.clear()
            vec_items = self.vector_store.list_all_memories()
            vec_ids: set[str] = set()
            for item in vec_items:
                if item.status == "forgotten":
                    continue
                self._memories[item.memory_id] = item
                vec_ids.add(item.memory_id)

            # GraphStore (:Memory nodes) is authoritative for latest status/superseded_by metadata
            graph_rows = self.graph_store.list_memories()
            for row in graph_rows:
                try:
                    item = MemoryItem.from_dict(row)
                except ValueError:
                    continue
                if item.status == "forgotten":
                    self._memories.pop(item.memory_id, None)
                    continue
                self._memories[item.memory_id] = item
                if item.memory_id not in vec_ids:
                    self.vector_store.upsert_memory(item)

            self._hydrated_count = len(self._memories)
            return self._hydrated_count

    def stats(self, tenant_id: str | None = None, user_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            items = [
                m
                for m in self._memories.values()
                if (tenant_id is None or m.tenant_id == tenant_id)
                and (user_id is None or m.user_id == user_id)
            ]
            by_type: dict[str, int] = defaultdict(int)
            by_status: dict[str, int] = defaultdict(int)
            for m in items:
                by_type[m.memory_type] += 1
                by_status[m.status] += 1
            return {
                "total": len(items),
                "by_type": dict(by_type),
                "by_status": dict(by_status),
                "write_count": self._write_count,
                "dedup_count": self._dedup_count,
                "hydrated_memories": self._hydrated_count,
                "vector_store": self.vector_store.backend_info(),
            }

    def close(self) -> None:
        with self._lock:
            self.vector_store.close()
