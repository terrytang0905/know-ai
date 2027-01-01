package syncengine

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"testing"

	"know-ai/gateway-sync/internal/model"
)

type fakeApplier struct {
	mu           sync.Mutex
	docs         map[string]model.DocumentEnvelope
	upsertCalls  int
	deleteCalls  int
	failDocID    string
	failAttempts int
}

func newFakeApplier() *fakeApplier {
	return &fakeApplier{docs: make(map[string]model.DocumentEnvelope)}
}

func (f *fakeApplier) CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.failDocID != "" && env.DocID == f.failDocID {
		f.failAttempts++
		return errors.New("simulated downstream failure")
	}
	f.upsertCalls++
	f.docs[env.TenantID+"|"+env.DocID] = env
	return nil
}

func (f *fakeApplier) DeleteDocument(ctx context.Context, tenantID, docID string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.deleteCalls++
	delete(f.docs, tenantID+"|"+docID)
	return nil
}

func makeEnv(tenant, id, content, ver string) model.DocumentEnvelope {
	e := model.DocumentEnvelope{
		DocID:       id,
		DocFamily:   id,
		Source:      "test",
		TenantID:    tenant,
		ACLScopes:   []string{"engineering"},
		Version:     ver,
		EffectiveAt: "2026-01-01T00:00:00Z",
		RawContent:  content,
	}
	e.Normalize()
	return e
}

func TestEventBusDedupOffsetAndDLQ(t *testing.T) {
	ctx := context.Background()
	bus := NewMemoryEventBus(2)

	ev := model.SyncEvent{
		Op:          model.OpUpsert,
		TenantID:    "t1",
		DocID:       "doc-1",
		ContentHash: "abc123",
	}
	pub1, err := bus.Publish(ctx, ev)
	if err != nil || !pub1 {
		t.Fatalf("first publish failed: pub=%v err=%v", pub1, err)
	}
	pub2, err := bus.Publish(ctx, ev)
	if err != nil || pub2 {
		t.Fatalf("expected duplicate publish to be skipped: pub=%v err=%v", pub2, err)
	}

	// Permanent error sends to DLQ after maxRetries=2
	attempts := 0
	applied, failed, err := bus.Consume(ctx, func(ctx context.Context, ev model.SyncEvent) error {
		attempts++
		return errors.New("downstream error")
	})
	if err != nil {
		t.Fatalf("consume returned unexpected err: %v", err)
	}
	if applied != 0 || failed != 1 || attempts != 2 {
		t.Fatalf("expected applied=0 failed=1 attempts=2, got %d/%d/%d", applied, failed, attempts)
	}
	if bus.Offset() != 1 || len(bus.DLQ()) != 1 {
		t.Fatalf("expected offset=1 dlq=1, got offset=%d dlq=%d", bus.Offset(), len(bus.DLQ()))
	}
	if bus.Stats().DedupSkipped != 1 {
		t.Fatalf("expected dedup_skipped=1, got %d", bus.Stats().DedupSkipped)
	}

	// Kafka stub returns clear offline error
	kStub := NewKafkaEventBusStub(KafkaConfig{Brokers: []string{"kafka:9092"}, SyncTopic: "know_ai.sync.events"})
	if _, err := kStub.Publish(ctx, ev); err == nil {
		t.Fatalf("expected Kafka stub to fail in offline Phase 1")
	}
}

func TestReconcilerDriftRepairAndIdempotentRepeat(t *testing.T) {
	ctx := context.Background()
	bus := NewMemoryEventBus(2)
	state := NewIndexState()
	applier := newFakeApplier()
	rec := NewReconciler(bus, state, applier)

	// Initial ingest of d1 and d2
	d1 := makeEnv("acme", "d1", "content-1", "v1.0")
	d2 := makeEnv("acme", "d2", "content-2", "v1.0")
	if _, _, err := rec.IngestUpsert(ctx, d1); err != nil {
		t.Fatalf("ingest d1: %v", err)
	}
	if _, _, err := rec.IngestUpsert(ctx, d2); err != nil {
		t.Fatalf("ingest d2: %v", err)
	}
	// Duplicate ingest of identical d1 must produce 0 extra writes
	pub, applied, err := rec.IngestUpsert(ctx, d1)
	if err != nil || pub || applied != 0 {
		t.Fatalf("expected dedup no-op on repeat ingest, got pub=%v applied=%d err=%v", pub, applied, err)
	}

	// Source inventory now has: d1 updated (STALE_HASH), d2 removed (ORPHAN_DELETE), d3 added (MISSING)
	d1v2 := makeEnv("acme", "d1", "content-1-updated", "v1.1")
	d3 := makeEnv("acme", "d3", "content-3", "v1.0")
	inventory := []model.DocumentEnvelope{d1v2, d3}

	rep1, err := rec.Reconcile(ctx, "acme", inventory)
	if err != nil {
		t.Fatalf("reconcile 1 failed: %v", err)
	}
	if rep1.MissingCount != 1 || rep1.StaleCount != 1 || rep1.DeletedCount != 1 || rep1.UnchangedCount != 0 {
		t.Fatalf("unexpected drift counts: %+v", rep1)
	}
	if rep1.EventsEmitted != 3 || rep1.WritesApplied != 3 || rep1.DLQCount != 0 {
		t.Fatalf("unexpected reconcile 1 apply counts: %+v", rep1)
	}

	// Second reconcile on unchanged inventory MUST produce 0 events & 0 writes!
	writesBefore := applier.upsertCalls + applier.deleteCalls
	rep2, err := rec.Reconcile(ctx, "acme", inventory)
	if err != nil {
		t.Fatalf("reconcile 2 failed: %v", err)
	}
	writesAfter := applier.upsertCalls + applier.deleteCalls
	if rep2.EventsEmitted != 0 || rep2.WritesApplied != 0 || rep2.UnchangedCount != 2 || writesAfter != writesBefore {
		t.Fatalf("expected zero duplicate writes on repeat reconcile, got rep=%+v writesBefore=%d writesAfter=%d", rep2, writesBefore, writesAfter)
	}

	// Delete propagation + re-creation with identical content succeeds
	if _, appliedDel, err := rec.IngestDelete(ctx, "acme", "d3"); err != nil || appliedDel != 1 {
		t.Fatalf("delete d3 failed: applied=%d err=%v", appliedDel, err)
	}
	if _, exists := state.Get("acme", "d3"); exists {
		t.Fatalf("expected d3 removed from index state")
	}
	if pubRe, appliedRe, err := rec.IngestUpsert(ctx, d3); err != nil || !pubRe || appliedRe != 1 {
		t.Fatalf("re-creating deleted doc failed: pub=%v applied=%d err=%v", pubRe, appliedRe, err)
	}
}

func TestReconcilerConcurrentSafetyRace(t *testing.T) {
	ctx := context.Background()
	bus := NewMemoryEventBus(2)
	state := NewIndexState()
	applier := newFakeApplier()
	rec := NewReconciler(bus, state, applier)

	var wg sync.WaitGroup
	for i := 0; i < 16; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			env := makeEnv("acme", fmt.Sprintf("doc-%d", idx), fmt.Sprintf("body-%d", idx), "v1.0")
			if _, _, err := rec.IngestUpsert(ctx, env); err != nil {
				t.Errorf("concurrent ingest %d failed: %v", idx, err)
			}
		}(i)
	}
	wg.Wait()

	snap := state.Snapshot("acme")
	if len(snap) != 16 {
		t.Fatalf("expected 16 docs in state, got %d", len(snap))
	}
}

func TestScopedReconcileProtectsCustomKBAndNonSampleSources(t *testing.T) {
	ctx := context.Background()
	bus := NewMemoryEventBus(2)
	state := NewIndexState()
	applier := newFakeApplier()
	rec := NewReconciler(bus, state, applier)

	// Sample docs in default KB from confluence & policy-portal
	s1 := makeEnv("acme-corp", "sample-1", "sample content 1", "v1.0")
	s1.KBID = "default"
	s1.Source = "confluence"
	s1.ContentHash = ""
	s1.Normalize()

	s2 := makeEnv("acme-corp", "sample-2", "sample content 2", "v1.0")
	s2.KBID = "default"
	s2.Source = "policy-portal"
	s2.ContentHash = ""
	s2.Normalize()

	// Non-sample user upload in a custom KB
	customDoc := makeEnv("acme-corp", "custom-kb-doc", "user custom knowledge", "v1.0")
	customDoc.KBID = "custom-kb"
	customDoc.Source = "upload"
	customDoc.ContentHash = ""
	customDoc.Normalize()

	// Non-sample manual upload inside the default KB
	manualDefaultDoc := makeEnv("acme-corp", "manual-default-doc", "manual upload in default kb", "v1.0")
	manualDefaultDoc.KBID = "default"
	manualDefaultDoc.Source = "upload"
	manualDefaultDoc.ContentHash = ""
	manualDefaultDoc.Normalize()

	for _, doc := range []model.DocumentEnvelope{s1, s2, customDoc, manualDefaultDoc} {
		if _, _, err := rec.IngestUpsert(ctx, doc); err != nil {
			t.Fatalf("ingest %s failed: %v", doc.DocID, err)
		}
	}

	allowTrue := true
	allowFalse := false
	scopeOpts := ReconcileOptions{
		KBID:              "default",
		SourceSystems:     []string{"confluence", "policy-portal"},
		AllowOrphanDelete: &allowTrue,
	}

	// Double reconcile of sample inventory MUST NOT delete custom-kb-doc or manual-default-doc
	rep1, err := rec.ReconcileWithOptions(ctx, "acme-corp", []model.DocumentEnvelope{s1, s2}, scopeOpts)
	if err != nil {
		t.Fatalf("scoped reconcile pass 1 failed: %v", err)
	}
	if rep1.DeletedCount != 0 || rep1.EventsEmitted != 0 || rep1.UnchangedCount != 2 {
		t.Fatalf("unexpected pass 1 report: %+v", rep1)
	}
	rep2, err := rec.ReconcileWithOptions(ctx, "acme-corp", []model.DocumentEnvelope{s1, s2}, scopeOpts)
	if err != nil {
		t.Fatalf("scoped reconcile pass 2 failed: %v", err)
	}
	if rep2.DeletedCount != 0 || rep2.EventsEmitted != 0 || rep2.WritesApplied != 0 {
		t.Fatalf("unexpected pass 2 report: %+v", rep2)
	}
	if _, ok := state.Get("acme-corp", "custom-kb-doc"); !ok {
		t.Fatalf("custom-kb-doc was erroneously deleted by sample reconcile")
	}
	if _, ok := state.Get("acme-corp", "manual-default-doc"); !ok {
		t.Fatalf("manual-default-doc was erroneously deleted by sample reconcile")
	}

	// Partial inventory with allow_orphan_delete=false MUST NOT delete even in-scope s2
	repNoDel, err := rec.ReconcileWithOptions(ctx, "acme-corp", []model.DocumentEnvelope{s1}, ReconcileOptions{
		KBID:              "default",
		SourceSystems:     []string{"confluence", "policy-portal"},
		AllowOrphanDelete: &allowFalse,
	})
	if err != nil {
		t.Fatalf("allow_orphan_delete=false reconcile failed: %v", err)
	}
	if repNoDel.DeletedCount != 0 || repNoDel.EventsEmitted != 0 {
		t.Fatalf("expected 0 deletes when allow_orphan_delete=false, got %+v", repNoDel)
	}
	if _, ok := state.Get("acme-corp", "sample-2"); !ok {
		t.Fatalf("sample-2 must remain when allow_orphan_delete=false")
	}

	// Removing in-scope sample-2 with allow_orphan_delete=true MUST delete ONLY sample-2
	repDel, err := rec.ReconcileWithOptions(ctx, "acme-corp", []model.DocumentEnvelope{s1}, scopeOpts)
	if err != nil {
		t.Fatalf("in-scope orphan delete reconcile failed: %v", err)
	}
	if repDel.DeletedCount != 1 || repDel.WritesApplied != 1 {
		t.Fatalf("expected exactly 1 in-scope orphan delete, got %+v", repDel)
	}
	if _, ok := state.Get("acme-corp", "sample-2"); ok {
		t.Fatalf("expected sample-2 deleted")
	}
	if _, ok := state.Get("acme-corp", "custom-kb-doc"); !ok {
		t.Fatalf("custom-kb-doc must still exist after in-scope sample delete")
	}
	if _, ok := state.Get("acme-corp", "manual-default-doc"); !ok {
		t.Fatalf("manual-default-doc must still exist after in-scope sample delete")
	}
}

func TestReconcileDetectsMetadataOnlyExpiresAtChange(t *testing.T) {
	ctx := context.Background()
	bus := NewMemoryEventBus(2)
	state := NewIndexState()
	applier := newFakeApplier()
	rec := NewReconciler(bus, state, applier)

	doc := makeEnv("acme", "pol-waiver", "# Waiver\nTemporary exception.", "v1.0")
	if _, _, err := rec.IngestUpsert(ctx, doc); err != nil {
		t.Fatalf("initial ingest failed: %v", err)
	}

	// Mutate ONLY expires_at without changing raw_content, version, or acl_scopes
	expired := "2026-05-01T00:00:00Z"
	updated := doc
	updated.ExpiresAt = &expired
	updated.ContentHash = ""
	updated.Normalize()

	if updated.ContentHash == doc.ContentHash {
		t.Fatalf("expected expires_at change to alter content hash")
	}

	rep, err := rec.Reconcile(ctx, "acme", []model.DocumentEnvelope{updated})
	if err != nil {
		t.Fatalf("reconcile after expires_at mutation failed: %v", err)
	}
	if rep.StaleCount != 1 || rep.UnchangedCount != 0 || rep.WritesApplied != 1 {
		t.Fatalf("expected expires_at mutation to trigger STALE_HASH resync, got %+v", rep)
	}
	if got := applier.docs["acme|pol-waiver"]; got.ExpiresAt == nil || *got.ExpiresAt != expired {
		t.Fatalf("expected downstream applier to receive updated expires_at=%s, got %+v", expired, got.ExpiresAt)
	}
}

func TestReconcilerCrossTenantSameDocIDIsolation(t *testing.T) {
	ctx := context.Background()
	bus := NewMemoryEventBus(2)
	state := NewIndexState()
	applier := newFakeApplier()
	rec := NewReconciler(bus, state, applier)

	docA := makeEnv("tenant-a", "shared-handbook", "# Tenant A Handbook\nAlpha rule.", "v1.0")
	docB := makeEnv("tenant-b", "shared-handbook", "# Tenant B Handbook\nBeta rule.", "v1.0")

	pubA, appA, err := rec.IngestUpsert(ctx, docA)
	if err != nil || !pubA || appA != 1 {
		t.Fatalf("ingest tenant-a failed: pub=%v app=%d err=%v", pubA, appA, err)
	}
	pubB, appB, err := rec.IngestUpsert(ctx, docB)
	if err != nil || !pubB || appB != 1 {
		t.Fatalf("ingest tenant-b failed: pub=%v app=%d err=%v", pubB, appB, err)
	}
	if state.Count() != 2 {
		t.Fatalf("expected 2 tracked docs across tenants, got %d", state.Count())
	}

	// Delete tenant-a's doc must not affect tenant-b
	if _, delApp, err := rec.IngestDelete(ctx, "tenant-a", "shared-handbook"); err != nil || delApp != 1 {
		t.Fatalf("delete tenant-a failed: applied=%d err=%v", delApp, err)
	}
	if _, ok := state.Get("tenant-a", "shared-handbook"); ok {
		t.Fatalf("expected tenant-a doc deleted")
	}
	if _, ok := state.Get("tenant-b", "shared-handbook"); !ok {
		t.Fatalf("expected tenant-b doc unaffected")
	}
}
