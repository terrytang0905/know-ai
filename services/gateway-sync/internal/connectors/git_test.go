package connectors

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

type fakeApplier struct {
	mu          sync.Mutex
	docs        map[string]model.DocumentEnvelope
	upsertCalls int
	deleteCalls int
	failNext    bool
	failErr     error
}

func newFakeApplier() *fakeApplier {
	return &fakeApplier{
		docs: make(map[string]model.DocumentEnvelope),
	}
}

func (f *fakeApplier) CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.failNext {
		if f.failErr != nil {
			return f.failErr
		}
		return errors.New("simulated downstream engine failure")
	}
	f.upsertCalls++
	f.docs[env.TenantID+"::"+env.DocID] = env
	return nil
}

func (f *fakeApplier) DeleteDocument(ctx context.Context, tenantID, docID string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.failNext {
		if f.failErr != nil {
			return f.failErr
		}
		return errors.New("simulated downstream delete failure")
	}
	f.deleteCalls++
	delete(f.docs, tenantID+"::"+docID)
	return nil
}

func (f *fakeApplier) Has(tenantID, docID string) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	_, ok := f.docs[tenantID+"::"+docID]
	return ok
}

func (f *fakeApplier) Get(tenantID, docID string) (model.DocumentEnvelope, bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	d, ok := f.docs[tenantID+"::"+docID]
	return d, ok
}

func (f *fakeApplier) SetFail(fail bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.failNext = fail
}

func runGitCmd(t *testing.T, dir string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	cmd.Env = append(os.Environ(),
		"GIT_AUTHOR_NAME=KnowAI Test",
		"GIT_AUTHOR_EMAIL=test@knowai.local",
		"GIT_COMMITTER_NAME=KnowAI Test",
		"GIT_COMMITTER_EMAIL=test@knowai.local",
	)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v failed: %v\noutput: %s", args, err, string(out))
	}
	return strings.TrimSpace(string(out))
}

func writeTestFile(t *testing.T, base, rel, content string) {
	t.Helper()
	full := filepath.Join(base, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
		t.Fatalf("mkdir %s: %v", full, err)
	}
	if err := os.WriteFile(full, []byte(content), 0o644); err != nil {
		t.Fatalf("write %s: %v", full, err)
	}
}

func TestGitConnectorFullLifecycleIncrementalDryRunRewriteAndIsolation(t *testing.T) {
	repoDir := t.TempDir()
	runGitCmd(t, repoDir, "init", "-b", "main")

	writeTestFile(t, repoDir, "docs/guide.md", "# Service Guide\nInitial v1 runbook content.")
	writeTestFile(t, repoDir, "docs/old-name.md", "# Old Name\nThis file will be renamed.")
	writeTestFile(t, repoDir, "docs/remove-me.txt", "Temporary release note to delete later.")
	writeTestFile(t, repoDir, "node_modules/ignored.md", "# Ignored\nShould be excluded by default glob.")
	writeTestFile(t, repoDir, "script.sh", "#!/bin/sh\necho ignored extension")
	runGitCmd(t, repoDir, "add", ".")
	runGitCmd(t, repoDir, "commit", "-m", "initial commit")
	commit1 := runGitCmd(t, repoDir, "rev-parse", "HEAD")

	stateFile := filepath.Join(t.TempDir(), "connectors_state.json")
	store, err := NewStateStore(stateFile)
	if err != nil {
		t.Fatalf("NewStateStore: %v", err)
	}
	applier := newFakeApplier()
	bus := syncengine.NewMemoryEventBus(1)
	idxState := syncengine.NewIndexState()
	reconciler := syncengine.NewReconciler(bus, idxState, applier)

	// Seed documents in ANOTHER KB and ANOTHER source to verify zero collateral deletion!
	otherKBDoc := model.DocumentEnvelope{
		DocID:       "other-kb-doc",
		TenantID:    "acme-corp",
		KBID:        "default",
		Source:      "manual-upload",
		ACLScopes:   []string{"engineering"},
		Version:     "v1.0",
		EffectiveAt: "2026-05-01T00:00:00Z",
		RawContent:  "# Default KB Doc\nMust never be deleted by git connector.",
	}
	if _, _, err := reconciler.IngestUpsert(context.Background(), otherKBDoc); err != nil {
		t.Fatalf("seed otherKBDoc: %v", err)
	}

	mgr := NewManager(store, reconciler)
	cfg := ConnectorConfig{
		ConnectorID: "eng-git",
		Type:        ConnectorTypeGit,
		Name:        "Engineering Git Docs",
		TenantID:    "acme-corp",
		KBID:        "git-kb",
		ACLScopes:   []string{"engineering"},
		Enabled:     true,
		Settings: ConnectorSettings{
			RepoPath: repoDir,
			Branch:   "main",
		},
	}
	view, created, err := mgr.UpsertConnector(cfg)
	if err != nil || !created {
		t.Fatalf("UpsertConnector: created=%v err=%v", created, err)
	}
	if view.Config.SourceSystem != "connector:git:eng-git" {
		t.Fatalf("expected auto-isolated source_system, got %q", view.Config.SourceSystem)
	}

	// 1. Initial full sync
	run1, err := mgr.Sync(context.Background(), "acme-corp", "eng-git", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("initial sync failed: %v", err)
	}
	if !run1.IsFullSnapshot || run1.Status != "succeeded" || run1.CursorAfter != commit1 {
		t.Fatalf("unexpected run1: %+v", run1)
	}
	if run1.UpsertedCount != 3 || run1.DLQCount != 0 {
		t.Fatalf("expected 3 upserts (guide.md, old-name.md, remove-me.txt), got %+v", run1)
	}
	if !applier.Has("acme-corp", "git:eng-git:docs/guide.md") ||
		!applier.Has("acme-corp", "git:eng-git:docs/old-name.md") ||
		!applier.Has("acme-corp", "git:eng-git:docs/remove-me.txt") {
		t.Fatalf("expected all 3 git docs applied")
	}
	if applier.Has("acme-corp", "git:eng-git:node_modules/ignored.md") || applier.Has("acme-corp", "git:eng-git:script.sh") {
		t.Fatalf("excluded/non-matching files should not be synced")
	}
	if !applier.Has("acme-corp", "other-kb-doc") {
		t.Fatalf("other-kb-doc must remain untouched")
	}

	// 2. No-change incremental sync -> 0 reads, 0 writes
	prevUpsertCalls := applier.upsertCalls
	run2, err := mgr.Sync(context.Background(), "acme-corp", "eng-git", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("noop sync failed: %v", err)
	}
	if run2.ScannedCount != 0 || run2.UpsertedCount != 0 || run2.DeletedCount != 0 || applier.upsertCalls != prevUpsertCalls {
		t.Fatalf("expected zero reads/writes on unchanged HEAD, got %+v", run2)
	}

	// 3. Commit with Add + Modify + Rename + Delete
	writeTestFile(t, repoDir, "docs/guide.md", "# Service Guide\nUpdated v2 runbook content with ERR_GIT_404.")
	writeTestFile(t, repoDir, "docs/added.md", "# Added Doc\nBrand new knowledge.")
	runGitCmd(t, repoDir, "mv", "docs/old-name.md", "docs/renamed.md")
	runGitCmd(t, repoDir, "rm", "docs/remove-me.txt")
	runGitCmd(t, repoDir, "add", ".")
	runGitCmd(t, repoDir, "commit", "-m", "add modify rename delete")
	commit2 := runGitCmd(t, repoDir, "rev-parse", "HEAD")

	// 3a. Dry-run MUST NOT mutate applier or advance persisted cursor!
	dryRun, err := mgr.Sync(context.Background(), "acme-corp", "eng-git", SyncRequest{Mode: SyncModeIncremental, DryRun: true})
	if err != nil {
		t.Fatalf("dry run failed: %v", err)
	}
	if dryRun.Status != "dry_run" || dryRun.CursorBefore != commit1 || dryRun.CursorAfter != commit2 {
		t.Fatalf("unexpected dryRun metadata: %+v", dryRun)
	}
	if len(dryRun.PlannedUpserts) != 3 || len(dryRun.PlannedDeletes) != 2 {
		t.Fatalf("expected 3 planned upserts & 2 planned deletes, got upserts=%v deletes=%v", dryRun.PlannedUpserts, dryRun.PlannedDeletes)
	}
	if gotState := store.GetState("acme-corp", "eng-git"); gotState.Cursor != commit1 {
		t.Fatalf("dry_run must NOT advance persisted cursor; expected %s got %s", commit1, gotState.Cursor)
	}
	if applier.Has("acme-corp", "git:eng-git:docs/added.md") || !applier.Has("acme-corp", "git:eng-git:docs/remove-me.txt") {
		t.Fatalf("dry_run must NOT mutate downstream engine")
	}

	// 3b. Real incremental sync applies exact add/modify/rename/delete
	run3, err := mgr.Sync(context.Background(), "acme-corp", "eng-git", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("incremental sync failed: %v", err)
	}
	if run3.IsFullSnapshot || run3.Status != "succeeded" || run3.CursorAfter != commit2 {
		t.Fatalf("unexpected run3: %+v", run3)
	}
	if !applier.Has("acme-corp", "git:eng-git:docs/added.md") || !applier.Has("acme-corp", "git:eng-git:docs/renamed.md") {
		t.Fatalf("expected added and renamed docs present")
	}
	if applier.Has("acme-corp", "git:eng-git:docs/old-name.md") || applier.Has("acme-corp", "git:eng-git:docs/remove-me.txt") {
		t.Fatalf("expected old renamed doc and deleted doc removed")
	}
	guideEnv, _ := applier.Get("acme-corp", "git:eng-git:docs/guide.md")
	if !strings.Contains(guideEnv.RawContent, "ERR_GIT_404") {
		t.Fatalf("expected updated guide.md content, got %q", guideEnv.RawContent)
	}
	if guideEnv.Metadata["commit_sha"] != commit2 || guideEnv.Metadata["source_path"] != "docs/guide.md" {
		t.Fatalf("unexpected git metadata: %+v", guideEnv.Metadata)
	}

	// 4. Simulate force-push / rewritten history (orphan commit on main) -> auto fallback to full snapshot!
	runGitCmd(t, repoDir, "checkout", "--orphan", "rewritten-main")
	runGitCmd(t, repoDir, "rm", "-rf", ".")
	writeTestFile(t, repoDir, "docs/fresh-after-rewrite.md", "# Fresh\nAfter force push rewrite.")
	runGitCmd(t, repoDir, "add", ".")
	runGitCmd(t, repoDir, "commit", "-m", "rewritten history")
	runGitCmd(t, repoDir, "branch", "-M", "rewritten-main", "main")
	commit3 := runGitCmd(t, repoDir, "rev-parse", "HEAD")

	run4, err := mgr.Sync(context.Background(), "acme-corp", "eng-git", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("rewrite fallback sync failed: %v", err)
	}
	if !run4.IsFullSnapshot || run4.CursorAfter != commit3 {
		t.Fatalf("expected auto full snapshot fallback after history rewrite, got %+v", run4)
	}
	if !applier.Has("acme-corp", "git:eng-git:docs/fresh-after-rewrite.md") {
		t.Fatalf("expected fresh doc synced after rewrite")
	}
	if applier.Has("acme-corp", "git:eng-git:docs/guide.md") || applier.Has("acme-corp", "git:eng-git:docs/added.md") {
		t.Fatalf("expected orphaned git docs purged during scoped full snapshot")
	}
	if !applier.Has("acme-corp", "other-kb-doc") {
		t.Fatalf("other-kb-doc MUST NEVER be deleted by git connector full snapshot!")
	}
}

func TestGitConnectorSecurityValidation(t *testing.T) {
	gc := NewGitConnector()
	cases := []struct {
		name string
		cfg  ConnectorConfig
	}{
		{
			name: "flag injection repo_path",
			cfg:  ConnectorConfig{Settings: ConnectorSettings{RepoPath: "--upload-pack=evil"}},
		},
		{
			name: "path_prefix traversal",
			cfg:  ConnectorConfig{Settings: ConnectorSettings{RepoPath: "/tmp/repo", PathPrefix: "../../etc"}},
		},
		{
			name: "embedded credentials in repo_url",
			cfg:  ConnectorConfig{Settings: ConnectorSettings{RepoURL: "https://user:secretpass@github.com/org/repo.git"}},
		},
		{
			name: "plaintext secret in token_env",
			cfg:  ConnectorConfig{Settings: ConnectorSettings{RepoURL: "https://github.com/org/repo.git", TokenEnv: "ghp_plaintextsecret!"}},
		},
	}
	for _, tc := range cases {
		if err := gc.Validate(tc.cfg); err == nil {
			t.Errorf("%s: expected validation error, got nil", tc.name)
		}
	}
}
