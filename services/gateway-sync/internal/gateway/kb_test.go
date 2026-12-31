package gateway

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

type fakeKBEngine struct {
	mu           sync.Mutex
	kbs          map[string]map[string]any
	upserted     []model.DocumentEnvelope
	deleted      []string
	lastQueryReq model.QueryRequest
}

func newFakeKBEngine() *fakeKBEngine {
	return &fakeKBEngine{
		kbs: map[string]map[string]any{
			"acme-corp::default": {
				"kb_id":     "default",
				"tenant_id": "acme-corp",
				"name":      "Default Knowledge Base",
			},
		},
	}
}

func (f *fakeKBEngine) Healthz(ctx context.Context) error { return nil }

func (f *fakeKBEngine) CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.upserted = append(f.upserted, env)
	return nil
}

func (f *fakeKBEngine) DeleteDocument(ctx context.Context, tenantID, docID string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.deleted = append(f.deleted, tenantID+"::"+docID)
	return nil
}

func (f *fakeKBEngine) Query(ctx context.Context, req model.QueryRequest) (model.QueryResponse, error) {
	f.mu.Lock()
	f.lastQueryReq = req
	f.mu.Unlock()
	return model.QueryResponse{
		Query:     req.Query,
		Answer:    "ok",
		Abstained: false,
	}, nil
}

func (f *fakeKBEngine) UpsertKB(ctx context.Context, payload map[string]any) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	tid, _ := payload["tenant_id"].(string)
	kid, _ := payload["kb_id"].(string)
	if kid == "" {
		kid = "default"
	}
	entry := map[string]any{
		"kb_id":     kid,
		"tenant_id": tid,
		"name":      payload["name"],
	}
	f.kbs[tid+"::"+kid] = entry
	return entry, nil
}

func (f *fakeKBEngine) ListKBs(ctx context.Context, tenantID string) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	list := make([]map[string]any, 0)
	for _, kb := range f.kbs {
		if tenantID == "" || kb["tenant_id"] == tenantID {
			list = append(list, kb)
		}
	}
	return map[string]any{"knowledge_bases": list}, nil
}

func (f *fakeKBEngine) DeleteKB(ctx context.Context, tenantID, kbID string) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	delete(f.kbs, tenantID+"::"+kbID)
	deletedIDs := make([]any, 0)
	for _, doc := range f.upserted {
		if doc.TenantID == tenantID && doc.KBID == kbID {
			deletedIDs = append(deletedIDs, doc.DocID)
		}
	}
	return map[string]any{
		"status":          "deleted",
		"kb_id":           kbID,
		"tenant_id":       tenantID,
		"deleted_doc_ids": deletedIDs,
		"deleted_docs":    len(deletedIDs),
	}, nil
}

func (f *fakeKBEngine) ListKBDocuments(ctx context.Context, tenantID, kbID, status string) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	docs := make([]map[string]any, 0)
	for _, d := range f.upserted {
		if d.TenantID == tenantID && d.KBID == kbID {
			docs = append(docs, map[string]any{
				"doc_id":        d.DocID,
				"kb_id":         d.KBID,
				"source_format": d.SourceFormat,
				"version":       d.Version,
			})
		}
	}
	return map[string]any{"kb_id": kbID, "tenant_id": tenantID, "documents": docs, "status_filter": status}, nil
}

func TestGatewayKBCrudUploadDedupRBACAndQueryPassthrough(t *testing.T) {
	secret := "phase3a-jwt-secret"
	authCfg := AuthConfig{
		Mode:               AuthModeJWT,
		JWTSecret:          secret,
		JWTIssuer:          "know-ai",
		EnableDevAuthToken: true,
		EnableDevSamples:   true,
	}
	eng := newFakeKBEngine()
	bus := syncengine.NewMemoryEventBus(3)
	state := syncengine.NewIndexState()
	srv := NewServerWithAuth(eng, bus, state, authCfg)
	now := time.Date(2026, 6, 1, 12, 0, 0, 0, time.UTC)
	srv.nowFn = func() time.Time { return now }

	adminTok, _, err := MintDemoPersonaToken("admin", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint admin token: %v", err)
	}
	engTok, _, err := MintDemoPersonaToken("engineering", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint engineering token: %v", err)
	}
	otherTenantTok, _, err := MintDemoPersonaToken("other-tenant", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint other-tenant token: %v", err)
	}

	// 1. Unauthenticated request -> 401
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/v1/kbs", nil))
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 unauthenticated GET /v1/kbs, got %d", rec.Code)
	}

	// 2. Non-admin engineering user cannot create KB -> 403
	reqCreateForbidden := httptest.NewRequest(http.MethodPost, "/v1/kbs", bytes.NewBufferString(`{"kb_id":"finance-ops","name":"Finance"}`))
	reqCreateForbidden.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqCreateForbidden)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for non-admin POST /v1/kbs, got %d", rec.Code)
	}

	// 3. Cross-tenant header mismatch -> 403
	reqCross := httptest.NewRequest(http.MethodGet, "/v1/kbs?tenant_id=acme-corp", nil)
	reqCross.Header.Set("Authorization", "Bearer "+otherTenantTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqCross)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for cross-tenant GET /v1/kbs, got %d", rec.Code)
	}

	// 4. Admin creates finance-ops KB
	reqCreate := httptest.NewRequest(http.MethodPost, "/v1/kbs", bytes.NewBufferString(`{"kb_id":"finance-ops","name":"Finance Operations","default_acl_scopes":["finance","engineering"]}`))
	reqCreate.Header.Set("Authorization", "Bearer "+adminTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqCreate)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 POST /v1/kbs, got %d: %s", rec.Code, rec.Body.String())
	}

	// 5. Upload CSV via JSON (content_base64) -> flows through EventBus + IndexState, repeat upload deduplicates!
	csvRaw := "Tier,SLA,Fee\nPlatinum,15m,$1000\n"
	uploadBody, _ := json.Marshal(map[string]any{
		"filename":       "sla_pricing.csv",
		"content_base64": base64.StdEncoding.EncodeToString([]byte(csvRaw)),
		"doc_id":         "fin-sla-csv",
		"version":        "v1.0",
		"acl_scopes":     []string{"engineering", "finance"},
	})
	reqUp1 := httptest.NewRequest(http.MethodPost, "/v1/kbs/finance-ops/documents/upload", bytes.NewReader(uploadBody))
	reqUp1.Header.Set("Authorization", "Bearer "+adminTok)
	reqUp1.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqUp1)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 first upload, got %d: %s", rec.Code, rec.Body.String())
	}
	var upResp1 map[string]any
	_ = json.Unmarshal(rec.Body.Bytes(), &upResp1)
	if upResp1["published"] != true || upResp1["format"] != "csv" {
		t.Fatalf("unexpected first upload response: %+v", upResp1)
	}
	if _, ok := state.Get("acme-corp", "fin-sla-csv"); !ok {
		t.Fatalf("expected IndexState to track uploaded doc fin-sla-csv")
	}

	// Repeat exact same upload -> dedup_skipped == 1, published == false
	reqUp2 := httptest.NewRequest(http.MethodPost, "/v1/kbs/finance-ops/documents/upload", bytes.NewReader(uploadBody))
	reqUp2.Header.Set("Authorization", "Bearer "+adminTok)
	reqUp2.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqUp2)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 repeat upload, got %d", rec.Code)
	}
	var upResp2 map[string]any
	_ = json.Unmarshal(rec.Body.Bytes(), &upResp2)
	if upResp2["published"] != false || upResp2["dedup_skipped"] != float64(1) {
		t.Fatalf("expected dedup_skipped=1 on repeat upload, got %+v", upResp2)
	}

	// 6. Upload .md via multipart/form-data
	var mpBuf bytes.Buffer
	mw := multipart.NewWriter(&mpBuf)
	_ = mw.WriteField("doc_id", "fin-policy-md")
	_ = mw.WriteField("acl_scopes", "engineering,finance")
	fw, _ := mw.CreateFormFile("file", "wire_policy.md")
	_, _ = fw.Write([]byte("# Wire Policy\nWires over $250k require CFO signoff."))
	_ = mw.Close()

	reqMP := httptest.NewRequest(http.MethodPost, "/v1/kbs/finance-ops/documents/upload", &mpBuf)
	reqMP.Header.Set("Authorization", "Bearer "+adminTok)
	reqMP.Header.Set("Content-Type", mw.FormDataContentType())
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqMP)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 multipart upload, got %d: %s", rec.Code, rec.Body.String())
	}

	// 7. Reject unsupported file format -> 400
	reqBadFmt := httptest.NewRequest(http.MethodPost, "/v1/kbs/finance-ops/documents/upload", bytes.NewBufferString(`{"filename":"evil.exe","content":"abc"}`))
	reqBadFmt.Header.Set("Authorization", "Bearer "+adminTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqBadFmt)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for unsupported format, got %d", rec.Code)
	}

	// 8. Query with kb_ids passes through to Knowledge Engine cleanly
	reqQ := httptest.NewRequest(http.MethodPost, "/v1/query", bytes.NewBufferString(`{"query":"Platinum SLA","kb_ids":["finance-ops"]}`))
	reqQ.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqQ)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 scoped query, got %d: %s", rec.Code, rec.Body.String())
	}
	eng.mu.Lock()
	gotKBIDs := append([]string(nil), eng.lastQueryReq.KBIDs...)
	eng.mu.Unlock()
	if len(gotKBIDs) != 1 || gotKBIDs[0] != "finance-ops" {
		t.Fatalf("expected kb_ids=[finance-ops] passed to engine, got %+v", gotKBIDs)
	}

	// 9. Delete single document via EventBus
	reqDelDoc := httptest.NewRequest(http.MethodDelete, "/v1/kbs/finance-ops/documents/fin-policy-md", nil)
	reqDelDoc.Header.Set("Authorization", "Bearer "+adminTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqDelDoc)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 DELETE doc, got %d: %s", rec.Code, rec.Body.String())
	}
	if _, exists := state.Get("acme-corp", "fin-policy-md"); exists {
		t.Fatalf("expected fin-policy-md removed from IndexState")
	}

	// 10. Deleting default KB -> 400
	reqDelDef := httptest.NewRequest(http.MethodDelete, "/v1/kbs/default", nil)
	reqDelDef.Header.Set("Authorization", "Bearer "+adminTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqDelDef)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 deleting default KB, got %d", rec.Code)
	}

	// 11. Cascade delete finance-ops -> cleans remaining doc from IndexState!
	reqDelKB := httptest.NewRequest(http.MethodDelete, "/v1/kbs/finance-ops", nil)
	reqDelKB.Header.Set("Authorization", "Bearer "+adminTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqDelKB)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 DELETE finance-ops, got %d: %s", rec.Code, rec.Body.String())
	}
	if _, exists := state.Get("acme-corp", "fin-sla-csv"); exists {
		t.Fatalf("expected fin-sla-csv purged from IndexState on KB cascade delete")
	}
}
