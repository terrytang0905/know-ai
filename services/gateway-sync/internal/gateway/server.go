package gateway

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"know-ai/gateway-sync/internal/connectors"
	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

const maxUploadBytes = 4 << 20 // 4 MiB per uploaded document

var (
	validKBIDPattern   = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`)
	nonSlugCharPattern = regexp.MustCompile(`[^a-zA-Z0-9._-]+`)
)

type auditContextKey struct{}

type auditMeta struct {
	tenantID string
	sub      string
	roles    []string
}

type auditResponseWriter struct {
	http.ResponseWriter
	status int
}

func (w *auditResponseWriter) WriteHeader(code int) {
	w.status = code
	w.ResponseWriter.WriteHeader(code)
}

func generateRequestID() string {
	var b [12]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "req-fallback"
	}
	return hex.EncodeToString(b[:])
}

// Server exposes Know AI's Go HTTP Gateway & Incremental Sync endpoints.
type Server struct {
	engine             EngineClient
	bus                syncengine.EventBus
	state              *syncengine.IndexState
	reconciler         *syncengine.Reconciler
	connectors         *connectors.Manager
	metrics            *MetricsTracker
	auth               AuthConfig
	mux                *http.ServeMux
	allowedOrigins     map[string]struct{}
	allowLocalhostCORS bool
	logger             *slog.Logger
	nowFn              func() time.Time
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

// TryNewServer constructs a configured Gateway HTTP handler loading auth settings from env,
// failing closed if environment authentication settings are invalid.
func TryNewServer(engine EngineClient, bus syncengine.EventBus, state *syncengine.IndexState) (*Server, error) {
	authCfg, err := LoadAuthConfigFromEnv()
	if err != nil {
		return nil, err
	}
	return NewServerWithAuth(engine, bus, state, authCfg), nil
}

// NewServer constructs a configured Gateway HTTP handler loading auth settings from env.
// It fails closed (panics) rather than silently downgrading to dev-header if auth env config is invalid.
func NewServer(engine EngineClient, bus syncengine.EventBus, state *syncengine.IndexState) *Server {
	srv, err := TryNewServer(engine, bus, state)
	if err != nil {
		panic("know-ai gateway: fail-closed auth configuration error: " + err.Error())
	}
	return srv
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
	reconciler := syncengine.NewReconciler(bus, state, engine)
	connStore, _ := connectors.NewStateStore("")
	s := &Server{
		engine:             engine,
		bus:                bus,
		state:              state,
		reconciler:         reconciler,
		connectors:         connectors.NewManager(connStore, reconciler),
		metrics:            NewMetricsTracker(),
		auth:               authCfg,
		mux:                http.NewServeMux(),
		allowedOrigins:     make(map[string]struct{}),
		allowLocalhostCORS: parseEnvBool("CORS_ALLOW_LOCALHOST", true),
		logger:             slog.New(slog.NewJSONHandler(os.Stdout, nil)),
		nowFn:              time.Now,
	}
	s.SetAllowedOrigins(ParseAllowedOrigins(os.Getenv("CORS_ALLOWED_ORIGINS")))
	s.mux.HandleFunc("/livez", s.handleLivez)
	s.mux.HandleFunc("/readyz", s.handleReadyz)
	s.mux.HandleFunc("/healthz", s.handleHealthz)
	s.mux.HandleFunc("/v1/auth/dev-token", s.handleDevToken)
	s.mux.HandleFunc("/v1/ingest", s.handleIngest)
	s.mux.HandleFunc("/v1/sync/reconcile", s.handleReconcile)
	s.mux.HandleFunc("/v1/connectors", s.handleConnectors)
	s.mux.HandleFunc("/v1/connectors/", s.handleConnectorSubroutes)
	s.mux.HandleFunc("/v1/ontology", s.handleOntology)
	s.mux.HandleFunc("/v1/query", s.handleQuery)
	s.mux.HandleFunc("/v1/metrics", s.handleMetrics)
	s.mux.HandleFunc("/v1/admin/overview", s.handleAdminOverview)
	s.mux.HandleFunc("/v1/corpus/overview", s.handleCorpusOverview)
	s.mux.HandleFunc("/v1/corpus/samples", s.handleCorpusSamples)
	s.mux.HandleFunc("/v1/eval/ablations", s.handleAblations)
	s.mux.HandleFunc("/v1/kbs", s.handleKBs)
	s.mux.HandleFunc("/v1/kbs/", s.handleKBSubroutes)
	s.mux.HandleFunc("/v1/memories", s.handleMemories)
	s.mux.HandleFunc("/v1/memories/", s.handleMemorySubroutes)
	s.mux.HandleFunc("/v1/skills", s.handleSkills)
	s.mux.HandleFunc("/v1/skills/", s.handleSkillSubroutes)
	s.mux.HandleFunc("/v1/context/assemble", s.handleContextAssemble)
	return s
}

// SetLogger overrides the structured JSON audit logger (useful in tests).
func (s *Server) SetLogger(logger *slog.Logger) {
	if logger != nil {
		s.logger = logger
	}
}

// ConfigureConnectorStore switches the connector manager to persist state at stateFilePath.
func (s *Server) ConfigureConnectorStore(stateFilePath string) error {
	store, err := connectors.NewStateStore(strings.TrimSpace(stateFilePath))
	if err != nil {
		return err
	}
	s.connectors = connectors.NewManager(store, s.reconciler)
	return nil
}

// ConnectorManager returns the gateway's enterprise data source connector manager.
func (s *Server) ConnectorManager() *connectors.Manager {
	return s.connectors
}

// SetAllowLocalhostCORS controls whether http://localhost:* and http://127.0.0.1:* are implicitly allowed by CORS.
func (s *Server) SetAllowLocalhostCORS(allow bool) {
	s.allowLocalhostCORS = allow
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
	if meta, ok := r.Context().Value(auditContextKey{}).(*auditMeta); ok && meta != nil {
		meta.tenantID = claims.TenantID
		meta.sub = claims.Sub
		meta.roles = append([]string(nil), claims.Roles...)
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
	if s.allowLocalhostCORS && isAllowedLocalOrigin(norm) {
		return true
	}
	_, ok := s.allowedOrigins[norm]
	return ok
}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	start := time.Now()
	reqID := strings.TrimSpace(r.Header.Get("X-Request-ID"))
	if reqID == "" || len(reqID) > 128 {
		reqID = generateRequestID()
	}
	w.Header().Set("X-Request-ID", reqID)

	meta := &auditMeta{
		tenantID: strings.TrimSpace(r.Header.Get("X-Tenant-ID")),
	}
	r = r.WithContext(context.WithValue(r.Context(), auditContextKey{}, meta))
	aw := &auditResponseWriter{ResponseWriter: w, status: http.StatusOK}

	origin := strings.TrimSpace(r.Header.Get("Origin"))
	if s.isAllowedOrigin(origin) {
		aw.Header().Set("Access-Control-Allow-Origin", origin)
		aw.Header().Set("Vary", "Origin")
		aw.Header().Set("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
		aw.Header().Set("Access-Control-Allow-Headers", "Content-Type, X-Tenant-ID, X-User-ID, Authorization, X-Request-ID")
	}
	if r.Method == http.MethodOptions {
		aw.WriteHeader(http.StatusNoContent)
	} else {
		s.mux.ServeHTTP(aw, r)
	}

	if s.logger != nil {
		roles := meta.roles
		if roles == nil {
			roles = []string{}
		}
		s.logger.Info(
			"http_access",
			"request_id", reqID,
			"method", r.Method,
			"path", r.URL.Path,
			"status", aw.status,
			"latency_ms", round3(elapsedMs(start)),
			"tenant_id", meta.tenantID,
			"sub", meta.sub,
			"roles", roles,
		)
	}
}

func (s *Server) handleLivez(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":  "ok",
		"service": "gateway-sync",
	})
}

func (s *Server) buildHealthPayload(ctx context.Context) (map[string]any, bool) {
	engineStatus := "ok"
	var engineBackends any
	var engineHydration any
	if s.engine != nil {
		if insp, ok := s.engine.(EngineInspector); ok {
			details, err := insp.HealthDetails(ctx)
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
		} else if err := s.engine.Healthz(ctx); err != nil {
			engineStatus = "degraded: " + err.Error()
		}
	}

	busName, busInfo := syncengine.BackendInfoOf(s.bus)
	if checker, ok := s.bus.(syncengine.HealthChecker); ok {
		if err := checker.HealthCheck(ctx); err != nil {
			busInfo["status"] = "degraded: " + err.Error()
		}
	}
	busStatus, _ := busInfo["status"].(string)
	ready := engineStatus == "ok" && (busStatus == "" || busStatus == "ok")

	payload := map[string]any{
		"status":              "ok",
		"ready":               ready,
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
	return payload, ready
}

func (s *Server) handleReadyz(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	payload, ready := s.buildHealthPayload(r.Context())
	if !ready {
		payload["status"] = "not_ready"
		writeJSON(w, http.StatusServiceUnavailable, payload)
		return
	}
	payload["status"] = "ready"
	writeJSON(w, http.StatusOK, payload)
}

func (s *Server) handleHealthz(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	payload, _ := s.buildHealthPayload(r.Context())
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
		"sub":        claims.Sub,
		"expires_in": int(ttl.Seconds()),
		"claims":     claims,
		"principal":  claims.Principal(),
	})
}

type ingestPayload struct {
	Op        model.SyncOp             `json:"op,omitempty"`
	DocID     string                   `json:"doc_id,omitempty"`
	TenantID  string                   `json:"tenant_id,omitempty"`
	Document  *model.DocumentEnvelope  `json:"document,omitempty"`
	Documents []model.DocumentEnvelope `json:"documents,omitempty"`
	// Also accept top-level DocumentEnvelope fields directly
	DocFamily    string         `json:"doc_family,omitempty"`
	Source       string         `json:"source,omitempty"`
	KBID         string         `json:"kb_id,omitempty"`
	SourceFormat string         `json:"source_format,omitempty"`
	ACLScopes    []string       `json:"acl_scopes,omitempty"`
	Version      string         `json:"version,omitempty"`
	EffectiveAt  string         `json:"effective_at,omitempty"`
	ExpiresAt    *string        `json:"expires_at,omitempty"`
	ContentHash  string         `json:"content_hash,omitempty"`
	RawContent   string         `json:"raw_content,omitempty"`
	Metadata     map[string]any `json:"metadata,omitempty"`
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
			DocID:        payload.DocID,
			DocFamily:    payload.DocFamily,
			Source:       payload.Source,
			TenantID:     payload.TenantID,
			KBID:         payload.KBID,
			SourceFormat: payload.SourceFormat,
			ACLScopes:    payload.ACLScopes,
			Version:      payload.Version,
			EffectiveAt:  payload.EffectiveAt,
			ExpiresAt:    payload.ExpiresAt,
			ContentHash:  payload.ContentHash,
			RawContent:   payload.RawContent,
			Metadata:     payload.Metadata,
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

	report, err := s.reconciler.ReconcileWithOptions(r.Context(), req.TenantID, req.Documents, syncengine.ReconcileOptions{
		KBID:              req.KBID,
		SourceSystem:      req.SourceSystem,
		SourceSystems:     req.SourceSystems,
		AllowOrphanDelete: req.AllowOrphanDelete,
	})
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

func (s *Server) handleAdminOverview(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	if !s.requireRoles(w, claims, "admin") {
		return
	}
	s.serveOverview(w, r, claims, true)
}

func (s *Server) handleCorpusOverview(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	isAdmin := claims == nil || claims.HasAnyRole("admin")
	s.serveOverview(w, r, claims, isAdmin)
}

func (s *Server) serveOverview(w http.ResponseWriter, r *http.Request, claims *JWTClaims, isAdmin bool) {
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

	var aclScopes []string
	if claims != nil {
		aclScopes = claims.SanitizedACLScopes()
	}

	busName, busInfo := syncengine.BackendInfoOf(s.bus)
	result := map[string]any{
		"service":           "gateway-sync",
		"event_bus_backend": busName,
		"event_bus":         busInfo,
		"gateway_metrics":   s.metrics.Snapshot(s.bus),
	}

	if scopedInsp, ok := s.engine.(EngineScopedInspector); ok {
		overview, err := scopedInsp.OverviewScoped(r.Context(), tenantID, aclScopes, isAdmin)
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
	} else if insp, ok := s.engine.(EngineInspector); ok {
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

func engineErrStatus(err error) int {
	if errors.Is(err, ErrUpstreamTimeout) {
		return http.StatusGatewayTimeout
	}
	var httpErr *EngineHTTPError
	if errors.As(err, &httpErr) && httpErr.StatusCode >= 400 && httpErr.StatusCode < 500 {
		return httpErr.StatusCode
	}
	return http.StatusBadGateway
}

func canonicalUploadFormat(filename, formatHint string) (string, error) {
	raw := strings.ToLower(strings.TrimPrefix(strings.TrimSpace(formatHint), "."))
	if raw == "" && strings.TrimSpace(filename) != "" {
		raw = strings.ToLower(strings.TrimPrefix(filepath.Ext(strings.TrimSpace(filename)), "."))
	}
	switch raw {
	case "md", "markdown":
		return "md", nil
	case "txt":
		return "txt", nil
	case "csv":
		return "csv", nil
	case "json":
		return "json", nil
	case "":
		return "", errors.New("document format is required (.md, .txt, .csv, .json)")
	default:
		return "", errors.New("unsupported document format: " + raw + " (supported: md, txt, csv, json)")
	}
}

func sanitizeDocSlug(kbID, filename string) string {
	base := strings.TrimSpace(filepath.Base(filename))
	ext := filepath.Ext(base)
	stem := strings.TrimSuffix(base, ext)
	stem = strings.ToLower(strings.Trim(nonSlugCharPattern.ReplaceAllString(stem, "-"), "-._"))
	if stem == "" {
		stem = "doc"
	}
	if len(stem) > 48 {
		stem = stem[:48]
	}
	return kbID + "-" + stem
}

func (s *Server) resolveTenant(r *http.Request, claims *JWTClaims, explicitTenant string) (string, bool, string) {
	headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	if claims != nil {
		headerTenant = claims.TenantID
	}
	reqTenant := strings.TrimSpace(explicitTenant)
	if headerTenant != "" && reqTenant != "" && headerTenant != reqTenant {
		return "", false, "cross-tenant operation forbidden"
	}
	if reqTenant == "" {
		reqTenant = headerTenant
	}
	return reqTenant, true, ""
}

func (s *Server) handleKBs(w http.ResponseWriter, r *http.Request) {
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	kbClient, ok := s.engine.(EngineKBClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support knowledge bases"})
		return
	}

	switch r.Method {
	case http.MethodGet:
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, r.URL.Query().Get("tenant_id"))
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		res, err := kbClient.ListKBs(r.Context(), tenantID)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
	case http.MethodPost:
		if !s.requireRoles(w, claims, "admin", "sync") {
			return
		}
		var body map[string]any
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
			return
		}
		rawTenant, _ := body["tenant_id"].(string)
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, rawTenant)
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		if tenantID == "" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
			return
		}
		body["tenant_id"] = tenantID
		rawKB, _ := body["kb_id"].(string)
		rawKB = strings.TrimSpace(rawKB)
		if rawKB != "" && !validKBIDPattern.MatchString(rawKB) {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid kb_id format"})
			return
		}
		res, err := kbClient.UpsertKB(r.Context(), body)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
	default:
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
	}
}

func (s *Server) handleKBSubroutes(w http.ResponseWriter, r *http.Request) {
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	trimmed := strings.TrimPrefix(r.URL.Path, "/v1/kbs/")
	trimmed = strings.Trim(trimmed, "/")
	if trimmed == "" {
		writeJSON(w, http.StatusNotFound, map[string]string{"error": "kb_id is required"})
		return
	}
	parts := strings.Split(trimmed, "/")
	kbID, err := url.PathUnescape(parts[0])
	if err != nil || !validKBIDPattern.MatchString(kbID) {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid kb_id"})
		return
	}

	// DELETE /v1/kbs/{kb_id}
	if len(parts) == 1 {
		if r.Method != http.MethodDelete {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		if !s.requireRoles(w, claims, "admin", "sync") {
			return
		}
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, r.URL.Query().Get("tenant_id"))
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		if tenantID == "" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
			return
		}
		if kbID == "default" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "cannot delete the default knowledge base"})
			return
		}
		kbClient, ok := s.engine.(EngineKBClient)
		if !ok {
			writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support knowledge bases"})
			return
		}
		res, err := kbClient.DeleteKB(r.Context(), tenantID, kbID)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		// Keep Gateway IndexState & dedup store consistent with cascade-deleted KB docs
		if rawIDs, ok := res["deleted_doc_ids"].([]any); ok {
			for _, item := range rawIDs {
				if did, ok := item.(string); ok && strings.TrimSpace(did) != "" {
					s.state.Delete(tenantID, did)
					s.bus.ClearDedupForDoc(tenantID, did)
				}
			}
		}
		writeJSON(w, http.StatusOK, res)
		return
	}

	// GET /v1/kbs/{kb_id}/documents
	if len(parts) == 2 && parts[1] == "documents" {
		if r.Method != http.MethodGet {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, r.URL.Query().Get("tenant_id"))
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		kbClient, ok := s.engine.(EngineKBClient)
		if !ok {
			writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support knowledge bases"})
			return
		}
		statusFilter := strings.TrimSpace(r.URL.Query().Get("status"))
		isAdmin := claims == nil || claims.HasAnyRole("admin")
		var aclScopes []string
		if claims != nil {
			aclScopes = claims.SanitizedACLScopes()
		}
		var res map[string]any
		if scopedClient, ok := s.engine.(EngineScopedKBClient); ok {
			res, err = scopedClient.ListKBDocumentsScoped(r.Context(), tenantID, kbID, statusFilter, aclScopes, isAdmin)
		} else {
			res, err = kbClient.ListKBDocuments(r.Context(), tenantID, kbID, statusFilter)
		}
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
		return
	}

	// POST /v1/kbs/{kb_id}/documents/upload
	if len(parts) == 3 && parts[1] == "documents" && parts[2] == "upload" {
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		if !s.requireRoles(w, claims, "admin", "sync") {
			return
		}
		s.handleKBDocumentUpload(w, r, claims, kbID)
		return
	}

	// DELETE /v1/kbs/{kb_id}/documents/{doc_id}
	if len(parts) == 3 && parts[1] == "documents" {
		if r.Method != http.MethodDelete {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		if !s.requireRoles(w, claims, "admin", "sync") {
			return
		}
		docID, err := url.PathUnescape(parts[2])
		docID = strings.TrimSpace(docID)
		if err != nil || docID == "" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid doc_id"})
			return
		}
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, r.URL.Query().Get("tenant_id"))
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		if tenantID == "" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
			return
		}
		pub, applied, err := s.reconciler.IngestDelete(r.Context(), tenantID, docID)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"op":        model.OpDelete,
			"kb_id":     kbID,
			"doc_id":    docID,
			"tenant_id": tenantID,
			"published": pub,
			"applied":   applied,
		})
		return
	}

	writeJSON(w, http.StatusNotFound, map[string]string{"error": "unknown knowledge base route"})
}

type uploadDocPayload struct {
	TenantID      string         `json:"tenant_id,omitempty"`
	Filename      string         `json:"filename,omitempty"`
	Content       string         `json:"content,omitempty"`
	ContentBase64 string         `json:"content_base64,omitempty"`
	Format        string         `json:"format,omitempty"`
	DocID         string         `json:"doc_id,omitempty"`
	DocFamily     string         `json:"doc_family,omitempty"`
	Version       string         `json:"version,omitempty"`
	ACLScopes     []string       `json:"acl_scopes,omitempty"`
	EffectiveAt   string         `json:"effective_at,omitempty"`
	ExpiresAt     *string        `json:"expires_at,omitempty"`
	Source        string         `json:"source,omitempty"`
	Metadata      map[string]any `json:"metadata,omitempty"`
}

func (s *Server) handleKBDocumentUpload(w http.ResponseWriter, r *http.Request, claims *JWTClaims, kbID string) {
	var req uploadDocPayload
	contentType := strings.ToLower(strings.TrimSpace(r.Header.Get("Content-Type")))

	if strings.HasPrefix(contentType, "multipart/form-data") {
		r.Body = http.MaxBytesReader(w, r.Body, maxUploadBytes+512<<10)
		if err := r.ParseMultipartForm(maxUploadBytes); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid multipart upload: " + err.Error()})
			return
		}
		req.TenantID = strings.TrimSpace(r.FormValue("tenant_id"))
		req.Filename = strings.TrimSpace(r.FormValue("filename"))
		req.Format = strings.TrimSpace(r.FormValue("format"))
		req.DocID = strings.TrimSpace(r.FormValue("doc_id"))
		req.DocFamily = strings.TrimSpace(r.FormValue("doc_family"))
		req.Version = strings.TrimSpace(r.FormValue("version"))
		req.EffectiveAt = strings.TrimSpace(r.FormValue("effective_at"))
		req.Source = strings.TrimSpace(r.FormValue("source"))
		if exp := strings.TrimSpace(r.FormValue("expires_at")); exp != "" {
			req.ExpiresAt = &exp
		}
		if rawScopes := strings.TrimSpace(r.FormValue("acl_scopes")); rawScopes != "" {
			for _, sc := range strings.Split(rawScopes, ",") {
				if trimmed := strings.TrimSpace(sc); trimmed != "" {
					req.ACLScopes = append(req.ACLScopes, trimmed)
				}
			}
		}
		file, header, err := r.FormFile("file")
		if err == nil {
			defer file.Close()
			if req.Filename == "" && header != nil {
				req.Filename = header.Filename
			}
			rawBytes, readErr := io.ReadAll(io.LimitReader(file, maxUploadBytes+1))
			if readErr != nil {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "failed reading uploaded file: " + readErr.Error()})
				return
			}
			if len(rawBytes) > maxUploadBytes {
				writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "uploaded file exceeds 4 MiB limit"})
				return
			}
			req.Content = string(rawBytes)
		} else {
			req.Content = r.FormValue("content")
		}
	} else {
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, maxUploadBytes+512<<10)).Decode(&req); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
			return
		}
		if req.Content == "" && strings.TrimSpace(req.ContentBase64) != "" {
			decoded, err := base64.StdEncoding.DecodeString(strings.TrimSpace(req.ContentBase64))
			if err != nil {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid content_base64: " + err.Error()})
				return
			}
			req.Content = string(decoded)
		}
	}

	if len(req.Content) > maxUploadBytes {
		writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "uploaded content exceeds 4 MiB limit"})
		return
	}
	if strings.TrimSpace(req.Content) == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "document content must not be empty"})
		return
	}

	tenantID, allowed, errMsg := s.resolveTenant(r, claims, req.TenantID)
	if !allowed {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
		return
	}
	if tenantID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
		return
	}

	canonFmt, err := canonicalUploadFormat(req.Filename, req.Format)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}
	if canonFmt == "json" {
		var js any
		if err := json.Unmarshal([]byte(strings.TrimPrefix(req.Content, "\xef\xbb\xbf")), &js); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid JSON document: " + err.Error()})
			return
		}
	}

	filename := strings.TrimSpace(req.Filename)
	if filename == "" {
		if strings.TrimSpace(req.DocID) != "" {
			filename = strings.TrimSpace(req.DocID) + "." + canonFmt
		} else {
			filename = "upload." + canonFmt
		}
	}
	docID := strings.TrimSpace(req.DocID)
	if docID == "" {
		docID = sanitizeDocSlug(kbID, filename)
	}
	docFamily := strings.TrimSpace(req.DocFamily)
	if docFamily == "" {
		docFamily = docID
	}
	version := strings.TrimSpace(req.Version)
	if version == "" {
		version = "v1.0"
	}
	effectiveAt := strings.TrimSpace(req.EffectiveAt)
	if effectiveAt == "" {
		effectiveAt = s.nowFn().UTC().Format(time.RFC3339)
	}
	source := strings.TrimSpace(req.Source)
	if source == "" {
		source = "upload"
	}

	scopes := make([]string, 0, len(req.ACLScopes))
	for _, sc := range req.ACLScopes {
		sc = strings.TrimSpace(sc)
		if sc != "" && sc != "*" {
			scopes = append(scopes, sc)
		}
	}
	if len(scopes) == 0 {
		scopes = []string{"public"}
	}

	meta := make(map[string]any, len(req.Metadata)+3)
	for k, v := range req.Metadata {
		meta[k] = v
	}
	meta["filename"] = filename
	meta["source_format"] = canonFmt
	meta["kb_id"] = kbID

	env := model.DocumentEnvelope{
		DocID:        docID,
		DocFamily:    docFamily,
		Source:       source,
		TenantID:     tenantID,
		KBID:         kbID,
		SourceFormat: canonFmt,
		ACLScopes:    scopes,
		Version:      version,
		EffectiveAt:  effectiveAt,
		ExpiresAt:    req.ExpiresAt,
		RawContent:   req.Content,
		Metadata:     meta,
	}
	if err := env.Validate(); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}

	pub, applied, err := s.reconciler.IngestUpsert(r.Context(), env)
	if err != nil {
		writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
		return
	}
	dedupSkipped := 0
	if !pub {
		dedupSkipped = 1
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":        "uploaded",
		"kb_id":         kbID,
		"tenant_id":     tenantID,
		"doc_id":        env.DocID,
		"doc_family":    env.DocFamily,
		"version":       env.Version,
		"format":        canonFmt,
		"filename":      filename,
		"content_hash":  env.ContentHash,
		"acl_scopes":    env.ACLScopes,
		"published":     pub,
		"applied":       applied,
		"dedup_skipped": dedupSkipped,
	})
}

func (s *Server) resolveMemoryIdentity(
	r *http.Request,
	claims *JWTClaims,
	explicitTenant, explicitUser string,
) (tenantID string, userID string, status int, errMsg string) {
	resolvedTenant, allowed, tenantErr := s.resolveTenant(r, claims, explicitTenant)
	if !allowed {
		return "", "", http.StatusForbidden, tenantErr
	}
	if resolvedTenant == "" {
		return "", "", http.StatusBadRequest, "tenant_id is required"
	}

	headerUser := strings.TrimSpace(r.Header.Get("X-User-ID"))
	reqUser := strings.TrimSpace(explicitUser)

	if claims != nil {
		sub := strings.TrimSpace(claims.Sub)
		if sub == "" {
			return "", "", http.StatusForbidden, "verified JWT missing sub claim"
		}
		// Strict user isolation in jwt mode: caller can NEVER access another user's memories.
		if headerUser != "" && headerUser != sub {
			return "", "", http.StatusForbidden, "cross-user memory access forbidden: X-User-ID does not match verified JWT sub"
		}
		if reqUser != "" && reqUser != sub {
			return "", "", http.StatusForbidden, "cross-user memory access forbidden: user_id does not match verified JWT sub"
		}
		return resolvedTenant, sub, 0, ""
	}

	// dev-header mode: accept X-User-ID or explicit user_id, rejecting mismatches and defaulting cleanly.
	if headerUser != "" && reqUser != "" && headerUser != reqUser {
		return "", "", http.StatusForbidden, "cross-user memory access forbidden: X-User-ID does not match user_id"
	}
	resolvedUser := reqUser
	if resolvedUser == "" {
		resolvedUser = headerUser
	}
	if resolvedUser == "" {
		resolvedUser = "dev-user"
	}
	return resolvedTenant, resolvedUser, 0, ""
}

func (s *Server) handleMemories(w http.ResponseWriter, r *http.Request) {
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	memClient, ok := s.engine.(EngineMemoryClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support memories"})
		return
	}

	switch r.Method {
	case http.MethodGet:
		qs := r.URL.Query()
		tenantID, userID, errStatus, errMsg := s.resolveMemoryIdentity(r, claims, qs.Get("tenant_id"), qs.Get("user_id"))
		if errStatus != 0 {
			writeJSON(w, errStatus, map[string]string{"error": errMsg})
			return
		}
		res, err := memClient.ListMemories(
			r.Context(),
			tenantID,
			userID,
			qs.Get("memory_type"),
			qs.Get("status"),
			qs.Get("agent_id"),
			qs.Get("session_id"),
		)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
	case http.MethodPost:
		var body map[string]any
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
			return
		}
		rawTenant, _ := body["tenant_id"].(string)
		rawUser, _ := body["user_id"].(string)
		tenantID, userID, errStatus, errMsg := s.resolveMemoryIdentity(r, claims, rawTenant, rawUser)
		if errStatus != 0 {
			writeJSON(w, errStatus, map[string]string{"error": errMsg})
			return
		}
		body["tenant_id"] = tenantID
		body["user_id"] = userID
		res, err := memClient.WriteMemory(r.Context(), body)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
	default:
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
	}
}

func (s *Server) handleMemorySubroutes(w http.ResponseWriter, r *http.Request) {
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	memClient, ok := s.engine.(EngineMemoryClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support memories"})
		return
	}

	subpath := strings.Trim(strings.TrimPrefix(r.URL.Path, "/v1/memories/"), "/")
	if subpath == "" || strings.Contains(subpath, "/") {
		writeJSON(w, http.StatusNotFound, map[string]string{"error": "unknown memory route"})
		return
	}

	// POST /v1/memories/search
	if subpath == "search" {
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		var body map[string]any
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
			return
		}
		rawTenant, _ := body["tenant_id"].(string)
		rawUser, _ := body["user_id"].(string)
		tenantID, userID, errStatus, errMsg := s.resolveMemoryIdentity(r, claims, rawTenant, rawUser)
		if errStatus != 0 {
			writeJSON(w, errStatus, map[string]string{"error": errMsg})
			return
		}
		body["tenant_id"] = tenantID
		body["user_id"] = userID
		res, err := memClient.SearchMemories(r.Context(), body)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
		return
	}

	// POST /v1/memories/consolidate
	if subpath == "consolidate" {
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		body := map[string]any{}
		if r.Body != nil {
			dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 256<<10))
			if err := dec.Decode(&body); err != nil && !errors.Is(err, io.EOF) {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
				return
			}
		}
		rawTenant, _ := body["tenant_id"].(string)
		rawUser, _ := body["user_id"].(string)
		tenantID, userID, errStatus, errMsg := s.resolveMemoryIdentity(r, claims, rawTenant, rawUser)
		if errStatus != 0 {
			writeJSON(w, errStatus, map[string]string{"error": errMsg})
			return
		}
		body["tenant_id"] = tenantID
		body["user_id"] = userID
		res, err := memClient.ConsolidateMemories(r.Context(), body)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
		return
	}

	// DELETE /v1/memories/{memory_id}
	if r.Method != http.MethodDelete {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	memoryID, err := url.PathUnescape(subpath)
	memoryID = strings.TrimSpace(memoryID)
	if err != nil || memoryID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid memory_id"})
		return
	}
	qs := r.URL.Query()
	tenantID, userID, errStatus, errMsg := s.resolveMemoryIdentity(r, claims, qs.Get("tenant_id"), qs.Get("user_id"))
	if errStatus != 0 {
		writeJSON(w, errStatus, map[string]string{"error": errMsg})
		return
	}
	res, err := memClient.ForgetMemory(r.Context(), tenantID, userID, memoryID)
	if err != nil {
		writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleSkills(w http.ResponseWriter, r *http.Request) {
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	skillClient, ok := s.engine.(EngineSkillContextClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support skills"})
		return
	}

	switch r.Method {
	case http.MethodGet:
		qs := r.URL.Query()
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, qs.Get("tenant_id"))
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		var scopes []string
		includeAll := false
		if claims != nil {
			if claims.HasAnyRole("admin") {
				includeAll = true
			} else {
				scopes = claims.SanitizedACLScopes()
			}
		} else if raw := strings.TrimSpace(qs.Get("acl_scopes")); raw != "" {
			for _, sc := range strings.Split(raw, ",") {
				sc = strings.TrimSpace(sc)
				if sc != "" && sc != "*" {
					scopes = append(scopes, sc)
				}
			}
		}
		res, err := skillClient.ListSkills(r.Context(), tenantID, qs.Get("status"), scopes, includeAll)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
	case http.MethodPost:
		if !s.requireRoles(w, claims, "admin", "sync") {
			return
		}
		var body map[string]any
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 2<<20)).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
			return
		}
		rawTenant, _ := body["tenant_id"].(string)
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, rawTenant)
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		if tenantID == "" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
			return
		}
		body["tenant_id"] = tenantID
		res, err := skillClient.RegisterSkill(r.Context(), body)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
	default:
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
	}
}

func (s *Server) handleSkillSubroutes(w http.ResponseWriter, r *http.Request) {
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	skillClient, ok := s.engine.(EngineSkillContextClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support skills"})
		return
	}

	subpath := strings.Trim(strings.TrimPrefix(r.URL.Path, "/v1/skills/"), "/")
	if subpath == "" || strings.Contains(subpath, "/") {
		writeJSON(w, http.StatusNotFound, map[string]string{"error": "unknown skill route"})
		return
	}

	// POST /v1/skills/route
	if subpath == "route" {
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		var body map[string]any
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
			return
		}
		rawTenant, _ := body["tenant_id"].(string)
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, rawTenant)
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		if tenantID == "" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
			return
		}
		body["tenant_id"] = tenantID
		if claims != nil {
			verifiedScopes := claims.SanitizedACLScopes()
			if len(verifiedScopes) == 0 {
				writeJSON(w, http.StatusForbidden, map[string]string{"error": "verified JWT has no authorized acl_scopes"})
				return
			}
			body["acl_scopes"] = verifiedScopes
		}
		res, err := skillClient.RouteSkills(r.Context(), body)
		if err != nil {
			writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)
		return
	}

	// DELETE /v1/skills/{skill_id}
	if r.Method != http.MethodDelete {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	if !s.requireRoles(w, claims, "admin", "sync") {
		return
	}
	skillID, err := url.PathUnescape(subpath)
	skillID = strings.TrimSpace(skillID)
	if err != nil || skillID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid skill_id"})
		return
	}
	tenantID, allowed, errMsg := s.resolveTenant(r, claims, r.URL.Query().Get("tenant_id"))
	if !allowed {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
		return
	}
	if tenantID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
		return
	}
	res, err := skillClient.DeleteSkill(r.Context(), tenantID, skillID)
	if err != nil {
		writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleContextAssemble(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	start := time.Now()
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	skillClient, ok := s.engine.(EngineSkillContextClient)
	if !ok {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "engine client does not support context assembly"})
		return
	}

	var body map[string]any
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&body); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
		return
	}
	rawTenant, _ := body["tenant_id"].(string)
	rawUser, _ := body["user_id"].(string)
	tenantID, userID, errStatus, errMsg := s.resolveMemoryIdentity(r, claims, rawTenant, rawUser)
	if errStatus != 0 {
		writeJSON(w, errStatus, map[string]string{"error": errMsg})
		return
	}
	body["tenant_id"] = tenantID
	body["user_id"] = userID

	if claims != nil {
		verifiedScopes := claims.SanitizedACLScopes()
		if len(verifiedScopes) == 0 {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "verified JWT has no authorized acl_scopes"})
			return
		}
		body["acl_scopes"] = verifiedScopes
	}

	res, err := skillClient.AssembleContext(r.Context(), body)
	if err != nil {
		writeJSON(w, engineErrStatus(err), map[string]string{"error": err.Error()})
		return
	}
	if res != nil {
		dur := round3(elapsedMs(start))
		if lb, ok := res["latency_breakdown"].(map[string]any); ok {
			lb["gateway_ms"] = dur
		} else {
			res["gateway_ms"] = dur
		}
	}
	writeJSON(w, http.StatusOK, res)
}

func elapsedMs(start time.Time) float64 {
	return float64(time.Since(start).Microseconds()) / 1000.0
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
