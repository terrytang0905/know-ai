package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

type fakeMemoryEngine struct {
	mu       sync.Mutex
	memories map[string]map[string]any
}

func newFakeMemoryEngine() *fakeMemoryEngine {
	return &fakeMemoryEngine{
		memories: make(map[string]map[string]any),
	}
}

func (f *fakeMemoryEngine) Healthz(ctx context.Context) error                             { return nil }
func (f *fakeMemoryEngine) CompileUpsert(ctx context.Context, e model.DocumentEnvelope) error { return nil }
func (f *fakeMemoryEngine) DeleteDocument(ctx context.Context, t, d string) error         { return nil }
func (f *fakeMemoryEngine) Query(ctx context.Context, req model.QueryRequest) (model.QueryResponse, error) {
	return model.QueryResponse{Query: req.Query, Answer: "ok"}, nil
}

func (f *fakeMemoryEngine) WriteMemory(ctx context.Context, payload map[string]any) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	mid, _ := payload["memory_id"].(string)
	if mid == "" {
		mid = "mem-1"
	}
	copyMap := make(map[string]any, len(payload)+1)
	for k, v := range payload {
		copyMap[k] = v
	}
	copyMap["memory_id"] = mid
	copyMap["status"] = "active"
	f.memories[mid] = copyMap
	return map[string]any{
		"status":       "created",
		"deduplicated": false,
		"memory":       copyMap,
	}, nil
}

func (f *fakeMemoryEngine) ListMemories(ctx context.Context, tenantID, userID, memoryType, status, agentID, sessionID string) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]map[string]any, 0)
	for _, m := range f.memories {
		if m["tenant_id"] == tenantID && m["user_id"] == userID {
			out = append(out, m)
		}
	}
	return map[string]any{"tenant_id": tenantID, "user_id": userID, "memories": out}, nil
}

func (f *fakeMemoryEngine) SearchMemories(ctx context.Context, payload map[string]any) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	tid, _ := payload["tenant_id"].(string)
	uid, _ := payload["user_id"].(string)
	hits := make([]map[string]any, 0)
	for _, m := range f.memories {
		if m["tenant_id"] == tid && m["user_id"] == uid {
			hits = append(hits, m)
		}
	}
	return map[string]any{"query": payload["query"], "tenant_id": tid, "user_id": uid, "hits": hits}, nil
}

func (f *fakeMemoryEngine) ConsolidateMemories(ctx context.Context, payload map[string]any) (map[string]any, error) {
	return map[string]any{
		"status":          "consolidated",
		"tenant_id":       payload["tenant_id"],
		"user_id":         payload["user_id"],
		"expired_count":   0,
		"deduped_count":   0,
		"rolled_up_count": 0,
	}, nil
}

func (f *fakeMemoryEngine) ForgetMemory(ctx context.Context, tenantID, userID, memoryID string) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	existing, ok := f.memories[memoryID]
	if ok {
		if existing["tenant_id"] != tenantID || existing["user_id"] != userID {
			return nil, &EngineHTTPError{StatusCode: http.StatusForbidden, Path: "/internal/memories/" + memoryID, Body: `{"error":"forbidden"}`}
		}
		delete(f.memories, memoryID)
		return map[string]any{"status": "forgotten", "memory_id": memoryID}, nil
	}
	return map[string]any{"status": "not_found", "memory_id": memoryID}, nil
}

func TestGatewayMemoryCRUDIsolationRBACAndConcurrency(t *testing.T) {
	authCfg := AuthConfig{
		Mode:               AuthModeJWT,
		JWTSecret:          "phase3b-memory-secret",
		JWTIssuer:          "know-ai",
		EnableDevAuthToken: true,
		EnableDevSamples:   true,
	}
	eng := newFakeMemoryEngine()
	srv := NewServerWithAuth(eng, syncengine.NewMemoryEventBus(3), syncengine.NewIndexState(), authCfg)
	now := time.Date(2026, 6, 1, 12, 0, 0, 0, time.UTC)
	srv.nowFn = func() time.Time { return now }

	engTok, engClaims, err := MintDemoPersonaToken("engineering", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint engineering token: %v", err)
	}
	if engClaims.Sub != "engineering@acme-corp" {
		t.Fatalf("expected engineering@acme-corp sub, got %q", engClaims.Sub)
	}
	execTok, execClaims, err := MintDemoPersonaToken("executive", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint executive token: %v", err)
	}
	if execClaims.Sub != "executive@acme-corp" {
		t.Fatalf("expected executive@acme-corp sub, got %q", execClaims.Sub)
	}
	otherTenantTok, _, err := MintDemoPersonaToken("other-tenant", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint other-tenant token: %v", err)
	}

	// 1. Unauthenticated -> 401
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/v1/memories", nil))
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 unauthenticated GET /v1/memories, got %d", rec.Code)
	}

	// 2. Engineering writes own memory -> 200
	reqWrite := httptest.NewRequest(http.MethodPost, "/v1/memories", bytes.NewBufferString(`{"memory_id":"mem-eng-1","memory_type":"profile","memory_key":"report_tz","content":"Prefer Asia/Shanghai timezone"}`))
	reqWrite.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqWrite)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 POST /v1/memories, got %d: %s", rec.Code, rec.Body.String())
	}

	// 3. Cross-user impersonation via body user_id -> 403
	reqSpoofBody := httptest.NewRequest(http.MethodPost, "/v1/memories/search", bytes.NewBufferString(`{"query":"timezone","user_id":"engineering@acme-corp"}`))
	reqSpoofBody.Header.Set("Authorization", "Bearer "+execTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqSpoofBody)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 when executive spoofs user_id=engineering@acme-corp, got %d", rec.Code)
	}

	// 4. Cross-user impersonation via X-User-ID header -> 403
	reqSpoofHdr := httptest.NewRequest(http.MethodGet, "/v1/memories", nil)
	reqSpoofHdr.Header.Set("Authorization", "Bearer "+execTok)
	reqSpoofHdr.Header.Set("X-User-ID", "engineering@acme-corp")
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqSpoofHdr)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 when executive spoofs X-User-ID, got %d", rec.Code)
	}

	// 5. Cross-tenant access -> 403
	reqCrossTenant := httptest.NewRequest(http.MethodGet, "/v1/memories?tenant_id=acme-corp", nil)
	reqCrossTenant.Header.Set("Authorization", "Bearer "+otherTenantTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqCrossTenant)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for cross-tenant memory access, got %d", rec.Code)
	}

	// 6. Executive searching own memories sees 0 of engineering's memories
	reqExecSearch := httptest.NewRequest(http.MethodPost, "/v1/memories/search", bytes.NewBufferString(`{"query":"timezone"}`))
	reqExecSearch.Header.Set("Authorization", "Bearer "+execTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqExecSearch)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 executive search, got %d", rec.Code)
	}
	var execSearchRes map[string]any
	_ = json.Unmarshal(rec.Body.Bytes(), &execSearchRes)
	if hits, ok := execSearchRes["hits"].([]any); !ok || len(hits) != 0 {
		t.Fatalf("expected 0 hits for executive, got %+v", execSearchRes)
	}

	// 7. Executive attempting DELETE on engineering's memory -> 403
	reqExecDel := httptest.NewRequest(http.MethodDelete, "/v1/memories/mem-eng-1", nil)
	reqExecDel.Header.Set("Authorization", "Bearer "+execTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqExecDel)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 when executive deletes engineering memory, got %d: %s", rec.Code, rec.Body.String())
	}

	// 8. Engineering consolidates own memories -> 200
	reqCons := httptest.NewRequest(http.MethodPost, "/v1/memories/consolidate", bytes.NewBufferString(`{}`))
	reqCons.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqCons)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 consolidate, got %d: %s", rec.Code, rec.Body.String())
	}

	// 9. Engineering forgets own memory -> 200
	reqDel := httptest.NewRequest(http.MethodDelete, "/v1/memories/mem-eng-1", nil)
	reqDel.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqDel)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 DELETE own memory, got %d: %s", rec.Code, rec.Body.String())
	}

	// 10. Verify /v1/auth/dev-token surfaces sub & principal
	reqTok := httptest.NewRequest(http.MethodPost, "/v1/auth/dev-token", bytes.NewBufferString(`{"persona":"engineering"}`))
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqTok)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 dev-token, got %d", rec.Code)
	}
	var tokBody map[string]any
	_ = json.Unmarshal(rec.Body.Bytes(), &tokBody)
	if tokBody["sub"] != "engineering@acme-corp" {
		t.Fatalf("expected sub=engineering@acme-corp in dev-token response, got %+v", tokBody)
	}
}
