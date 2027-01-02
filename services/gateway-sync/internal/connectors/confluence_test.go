package connectors

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	syncengine "know-ai/gateway-sync/internal/sync"
)

func TestConfluenceHTMLToMarkdownSecurityAndFidelity(t *testing.T) {
	htmlBody := `
<script>alert("xss-should-disappear");</script>
<style>.secret { display: none; }</style>
<h2>Architecture Overview</h2>
<p>Supports <strong>strict ACL</strong> and <code>ERR_CONF_500</code>.</p>
<table>
  <tr><th>Service</th><th>SLA</th></tr>
  <tr><td>Gateway</td><td>99.95%</td></tr>
  <tr><td>Engine</td><td>99.90%</td></tr>
</table>
<ac:structured-macro ac:name="code"><ac:parameter ac:name="language">go</ac:parameter><ac:plain-text-body><![CDATA[func hello() { return }]]></ac:plain-text-body></ac:structured-macro>
<ac:structured-macro ac:name="warning"><ac:rich-text-body><p>Rotate tokens regularly.</p></ac:rich-text-body></ac:structured-macro>
<ul><li>Item One</li><li>Item Two</li></ul>
<blockquote><p>Quoted policy rule.</p></blockquote>
`
	md := ConfluenceHTMLToMarkdown("Platform Runbook", htmlBody)
	if strings.Contains(md, "alert(") || strings.Contains(md, "display: none") {
		t.Fatalf("script/style contents leaked into markdown:\n%s", md)
	}
	for _, want := range []string{
		"# Platform Runbook",
		"## Architecture Overview",
		"| Service | SLA |",
		"| --- | --- |",
		"| Gateway | 99.95% |",
		"```go\nfunc hello() { return }\n```",
		"> **WARNING**",
		"- Item One",
		"> Quoted policy rule.",
	} {
		if !strings.Contains(md, want) {
			t.Errorf("expected markdown to contain %q, got:\n%s", want, md)
		}
	}
}

func TestConfluenceConnectorV1V2Pagination429IncrementalDeleteAndAtomicCursor(t *testing.T) {
	const testToken = "conf-super-secret-token-999"
	t.Setenv("TEST_CONFLUENCE_TOKEN", testToken)

	var mu sync.Mutex
	phase := 1
	var reqCount atomic.Int32
	var got429Retry atomic.Bool

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer "+testToken {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		n := reqCount.Add(1)
		// Trigger HTTP 429 on first request to verify Retry-After backoff!
		if n == 1 {
			got429Retry.Store(true)
			w.Header().Set("Retry-After", "0")
			w.WriteHeader(http.StatusTooManyRequests)
			_, _ = w.Write([]byte(`{"message":"rate limited"}`))
			return
		}

		mu.Lock()
		curPhase := phase
		mu.Unlock()

		switch r.URL.Path {
		// Cloud REST v2 endpoints
		case "/api/v2/spaces":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"results": []map[string]any{{"id": "space-42", "key": "ENG"}},
			})
		case "/api/v2/spaces/space-42/pages":
			cursor := r.URL.Query().Get("cursor")
			if curPhase == 1 {
				if cursor == "" {
					_ = json.NewEncoder(w).Encode(map[string]any{
						"results": []map[string]any{
							{
								"id":     "101",
								"status": "current",
								"title":  "Incident Playbook",
								"version": map[string]any{
									"number":    1,
									"createdAt": "2026-05-01T10:00:00Z",
								},
								"body": map[string]any{
									"storage": map[string]any{
										"value": "<p>Step 1: check alerts</p><table><tr><th>Tier</th><th>RTO</th></tr><tr><td>P0</td><td>15m</td></tr></table>",
									},
								},
								"_links": map[string]any{"webui": "/spaces/ENG/pages/101"},
							},
						},
						"_links": map[string]any{
							"next": "/api/v2/spaces/space-42/pages?body-format=storage&limit=1&status=current&cursor=page2",
						},
					})
				} else {
					_ = json.NewEncoder(w).Encode(map[string]any{
						"results": []map[string]any{
							{
								"id":     "102",
								"status": "current",
								"title":  "Legacy Page",
								"version": map[string]any{
									"number":    1,
									"createdAt": "2026-05-01T11:00:00Z",
								},
								"body": map[string]any{
									"storage": map[string]any{"value": "<p>Will be archived in phase 2</p>"},
								},
							},
						},
					})
				}
			} else {
				// Phase 2: page 101 updated to v2, page 102 archived/removed, page 103 added
				_ = json.NewEncoder(w).Encode(map[string]any{
					"results": []map[string]any{
						{
							"id":     "101",
							"status": "current",
							"title":  "Incident Playbook",
							"version": map[string]any{
								"number":    2,
								"createdAt": "2026-05-02T12:00:00Z",
							},
							"body": map[string]any{
								"storage": map[string]any{"value": "<p>Updated v2 runbook with ERR_CONF_900</p>"},
							},
						},
						{
							"id":     "103",
							"status": "current",
							"title":  "New Onboarding",
							"version": map[string]any{
								"number":    1,
								"createdAt": "2026-05-02T13:00:00Z",
							},
							"body": map[string]any{
								"storage": map[string]any{"value": "<p>Welcome aboard</p>"},
							},
						},
					},
				})
			}

		// Server/DC REST v1 endpoints
		case "/rest/api/content/search":
			cql := r.URL.Query().Get("cql")
			start := r.URL.Query().Get("start")
			if curPhase == 1 && start == "0" {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"start": 0, "limit": 1, "size": 1,
					"results": []map[string]any{
						{
							"id": "201", "status": "current", "title": "DC Policy",
							"version": map[string]any{"number": 3, "when": "2026-05-01T09:00:00Z"},
							"body":    map[string]any{"storage": map[string]any{"value": "<p>DC policy v3</p>"}},
						},
					},
					"_links": map[string]any{"next": "/rest/api/content/search?start=1&limit=1"},
				})
			} else if curPhase == 1 && start == "1" {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"start": 1, "limit": 1, "size": 1,
					"results": []map[string]any{
						{
							"id": "202", "status": "current", "title": "DC To Delete",
							"version": map[string]any{"number": 1, "when": "2026-05-01T09:30:00Z"},
							"body":    map[string]any{"storage": map[string]any{"value": "<p>To be removed</p>"}},
						},
					},
				})
			} else if curPhase == 1 {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"start": 2, "limit": 1, "size": 0,
					"results": []map[string]any{},
				})
			} else if start == "0" {
				// Incremental CQL MUST include lastModified filter
				if !strings.Contains(cql, "lastModified >=") {
					w.WriteHeader(http.StatusBadRequest)
					return
				}
				_ = json.NewEncoder(w).Encode(map[string]any{
					"start": 0, "limit": 1, "size": 1,
					"results": []map[string]any{
						{
							"id": "201", "status": "current", "title": "DC Policy",
							"version": map[string]any{"number": 4, "when": "2026-05-03T08:00:00Z"},
							"body":    map[string]any{"storage": map[string]any{"value": "<p>DC policy v4 updated</p>"}},
						},
					},
				})
			} else {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"start": 1, "limit": 1, "size": 0,
					"results": []map[string]any{},
				})
			}
		case "/rest/api/content":
			// Active IDs in phase 2: only 201 remains (202 was deleted/archived)
			if r.URL.Query().Get("start") == "0" {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"start": 0, "limit": 1, "size": 1,
					"results": []map[string]any{{"id": "201", "status": "current"}},
				})
			} else {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"start": 1, "limit": 1, "size": 0,
					"results": []map[string]any{},
				})
			}
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	store, _ := NewStateStore("")
	applier := newFakeApplier()
	reconciler := syncengine.NewReconciler(syncengine.NewMemoryEventBus(1), syncengine.NewIndexState(), applier)
	mgr := NewManager(store, reconciler)
	confAdapter := NewConfluenceConnector(srv.Client())
	confAdapter.RetryCfg = retryHTTPConfig{MaxRetries: 3, BaseBackoff: time.Millisecond, MaxDelay: 10 * time.Millisecond}
	mgr.Register(confAdapter)

	// --- Test Cloud v2 ---
	_, _, err := mgr.UpsertConnector(ConnectorConfig{
		ConnectorID: "conf-v2",
		Type:        ConnectorTypeConfluence,
		Name:        "Cloud v2",
		TenantID:    "acme-corp",
		KBID:        "conf-kb",
		ACLScopes:   []string{"engineering"},
		Enabled:     true,
		Settings: ConnectorSettings{
			BaseURL:   srv.URL,
			SpaceKey:  "ENG",
			APIMode:   "v2",
			AuthMode:  "bearer",
			TokenEnv:  "TEST_CONFLUENCE_TOKEN",
			PageLimit: 1,
		},
	})
	if err != nil {
		t.Fatalf("upsert conf-v2: %v", err)
	}

	run1, err := mgr.Sync(context.Background(), "acme-corp", "conf-v2", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("v2 sync 1 failed: %v", err)
	}
	if !got429Retry.Load() {
		t.Fatalf("expected HTTP 429 retry to execute")
	}
	if run1.UpsertedCount != 2 || run1.CursorAfter != "2026-05-01T11:00:00Z" {
		t.Fatalf("unexpected v2 run1: %+v", run1)
	}
	p101, ok := applier.Get("acme-corp", "confluence:conf-v2:101")
	if !ok || p101.Version != "v1" || !strings.Contains(p101.RawContent, "| Tier | RTO |") {
		t.Fatalf("unexpected p101 envelope: %+v", p101)
	}

	// Phase 2: simulate downstream failure -> cursor MUST NOT advance!
	mu.Lock()
	phase = 2
	mu.Unlock()
	applier.SetFail(true)
	failRun, err := mgr.Sync(context.Background(), "acme-corp", "conf-v2", SyncRequest{Mode: SyncModeIncremental})
	if err == nil || failRun.Status != "failed" {
		t.Fatalf("expected failure when downstream fails, got run=%+v err=%v", failRun, err)
	}
	if st := store.GetState("acme-corp", "conf-v2"); st.Cursor != "2026-05-01T11:00:00Z" {
		t.Fatalf("cursor must NOT advance on downstream failure; got %q", st.Cursor)
	}

	// Downstream recovers -> retry succeeds, updates 101 to v2, adds 103, deletes archived 102!
	applier.SetFail(false)
	run2, err := mgr.Sync(context.Background(), "acme-corp", "conf-v2", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("v2 retry sync failed: %v", err)
	}
	if run2.Status != "succeeded" || run2.CursorAfter != "2026-05-02T13:00:00Z" {
		t.Fatalf("unexpected v2 run2: %+v", run2)
	}
	if applier.Has("acme-corp", "confluence:conf-v2:102") {
		t.Fatalf("archived page 102 should have been deleted")
	}
	if !applier.Has("acme-corp", "confluence:conf-v2:103") {
		t.Fatalf("new page 103 should have been upserted")
	}
	p101v2, _ := applier.Get("acme-corp", "confluence:conf-v2:101")
	if p101v2.Version != "v2" || !strings.Contains(p101v2.RawContent, "ERR_CONF_900") {
		t.Fatalf("expected page 101 updated to v2, got %+v", p101v2)
	}

	// --- Test Server/DC v1 ---
	mu.Lock()
	phase = 1
	mu.Unlock()
	_, _, err = mgr.UpsertConnector(ConnectorConfig{
		ConnectorID: "conf-v1",
		Type:        ConnectorTypeConfluence,
		Name:        "Server v1",
		TenantID:    "acme-corp",
		KBID:        "conf-v1-kb",
		ACLScopes:   []string{"engineering"},
		Enabled:     true,
		Settings: ConnectorSettings{
			BaseURL:   srv.URL,
			SpaceKey:  "DC",
			APIMode:   "v1",
			AuthMode:  "bearer",
			TokenEnv:  "TEST_CONFLUENCE_TOKEN",
			PageLimit: 1,
		},
	})
	if err != nil {
		t.Fatalf("upsert conf-v1: %v", err)
	}
	v1Run1, err := mgr.Sync(context.Background(), "acme-corp", "conf-v1", SyncRequest{Mode: SyncModeIncremental})
	if err != nil || v1Run1.UpsertedCount != 2 {
		t.Fatalf("v1 run1 failed: run=%+v err=%v", v1Run1, err)
	}

	mu.Lock()
	phase = 2
	mu.Unlock()
	v1Run2, err := mgr.Sync(context.Background(), "acme-corp", "conf-v1", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("v1 run2 failed: %v", err)
	}
	if v1Run2.UpsertedCount != 1 || v1Run2.DeletedCount != 1 || v1Run2.CursorAfter != "2026-05-03T08:00:00Z" {
		t.Fatalf("expected 1 update + 1 delete in v1 incremental sync, got %+v", v1Run2)
	}
	if applier.Has("acme-corp", "confluence:conf-v1:202") {
		t.Fatalf("v1 deleted page 202 should be removed")
	}
}
