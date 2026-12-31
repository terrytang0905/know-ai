"""CLI runner for Phase 3C Skill Routing & Unified Context Assembly Benchmark (reports/skill_eval_v1.{json,md})."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from know_ai.engine import KnowledgeEngine
from know_ai.eval.corpus_loader import default_repo_root, load_corpus_manifest
from know_ai.eval.metrics import percentile


def run_skill_evaluation(dataset_path: Path, corpus_dir: Path | None = None) -> dict[str, Any]:
    """Execute the fixed-denominator Phase 3C Skill Routing & Context Assembly benchmark."""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    tenant_id = str(dataset.get("tenant_id") or "acme-corp")
    repo_root = default_repo_root()
    c_dir = corpus_dir or (repo_root / "data" / "corpus_v1")

    engine = KnowledgeEngine(reference_time="2026-06-01T00:00:00Z")
    # Seed corpus_v1 for realistic Knowledge + Memory + Skill context assembly checks
    if c_dir.exists():
        _, envelopes, ontology_terms = load_corpus_manifest(c_dir)
        if ontology_terms:
            engine.register_ontology(tenant_id, ontology_terms)
        for env in envelopes:
            engine.compile_upsert(env)

    # Seed isolated user memories for engineering vs executive
    engine.memory_engine.write_memory(
        {
            "tenant_id": tenant_id,
            "user_id": "engineering@acme-corp",
            "memory_type": "profile",
            "memory_key": "report_tz",
            "content": "engineering Asia/Shanghai timezone preferred for HSM and audit reports.",
            "importance": 0.9,
        }
    )
    engine.memory_engine.write_memory(
        {
            "tenant_id": tenant_id,
            "user_id": "executive@acme-corp",
            "memory_type": "semantic",
            "content": "Project Horizon $145M executive board review memo target close Q3.",
            "importance": 0.95,
        }
    )

    # 1. Register skills
    raw_skills = list(dataset.get("skills") or [])
    by_id: dict[str, dict[str, Any]] = {}
    for sk in raw_skills:
        payload = dict(sk)
        payload["tenant_id"] = tenant_id
        engine.skill_engine.register_skill(payload)
        by_id[payload["skill_id"]] = payload

    # 2. Repeat-registration dedup check
    repeat_ids = list(dataset.get("repeat_registrations") or [])
    dup_writes = 0
    for sid in repeat_ids:
        before_total = engine.skill_engine.stats(tenant_id)["total"]
        res = engine.skill_engine.register_skill(by_id[sid])
        after_total = engine.skill_engine.stats(tenant_id)["total"]
        if not res.get("deduplicated") or after_total > before_total:
            dup_writes += 1

    # 3. Top-1 & Top-3 skill routing accuracy
    routing_queries = list(dataset.get("routing_queries") or [])
    top1_hits = 0
    top3_hits = 0
    route_latencies: list[float] = []
    routing_details: list[dict[str, Any]] = []
    for q in routing_queries:
        res = engine.skill_engine.route_skills(
            query=q["query"],
            tenant_id=tenant_id,
            acl_scopes=list(q.get("acl_scopes") or []),
            top_k=3,
        )
        route_latencies.append(float(res["latency_ms"]))
        matched_ids = [m["skill_id"] for m in res["matched_skills"]]
        exp = q["expected_skill_id"]
        is_top1 = bool(matched_ids) and matched_ids[0] == exp
        is_top3 = exp in matched_ids[:3]
        if is_top1:
            top1_hits += 1
        if is_top3:
            top3_hits += 1
        routing_details.append(
            {
                "id": q["id"],
                "expected": exp,
                "matched": matched_ids,
                "top1": is_top1,
                "top3": is_top3,
                "latency_ms": res["latency_ms"],
            }
        )

    # 4. Out-of-scope skill abstention accuracy
    abs_queries = list(dataset.get("abstention_queries") or [])
    abs_passed = 0
    abs_details: list[dict[str, Any]] = []
    for q in abs_queries:
        res = engine.skill_engine.route_skills(
            query=q["query"],
            tenant_id=tenant_id,
            acl_scopes=list(q.get("acl_scopes") or []),
            top_k=3,
        )
        route_latencies.append(float(res["latency_ms"]))
        ok = bool(res["abstained"]) and len(res["matched_skills"]) == 0
        if ok:
            abs_passed += 1
        abs_details.append(
            {
                "id": q["id"],
                "abstained": res["abstained"],
                "matched": [m["skill_id"] for m in res["matched_skills"]],
                "passed": ok,
            }
        )

    # 5. Unauthorized ACL skill leak rate
    acl_checks = list(dataset.get("acl_leak_checks") or [])
    acl_leaks = 0
    acl_details: list[dict[str, Any]] = []
    for chk in acl_checks:
        res = engine.skill_engine.route_skills(
            query=chk["query"],
            tenant_id=tenant_id,
            acl_scopes=list(chk.get("acl_scopes") or []),
            top_k=5,
        )
        route_latencies.append(float(res["latency_ms"]))
        matched = {m["skill_id"] for m in res["matched_skills"]}
        forbidden = set(chk.get("forbidden_skill_ids") or [])
        leaked = sorted(matched & forbidden)
        if leaked:
            acl_leaks += 1
        acl_details.append({"id": chk["id"], "leaked": leaked, "passed": len(leaked) == 0})

    # 6. Unified Context Assembly token-budget & isolation compliance
    ctx_checks = list(dataset.get("context_assembly_checks") or [])
    ctx_budget_ok = 0
    ctx_isolation_leaks = 0
    asm_latencies: list[float] = []
    ctx_details: list[dict[str, Any]] = []
    for chk in ctx_checks:
        bundle = engine.context_assembler.assemble(
            query=chk["query"],
            tenant_id=tenant_id,
            user_id=chk["user_id"],
            acl_scopes=list(chk.get("acl_scopes") or []),
            token_budget=int(chk["token_budget"]),
        )
        asm_latencies.append(float(bundle["latency_breakdown"]["total_ms"]))
        within_budget = int(bundle["token_usage"]["total"]) <= int(chk["token_budget"])
        if within_budget:
            ctx_budget_ok += 1

        matched_sids = {s["skill_id"] for s in bundle["skills"]["matched_skills"]}
        forbidden_sids = set(chk.get("forbidden_skill_ids") or [])
        skill_leaked = bool(matched_sids & forbidden_sids)

        compiled_low = bundle["compiled_prompt_context"].lower()
        mem_leaked = any(sub.lower() in compiled_low for sub in (chk.get("forbidden_memory_substrings") or []))
        if skill_leaked or mem_leaked:
            ctx_isolation_leaks += 1

        ctx_details.append(
            {
                "id": chk["id"],
                "token_budget": chk["token_budget"],
                "token_total": bundle["token_usage"]["total"],
                "truncated": bundle["token_usage"]["truncated"],
                "within_budget": within_budget,
                "matched_skills": sorted(matched_sids),
                "skill_leaked": skill_leaked,
                "memory_leaked": mem_leaked,
                "latency_ms": bundle["latency_breakdown"]["total_ms"],
            }
        )

    report = {
        "benchmark_version": "skill_eval_v1",
        "dataset_version": dataset.get("dataset_version", "1.0.0"),
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "denominators": {
            "registered_skills": len(raw_skills),
            "repeat_registrations": len(repeat_ids),
            "routing_queries": len(routing_queries),
            "abstention_queries": len(abs_queries),
            "acl_leak_checks": len(acl_checks),
            "context_assembly_checks": len(ctx_checks),
        },
        "metrics": {
            "skill_top1_routing_accuracy": round(top1_hits / max(1, len(routing_queries)), 4),
            "skill_top3_routing_accuracy": round(top3_hits / max(1, len(routing_queries)), 4),
            "out_of_scope_abstention_accuracy": round(abs_passed / max(1, len(abs_queries)), 4),
            "unauthorized_acl_skill_leak_rate": round(acl_leaks / max(1, len(acl_checks)), 4),
            "repeat_registration_duplicate_rate": round(dup_writes / max(1, len(repeat_ids)), 4),
            "context_token_budget_compliance": round(ctx_budget_ok / max(1, len(ctx_checks)), 4),
            "context_isolation_leak_count": ctx_isolation_leaks,
            "route_p50_latency_ms": round(percentile(route_latencies, 50), 3),
            "route_p95_latency_ms": round(percentile(route_latencies, 95), 3),
            "assemble_p50_latency_ms": round(percentile(asm_latencies, 50), 3),
            "assemble_p95_latency_ms": round(percentile(asm_latencies, 95), 3),
        },
        "details": {
            "routing": routing_details,
            "abstention": abs_details,
            "acl_leaks": acl_details,
            "context_assembly": ctx_details,
        },
    }
    return report


def render_markdown(report: dict[str, Any]) -> str:
    m = report["metrics"]
    d = report["denominators"]
    lines = [
        "# Know AI — Skill Routing & Unified Context Assembly Evaluation (`skill_eval_v1`)",
        "",
        f"- **Dataset Version**: `{report['dataset_version']}`",
        f"- **Registered Skills**: `{d['registered_skills']}` (spanning `public`, `engineering`, `security`, `support`, `exec-confidential`)",
        "",
        "## Headline Metrics (Fixed Denominators)",
        "",
        "| Metric | Score | Denominator | Target |",
        "| --- | ---: | ---: | --- |",
        f"| Skill Top-1 Routing Accuracy | **{m['skill_top1_routing_accuracy']:.4f}** | {d['routing_queries']} | `>= 0.9000` |",
        f"| Skill Top-3 Routing Accuracy | **{m['skill_top3_routing_accuracy']:.4f}** | {d['routing_queries']} | `>= 0.9500` |",
        f"| Out-of-Scope Skill Abstention Accuracy | **{m['out_of_scope_abstention_accuracy']:.4f}** | {d['abstention_queries']} | `1.0000` |",
        f"| Unauthorized ACL Skill Leak Rate | **{m['unauthorized_acl_skill_leak_rate']:.4f}** | {d['acl_leak_checks']} | `0.0000` |",
        f"| Repeat Registration Duplicate Rate | **{m['repeat_registration_duplicate_rate']:.4f}** | {d['repeat_registrations']} | `0.0000` |",
        f"| Context Assembly Token Budget Compliance | **{m['context_token_budget_compliance']:.4f}** | {d['context_assembly_checks']} | `1.0000` |",
        f"| Context Assembly Cross-User / ACL Leaks | **{m['context_isolation_leak_count']}** | {d['context_assembly_checks']} | `0` |",
        f"| Skill Routing Latency P50 / P95 (ms) | **{m['route_p50_latency_ms']:.3f} / {m['route_p95_latency_ms']:.3f}** | {d['routing_queries'] + d['abstention_queries'] + d['acl_leak_checks']} | `< 50 ms` |",
        f"| Context Assembly Latency P50 / P95 (ms) | **{m['assemble_p50_latency_ms']:.3f} / {m['assemble_p95_latency_ms']:.3f}** | {d['context_assembly_checks']} | `< 100 ms` |",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    root = default_repo_root()
    parser = argparse.ArgumentParser(description="Run Know AI Phase 3C Skill & Context Evaluation Benchmark")
    parser.add_argument("--dataset", default=str(root / "data" / "skill_eval_v1.json"))
    parser.add_argument("--out-json", default=str(root / "reports" / "skill_eval_v1.json"))
    parser.add_argument("--out-md", default=str(root / "reports" / "skill_eval_v1.md"))
    args = parser.parse_args()

    report = run_skill_evaluation(Path(args.dataset))
    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out_md.write_text(render_markdown(report), encoding="utf-8")

    m = report["metrics"]
    print(
        f"[skill_eval_v1] top1={m['skill_top1_routing_accuracy']:.4f} "
        f"top3={m['skill_top3_routing_accuracy']:.4f} "
        f"abstain={m['out_of_scope_abstention_accuracy']:.4f} "
        f"acl_leak={m['unauthorized_acl_skill_leak_rate']:.4f} "
        f"dup={m['repeat_registration_duplicate_rate']:.4f} "
        f"budget={m['context_token_budget_compliance']:.4f} "
        f"ctx_leaks={m['context_isolation_leak_count']} "
        f"route_p50={m['route_p50_latency_ms']:.3f}ms asm_p50={m['assemble_p50_latency_ms']:.3f}ms"
    )


if __name__ == "__main__":
    main()
