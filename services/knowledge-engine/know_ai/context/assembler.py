"""Token-budgeted Unified Agent Context Assembler (Knowledge + Memory + Skills)."""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Any

from know_ai.models import QueryRequest

if TYPE_CHECKING:
    from know_ai.engine import KnowledgeEngine


def estimate_tokens(text: str) -> int:
    """Deterministic bilingual token estimator (~4 ASCII chars/token, ~1.5 tokens/CJK char)."""
    if not text:
        return 0
    cjk_chars = 0
    other_chars = 0
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf":
            cjk_chars += 1
        else:
            other_chars += 1
    return int(math.ceil(cjk_chars * 1.5 + other_chars / 4.0))


def truncate_to_token_budget(text: str, max_tokens: int) -> tuple[str, bool]:
    """Deterministically truncate text so estimate_tokens(result) <= max_tokens."""
    if max_tokens <= 0 or not text:
        return "", bool(text)
    if estimate_tokens(text) <= max_tokens:
        return text, False

    # Binary search largest character prefix that fits with ellipsis
    suffix = "..." if max_tokens >= 2 else ""
    lo, hi = 0, len(text)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid].rstrip() + suffix
        if estimate_tokens(candidate) <= max_tokens:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best, True


class ContextAssembler:
    """Orchestrates Knowledge, Memory, and Skill pillars into a single budget-bounded ContextBundle."""

    def __init__(self, engine: "KnowledgeEngine") -> None:
        self.engine = engine

    def assemble(
        self,
        *,
        query: str,
        tenant_id: str,
        user_id: str,
        acl_scopes: list[str],
        kb_ids: list[str] | None = None,
        session_id: str | None = None,
        agent_id: str | None = None,
        token_budget: int = 2000,
        include_knowledge: bool = True,
        include_memory: bool = True,
        include_skills: bool = True,
        top_k_knowledge: int = 3,
        top_k_memory: int = 4,
        top_k_skills: int = 2,
        include_deprecated: bool = False,
    ) -> dict[str, Any]:
        q = (query or "").strip()
        tid = (tenant_id or "").strip()
        uid = (user_id or "").strip()
        if not q:
            raise ValueError("query is required")
        if not tid:
            raise ValueError("tenant_id is required")
        if include_memory and not uid:
            raise ValueError("user_id is required when include_memory=true")

        budget = max(64, min(int(token_budget or 2000), 32000))
        t_total = time.perf_counter()

        knowledge_ms = 0.0
        memory_ms = 0.0
        skill_ms = 0.0

        # Pillar 1: Knowledge (Hybrid RAG + Citations + Abstention)
        knowledge_payload: dict[str, Any] = {
            "enabled": bool(include_knowledge),
            "abstained": True,
            "abstention_reason": "disabled" if not include_knowledge else None,
            "confidence": 0.0,
            "answer": "",
            "citations": [],
            "conflict_warnings": [],
            "retrieved_chunks": [],
            "generation_mode": "disabled",
        }
        if include_knowledge:
            t0 = time.perf_counter()
            q_req = QueryRequest(
                query=q,
                tenant_id=tid,
                acl_scopes=list(acl_scopes or []),
                kb_ids=list(kb_ids or []),
                top_k=max(1, min(int(top_k_knowledge or 3), 20)),
                include_deprecated=bool(include_deprecated),
            )
            q_resp = self.engine.query(q_req)
            knowledge_ms = (time.perf_counter() - t0) * 1000.0
            q_dict = q_resp.to_dict()
            knowledge_payload = {
                "enabled": True,
                "abstained": q_dict["abstained"],
                "abstention_reason": q_dict["abstention_reason"],
                "confidence": q_dict["confidence"],
                "answer": q_dict["answer"],
                "citations": q_dict["citations"],
                "conflict_warnings": q_dict["conflict_warnings"],
                "retrieved_chunks": q_dict["retrieved_chunks"],
                "generation_mode": q_dict["generation_mode"],
                "generator_model": q_dict["generator_model"],
            }

        # Pillar 2: Layered User Memory (strictly tenant_id + user_id isolated)
        memory_hits_raw: list[dict[str, Any]] = []
        if include_memory:
            t0 = time.perf_counter()
            m_res = self.engine.memory_engine.search_memories(
                query=q,
                tenant_id=tid,
                user_id=uid,
                top_k=max(1, min(int(top_k_memory or 4), 20)),
                agent_id=agent_id,
                session_id=session_id,
            )
            memory_ms = (time.perf_counter() - t0) * 1000.0
            memory_hits_raw = list(m_res.get("hits") or [])

        # Pillar 3: ACL-filtered Skill Intent Router
        skill_abstained = True
        skill_reason: str | None = "disabled" if not include_skills else None
        skill_hits_raw: list[dict[str, Any]] = []
        if include_skills:
            t0 = time.perf_counter()
            s_res = self.engine.skill_engine.route_skills(
                query=q,
                tenant_id=tid,
                acl_scopes=list(acl_scopes or []),
                top_k=max(1, min(int(top_k_skills or 2), 10)),
            )
            skill_ms = (time.perf_counter() - t0) * 1000.0
            skill_abstained = bool(s_res.get("abstained", True))
            skill_reason = s_res.get("abstention_reason")
            skill_hits_raw = list(s_res.get("matched_skills") or [])

        # Assembly & Deterministic Token Budget Enforcement
        t_asm = time.perf_counter()
        # Reserve small framing budget for Markdown headers between sections
        framing_overhead = 20
        usable_budget = max(32, budget - framing_overhead)

        has_k = include_knowledge and bool(knowledge_payload.get("answer"))
        has_m = include_memory and bool(memory_hits_raw)
        has_s = include_skills and bool(skill_hits_raw)

        # Base proportional weights: Knowledge 50%, Memory 25%, Skills 25% (redistributed across active pillars)
        weights = {
            "knowledge": 0.50 if has_k else 0.0,
            "memory": 0.25 if has_m else 0.0,
            "skills": 0.25 if has_s else 0.0,
        }
        w_sum = sum(weights.values())
        if w_sum > 0:
            k_cap = int(usable_budget * (weights["knowledge"] / w_sum))
            m_cap = int(usable_budget * (weights["memory"] / w_sum))
            s_cap = max(0, usable_budget - k_cap - m_cap) if has_s else 0
            if not has_s and has_k:
                k_cap = usable_budget - m_cap
            elif not has_s and not has_k and has_m:
                m_cap = usable_budget
        else:
            k_cap = m_cap = s_cap = 0

        truncated = False

        # Fit Knowledge text
        k_section_text = ""
        if has_k and k_cap > 0:
            k_lines = [knowledge_payload["answer"]]
            if knowledge_payload.get("conflict_warnings"):
                k_lines.append("Warnings: " + " | ".join(knowledge_payload["conflict_warnings"]))
            raw_k = "\n".join(k_lines)
            k_section_text, k_trunc = truncate_to_token_budget(raw_k, k_cap)
            truncated = truncated or k_trunc
            if k_trunc:
                knowledge_payload["answer"] = k_section_text

        # Fit Memory items
        fitted_memories: list[dict[str, Any]] = []
        m_lines: list[str] = []
        m_used = 0
        if has_m and m_cap > 0:
            for item in memory_hits_raw:
                key_part = f" ({item['memory_key']})" if item.get("memory_key") else ""
                line = f"- [{item['memory_type']}{key_part}] {item['content']}"
                line_toks = estimate_tokens(line)
                if m_used + line_toks <= m_cap:
                    m_lines.append(line)
                    fitted_memories.append(item)
                    m_used += line_toks
                else:
                    remaining = m_cap - m_used
                    if remaining >= 10:
                        trimmed_line, _ = truncate_to_token_budget(line, remaining)
                        if trimmed_line:
                            m_lines.append(trimmed_line)
                            cloned = dict(item)
                            cloned["content"] = trimmed_line
                            fitted_memories.append(cloned)
                            m_used += estimate_tokens(trimmed_line)
                    truncated = True
                    break
        m_section_text = "\n".join(m_lines)

        # Fit Skill instructions
        fitted_skills: list[dict[str, Any]] = []
        s_blocks: list[str] = []
        s_used = 0
        if has_s and s_cap > 0:
            for sk in skill_hits_raw:
                block = f"### Skill: {sk['name']} (`{sk['skill_id']}@{sk['version']}`)\n{sk['instructions']}"
                block_toks = estimate_tokens(block)
                if s_used + block_toks <= s_cap:
                    s_blocks.append(block)
                    fitted_skills.append(sk)
                    s_used += block_toks
                else:
                    remaining = s_cap - s_used
                    if remaining >= 12:
                        trimmed_block, _ = truncate_to_token_budget(block, remaining)
                        if trimmed_block:
                            s_blocks.append(trimmed_block)
                            cloned = dict(sk)
                            cloned["instructions"] = trimmed_block
                            fitted_skills.append(cloned)
                            s_used += estimate_tokens(trimmed_block)
                    truncated = True
                    break
        s_section_text = "\n\n".join(s_blocks)

        # Compile final ready-to-inject prompt context and guarantee total <= token_budget
        sections: list[str] = []
        if k_section_text:
            sections.append(f"## Grounded Knowledge\n{k_section_text}")
        if m_section_text:
            sections.append(f"## User Memory ({uid})\n{m_section_text}")
        if s_section_text:
            sections.append(f"## Active Skills\n{s_section_text}")

        compiled_context = "\n\n".join(sections).strip()
        if estimate_tokens(compiled_context) > budget:
            compiled_context, extra_trunc = truncate_to_token_budget(compiled_context, budget)
            truncated = truncated or extra_trunc

        k_toks = estimate_tokens(k_section_text)
        m_toks = estimate_tokens(m_section_text)
        s_toks = estimate_tokens(s_section_text)
        total_toks = estimate_tokens(compiled_context)

        # Ensure reported component sum never exceeds total or budget
        if total_toks > budget:
            compiled_context, _ = truncate_to_token_budget(compiled_context, budget)
            total_toks = estimate_tokens(compiled_context)
            truncated = True

        assembly_ms = (time.perf_counter() - t_asm) * 1000.0
        total_ms = (time.perf_counter() - t_total) * 1000.0

        return {
            "query": q,
            "tenant_id": tid,
            "user_id": uid,
            "kb_ids": list(kb_ids or []),
            "knowledge": knowledge_payload,
            "memories": fitted_memories,
            "skills": {
                "enabled": bool(include_skills),
                "abstained": skill_abstained,
                "abstention_reason": skill_reason,
                "matched_skills": fitted_skills,
            },
            "compiled_prompt_context": compiled_context,
            "token_budget": budget,
            "token_usage": {
                "knowledge": k_toks,
                "memory": m_toks,
                "skills": s_toks,
                "total": total_toks,
                "truncated": truncated,
            },
            "latency_breakdown": {
                "knowledge_ms": round(knowledge_ms, 3),
                "memory_ms": round(memory_ms, 3),
                "skill_ms": round(skill_ms, 3),
                "assembly_ms": round(assembly_ms, 3),
                "total_ms": round(total_ms, 3),
            },
        }
