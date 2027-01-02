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

func TestFeishuBlocksToMarkdownAllBlockTypesAndTable(t *testing.T) {
	blocks := []FeishuBlock{
		{
			BlockID:   "blk_root",
			BlockType: FeishuBlockPage,
			Children:  []string{"blk_h2", "blk_txt", "blk_bul", "blk_ord", "blk_todo", "blk_code", "blk_quote", "blk_callout", "blk_div", "blk_tbl"},
			Page:      &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Feishu Architecture"}}}},
		},
		{
			BlockID:   "blk_h2",
			ParentID:  "blk_root",
			BlockType: FeishuBlockHeading2,
			Heading2:  &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Core Guarantees"}}}},
		},
		{
			BlockID:   "blk_txt",
			ParentID:  "blk_root",
			BlockType: FeishuBlockText,
			Text: &FeishuTextBody{Elements: []FeishuElement{
				{TextRun: &FeishuTextRun{Content: "Enforces ", TextElementStyle: nil}},
				{TextRun: &FeishuTextRun{Content: "RBAC", TextElementStyle: &FeishuTextElemStyle{Bold: true}}},
				{TextRun: &FeishuTextRun{Content: " with "}},
				{TextRun: &FeishuTextRun{Content: "ERR_FEISHU_403", TextElementStyle: &FeishuTextElemStyle{InlineCode: true}}},
			}},
		},
		{
			BlockID:   "blk_bul",
			ParentID:  "blk_root",
			BlockType: FeishuBlockBullet,
			Bullet:    &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Bullet item"}}}},
		},
		{
			BlockID:   "blk_ord",
			ParentID:  "blk_root",
			BlockType: FeishuBlockOrdered,
			Ordered:   &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Ordered step"}}}},
		},
		{
			BlockID:   "blk_todo",
			ParentID:  "blk_root",
			BlockType: FeishuBlockTodo,
			Todo: &FeishuTextBody{
				Style:    &FeishuBlockStyle{Done: true},
				Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Completed task"}}},
			},
		},
		{
			BlockID:   "blk_code",
			ParentID:  "blk_root",
			BlockType: FeishuBlockCode,
			Code: &FeishuTextBody{
				Style:    &FeishuBlockStyle{Language: 22},
				Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "fmt.Println(\"ok\")"}}},
			},
		},
		{
			BlockID:   "blk_quote",
			ParentID:  "blk_root",
			BlockType: FeishuBlockQuote,
			Quote:     &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Important citation"}}}},
		},
		{
			BlockID:   "blk_callout",
			ParentID:  "blk_root",
			BlockType: FeishuBlockCallout,
			Children:  []string{"blk_callout_txt"},
		},
		{
			BlockID:   "blk_callout_txt",
			ParentID:  "blk_callout",
			BlockType: FeishuBlockText,
			Text:      &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Zero plaintext secrets."}}}},
		},
		{
			BlockID:   "blk_div",
			ParentID:  "blk_root",
			BlockType: FeishuBlockDivider,
		},
		{
			BlockID:   "blk_tbl",
			ParentID:  "blk_root",
			BlockType: FeishuBlockTable,
			Table: &FeishuTableBody{
				Property: &FeishuTableProperty{RowSize: 2, ColumnSize: 2},
				Cells:    []string{"c_00", "c_01", "c_10", "c_11"},
			},
		},
		{BlockID: "c_00", ParentID: "blk_tbl", BlockType: FeishuBlockTableCell, Children: []string{"ct_00"}},
		{BlockID: "c_01", ParentID: "blk_tbl", BlockType: FeishuBlockTableCell, Children: []string{"ct_01"}},
		{BlockID: "c_10", ParentID: "blk_tbl", BlockType: FeishuBlockTableCell, Children: []string{"ct_10"}},
		{BlockID: "c_11", ParentID: "blk_tbl", BlockType: FeishuBlockTableCell, Children: []string{"ct_11"}},
		{BlockID: "ct_00", ParentID: "c_00", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Module"}}}}},
		{BlockID: "ct_01", ParentID: "c_01", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Owner"}}}}},
		{BlockID: "ct_10", ParentID: "c_10", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Sync"}}}}},
		{BlockID: "ct_11", ParentID: "c_11", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Platform"}}}}},
	}

	md := FeishuBlocksToMarkdown("Fallback", blocks)
	for _, want := range []string{
		"# Feishu Architecture",
		"## Core Guarantees",
		"Enforces **RBAC** with `ERR_FEISHU_403`",
		"- Bullet item",
		"1. Ordered step",
		"- [x] Completed task",
		"```go\nfmt.Println(\"ok\")\n```",
		"> Important citation",
		"> **NOTE**: Zero plaintext secrets.",
		"---",
		"| Module | Owner |",
		"| --- | --- |",
		"| Sync | Platform |",
	} {
		if !strings.Contains(md, want) {
			t.Errorf("expected markdown to contain %q, got:\n%s", want, md)
		}
	}
}

func TestFeishuConnectorTokenCacheRecursiveWikiSkipUnchangedDeleteAndAtomicCursor(t *testing.T) {
	t.Setenv("TEST_FEISHU_APP_ID", "cli_test_app_123")
	t.Setenv("TEST_FEISHU_APP_SECRET", "sec_test_secret_456")

	var mu sync.Mutex
	phase := 1
	var tokenCalls atomic.Int32
	blockCalls := make(map[string]int)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/open-apis/auth/v3/tenant_access_token/internal" {
			tokenCalls.Add(1)
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["app_id"] != "cli_test_app_123" || body["app_secret"] != "sec_test_secret_456" {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code":                0,
				"msg":                 "ok",
				"tenant_access_token": "t-feishu-cached-token",
				"expire":              7200,
			})
			return
		}

		if r.Header.Get("Authorization") != "Bearer t-feishu-cached-token" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}

		mu.Lock()
		curPhase := phase
		mu.Unlock()

		switch r.URL.Path {
		case "/open-apis/wiki/v2/spaces/space_100/nodes":
			parent := r.URL.Query().Get("parent_node_token")
			pageToken := r.URL.Query().Get("page_token")
			if curPhase == 1 {
				if parent == "" && pageToken == "" {
					_ = json.NewEncoder(w).Encode(map[string]any{
						"code": 0,
						"data": map[string]any{
							"has_more":   true,
							"page_token": "p2",
							"items": []map[string]any{
								{
									"node_token":    "node_root_1",
									"obj_token":     "dox_1",
									"obj_type":      "docx",
									"title":         "Engineering Handbook",
									"obj_edit_time": "1714521600",
									"has_child":     true,
								},
							},
						},
					})
				} else if parent == "" && pageToken == "p2" {
					_ = json.NewEncoder(w).Encode(map[string]any{
						"code": 0,
						"data": map[string]any{
							"has_more": false,
							"items": []map[string]any{
								{
									"node_token":    "node_root_2",
									"obj_token":     "dox_2",
									"obj_type":      "docx",
									"title":         "Deprecated Draft",
									"obj_edit_time": "1714525200",
									"has_child":     false,
								},
							},
						},
					})
				} else if parent == "node_root_1" {
					_ = json.NewEncoder(w).Encode(map[string]any{
						"code": 0,
						"data": map[string]any{
							"has_more": false,
							"items": []map[string]any{
								{
									"node_token":    "node_child_1",
									"obj_token":     "dox_child",
									"obj_type":      "docx",
									"title":         "Child Runbook",
									"obj_edit_time": "1714528800",
									"has_child":     false,
								},
							},
						},
					})
				}
			} else {
				// Phase 2: dox_1 UNCHANGED (same edit_time), dox_child UPDATED, dox_2 REMOVED
				if parent == "" {
					_ = json.NewEncoder(w).Encode(map[string]any{
						"code": 0,
						"data": map[string]any{
							"has_more": false,
							"items": []map[string]any{
								{
									"node_token":    "node_root_1",
									"obj_token":     "dox_1",
									"obj_type":      "docx",
									"title":         "Engineering Handbook",
									"obj_edit_time": "1714521600", // UNCHANGED
									"has_child":     true,
								},
							},
						},
					})
				} else if parent == "node_root_1" {
					_ = json.NewEncoder(w).Encode(map[string]any{
						"code": 0,
						"data": map[string]any{
							"has_more": false,
							"items": []map[string]any{
								{
									"node_token":    "node_child_1",
									"obj_token":     "dox_child",
									"obj_type":      "docx",
									"title":         "Child Runbook",
									"obj_edit_time": "1714615200", // UPDATED
									"has_child":     false,
								},
							},
						},
					})
				}
			}

		case "/open-apis/docx/v1/documents/dox_1":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0,
				"data": map[string]any{"document": map[string]any{"document_id": "dox_1", "revision_id": 5, "title": "Engineering Handbook"}},
			})
		case "/open-apis/docx/v1/documents/dox_2":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0,
				"data": map[string]any{"document": map[string]any{"document_id": "dox_2", "revision_id": 1, "title": "Deprecated Draft"}},
			})
		case "/open-apis/docx/v1/documents/dox_child":
			rev := 2
			if curPhase == 2 {
				rev = 3
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0,
				"data": map[string]any{"document": map[string]any{"document_id": "dox_child", "revision_id": rev, "title": "Child Runbook"}},
			})

		case "/open-apis/docx/v1/documents/dox_1/blocks",
			"/open-apis/docx/v1/documents/dox_2/blocks",
			"/open-apis/docx/v1/documents/dox_child/blocks":
			parts := strings.Split(r.URL.Path, "/")
			docID := parts[5]
			mu.Lock()
			blockCalls[docID]++
			mu.Unlock()

			pt := r.URL.Query().Get("page_token")
			if docID == "dox_child" && pt == "" {
				// Paginated blocks response (2 pages)
				_ = json.NewEncoder(w).Encode(map[string]any{
					"code": 0,
					"data": map[string]any{
						"has_more":   true,
						"page_token": "b2",
						"items": []FeishuBlock{
							{
								BlockID: "p1", BlockType: FeishuBlockPage, Children: []string{"t1", "tbl1"},
								Page: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Child Runbook"}}}},
							},
							{
								BlockID: "t1", ParentID: "p1", BlockType: FeishuBlockText,
								Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Revision phase=" + string(rune('0'+curPhase))}}}},
							},
						},
					},
				})
				return
			}
			if docID == "dox_child" && pt == "b2" {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"code": 0,
					"data": map[string]any{
						"has_more": false,
						"items": []FeishuBlock{
							{
								BlockID: "tbl1", ParentID: "p1", BlockType: FeishuBlockTable,
								Table: &FeishuTableBody{Property: &FeishuTableProperty{RowSize: 2, ColumnSize: 2}, Cells: []string{"c1", "c2", "c3", "c4"}},
							},
							{BlockID: "c1", ParentID: "tbl1", BlockType: FeishuBlockTableCell, Children: []string{"x1"}},
							{BlockID: "c2", ParentID: "tbl1", BlockType: FeishuBlockTableCell, Children: []string{"x2"}},
							{BlockID: "c3", ParentID: "tbl1", BlockType: FeishuBlockTableCell, Children: []string{"x3"}},
							{BlockID: "c4", ParentID: "tbl1", BlockType: FeishuBlockTableCell, Children: []string{"x4"}},
							{BlockID: "x1", ParentID: "c1", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Key"}}}}},
							{BlockID: "x2", ParentID: "c2", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Val"}}}}},
							{BlockID: "x3", ParentID: "c3", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "RPO"}}}}},
							{BlockID: "x4", ParentID: "c4", BlockType: FeishuBlockText, Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "5m"}}}}},
						},
					},
				})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"code": 0,
				"data": map[string]any{
					"has_more": false,
					"items": []FeishuBlock{
						{
							BlockID: "p1", BlockType: FeishuBlockPage, Children: []string{"t1"},
							Page: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: docID}}}},
						},
						{
							BlockID: "t1", ParentID: "p1", BlockType: FeishuBlockText,
							Text: &FeishuTextBody{Elements: []FeishuElement{{TextRun: &FeishuTextRun{Content: "Body for " + docID}}}},
						},
					},
				},
			})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	store, _ := NewStateStore("")
	applier := newFakeApplier()
	reconciler := syncengine.NewReconciler(syncengine.NewMemoryEventBus(1), syncengine.NewIndexState(), applier)
	mgr := NewManager(store, reconciler)
	fsAdapter := NewFeishuConnector(srv.Client())
	fsAdapter.RetryCfg = retryHTTPConfig{MaxRetries: 2, BaseBackoff: time.Millisecond, MaxDelay: 10 * time.Millisecond}
	mgr.Register(fsAdapter)

	_, _, err := mgr.UpsertConnector(ConnectorConfig{
		ConnectorID: "fs-wiki",
		Type:        ConnectorTypeFeishu,
		Name:        "Feishu Eng Wiki",
		TenantID:    "acme-corp",
		KBID:        "feishu-kb",
		ACLScopes:   []string{"engineering"},
		Enabled:     true,
		Settings: ConnectorSettings{
			BaseURL:      srv.URL,
			AppIDEnv:     "TEST_FEISHU_APP_ID",
			AppSecretEnv: "TEST_FEISHU_APP_SECRET",
			SpaceID:      "space_100",
			PageSize:     20,
		},
	})
	if err != nil {
		t.Fatalf("upsert fs-wiki: %v", err)
	}

	// 1. Initial sync fetches root + paginated root + recursive child (3 docs total)
	run1, err := mgr.Sync(context.Background(), "acme-corp", "fs-wiki", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("feishu sync 1 failed: %v", err)
	}
	if run1.UpsertedCount != 3 || run1.CursorAfter != "1714528800" {
		t.Fatalf("unexpected run1: %+v", run1)
	}
	childDoc, ok := applier.Get("acme-corp", "feishu:fs-wiki:dox_child")
	if !ok || childDoc.Version != "rev-2" || !strings.Contains(childDoc.RawContent, "| Key | Val |") {
		t.Fatalf("unexpected child doc: %+v", childDoc)
	}
	if tokenCalls.Load() != 1 {
		t.Fatalf("expected exactly 1 tenant_access_token call, got %d", tokenCalls.Load())
	}

	mu.Lock()
	dox1CallsAfterRun1 := blockCalls["dox_1"]
	phase = 2
	mu.Unlock()

	// 2. Simulate downstream failure -> cursor MUST NOT advance!
	applier.SetFail(true)
	failRun, err := mgr.Sync(context.Background(), "acme-corp", "fs-wiki", SyncRequest{Mode: SyncModeIncremental})
	if err == nil || failRun.Status != "failed" {
		t.Fatalf("expected failure when downstream fails, got run=%+v err=%v", failRun, err)
	}
	if st := store.GetState("acme-corp", "fs-wiki"); st.Cursor != "1714528800" {
		t.Fatalf("cursor must NOT advance on downstream failure; got %q", st.Cursor)
	}

	// 3. Downstream recovers -> retry succeeds, skips dox_1 blocks fetch (0 redundant calls!), updates dox_child, deletes dox_2!
	applier.SetFail(false)
	run2, err := mgr.Sync(context.Background(), "acme-corp", "fs-wiki", SyncRequest{Mode: SyncModeIncremental})
	if err != nil {
		t.Fatalf("feishu sync 2 failed: %v", err)
	}
	if run2.Status != "succeeded" || run2.UpsertedCount != 1 || run2.DeletedCount != 1 || run2.UnchangedCount != 1 {
		t.Fatalf("expected 1 upsert + 1 delete + 1 unchanged, got %+v", run2)
	}
	if run2.CursorAfter != "1714615200" {
		t.Fatalf("expected cursor 1714615200, got %q", run2.CursorAfter)
	}
	// Token cache reused across all syncs!
	if tokenCalls.Load() != 1 {
		t.Fatalf("expected tenant_access_token cache reuse (1 call total), got %d", tokenCalls.Load())
	}
	mu.Lock()
	dox1CallsAfterRun2 := blockCalls["dox_1"]
	mu.Unlock()
	if dox1CallsAfterRun2 != dox1CallsAfterRun1 {
		t.Fatalf("expected ZERO redundant /blocks calls for unchanged dox_1; before=%d after=%d", dox1CallsAfterRun1, dox1CallsAfterRun2)
	}
	if applier.Has("acme-corp", "feishu:fs-wiki:dox_2") {
		t.Fatalf("removed wiki node dox_2 should be deleted")
	}
	childDocV3, _ := applier.Get("acme-corp", "feishu:fs-wiki:dox_child")
	if childDocV3.Version != "rev-3" {
		t.Fatalf("expected dox_child updated to rev-3, got %q", childDocV3.Version)
	}
}
