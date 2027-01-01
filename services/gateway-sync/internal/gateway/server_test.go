package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

type mockEngineClient struct {
	mu            sync.Mutex
	docs          map[string]model.DocumentEnvelope
	ontology      map[string][]map[string]any
	queryDelay    time.Duration
	failQuery     error
	failUpsert    error
	failOntology  error
	healthErr     error
	queryCalls    int
	upsertCalls   int
	deleteCalls   int
	ontologyCalls int
}

func newMockEngine() *mockEngineClient {
	return &mockEngineClient{
		docs:     make(map[string]model.DocumentEnvelope),
		ontology: make(map[string][]map[string]any),
	}
}

func (m *mockEngineClient) Healthz(ctx context.Context) error {
	return m.healthErr
}

func (m *mockEngineClient) HealthDetails(ctx context.Context) (map[string]any, error) {
	if m.healthErr != nil {
		return nil, m.healthErr
	}
	return map[string]any{
		"status": "ok",
		"backends": map[string]any{
			"vector_store": map[string]any{"backend": "memory", "status": "ok"},
			"graph_store":  map[string]any{"backend": "memory", "status": "ok"},
			"reranker":     map[string]any{"backend": "deterministic", "model": "deterministic-cross-feature-v1", "status": "ok"},
		},
	}, nil
}

func (m *mockEngineClient) Overview(ctx context.Context, tenantID string) (map[string]any, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return map[string]any{
		"backends": map[string]any{
			"vector_store": "memory",
			"graph_store":  "memory",
		},
		"corpus": map[string]any{
			"documents": len(m.docs),
			"tenant_id": tenantID,
		},
	}, nil
}

func (m *mockEngineClient) Ablations(ctx context.Context) (map[string]any, error) {
	return map[string]any{
		"ablation_version": "v2",
		"splits":           map[string]any{"dev_regression": map[string]any{}, "blind_holdout": map[string]any{}},
	}, nil
}

func (m *mockEngineClient) CorpusSamples(ctx context.Context) (map[string]any, error) {
	return map[string]any{
		"tenant_id": "acme",
		"documents": []map[string]any{{"doc_id": "sample-1"}},
	}, nil
}

func (m *mockEngineClient) RegisterOntology(ctx context.Context, tenantID string, terms []map[string]any) (map[string]any, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.failOntology != nil {
		return nil, m.failOntology
	}
	m.ontologyCalls++
	m.ontology[tenantID] = terms
	return map[string]any{
		"status":    "registered",
		"tenant_id": tenantID,
		"count":     len(terms),
	}, nil
}

func (m *mockEngineClient) CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.failUpsert != nil {
		return m.failUpsert
	}
	m.upsertCalls++
	m.docs[env.TenantID+"|"+env.DocID] = env
	return nil
}

func (m *mockEngineClient) DeleteDocument(ctx context.Context, tenantID, docID string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.deleteCalls++
	delete(m.docs, tenantID+"|"+docID)
	return nil
}

func (m *mockEngineClient) Query(ctx context.Context, req model.QueryRequest) (model.QueryResponse, error) {
	m.mu.Lock()
	delay := m.queryDelay
	fail := m.failQuery
	m.queryCalls++
	m.mu.Unlock()

	if delay > 0 {
		select {
		case <-time.After(delay):
		case <-ctx.Done():
			return model.QueryResponse{}, ErrUpstreamTimeout
		}
	}
	if fail != nil {
		return model.QueryResponse{}, fail
	}
	return model.QueryResponse{
		Query:      req.Query,
		Answer:     "Grounded answer [doc-1@v1.0 §Overview]",
		Abstained:  false,
		Confidence: 0.91,
		Citations: []model.Citation{{
			Tag:             "[doc-1@v1.0 §Overview]",
			DocID:           "doc-1",
			Version:         "v1.0",
			SectionPath:     "Overview",
			ChunkID:         "doc-1::000",
			Score:           0.91,
			LifecycleStatus: "active",
		}},
		LatencyMs: model.LatencyBreakdown{BM25Ms: 0.5, VectorMs: 0.8, EngineTotal: 1.5},
	}, nil
}

func doJSON(t *testing.T, handler http.Handler, method, path string, body any, headers map[string]string) *httptest.ResponseRecorder {
	t.Helper()
	var buf bytes.Buffer
	if body != nil {
		if err := json.NewEncoder(&buf).Encode(body); err != nil {
			t.Fatalf("encode body: %v", err)
		}
	}
	req := httptest.NewRequest(method, path, &buf)
	req.Header.Set("Content-Type", "application/json")
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	rr := httptest.NewRecorder()
	handler.ServeHTTP(rr, req)
	return rr
}

func TestGatewayEndpointsACLReconcileAndMetrics(t *testing.T) {
	t.Setenv("ENABLE_DEV_SAMPLES", "true")
	eng := newMockEngine()
	bus := syncengine.NewMemoryEventBus(2)
	srv := NewServer(eng, bus, syncengine.NewIndexState())

	// 1. Healthz
	rr := doJSON(t, srv, http.MethodGet, "/healthz", nil, nil)
	if rr.Code != http.StatusOK {
		t.Fatalf("healthz expected 200, got %d", rr.Code)
	}

	// 2. Ingest single document + idempotent repeat
	doc := model.DocumentEnvelope{
		DocID:       "doc-1",
		DocFamily:   "doc-1",
		Source:      "wiki",
		TenantID:    "acme",
		ACLScopes:   []string{"engineering"},
		Version:     "v1.0",
		EffectiveAt: "2026-01-01T00:00:00Z",
		RawContent:  "# Overview\nOrderGateway handles payments.",
	}
	rr1 := doJSON(t, srv, http.MethodPost, "/v1/ingest", doc, nil)
	if rr1.Code != http.StatusOK {
		t.Fatalf("ingest 1 failed: %d %s", rr1.Code, rr1.Body.String())
	}
	rr2 := doJSON(t, srv, http.MethodPost, "/v1/ingest", doc, nil)
	if rr2.Code != http.StatusOK {
		t.Fatalf("ingest 2 failed: %d", rr2.Code)
	}
	var resp2 map[string]any
	_ = json.Unmarshal(rr2.Body.Bytes(), &resp2)
	if resp2["dedup_skipped"].(float64) != 1 {
		t.Fatalf("expected dedup_skipped=1 on repeat ingest, got %v", resp2)
	}

	// 3. Reconcile twice: first pass unchanged=1, second pass writes=0
	recReq := model.ReconcileRequest{TenantID: "acme", Documents: []model.DocumentEnvelope{doc}}
	rrRec := doJSON(t, srv, http.MethodPost, "/v1/sync/reconcile", recReq, nil)
	if rrRec.Code != http.StatusOK {
		t.Fatalf("reconcile failed: %d %s", rrRec.Code, rrRec.Body.String())
	}
	var recRep model.ReconcileReport
	_ = json.Unmarshal(rrRec.Body.Bytes(), &recRep)
	if recRep.WritesApplied != 0 || recRep.UnchangedCount != 1 {
		t.Fatalf("expected 0 writes and 1 unchanged, got %+v", recRep)
	}

	// 4. Query validation & cross-tenant header check (403)
	rr403 := doJSON(t, srv, http.MethodPost, "/v1/query", model.QueryRequest{
		Query:     "payments",
		TenantID:  "acme",
		ACLScopes: []string{"engineering"},
	}, map[string]string{"X-Tenant-ID": "evil-tenant"})
	if rr403.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on cross-tenant mismatch, got %d", rr403.Code)
	}

	// Missing ACL scopes -> 400
	rr400 := doJSON(t, srv, http.MethodPost, "/v1/query", model.QueryRequest{
		Query:    "payments",
		TenantID: "acme",
	}, nil)
	if rr400.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 on missing acl_scopes, got %d", rr400.Code)
	}

	// Valid query -> 200
	rrOK := doJSON(t, srv, http.MethodPost, "/v1/query", model.QueryRequest{
		Query:     "payments",
		TenantID:  "acme",
		ACLScopes: []string{"engineering"},
	}, map[string]string{"X-Tenant-ID": "acme"})
	if rrOK.Code != http.StatusOK {
		t.Fatalf("expected 200 on valid query, got %d %s", rrOK.Code, rrOK.Body.String())
	}

	// 5. DELETE via /v1/ingest
	rrDel := doJSON(t, srv, http.MethodPost, "/v1/ingest", map[string]any{
		"op":        "DELETE",
		"tenant_id": "acme",
		"doc_id":    "doc-1",
	}, nil)
	if rrDel.Code != http.StatusOK || eng.deleteCalls != 1 {
		t.Fatalf("expected delete success, code=%d deleteCalls=%d", rrDel.Code, eng.deleteCalls)
	}

	// 6. Metrics endpoint reports counters & latencies
	rrMet := doJSON(t, srv, http.MethodGet, "/v1/metrics", nil, nil)
	if rrMet.Code != http.StatusOK {
		t.Fatalf("metrics failed: %d", rrMet.Code)
	}
	var snap model.MetricsSnapshot
	_ = json.Unmarshal(rrMet.Body.Bytes(), &snap)
	if snap.TotalQueries != 3 || snap.ErrorQueries != 2 || snap.SyncEventsApplied != 2 {
		t.Fatalf("unexpected metrics snapshot: %+v", snap)
	}
	if snap.EventBusBackend != "memory" {
		t.Fatalf("expected event_bus_backend=memory, got %q", snap.EventBusBackend)
	}

	// 7. Read-only overview proxy endpoints (/v1/admin/overview & /v1/corpus/overview)
	for _, ep := range []string{"/v1/admin/overview?tenant_id=acme", "/v1/corpus/overview?tenant_id=acme"} {
		rrOv := doJSON(t, srv, http.MethodGet, ep, nil, map[string]string{"X-Tenant-ID": "acme"})
		if rrOv.Code != http.StatusOK {
			t.Fatalf("%s failed: %d %s", ep, rrOv.Code, rrOv.Body.String())
		}
		var ov map[string]any
		_ = json.Unmarshal(rrOv.Body.Bytes(), &ov)
		if ov["event_bus_backend"] != "memory" {
			t.Fatalf("expected event_bus_backend in %s, got %v", ep, ov)
		}
	}
	rrOv403 := doJSON(t, srv, http.MethodGet, "/v1/admin/overview?tenant_id=acme", nil, map[string]string{"X-Tenant-ID": "other"})
	if rrOv403.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on cross-tenant overview, got %d", rrOv403.Code)
	}

	// 8. Ablations, corpus samples, per-query toggles, and localhost CORS headers
	rrAbl := doJSON(t, srv, http.MethodGet, "/v1/eval/ablations", nil, map[string]string{"Origin": "http://localhost:5173"})
	if rrAbl.Code != http.StatusOK {
		t.Fatalf("ablations failed: %d %s", rrAbl.Code, rrAbl.Body.String())
	}
	if rrAbl.Header().Get("Access-Control-Allow-Origin") != "http://localhost:5173" {
		t.Fatalf("expected localhost CORS header, got %q", rrAbl.Header().Get("Access-Control-Allow-Origin"))
	}

	// Non-localhost Origin must not receive CORS allow header
	rrEvilOrigin := doJSON(t, srv, http.MethodGet, "/v1/corpus/samples", nil, map[string]string{"Origin": "https://evil.example"})
	if rrEvilOrigin.Code != http.StatusOK {
		t.Fatalf("corpus samples failed: %d", rrEvilOrigin.Code)
	}
	if rrEvilOrigin.Header().Get("Access-Control-Allow-Origin") != "" {
		t.Fatalf("expected no CORS header for non-localhost origin, got %q", rrEvilOrigin.Header().Get("Access-Control-Allow-Origin"))
	}

	// OPTIONS preflight on localhost
	rrOpt := doJSON(t, srv, http.MethodOptions, "/v1/query", nil, map[string]string{"Origin": "http://127.0.0.1:5173"})
	if rrOpt.Code != http.StatusNoContent {
		t.Fatalf("expected 204 for OPTIONS preflight, got %d", rrOpt.Code)
	}

	// Per-query retrieval toggles accepted cleanly
	fVal := false
	tVal := true
	rrToggle := doJSON(t, srv, http.MethodPost, "/v1/query", model.QueryRequest{
		Query:        "payments",
		TenantID:     "acme",
		ACLScopes:    []string{"engineering"},
		EnableBM25:   &tVal,
		EnableVector: &tVal,
		EnableGraph:  &fVal,
		EnableRerank: &fVal,
	}, nil)
	if rrToggle.Code != http.StatusOK {
		t.Fatalf("query with toggles failed: %d %s", rrToggle.Code, rrToggle.Body.String())
	}
}

func TestGatewayErrorAndTimeoutHandling(t *testing.T) {
	// Real HTTP timeout against a deliberately slow downstream server
	slowUpstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(150 * time.Millisecond)
		w.WriteHeader(http.StatusOK)
	}))
	defer slowUpstream.Close()

	client := NewHTTPEngineClient(slowUpstream.URL, 40*time.Millisecond)
	srv := NewServer(client, syncengine.NewMemoryEventBus(1), syncengine.NewIndexState())

	rr := doJSON(t, srv, http.MethodPost, "/v1/query", model.QueryRequest{
		Query:     "timeout test",
		TenantID:  "acme",
		ACLScopes: []string{"engineering"},
	}, nil)
	if rr.Code != http.StatusGatewayTimeout {
		t.Fatalf("expected 504 Gateway Timeout on slow upstream, got %d (%s)", rr.Code, rr.Body.String())
	}

	// Non-timeout upstream error -> 502 Bad Gateway
	eng := newMockEngine()
	eng.failQuery = errors.New("upstream 500")
	srv2 := NewServer(eng, syncengine.NewMemoryEventBus(1), syncengine.NewIndexState())
	rr502 := doJSON(t, srv2, http.MethodPost, "/v1/query", model.QueryRequest{
		Query:     "error test",
		TenantID:  "acme",
		ACLScopes: []string{"engineering"},
	}, nil)
	if rr502.Code != http.StatusBadGateway {
		t.Fatalf("expected 502 Bad Gateway on upstream error, got %d", rr502.Code)
	}
}

func TestGatewayConcurrentQueriesRace(t *testing.T) {
	eng := newMockEngine()
	srv := NewServer(eng, syncengine.NewMemoryEventBus(2), syncengine.NewIndexState())

	var wg sync.WaitGroup
	for i := 0; i < 20; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			rr := doJSON(t, srv, http.MethodPost, "/v1/query", model.QueryRequest{
				Query:     "concurrent query",
				TenantID:  "acme",
				ACLScopes: []string{"engineering"},
			}, nil)
			if rr.Code != http.StatusOK {
				t.Errorf("concurrent query failed: %d", rr.Code)
			}
		}()
	}
	wg.Wait()

	rrMet := doJSON(t, srv, http.MethodGet, "/v1/metrics", nil, nil)
	var snap model.MetricsSnapshot
	_ = json.Unmarshal(rrMet.Body.Bytes(), &snap)
	if snap.TotalQueries != 20 {
		t.Fatalf("expected 20 queries recorded, got %d", snap.TotalQueries)
	}
}

func TestGatewayOntologyEndpointAndCORSAllowedOrigins(t *testing.T) {
	t.Setenv("CORS_ALLOWED_ORIGINS", "https://knowai.prod.internal, https://console.acme.local/")
	eng := newMockEngine()
	srv := NewServer(eng, syncengine.NewMemoryEventBus(2), syncengine.NewIndexState())

	// 1. Configured non-localhost origin receives Access-Control-Allow-Origin
	rrAllowed := doJSON(t, srv, http.MethodGet, "/healthz", nil, map[string]string{
		"Origin": "https://knowai.prod.internal",
	})
	if rrAllowed.Code != http.StatusOK {
		t.Fatalf("expected 200 for /healthz, got %d", rrAllowed.Code)
	}
	if got := rrAllowed.Header().Get("Access-Control-Allow-Origin"); got != "https://knowai.prod.internal" {
		t.Fatalf("expected configured CORS origin, got %q", got)
	}

	// Trailing-slash configured origin matches cleanly too
	rrAllowed2 := doJSON(t, srv, http.MethodOptions, "/v1/ontology", nil, map[string]string{
		"Origin": "https://console.acme.local",
	})
	if rrAllowed2.Code != http.StatusNoContent {
		t.Fatalf("expected 204 for OPTIONS, got %d", rrAllowed2.Code)
	}
	if got := rrAllowed2.Header().Get("Access-Control-Allow-Origin"); got != "https://console.acme.local" {
		t.Fatalf("expected second configured CORS origin, got %q", got)
	}

	// Unconfigured foreign origin must NOT receive Access-Control-Allow-Origin
	rrDenied := doJSON(t, srv, http.MethodGet, "/healthz", nil, map[string]string{
		"Origin": "https://untrusted.example.com",
	})
	if got := rrDenied.Header().Get("Access-Control-Allow-Origin"); got != "" {
		t.Fatalf("expected empty CORS header for unconfigured origin, got %q", got)
	}

	// 2. POST /v1/ontology valid request proxies to engine
	terms := []map[string]any{
		{"entity_id": "OrderGateway", "name": "OrderGateway", "aliases": []string{"订单网关"}},
	}
	rrOnt := doJSON(t, srv, http.MethodPost, "/v1/ontology", map[string]any{
		"tenant_id": "acme",
		"terms":     terms,
	}, map[string]string{"X-Tenant-ID": "acme"})
	if rrOnt.Code != http.StatusOK {
		t.Fatalf("expected 200 for POST /v1/ontology, got %d (%s)", rrOnt.Code, rrOnt.Body.String())
	}
	var ontResp map[string]any
	_ = json.Unmarshal(rrOnt.Body.Bytes(), &ontResp)
	if ontResp["status"] != "registered" || ontResp["count"].(float64) != 1 || eng.ontologyCalls != 1 {
		t.Fatalf("unexpected ontology response: %v (calls=%d)", ontResp, eng.ontologyCalls)
	}

	// 3. Cross-tenant X-Tenant-ID mismatch -> 403
	rrOnt403 := doJSON(t, srv, http.MethodPost, "/v1/ontology", map[string]any{
		"tenant_id": "acme",
		"terms":     terms,
	}, map[string]string{"X-Tenant-ID": "other-tenant"})
	if rrOnt403.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for cross-tenant ontology registration, got %d", rrOnt403.Code)
	}

	// 4. Missing tenant_id or empty terms -> 400
	rrOntNoTenant := doJSON(t, srv, http.MethodPost, "/v1/ontology", map[string]any{
		"terms": terms,
	}, nil)
	if rrOntNoTenant.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for missing tenant_id, got %d", rrOntNoTenant.Code)
	}
	rrOntNoTerms := doJSON(t, srv, http.MethodPost, "/v1/ontology", map[string]any{
		"tenant_id": "acme",
		"terms":     []map[string]any{},
	}, map[string]string{"X-Tenant-ID": "acme"})
	if rrOntNoTerms.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for empty terms, got %d", rrOntNoTerms.Code)
	}
}
