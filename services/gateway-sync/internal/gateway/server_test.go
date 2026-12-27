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
	mu          sync.Mutex
	docs        map[string]model.DocumentEnvelope
	queryDelay  time.Duration
	failQuery   error
	failUpsert  error
	healthErr   error
	queryCalls  int
	upsertCalls int
	deleteCalls int
}

func newMockEngine() *mockEngineClient {
	return &mockEngineClient{docs: make(map[string]model.DocumentEnvelope)}
}

func (m *mockEngineClient) Healthz(ctx context.Context) error {
	return m.healthErr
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
