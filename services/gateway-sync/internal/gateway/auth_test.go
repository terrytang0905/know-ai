package gateway

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

type captureQueryEngine struct {
	*mockEngineClient
	lastQueryMu sync.Mutex
	lastQuery   model.QueryRequest
}

func newCaptureQueryEngine() *captureQueryEngine {
	return &captureQueryEngine{mockEngineClient: newMockEngine()}
}

func (c *captureQueryEngine) Query(ctx context.Context, req model.QueryRequest) (model.QueryResponse, error) {
	c.lastQueryMu.Lock()
	c.lastQuery = req
	c.lastQueryMu.Unlock()

	// Simulate strict Project Horizon ACL check at the engine boundary as well
	if strings.Contains(strings.ToLower(req.Query), "horizon") {
		authorized := false
		for _, s := range req.ACLScopes {
			if s == "exec-confidential" || s == "legal-restricted" {
				authorized = true
				break
			}
		}
		if !authorized {
			reason := "no_authorized_evidence"
			return model.QueryResponse{
				Query:            req.Query,
				Answer:           "Abstained: insufficient authorized evidence.",
				Abstained:        true,
				AbstentionReason: &reason,
				Confidence:       0.0,
				Citations:        []model.Citation{},
				RetrievedChunks:  []map[string]any{},
			}, nil
		}
		return model.QueryResponse{
			Query:      req.Query,
			Answer:     "Project Horizon acquisition price is $145M [sec-exec-ma-brief@v1.0 §Summary]",
			Abstained:  false,
			Confidence: 0.95,
			Citations: []model.Citation{{
				Tag:             "[sec-exec-ma-brief@v1.0 §Summary]",
				DocID:           "sec-exec-ma-brief",
				Version:         "v1.0",
				SectionPath:     "Summary",
				ChunkID:         "sec-exec-ma-brief::000",
				Score:           0.95,
				LifecycleStatus: "active",
			}},
		}, nil
	}
	return c.mockEngineClient.Query(ctx, req)
}

func (c *captureQueryEngine) LastQuery() model.QueryRequest {
	c.lastQueryMu.Lock()
	defer c.lastQueryMu.Unlock()
	return c.lastQuery
}

func TestHS256SignAndVerifyEdgeCases(t *testing.T) {
	now := time.Unix(1770000000, 0)
	secret := "test-jwt-secret-wave2a"
	claims := JWTClaims{
		Sub:       "user-1",
		Iss:       "know-ai",
		Iat:       now.Unix(),
		Nbf:       now.Unix(),
		Exp:       now.Add(10 * time.Minute).Unix(),
		TenantID:  "acme-corp",
		ACLScopes: []string{"engineering", "*", "public", "engineering"},
		Roles:     []string{"Admin", "reader"},
	}

	tok, err := SignHS256Token(claims, secret)
	if err != nil {
		t.Fatalf("sign token: %v", err)
	}
	verified, err := VerifyHS256Token(tok, secret, "know-ai", now)
	if err != nil {
		t.Fatalf("verify valid token: %v", err)
	}
	if verified.TenantID != "acme-corp" {
		t.Fatalf("expected tenant acme-corp, got %q", verified.TenantID)
	}
	// Wildcard "*" must be stripped from verified ACL scopes
	wantScopes := []string{"engineering", "public"}
	if !reflect.DeepEqual(verified.ACLScopes, wantScopes) {
		t.Fatalf("expected sanitized scopes %v, got %v", wantScopes, verified.ACLScopes)
	}
	if !verified.HasAnyRole("admin") {
		t.Fatalf("expected admin role match (case-insensitive)")
	}

	// Tampered signature rejected
	parts := strings.Split(tok, ".")
	tampered := parts[0] + "." + parts[1] + ".AAAAAAAAAAAAAAAAAAAAAA"
	if _, err := VerifyHS256Token(tampered, secret, "know-ai", now); err == nil {
		t.Fatalf("expected tampered signature to fail")
	}

	// Alg=none rejected
	noneHdr := base64.RawURLEncoding.EncodeToString([]byte(`{"alg":"none","typ":"JWT"}`))
	if _, err := VerifyHS256Token(noneHdr+"."+parts[1]+"."+parts[2], secret, "know-ai", now); err == nil {
		t.Fatalf("expected alg=none to fail")
	}

	// Expired token rejected
	if _, err := VerifyHS256Token(tok, secret, "know-ai", now.Add(11*time.Minute)); err == nil {
		t.Fatalf("expected expired token to fail")
	}

	// Future nbf rejected
	futureClaims := claims
	futureClaims.Nbf = now.Add(5 * time.Minute).Unix()
	futureTok, _ := SignHS256Token(futureClaims, secret)
	if _, err := VerifyHS256Token(futureTok, secret, "know-ai", now); err == nil {
		t.Fatalf("expected future nbf token to fail")
	}

	// Wrong issuer rejected
	if _, err := VerifyHS256Token(tok, secret, "other-issuer", now); err == nil {
		t.Fatalf("expected wrong issuer to fail")
	}
}

func TestGatewayJWTAuthRBACAndACLHardening(t *testing.T) {
	now := time.Unix(1770000000, 0)
	secret := "wave2a-unit-test-secret"
	authCfg := AuthConfig{
		Mode:               AuthModeJWT,
		JWTSecret:          secret,
		JWTIssuer:          "know-ai",
		EnableDevAuthToken: true,
		EnableDevSamples:   true,
	}
	eng := newCaptureQueryEngine()
	state := syncengine.NewIndexState()
	state.Seed([]model.IndexedDocumentSummary{{
		DocID:       "doc-seeded",
		TenantID:    "acme-corp",
		ContentHash: "abc123",
		Version:     "v1.0",
	}})
	srv := NewServerWithAuth(eng, syncengine.NewMemoryEventBus(2), state, authCfg)
	srv.nowFn = func() time.Time { return now }

	// 1. /healthz accessible without token & exposes auth_mode, dev_auth_enabled, hydrated_index_docs
	rrHealth := doJSON(t, srv, http.MethodGet, "/healthz", nil, nil)
	if rrHealth.Code != http.StatusOK {
		t.Fatalf("healthz expected 200, got %d", rrHealth.Code)
	}
	var health map[string]any
	_ = json.Unmarshal(rrHealth.Body.Bytes(), &health)
	if health["auth_mode"] != "jwt" || health["dev_auth_enabled"] != true || health["hydrated_index_docs"].(float64) != 1 {
		t.Fatalf("unexpected healthz payload: %v", health)
	}

	// 2. Mint demo tokens via /v1/auth/dev-token
	mint := func(persona string) string {
		rr := doJSON(t, srv, http.MethodPost, "/v1/auth/dev-token", map[string]string{"persona": persona}, nil)
		if rr.Code != http.StatusOK {
			t.Fatalf("mint %s failed: %d %s", persona, rr.Code, rr.Body.String())
		}
		var out map[string]any
		_ = json.Unmarshal(rr.Body.Bytes(), &out)
		return out["token"].(string)
	}
	adminTok := mint("admin")
	engTok := mint("engineering")
	execTok := mint("executive")
	otherTenantTok := mint("other-tenant")

	// 3. Missing Bearer token -> 401 across protected /v1/* endpoints
	for _, tc := range []struct {
		method string
		path   string
		body   any
	}{
		{http.MethodPost, "/v1/query", model.QueryRequest{Query: "hello", TenantID: "acme-corp", ACLScopes: []string{"engineering"}}},
		{http.MethodPost, "/v1/ingest", map[string]any{"op": "DELETE", "tenant_id": "acme-corp", "doc_id": "x"}},
		{http.MethodPost, "/v1/sync/reconcile", model.ReconcileRequest{TenantID: "acme-corp"}},
		{http.MethodPost, "/v1/ontology", map[string]any{"tenant_id": "acme-corp", "terms": []map[string]any{{"name": "X"}}}},
		{http.MethodGet, "/v1/corpus/samples", nil},
		{http.MethodGet, "/v1/corpus/overview", nil},
		{http.MethodGet, "/v1/metrics", nil},
		{http.MethodGet, "/v1/eval/ablations", nil},
	} {
		rr := doJSON(t, srv, tc.method, tc.path, tc.body, nil)
		if rr.Code != http.StatusUnauthorized {
			t.Fatalf("%s %s without token expected 401, got %d", tc.method, tc.path, rr.Code)
		}
	}

	// 4. Tampered, expired, and wrong-issuer tokens -> 401
	rrTampered := doJSON(t, srv, http.MethodPost, "/v1/query",
		model.QueryRequest{Query: "hello"},
		map[string]string{"Authorization": "Bearer " + engTok + "tampered"})
	if rrTampered.Code != http.StatusUnauthorized {
		t.Fatalf("tampered token expected 401, got %d", rrTampered.Code)
	}

	expiredTok, _ := SignHS256Token(JWTClaims{
		Sub: "exp", Iss: "know-ai", Exp: now.Add(-1 * time.Minute).Unix(),
		TenantID: "acme-corp", ACLScopes: []string{"engineering"}, Roles: []string{"reader"},
	}, secret)
	rrExpired := doJSON(t, srv, http.MethodPost, "/v1/query",
		model.QueryRequest{Query: "hello"},
		map[string]string{"Authorization": "Bearer " + expiredTok})
	if rrExpired.Code != http.StatusUnauthorized {
		t.Fatalf("expired token expected 401, got %d", rrExpired.Code)
	}

	wrongIssTok, _ := SignHS256Token(JWTClaims{
		Sub: "bad-iss", Iss: "evil-issuer", Exp: now.Add(10 * time.Minute).Unix(),
		TenantID: "acme-corp", ACLScopes: []string{"engineering"}, Roles: []string{"reader"},
	}, secret)
	rrWrongIss := doJSON(t, srv, http.MethodPost, "/v1/query",
		model.QueryRequest{Query: "hello"},
		map[string]string{"Authorization": "Bearer " + wrongIssTok})
	if rrWrongIss.Code != http.StatusUnauthorized {
		t.Fatalf("wrong issuer token expected 401, got %d", rrWrongIss.Code)
	}

	// 5. Cross-tenant header or body mismatch -> 403
	rrHeaderMismatch := doJSON(t, srv, http.MethodPost, "/v1/query",
		model.QueryRequest{Query: "hello", TenantID: "acme-corp"},
		map[string]string{"Authorization": "Bearer " + otherTenantTok, "X-Tenant-ID": "acme-corp"})
	if rrHeaderMismatch.Code != http.StatusForbidden {
		t.Fatalf("cross-tenant header mismatch expected 403, got %d", rrHeaderMismatch.Code)
	}
	rrBodyMismatch := doJSON(t, srv, http.MethodPost, "/v1/query",
		model.QueryRequest{Query: "hello", TenantID: "acme-corp"},
		map[string]string{"Authorization": "Bearer " + otherTenantTok})
	if rrBodyMismatch.Code != http.StatusForbidden {
		t.Fatalf("cross-tenant body mismatch expected 403, got %d", rrBodyMismatch.Code)
	}

	// 6. Forged body acl_scopes ["*"] / ["exec-confidential"] by engineering JWT is completely ignored!
	rrForged := doJSON(t, srv, http.MethodPost, "/v1/query",
		model.QueryRequest{
			Query:     "What is the acquisition price in Project Horizon?",
			TenantID:  "acme-corp",
			ACLScopes: []string{"*", "exec-confidential"},
		},
		map[string]string{"Authorization": "Bearer " + engTok})
	if rrForged.Code != http.StatusOK {
		t.Fatalf("forged scope query expected 200 abstained, got %d %s", rrForged.Code, rrForged.Body.String())
	}
	var forgedResp model.QueryResponse
	_ = json.Unmarshal(rrForged.Body.Bytes(), &forgedResp)
	if !forgedResp.Abstained || strings.Contains(forgedResp.Answer, "145M") {
		t.Fatalf("expected abstention with 0 leak on forged scopes, got %+v", forgedResp)
	}
	forwarded := eng.LastQuery()
	wantEngScopes := []string{"engineering", "public"}
	if !reflect.DeepEqual(forwarded.ACLScopes, wantEngScopes) {
		t.Fatalf("expected gateway to overwrite scopes with JWT %v, got %v", wantEngScopes, forwarded.ACLScopes)
	}

	// 7. Executive JWT succeeds on Project Horizon
	rrExec := doJSON(t, srv, http.MethodPost, "/v1/query",
		model.QueryRequest{Query: "What is the acquisition price in Project Horizon?"},
		map[string]string{"Authorization": "Bearer " + execTok})
	if rrExec.Code != http.StatusOK {
		t.Fatalf("executive query expected 200, got %d %s", rrExec.Code, rrExec.Body.String())
	}
	var execResp model.QueryResponse
	_ = json.Unmarshal(rrExec.Body.Bytes(), &execResp)
	if execResp.Abstained || !strings.Contains(execResp.Answer, "145M") {
		t.Fatalf("expected authorized executive answer, got %+v", execResp)
	}

	// 8. Non-admin (engineering) blocked from write/admin/samples endpoints -> 403
	sampleDoc := model.DocumentEnvelope{
		DocID: "d1", DocFamily: "d1", Source: "wiki", TenantID: "acme-corp",
		ACLScopes: []string{"engineering"}, Version: "v1.0", EffectiveAt: "2026-01-01T00:00:00Z", RawContent: "hello",
	}
	for _, tc := range []struct {
		method string
		path   string
		body   any
	}{
		{http.MethodPost, "/v1/ingest", sampleDoc},
		{http.MethodPost, "/v1/sync/reconcile", model.ReconcileRequest{TenantID: "acme-corp", Documents: []model.DocumentEnvelope{sampleDoc}}},
		{http.MethodPost, "/v1/ontology", map[string]any{"tenant_id": "acme-corp", "terms": []map[string]any{{"name": "X"}}}},
		{http.MethodGet, "/v1/corpus/samples", nil},
	} {
		rr := doJSON(t, srv, tc.method, tc.path, tc.body, map[string]string{"Authorization": "Bearer " + engTok})
		if rr.Code != http.StatusForbidden {
			t.Fatalf("non-admin %s %s expected 403, got %d (%s)", tc.method, tc.path, rr.Code, rr.Body.String())
		}
	}

	// 9. Admin succeeds on ingest, reconcile, ontology, samples
	if rr := doJSON(t, srv, http.MethodPost, "/v1/ingest", sampleDoc, map[string]string{"Authorization": "Bearer " + adminTok}); rr.Code != http.StatusOK {
		t.Fatalf("admin ingest expected 200, got %d %s", rr.Code, rr.Body.String())
	}
	if rr := doJSON(t, srv, http.MethodGet, "/v1/corpus/samples", nil, map[string]string{"Authorization": "Bearer " + adminTok}); rr.Code != http.StatusOK {
		t.Fatalf("admin samples expected 200, got %d %s", rr.Code, rr.Body.String())
	}

	// 10. Disabled dev endpoints return 403 even with admin token
	lockedCfg := authCfg
	lockedCfg.EnableDevAuthToken = false
	lockedCfg.EnableDevSamples = false
	srvLocked := NewServerWithAuth(eng, syncengine.NewMemoryEventBus(2), state, lockedCfg)
	srvLocked.nowFn = func() time.Time { return now }
	if rr := doJSON(t, srvLocked, http.MethodPost, "/v1/auth/dev-token", map[string]string{"persona": "admin"}, nil); rr.Code != http.StatusForbidden {
		t.Fatalf("disabled dev-token expected 403, got %d", rr.Code)
	}
	if rr := doJSON(t, srvLocked, http.MethodGet, "/v1/corpus/samples", nil, map[string]string{"Authorization": "Bearer " + adminTok}); rr.Code != http.StatusForbidden {
		t.Fatalf("disabled samples expected 403, got %d", rr.Code)
	}

	// 11. Concurrent JWT verification race test
	var wg sync.WaitGroup
	for i := 0; i < 16; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			rr := doJSON(t, srv, http.MethodPost, "/v1/query",
				model.QueryRequest{Query: "concurrent jwt query"},
				map[string]string{"Authorization": "Bearer " + engTok})
			if rr.Code != http.StatusOK {
				t.Errorf("concurrent jwt query failed: %d", rr.Code)
			}
		}()
	}
	wg.Wait()
}
