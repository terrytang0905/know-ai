import type { BackendMeta, HealthzResponse, MetricsSnapshot } from "./types";

export const APP_TITLE_ZH = "Know AI 控制台";
export const APP_SUBTITLE_ZH =
  "基于 veKnow 四层架构的企业级统一上下文平台（知识库 · 分层记忆 · 技能路由）调试与评测中心";

export const NAV_TABS_ZH = {
  workbench: "1. 检索与溯源",
  sync: "2. 增量同步与对账",
  compiler: "3. 知识编译与本体图谱",
  ablation: "4. 黄金集消融评测",
  kbs: "5. 多知识库管理",
  memory: "6. 分层记忆",
  skills: "7. 技能路由与上下文装配",
} as const;

/**
 * 与后端 services/gateway-sync/internal/gateway/auth.go 中 demoPersonas 严格一致。
 */
export const DEMO_PERSONAS_ZH: Array<{ id: string; label: string }> = [
  { id: "admin", label: "管理员 Admin（全部 7 项权限 · admin / sync / reader）" },
  { id: "executive", label: "高管 Executive（6 项权限，含 exec-confidential / legal-restricted · reader）" },
  { id: "security", label: "安全团队 Security（security / engineering / public · reader）" },
  { id: "engineering", label: "研发团队 Engineering（engineering / public · reader）" },
  { id: "support", label: "技术支持 Support（support / public · reader）" },
  { id: "other-tenant", label: "其他租户 Other Tenant（globex-inc · 跨租户隔离测试 · reader）" },
  { id: "custom", label: "自定义 Bearer JWT 令牌..." },
];

export const ABSTENTION_REASON_ZH: Record<string, string> = {
  no_authorized_evidence: "无授权有效证据（权限不足或无匹配文档）",
  low_rerank_confidence: "精排置信度低于拒答阈值（默认 0.36）",
  unsupported_identifier: "查询中的错误码/编号在授权知识中不存在",
  unsupported_fact: "证据覆盖度不足，拒绝编造回答",
  abstention_gate: "触发拒答门控",
  no_authorized_skills: "当前 ACL 权限下无可用技能",
  low_skill_confidence: "技能路由置信度低于触发阈值",
  disabled: "已禁用该支柱",
};

export function formatAbstentionReasonZh(reason: string | null | undefined): string {
  const code = (reason || "abstention_gate").trim();
  const zh = ABSTENTION_REASON_ZH[code];
  return zh ? `${zh} (${code})` : code;
}

export const LIFECYCLE_STATUS_ZH: Record<string, string> = {
  active: "生效中 (active)",
  deprecated: "已废弃 (deprecated)",
  conflicted: "存在冲突 (conflicted)",
  superseded: "已被覆写 (superseded)",
  expired: "已过期 (expired)",
  forgotten: "已遗忘 (forgotten)",
  disabled: "已停用 (disabled)",
};

export function formatLifecycleZh(status: string): string {
  return LIFECYCLE_STATUS_ZH[status] || status;
}

export const RELATION_LABELS_ZH: Record<string, { label: string; desc: string }> = {
  DEPENDS_ON: { label: "DEPENDS_ON（服务依赖）", desc: "上游组件依赖下游服务或存储" },
  REQUIRES: { label: "REQUIRES（强依赖条件）", desc: "执行操作前必须满足的前置约束或法定人数" },
  BELONGS_TO: { label: "BELONGS_TO（归属团队）", desc: "服务或资产归属的负责团队" },
  SUPERSEDES: { label: "SUPERSEDES（版本替代）", desc: "新版本政策/文档替代旧版本" },
  CONFLICTS_WITH: { label: "CONFLICTS_WITH（策略冲突）", desc: "同域文档之间存在未消解的规则冲突" },
};

export const ENTITY_TYPE_ZH: Record<string, string> = {
  Service: "核心服务",
  Component: "系统组件",
  Policy: "合规政策",
  Document: "政策/文档节点",
  Identifier: "错误码/标识符",
  Team: "负责团队",
  Entity: "通用实体",
};

export const MEMORY_TYPE_ZH: Record<string, string> = {
  profile: "画像偏好 (profile)",
  semantic: "语义事实 (semantic)",
  episodic: "会话情景 (episodic)",
};

export const GENERATION_MODE_ZH: Record<string, string> = {
  extractive: "抽取式生成 (extractive)",
  llm_grounded: "大模型溯源生成 (llm_grounded)",
  extractive_fallback: "护栏降级抽取 (extractive_fallback)",
};

export const CONNECTOR_TYPE_ZH: Record<string, string> = {
  git: "Git 仓库",
  confluence: "Confluence 知识库",
  feishu: "飞书文档 / 知识库",
};

export const CONNECTOR_STATUS_ZH: Record<string, string> = {
  succeeded: "成功 (succeeded)",
  failed: "失败 (failed)",
  dry_run: "干跑预览 (dry_run)",
};

export const CONNECTOR_MODE_ZH: Record<string, string> = {
  incremental: "增量同步",
  full: "全量对账",
};

export const CONNECTOR_SECURITY_NOTE_ZH =
  "零明文密钥安全约束：凭据仅填写环境变量名（如 GIT_SYNC_TOKEN、CONFLUENCE_API_TOKEN、FEISHU_APP_ID / FEISHU_APP_SECRET），绝不明文保存密钥；持久化状态文件与接口响应永不输出真实令牌。";

export const ABLATION_CONFIG_ZH: Record<string, { short: string; detail: string }> = {
  B0_vector_only: {
    short: "B0 仅确定性向量",
    detail: "仅使用确定性哈希向量召回，无 BM25、图谱与精排",
  },
  B1_hybrid_bm25_vector: {
    short: "B1 词法+向量",
    detail: "BM25 词法召回 + 确定性向量召回（RRF 融合）",
  },
  B2_hybrid_bm25_vector_graph: {
    short: "B2 +图谱多跳",
    detail: "BM25 + 向量 + 本体图谱 1–2 跳多跳扩展",
  },
  B3_full_veknow_deterministic: {
    short: "B3 完整确定性链路",
    detail: "BM25 + 向量 + 图谱 + 确定性精排 + 拒答护栏",
  },
  B4_full_veknow_neural_cross_encoder: {
    short: "B4 +神经精排",
    detail: "确定性向量混合检索 + 神经交叉编码器精排 (MiniLM CE)",
  },
  B5_semantic_e5_vector_only: {
    short: "B5 E5仅向量",
    detail: "仅使用 multilingual-e5-small 语义向量召回",
  },
  B6_full_veknow_semantic_e5_hybrid: {
    short: "B6 E5多语混合",
    detail: "BM25 + E5 语义向量 + 图谱 + 确定性精排",
  },
  B7_full_veknow_semantic_e5_neural_ce: {
    short: "B7 E5+神经精排",
    detail: "BM25 + E5 语义向量 + 图谱 + 神经交叉编码器精排（完整语义栈）",
  },
};

export function getAblationShortNameZh(cfgName: string): string {
  if (ABLATION_CONFIG_ZH[cfgName]) return ABLATION_CONFIG_ZH[cfgName].short;
  if (cfgName.startsWith("B0")) return "B0 仅确定性向量";
  if (cfgName.startsWith("B1")) return "B1 词法+向量";
  if (cfgName.startsWith("B2")) return "B2 +图谱多跳";
  if (cfgName.startsWith("B3")) return "B3 完整确定性链路";
  if (cfgName.startsWith("B4")) return "B4 +神经精排";
  if (cfgName.startsWith("B5")) return "B5 E5仅向量";
  if (cfgName.startsWith("B6")) return "B6 E5多语混合";
  if (cfgName.startsWith("B7")) return "B7 E5+神经精排";
  return cfgName;
}

export const LANGUAGE_SLICE_ZH: Record<string, string> = {
  english: "英文切片 (english)",
  cjk_or_bilingual: "中文/双语切片 (cjk_or_bilingual)",
};

export const ABLATION_METRICS_GLOSSARY_ZH: Array<{ term: string; desc: string }> = [
  { term: "前 3 召回率 (Recall@3)", desc: "标准答案所属权威文档出现在 Top-3 召回结果中的比例（越高越好，范围 0–1）。" },
  { term: "前 5 平均倒数排名 (MRR@5)", desc: "首个相关文档排名的倒数均值，衡量最相关证据排在首位的排序质量（越高越好）。" },
  { term: "拒答准确率 (Abstention Acc)", desc: "面对无权限查询或知识库外问题时，系统正确触发拒答且不越权/不编造的比例（越高越好）。" },
  { term: "幻觉率 (Hallucination)", desc: "在应拒答或证据缺失场景下仍输出未经证据支撑结论的比例（越低越好，理想值 0.0000）。" },
  { term: "引用支撑率 (Citation Support)", desc: "可答问题中输出答案附带有效可追溯引用标签的比例（越高越好）。" },
  { term: "越权泄漏数 (ACL Leaks)", desc: "跨租户或超出用户 ACL 范围的机密内容被召回或暴露在答案中的次数（必须为 0）。" },
  { term: "P50 / P95 耗时 (ms)", desc: "离线评测脚本单机执行时的 50 分位 / 95 分位查询延迟（受评测机器硬件与模型加载影响）。" },
];

export interface BackendBadgeItem {
  key: string;
  label: string;
  value: string;
  tone: "ok" | "warn" | "err" | "info" | "purple";
  tooltip: string;
  testId?: string;
}

function formatMetaTooltip(prefix: string, meta?: BackendMeta): string {
  if (!meta) return `${prefix}：当前未上报详细元信息`;
  const parts: string[] = [`${prefix}：后端=${meta.backend || "unknown"}`];
  if (meta.status) parts.push(`状态=${meta.status}`);
  if (meta.model) parts.push(`模型=${meta.model}`);
  if (meta.collection) parts.push(`集合=${meta.collection}`);
  if (meta.uri) parts.push(`地址=${meta.uri}`);
  if (meta.sync_topic) parts.push(`同步主题=${meta.sync_topic}`);
  if (meta.dlq_topic) parts.push(`死信主题=${meta.dlq_topic}`);
  if (typeof meta.dimension === "number") parts.push(`维度=${meta.dimension}d`);
  return parts.join(" · ");
}

export function buildBackendBadges(
  health: HealthzResponse | null,
  metrics?: MetricsSnapshot | null,
  authModeFallback: string = "dev-header",
  includeGatewayAndAuth: boolean = true,
): BackendBadgeItem[] {
  const eb = health?.engine_backends;
  const mb = metrics?.backends;

  const busMeta = health?.event_bus;
  const embMeta = eb?.embedder || mb?.embedder;
  const vecMeta = eb?.vector_store || mb?.vector_store;
  const memMeta = eb?.memory_store || mb?.memory_store;
  const skillMeta = eb?.skill_store || mb?.skill_store;
  const graphMeta = eb?.graph_store || mb?.graph_store;
  const rerankMeta = eb?.reranker || mb?.reranker;
  const genMeta = eb?.generator || mb?.generator;

  const busName = metrics?.event_bus_backend || health?.event_bus_backend || busMeta?.backend || "offline";
  const embName = embMeta?.backend || "offline";
  const vecName = vecMeta?.backend || "offline";
  const memName = memMeta?.backend || "offline";
  const skillName = skillMeta?.backend || "offline";
  const graphName = graphMeta?.backend || "offline";
  const rerankName = rerankMeta?.backend || "offline";
  const genName = genMeta?.backend || "offline";
  const authMode = health?.auth_mode || authModeFallback;

  const items: BackendBadgeItem[] = [];
  if (includeGatewayAndAuth) {
    items.push({
      key: "gateway",
      label: "网关",
      value: health?.status === "ok" ? "正常 (ok)" : health?.status || "不可达",
      tone: health?.status === "ok" ? "ok" : "err",
      tooltip: `Go 网关服务状态：${health?.status || "unreachable"} · 知识引擎状态：${health?.engine_status || "unknown"}`,
    });
    items.push({
      key: "auth",
      label: "鉴权",
      value: authMode === "jwt" ? "JWT 强校验" : "开发请求头 (dev-header)",
      tone: authMode === "jwt" ? "ok" : "warn",
      tooltip:
        authMode === "jwt"
          ? "当前启用 HS256 JWT 鉴权：租户与 ACL 权限由服务端从签名令牌强制提取"
          : "当前为离线开发请求头模式（dev-header），允许在前端表单手动指定租户与 ACL",
      testId: "badge-auth-mode",
    });
  }

  items.push(
    {
      key: "bus",
      label: "消息总线",
      value: busName,
      tone: "info",
      tooltip: formatMetaTooltip("异步增量同步事件总线 (EventBus)", busMeta),
    },
    {
      key: "embedder",
      label: "向量模型",
      value: embName,
      tone: "info",
      tooltip: formatMetaTooltip("文本向量化编码器 (Embedder)", embMeta),
      testId: includeGatewayAndAuth ? "badge-embedder" : undefined,
    },
    {
      key: "vector",
      label: "文档向量库",
      value: vecName,
      tone: "info",
      tooltip: formatMetaTooltip("知识文档分块向量存储 (vector_store)", vecMeta),
    },
    {
      key: "memory_store",
      label: "记忆向量库",
      value: memName,
      tone: "info",
      tooltip: formatMetaTooltip("Phase 3 分层记忆专用向量存储 (memory_store)", memMeta),
      testId: includeGatewayAndAuth ? "badge-memory-store" : "sync-badge-memory-store",
    },
    {
      key: "skill_store",
      label: "技能向量库",
      value: skillName,
      tone: "info",
      tooltip: formatMetaTooltip("Phase 3 技能路由专用向量存储 (skill_store)", skillMeta),
      testId: includeGatewayAndAuth ? "badge-skill-store" : "sync-badge-skill-store",
    },
    {
      key: "graph",
      label: "图数据库",
      value: graphName,
      tone: "info",
      tooltip: formatMetaTooltip("本体关系与元数据图存储 (graph_store)", graphMeta),
    },
    {
      key: "reranker",
      label: "精排器",
      value: rerankName,
      tone: "purple",
      tooltip: formatMetaTooltip("召回结果交叉精排器 (reranker)", rerankMeta),
    },
    {
      key: "generator",
      label: "生成器",
      value: genName,
      tone: "purple",
      tooltip: formatMetaTooltip("溯源答案生成器 (generator)", genMeta),
      testId: includeGatewayAndAuth ? "badge-generator" : undefined,
    },
  );

  return items;
}
