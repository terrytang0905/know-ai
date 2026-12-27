package gateway

import (
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

// Server exposes Know AI's Go HTTP Gateway & Incremental Sync endpoints.
type Server struct {
	engine     EngineClient
	bus        syncengine.EventBus
	reconciler *syncengine.Reconciler
	metrics    *MetricsTracker
	mux        *http.ServeMux
}

// NewServer constructs a configured Gateway HTTP handler.
func NewServer(engine EngineClient, bus syncengine.EventBus, state *syncengine.IndexState) *Server {
	if bus == nil {
		bus = syncengine.NewMemoryEventBus(3)
	}
	if state == nil {
		state = syncengine.NewIndexState()
	}
	s := &Server{
		engine:     engine,
		bus:        bus,
		reconciler: syncengine.NewReconciler(bus, state, engine),
		metrics:    NewMetricsTracker(),
		mux:        http.NewServeMux(),
	}
	s.mux.HandleFunc("/healthz", s.handleHealthz)
	s.mux.HandleFunc("/v1/ingest", s.handleIngest)
	s.mux.HandleFunc("/v1/sync/reconcile", s.handleReconcile)
	s.mux.HandleFunc("/v1/query", s.handleQuery)
	s.mux.HandleFunc("/v1/metrics", s.handleMetrics)
	return s
}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	s.mux.ServeHTTP(w, r)
}

func (s *Server) handleHealthz(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	engineStatus := "ok"
	if s.engine != nil {
		if err := s.engine.Healthz(r.Context()); err != nil {
			engineStatus = "degraded: " + err.Error()
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":        "ok",
		"service":       "gateway-sync",
		"engine_status": engineStatus,
	})
}

type ingestPayload struct {
	Op        model.SyncOp             `json:"op,omitempty"`
	DocID     string                   `json:"doc_id,omitempty"`
	TenantID  string                   `json:"tenant_id,omitempty"`
	Document  *model.DocumentEnvelope  `json:"document,omitempty"`
	Documents []model.DocumentEnvelope `json:"documents,omitempty"`
	// Also accept top-level DocumentEnvelope fields directly
	DocFamily   string         `json:"doc_family,omitempty"`
	Source      string         `json:"source,omitempty"`
	ACLScopes   []string       `json:"acl_scopes,omitempty"`
	Version     string         `json:"version,omitempty"`
	EffectiveAt string         `json:"effective_at,omitempty"`
	ExpiresAt   *string        `json:"expires_at,omitempty"`
	ContentHash string         `json:"content_hash,omitempty"`
	RawContent  string         `json:"raw_content,omitempty"`
	Metadata    map[string]any `json:"metadata,omitempty"`
}

func (s *Server) handleIngest(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	var payload ingestPayload
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<20)).Decode(&payload); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}

	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))

	// Handle explicit DELETE operation
	if payload.Op == model.OpDelete {
		if headerTenant != "" && payload.TenantID != "" && headerTenant != payload.TenantID {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-tenant delete forbidden"})
			return
		}
		if payload.TenantID == "" {
			payload.TenantID = headerTenant
		}
		pub, applied, err := s.reconciler.IngestDelete(r.Context(), payload.TenantID, payload.DocID)
		if err != nil {
			status := http.StatusBadRequest
			if errors.Is(err, ErrUpstreamTimeout) {
				status = http.StatusGatewayTimeout
			} else if payload.TenantID != "" && payload.DocID != "" {
				status = http.StatusBadGateway
			}
			writeJSON(w, status, map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"op":        model.OpDelete,
			"doc_id":    payload.DocID,
			"published": pub,
			"applied":   applied,
		})
		return
	}

	// Collect one or many envelopes to upsert
	var docs []model.DocumentEnvelope
	switch {
	case len(payload.Documents) > 0:
		docs = payload.Documents
	case payload.Document != nil:
		docs = []model.DocumentEnvelope{*payload.Document}
	case payload.DocID != "":
		docs = []model.DocumentEnvelope{{
			DocID:       payload.DocID,
			DocFamily:   payload.DocFamily,
			Source:      payload.Source,
			TenantID:    payload.TenantID,
			ACLScopes:   payload.ACLScopes,
			Version:     payload.Version,
			EffectiveAt: payload.EffectiveAt,
			ExpiresAt:   payload.ExpiresAt,
			ContentHash: payload.ContentHash,
			RawContent:  payload.RawContent,
			Metadata:    payload.Metadata,
		}}
	default:
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "document envelope(s) or DELETE op required"})
		return
	}

	publishedCount := 0
	appliedCount := 0
	dedupCount := 0
	for _, doc := range docs {
		if headerTenant != "" && doc.TenantID != "" && headerTenant != doc.TenantID {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-tenant ingest forbidden"})
			return
		}
		if doc.TenantID == "" {
			doc.TenantID = headerTenant
		}
		if err := doc.Validate(); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}
		pub, applied, err := s.reconciler.IngestUpsert(r.Context(), doc)
		if err != nil {
			status := http.StatusBadGateway
			if errors.Is(err, ErrUpstreamTimeout) {
				status = http.StatusGatewayTimeout
			}
			writeJSON(w, status, map[string]string{"error": err.Error()})
			return
		}
		if pub {
			publishedCount++
		} else {
			dedupCount++
		}
		appliedCount += applied
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"op":            model.OpUpsert,
		"received":      len(docs),
		"published":     publishedCount,
		"applied":       appliedCount,
		"dedup_skipped": dedupCount,
	})
}

func (s *Server) handleReconcile(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	var req model.ReconcileRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16<<20)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if headerTenant != "" && req.TenantID != "" && headerTenant != req.TenantID {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-tenant reconcile forbidden"})
		return
	}
	if req.TenantID == "" {
		req.TenantID = headerTenant
	}
	if req.TenantID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
		return
	}

	report, err := s.reconciler.Reconcile(r.Context(), req.TenantID, req.Documents)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": err.Error(), "report": report})
		return
	}
	writeJSON(w, http.StatusOK, report)
}

func (s *Server) handleQuery(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	start := time.Now()
	var req model.QueryRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&req); err != nil {
		s.metrics.RecordQuery(elapsedMs(start), false, true)
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}

	// Enforce tenant header match when provided (strict multi-tenant boundary)
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if headerTenant != "" && req.TenantID != "" && headerTenant != req.TenantID {
		s.metrics.RecordQuery(elapsedMs(start), false, true)
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-tenant query forbidden"})
		return
	}
	if req.TenantID == "" {
		req.TenantID = headerTenant
	}

	if err := req.Validate(); err != nil {
		s.metrics.RecordQuery(elapsedMs(start), false, true)
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}

	resp, err := s.engine.Query(r.Context(), req)
	dur := elapsedMs(start)
	if err != nil {
		s.metrics.RecordQuery(dur, false, true)
		status := http.StatusBadGateway
		if errors.Is(err, ErrUpstreamTimeout) {
			status = http.StatusGatewayTimeout
		}
		writeJSON(w, status, map[string]string{"error": err.Error()})
		return
	}
	resp.LatencyMs.GatewayMs = round3(dur)
	s.metrics.RecordQuery(dur, resp.Abstained, false)
	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	writeJSON(w, http.StatusOK, s.metrics.Snapshot(s.bus))
}

func elapsedMs(start time.Time) float64 {
	return float64(time.Since(start).Microseconds()) / 1000.0
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
