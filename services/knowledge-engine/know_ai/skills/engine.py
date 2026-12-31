"""Skill Registry & ACL-Filtered Intent Router with Skill Abstention Gate."""

from __future__ import annotations

from collections import Counter
import math
import threading
import time
from typing import Any

from know_ai.compiler.ontology import GraphStore, InMemoryGraphStore
from know_ai.retrieval.vector import DeterministicDenseEmbedder, Embedder
from know_ai.skills.models import (
    SkillRouteHit,
    SkillSpec,
    VALID_SKILL_STATUSES,
    normalize_skill_id,
    utc_now_iso,
)
from know_ai.skills.parser import parse_skill_markdown
from know_ai.skills.store import InMemorySkillVectorStore, SkillVectorStore
from know_ai.text import tokenize


def is_skill_authorized(skill: SkillSpec, tenant_id: str, acl_scopes: list[str]) -> bool:
    """Strictly enforce tenant & ACL scope isolation for skills (never accepts '*' wildcard)."""
    if not tenant_id or skill.tenant_id != tenant_id:
        return False
    user_scopes = {s.strip() for s in (acl_scopes or []) if s and s.strip() and s.strip() != "*"}
    if not user_scopes:
        return False
    if "public" in skill.acl_scopes:
        return True
    return bool(user_scopes.intersection(skill.acl_scopes))


class SkillEngine:
    """Thread-safe Skill Registry & Intent Router backed by dedicated SkillVectorStore + GraphStore."""

    def __init__(
        self,
        *,
        embedder: Embedder | None = None,
        vector_store: SkillVectorStore | None = None,
        graph_store: GraphStore | None = None,
        default_min_score: float = 0.28,
    ) -> None:
        self._lock = threading.RLock()
        self.embedder: Embedder = embedder or getattr(vector_store, "embedder", None) or DeterministicDenseEmbedder()
        self.vector_store: SkillVectorStore = vector_store or InMemorySkillVectorStore(self.embedder)
        self.graph_store: GraphStore = graph_store or InMemoryGraphStore()
        self.default_min_score = float(default_min_score)

        # (tenant_id, skill_id) -> SkillSpec
        self._skills: dict[tuple[str, str], SkillSpec] = {}
        self._write_count: int = 0
        self._dedup_count: int = 0
        self._hydrated_count: int = 0

    def register_skill(self, payload: dict[str, Any] | SkillSpec) -> dict[str, Any]:
        """Idempotently register or update a SkillSpec from structured JSON or SKILL.md."""
        if isinstance(payload, SkillSpec):
            spec = SkillSpec.from_dict(payload.to_dict())
        else:
            raw = dict(payload or {})
            tenant_id = str(raw.get("tenant_id") or "").strip()
            if not tenant_id:
                raise ValueError("tenant_id is required")

            raw_md = raw.get("skill_markdown") or raw.get("raw_markdown")
            if isinstance(raw_md, str) and raw_md.strip():
                parsed = parse_skill_markdown(
                    raw_md,
                    default_skill_id=(str(raw.get("skill_id")).strip() if raw.get("skill_id") else None),
                )
                merged = dict(parsed)
                merged["tenant_id"] = tenant_id
                for override_key in ("skill_id", "acl_scopes", "status", "version", "triggers", "tags"):
                    if raw.get(override_key) is not None and raw.get(override_key) != "":
                        merged[override_key] = raw[override_key]
                spec = SkillSpec.from_dict(merged)
            else:
                spec = SkillSpec.from_dict(raw)

        if not spec.tenant_id:
            raise ValueError("tenant_id is required")

        key = (spec.tenant_id, spec.skill_id)
        with self._lock:
            existing = self._skills.get(key)
            if existing is not None and existing.content_hash == spec.content_hash:
                self._dedup_count += 1
                return {
                    "status": "deduplicated",
                    "deduplicated": True,
                    "skill": existing.to_dict(),
                }

            now = utc_now_iso()
            if existing is not None:
                spec.created_at = existing.created_at or spec.created_at
                spec.updated_at = now
                status_label = "updated"
            else:
                spec.created_at = spec.created_at or now
                spec.updated_at = spec.updated_at or spec.created_at
                status_label = "created"

            self._skills[key] = spec
            self.vector_store.upsert_skill(spec)
            self.graph_store.upsert_skill(spec.to_dict())
            self._write_count += 1
            return {
                "status": status_label,
                "deduplicated": False,
                "skill": spec.to_dict(),
            }

    def list_skills(
        self,
        *,
        tenant_id: str | None = None,
        acl_scopes: list[str] | None = None,
        status: str | None = None,
        include_all_for_admin: bool = False,
    ) -> list[dict[str, Any]]:
        st = (status or "").strip().lower() or None
        if st and st != "all" and st not in VALID_SKILL_STATUSES:
            raise ValueError(f"Unsupported skill status {st!r}")

        with self._lock:
            out: list[dict[str, Any]] = []
            for (tid, _), skill in sorted(self._skills.items()):
                if tenant_id and tid != tenant_id:
                    continue
                if st and st != "all" and skill.status != st:
                    continue
                if acl_scopes is not None and not include_all_for_admin:
                    if not is_skill_authorized(skill, tid, acl_scopes):
                        continue
                out.append(skill.to_dict())
            return out

    def delete_skill(self, *, tenant_id: str, skill_id: str) -> dict[str, Any]:
        tid = (tenant_id or "").strip()
        if not tid:
            raise ValueError("tenant_id is required")
        sid = normalize_skill_id(skill_id)
        with self._lock:
            existed = self._skills.pop((tid, sid), None) is not None
            self.vector_store.delete_skill(tid, sid)
            self.graph_store.delete_skill(tid, sid)
            return {
                "status": "deleted" if existed else "not_found",
                "tenant_id": tid,
                "skill_id": sid,
            }

    def route_skills(
        self,
        *,
        query: str,
        tenant_id: str,
        acl_scopes: list[str],
        top_k: int = 3,
        min_score: float | None = None,
    ) -> dict[str, Any]:
        """ACL-filtered Skill intent router with trigger + lexical + dense vector scoring & abstention gate."""
        q = (query or "").strip()
        tid = (tenant_id or "").strip()
        if not q:
            raise ValueError("query is required")
        if not tid:
            raise ValueError("tenant_id is required")

        k = max(1, min(int(top_k or 3), 20))
        threshold = self.default_min_score if min_score is None else float(min_score)
        t0 = time.perf_counter()

        with self._lock:
            eligible: dict[str, SkillSpec] = {}
            for (s_tid, sid), skill in self._skills.items():
                if s_tid != tid or skill.status != "active":
                    continue
                if not is_skill_authorized(skill, tid, acl_scopes):
                    continue
                eligible[sid] = skill

            if not eligible:
                return {
                    "query": q,
                    "tenant_id": tid,
                    "abstained": True,
                    "abstention_reason": "no_authorized_skills",
                    "matched_skills": [],
                    "total_candidates": 0,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                }

            # 1. Dense vector similarity from dedicated SkillVectorStore
            vec_hits = self.vector_store.search(
                q,
                tenant_id=tid,
                acl_scopes=acl_scopes,
                top_k=max(k * 3, len(eligible)),
            )
            vec_scores: dict[str, float] = {}
            for skill, sim in vec_hits:
                if skill.skill_id in eligible:
                    vec_scores[skill.skill_id] = max(0.0, min(1.0, float(sim)))

            # 2. Trigger matching + BM25 lexical matching over name/description/triggers/tags
            q_low = q.lower()
            q_tokens = tokenize(q, include_subtokens=True)
            q_set = set(q_tokens)

            doc_tokens: dict[str, list[str]] = {}
            df: Counter[str] = Counter()
            for sid, skill in eligible.items():
                surface = f"{skill.name} {skill.description} {' '.join(skill.triggers)} {' '.join(skill.tags)}"
                toks = tokenize(surface, include_subtokens=True)
                doc_tokens[sid] = toks
                for tok in set(toks):
                    df[tok] += 1

            n_docs = max(1, len(eligible))
            avgdl = max(1.0, sum(len(t) for t in doc_tokens.values()) / n_docs)
            q_counts = Counter(q_tokens)

            raw_lex: dict[str, float] = {}
            lex_coverage: dict[str, float] = {}
            for sid, toks in doc_tokens.items():
                tf_map = Counter(toks)
                dl = max(1, len(toks))
                bm25 = 0.0
                for term, qf in q_counts.items():
                    tf = tf_map.get(term, 0)
                    if tf == 0:
                        continue
                    idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                    denom = tf + 1.5 * (0.25 + 0.75 * (dl / avgdl))
                    bm25 += idf * ((tf * 2.5) / denom) * (1.0 + 0.15 * (qf - 1))
                cov = len(q_set & set(toks)) / max(1, len(q_set))
                lex_coverage[sid] = cov
                raw_lex[sid] = bm25

            max_bm25 = max(raw_lex.values()) if raw_lex else 0.0

            scored_hits: list[SkillRouteHit] = []
            for sid, skill in eligible.items():
                matched_triggers: list[str] = []
                best_trig = 0.0
                exact_trigger_hit = False
                for trig in skill.triggers:
                    t_low = trig.strip().lower()
                    if not t_low:
                        continue
                    if t_low in q_low:
                        exact_trigger_hit = True
                        best_trig = 1.0
                        matched_triggers.append(trig)
                        continue
                    t_toks = set(tokenize(trig, include_subtokens=True))
                    if not t_toks:
                        continue
                    inter = len(t_toks & q_set)
                    if inter > 0:
                        trig_cov = inter / len(t_toks)
                        if trig_cov >= 0.5:
                            matched_triggers.append(trig)
                        best_trig = max(best_trig, trig_cov * 0.85)

                norm_bm25 = (raw_lex[sid] / max_bm25) if (max_bm25 > 1e-9 and raw_lex[sid] > 0.0) else 0.0
                lex_score = min(1.0, 0.55 * norm_bm25 + 0.45 * lex_coverage[sid]) if raw_lex[sid] > 0.0 else 0.0
                vec_score = vec_scores.get(sid, 0.0)

                # Abstention guardrail against zero-lexical false matches on out-of-scope queries
                if best_trig == 0.0 and lex_score == 0.0 and vec_score < 0.45:
                    continue

                final = 0.45 * best_trig + 0.35 * lex_score + 0.20 * vec_score
                if exact_trigger_hit:
                    final = max(final, min(1.0, 0.72 + 0.20 * vec_score + 0.08 * lex_score))

                if final >= threshold:
                    scored_hits.append(
                        SkillRouteHit(
                            skill=skill,
                            trigger_score=best_trig,
                            lexical_score=lex_score,
                            vector_score=vec_score,
                            final_score=final,
                            matched_triggers=matched_triggers,
                        )
                    )

            scored_hits.sort(key=lambda h: (-h.final_score, -h.trigger_score, h.skill.skill_id))
            top_hits = scored_hits[:k]
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

            if not top_hits:
                return {
                    "query": q,
                    "tenant_id": tid,
                    "abstained": True,
                    "abstention_reason": "below_routing_threshold",
                    "matched_skills": [],
                    "total_candidates": len(eligible),
                    "latency_ms": elapsed_ms,
                }

            return {
                "query": q,
                "tenant_id": tid,
                "abstained": False,
                "abstention_reason": None,
                "matched_skills": [h.to_dict() for h in top_hits],
                "total_candidates": len(eligible),
                "latency_ms": elapsed_ms,
            }

    def hydrate_from_stores(self) -> int:
        """Rebuild in-memory skill registry from Neo4j :Skill nodes and Milvus knowai_skills."""
        with self._lock:
            self._skills.clear()
            vec_skills = self.vector_store.list_all_skills()
            vec_keys: set[tuple[str, str]] = set()
            for sk in vec_skills:
                key = (sk.tenant_id, sk.skill_id)
                self._skills[key] = sk
                vec_keys.add(key)

            graph_rows = self.graph_store.list_skills()
            for row in graph_rows:
                try:
                    sk = SkillSpec.from_dict(row)
                except ValueError:
                    continue
                key = (sk.tenant_id, sk.skill_id)
                self._skills[key] = sk
                if key not in vec_keys:
                    self.vector_store.upsert_skill(sk)

            self._hydrated_count = len(self._skills)
            return self._hydrated_count

    def stats(self, tenant_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            items = [s for (tid, _), s in self._skills.items() if tenant_id is None or tid == tenant_id]
            active = sum(1 for s in items if s.status == "active")
            disabled = sum(1 for s in items if s.status == "disabled")
            return {
                "total": len(items),
                "active": active,
                "disabled": disabled,
                "write_count": self._write_count,
                "dedup_count": self._dedup_count,
                "hydrated_skills": self._hydrated_count,
                "vector_store": self.vector_store.backend_info(),
            }

    def close(self) -> None:
        with self._lock:
            self.vector_store.close()
