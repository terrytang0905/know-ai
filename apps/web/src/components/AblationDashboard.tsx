import { useEffect, useState } from "react";
import { api } from "../api";
import {
  ABLATION_CONFIG_ZH,
  ABLATION_METRICS_GLOSSARY_ZH,
  LANGUAGE_SLICE_ZH,
  getAblationShortNameZh,
} from "../i18n.zh";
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
  { title: "前 3 召回率 Recall@3（越高越好）", key: "recall_at_3", maxVal: 1.0, unit: "", color: "#22c55e" },
  { title: "前 5 平均倒数排名 MRR@5（越高越好）", key: "mrr_at_5", maxVal: 1.0, unit: "", color: "#38bdf8" },
  { title: "幻觉率 Hallucination Rate（越低越好）", key: "hallucination_rate", maxVal: 1.0, unit: "", color: "#ef4444", lowerIsBetter: true },
  { title: "P95 延迟 Latency ms（越低越好）", key: "p95_latency_ms", unit: "ms", color: "#f59e0b", lowerIsBetter: true },
];

const LANG_COMPARE_KEYS = [
  "B0_vector_only",
  "B3_full_veknow_deterministic",
  "B4_full_veknow_neural_cross_encoder",
  "B5_semantic_e5_vector_only",
  "B6_full_veknow_semantic_e5_hybrid",
  "B7_full_veknow_semantic_e5_neural_ce",
];

function getSplitTotalQueries(report: AblationReport | null, splitKey: string): number | null {
  const splitMap = report?.splits?.[splitKey];
  if (!splitMap) return null;
  const first = Object.values(splitMap)[0];
  return typeof first?.denominators?.total_queries === "number" ? first.denominators.total_queries : null;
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

  const devTotal = getSplitTotalQueries(report, "dev_regression");
  const holdoutTotal = getSplitTotalQueries(report, "blind_holdout");

  const langCompareConfigs = LANG_COMPARE_KEYS
    .filter((key) => Boolean(report?.splits[split]?.[key]?.language_breakdown))
    .map((key) => ({ key, label: getAblationShortNameZh(key) }));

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
            <h2>黄金数据集消融评测面板（{report?.ablation_version || "v3"} · 静态离线评测报告）</h2>
            <div className="muted" style={{ fontSize: 12 }}>
              报告文件：<span className="mono">{report?.source_file || "加载中..."}</span> · 语料库 v
              {report?.corpus_version || "1.0.0"} · 评测集 v{report?.dataset_version || "1.0.0"}
              {report?.embedding_model
                ? ` · 离线语义模型：${report.embedding_model} (${report.embedding_dimension || 384}维)`
                : ""}
              {report?.cross_encoder_model ? ` · 离线神经精排：${report.cross_encoder_model}` : ""}
            </div>
          </div>

          <div className="btn-row">
            <button
              type="button"
              className={`btn ${split === "dev_regression" ? "primary" : ""}`}
              data-testid="split-dev_regression"
              onClick={() => setSplit("dev_regression")}
            >
              开发回归集 dev_regression ({devTotal !== null ? `n=${devTotal}` : "加载中"})
            </button>
            <button
              type="button"
              className={`btn ${split === "blind_holdout" ? "primary" : ""}`}
              data-testid="split-blind_holdout"
              onClick={() => setSplit("blind_holdout")}
            >
              盲测留出集 blind_holdout ({holdoutTotal !== null ? `n=${holdoutTotal}` : "加载中"})
            </button>
          </div>
        </div>

        <div className="alert warn" data-testid="ablation-offline-disclaimer" style={{ marginBottom: 12 }}>
          <strong>静态离线评测报告声明：</strong>
          本页展示的是离线冻结基准报告（非当前在线运行栈实时指标，当前在线容器运行栈请见页面顶部状态栏）。评测范围仅覆盖知识检索链路（B0–B7），<strong>不含 Phase 3 分层记忆（memory_eval_v1）与技能路由（skill_eval_v1）评测</strong>（相关评测报告见仓库 <span className="mono">reports/</span> 目录）。
        </div>

        <details className="glossary-details" data-testid="ablation-glossary">
          <summary>指标口径说明（点击展开查看 7 项评测指标定义）</summary>
          <ul className="glossary-list">
            {ABLATION_METRICS_GLOSSARY_ZH.map((item) => (
              <li key={item.term}>
                <strong>{item.term}：</strong>
                {item.desc}
              </li>
            ))}
          </ul>
        </details>

        {error && <div className="alert err">{error}</div>}

        {firstEntry && (
          <div className="badge-row" style={{ marginBottom: 12 }}>
            <span className="badge info">当前切片 (split: {split})</span>
            <span className="badge">总题数: {firstEntry.denominators.total_queries}</span>
            <span className="badge ok">可答题: {firstEntry.denominators.answerable_queries}</span>
            <span className="badge warn">拒答 / ACL 题: {firstEntry.denominators.abstain_queries}</span>
          </div>
        )}

        <div className="table-scroll-hint">窄屏下表格支持左右滑动查看完整列 ↔</div>
        <div className="table-wrap">
          <table data-testid="ablation-table">
            <thead>
              <tr>
                <th>实验配置（统一简称 / 原始标识）</th>
                <th className="num">前3召回率 (Recall@3)</th>
                <th className="num">MRR@5</th>
                <th className="num">拒答准确率</th>
                <th className="num">幻觉率</th>
                <th className="num">引用支撑率</th>
                <th className="num">越权泄漏</th>
                <th className="num">P50 (ms)</th>
                <th className="num">P95 (ms)</th>
              </tr>
            </thead>
            <tbody>
              {splitEntries.map(([cfgName, item]) => (
                <tr key={cfgName} data-testid={`ablation-row-${cfgName}`}>
                  <td>
                    <div style={{ fontWeight: 600 }}>{getAblationShortNameZh(cfgName)}</div>
                    <div className="mono muted" style={{ fontSize: 11 }}>{cfgName}</div>
                    {(ABLATION_CONFIG_ZH[cfgName]?.detail || item.description) && (
                      <div className="muted" style={{ fontSize: 11 }}>
                        {ABLATION_CONFIG_ZH[cfgName]?.detail || item.description}
                      </div>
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
              label: getAblationShortNameZh(cfg),
              value: item.metrics[chart.key],
            }));
            const maxVal = chart.maxVal ?? Math.max(1, ...values.map((v) => v.value)) * 1.15;
            const svgHeight = Math.max(190, 24 + values.length * 34);
            return (
              <div key={chart.key} className="card">
                <div className="card-header">
                  <h3>{chart.title}</h3>
                </div>
                <svg viewBox={`0 0 500 ${svgHeight}`} width="100%" height={svgHeight} role="img" aria-label={chart.title}>
                  {values.map((row, idx) => {
                    const y = 16 + idx * 34;
                    const barW = Math.max(3, (row.value / maxVal) * 260);
                    return (
                      <g key={row.label}>
                        <text x={4} y={y + 16} fill="#cbd5e1" fontSize="11.5">
                          {row.label}
                        </text>
                        <rect x={148} y={y + 4} width={260} height={18} rx={4} fill="#0b1120" stroke="#24324a" />
                        <rect x={148} y={y + 4} width={barW} height={18} rx={4} fill={chart.color} fillOpacity={0.85} />
                        <text x={416} y={y + 17} fill="#e2e8f0" fontSize="12" fontFamily="monospace">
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
            <h3>分语言切片对比（{split}：英文 vs 中文/双语）</h3>
            <span className="table-scroll-hint" style={{ marginBottom: 0 }}>
              支持左右滑动 ↔
            </span>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>语言切片</th>
                  <th>实验配置</th>
                  <th className="num">题数</th>
                  <th className="num">Recall@3</th>
                  <th className="num">MRR@5</th>
                  <th className="num">引用支撑率</th>
                  <th className="num">拒答准确率</th>
                  <th className="num">幻觉率</th>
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
                        <td>{LANGUAGE_SLICE_ZH[lang] || lang}</td>
                        <td>{x.label}</td>
                        <td className="num">{x.bucket.total}</td>
                        <td className="num">{x.bucket.recall_at_3 === null ? "n/a" : x.bucket.recall_at_3.toFixed(4)}</td>
                        <td className="num">{x.bucket.mrr_at_5 === null ? "n/a" : x.bucket.mrr_at_5.toFixed(4)}</td>
                        <td className="num">
                          {x.bucket.citation_support_rate === null ? "n/a" : x.bucket.citation_support_rate.toFixed(4)}
                        </td>
                        <td
                          className="num"
                          title={
                            x.bucket.abstention_accuracy === null
                              ? "该语言切片无拒答题（abstain=0），指标不适用"
                              : undefined
                          }
                        >
                          {x.bucket.abstention_accuracy === null ? "n/a*" : x.bucket.abstention_accuracy.toFixed(4)}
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
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }} data-testid="cjk-na-footnote">
            * 注：当前黄金评测集中 <span className="mono">cjk_or_bilingual</span>（中文/双语）切片仅包含可答题（拒答题数 abstain = 0），故「拒答准确率」显示为 <span className="mono">n/a*</span>（无分母、不适用）。
          </div>
        </div>
      )}
    </div>
  );
}
