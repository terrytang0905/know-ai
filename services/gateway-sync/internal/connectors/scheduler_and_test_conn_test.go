package connectors

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

type spyApplier struct {
	mu      sync.Mutex
	upserts map[string]model.DocumentEnvelope
	deletes []string
}

func newSpyApplier() *spyApplier {
	return &spyApplier{upserts: make(map[string]model.DocumentEnvelope)}
}

func (a *spyApplier) CompileUpsert(_ context.Context, env model.DocumentEnvelope) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.upserts[env.TenantID+"::"+env.DocID] = env
	return nil
}

func (a *spyApplier) DeleteDocument(_ context.Context, tenantID, docID string) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	delete(a.upserts, tenantID+"::"+docID)
	a.deletes = append(a.deletes, tenantID+"::"+docID)
	return nil
}

func (a *spyApplier) count() int {
	a.mu.Lock()
	defer a.mu.Unlock()
	return len(a.upserts)
}

func TestTestConnectionGitConfluenceAndFeishuFolder(t *testing.T) {
	ctx := context.Background()

	// 1. Git local repository TestConnection
	repoDir := t.TempDir()
	runCmd := func(args ...string) {
		t.Helper()
		cmd := exec.Command("git", args...)
		cmd.Dir = repoDir
		cmd.Env = append(os.Environ(),
			"GIT_AUTHOR_NAME=Tester",
			"GIT_AUTHOR_EMAIL=test@example.com",
			"GIT_COMMITTER_NAME=Tester",
			"GIT_COMMITTER_EMAIL=test@example.com",
		)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v failed: %v (%s)", args, err, string(out))
		}
	}
	runCmd("init", "-b", "main")
	if err := os.WriteFile(filepath.Join(repoDir, "guide.md"), []byte("# Guide\nHello world.\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	runCmd("add", ".")
	runCmd("commit", "-m", "initial")

	store, _ := NewStateStore("")
	applier := newSpyApplier()
	rec := syncengine.NewReconciler(syncengine.NewMemoryEventBus(1), syncengine.NewIndexState(), applier)
	mgr := NewManager(store, rec)

	_, _, err := mgr.UpsertConnector(ConnectorConfig{
		ConnectorID: "git-probe",
		Type:        ConnectorTypeGit,
		Name:        "Git Probe",
		TenantID:    "acme-corp",
		KBID:        "eng-kb",
		ACLScopes:   []string{"engineering"},
		Enabled:     true,
		Settings: ConnectorSettings{
			RepoPath: repoDir,
			Branch:   "main",
		},
	})
	if err != nil {
		t.Fatalf("upsert git-probe: %v", err)
	}

	gitRes, err := mgr.TestConnection(ctx, "acme-corp", "git-probe")
	if err != nil || !gitRes.OK {
		t.Fatalf("expected Git TestConnection OK, got res=%+v err=%v", gitRes, err)
	}
	if gitRes.Details["head_sha"] == "" {
		t.Fatalf("expected head_sha in Git TestConnection details, got %+v", gitRes.Details)
	}

	// 2. Confluence v2 & v1 TestConnection via mock HTTP server
	t.Setenv("TEST_CONF_PROBE_TOK", "conf-secret-token")
	confSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer conf-secret-token" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/v2/spaces":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"results": []map[string]any{{"id": "sp-42", "key": "ENG", "name": "Engineering"}},
			})
		case "/rest/api/space/ENG":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"key": "ENG", "name": "Engineering", "type": "global",
			})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer confSrv.Close()

	mgr.Register(NewConfluenceConnector(confSrv.Client()))
	for _, apiMode := range []string{"v2", "v1"} {
		cid := "conf-" + apiMode
		_, _, err := mgr.UpsertConnector(ConnectorConfig{
			ConnectorID: cid,
			Type:        ConnectorTypeConfluence,
			Name:        "Conf " + apiMode,
			TenantID:    "acme-corp",
			KBID:        "eng-kb",
			ACLScopes:   []string{"engineering"},
			Enabled:     true,
			Settings: ConnectorSettings{
				BaseURL:  confSrv.URL,
				SpaceKey: "ENG",
				APIMode:  apiMode,
				AuthMode: "bearer",
				TokenEnv: "TEST_CONF_PROBE_TOK",
			},
		})
		if err != nil {
			t.Fatalf("upsert %s: %v", cid, err)
		}
		res, err := mgr.TestConnection(ctx, "acme-corp", cid)
		if err != nil || !res.OK {
			t.Fatalf("expected Confluence %s TestConnection OK, got res=%+v err=%v", apiMode, res, err)
		}
	}

	// 3. Feishu Drive Folder (folder_token) TestConnection + Incremental Sync
	t.Setenv("TEST_FS_APP_ID", "cli_test_app")
	t.Setenv("TEST_FS_APP_SEC", "sec_test_secret")
	feishuSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/open-apis/auth/v3/tenant_access_token/internal":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0, "msg": "ok", "tenant_access_token": "t-folder-tok", "expire": 7200,
			})
		case "/open-apis/drive/v1/files":
			if r.Header.Get("Authorization") != "Bearer t-folder-tok" {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0, "msg": "ok",
				"data": map[string]any{
					"has_more": false,
					"files": []map[string]any{
						{"token": "doxcnFolderDoc1", "name": "Ops Policy", "type": "docx", "modified_time": "1767225600"},
						{"token": "shtcnIgnore", "name": "Sheet", "type": "sheet", "modified_time": "1767225600"},
					},
				},
			})
		case "/open-apis/docx/v1/documents/doxcnFolderDoc1":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0, "msg": "ok",
				"data": map[string]any{
					"document": map[string]any{"document_id": "doxcnFolderDoc1", "revision_id": 3, "title": "Ops Policy"},
				},
			})
		case "/open-apis/docx/v1/documents/doxcnFolderDoc1/blocks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0, "msg": "ok",
				"data": map[string]any{
					"has_more": false,
					"items": []map[string]any{
						{"block_id": "b1", "block_type": 1, "children": []string{"b2"}},
						{"block_id": "b2", "parent_id": "b1", "block_type": 2, "text": map[string]any{
							"elements": []map[string]any{{"text_run": map[string]any{"content": "Rotate keys every 90 days."}}},
						}},
					},
				},
			})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer feishuSrv.Close()

	mgr.Register(NewFeishuConnector(feishuSrv.Client()))
	_, _, err = mgr.UpsertConnector(ConnectorConfig{
		ConnectorID: "feishu-drive",
		Type:        ConnectorTypeFeishu,
		Name:        "Feishu Drive Folder",
		TenantID:    "acme-corp",
		KBID:        "ops-kb",
		ACLScopes:   []string{"engineering"},
		Enabled:     true,
		Settings: ConnectorSettings{
			BaseURL:      feishuSrv.URL,
			AppIDEnv:     "TEST_FS_APP_ID",
			AppSecretEnv: "TEST_FS_APP_SEC",
			FolderToken:  "fldcnOps123",
		},
	})
	if err != nil {
		t.Fatalf("upsert feishu-drive: %v", err)
	}

	fsTest, err := mgr.TestConnection(ctx, "acme-corp", "feishu-drive")
	if err != nil || !fsTest.OK {
		t.Fatalf("expected Feishu folder TestConnection OK, got res=%+v err=%v", fsTest, err)
	}

	run, err := mgr.Sync(ctx, "acme-corp", "feishu-drive", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("feishu-drive sync failed: %v", err)
	}
	if run.UpsertedCount != 1 || run.SkippedCount != 1 {
		t.Fatalf("expected 1 docx upserted and 1 sheet skipped, got %+v", run)
	}
	if applier.count() != 1 {
		t.Fatalf("expected 1 compiled doc in applier, got %d", applier.count())
	}
}

func TestConnectorBackgroundSchedulerTriggersAndStopsCleanly(t *testing.T) {
	repoDir := t.TempDir()
	cmd := exec.Command("git", "init", "-b", "main")
	cmd.Dir = repoDir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("git init: %v (%s)", err, string(out))
	}
	if err := os.WriteFile(filepath.Join(repoDir, "sched.md"), []byte("# Scheduled Doc\nAuto synced.\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{{"add", "."}, {"commit", "-m", "init"}} {
		c := exec.Command("git", args...)
		c.Dir = repoDir
		c.Env = append(os.Environ(),
			"GIT_AUTHOR_NAME=Tester",
			"GIT_AUTHOR_EMAIL=test@example.com",
			"GIT_COMMITTER_NAME=Tester",
			"GIT_COMMITTER_EMAIL=test@example.com",
		)
		if out, err := c.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v (%s)", args, err, string(out))
		}
	}

	store, _ := NewStateStore("")
	applier := newSpyApplier()
	rec := syncengine.NewReconciler(syncengine.NewMemoryEventBus(1), syncengine.NewIndexState(), applier)
	mgr := NewManager(store, rec)

	_, _, err := mgr.UpsertConnector(ConnectorConfig{
		ConnectorID:         "git-scheduled",
		Type:                ConnectorTypeGit,
		Name:                "Scheduled Git",
		TenantID:            "acme-corp",
		KBID:                "eng-kb",
		ACLScopes:           []string{"engineering"},
		Enabled:             true,
		PollIntervalSeconds: 1,
		Settings: ConnectorSettings{
			RepoPath: repoDir,
			Branch:   "main",
		},
	})
	if err != nil {
		t.Fatalf("upsert scheduled connector: %v", err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	mgr.StartScheduler(ctx, 50*time.Millisecond)

	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if applier.count() == 1 {
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	mgr.StopScheduler()

	if applier.count() != 1 {
		t.Fatalf("expected scheduler to auto-sync 1 document, got %d", applier.count())
	}
	view, ok := mgr.GetConnector("acme-corp", "git-scheduled")
	if !ok || view.State.LastStatus != "succeeded" || view.State.Cursor == "" {
		t.Fatalf("expected persisted cursor and succeeded status after scheduled run, got %+v", view.State)
	}
}
