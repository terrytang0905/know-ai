package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	syncengine "know-ai/gateway-sync/internal/sync"
)

type scopedMockEngine struct {
	*mockEngineClient
	mu                sync.Mutex
	lastOverviewAdmin bool
	lastOverviewACL   []string
	lastKBAdmin       bool
	lastKBACL         []string
}

func newScopedMockEngine() *scopedMockEngine {
	return &scopedMockEngine{mockEngineClient: newMockEngine()}
}

func (m *scopedMockEngine) OverviewScoped(ctx context.Context, tenantID string, aclScopes []string, isAdmin bool) (map[string]any, error) {
	m.mu.Lock()
	m.lastOverviewAdmin = isAdmin
	m.lastOverviewACL = append([]string(nil), aclScopes...)
	m.mu.Unlock()

	docs := []map[string]any{
		{"doc_id": "pub-faq", "acl_scopes": []string{"public"}},
		{"doc_id": "sup-guide", "acl_scopes": []string{"support"}},
	}
	nodes := []map[string]any{
		{"entity_id": "SupportDesk", "name": "SupportDesk", "entity_type": "Service"},
	}
	if isAdmin {
		docs = append(docs,
			map[string]any{"doc_id": "sec-exec-ma-brief", "acl_scopes": []string{"exec-confidential", "legal-restricted"}},
			map[string]any{"doc_id": "hr-comp-bands-2026", "acl_scopes": []string{"hr-compensation"}},
		)
		nodes = append(nodes, map[string]any{"entity_id": "ProjectHorizon", "name": "ProjectHorizon", "entity_type": "Project"})
	}
	return map[string]any{
		"tenant_id": tenantID,
		"corpus": map[string]any{
			"documents":     len(docs),
			"document_list": docs,
		},
		"graph": map[string]any{
			"stats": map[string]any{"entities": len(nodes), "edges": 0},
			"nodes": nodes,
			"edges": []map[string]any{},
		},
	}, nil
}

func (m *scopedMockEngine) UpsertKB(ctx context.Context, payload map[string]any) (map[string]any, error) {
	return payload, nil
}

func (m *scopedMockEngine) ListKBs(ctx context.Context, tenantID string) (map[string]any, error) {
	return map[string]any{"knowledge_bases": []map[string]any{}}, nil
}

func (m *scopedMockEngine) DeleteKB(ctx context.Context, tenantID, kbID string) (map[string]any, error) {
	return map[string]any{"status": "deleted"}, nil
}

func (m *scopedMockEngine) ListKBDocuments(ctx context.Context, tenantID, kbID, status string) (map[string]any, error) {
	return m.ListKBDocumentsScoped(ctx, tenantID, kbID, status, nil, true)
}

func (m *scopedMockEngine) ListKBDocumentsScoped(ctx context.Context, tenantID, kbID, status string, aclScopes []string, isAdmin bool) (map[string]any, error) {
	m.mu.Lock()
	m.lastKBAdmin = isAdmin
	m.lastKBACL = append([]string(nil), aclScopes...)
	m.mu.Unlock()

	docs := []map[string]any{
		{"doc_id": "pub-faq", "acl_scopes": []string{"public"}},
		{"doc_id": "sup-guide", "acl_scopes": []string{"support"}},
	}
	if isAdmin {
		docs = append(docs,
			map[string]any{"doc_id": "sec-exec-ma-brief", "acl_scopes": []string{"exec-confidential", "legal-restricted"}},
			map[string]any{"doc_id": "hr-comp-bands-2026", "acl_scopes": []string{"hr-compensation"}},
		)
	}
	return map[string]any{
		"kb_id":     kbID,
		"tenant_id": tenantID,
		"doc_count": len(docs),
		"documents": docs,
	}, nil
}

type degradedBus struct {
	syncengine.EventBus
	healthErr error
}

func (b *degradedBus) HealthCheck(ctx context.Context) error {
	return b.healthErr
}

func TestPhase4BRBACAndACLOverviewAndKBDocuments(t *testing.T) {
	now := time.Unix(1770000000, 0)
	secret := "phase4b-strong-test-jwt-secret-0123456789abcdef"
	authCfg := AuthConfig{
		Mode:               AuthModeJWT,
		JWTSecret:          secret,
		JWTIssuer:          "know-ai",
		EnableDevAuthToken: false,
		EnableDevSamples:   false,
	}
	eng := newScopedMockEngine()
	srv := NewServerWithAuth(eng, syncengine.NewMemoryEventBus(2), syncengine.NewIndexState(), authCfg)
	srv.nowFn = func() time.Time { return now }

	supportTok, _, err := MintDemoPersonaToken("support", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint support token: %v", err)
	}
	adminTok, _, err := MintDemoPersonaToken("admin", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint admin token: %v", err)
	}

	// 1. support calling /v1/admin/overview -> 403 Forbidden
	rrAdminDeny := doJSON(t, srv, http.MethodGet, "/v1/admin/overview", nil, map[string]string{
		"Authorization": "Bearer " + supportTok,
	})
	if rrAdminDeny.Code != http.StatusForbidden {
		t.Fatalf("support GET /v1/admin/overview expected 403, got %d (%s)", rrAdminDeny.Code, rrAdminDeny.Body.String())
	}

	// 2. support calling /v1/corpus/overview -> 200 with enforce_acl (isAdmin=false) & 0 confidential docs/entities
	rrCorpSup := doJSON(t, srv, http.MethodGet, "/v1/corpus/overview", nil, map[string]string{
		"Authorization": "Bearer " + supportTok,
	})
	if rrCorpSup.Code != http.StatusOK {
		t.Fatalf("support GET /v1/corpus/overview expected 200, got %d (%s)", rrCorpSup.Code, rrCorpSup.Body.String())
	}
	bodySup := rrCorpSup.Body.String()
	if strings.Contains(bodySup, "sec-exec-ma-brief") || strings.Contains(bodySup, "hr-comp-bands-2026") || strings.Contains(bodySup, "ProjectHorizon") {
		t.Fatalf("confidential metadata leaked in support /v1/corpus/overview: %s", bodySup)
	}
	if eng.lastOverviewAdmin {
		t.Fatalf("expected isAdmin=false for support /v1/corpus/overview")
	}
	if !reflect.DeepEqual(eng.lastOverviewACL, []string{"public", "support"}) {
		t.Fatalf("expected acl_scopes=[public support], got %v", eng.lastOverviewACL)
	}

	// 3. support calling /v1/kbs/default/documents -> 200 with filtered doc_count & 0 confidential docs
	rrKBSup := doJSON(t, srv, http.MethodGet, "/v1/kbs/default/documents", nil, map[string]string{
		"Authorization": "Bearer " + supportTok,
	})
	if rrKBSup.Code != http.StatusOK {
		t.Fatalf("support GET /v1/kbs/default/documents expected 200, got %d (%s)", rrKBSup.Code, rrKBSup.Body.String())
	}
	kbBodySup := rrKBSup.Body.String()
	if strings.Contains(kbBodySup, "sec-exec-ma-brief") || strings.Contains(kbBodySup, "hr-comp-bands-2026") {
		t.Fatalf("confidential docs leaked in support /v1/kbs/default/documents: %s", kbBodySup)
	}
	if eng.lastKBAdmin {
		t.Fatalf("expected isAdmin=false for support KB documents")
	}

	// 4. admin calling /v1/admin/overview & /v1/kbs/default/documents -> 200 with full view
	rrAdminOK := doJSON(t, srv, http.MethodGet, "/v1/admin/overview", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
	})
	if rrAdminOK.Code != http.StatusOK {
		t.Fatalf("admin GET /v1/admin/overview expected 200, got %d (%s)", rrAdminOK.Code, rrAdminOK.Body.String())
	}
	if !strings.Contains(rrAdminOK.Body.String(), "ProjectHorizon") || !strings.Contains(rrAdminOK.Body.String(), "sec-exec-ma-brief") {
		t.Fatalf("expected admin overview to include full corpus & graph: %s", rrAdminOK.Body.String())
	}
	rrKBAdmin := doJSON(t, srv, http.MethodGet, "/v1/kbs/default/documents", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
	})
	if rrKBAdmin.Code != http.StatusOK || !strings.Contains(rrKBAdmin.Body.String(), "sec-exec-ma-brief") {
		t.Fatalf("expected admin KB documents to include confidential docs, code=%d body=%s", rrKBAdmin.Code, rrKBAdmin.Body.String())
	}
}

func TestPhase4BAuthDefaultsFailClosedSecretAndCORS(t *testing.T) {
	// 1. Defaults: ENABLE_DEV_AUTH_TOKEN and ENABLE_DEV_SAMPLES default to false
	t.Setenv("AUTH_MODE", "")
	t.Setenv("ENABLE_DEV_AUTH_TOKEN", "")
	t.Setenv("ENABLE_DEV_SAMPLES", "")
	cfg, err := LoadAuthConfigFromEnv()
	if err != nil {
		t.Fatalf("unexpected error for default dev-header mode: %v", err)
	}
	if cfg.EnableDevAuthToken || cfg.EnableDevSamples {
		t.Fatalf("expected dev helpers disabled by default, got %+v", cfg)
	}

	// 2. Weak secret (<32 bytes) rejected when AUTH_MODE=jwt and ENABLE_DEV_AUTH_TOKEN=false
	t.Setenv("AUTH_MODE", "jwt")
	t.Setenv("ENABLE_DEV_AUTH_TOKEN", "false")
	t.Setenv("JWT_SECRET", "too-short-secret")
	if _, err := LoadAuthConfigFromEnv(); err == nil {
		t.Fatalf("expected short JWT_SECRET to fail closed")
	}

	// 3. Default insecure placeholder rejected
	t.Setenv("JWT_SECRET", InsecureDefaultJWTSecret)
	if _, err := LoadAuthConfigFromEnv(); err == nil {
		t.Fatalf("expected legacy default placeholder JWT_SECRET to fail closed")
	}

	// 4. TryNewServer returns error & NewServer panics (never silently falls back to dev-header)
	if _, err := TryNewServer(newMockEngine(), nil, nil); err == nil {
		t.Fatalf("expected TryNewServer to fail closed on placeholder JWT_SECRET")
	}
	panicked := false
	func() {
		defer func() {
			if recover() != nil {
				panicked = true
			}
		}()
		_ = NewServer(newMockEngine(), nil, nil)
	}()
	if !panicked {
		t.Fatalf("expected NewServer to fail closed (panic) instead of falling back to dev-header")
	}

	// 5. Strong 32+ byte secret succeeds & dev-token endpoint returns 403
	t.Setenv("JWT_SECRET", "strong-staging-jwt-secret-0123456789abcdef012345")
	t.Setenv("CORS_ALLOW_LOCALHOST", "false")
	t.Setenv("CORS_ALLOWED_ORIGINS", "https://knowai.staging.internal")
	srv, err := TryNewServer(newMockEngine(), nil, nil)
	if err != nil {
		t.Fatalf("expected valid strong secret config to succeed: %v", err)
	}
	rrDev := doJSON(t, srv, http.MethodPost, "/v1/auth/dev-token", map[string]string{"persona": "admin"}, nil)
	if rrDev.Code != http.StatusForbidden {
		t.Fatalf("expected 403 when dev-token is disabled by default, got %d", rrDev.Code)
	}

	// 6. CORS_ALLOW_LOCALHOST=false rejects localhost while trusting CORS_ALLOWED_ORIGINS
	rrLocal := doJSON(t, srv, http.MethodGet, "/livez", nil, map[string]string{"Origin": "http://localhost:5173"})
	if got := rrLocal.Header().Get("Access-Control-Allow-Origin"); got != "" {
		t.Fatalf("expected localhost CORS blocked when CORS_ALLOW_LOCALHOST=false, got %q", got)
	}
	rrStaging := doJSON(t, srv, http.MethodGet, "/livez", nil, map[string]string{"Origin": "https://knowai.staging.internal"})
	if got := rrStaging.Header().Get("Access-Control-Allow-Origin"); got != "https://knowai.staging.internal" {
		t.Fatalf("expected allowed staging origin, got %q", got)
	}
}

func TestPhase4BInternalAuthTokenHeaderForwarding(t *testing.T) {
	expectedTok := "internal-shared-secret-token-32bytes"
	var seenMu sync.Mutex
	seenTokens := []string{}
	seenPaths := []string{}

	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seenMu.Lock()
		seenTokens = append(seenTokens, r.Header.Get("X-Internal-Token"))
		seenPaths = append(seenPaths, r.URL.RequestURI())
		seenMu.Unlock()
		if r.URL.Path != "/healthz" && r.Header.Get("X-Internal-Token") != expectedTok {
			w.WriteHeader(http.StatusUnauthorized)
			_, _ = w.Write([]byte(`{"error":"unauthorized"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"documents":[],"corpus":{"documents":0},"graph":{"nodes":[],"edges":[]}}`))
	}))
	defer upstream.Close()

	client := NewHTTPEngineClient(upstream.URL, 2*time.Second)
	client.SetInternalToken(expectedTok)

	if _, err := client.ListDocuments(context.Background(), "acme-corp"); err != nil {
		t.Fatalf("ListDocuments failed: %v", err)
	}
	if _, err := client.OverviewScoped(context.Background(), "acme-corp", []string{"public", "support"}, false); err != nil {
		t.Fatalf("OverviewScoped failed: %v", err)
	}
	if _, err := client.ListKBDocumentsScoped(context.Background(), "acme-corp", "default", "", []string{"public", "support"}, false); err != nil {
		t.Fatalf("ListKBDocumentsScoped failed: %v", err)
	}

	seenMu.Lock()
	defer seenMu.Unlock()
	if len(seenTokens) != 3 {
		t.Fatalf("expected 3 upstream requests, got %d", len(seenTokens))
	}
	for i, tok := range seenTokens {
		if tok != expectedTok {
			t.Fatalf("request %d missing X-Internal-Token: got %q", i, tok)
		}
	}
	if !strings.Contains(seenPaths[1], "enforce_acl=true") || !strings.Contains(seenPaths[1], "is_admin=false") {
		t.Fatalf("expected overview ACL query params, got %q", seenPaths[1])
	}
	if !strings.Contains(seenPaths[2], "enforce_acl=true") || !strings.Contains(seenPaths[2], "acl_scopes=public%2Csupport") {
		t.Fatalf("expected KB documents ACL query params, got %q", seenPaths[2])
	}
}

func TestPhase4BLivezReadyzAndStructuredJSONAuditLog(t *testing.T) {
	now := time.Unix(1770000000, 0)
	secret := "phase4b-audit-log-jwt-secret-0123456789abcdef"
	authCfg := AuthConfig{
		Mode:      AuthModeJWT,
		JWTSecret: secret,
		JWTIssuer: "know-ai",
	}

	eng := newMockEngine()
	bus := &degradedBus{EventBus: syncengine.NewMemoryEventBus(2)}
	srv := NewServerWithAuth(eng, bus, syncengine.NewIndexState(), authCfg)
	srv.nowFn = func() time.Time { return now }

	var logBuf bytes.Buffer
	srv.SetLogger(slog.New(slog.NewJSONHandler(&logBuf, nil)))

	// 1. Healthy -> /livez 200, /readyz 200
	if rr := doJSON(t, srv, http.MethodGet, "/livez", nil, nil); rr.Code != http.StatusOK {
		t.Fatalf("expected /livez 200, got %d", rr.Code)
	}
	if rr := doJSON(t, srv, http.MethodGet, "/readyz", nil, nil); rr.Code != http.StatusOK {
		t.Fatalf("expected /readyz 200 when healthy, got %d (%s)", rr.Code, rr.Body.String())
	}

	// 2. Engine degraded -> /livez 200, /readyz 503
	eng.healthErr = errors.New("connection refused")
	if rr := doJSON(t, srv, http.MethodGet, "/livez", nil, nil); rr.Code != http.StatusOK {
		t.Fatalf("expected /livez 200 when engine degraded, got %d", rr.Code)
	}
	if rr := doJSON(t, srv, http.MethodGet, "/readyz", nil, nil); rr.Code != http.StatusServiceUnavailable {
		t.Fatalf("expected /readyz 503 when engine degraded, got %d (%s)", rr.Code, rr.Body.String())
	}
	eng.healthErr = nil

	// 3. Event bus degraded -> /readyz 503
	bus.healthErr = errors.New("kafka broker unreachable")
	if rr := doJSON(t, srv, http.MethodGet, "/readyz", nil, nil); rr.Code != http.StatusServiceUnavailable {
		t.Fatalf("expected /readyz 503 when event bus degraded, got %d (%s)", rr.Code, rr.Body.String())
	}
	bus.healthErr = nil

	// 4. Structured JSON audit log records request metadata without leaking JWT/Authorization
	logBuf.Reset()
	adminTok, _, err := MintDemoPersonaToken("admin", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint admin token: %v", err)
	}
	rr := doJSON(t, srv, http.MethodGet, "/v1/metrics", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
		"X-Request-ID":  "req-phase4b-001",
	})
	if rr.Code != http.StatusOK {
		t.Fatalf("expected /v1/metrics 200, got %d", rr.Code)
	}
	if rr.Header().Get("X-Request-ID") != "req-phase4b-001" {
		t.Fatalf("expected echoed X-Request-ID header, got %q", rr.Header().Get("X-Request-ID"))
	}

	rawLog := logBuf.String()
	if strings.Contains(rawLog, adminTok) || strings.Contains(rawLog, secret) || strings.Contains(rawLog, "Bearer") {
		t.Fatalf("audit log leaked sensitive token material: %s", rawLog)
	}
	var entry map[string]any
	if err := json.Unmarshal([]byte(strings.TrimSpace(rawLog)), &entry); err != nil {
		t.Fatalf("audit log is not valid JSON (%v): %s", err, rawLog)
	}
	if entry["request_id"] != "req-phase4b-001" || entry["method"] != "GET" || entry["path"] != "/v1/metrics" || entry["status"] != float64(200) {
		t.Fatalf("unexpected audit log core fields: %v", entry)
	}
	if entry["tenant_id"] != "acme-corp" || entry["sub"] != "admin@acme-corp" {
		t.Fatalf("expected tenant_id and sub in audit log: %v", entry)
	}
	if _, ok := entry["latency_ms"].(float64); !ok {
		t.Fatalf("expected numeric latency_ms in audit log: %v", entry)
	}
}
