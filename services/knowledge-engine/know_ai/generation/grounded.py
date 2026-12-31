"""Grounded context/answer builder with explicit citations and calibrated Abstention Gate."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from know_ai.generation.synthesizer import (
    AnswerSynthesizer,
    ExtractiveSynthesizer,
    sanitize_secret_text,
    verify_grounded_synthesis,
)
from know_ai.models import Citation, QueryRequest, RetrievedChunk
from know_ai.retrieval.pipeline import PipelineConfig
from know_ai.text import extract_code_identifiers, tokenize

_SENT_SPLIT_RE = re.compile(r"(?<=[。！？.!?])\s+|\n+")


@dataclass
class GroundedBuildResult:
    answer: str
    abstained: bool
    abstention_reason: str | None
    confidence: float
    citations: list[Citation]
    conflict_warnings: list[str]
    generation_mode: str = "extractive"
    generator_model: str = "deterministic-extractive-v1"
    fallback_reason: str | None = None


class GroundedAnswerBuilder:
    """Builds traceable, citation-grounded answers and enforces the Abstention Gate."""

    def __init__(self, synthesizer: AnswerSynthesizer | None = None) -> None:
        self.synthesizer: AnswerSynthesizer = synthesizer or ExtractiveSynthesizer()

    def build(
        self,
        req: QueryRequest,
        retrieved: list[RetrievedChunk],
        cfg: PipelineConfig,
        *,
        term_idf_fn: Callable[[str], float] | None = None,
        query_entities: list[str] | None = None,
    ) -> tuple[str, bool, str | None, float, list[Citation], list[str]]:
        res = self.build_with_metadata(
            req,
            retrieved,
            cfg,
            term_idf_fn=term_idf_fn,
            query_entities=query_entities,
        )
        return (
            res.answer,
            res.abstained,
            res.abstention_reason,
            res.confidence,
            res.citations,
            res.conflict_warnings,
        )

    def build_with_metadata(
        self,
        req: QueryRequest,
        retrieved: list[RetrievedChunk],
        cfg: PipelineConfig,
        *,
        term_idf_fn: Callable[[str], float] | None = None,
        query_entities: list[str] | None = None,
    ) -> GroundedBuildResult:
        if not retrieved:
            return GroundedBuildResult(
                answer="I cannot answer this request because no authorized active knowledge matches the query under your current tenant and ACL permissions.",
                abstained=True,
                abstention_reason="no_authorized_evidence",
                confidence=0.0,
                citations=[],
                conflict_warnings=[],
                generation_mode="extractive",
                generator_model=self.synthesizer.model_name,
                fallback_reason=None,
            )

        top = retrieved[0]
        top_score = float(top.rerank_score)

        # Compute query-to-evidence grounding ratio across top-3 retrieved chunks
        q_tokens = list(dict.fromkeys(tokenize(req.query)))
        q_codes = extract_code_identifiers(req.query)
        evidence_pool = retrieved[:3]
        pool_text = "\n".join(f"{rc.chunk.section_path}\n{rc.chunk.text}" for rc in evidence_pool)
        pool_tokens = set(tokenize(pool_text))
        pool_low = pool_text.lower()

        if q_tokens:
            total_w = 0.0
            matched_w = 0.0
            for tok in q_tokens:
                w = max(0.25, term_idf_fn(tok) if term_idf_fn is not None else 1.0)
                total_w += w
                if tok in pool_tokens:
                    matched_w += w
            grounding_cov = matched_w / max(1e-9, total_w)
        else:
            grounding_cov = 0.0

        # Check whether query's exact technical identifiers appear in evidence
        missing_codes = [code for code in q_codes if code not in pool_low]
        has_graph_evidence = any(rc.graph_score > 0.0 and any("->" in p or "<-" in p for p in rc.graph_paths) for rc in evidence_pool)

        # Cross-lingual grounding support (e.g. CJK query matched against English doc via ontology alias + concept vector)
        q_has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in req.query)
        top_has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in top.chunk.text)
        is_cross_lingual = q_has_cjk != top_has_cjk
        q_ents = set(query_entities or [])
        entity_grounded = bool(q_ents and any(q_ents & set(rc.chunk.entities) for rc in evidence_pool))
        cross_lingual_grounded = is_cross_lingual and (entity_grounded or top.vector_score >= 0.35)

        effective_grounding = max(
            grounding_cov,
            0.55 if has_graph_evidence else 0.0,
            max(0.45, top.vector_score) if cross_lingual_grounded else 0.0,
        )

        # Calibrated confidence combines rerank score and lexical/graph/cross-lingual grounding
        confidence = max(0.0, min(1.0, 0.72 * top_score + 0.28 * effective_grounding))

        # Abstention Gate (active in full veKnow pipeline B3; runs strictly BEFORE any LLM call)
        if cfg.enable_abstention_gate:
            if q_codes and len(missing_codes) == len(q_codes):
                return GroundedBuildResult(
                    answer=f"I cannot answer because the referenced identifier(s) ({', '.join(c.upper() for c in missing_codes)}) are not present in authorized active knowledge.",
                    abstained=True,
                    abstention_reason="unsupported_identifier",
                    confidence=round(confidence * 0.5, 4),
                    citations=[],
                    conflict_warnings=[],
                    generation_mode="extractive",
                    generator_model=self.synthesizer.model_name,
                    fallback_reason=None,
                )
            effective_score = max(top_score, confidence if cross_lingual_grounded else top_score)
            if effective_score < cfg.abstention_threshold:
                return GroundedBuildResult(
                    answer=f"I cannot provide a verified answer because retrieval confidence ({top_score:.2f}) is below the abstention threshold ({cfg.abstention_threshold:.2f}).",
                    abstained=True,
                    abstention_reason="low_rerank_confidence",
                    confidence=round(confidence, 4),
                    citations=[],
                    conflict_warnings=[],
                    generation_mode="extractive",
                    generator_model=self.synthesizer.model_name,
                    fallback_reason=None,
                )
            if effective_grounding < 0.24:
                return GroundedBuildResult(
                    answer="I cannot answer this question because the retrieved documents do not contain sufficient grounded evidence for the requested facts.",
                    abstained=True,
                    abstention_reason="unsupported_fact",
                    confidence=round(confidence * 0.75, 4),
                    citations=[],
                    conflict_warnings=[],
                    generation_mode="extractive",
                    generator_model=self.synthesizer.model_name,
                    fallback_reason=None,
                )
            if effective_grounding < 0.10:
                return GroundedBuildResult(
                    answer="I cannot answer this question because the evidence coverage is insufficient to verify the requested claim.",
                    abstained=True,
                    abstention_reason="insufficient_evidence",
                    confidence=round(confidence * 0.6, 4),
                    citations=[],
                    conflict_warnings=[],
                    generation_mode="extractive",
                    generator_model=self.synthesizer.model_name,
                    fallback_reason=None,
                )

        # Select supporting chunks (top chunk + strongly relevant/conflicting/multi-hop companions)
        selected: list[RetrievedChunk] = [top]
        seen_ids = {top.chunk.chunk_id}
        for rc in retrieved[1:4]:
            if rc.chunk.chunk_id in seen_ids:
                continue
            is_conflict_partner = rc.chunk.doc_id in top.chunk.conflict_doc_ids or top.chunk.doc_id in rc.chunk.conflict_doc_ids
            is_close_score = rc.rerank_score >= max(0.28, top_score * 0.72)
            is_graph_companion = rc.graph_score > 0.0 and any("->" in p or "<-" in p for p in rc.graph_paths)
            if is_conflict_partner or is_close_score or is_graph_companion:
                selected.append(rc)
                seen_ids.add(rc.chunk.chunk_id)
            if len(selected) >= 3:
                break

        # Collect conflict warnings
        conflict_warnings: list[str] = []
        seen_pairs: set[tuple[str, str]] = set()
        for rc in selected:
            if rc.chunk.lifecycle_status == "conflicted" and rc.chunk.conflict_doc_ids:
                for partner in rc.chunk.conflict_doc_ids:
                    pair = tuple(sorted((rc.chunk.doc_id, partner)))
                    if pair not in seen_pairs:
                        seen_pairs.add(pair)
                        conflict_warnings.append(
                            f"Active policy conflict detected between {pair[0]} and {pair[1]}; confirm with policy owner before execution."
                        )

        # Extract grounded snippets and assemble citations
        answer_lines: list[str] = []
        citations: list[Citation] = []
        q_set = set(q_tokens)

        for rc in selected:
            snippet = self._extract_best_snippet(rc, q_set)
            tag = rc.chunk.citation_tag
            status_note = f" [STATUS: {rc.chunk.lifecycle_status.upper()}]" if rc.chunk.lifecycle_status != "active" else ""
            answer_lines.append(f"- {snippet} {tag}{status_note}")
            citations.append(
                Citation(
                    tag=tag,
                    doc_id=rc.chunk.doc_id,
                    version=rc.chunk.version,
                    section_path=rc.chunk.section_path,
                    chunk_id=rc.chunk.chunk_id,
                    score=rc.rerank_score,
                    lifecycle_status=rc.chunk.lifecycle_status,
                    excerpt=snippet[:220],
                )
            )

        if conflict_warnings:
            answer_lines.append("")
            for warn in conflict_warnings:
                answer_lines.append(f"WARNING: {warn}")

        extractive_answer = "\n".join(answer_lines)

        if self.synthesizer.is_llm:
            try:
                llm_text = self.synthesizer.synthesize(req, selected, conflict_warnings)
            except Exception as exc:
                reason = sanitize_secret_text(str(exc) or type(exc).__name__)
                return GroundedBuildResult(
                    answer=extractive_answer,
                    abstained=False,
                    abstention_reason=None,
                    confidence=round(confidence, 4),
                    citations=citations,
                    conflict_warnings=conflict_warnings,
                    generation_mode="extractive_fallback",
                    generator_model=self.synthesizer.model_name,
                    fallback_reason=reason,
                )

            ok, fail_reason, _ = verify_grounded_synthesis(llm_text, selected)
            if ok:
                final_answer = llm_text
                if conflict_warnings and "warning:" not in final_answer.lower():
                    final_answer = final_answer + "\n\n" + "\n".join(f"WARNING: {w}" for w in conflict_warnings)
                return GroundedBuildResult(
                    answer=final_answer,
                    abstained=False,
                    abstention_reason=None,
                    confidence=round(confidence, 4),
                    citations=citations,
                    conflict_warnings=conflict_warnings,
                    generation_mode="llm_grounded",
                    generator_model=self.synthesizer.model_name,
                    fallback_reason=None,
                )

            return GroundedBuildResult(
                answer=extractive_answer,
                abstained=False,
                abstention_reason=None,
                confidence=round(confidence, 4),
                citations=citations,
                conflict_warnings=conflict_warnings,
                generation_mode="extractive_fallback",
                generator_model=self.synthesizer.model_name,
                fallback_reason=fail_reason or "citation_verification_failed",
            )

        return GroundedBuildResult(
            answer=extractive_answer,
            abstained=False,
            abstention_reason=None,
            confidence=round(confidence, 4),
            citations=citations,
            conflict_warnings=conflict_warnings,
            generation_mode="extractive",
            generator_model=self.synthesizer.model_name,
            fallback_reason=None,
        )

    @staticmethod
    def _extract_best_snippet(rc: RetrievedChunk, q_set: set[str]) -> str:
        ch = rc.chunk
        if ch.chunk_type == "table":
            lines = [ln.strip() for ln in ch.text.splitlines() if ln.strip()]
            if len(lines) >= 3:
                header = lines[0]
                data_rows = lines[2:]
                best_row = max(
                    data_rows,
                    key=lambda r: (len(q_set & set(tokenize(r))), -len(r)),
                )
                return f"Table ({header}) -> {best_row}"
            return ch.text.replace("\n", " ")[:240]

        segments = [s.strip() for s in _SENT_SPLIT_RE.split(ch.text) if s.strip()]
        if not segments:
            return ch.text[:240]
        ranked = sorted(
            segments,
            key=lambda s: (len(q_set & set(tokenize(s))), 1 if any(c.isdigit() for c in s) else 0),
            reverse=True,
        )
        chosen = ranked[:2]
        snippet = " ".join(chosen)
        return snippet[:300]
