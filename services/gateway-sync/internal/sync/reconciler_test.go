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
