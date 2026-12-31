package syncengine

import (
	"context"
	"errors"
	"sort"
	"strings"
	"sync"
	"time"

	"know-ai/gateway-sync/internal/model"
)

// EngineApplier abstracts downstream Knowledge Engine write operations.
type EngineApplier interface {
	CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error
	DeleteDocument(ctx context.Context, tenantID, docID string) error
}

// IndexState tracks the last successfully synced content hash and version per (tenant_id, doc_id).
type IndexState struct {
	mu       sync.RWMutex
	docs     map[string]map[string]string // tenant_id -> doc_id -> content_hash
	versions map[string]map[string]string // tenant_id -> doc_id -> version
}

// NewIndexState creates an empty synced index state tracker.
func NewIndexState() *IndexState {
	return &IndexState{
		docs:     make(map[string]map[string]string),
		versions: make(map[string]map[string]string),
	}
}

func (s *IndexState) Put(tenantID, docID, contentHash string) {
	s.PutWithVersion(tenantID, docID, contentHash, "")
}

func (s *IndexState) PutWithVersion(tenantID, docID, contentHash, version string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.docs[tenantID] == nil {
		s.docs[tenantID] = make(map[string]string)
	}
	s.docs[tenantID][docID] = contentHash
	if version != "" {
		if s.versions[tenantID] == nil {
			s.versions[tenantID] = make(map[string]string)
		}
		s.versions[tenantID][docID] = version
	}
}

func (s *IndexState) Delete(tenantID, docID string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if m, ok := s.docs[tenantID]; ok {
		delete(m, docID)
	}
	if m, ok := s.versions[tenantID]; ok {
		delete(m, docID)
	}
}

func (s *IndexState) Get(tenantID, docID string) (string, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	m, ok := s.docs[tenantID]
	if !ok {
		return "", false
	}
	h, exists := m[docID]
	return h, exists
}

// GetVersion returns the last synced version string for (tenantID, docID) if recorded.
func (s *IndexState) GetVersion(tenantID, docID string) (string, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	m, ok := s.versions[tenantID]
	if !ok {
		return "", false
	}
	v, exists := m[docID]
	return v, exists
}

// Seed populates IndexState from persisted Knowledge Engine document summaries.
func (s *IndexState) Seed(docs []model.IndexedDocumentSummary) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	seeded := 0
	for _, d := range docs {
		tid := strings.TrimSpace(d.TenantID)
		did := strings.TrimSpace(d.DocID)
		hash := strings.TrimSpace(d.ContentHash)
		if tid == "" || did == "" || hash == "" {
			continue
		}
		if s.docs[tid] == nil {
			s.docs[tid] = make(map[string]string)
		}
		s.docs[tid][did] = hash
		if v := strings.TrimSpace(d.Version); v != "" {
			if s.versions[tid] == nil {
				s.versions[tid] = make(map[string]string)
			}
			s.versions[tid][did] = v
		}
		seeded++
	}
	return seeded
}

// Count returns total tracked documents across all tenants.
func (s *IndexState) Count() int {
	s.mu.RLock()
	defer s.mu.RUnlock()
	total := 0
	for _, m := range s.docs {
		total += len(m)
	}
	return total
}

// HydrateIndexState fetches persisted documents from Knowledge Engine with bounded retry/backoff
// and seeds IndexState so cold restarts do not treat persisted documents as MISSING.
func HydrateIndexState(
	ctx context.Context,
	state *IndexState,
	fetch func(ctx context.Context) ([]model.IndexedDocumentSummary, error),
	maxRetries int,
	baseBackoff time.Duration,
) (int, error) {
	if state == nil || fetch == nil {
		return 0, nil
	}
	if maxRetries <= 0 {
		maxRetries = 1
	}
	if baseBackoff < 0 {
		baseBackoff = 0
	}
	var lastErr error
	for attempt := 1; attempt <= maxRetries; attempt++ {
		docs, err := fetch(ctx)
		if err == nil {
			return state.Seed(docs), nil
		}
		lastErr = err
		if attempt >= maxRetries {
			break
		}
		delay := baseBackoff * time.Duration(attempt)
		if delay > 3*time.Second {
			delay = 3 * time.Second
		}
		if delay > 0 {
			select {
			case <-ctx.Done():
				return 0, ctx.Err()
			case <-time.After(delay):
			}
		}
	}
	return 0, lastErr
}

// Snapshot returns a deep copy of indexed doc_id -> content_hash for a tenant.
func (s *IndexState) Snapshot(tenantID string) map[string]string {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make(map[string]string)
	for docID, hash := range s.docs[tenantID] {
		out[docID] = hash
	}
	return out
}

// Reconciler executes incremental ingest/delete and inventory consistency reconciliation.
type Reconciler struct {
	bus     EventBus
	state   *IndexState
	applier EngineApplier
}

// NewReconciler wires an EventBus, synced IndexState, and downstream EngineApplier.
func NewReconciler(bus EventBus, state *IndexState, applier EngineApplier) *Reconciler {
	if state == nil {
		state = NewIndexState()
	}
	return &Reconciler{
		bus:     bus,
		state:   state,
		applier: applier,
	}
}

// IngestUpsert publishes an idempotent UPSERT event and applies it to the downstream engine.
func (r *Reconciler) IngestUpsert(ctx context.Context, env model.DocumentEnvelope) (published bool, applied int, err error) {
	if err := env.Validate(); err != nil {
		return false, 0, err
	}
	// If content changed relative to current synced state, clear stale dedup key for old hash
	if curHash, ok := r.state.Get(env.TenantID, env.DocID); ok && curHash != env.ContentHash {
		r.bus.ClearDedupForDoc(env.TenantID, env.DocID)
	}

	envCopy := env
	ev := model.SyncEvent{
		Op:          model.OpUpsert,
		DocID:       env.DocID,
		TenantID:    env.TenantID,
		ContentHash: env.ContentHash,
		Envelope:    &envCopy,
	}
	published, err = r.bus.Publish(ctx, ev)
	if err != nil {
		return false, 0, err
	}
	applied, failed, consumeErr := r.bus.Consume(ctx, r.applyEvent)
	if consumeErr != nil {
		return published, applied, consumeErr
	}
	if failed > 0 {
		return published, applied, errors.New("sync event failed downstream apply and was routed to DLQ")
	}
	return published, applied, nil
}

// IngestDelete publishes a DELETE event and propagates deletion to the downstream engine.
func (r *Reconciler) IngestDelete(ctx context.Context, tenantID, docID string) (published bool, applied int, err error) {
	if tenantID == "" || docID == "" {
		return false, 0, errors.New("tenant_id and doc_id are required")
	}
	r.bus.ClearDedupForDoc(tenantID, docID)
	ev := model.SyncEvent{
		Op:          model.OpDelete,
		DocID:       docID,
		TenantID:    tenantID,
		ContentHash: "deleted",
	}
	published, err = r.bus.Publish(ctx, ev)
	if err != nil {
		return false, 0, err
	}
	applied, failed, consumeErr := r.bus.Consume(ctx, r.applyEvent)
	if consumeErr != nil {
		return published, applied, consumeErr
	}
	if failed > 0 {
		return published, applied, errors.New("delete event failed downstream apply and was routed to DLQ")
	}
	// Free dedup entry after deletion completes so re-creating the doc later succeeds
	r.bus.ClearDedupForDoc(tenantID, docID)
	return published, applied, nil
}

// Reconcile diffs sourceInventory against synced IndexState for tenantID, emits compensating
// UPSERT/DELETE events, applies them, and guarantees 0 duplicate writes on repeat runs.
func (r *Reconciler) Reconcile(ctx context.Context, tenantID string, sourceInventory []model.DocumentEnvelope) (model.ReconcileReport, error) {
	report := model.ReconcileReport{
		TenantID:   tenantID,
		DriftItems: make([]model.DriftItem, 0),
	}
	if tenantID == "" {
		return report, errors.New("tenant_id is required for reconciliation")
	}

	sourceMap := make(map[string]model.DocumentEnvelope, len(sourceInventory))
	for _, raw := range sourceInventory {
		doc := raw
		if doc.TenantID == "" {
			doc.TenantID = tenantID
		}
		if doc.TenantID != tenantID {
			return report, errors.New("inventory document tenant_id does not match reconcile tenant_id")
		}
		if err := doc.Validate(); err != nil {
			return report, err
		}
		sourceMap[doc.DocID] = doc
	}

	indexedMap := r.state.Snapshot(tenantID)

	// Deterministic doc_id ordering
	sourceIDs := make([]string, 0, len(sourceMap))
	for id := range sourceMap {
		sourceIDs = append(sourceIDs, id)
	}
	sort.Strings(sourceIDs)

	for _, docID := range sourceIDs {
		doc := sourceMap[docID]
		indexedHash, exists := indexedMap[docID]
		if !exists {
			report.MissingCount++
			report.DriftItems = append(report.DriftItems, model.DriftItem{
				DocID:        docID,
				DriftType:    "MISSING",
				SourceHash:   doc.ContentHash,
				CompensateOp: model.OpUpsert,
			})
			r.bus.ClearDedupForDoc(tenantID, docID)
			docCopy := doc
			pub, err := r.bus.Publish(ctx, model.SyncEvent{
				Op:          model.OpUpsert,
				DocID:       docID,
				TenantID:    tenantID,
				ContentHash: doc.ContentHash,
				Envelope:    &docCopy,
			})
			if err != nil {
				return report, err
			}
			if pub {
				report.EventsEmitted++
			} else {
				report.DedupSkipped++
			}
		} else if indexedHash != doc.ContentHash {
			report.StaleCount++
			report.DriftItems = append(report.DriftItems, model.DriftItem{
				DocID:        docID,
				DriftType:    "STALE_HASH",
				SourceHash:   doc.ContentHash,
				IndexedHash:  indexedHash,
				CompensateOp: model.OpUpsert,
			})
			r.bus.ClearDedupForDoc(tenantID, docID)
			docCopy := doc
			pub, err := r.bus.Publish(ctx, model.SyncEvent{
				Op:          model.OpUpsert,
				DocID:       docID,
				TenantID:    tenantID,
				ContentHash: doc.ContentHash,
				Envelope:    &docCopy,
			})
			if err != nil {
				return report, err
			}
			if pub {
				report.EventsEmitted++
			} else {
				report.DedupSkipped++
			}
		} else {
			report.UnchangedCount++
		}
	}

	// Detect orphaned documents present in index but removed from source inventory
	indexedIDs := make([]string, 0, len(indexedMap))
	for id := range indexedMap {
		indexedIDs = append(indexedIDs, id)
	}
	sort.Strings(indexedIDs)

	for _, docID := range indexedIDs {
		if _, stillPresent := sourceMap[docID]; !stillPresent {
			report.DeletedCount++
			report.DriftItems = append(report.DriftItems, model.DriftItem{
				DocID:        docID,
				DriftType:    "ORPHAN_DELETE",
				IndexedHash:  indexedMap[docID],
				CompensateOp: model.OpDelete,
			})
			r.bus.ClearDedupForDoc(tenantID, docID)
			pub, err := r.bus.Publish(ctx, model.SyncEvent{
				Op:          model.OpDelete,
				DocID:       docID,
				TenantID:    tenantID,
				ContentHash: "deleted",
			})
			if err != nil {
				return report, err
			}
			if pub {
				report.EventsEmitted++
			} else {
				report.DedupSkipped++
			}
		}
	}

	applied, failed, err := r.bus.Consume(ctx, r.applyEvent)
	report.WritesApplied = applied
	report.DLQCount = failed
	// Clean dedup keys for deleted docs so future re-creation works cleanly
	for _, item := range report.DriftItems {
		if item.CompensateOp == model.OpDelete {
			r.bus.ClearDedupForDoc(tenantID, item.DocID)
		}
	}
	return report, err
}

func (r *Reconciler) applyEvent(ctx context.Context, ev model.SyncEvent) error {
	switch ev.Op {
	case model.OpUpsert, model.OpReindex:
		if ev.Envelope == nil {
			return errors.New("upsert/reindex event missing envelope")
		}
		if err := r.applier.CompileUpsert(ctx, *ev.Envelope); err != nil {
			return err
		}
		r.state.PutWithVersion(ev.TenantID, ev.DocID, ev.Envelope.ContentHash, ev.Envelope.Version)
		return nil
	case model.OpDelete:
		if err := r.applier.DeleteDocument(ctx, ev.TenantID, ev.DocID); err != nil {
			return err
		}
		r.state.Delete(ev.TenantID, ev.DocID)
		return nil
	default:
		return errors.New("unsupported sync operation")
	}
}
