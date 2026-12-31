import { useEffect, useState } from "react";
import { api } from "../api";
import type { AblationConfigResult, AblationReport, LanguageBucket } from "../types";

interface ChartSpec {
  title: string;
  key: "recall_at_3" | "mrr_at_5" | "hallucination_rate" | "p95_latency_ms";
  maxVal?: number;
  unit: string;
  color: string;
  lowerIsBetter?: boolean;
}

const CHARTS: ChartSpec[] = [
  { title: "Recall@3 (Higher is Better)", key: "recall_at_3", maxVal: 1.0, unit: "", color: "#22c55e" },
  { title: "MRR@5 (Higher is Better)", key: "mrr_at_5", maxVal: 1.0, unit: "", color: "#38bdf8" },
  { title: "Hallucination Rate (Lower is Better)", key: "hallucination_rate", maxVal: 1.0, unit: "", color: "#ef4444", lowerIsBetter: true },
  { title: "P95 Latency ms (Lower is Better)", key: "p95_latency_ms", unit: "ms", color: "#f59e0b", lowerIsBetter: true },
];

function shortCfgName(name: string): string {
  if (name.startsWith("B0")) return "B0 Vec";
  if (name.startsWith("B1")) return "B1 BM25+Vec";
  if (name.startsWith("B2")) return "B2 +Graph";
  if (name.startsWith("B3")) return "B3 Full Det";
  if (name.startsWith("B4")) return "B4 Neural CE";
  if (name.startsWith("B5")) return "B5 E5 Vec";
  if (name.startsWith("B6")) return "B6 E5 Hybrid";
  if (name.startsWith("B7")) return "B7 E5+CE";
  return name;
}

export function AblationDashboard() {
  const [report, setReport] = useState<AblationReport | null>(null);
  const [split, setSplit] = useState<"dev_regression" | "blind_holdout">("dev_regression");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .ablations()
      .then(setReport)
      .catch((err) => setError(err instanceof Error ? err.message : String(err)));
  }, []);

  const splitEntries: Array<[string, AblationConfigResult]> = report
    ? Object.entries(report.splits[split] || {})
    : [];
  const firstEntry = splitEntries[0]?.[1];

  const langCompareConfigs: Array<{ key: string; label: string }> = [
    { key: "B0_vector_only", label: "B0_det_vec" },
    { key: "B3_full_veknow_deterministic", label: "B3_det_full" },
    { key: "B4_full_veknow_neural_cross_encoder", label: "B4_det_ce" },
    { key: "B5_semantic_e5_vector_only", label: "B5_e5_vec" },
    { key: "B6_full_veknow_semantic_e5_hybrid", label: "B6_e5_hybrid" },
    { key: "B7_full_veknow_semantic_e5_neural_ce", label: "B7_e5_ce" },
  ].filter((c) => Boolean(report?.splits[split]?.[c.key]?.language_breakdown));

  const langKeys = Array.from(
    new Set(
      langCompareConfigs.flatMap((c) =>
        Object.keys(report?.splits[split]?.[c.key]?.language_breakdown || {}),
      ),
    ),
  ).sort();

  return (
    <div data-testid="view-ablation">
      <div className="card">
        <div className="card-header">
          <div>
            <h2>Golden Dataset Ablation Dashboard ({report?.ablation_version || "v3"})</h2>
            <div className="muted" style={{ fontSize: 12 }}>
              Source: <span className="mono">{report?.source_file || "loading..."}</span> · Corpus v
              {report?.corpus_version || "1.0.0"} · Dataset v{report?.dataset_version || "1.0.0"}
              {report?.embedding_model ? ` · Embedder: ${report.embedding_model} (${report.embedding_dimension || 384}d)` : ""}
              {report?.cross_encoder_model ? ` · Neural CE: ${report.cross_encoder_model}` : ""}
            </div>
          </div>

          <div className="btn-row">
            <button
              type="button"
              className={`btn ${split === "dev_regression" ? "primary" : ""}`}
              data-testid="split-dev_regression"
              onClick={() => setSplit("dev_regression")}
            >
              dev_regression (n=21)
            </button>
            <button
              type="button"
              className={`btn ${split === "blind_holdout" ? "primary" : ""}`}
              data-testid="split-blind_holdout"
              onClick={() => setSplit("blind_holdout")}
            >
              blind_holdout (n=14)
            </button>
          </div>
        </div>

        {error && <div className="alert err">{error}</div>}

        {firstEntry && (
          <div className="badge-row" style={{ marginBottom: 12 }}>
            <span className="badge info">split: {split}</span>
            <span className="badge">total: {firstEntry.denominators.total_queries}</span>
            <span className="badge ok">answerable: {firstEntry.denominators.answerable_queries}</span>
            <span className="badge warn">abstain/ACL: {firstEntry.denominators.abstain_queries}</span>
          </div>
        )}

        <div className="table-wrap">
          <table data-testid="ablation-table">
            <thead>
              <tr>
                <th>Configuration</th>
                <th className="num">Recall@3</th>
                <th className="num">MRR@5</th>
                <th className="num">Abstention Acc</th>
                <th className="num">Hallucination</th>
                <th className="num">Citation Support</th>
                <th className="num">ACL Leaks</th>
                <th className="num">P50 (ms)</th>
                <th className="num">P95 (ms)</th>
              </tr>
            </thead>
            <tbody>
              {splitEntries.map(([cfgName, item]) => (
                <tr key={cfgName} data-testid={`ablation-row-${cfgName}`}>
                  <td>
                    <div className="mono">{cfgName}</div>
                    {item.description && (
                      <div className="muted" style={{ fontSize: 11 }}>{item.description}</div>
                    )}
                  </td>
                  <td className="num">{item.metrics.recall_at_3.toFixed(4)}</td>
                  <td className="num">{item.metrics.mrr_at_5.toFixed(4)}</td>
                  <td className="num">{item.metrics.abstention_accuracy.toFixed(4)}</td>
                  <td className="num">{item.metrics.hallucination_rate.toFixed(4)}</td>
                  <td className="num">{item.metrics.citation_support_rate.toFixed(4)}</td>
                  <td className="num">{item.metrics.acl_leak_count}</td>
                  <td className="num">{item.metrics.p50_latency_ms.toFixed(2)}</td>
                  <td className="num">{item.metrics.p95_latency_ms.toFixed(2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {splitEntries.length > 0 && (
        <div className="grid-2">
          {CHARTS.map((chart) => {
            const values = splitEntries.map(([cfg, item]) => ({
              label: shortCfgName(cfg),
              value: item.metrics[chart.key],
            }));
            const maxVal = chart.maxVal ?? Math.max(1, ...values.map((v) => v.value)) * 1.15;
            const svgHeight = Math.max(190, 24 + values.length * 34);
            return (
              <div key={chart.key} className="card">
                <div className="card-header">
                  <h3>{chart.title}</h3>
                </div>
                <svg viewBox={`0 0 460 ${svgHeight}`} width="100%" height={svgHeight} role="img" aria-label={chart.title}>
                  {values.map((row, idx) => {
                    const y = 16 + idx * 34;
                    const barW = Math.max(3, (row.value / maxVal) * 260);
                    return (
                      <g key={row.label}>
                        <text x={4} y={y + 16} fill="#cbd5e1" fontSize="12" fontFamily="monospace">
                          {row.label}
                        </text>
                        <rect x={118} y={y + 4} width={260} height={18} rx={4} fill="#0b1120" stroke="#24324a" />
                        <rect x={118} y={y + 4} width={barW} height={18} rx={4} fill={chart.color} fillOpacity={0.85} />
                        <text x={386} y={y + 17} fill="#e2e8f0" fontSize="12" fontFamily="monospace">
                          {chart.unit ? `${row.value.toFixed(1)}${chart.unit}` : row.value.toFixed(3)}
                        </text>
                      </g>
                    );
                  })}
                </svg>
              </div>
            );
          })}
        </div>
      )}

      {langCompareConfigs.length > 0 && langKeys.length > 0 && (
        <div className="card">
          <div className="card-header">
            <h3>Language Breakdown ({split}: English vs CJK/Bilingual)</h3>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Language Slice</th>
                  <th>Config</th>
                  <th className="num">Total</th>
                  <th className="num">Recall@3</th>
                  <th className="num">MRR@5</th>
                  <th className="num">Citation Support</th>
                  <th className="num">Abstention Acc</th>
                  <th className="num">Hallucination</th>
                </tr>
              </thead>
              <tbody>
                {langKeys.flatMap((lang) =>
                  langCompareConfigs
                    .map((cfg) => ({
                      label: cfg.label,
                      bucket: report?.splits[split]?.[cfg.key]?.language_breakdown?.[lang],
                    }))
                    .filter((x): x is { label: string; bucket: LanguageBucket } => Boolean(x.bucket))
                    .map((x) => (
                      <tr key={`${lang}-${x.label}`}>
                        <td className="mono">{lang}</td>
                        <td className="mono">{x.label}</td>
                        <td className="num">{x.bucket.total}</td>
                        <td className="num">{x.bucket.recall_at_3 === null ? "n/a" : x.bucket.recall_at_3.toFixed(4)}</td>
                        <td className="num">{x.bucket.mrr_at_5 === null ? "n/a" : x.bucket.mrr_at_5.toFixed(4)}</td>
                        <td className="num">
                          {x.bucket.citation_support_rate === null ? "n/a" : x.bucket.citation_support_rate.toFixed(4)}
                        </td>
                        <td className="num">
                          {x.bucket.abstention_accuracy === null ? "n/a" : x.bucket.abstention_accuracy.toFixed(4)}
                        </td>
                        <td className="num">
                          {x.bucket.hallucination_rate === null ? "n/a" : x.bucket.hallucination_rate.toFixed(4)}
                        </td>
                      </tr>
                    )),
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
