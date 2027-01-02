package gateway

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/connectors"
	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

func initTestGitRepoForGateway(t *testing.T) (string, string) {
	t.Helper()
	dir := t.TempDir()
	run := func(args ...string) string {
		cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
		cmd.Env = append(os.Environ(),
			"GIT_AUTHOR_NAME=KnowAI",
			"GIT_AUTHOR_EMAIL=test@knowai.local",
			"GIT_COMMITTER_NAME=KnowAI",
			"GIT_COMMITTER_EMAIL=test@knowai.local",
		)
		out, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("git %v failed: %v (%s)", args, err, string(out))
		}
		return strings.TrimSpace(string(out))
	}
	run("init", "-b", "main")
	if err := os.WriteFile(filepath.Join(dir, "runbook.md"), []byte("# Gateway Git Runbook\nContains ERR_GW_GIT_101."), 0o644); err != nil {
		t.Fatalf("write runbook: %v", err)
	}
	run("add", ".")
	run("commit", "-m", "init")
	return dir, run("rev-parse", "HEAD")
}

func TestConnectorsRBACTenantIsolationZeroSecretsPersistencePurgeAndWebhook(t *testing.T) {
	now := time.Unix(1770000000, 0)
	jwtSecret := "phase4c-strong-test-jwt-secret-0123456789abcdef0123"
	authCfg := AuthConfig{
		Mode:               AuthModeJWT,
		JWTSecret:          jwtSecret,
		JWTIssuer:          "know-ai",
		EnableDevAuthToken: false,
		EnableDevSamples:   false,
	}

	const realGitSecret = "ghp_SUPER_SECRET_VALUE_MUST_NEVER_LEAK_777"
	const realWebhookSecret = "whsec_SUPER_SECRET_HMAC_VALUE_888"
	t.Setenv("PHASE4C_TEST_GIT_TOKEN", realGitSecret)
	t.Setenv("PHASE4C_TEST_WH_SECRET", realWebhookSecret)

	stateFile := filepath.Join(t.TempDir(), "connectors_state.json")
	repoDir, commit1 := initTestGitRepoForGateway(t)

	var logBuf bytes.Buffer
	eng := newMockEngine()
	idxState := syncengine.NewIndexState()
	srv := NewServerWithAuth(eng, syncengine.NewMemoryEventBus(1), idxState, authCfg)
	srv.nowFn = func() time.Time { return now }
	srv.SetLogger(slog.New(slog.NewJSONHandler(&logBuf, nil)))
	if err := srv.ConfigureConnectorStore(stateFile); err != nil {
		t.Fatalf("ConfigureConnectorStore: %v", err)
	}

	adminTok, _, err := MintDemoPersonaToken("admin", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint admin: %v", err)
	}
	supportTok, _, err := MintDemoPersonaToken("support", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint support: %v", err)
	}
	otherTenantTok, _, err := MintDemoPersonaToken("other-tenant", authCfg, time.Hour, now)
	if err != nil {
		t.Fatalf("mint other-tenant: %v", err)
	}
	syncClaims := JWTClaims{
		Sub:       "sync-bot@acme-corp.internal",
		Iss:       authCfg.JWTIssuer,
		Exp:       now.Add(time.Hour).Unix(),
		Iat:       now.Unix(),
		TenantID:  "acme-corp",
		ACLScopes: []string{"engineering", "public"},
		Roles:     []string{"sync"},
	}
	syncTok, err := SignHS256Token(syncClaims, authCfg.JWTSecret)
	if err != nil {
		t.Fatalf("sign sync token: %v", err)
	}

	// 1. support (reader-only) gets 403 on ALL connector endpoints
	for _, tc := range []struct {
		method string
		path   string
		body   any
	}{
		{http.MethodGet, "/v1/connectors", nil},
		{http.MethodPost, "/v1/connectors", map[string]any{"connector_id": "x", "type": "git"}},
		{http.MethodPost, "/v1/connectors/git-main/sync", map[string]any{"mode": "incremental"}},
		{http.MethodGet, "/v1/connectors/git-main/runs", nil},
		{http.MethodDelete, "/v1/connectors/git-main", nil},
	} {
		rr := doJSON(t, srv, tc.method, tc.path, tc.body, map[string]string{
			"Authorization": "Bearer " + supportTok,
		})
		if rr.Code != http.StatusForbidden {
			t.Fatalf("support %s %s expected 403, got %d (%s)", tc.method, tc.path, rr.Code, rr.Body.String())
		}
	}

	// 2. Reject plaintext secret field in POST /v1/connectors
	rrPlain := doJSON(t, srv, http.MethodPost, "/v1/connectors", map[string]any{
		"connector_id": "bad-secret",
		"type":         "git",
		"acl_scopes":   []string{"engineering"},
		"settings": map[string]any{
			"repo_path": repoDir,
			"token":     realGitSecret,
		},
	}, map[string]string{"Authorization": "Bearer " + adminTok})
	if rrPlain.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 rejecting plaintext token field, got %d (%s)", rrPlain.Code, rrPlain.Body.String())
	}

	// 3. Cross-tenant POST rejected with 403
	rrCrossPost := doJSON(t, srv, http.MethodPost, "/v1/connectors", map[string]any{
		"connector_id": "cross-git",
		"type":         "git",
		"tenant_id":    "globex-inc",
		"acl_scopes":   []string{"engineering"},
		"settings":     map[string]any{"repo_path": repoDir},
	}, map[string]string{"Authorization": "Bearer " + adminTok})
	if rrCrossPost.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for cross-tenant connector create, got %d (%s)", rrCrossPost.Code, rrCrossPost.Body.String())
	}
	// other-tenant (reader) also denied 403
	rrOtherList := doJSON(t, srv, http.MethodGet, "/v1/connectors?tenant_id=acme-corp", nil, map[string]string{
		"Authorization": "Bearer " + otherTenantTok,
	})
	if rrOtherList.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for other-tenant GET /v1/connectors, got %d", rrOtherList.Code)
	}

	// 4. Register connector using sync role (only *_env env var names, zero plaintext secrets)
	rrCreate := doJSON(t, srv, http.MethodPost, "/v1/connectors", map[string]any{
		"connector_id": "git-main",
		"type":         "git",
		"name":         "Main Git Docs",
		"kb_id":        "git-kb",
		"acl_scopes":   []string{"engineering"},
		"settings": map[string]any{
			"repo_path":          repoDir,
			"branch":             "main",
			"token_env":          "PHASE4C_TEST_GIT_TOKEN",
			"webhook_secret_env": "PHASE4C_TEST_WH_SECRET",
		},
	}, map[string]string{"Authorization": "Bearer " + syncTok})
	if rrCreate.Code != http.StatusCreated {
		t.Fatalf("sync role POST /v1/connectors expected 201, got %d (%s)", rrCreate.Code, rrCreate.Body.String())
	}
	if strings.Contains(rrCreate.Body.String(), realGitSecret) || strings.Contains(rrCreate.Body.String(), realWebhookSecret) {
		t.Fatalf("secret value leaked in create response!")
	}

	// Seed an unrelated doc in default KB and another unrelated doc in git-kb (different source) to verify purge isolation!
	if _, _, err := srv.reconciler.IngestUpsert(context.Background(), model.DocumentEnvelope{
		DocID:       "default-kb-doc",
		TenantID:    "acme-corp",
		KBID:        "default",
		Source:      "manual-upload",
		ACLScopes:   []string{"public"},
		Version:     "v1.0",
		EffectiveAt: "2026-05-01T00:00:00Z",
		RawContent:  "# Default KB\nKeep forever.",
	}); err != nil {
		t.Fatalf("seed default-kb-doc: %v", err)
	}
	if _, _, err := srv.reconciler.IngestUpsert(context.Background(), model.DocumentEnvelope{
		DocID:       "git-kb-manual-doc",
		TenantID:    "acme-corp",
		KBID:        "git-kb",
		Source:      "manual-upload",
		ACLScopes:   []string{"engineering"},
		Version:     "v1.0",
		EffectiveAt: "2026-05-01T00:00:00Z",
		RawContent:  "# Manual doc in git-kb\nMust NOT be purged by connector delete.",
	}); err != nil {
		t.Fatalf("seed git-kb-manual-doc: %v", err)
	}

	// 5. Trigger sync via admin JWT
	rrSync := doJSON(t, srv, http.MethodPost, "/v1/connectors/git-main/sync", map[string]any{
		"mode":    "incremental",
		"dry_run": false,
	}, map[string]string{"Authorization": "Bearer " + adminTok})
	if rrSync.Code != http.StatusOK {
		t.Fatalf("POST /v1/connectors/git-main/sync expected 200, got %d (%s)", rrSync.Code, rrSync.Body.String())
	}
	var runResp connectors.SyncRunRecord
	if err := json.Unmarshal(rrSync.Body.Bytes(), &runResp); err != nil {
		t.Fatalf("decode sync run: %v", err)
	}
	if runResp.Status != "succeeded" || runResp.CursorAfter != commit1 || runResp.UpsertedCount != 1 {
		t.Fatalf("unexpected sync run: %+v", runResp)
	}

	// 6. Verify GET /v1/connectors and GET /v1/connectors/git-main/runs + zero secrets in response, state file, and logs!
	rrList := doJSON(t, srv, http.MethodGet, "/v1/connectors", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
	})
	if rrList.Code != http.StatusOK {
		t.Fatalf("GET /v1/connectors expected 200, got %d", rrList.Code)
	}
	rrRuns := doJSON(t, srv, http.MethodGet, "/v1/connectors/git-main/runs", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
	})
	if rrRuns.Code != http.StatusOK || !strings.Contains(rrRuns.Body.String(), runResp.RunID) {
		t.Fatalf("GET /v1/connectors/git-main/runs failed: %d %s", rrRuns.Code, rrRuns.Body.String())
	}

	stateBytes, err := os.ReadFile(stateFile)
	if err != nil {
		t.Fatalf("read persisted state file: %v", err)
	}
	for name, blob := range map[string]string{
		"list_response": rrList.Body.String(),
		"runs_response": rrRuns.Body.String(),
		"state_file":    string(stateBytes),
		"audit_logs":    logBuf.String(),
	} {
		if strings.Contains(blob, realGitSecret) || strings.Contains(blob, realWebhookSecret) {
			t.Fatalf("SECRET LEAKED in %s!", name)
		}
	}

	// 7. Webhook verification: invalid signature -> 401, valid HMAC-SHA256 -> 200
	whBody := []byte(`{"ref":"refs/heads/main"}`)
	badWhReq := httptest.NewRequest(http.MethodPost, "/v1/connectors/git-main/webhook?tenant_id=acme-corp", bytes.NewReader(whBody))
	badWhReq.Header.Set("X-Hub-Signature-256", "sha256=deadbeef")
	badWhRR := httptest.NewRecorder()
	srv.ServeHTTP(badWhRR, badWhReq)
	if badWhRR.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 for bad webhook signature, got %d (%s)", badWhRR.Code, badWhRR.Body.String())
	}

	mac := hmac.New(sha256.New, []byte(realWebhookSecret))
	mac.Write(whBody)
	validSig := "sha256=" + hex.EncodeToString(mac.Sum(nil))
	goodWhReq := httptest.NewRequest(http.MethodPost, "/v1/connectors/git-main/webhook?tenant_id=acme-corp", bytes.NewReader(whBody))
	goodWhReq.Header.Set("X-Hub-Signature-256", validSig)
	goodWhRR := httptest.NewRecorder()
	srv.ServeHTTP(goodWhRR, goodWhReq)
	if goodWhRR.Code != http.StatusOK {
		t.Fatalf("expected 200 for valid webhook signature, got %d (%s)", goodWhRR.Code, goodWhRR.Body.String())
	}

	// 8. Restart simulation: brand-new Server instance loading the SAME stateFile preserves cursor & runs!
	srv2 := NewServerWithAuth(eng, syncengine.NewMemoryEventBus(1), idxState, authCfg)
	srv2.nowFn = func() time.Time { return now }
	if err := srv2.ConfigureConnectorStore(stateFile); err != nil {
		t.Fatalf("srv2 ConfigureConnectorStore: %v", err)
	}
	rrListAfterRestart := doJSON(t, srv2, http.MethodGet, "/v1/connectors", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
	})
	if rrListAfterRestart.Code != http.StatusOK {
		t.Fatalf("srv2 GET /v1/connectors failed: %d", rrListAfterRestart.Code)
	}
	var listPayload struct {
		Connectors []connectors.ConnectorView `json:"connectors"`
	}
	if err := json.Unmarshal(rrListAfterRestart.Body.Bytes(), &listPayload); err != nil {
		t.Fatalf("decode restart list: %v", err)
	}
	if len(listPayload.Connectors) != 1 || listPayload.Connectors[0].State.Cursor != commit1 {
		t.Fatalf("expected persisted cursor %s after restart, got %+v", commit1, listPayload.Connectors)
	}
	if listPayload.Connectors[0].WebhookURL == "" {
		t.Fatalf("expected webhook_url to be populated in ConnectorView")
	}

	// 8b. POST /v1/connectors/git-main/test probes connectivity cleanly (and reader is rejected with 403).
	rrTestReader := doJSON(t, srv2, http.MethodPost, "/v1/connectors/git-main/test", nil, map[string]string{
		"Authorization": "Bearer " + supportTok,
	})
	if rrTestReader.Code != http.StatusForbidden {
		t.Fatalf("expected reader 403 on connector test, got %d", rrTestReader.Code)
	}
	rrTestAdmin := doJSON(t, srv2, http.MethodPost, "/v1/connectors/git-main/test", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
	})
	if rrTestAdmin.Code != http.StatusOK {
		t.Fatalf("expected admin 200 on connector test, got %d (%s)", rrTestAdmin.Code, rrTestAdmin.Body.String())
	}
	var testRes connectors.TestConnectionResult
	if err := json.Unmarshal(rrTestAdmin.Body.Bytes(), &testRes); err != nil || !testRes.OK {
		t.Fatalf("expected ok=true from connector test endpoint, got %+v (err=%v)", testRes, err)
	}

	// 9. DELETE /v1/connectors/git-main?purge_docs=true purges ONLY git-main docs, preserving other KBs & other sources!
	rrDel := doJSON(t, srv2, http.MethodDelete, "/v1/connectors/git-main?purge_docs=true", nil, map[string]string{
		"Authorization": "Bearer " + adminTok,
	})
	if rrDel.Code != http.StatusOK {
		t.Fatalf("DELETE connector purge_docs=true expected 200, got %d (%s)", rrDel.Code, rrDel.Body.String())
	}
	if _, exists := idxState.Get("acme-corp", "git:git-main:runbook.md"); exists {
		t.Fatalf("git-main synced doc should have been purged")
	}
	if _, exists := idxState.Get("acme-corp", "default-kb-doc"); !exists {
		t.Fatalf("default-kb-doc MUST NOT be purged!")
	}
	if _, exists := idxState.Get("acme-corp", "git-kb-manual-doc"); !exists {
		t.Fatalf("git-kb-manual-doc (different source) MUST NOT be purged!")
	}
}
