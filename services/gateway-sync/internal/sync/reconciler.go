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

// IndexEntry stores last synced document fingerprint and ownership metadata per (tenant_id, doc_id).
type IndexEntry struct {
	ContentHash  string
	Version      string
	KBID         string
	SourceSystem string
}

// IndexState tracks the last successfully synced content hash, version, KB, and source per (tenant_id, doc_id).
type IndexState struct {
	mu      sync.RWMutex
	entries map[string]map[string]IndexEntry // tenant_id -> doc_id -> IndexEntry
}

// NewIndexState creates an empty synced index state tracker.
func NewIndexState() *IndexState {
	return &IndexState{
		entries: make(map[string]map[string]IndexEntry),
	}
}

func normalizeKB(kbID string) string {
	kbID = strings.TrimSpace(kbID)
	if kbID == "" {
		return "default"
	}
	return kbID
}

func (s *IndexState) Put(tenantID, docID, contentHash string) {
	s.PutEntry(tenantID, docID, IndexEntry{
		ContentHash: contentHash,
		KBID:        "default",
	})
}

func (s *IndexState) PutWithVersion(tenantID, docID, contentHash, version string) {
	s.PutEntry(tenantID, docID, IndexEntry{
		ContentHash: contentHash,
		Version:     version,
		KBID:        "default",
	})
}

func (s *IndexState) PutEntry(tenantID, docID string, entry IndexEntry) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.entries[tenantID] == nil {
		s.entries[tenantID] = make(map[string]IndexEntry)
	}
	prev, existed := s.entries[tenantID][docID]
	entry.ContentHash = strings.TrimSpace(entry.ContentHash)
	entry.Version = strings.TrimSpace(entry.Version)
	if entry.Version == "" && existed {
		entry.Version = prev.Version
	}
	entry.KBID = normalizeKB(entry.KBID)
	entry.SourceSystem = strings.TrimSpace(entry.SourceSystem)
	if entry.SourceSystem == "" && existed {
		entry.SourceSystem = prev.SourceSystem
	}
	s.entries[tenantID][docID] = entry
}

func (s *IndexState) Delete(tenantID, docID string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if m, ok := s.entries[tenantID]; ok {
		delete(m, docID)
	}
}

func (s *IndexState) Get(tenantID, docID string) (string, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	m, ok := s.entries[tenantID]
	if !ok {
		return "", false
	}
	entry, exists := m[docID]
	if !exists {
		return "", false
	}
	return entry.ContentHash, true
}

// GetEntry returns full tracked metadata for (tenantID, docID) if recorded.
func (s *IndexState) GetEntry(tenantID, docID string) (IndexEntry, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	m, ok := s.entries[tenantID]
	if !ok {
		return IndexEntry{}, false
	}
	entry, exists := m[docID]
	return entry, exists
}

// GetVersion returns the last synced version string for (tenantID, docID) if recorded.
func (s *IndexState) GetVersion(tenantID, docID string) (string, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	m, ok := s.entries[tenantID]
	if !ok {
		return "", false
	}
	entry, exists := m[docID]
	if !exists || entry.Version == "" {
		return "", false
	}
	return entry.Version, true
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
		if s.entries[tid] == nil {
			s.entries[tid] = make(map[string]IndexEntry)
		}
		s.entries[tid][did] = IndexEntry{
			ContentHash:  hash,
			Version:      strings.TrimSpace(d.Version),
			KBID:         normalizeKB(d.KBID),
			SourceSystem: strings.TrimSpace(d.Source),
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
	for _, m := range s.entries {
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
	out := make(map[string]string, len(s.entries[tenantID]))
	for docID, entry := range s.entries[tenantID] {
		out[docID] = entry.ContentHash
	}
	return out
}

// SnapshotEntries returns a deep copy of indexed doc_id -> IndexEntry for a tenant.
func (s *IndexState) SnapshotEntries(tenantID string) map[string]IndexEntry {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make(map[string]IndexEntry, len(s.entries[tenantID]))
	for docID, entry := range s.entries[tenantID] {
		out[docID] = entry
	}
	return out
}

// ReconcileOptions constrains reconciliation orphan detection to an explicit KB / source scope
// and optionally disables orphan deletion for partial inventories.
type ReconcileOptions struct {
	KBID              string
	SourceSystem      string
	SourceSystems     []string
	AllowOrphanDelete *bool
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
	return r.ReconcileWithOptions(ctx, tenantID, sourceInventory, ReconcileOptions{})
}

// ReconcileWithOptions diffs sourceInventory against synced IndexState for tenantID with optional
// KB / source_system scoping and safe orphan deletion gating.
func (r *Reconciler) ReconcileWithOptions(
	ctx context.Context,
	tenantID string,
	sourceInventory []model.DocumentEnvelope,
	opts ReconcileOptions,
) (model.ReconcileReport, error) {
	scopeKB := strings.TrimSpace(opts.KBID)
	scopeSource := strings.TrimSpace(opts.SourceSystem)
	allowedSources := make(map[string]struct{})
	if scopeSource != "" {
		allowedSources[scopeSource] = struct{}{}
	}
	for _, src := range opts.SourceSystems {
		if trimmed := strings.TrimSpace(src); trimmed != "" {
			allowedSources[trimmed] = struct{}{}
		}
	}
	sortedAllowedSources := make([]string, 0, len(allowedSources))
	for src := range allowedSources {
		sortedAllowedSources = append(sortedAllowedSources, src)
	}
	sort.Strings(sortedAllowedSources)

	allowOrphan := true
	if opts.AllowOrphanDelete != nil {
		allowOrphan = *opts.AllowOrphanDelete
	}

	report := model.ReconcileReport{
		TenantID:          tenantID,
		ScopeKBID:         scopeKB,
		ScopeSourceSystem: scopeSource,
		AllowOrphanDelete: &allowOrphan,
		DriftItems:        make([]model.DriftItem, 0),
	}
	if len(sortedAllowedSources) > 0 {
		report.ScopeSourceSystems = sortedAllowedSources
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
		if strings.TrimSpace(doc.KBID) == "" && scopeKB != "" {
			doc.KBID = scopeKB
		}
		if err := doc.Validate(); err != nil {
			return report, err
		}
		if scopeKB != "" && doc.KBID != scopeKB {
			return report, errors.New("inventory document kb_id does not match reconcile kb_id scope")
		}
		if len(allowedSources) > 0 {
			if _, ok := allowedSources[doc.Source]; !ok {
				return report, errors.New("inventory document source does not match reconcile source_system scope")
			}
		}
		sourceMap[doc.DocID] = doc
	}

	indexedEntries := r.state.SnapshotEntries(tenantID)

	// Deterministic doc_id ordering
	sourceIDs := make([]string, 0, len(sourceMap))
	for id := range sourceMap {
		sourceIDs = append(sourceIDs, id)
	}
	sort.Strings(sourceIDs)

	for _, docID := range sourceIDs {
		doc := sourceMap[docID]
		indexedEntry, exists := indexedEntries[docID]
		if !exists {
			report.MissingCount++
			report.DriftItems = append(report.DriftItems, model.DriftItem{
				DocID:        docID,
				KBID:         doc.KBID,
				SourceSystem: doc.Source,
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
		} else if indexedEntry.ContentHash != doc.ContentHash {
			report.StaleCount++
			report.DriftItems = append(report.DriftItems, model.DriftItem{
				DocID:        docID,
				KBID:         doc.KBID,
				SourceSystem: doc.Source,
				DriftType:    "STALE_HASH",
				SourceHash:   doc.ContentHash,
				IndexedHash:  indexedEntry.ContentHash,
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

	// Detect orphaned documents strictly within the declared reconciliation scope when orphan deletion is allowed.
	if allowOrphan {
		indexedIDs := make([]string, 0, len(indexedEntries))
		for id := range indexedEntries {
			indexedIDs = append(indexedIDs, id)
		}
		sort.Strings(indexedIDs)

		for _, docID := range indexedIDs {
			if _, stillPresent := sourceMap[docID]; stillPresent {
				continue
			}
			entry := indexedEntries[docID]
			if scopeKB != "" && normalizeKB(entry.KBID) != scopeKB {
				continue
			}
			if len(allowedSources) > 0 {
				if _, ok := allowedSources[strings.TrimSpace(entry.SourceSystem)]; !ok {
					continue
				}
			}

			report.DeletedCount++
			report.DriftItems = append(report.DriftItems, model.DriftItem{
				DocID:        docID,
				KBID:         normalizeKB(entry.KBID),
				SourceSystem: entry.SourceSystem,
				DriftType:    "ORPHAN_DELETE",
				IndexedHash:  entry.ContentHash,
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
		r.state.PutEntry(ev.TenantID, ev.DocID, IndexEntry{
			ContentHash:  ev.Envelope.ContentHash,
			Version:      ev.Envelope.Version,
			KBID:         ev.Envelope.KBID,
			SourceSystem: ev.Envelope.Source,
		})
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
