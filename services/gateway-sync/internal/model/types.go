package model

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"sort"
	"strings"
	"time"
)

// SyncOp defines supported incremental sync operations.
type SyncOp string

const (
	OpUpsert  SyncOp = "UPSERT"
	OpDelete  SyncOp = "DELETE"
	OpReindex SyncOp = "REINDEX"
)

// DocumentEnvelope is the canonical ingestion contract shared with the Python Knowledge Engine.
type DocumentEnvelope struct {
	DocID        string         `json:"doc_id"`
	DocFamily    string         `json:"doc_family"`
	Source       string         `json:"source"`
	TenantID     string         `json:"tenant_id"`
	KBID         string         `json:"kb_id,omitempty"`
	SourceFormat string         `json:"source_format,omitempty"`
	ACLScopes    []string       `json:"acl_scopes"`
	Version      string         `json:"version"`
	EffectiveAt  string         `json:"effective_at"`
	ExpiresAt    *string        `json:"expires_at,omitempty"`
	ContentHash  string         `json:"content_hash"`
	RawContent   string         `json:"raw_content"`
	Metadata     map[string]any `json:"metadata,omitempty"`
}

// Normalize canonicalizes fields and populates deterministic ContentHash if omitted.
func (d *DocumentEnvelope) Normalize() {
	d.DocID = strings.TrimSpace(d.DocID)
	d.DocFamily = strings.TrimSpace(d.DocFamily)
	if d.DocFamily == "" {
		d.DocFamily = d.DocID
	}
	d.Source = strings.TrimSpace(d.Source)
	if d.Source == "" {
		d.Source = "gateway"
	}
	d.TenantID = strings.TrimSpace(d.TenantID)
	d.KBID = strings.TrimSpace(d.KBID)
	if d.KBID == "" {
		d.KBID = "default"
	}
	d.SourceFormat = strings.ToLower(strings.TrimSpace(d.SourceFormat))
	if d.SourceFormat == "" && d.Metadata != nil {
		if rawFmt, ok := d.Metadata["source_format"].(string); ok {
			d.SourceFormat = strings.ToLower(strings.TrimSpace(rawFmt))
		}
	}
	d.Version = strings.TrimSpace(d.Version)
	if d.Version == "" {
		d.Version = "v1.0"
	}
	d.EffectiveAt = strings.TrimSpace(d.EffectiveAt)
	if d.ExpiresAt != nil {
		trimmed := strings.TrimSpace(*d.ExpiresAt)
		if trimmed == "" {
			d.ExpiresAt = nil
		} else {
			d.ExpiresAt = &trimmed
		}
	}
	cleanedScopes := make([]string, 0, len(d.ACLScopes))
	seen := make(map[string]struct{}, len(d.ACLScopes))
	for _, s := range d.ACLScopes {
		s = strings.TrimSpace(s)
		if s == "" {
			continue
		}
		if _, ok := seen[s]; !ok {
			seen[s] = struct{}{}
			cleanedScopes = append(cleanedScopes, s)
		}
	}
	sort.Strings(cleanedScopes)
	d.ACLScopes = cleanedScopes
	if strings.TrimSpace(d.ContentHash) == "" {
		d.ContentHash = ComputeEnvelopeHash(*d)
	}
}

// Validate enforces required envelope invariants.
func (d *DocumentEnvelope) Validate() error {
	d.Normalize()
	if d.DocID == "" {
		return errors.New("doc_id is required")
	}
	if d.TenantID == "" {
		return errors.New("tenant_id is required")
	}
	if len(d.ACLScopes) == 0 {
		return errors.New("acl_scopes must not be empty")
	}
	return nil
}

func metadataString(meta map[string]any, key string) string {
	if meta == nil {
		return ""
	}
	raw, ok := meta[key]
	if !ok || raw == nil {
		return ""
	}
	switch v := raw.(type) {
	case string:
		return strings.TrimSpace(v)
	default:
		return ""
	}
}

// ComputeEnvelopeHash computes the canonical SHA-256 fingerprint across document content and
// compilation/governance-affecting metadata, matching Python's compute_envelope_hash.
func ComputeEnvelopeHash(d DocumentEnvelope) string {
	expiresAt := ""
	if d.ExpiresAt != nil {
		expiresAt = strings.TrimSpace(*d.ExpiresAt)
	}
	kbID := strings.TrimSpace(d.KBID)
	if kbID == "" {
		kbID = "default"
	}
	docFamily := strings.TrimSpace(d.DocFamily)
	if docFamily == "" {
		docFamily = strings.TrimSpace(d.DocID)
	}
	source := strings.TrimSpace(d.Source)
	sourceFormat := strings.ToLower(strings.TrimSpace(d.SourceFormat))
	if sourceFormat == "" {
		sourceFormat = strings.ToLower(metadataString(d.Metadata, "source_format"))
	}
	effectiveAt := strings.TrimSpace(d.EffectiveAt)
	title := metadataString(d.Metadata, "title")
	policyTopic := metadataString(d.Metadata, "policy_topic")
	policyValue := metadataString(d.Metadata, "policy_value")

	sorted := make([]string, 0, len(d.ACLScopes))
	seen := make(map[string]struct{}, len(d.ACLScopes))
	for _, s := range d.ACLScopes {
		s = strings.TrimSpace(s)
		if s == "" {
			continue
		}
		if _, ok := seen[s]; !ok {
			seen[s] = struct{}{}
			sorted = append(sorted, s)
		}
	}
	sort.Strings(sorted)

	h := sha256.New()
	h.Write([]byte(d.RawContent))
	h.Write([]byte("\x00v:"))
	h.Write([]byte(strings.TrimSpace(d.Version)))
	h.Write([]byte("\x00acl:"))
	h.Write([]byte(strings.Join(sorted, ",")))
	h.Write([]byte("\x00kb:"))
	h.Write([]byte(kbID))
	h.Write([]byte("\x00fam:"))
	h.Write([]byte(docFamily))
	h.Write([]byte("\x00src:"))
	h.Write([]byte(source))
	h.Write([]byte("\x00fmt:"))
	h.Write([]byte(sourceFormat))
	h.Write([]byte("\x00eff:"))
	h.Write([]byte(effectiveAt))
	h.Write([]byte("\x00exp:"))
	h.Write([]byte(expiresAt))
	h.Write([]byte("\x00title:"))
	h.Write([]byte(title))
	h.Write([]byte("\x00ptopic:"))
	h.Write([]byte(policyTopic))
	h.Write([]byte("\x00pval:"))
	h.Write([]byte(policyValue))
	return hex.EncodeToString(h.Sum(nil))
}

// ComputeContentHash computes the exact SHA-256 hash matching Python's compute_content_hash.
func ComputeContentHash(rawContent, version string, aclScopes []string) string {
	h := sha256.New()
	h.Write([]byte(rawContent))
	if version != "" {
		h.Write([]byte("\x00v:"))
		h.Write([]byte(version))
	}
	if aclScopes != nil {
		sorted := make([]string, len(aclScopes))
		copy(sorted, aclScopes)
		sort.Strings(sorted)
		h.Write([]byte("\x00acl:"))
		h.Write([]byte(strings.Join(sorted, ",")))
	}
	return hex.EncodeToString(h.Sum(nil))
}

// SyncEvent represents an incremental mutation published to the sync event bus.
type SyncEvent struct {
	EventID        string            `json:"event_id"`
	Op             SyncOp            `json:"op"`
	DocID          string            `json:"doc_id"`
	TenantID       string            `json:"tenant_id"`
	ContentHash    string            `json:"content_hash"`
	Envelope       *DocumentEnvelope `json:"envelope,omitempty"`
	OccurredAt     time.Time         `json:"occurred_at"`
	Attempt        int               `json:"attempt"`
	IdempotencyKey string            `json:"idempotency_key"`
}

// MakeIdempotencyKey constructs the canonical dedup key (doc_id + content_hash + op).
func MakeIdempotencyKey(tenantID, docID, contentHash string, op SyncOp) string {
	return tenantID + "|" + docID + "|" + contentHash + "|" + string(op)
}

// DLQRecord stores a failed sync event quarantined in the Dead Letter Queue.
type DLQRecord struct {
	Event    SyncEvent `json:"event"`
	Reason   string    `json:"reason"`
	FailedAt time.Time `json:"failed_at"`
}

// DriftItem describes a single discrepancy detected during reconciliation.
type DriftItem struct {
	DocID        string `json:"doc_id"`
	KBID         string `json:"kb_id,omitempty"`
	SourceSystem string `json:"source_system,omitempty"`
	DriftType    string `json:"drift_type"` // MISSING | STALE_HASH | ORPHAN_DELETE
	SourceHash   string `json:"source_hash,omitempty"`
	IndexedHash  string `json:"indexed_hash,omitempty"`
	CompensateOp SyncOp `json:"compensate_op"`
}

// ReconcileRequest carries an upstream source inventory snapshot for a tenant.
type ReconcileRequest struct {
	TenantID          string             `json:"tenant_id"`
	Documents         []DocumentEnvelope `json:"documents"`
	KBID              string             `json:"kb_id,omitempty"`
	SourceSystem      string             `json:"source_system,omitempty"`
	SourceSystems     []string           `json:"source_systems,omitempty"`
	AllowOrphanDelete *bool              `json:"allow_orphan_delete,omitempty"`
}

// OntologyRegisterRequest carries domain ontology terms and aliases for a tenant.
type OntologyRegisterRequest struct {
	TenantID string           `json:"tenant_id"`
	Terms    []map[string]any `json:"terms"`
}

// IndexedDocumentSummary mirrors GET /internal/documents items from Knowledge Engine for IndexState hydration.
type IndexedDocumentSummary struct {
	DocID       string `json:"doc_id"`
	TenantID    string `json:"tenant_id"`
	KBID        string `json:"kb_id,omitempty"`
	Source      string `json:"source,omitempty"`
	ContentHash string `json:"content_hash"`
	Version     string `json:"version"`
}

// ReconcileReport summarizes drift detection and compensating writes.
type ReconcileReport struct {
	TenantID           string      `json:"tenant_id"`
	ScopeKBID          string      `json:"scope_kb_id,omitempty"`
	ScopeSourceSystem  string      `json:"scope_source_system,omitempty"`
	ScopeSourceSystems []string    `json:"scope_source_systems,omitempty"`
	AllowOrphanDelete  *bool       `json:"allow_orphan_delete,omitempty"`
	MissingCount       int         `json:"missing_count"`
	StaleCount         int         `json:"stale_count"`
	DeletedCount       int         `json:"deleted_count"`
	UnchangedCount     int         `json:"unchanged_count"`
	EventsEmitted      int         `json:"events_emitted"`
	WritesApplied      int         `json:"writes_applied"`
	DedupSkipped       int         `json:"dedup_skipped"`
	DLQCount           int         `json:"dlq_count"`
	DriftItems         []DriftItem `json:"drift_items"`
}

// QueryRequest is the external gateway search request contract.
type QueryRequest struct {
	Query             string         `json:"query"`
	TenantID          string         `json:"tenant_id"`
	ACLScopes         []string       `json:"acl_scopes"`
	KBID              string         `json:"kb_id,omitempty"`
	KBIDs             []string       `json:"kb_ids,omitempty"`
	TopK              int            `json:"top_k,omitempty"`
	IncludeDeprecated bool           `json:"include_deprecated,omitempty"`
	EnableBM25        *bool          `json:"enable_bm25,omitempty"`
	EnableVector      *bool          `json:"enable_vector,omitempty"`
	EnableGraph       *bool          `json:"enable_graph,omitempty"`
	EnableRerank      *bool          `json:"enable_rerank,omitempty"`
	PipelineConfig    map[string]any `json:"pipeline_config,omitempty"`
}

// Validate checks mandatory gateway query fields.
func (q *QueryRequest) Validate() error {
	q.Query = strings.TrimSpace(q.Query)
	q.TenantID = strings.TrimSpace(q.TenantID)
	if q.Query == "" {
		return errors.New("query is required")
	}
	if q.TenantID == "" {
		return errors.New("tenant_id is required")
	}
	if len(q.ACLScopes) == 0 {
		return errors.New("acl_scopes must not be empty")
	}
	if q.TopK <= 0 {
		q.TopK = 5
	}
	if q.TopK > 50 {
		q.TopK = 50
	}
	return nil
}

// Citation mirrors the Knowledge Engine citation payload.
type Citation struct {
	Tag             string  `json:"tag"`
	DocID           string  `json:"doc_id"`
	Version         string  `json:"version"`
	SectionPath     string  `json:"section_path"`
	ChunkID         string  `json:"chunk_id"`
	Score           float64 `json:"score"`
	LifecycleStatus string  `json:"lifecycle_status"`
	Excerpt         string  `json:"excerpt"`
}

// LatencyBreakdown captures per-stage Knowledge Engine and Gateway latency in milliseconds.
type LatencyBreakdown struct {
	BM25Ms       float64 `json:"bm25_ms"`
	VectorMs     float64 `json:"vector_ms"`
	GraphMs      float64 `json:"graph_ms"`
	FusionMs     float64 `json:"fusion_ms"`
	RerankMs     float64 `json:"rerank_ms"`
	GenerationMs float64 `json:"generation_ms"`
	EngineTotal  float64 `json:"total_ms"`
	GatewayMs    float64 `json:"gateway_ms,omitempty"`
}

// QueryResponse is the grounded response returned by the gateway.
type QueryResponse struct {
	Query            string           `json:"query"`
	Answer           string           `json:"answer"`
	Abstained        bool             `json:"abstained"`
	AbstentionReason *string          `json:"abstention_reason"`
	Confidence       float64          `json:"confidence"`
	Citations        []Citation       `json:"citations"`
	ConflictWarnings []string         `json:"conflict_warnings"`
	RetrievedChunks  []map[string]any `json:"retrieved_chunks"`
	LatencyMs        LatencyBreakdown `json:"latency_ms"`
	GenerationMode   string           `json:"generation_mode,omitempty"`
	GeneratorModel   string           `json:"generator_model,omitempty"`
	FallbackReason   *string          `json:"fallback_reason,omitempty"`
}

// MetricsSnapshot is returned by GET /v1/metrics.
type MetricsSnapshot struct {
	TotalQueries        int64          `json:"total_queries"`
	ErrorQueries        int64          `json:"error_queries"`
	AbstainedQueries    int64          `json:"abstained_queries"`
	P50LatencyMs        float64        `json:"p50_latency_ms"`
	P95LatencyMs        float64        `json:"p95_latency_ms"`
	SyncEventsPublished int64          `json:"sync_events_published"`
	SyncEventsApplied   int64          `json:"sync_events_applied"`
	SyncDedupSkipped    int64          `json:"sync_dedup_skipped"`
	ConsumerOffset      int64          `json:"consumer_offset"`
	DLQSize             int            `json:"dlq_size"`
	EventBusBackend     string         `json:"event_bus_backend"`
	Backends            map[string]any `json:"backends,omitempty"`
}
