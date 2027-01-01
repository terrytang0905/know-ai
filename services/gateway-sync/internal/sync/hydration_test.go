package syncengine

import (
	"context"
	"errors"
	"testing"
	"time"

	"know-ai/gateway-sync/internal/model"
)

type spyApplier struct {
	upserts int
	deletes int
}

func (s *spyApplier) CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error {
	s.upserts++
	return nil
}

func (s *spyApplier) DeleteDocument(ctx context.Context, tenantID, docID string) error {
	s.deletes++
	return nil
}

func TestHydrateIndexStateWithRetriesAndIdempotentReconcile(t *testing.T) {
	doc1 := model.DocumentEnvelope{
		DocID:       "doc-1",
		DocFamily:   "doc-1",
		Source:      "wiki",
		TenantID:    "acme-corp",
		ACLScopes:   []string{"engineering"},
		Version:     "v2.0",
		EffectiveAt: "2026-01-01T00:00:00Z",
		RawContent:  "# Policy\nAudit logs retained for 365 days.",
	}
	doc1.Normalize()
	doc2 := model.DocumentEnvelope{
		DocID:       "doc-2",
		DocFamily:   "doc-2",
		Source:      "wiki",
		TenantID:    "acme-corp",
		ACLScopes:   []string{"engineering"},
		Version:     "v1.5",
		EffectiveAt: "2026-02-01T00:00:00Z",
		RawContent:  "# HSM\nQuorum 3-of-5.",
	}
	doc2.Normalize()

	attempts := 0
	fetch := func(ctx context.Context) ([]model.IndexedDocumentSummary, error) {
		attempts++
		if attempts < 3 {
			return nil, errors.New("knowledge-engine warming up")
		}
		return []model.IndexedDocumentSummary{
			{DocID: doc1.DocID, TenantID: doc1.TenantID, KBID: "default", Source: "wiki", ContentHash: doc1.ContentHash, Version: doc1.Version},
			{DocID: doc2.DocID, TenantID: doc2.TenantID, KBID: "custom-kb", Source: "upload", ContentHash: doc2.ContentHash, Version: doc2.Version},
		}, nil
	}

	state := NewIndexState()
	seeded, err := HydrateIndexState(context.Background(), state, fetch, 5, 1*time.Millisecond)
	if err != nil {
		t.Fatalf("expected hydration to succeed after retries, got %v", err)
	}
	if attempts != 3 || seeded != 2 || state.Count() != 2 {
		t.Fatalf("unexpected hydration stats: attempts=%d seeded=%d count=%d", attempts, seeded, state.Count())
	}
	if v, ok := state.GetVersion("acme-corp", "doc-1"); !ok || v != "v2.0" {
		t.Fatalf("expected version v2.0 for doc-1, got %q (ok=%v)", v, ok)
	}
	if entry2, ok := state.GetEntry("acme-corp", "doc-2"); !ok || entry2.KBID != "custom-kb" || entry2.SourceSystem != "upload" {
		t.Fatalf("expected hydrated KBID/SourceSystem for doc-2, got %+v (ok=%v)", entry2, ok)
	}

	// Scoped reconcile for default/wiki immediately after cold-restart hydration MUST NOT delete custom-kb doc-2!
	applier := &spyApplier{}
	rec := NewReconciler(NewMemoryEventBus(2), state, applier)
	allowTrue := true
	report, err := rec.ReconcileWithOptions(
		context.Background(),
		"acme-corp",
		[]model.DocumentEnvelope{doc1},
		ReconcileOptions{
			KBID:              "default",
			SourceSystem:      "wiki",
			AllowOrphanDelete: &allowTrue,
		},
	)
	if err != nil {
		t.Fatalf("reconcile failed: %v", err)
	}
	if report.EventsEmitted != 0 || report.WritesApplied != 0 || report.UnchangedCount != 1 || report.DeletedCount != 0 || report.MissingCount != 0 {
		t.Fatalf("expected idempotent 0-event scoped reconcile after hydration, got %+v", report)
	}
	if applier.upserts != 0 || applier.deletes != 0 {
		t.Fatalf("expected 0 downstream writes, got upserts=%d deletes=%d", applier.upserts, applier.deletes)
	}
	if _, ok := state.Get("acme-corp", "doc-2"); !ok {
		t.Fatalf("hydrated custom-kb doc-2 was deleted by scoped default reconcile")
	}
}
