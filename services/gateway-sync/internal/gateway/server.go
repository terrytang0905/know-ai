package gateway

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"strings"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

// Server exposes Know AI's Go HTTP Gateway & Incremental Sync endpoints.
type Server struct {
	engine         EngineClient
	bus            syncengine.EventBus
	state          *syncengine.IndexState
	reconciler     *syncengine.Reconciler
	metrics        *MetricsTracker
	auth           AuthConfig
	mux            *http.ServeMux
	allowedOrigins map[string]struct{}
	nowFn          func() time.Time
}

// ParseAllowedOrigins splits a comma-separated CORS_ALLOWED_ORIGINS value into normalized origins.
func ParseAllowedOrigins(raw string) []string {
	if strings.TrimSpace(raw) == "" {
		return nil
	}
	parts := strings.Split(raw, ",")
	out := make([]string, 0, len(parts))
	for _, part := range parts {
		origin := strings.TrimRight(strings.TrimSpace(part), "/")
		if origin != "" {
			out = append(out, origin)
		}
	}
	return out
}

// NewServer constructs a configured Gateway HTTP handler loading auth settings from env.
func NewServer(engine EngineClient, bus syncengine.EventBus, state *syncengine.IndexState) *Server {
	authCfg, err := LoadAuthConfigFromEnv()
	if err != nil {
		authCfg = DefaultDevAuthConfig()
	}
	return NewServerWithAuth(engine, bus, state, authCfg)
}

// NewServerWithAuth constructs a configured Gateway HTTP handler with explicit AuthConfig.
func NewServerWithAuth(engine EngineClient, bus syncengine.EventBus, state *syncengine.IndexState, authCfg AuthConfig) *Server {
	if bus == nil {
		bus = syncengine.NewMemoryEventBus(3)
	}
	if state == nil {
		state = syncengine.NewIndexState()
	}
	if authCfg.Mode == "" {
		authCfg.Mode = AuthModeDevHeader
	}
	if authCfg.JWTIssuer == "" {
		authCfg.JWTIssuer = "know-ai"
	}
	s := &Server{
		engine:         engine,
		bus:            bus,
		state:          state,
		reconciler:     syncengine.NewReconciler(bus, state, engine),
		metrics:        NewMetricsTracker(),
		auth:           authCfg,
		mux:            http.NewServeMux(),
		allowedOrigins: make(map[string]struct{}),
		nowFn:          time.Now,
	}
	s.SetAllowedOrigins(ParseAllowedOrigins(os.Getenv("CORS_ALLOWED_ORIGINS")))
	s.mux.HandleFunc("/healthz", s.handleHealthz)
	s.mux.HandleFunc("/v1/auth/dev-token", s.handleDevToken)
	s.mux.HandleFunc("/v1/ingest", s.handleIngest)
	s.mux.HandleFunc("/v1/sync/reconcile", s.handleReconcile)
	s.mux.HandleFunc("/v1/ontology", s.handleOntology)
	s.mux.HandleFunc("/v1/query", s.handleQuery)
	s.mux.HandleFunc("/v1/metrics", s.handleMetrics)
	s.mux.HandleFunc("/v1/admin/overview", s.handleOverview)
	s.mux.HandleFunc("/v1/corpus/overview", s.handleOverview)
	s.mux.HandleFunc("/v1/corpus/samples", s.handleCorpusSamples)
	s.mux.HandleFunc("/v1/eval/ablations", s.handleAblations)
	return s
}

func (s *Server) authenticateRequest(w http.ResponseWriter, r *http.Request) (*JWTClaims, bool) {
	if s.auth.Mode != AuthModeJWT {
		return nil, true
	}
	token, err := ExtractBearerToken(r)
	if err != nil {
		writeJSON(w, http.StatusUnauthorized, map[string]string{"error": err.Error()})
		return nil, false
	}
	claims, err := VerifyHS256Token(token, s.auth.JWTSecret, s.auth.JWTIssuer, s.nowFn())
	if err != nil {
		writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "unauthorized: " + err.Error()})
		return nil, false
	}
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if headerTenant != "" && headerTenant != claims.TenantID {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "X-Tenant-ID header does not match verified JWT tenant_id"})
		return nil, false
	}
	return &claims, true
}

func (s *Server) requireRoles(w http.ResponseWriter, claims *JWTClaims, roles ...string) bool {
	if s.auth.Mode != AuthModeJWT {
		return true
	}
	if claims == nil || !claims.HasAnyRole(roles...) {
		writeJSON(w, http.StatusForbidden, map[string]string{
			"error": "forbidden: required role (" + strings.Join(roles, " or ") + ") missing from JWT claims",
		})
		return false
	}
	return true
}

// SetAllowedOrigins replaces the configured non-localhost CORS origin allowlist.
func (s *Server) SetAllowedOrigins(origins []string) {
	allowed := make(map[string]struct{}, len(origins))
	for _, raw := range origins {
		origin := strings.TrimRight(strings.TrimSpace(raw), "/")
		if origin != "" {
			allowed[origin] = struct{}{}
		}
	}
	s.allowedOrigins = allowed
}

func isAllowedLocalOrigin(origin string) bool {
	if origin == "" {
		return false
	}
	return strings.HasPrefix(origin, "http://localhost:") ||
		strings.HasPrefix(origin, "http://127.0.0.1:") ||
		origin == "http://localhost" ||
		origin == "http://127.0.0.1"
}

func (s *Server) isAllowedOrigin(origin string) bool {
	norm := strings.TrimRight(strings.TrimSpace(origin), "/")
	if norm == "" {
		return false
	}
	if isAllowedLocalOrigin(norm) {
		return true
	}
	_, ok := s.allowedOrigins[norm]
	return ok
}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	origin := strings.TrimSpace(r.Header.Get("Origin"))
	if s.isAllowedOrigin(origin) {
		w.Header().Set("Access-Control-Allow-Origin", origin)
		w.Header().Set("Vary", "Origin")
		w.Header().Set("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
		w.Header().Set("Access-Control-Allow-Headers", "Content-Type, X-Tenant-ID, Authorization")
	}
	if r.Method == http.MethodOptions {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	s.mux.ServeHTTP(w, r)
}

func (s *Server) handleHealthz(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	engineStatus := "ok"
	var engineBackends any
	var engineHydration any
	if s.engine != nil {
		if insp, ok := s.engine.(EngineInspector); ok {
			details, err := insp.HealthDetails(r.Context())
			if err != nil {
				engineStatus = "degraded: " + err.Error()
			} else if details != nil {
				if b, exists := details["backends"]; exists {
					engineBackends = b
				}
				if h, exists := details["hydration"]; exists {
					engineHydration = h
				}
			}
		} else if err := s.engine.Healthz(r.Context()); err != nil {
			engineStatus = "degraded: " + err.Error()
		}
	}

	busName, busInfo := syncengine.BackendInfoOf(s.bus)
	if checker, ok := s.bus.(syncengine.HealthChecker); ok {
		if err := checker.HealthCheck(r.Context()); err != nil {
			busInfo["status"] = "degraded: " + err.Error()
		}
	}

	payload := map[string]any{
		"status":              "ok",
		"service":             "gateway-sync",
		"engine_status":       engineStatus,
		"event_bus_backend":   busName,
		"event_bus":           busInfo,
		"auth_mode":           s.auth.Mode,
		"dev_auth_enabled":    s.auth.EnableDevAuthToken,
		"dev_samples_enabled": s.auth.EnableDevSamples,
		"hydrated_index_docs": s.state.Count(),
	}
	if engineBackends != nil {
		payload["engine_backends"] = engineBackends
	}
	if engineHydration != nil {
		payload["engine_hydration"] = engineHydration
	}
	writeJSON(w, http.StatusOK, payload)
}

func (s *Server) handleDevToken(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	if !s.auth.EnableDevAuthToken {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "dev auth token minter is disabled (set ENABLE_DEV_AUTH_TOKEN=true for local demo)"})
		return
	}
	if strings.TrimSpace(s.auth.JWTSecret) == "" {
		writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "JWT_SECRET is not configured"})
		return
	}
	var body struct {
		Persona string `json:"persona"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16<<10)).Decode(&body); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}
	if strings.TrimSpace(body.Persona) == "" {
		body.Persona = "admin"
	}
	ttl := time.Hour
	tok, claims, err := MintDemoPersonaToken(body.Persona, s.auth, ttl, s.nowFn())
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"token":      tok,
		"token_type": "Bearer",
		"persona":    strings.ToLower(strings.TrimSpace(body.Persona)),
		"expires_in": int(ttl.Seconds()),
		"claims":     claims,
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
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	if !s.requireRoles(w, claims, "admin", "sync") {
		return
	}
	var payload ingestPayload
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<20)).Decode(&payload); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}

	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if claims != nil {
		headerTenant = claims.TenantID
	}

	// Handle explicit DELETE operation
	if payload.Op == model.OpDelete {
		payload.TenantID = strings.TrimSpace(payload.TenantID)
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
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	if !s.requireRoles(w, claims, "admin", "sync") {
		return
	}
	var req model.ReconcileRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16<<20)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if claims != nil {
		headerTenant = claims.TenantID
	}
	req.TenantID = strings.TrimSpace(req.TenantID)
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

func (s *Server) handleOntology(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	if !s.requireRoles(w, claims, "admin", "sync") {
		return
	}
	var req model.OntologyRegisterRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4<<20)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if claims != nil {
		headerTenant = claims.TenantID
	}
	req.TenantID = strings.TrimSpace(req.TenantID)
	if headerTenant != "" && req.TenantID != "" && headerTenant != req.TenantID {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-tenant ontology registration forbidden"})
		return
	}
	if req.TenantID == "" {
		req.TenantID = headerTenant
	}
	if req.TenantID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
		return
	}
	if len(req.Terms) == 0 {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "terms must not be empty"})
		return
	}

	ontClient, ok := s.engine.(EngineOntologyClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support ontology registration"})
		return
	}
	resp, err := ontClient.RegisterOntology(r.Context(), req.TenantID, req.Terms)
	if err != nil {
		status := http.StatusBadGateway
		if errors.Is(err, ErrUpstreamTimeout) {
			status = http.StatusGatewayTimeout
		}
		writeJSON(w, status, map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) handleQuery(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	start := time.Now()
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		s.metrics.RecordQuery(elapsedMs(start), false, true)
		return
	}
	var req model.QueryRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&req); err != nil {
		s.metrics.RecordQuery(elapsedMs(start), false, true)
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}

	// Enforce tenant header / JWT claim match (strict multi-tenant boundary)
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if claims != nil {
		headerTenant = claims.TenantID
	}
	req.TenantID = strings.TrimSpace(req.TenantID)
	if headerTenant != "" && req.TenantID != "" && headerTenant != req.TenantID {
		s.metrics.RecordQuery(elapsedMs(start), false, true)
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-tenant query forbidden"})
		return
	}
	if req.TenantID == "" {
		req.TenantID = headerTenant
	}

	// In jwt mode, derive acl_scopes EXCLUSIVELY from verified JWT claims (ignoring caller body & wildcard "*").
	if claims != nil {
		verifiedScopes := claims.SanitizedACLScopes()
		if len(verifiedScopes) == 0 {
			s.metrics.RecordQuery(elapsedMs(start), false, true)
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "verified JWT has no authorized acl_scopes"})
			return
		}
		req.ACLScopes = verifiedScopes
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
	if _, ok := s.authenticateRequest(w, r); !ok {
		return
	}
	snap := s.metrics.Snapshot(s.bus)
	if insp, ok := s.engine.(EngineInspector); ok {
		if details, err := insp.HealthDetails(r.Context()); err == nil && details != nil {
			if engBackends, ok := details["backends"].(map[string]any); ok {
				if snap.Backends == nil {
					snap.Backends = make(map[string]any)
				}
				for k, v := range engBackends {
					snap.Backends[k] = v
				}
			}
		}
	}
	writeJSON(w, http.StatusOK, snap)
}

func (s *Server) handleAblations(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	if _, ok := s.authenticateRequest(w, r); !ok {
		return
	}
	evalClient, ok := s.engine.(EngineEvalClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support ablations endpoint"})
		return
	}
	data, err := evalClient.Ablations(r.Context())
	if err != nil {
		status := http.StatusBadGateway
		if errors.Is(err, ErrUpstreamTimeout) {
			status = http.StatusGatewayTimeout
		}
		writeJSON(w, status, map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, data)
}

func (s *Server) handleCorpusSamples(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	if !s.auth.EnableDevSamples {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "corpus samples endpoint is disabled (set ENABLE_DEV_SAMPLES=true for local demo)"})
		return
	}
	if !s.requireRoles(w, claims, "admin") {
		return
	}
	evalClient, ok := s.engine.(EngineEvalClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support corpus samples endpoint"})
		return
	}
	data, err := evalClient.CorpusSamples(r.Context())
	if err != nil {
		status := http.StatusBadGateway
		if errors.Is(err, ErrUpstreamTimeout) {
			status = http.StatusGatewayTimeout
		}
		writeJSON(w, status, map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, data)
}

func (s *Server) handleOverview(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	queryTenant := strings.TrimSpace(r.URL.Query().Get("tenant_id"))
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if claims != nil {
		headerTenant = claims.TenantID
	}
	if headerTenant != "" && queryTenant != "" && headerTenant != queryTenant {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-tenant overview forbidden"})
		return
	}
	tenantID := queryTenant
	if tenantID == "" {
		tenantID = headerTenant
	}

	busName, busInfo := syncengine.BackendInfoOf(s.bus)
	result := map[string]any{
		"service":           "gateway-sync",
		"event_bus_backend": busName,
		"event_bus":         busInfo,
		"gateway_metrics":   s.metrics.Snapshot(s.bus),
	}

	if insp, ok := s.engine.(EngineInspector); ok {
		overview, err := insp.Overview(r.Context(), tenantID)
		if err != nil {
			status := http.StatusBadGateway
			if errors.Is(err, ErrUpstreamTimeout) {
				status = http.StatusGatewayTimeout
			}
			writeJSON(w, status, map[string]string{"error": err.Error()})
			return
		}
		for k, v := range overview {
			result[k] = v
		}
	}

	writeJSON(w, http.StatusOK, result)
}

func elapsedMs(start time.Time) float64 {
	return float64(time.Since(start).Microseconds()) / 1000.0
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
