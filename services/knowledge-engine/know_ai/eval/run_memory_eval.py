"""CLI runner for Phase 3B Layered Agent Memory offline benchmark (reports/memory_eval_v1.{json,md})."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from know_ai.eval.corpus_loader import default_repo_root
from know_ai.eval.metrics import percentile
from know_ai.memory.engine import MemoryEngine
from know_ai.memory.models import parse_iso_utc


def run_memory_evaluation(dataset_path: Path) -> dict[str, Any]:
    """Execute the fixed-denominator Phase 3B memory evaluation benchmark."""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    eval_dt = parse_iso_utc(dataset.get("evaluation_time")) or datetime.now(timezone.utc)
    engine = MemoryEngine(now_fn=lambda: eval_dt)

    # 1. Seed memories chronologically using each item's own created_at
    seed_memories = list(dataset.get("memories") or [])
    for item in seed_memories:
        write_dt = parse_iso_utc(item.get("created_at")) or eval_dt
        engine.write_memory(item, now=write_dt)

    # 2. Repeat-write dedup check
    repeat_writes = list(dataset.get("repeat_writes") or [])
    duplicate_writes_created = 0
    repeat_details: list[dict[str, Any]] = []
    for rw in repeat_writes:
        before_total = engine.stats()["total"]
        res = engine.write_memory(rw, now=eval_dt)
        after_total = engine.stats()["total"]
        created_dup = (not res.get("deduplicated", False)) or (after_total > before_total)
        if created_dup:
            duplicate_writes_created += 1
        repeat_details.append(
            {
                "tenant_id": rw["tenant_id"],
                "user_id": rw["user_id"],
                "memory_type": rw["memory_type"],
                "deduplicated": bool(res.get("deduplicated", False)),
                "created_duplicate": created_dup,
            }
        )

    # 3. Cross-user isolation check
    isolation_checks = list(dataset.get("cross_user_isolation_checks") or [])
    isolation_leaks = 0
    isolation_details: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    for chk in isolation_checks:
        res = engine.search_memories(
            query=chk["query"],
            tenant_id=chk["tenant_id"],
            user_id=chk["user_id"],
            top_k=10,
            now=eval_dt,
        )
        latencies_ms.append(float(res["latency_ms"]))
        hit_ids = {h["memory_id"] for h in res["hits"]}
        forbidden = set(chk.get("forbidden_memory_ids") or [])
        leaked = sorted(hit_ids & forbidden)
        if leaked:
            isolation_leaks += 1
        isolation_details.append(
            {
                "id": chk["id"],
                "leaked_ids": leaked,
                "passed": len(leaked) == 0,
            }
        )

    # 4. Preference superseding accuracy
    sup_checks = list(dataset.get("superseding_checks") or [])
    sup_passed = 0
    sup_details: list[dict[str, Any]] = []
    for chk in sup_checks:
        res = engine.search_memories(
            query=chk["query"],
            tenant_id=chk["tenant_id"],
            user_id=chk["user_id"],
            top_k=5,
            now=eval_dt,
        )
        latencies_ms.append(float(res["latency_ms"]))
        hit_ids = [h["memory_id"] for h in res["hits"]]
        top1_ok = bool(hit_ids) and hit_ids[0] == chk["expected_top1_memory_id"]
        old_excluded = chk["forbidden_memory_id"] not in hit_ids
        ok = top1_ok and old_excluded
        if ok:
            sup_passed += 1
        sup_details.append(
            {
                "id": chk["id"],
                "top1_hit": hit_ids[0] if hit_ids else None,
                "expected_top1": chk["expected_top1_memory_id"],
                "old_excluded": old_excluded,
                "passed": ok,
            }
        )

    # 5. TTL expiration accuracy
    ttl_checks = list(dataset.get("ttl_expiration_checks") or [])
    ttl_passed = 0
    ttl_details: list[dict[str, Any]] = []
    for chk in ttl_checks:
        res = engine.search_memories(
            query=chk["query"],
            tenant_id=chk["tenant_id"],
            user_id=chk["user_id"],
            top_k=5,
            now=eval_dt,
        )
        latencies_ms.append(float(res["latency_ms"]))
        hit_ids = [h["memory_id"] for h in res["hits"]]
        excluded = chk["expired_memory_id"] not in hit_ids
        if excluded:
            ttl_passed += 1
        ttl_details.append(
            {
                "id": chk["id"],
                "expired_memory_id": chk["expired_memory_id"],
                "excluded": excluded,
                "passed": excluded,
            }
        )

    # 6. Explicit forgetting accuracy
    forget_checks = list(dataset.get("forgetting_checks") or [])
    forget_passed = 0
    forget_details: list[dict[str, Any]] = []
    for chk in forget_checks:
        f_res = engine.forget_memory(
            tenant_id=chk["tenant_id"],
            user_id=chk["user_id"],
            memory_id=chk["memory_id"],
        )
        s_res = engine.search_memories(
            query=chk["query"],
            tenant_id=chk["tenant_id"],
            user_id=chk["user_id"],
            top_k=10,
            include_inactive=True,
            now=eval_dt,
        )
        latencies_ms.append(float(s_res["latency_ms"]))
        hit_ids = [h["memory_id"] for h in s_res["hits"]]
        ok = f_res.get("status") == "forgotten" and chk["memory_id"] not in hit_ids
        if ok:
            forget_passed += 1
        forget_details.append(
            {
                "id": chk["id"],
                "memory_id": chk["memory_id"],
                "forget_status": f_res.get("status"),
                "post_forget_hits": len(hit_ids),
                "passed": ok,
            }
        )

    # 7. Retrieval Recall@3 & MRR@5 across episodic, semantic, profile queries
    ret_queries = list(dataset.get("retrieval_queries") or [])
    recall3_hits = 0
    mrr5_sum = 0.0
    by_type: dict[str, dict[str, float]] = {}
    ret_details: list[dict[str, Any]] = []
    for q in ret_queries:
        mtype = q["memory_type"]
        bucket = by_type.setdefault(mtype, {"total": 0, "recall3_hits": 0, "mrr5_sum": 0.0})
        bucket["total"] += 1

        res = engine.search_memories(
            query=q["query"],
            tenant_id=q["tenant_id"],
            user_id=q["user_id"],
            top_k=5,
            now=eval_dt,
        )
        latencies_ms.append(float(res["latency_ms"]))
        hit_ids = [h["memory_id"] for h in res["hits"]]
        expected = set(q.get("expected_memory_ids") or [])

        r3 = bool(set(hit_ids[:3]) & expected)
        rr = 0.0
        for rank, mid in enumerate(hit_ids[:5], start=1):
            if mid in expected:
                rr = 1.0 / rank
                break
        if r3:
            recall3_hits += 1
            bucket["recall3_hits"] += 1
        mrr5_sum += rr
        bucket["mrr5_sum"] += rr
        ret_details.append(
            {
                "id": q["id"],
                "memory_type": mtype,
                "expected": sorted(expected),
                "top5": hit_ids,
                "recall_at_3": r3,
                "rr_at_5": round(rr, 4),
                "latency_ms": res["latency_ms"],
            }
        )

    type_breakdown: dict[str, dict[str, Any]] = {}
    for mtype, b in sorted(by_type.items()):
        tot = int(b["total"])
        type_breakdown[mtype] = {
            "total": tot,
            "recall_at_3": round(b["recall3_hits"] / max(1, tot), 4),
            "mrr_at_5": round(b["mrr5_sum"] / max(1, tot), 4),
        }

    report = {
        "benchmark_version": "memory_eval_v1",
        "dataset_version": dataset.get("dataset_version", "1.0.0"),
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "evaluation_time": dataset.get("evaluation_time"),
        "denominators": {
            "seeded_memories": len(seed_memories),
            "repeat_writes": len(repeat_writes),
            "isolation_checks": len(isolation_checks),
            "superseding_checks": len(sup_checks),
            "ttl_expiration_checks": len(ttl_checks),
            "forgetting_checks": len(forget_checks),
            "retrieval_queries": len(ret_queries),
        },
        "metrics": {
            "cross_user_isolation_leak_rate": round(isolation_leaks / max(1, len(isolation_checks)), 4),
            "repeat_write_duplicate_rate": round(duplicate_writes_created / max(1, len(repeat_writes)), 4),
            "preference_superseding_accuracy": round(sup_passed / max(1, len(sup_checks)), 4),
            "ttl_expiration_accuracy": round(ttl_passed / max(1, len(ttl_checks)), 4),
            "explicit_forgetting_accuracy": round(forget_passed / max(1, len(forget_checks)), 4),
            "retrieval_recall_at_3": round(recall3_hits / max(1, len(ret_queries)), 4),
            "retrieval_mrr_at_5": round(mrr5_sum / max(1, len(ret_queries)), 4),
            "p50_latency_ms": round(percentile(latencies_ms, 50), 3),
            "p95_latency_ms": round(percentile(latencies_ms, 95), 3),
        },
        "retrieval_by_memory_type": type_breakdown,
        "details": {
            "repeat_writes": repeat_details,
            "isolation": isolation_details,
            "superseding": sup_details,
            "ttl_expiration": ttl_details,
            "forgetting": forget_details,
            "retrieval": ret_details,
        },
    }
    return report


def render_markdown(report: dict[str, Any]) -> str:
    m = report["metrics"]
    d = report["denominators"]
    lines = [
        "# Know AI — Layered Agent Memory Evaluation (`memory_eval_v1`)",
        "",
        f"- **Dataset Version**: `{report['dataset_version']}`",
        f"- **Evaluation Time**: `{report['evaluation_time']}`",
        f"- **Seeded Memories**: `{d['seeded_memories']}` (across 4 users & 2 tenants)",
        "",
        "## Headline Metrics (Fixed Denominators)",
        "",
        "| Metric | Score | Denominator | Target |",
        "| --- | ---: | ---: | --- |",
        f"| Cross-User Isolation Leak Rate | **{m['cross_user_isolation_leak_rate']:.4f}** | {d['isolation_checks']} | `0.0000` |",
        f"| Repeat-Write Duplicate Rate | **{m['repeat_write_duplicate_rate']:.4f}** | {d['repeat_writes']} | `0.0000` |",
        f"| Preference Superseding Accuracy | **{m['preference_superseding_accuracy']:.4f}** | {d['superseding_checks']} | `1.0000` |",
        f"| TTL Expiration Accuracy | **{m['ttl_expiration_accuracy']:.4f}** | {d['ttl_expiration_checks']} | `1.0000` |",
        f"| Explicit Forgetting Accuracy | **{m['explicit_forgetting_accuracy']:.4f}** | {d['forgetting_checks']} | `1.0000` |",
        f"| Memory Retrieval Recall@3 | **{m['retrieval_recall_at_3']:.4f}** | {d['retrieval_queries']} | `>= 0.9000` |",
        f"| Memory Retrieval MRR@5 | **{m['retrieval_mrr_at_5']:.4f}** | {d['retrieval_queries']} | `>= 0.8500` |",
        f"| Search Latency P50 / P95 (ms) | **{m['p50_latency_ms']:.3f} / {m['p95_latency_ms']:.3f}** | {len(report['details']['retrieval']) + d['isolation_checks'] + d['superseding_checks'] + d['ttl_expiration_checks'] + d['forgetting_checks']} | `< 50 ms` |",
        "",
        "## Retrieval Breakdown by Memory Layer",
        "",
        "| Memory Type | Queries | Recall@3 | MRR@5 |",
        "| --- | ---: | ---: | ---: |",
    ]
    for mtype, stats in report["retrieval_by_memory_type"].items():
        lines.append(
            f"| `{mtype}` | {stats['total']} | {stats['recall_at_3']:.4f} | {stats['mrr_at_5']:.4f} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    root = default_repo_root()
    parser = argparse.ArgumentParser(description="Run Know AI Phase 3B Memory Evaluation Benchmark")
    parser.add_argument("--dataset", default=str(root / "data" / "memory_eval_v1.json"))
    parser.add_argument("--out-json", default=str(root / "reports" / "memory_eval_v1.json"))
    parser.add_argument("--out-md", default=str(root / "reports" / "memory_eval_v1.md"))
    args = parser.parse_args()

    report = run_memory_evaluation(Path(args.dataset))
    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out_md.write_text(render_markdown(report), encoding="utf-8")

    m = report["metrics"]
    print(
        f"[memory_eval_v1] leak_rate={m['cross_user_isolation_leak_rate']:.4f} "
        f"dup_rate={m['repeat_write_duplicate_rate']:.4f} "
        f"superseding={m['preference_superseding_accuracy']:.4f} "
        f"ttl={m['ttl_expiration_accuracy']:.4f} "
        f"forget={m['explicit_forgetting_accuracy']:.4f} "
        f"recall@3={m['retrieval_recall_at_3']:.4f} "
        f"mrr@5={m['retrieval_mrr_at_5']:.4f} "
        f"p50={m['p50_latency_ms']:.3f}ms p95={m['p95_latency_ms']:.3f}ms"
    )


if __name__ == "__main__":
    main()
