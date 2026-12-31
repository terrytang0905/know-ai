"""Cross-Encoder reranker interface, deterministic offline scorer, and neural ST adapter."""

from __future__ import annotations

from abc import ABC, abstractmethod
import math
import os
from typing import Any, Callable

from know_ai.models import RetrievedChunk
from know_ai.text import extract_code_identifiers, tokenize

DEFAULT_CROSS_ENCODER_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"


def sigmoid_logit(raw: float) -> float:
    """Numerically stable sigmoid mapping raw Cross-Encoder logits into (0.0, 1.0)."""
    clamped = max(-60.0, min(60.0, float(raw)))
    if clamped >= 0.0:
        z = math.exp(-clamped)
        return 1.0 / (1.0 + z)
    z = math.exp(clamped)
    return z / (1.0 + z)


class CrossEncoderReranker(ABC):
    """Pluggable pairwise Cross-Encoder reranker."""

    @abstractmethod
    def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        *,
        term_idf_fn: Callable[[str], float] | None = None,
        query_entities: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        ...

    def backend_info(self) -> dict[str, Any]:
        return {"backend": "deterministic", "model": "deterministic-cross-feature-v1", "status": "ok"}


class DeterministicCrossEncoder(CrossEncoderReranker):
    """Offline deterministic pairwise cross-feature scorer calibrated to [0.0, 1.0].

    Evaluates query-chunk interaction across:
    - IDF-weighted term coverage
    - Adjacent phrase / bigram overlap
    - Section-path heading alignment
    - Single-row table alignment (for Markdown table chunks)
    - Exact code/policy identifier matching
    - Multi-hop graph & entity corroboration
    """

    def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        *,
        term_idf_fn: Callable[[str], float] | None = None,
        query_entities: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        if not candidates:
            return []

        q_tokens = tokenize(query)
        q_unique = list(dict.fromkeys(q_tokens))
        q_bigrams = {f"{q_tokens[i]} {q_tokens[i + 1]}" for i in range(len(q_tokens) - 1)}
        q_codes = extract_code_identifiers(query)
        q_ents = set(query_entities or [])

        # Detect table-seeking cues (SLA/KPI/metric/tier/port/timeout/quota/limit/表/标准/阈值)
        q_low = query.lower()
        table_intent = any(
            cue in q_low
            for cue in (
                "sla",
                "slo",
                "kpi",
                "p95",
                "p99",
                "rto",
                "rpo",
                "tier",
                "sev",
                "limit",
                "quota",
                "timeout",
                "latency",
                "table",
                "threshold",
                "延迟",
                "指标",
                "等级",
                "配额",
                "阈值",
                "表",
            )
        )

        # Normalize raw channel scores across candidate pool for stable calibration
        max_bm25 = max((c.bm25_score for c in candidates), default=0.0)
        max_vec = max((c.vector_score for c in candidates), default=0.0)
        max_graph = max((c.graph_score for c in candidates), default=0.0)

        for cand in candidates:
            ch = cand.chunk
            full_text = f"{ch.section_path}\n{ch.text}"
            c_tokens = tokenize(full_text)
            c_set = set(c_tokens)
            sec_set = set(tokenize(ch.section_path))
            c_bigrams = {f"{c_tokens[i]} {c_tokens[i + 1]}" for i in range(len(c_tokens) - 1)}
            c_low = full_text.lower()

            # 1. IDF-weighted query term coverage
            if q_unique:
                total_w = 0.0
                matched_w = 0.0
                for tok in q_unique:
                    w = term_idf_fn(tok) if term_idf_fn is not None else 1.0
                    w = max(0.25, w)
                    total_w += w
                    if tok in c_set:
                        matched_w += w
                idf_coverage = matched_w / max(1e-9, total_w)
            else:
                idf_coverage = 0.0

            # 2. Bigram / proximity match
            bigram_ratio = (len(q_bigrams & c_bigrams) / len(q_bigrams)) if q_bigrams else 0.0

            # 3. Heading / section-path alignment
            sec_overlap = (len(set(q_unique) & sec_set) / max(1, min(len(q_unique), 4))) if q_unique else 0.0

            # 4. Table single-row alignment (crucial when a table has many rows)
            table_row_score = 0.0
            if ch.chunk_type == "table" and q_unique:
                rows = [r for r in ch.text.splitlines() if r.strip().startswith("|")]
                best_row_cov = 0.0
                for row in rows[2:]:  # skip header + separator
                    row_toks = set(tokenize(row))
                    cov = len(set(q_unique) & row_toks) / max(1, min(len(q_unique), 5))
                    if cov > best_row_cov:
                        best_row_cov = cov
                table_row_score = best_row_cov * (1.25 if table_intent else 0.9)

            # 5. Exact technical code/policy ID interaction
            code_bonus = 0.0
            code_penalty = 0.0
            if q_codes:
                matched_codes = sum(1 for code in q_codes if code in c_low)
                if matched_codes == len(q_codes):
                    code_bonus = 0.30
                elif matched_codes > 0:
                    code_bonus = 0.12
                else:
                    # Query asked for a specific code ID that does not exist in this chunk
                    code_penalty = -0.28

            # 6. Graph + entity corroboration (vital for multi-hop queries where surface overlap is partial)
            ent_overlap = 0.0
            if q_ents and ch.entities:
                ent_overlap = len(q_ents & set(ch.entities)) / len(q_ents)
            multi_hop_signal = 0.0
            if cand.graph_score > 0.0 and cand.graph_paths:
                has_hop = any("->" in p or "<-" in p for p in cand.graph_paths)
                norm_g = cand.graph_score / max(1e-9, max_graph)
                multi_hop_signal = norm_g * (0.26 if has_hop else 0.10)

            # 7. Normalized retrieval channel priors
            bm25_norm = (cand.bm25_score / max_bm25) if max_bm25 > 0 else 0.0
            vec_norm = cand.vector_score  # already cosine in [0, 1]
            # Multi-channel agreement bonus
            channel_bonus = 0.05 * max(0, len(cand.sources) - 1)

            # 8. Lifecycle penalty if deprecated ever slips in (e.g. include_deprecated=True)
            lifecycle_adj = -0.18 if ch.lifecycle_status in {"deprecated", "expired"} else 0.0

            raw_score = (
                0.38 * idf_coverage
                + 0.12 * bigram_ratio
                + 0.14 * sec_overlap
                + 0.14 * table_row_score
                + 0.14 * vec_norm
                + 0.08 * bm25_norm
                + 0.08 * ent_overlap
                + multi_hop_signal
                + channel_bonus
                + code_bonus
                + code_penalty
                + lifecycle_adj
            )

            # Bound smoothly to [0.0, 1.0]
            cand.rerank_score = max(0.0, min(1.0, raw_score))

        candidates.sort(key=lambda c: (-c.rerank_score, -c.rrf_score, c.chunk.chunk_id))
        return candidates

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "deterministic",
            "model": "deterministic-cross-feature-v1",
            "status": "ok",
        }


class SentenceTransformersCrossEncoder(CrossEncoderReranker):
    """Phase 2B neural Cross-Encoder adapter using sentence-transformers."""

    def __init__(
        self,
        model_name: str = DEFAULT_CROSS_ENCODER_MODEL,
        *,
        device: str | None = None,
        model: Any | None = None,
    ) -> None:
        self.model_name = (model_name or DEFAULT_CROSS_ENCODER_MODEL).strip()
        if not self.model_name:
            raise ValueError("CROSS_ENCODER_MODEL must not be empty")
        self.device = (device or os.environ.get("CROSS_ENCODER_DEVICE", "cpu")).strip() or "cpu"
        self._model = model

    def _load(self):
        if self._model is None:
            try:
                from sentence_transformers import CrossEncoder  # type: ignore
            except ImportError as exc:
                raise RuntimeError(
                    "sentence-transformers is required for RERANKER_BACKEND=cross-encoder. "
                    "Install with: uv pip install -e '.[rerank]'"
                ) from exc
            self._model = CrossEncoder(self.model_name, device=self.device)
        return self._model

    def warmup(self) -> None:
        """Eagerly load the neural Cross-Encoder model into memory."""
        self._load()

    def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        *,
        term_idf_fn: Callable[[str], float] | None = None,
        query_entities: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        if not candidates:
            return []
        model = self._load()
        pairs = [(query, f"{c.chunk.section_path}\n{c.chunk.text}") for c in candidates]
        scores = model.predict(pairs)
        for cand, raw in zip(candidates, scores):
            prob = sigmoid_logit(float(raw))
            # Preserve principled version governance penalty when deprecated/expired chunks are included
            if cand.chunk.lifecycle_status in {"deprecated", "expired"}:
                prob = max(0.0, prob - 0.18)
            cand.rerank_score = max(0.0, min(1.0, prob))
        candidates.sort(key=lambda c: (-c.rerank_score, -c.rrf_score, c.chunk.chunk_id))
        return candidates

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "cross-encoder",
            "model": self.model_name,
            "device": self.device,
            "loaded": self._model is not None,
            "status": "ok",
        }
