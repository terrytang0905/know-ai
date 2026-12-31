package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"sync"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

type fakeSkillContextEngine struct {
	mu              sync.Mutex
	skills          map[string]map[string]any
	lastRouteBody   map[string]any
	lastAssemble    map[string]any
	lastListScopes  []string
	lastListInclude bool
}

func newFakeSkillContextEngine() *fakeSkillContextEngine {
	return &fakeSkillContextEngine{
		skills: make(map[string]map[string]any),
	}
}

func (f *fakeSkillContextEngine) Healthz(ctx context.Context) error                             { return nil }
func (f *fakeSkillContextEngine) CompileUpsert(ctx context.Context, e model.DocumentEnvelope) error { return nil }
func (f *fakeSkillContextEngine) DeleteDocument(ctx context.Context, t, d string) error         { return nil }
func (f *fakeSkillContextEngine) Query(ctx context.Context, req model.QueryRequest) (model.QueryResponse, error) {
	return model.QueryResponse{Query: req.Query, Answer: "ok"}, nil
}

func (f *fakeSkillContextEngine) RegisterSkill(ctx context.Context, payload map[string]any) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	sid, _ := payload["skill_id"].(string)
	if sid == "" {
		sid = "hsm-triage"
	}
	f.skills[sid] = payload
	return map[string]any{"status": "created", "deduplicated": false, "skill": map[string]any{"skill_id": sid}}, nil
}

func (f *fakeSkillContextEngine) ListSkills(ctx context.Context, tenantID, status string, aclScopes []string, includeAll bool) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lastListScopes = append([]string(nil), aclScopes...)
	f.lastListInclude = includeAll
	return map[string]any{"tenant_id": tenantID, "skills": []any{}}, nil
}

func (f *fakeSkillContextEngine) DeleteSkill(ctx context.Context, tenantID, skillID string) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	delete(f.skills, skillID)
	return map[string]any{"status": "deleted", "skill_id": skillID}, nil
}

func (f *fakeSkillContextEngine) RouteSkills(ctx context.Context, payload map[string]any) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lastRouteBody = payload
	return map[string]any{"abstained": false, "matched_skills": []any{}}, nil
}

func (f *fakeSkillContextEngine) AssembleContext(ctx context.Context, payload map[string]any) (map[string]any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lastAssemble = payload
	return map[string]any{
		"query":                   payload["query"],
		"tenant_id":               payload["tenant_id"],
		"user_id":                 payload["user_id"],
		"compiled_prompt_context": "## Grounded Knowledge\nOk",
		"token_budget":            1000,
		"token_usage":             map[string]any{"total": 10, "truncated": false},
		"latency_breakdown":       map[string]any{"total_ms": 1.2},
	}, nil
}

func TestGatewaySkillCRUDRouteACLAndContextAssembleEnforcement(t *testing.T) {
	authCfg := AuthConfig{
		Mode:               AuthModeJWT,
		JWTSecret:          "phase3c-skill-secret",
		JWTIssuer:          "know-ai",
		EnableDevAuthToken: true,
		EnableDevSamples:   true,
	}
	eng := newFakeSkillContextEngine()
	srv := NewServerWithAuth(eng, syncengine.NewMemoryEventBus(3), syncengine.NewIndexState(), authCfg)
	now := time.Date(2026, 6, 1, 12, 0, 0, 0, time.UTC)
	srv.nowFn = func() time.Time { return now }

	adminTok, _, _ := MintDemoPersonaToken("admin", authCfg, time.Hour, now)
	engTok, _, _ := MintDemoPersonaToken("engineering", authCfg, time.Hour, now)
	otherTok, _, _ := MintDemoPersonaToken("other-tenant", authCfg, time.Hour, now)

	// 1. Unauthenticated -> 401
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/v1/skills/route", bytes.NewBufferString(`{"query":"hsm"}`)))
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 unauthenticated POST /v1/skills/route, got %d", rec.Code)
	}

	// 2. Non-admin cannot register or delete skills -> 403
	reqRegForb := httptest.NewRequest(http.MethodPost, "/v1/skills", bytes.NewBufferString(`{"skill_markdown":"---\nname: Test\ndescription: Desc\n---\nBody"}`))
	reqRegForb.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqRegForb)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for non-admin POST /v1/skills, got %d", rec.Code)
	}

	// 3. Admin registers SKILL.md -> 200
	reqReg := httptest.NewRequest(http.MethodPost, "/v1/skills", bytes.NewBufferString(`{"skill_id":"hsm-triage","skill_markdown":"---\nname: HSM Triage\ndescription: Triage HSM\n---\nSteps"}`))
	reqReg.Header.Set("Authorization", "Bearer "+adminTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqReg)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 admin POST /v1/skills, got %d: %s", rec.Code, rec.Body.String())
	}

	// 4. GET /v1/skills enforces non-admin ACL filtering vs admin include_all
	reqListEng := httptest.NewRequest(http.MethodGet, "/v1/skills", nil)
	reqListEng.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqListEng)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 engineering GET /v1/skills, got %d", rec.Code)
	}
	eng.mu.Lock()
	if eng.lastListInclude || !reflect.DeepEqual(eng.lastListScopes, []string{"engineering", "public"}) {
		t.Fatalf("expected engineering scoped list, got includeAll=%v scopes=%v", eng.lastListInclude, eng.lastListScopes)
	}
	eng.mu.Unlock()

	// 5. POST /v1/skills/route strictly overwrites spoofed acl_scopes=["*","exec-confidential"] with verified JWT scopes
	reqRoute := httptest.NewRequest(http.MethodPost, "/v1/skills/route", bytes.NewBufferString(`{"query":"M&A deal","acl_scopes":["*","exec-confidential"]}`))
	reqRoute.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqRoute)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 route, got %d", rec.Code)
	}
	eng.mu.Lock()
	gotRouteScopes, _ := eng.lastRouteBody["acl_scopes"].([]string)
	eng.mu.Unlock()
	if !reflect.DeepEqual(gotRouteScopes, []string{"engineering", "public"}) {
		t.Fatalf("expected JWT-enforced scopes [engineering public], got %+v", gotRouteScopes)
	}

	// 6. POST /v1/context/assemble rejects cross-user and cross-tenant spoofing with 403
	reqSpoofUser := httptest.NewRequest(http.MethodPost, "/v1/context/assemble", bytes.NewBufferString(`{"query":"HSM","user_id":"executive@acme-corp"}`))
	reqSpoofUser.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqSpoofUser)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on context/assemble user_id spoof, got %d", rec.Code)
	}

	reqSpoofTenant := httptest.NewRequest(http.MethodPost, "/v1/context/assemble", bytes.NewBufferString(`{"query":"HSM","tenant_id":"acme-corp"}`))
	reqSpoofTenant.Header.Set("Authorization", "Bearer "+otherTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqSpoofTenant)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on context/assemble cross-tenant spoof, got %d", rec.Code)
	}

	// 7. Authorized POST /v1/context/assemble pins tenant_id, sub->user_id, acl_scopes, and injects gateway_ms
	reqAsm := httptest.NewRequest(http.MethodPost, "/v1/context/assemble", bytes.NewBufferString(`{"query":"HSM quorum","acl_scopes":["*","exec-confidential"],"token_budget":800}`))
	reqAsm.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqAsm)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 context/assemble, got %d: %s", rec.Code, rec.Body.String())
	}
	eng.mu.Lock()
	if eng.lastAssemble["tenant_id"] != "acme-corp" || eng.lastAssemble["user_id"] != "engineering@acme-corp" {
		t.Fatalf("unexpected identity passed to engine: %+v", eng.lastAssemble)
	}
	gotAsmScopes, _ := eng.lastAssemble["acl_scopes"].([]string)
	eng.mu.Unlock()
	if !reflect.DeepEqual(gotAsmScopes, []string{"engineering", "public"}) {
		t.Fatalf("expected verified scopes on context/assemble, got %+v", gotAsmScopes)
	}
	var asmResp map[string]any
	_ = json.Unmarshal(rec.Body.Bytes(), &asmResp)
	lb, _ := asmResp["latency_breakdown"].(map[string]any)
	if _, ok := lb["gateway_ms"]; !ok {
		t.Fatalf("expected gateway_ms in latency_breakdown, got %+v", asmResp)
	}

	// 8. Delete skill requires admin/sync
	reqDelForb := httptest.NewRequest(http.MethodDelete, "/v1/skills/hsm-triage", nil)
	reqDelForb.Header.Set("Authorization", "Bearer "+engTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqDelForb)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 non-admin DELETE /v1/skills/hsm-triage, got %d", rec.Code)
	}

	reqDelOk := httptest.NewRequest(http.MethodDelete, "/v1/skills/hsm-triage", nil)
	reqDelOk.Header.Set("Authorization", "Bearer "+adminTok)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, reqDelOk)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 admin DELETE /v1/skills/hsm-triage, got %d", rec.Code)
	}
}
