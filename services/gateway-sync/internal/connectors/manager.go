package connectors

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"math"
	"sort"
	"strings"
	"sync"
	"time"

	syncengine "know-ai/gateway-sync/internal/sync"
)

// Manager orchestrates enterprise source connector configuration, locking, sync execution, and atomic cursor commits.
type Manager struct {
	store      *StateStore
	reconciler *syncengine.Reconciler
	connectors map[string]SourceConnector
	nowFn      func() time.Time

	lockMu  sync.Mutex
	locks   map[string]*sync.Mutex
	running map[string]bool

	schedMu     sync.Mutex
	schedCancel context.CancelFunc
	schedDone   chan struct{}
}

// NewManager creates a Manager with all built-in connectors (git, confluence, feishu) registered.
func NewManager(store *StateStore, reconciler *syncengine.Reconciler) *Manager {
	if store == nil {
		store, _ = NewStateStore("")
	}
	m := &Manager{
		store:      store,
		reconciler: reconciler,
		connectors: make(map[string]SourceConnector),
		nowFn:      time.Now,
		locks:      make(map[string]*sync.Mutex),
		running:    make(map[string]bool),
	}
	m.Register(NewGitConnector())
	m.Register(NewConfluenceConnector(nil))
	m.Register(NewFeishuConnector(nil))
	return m
}

// Register adds or replaces a SourceConnector implementation by its canonical type.
func (m *Manager) Register(c SourceConnector) {
	if c == nil {
		return
	}
	m.connectors[NormalizeConnectorType(c.Type())] = c
}

// SetNowFunc overrides the clock (useful in deterministic unit tests).
func (m *Manager) SetNowFunc(fn func() time.Time) {
	if fn != nil {
		m.nowFn = fn
	}
}

func (m *Manager) lockFor(tenantID, connectorID string) *sync.Mutex {
	k := storeKey(tenantID, connectorID)
	m.lockMu.Lock()
	defer m.lockMu.Unlock()
	mu, ok := m.locks[k]
	if !ok {
		mu = &sync.Mutex{}
		m.locks[k] = mu
	}
	return mu
}

func (m *Manager) setRunning(tenantID, connectorID string, v bool) {
	k := storeKey(tenantID, connectorID)
	m.lockMu.Lock()
	defer m.lockMu.Unlock()
	if v {
		m.running[k] = true
	} else {
		delete(m.running, k)
	}
}

func (m *Manager) isRunning(tenantID, connectorID string) bool {
	k := storeKey(tenantID, connectorID)
	m.lockMu.Lock()
	defer m.lockMu.Unlock()
	return m.running[k]
}

// UpsertConnector validates and saves a connector config for a tenant.
func (m *Manager) UpsertConnector(cfg ConnectorConfig) (ConnectorView, bool, error) {
	if err := NormalizeCommonConfig(&cfg); err != nil {
		return ConnectorView{}, false, err
	}
	adapter, ok := m.connectors[cfg.Type]
	if !ok {
		return ConnectorView{}, false, fmt.Errorf("unsupported connector type %q (expected git, confluence, or feishu)", cfg.Type)
	}
	// Allow adapter to normalize type-specific defaults & validate settings.
	if err := normalizeTypeSettings(&cfg); err != nil {
		return ConnectorView{}, false, err
	}
	if err := adapter.Validate(cfg); err != nil {
		return ConnectorView{}, false, err
	}

	nowStr := m.nowFn().UTC().Format(time.RFC3339)
	if cfg.CreatedAt == "" {
		cfg.CreatedAt = nowStr
	}
	cfg.UpdatedAt = nowStr

	mu := m.lockFor(cfg.TenantID, cfg.ConnectorID)
	mu.Lock()
	defer mu.Unlock()

	created, err := m.store.UpsertConfig(cfg)
	if err != nil {
		return ConnectorView{}, false, err
	}
	saved, _ := m.store.GetConfig(cfg.TenantID, cfg.ConnectorID)
	return m.buildView(saved), created, nil
}

// ListConnectors returns all sanitized connectors and states for a tenant.
func (m *Manager) ListConnectors(tenantID string) []ConnectorView {
	cfgs := m.store.ListConfigs(tenantID)
	out := make([]ConnectorView, 0, len(cfgs))
	for _, cfg := range cfgs {
		out = append(out, m.buildView(cfg))
	}
	return out
}

// GetConnector returns one sanitized connector view for (tenantID, connectorID).
func (m *Manager) GetConnector(tenantID, connectorID string) (ConnectorView, bool) {
	cfg, ok := m.store.GetConfig(tenantID, connectorID)
	if !ok {
		return ConnectorView{}, false
	}
	return m.buildView(cfg), true
}

// ListRuns returns recent run records for (tenantID, connectorID).
func (m *Manager) ListRuns(tenantID, connectorID string, limit int) ([]SyncRunRecord, error) {
	if _, ok := m.store.GetConfig(tenantID, connectorID); !ok {
		return nil, ErrNotFound
	}
	st := m.store.GetState(tenantID, connectorID)
	runs := st.RecentRuns
	if limit > 0 && limit < len(runs) {
		runs = runs[:limit]
	}
	if runs == nil {
		runs = []SyncRunRecord{}
	}
	return runs, nil
}

// DeleteConnector removes a connector configuration and cursor state.
// When purgeDocs is true, it executes a strictly scoped orphan-delete reconciliation
// for (tenant_id, kb_id, source_system) so no other KB or source documents are touched.
func (m *Manager) DeleteConnector(ctx context.Context, tenantID, connectorID string, purgeDocs bool) (DeleteResult, error) {
	mu := m.lockFor(tenantID, connectorID)
	mu.Lock()
	defer mu.Unlock()

	cfg, ok := m.store.GetConfig(tenantID, connectorID)
	if !ok {
		return DeleteResult{}, ErrNotFound
	}

	res := DeleteResult{
		Status:      "deleted",
		TenantID:    tenantID,
		ConnectorID: connectorID,
		PurgeDocs:   purgeDocs,
	}

	if purgeDocs {
		if m.reconciler == nil {
			return DeleteResult{}, errors.New("reconciler is not configured")
		}
		allowOrphan := true
		report, err := m.reconciler.ReconcileWithOptions(ctx, tenantID, nil, syncengine.ReconcileOptions{
			KBID:              cfg.KBID,
			SourceSystem:      cfg.SourceSystem,
			AllowOrphanDelete: &allowOrphan,
		})
		res.PurgeReport = &report
		if err != nil {
			return res, fmt.Errorf("purge connector documents: %w", err)
		}
		if report.DLQCount > 0 {
			return res, fmt.Errorf("purge connector documents had %d DLQ failures", report.DLQCount)
		}
	}

	if err := m.store.Delete(tenantID, connectorID); err != nil {
		return res, err
	}
	return res, nil
}

// Sync runs an incremental or full synchronization for (tenantID, connectorID).
// Per-connector locking prevents concurrent re-entry.
// Cursors and known_docs are committed atomically ONLY when downstream reconciliation succeeds with dlq == 0.
func (m *Manager) Sync(ctx context.Context, tenantID, connectorID string, req SyncRequest) (SyncRunRecord, error) {
	mode := strings.ToLower(strings.TrimSpace(req.Mode))
	if mode == "" {
		mode = SyncModeIncremental
	}
	if mode != SyncModeIncremental && mode != SyncModeFull {
		return SyncRunRecord{}, fmt.Errorf("invalid sync mode %q (expected incremental or full)", req.Mode)
	}

	mu := m.lockFor(tenantID, connectorID)
	mu.Lock()
	defer mu.Unlock()

	cfg, ok := m.store.GetConfig(tenantID, connectorID)
	if !ok {
		return SyncRunRecord{}, ErrNotFound
	}
	if !cfg.Enabled {
		return SyncRunRecord{}, fmt.Errorf("connector %q is disabled", connectorID)
	}
	adapter, ok := m.connectors[cfg.Type]
	if !ok {
		return SyncRunRecord{}, fmt.Errorf("connector adapter %q is not registered", cfg.Type)
	}

	m.setRunning(tenantID, connectorID, true)
	defer m.setRunning(tenantID, connectorID, false)

	startedAt := m.nowFn().UTC()
	state := m.store.GetState(tenantID, connectorID)

	run := SyncRunRecord{
		RunID:        generateRunID(),
		TenantID:     tenantID,
		ConnectorID:  connectorID,
		Type:         cfg.Type,
		Mode:         mode,
		DryRun:       req.DryRun,
		StartedAt:    startedAt.Format(time.RFC3339),
		CursorBefore: state.Cursor,
	}

	batch, fetchErr := adapter.Fetch(ctx, cfg, state, mode == SyncModeFull)
	if fetchErr != nil {
		finishedAt := m.nowFn().UTC()
		run.Status = "failed"
		run.FinishedAt = finishedAt.Format(time.RFC3339)
		run.DurationMs = roundMs(finishedAt.Sub(startedAt))
		run.CursorAfter = state.Cursor
		run.Error = fetchErr.Error()

		if !req.DryRun {
			m.recordFailedRun(&state, run)
			_ = m.store.SaveState(state)
		}
		return run, fetchErr
	}

	// Enforce tenant/KB/source ownership invariants on all returned envelopes.
	for i := range batch.Upserts {
		batch.Upserts[i].TenantID = cfg.TenantID
		batch.Upserts[i].KBID = cfg.KBID
		batch.Upserts[i].Source = cfg.SourceSystem
		if len(batch.Upserts[i].ACLScopes) == 0 {
			batch.Upserts[i].ACLScopes = append([]string(nil), cfg.ACLScopes...)
		}
		batch.Upserts[i].Normalize()
	}

	run.IsFullSnapshot = batch.IsFullSnapshot
	run.ScannedCount = batch.ScannedCount
	run.UpsertedCount = len(batch.Upserts)
	run.DeletedCount = len(batch.Deletes)
	run.UnchangedCount = batch.UnchangedCount
	run.SkippedCount = batch.SkippedCount
	run.Notes = append([]string(nil), batch.Notes...)

	// Dry-run: report planned mutations and expected cursor WITHOUT mutating Reconciler or advancing cursor.
	if req.DryRun {
		plannedUpserts := make([]string, 0, len(batch.Upserts))
		for _, doc := range batch.Upserts {
			plannedUpserts = append(plannedUpserts, doc.DocID)
		}
		sort.Strings(plannedUpserts)

		plannedDeletes := append([]string(nil), batch.Deletes...)
		if batch.IsFullSnapshot {
			present := make(map[string]struct{}, len(batch.Upserts))
			for _, doc := range batch.Upserts {
				present[doc.DocID] = struct{}{}
			}
			for _, entry := range state.KnownDocs {
				if _, ok := present[entry.DocID]; !ok {
					plannedDeletes = append(plannedDeletes, entry.DocID)
				}
			}
		}
		plannedDeletes = dedupSorted(plannedDeletes)

		finishedAt := m.nowFn().UTC()
		run.Status = "dry_run"
		run.FinishedAt = finishedAt.Format(time.RFC3339)
		run.DurationMs = roundMs(finishedAt.Sub(startedAt))
		run.CursorAfter = batch.NextCursor
		run.DeletedCount = len(plannedDeletes)
		run.PlannedUpserts = plannedUpserts
		run.PlannedDeletes = plannedDeletes
		return run, nil
	}

	if m.reconciler == nil {
		return run, errors.New("reconciler is not configured")
	}

	var applyErr error
	if batch.IsFullSnapshot {
		allowOrphan := true
		report, err := m.reconciler.ReconcileWithOptions(ctx, tenantID, batch.Upserts, syncengine.ReconcileOptions{
			KBID:              cfg.KBID,
			SourceSystem:      cfg.SourceSystem,
			AllowOrphanDelete: &allowOrphan,
		})
		run.UpsertedCount = report.MissingCount + report.StaleCount
		run.DeletedCount = report.DeletedCount
		run.UnchangedCount = report.UnchangedCount
		run.EventsEmitted = report.EventsEmitted
		run.WritesApplied = report.WritesApplied
		run.DedupSkipped = report.DedupSkipped
		run.DLQCount = report.DLQCount
		if err != nil {
			applyErr = err
		} else if report.DLQCount > 0 {
			applyErr = fmt.Errorf("reconciliation finished with %d DLQ failures; cursor not advanced", report.DLQCount)
		}
	} else {
		var errs []string
		for _, doc := range batch.Upserts {
			pub, applied, err := m.reconciler.IngestUpsert(ctx, doc)
			if pub {
				run.EventsEmitted++
			} else if err == nil {
				run.DedupSkipped++
			}
			run.WritesApplied += applied
			if err != nil {
				run.DLQCount++
				errs = append(errs, fmt.Sprintf("upsert %s: %v", doc.DocID, err))
			}
		}
		for _, docID := range dedupSorted(batch.Deletes) {
			pub, applied, err := m.reconciler.IngestDelete(ctx, tenantID, docID)
			if pub {
				run.EventsEmitted++
			}
			run.WritesApplied += applied
			if err != nil {
				run.DLQCount++
				errs = append(errs, fmt.Sprintf("delete %s: %v", docID, err))
			}
		}
		if len(errs) > 0 {
			applyErr = errors.New(strings.Join(errs, "; "))
		}
	}

	finishedAt := m.nowFn().UTC()
	run.FinishedAt = finishedAt.Format(time.RFC3339)
	run.DurationMs = roundMs(finishedAt.Sub(startedAt))

	// Atomic cursor commit: advance cursor & known_docs ONLY when applyErr == nil && DLQCount == 0.
	if applyErr == nil && run.DLQCount == 0 {
		run.Status = "succeeded"
		run.CursorAfter = batch.NextCursor
		state.Cursor = batch.NextCursor
		if batch.NextKnownDocs != nil {
			state.KnownDocs = cloneKnownDocs(batch.NextKnownDocs)
		} else {
			state.KnownDocs = make(map[string]DocTrackEntry)
		}
		state.LastSyncAt = run.FinishedAt
		state.LastMode = run.Mode
		state.LastStatus = run.Status
		state.LastError = ""
		summary := run.Summary()
		state.LastSummary = &summary
		state.RecentRuns = prependRun(state.RecentRuns, run)
		if saveErr := m.store.SaveState(state); saveErr != nil {
			return run, fmt.Errorf("sync applied but failed saving cursor state: %w", saveErr)
		}
		return run, nil
	}

	// Failure path: preserve previous cursor & known_docs intact so retry is 100% lossless and idempotent.
	run.Status = "failed"
	run.CursorAfter = state.Cursor
	if applyErr != nil {
		run.Error = applyErr.Error()
	} else {
		run.Error = fmt.Sprintf("downstream apply had %d DLQ failures", run.DLQCount)
	}
	m.recordFailedRun(&state, run)
	_ = m.store.SaveState(state)
	return run, errors.New(run.Error)
}

func (m *Manager) recordFailedRun(state *ConnectorCursorState, run SyncRunRecord) {
	state.LastSyncAt = run.FinishedAt
	state.LastMode = run.Mode
	state.LastStatus = "failed"
	state.LastError = run.Error
	summary := run.Summary()
	state.LastSummary = &summary
	state.RecentRuns = prependRun(state.RecentRuns, run)
}

func (m *Manager) buildView(cfg ConnectorConfig) ConnectorView {
	st := m.store.GetState(cfg.TenantID, cfg.ConnectorID)
	knownCount := len(st.KnownDocs)
	return ConnectorView{
		Config:           cfg.Clone(),
		CredentialStatus: cfg.CredentialStatus(),
		State:            st,
		KnownDocsCount:   knownCount,
		Running:          m.isRunning(cfg.TenantID, cfg.ConnectorID),
		WebhookURL:       fmt.Sprintf("/v1/connectors/%s/webhook?tenant_id=%s", cfg.ConnectorID, cfg.TenantID),
	}
}

// TestConnection performs a lightweight read-only connectivity and credential probe without syncing documents.
func (m *Manager) TestConnection(ctx context.Context, tenantID, connectorID string) (TestConnectionResult, error) {
	cfg, ok := m.store.GetConfig(tenantID, connectorID)
	if !ok {
		return TestConnectionResult{}, ErrNotFound
	}
	adapter, ok := m.connectors[cfg.Type]
	if !ok {
		return TestConnectionResult{}, fmt.Errorf("connector adapter %q is not registered", cfg.Type)
	}
	start := time.Now()
	if tester, ok := adapter.(ConnectionTester); ok {
		res, err := tester.TestConnection(ctx, cfg)
		res.Type = cfg.Type
		res.LatencyMs = roundMs(time.Since(start))
		if err != nil {
			res.OK = false
			if res.Message == "" {
				res.Message = err.Error()
			}
			return res, nil
		}
		return res, nil
	}
	if err := adapter.Validate(cfg); err != nil {
		return TestConnectionResult{
			OK:        false,
			Type:      cfg.Type,
			Message:   err.Error(),
			LatencyMs: roundMs(time.Since(start)),
		}, nil
	}
	return TestConnectionResult{
		OK:        true,
		Type:      cfg.Type,
		Message:   "connector configuration valid",
		LatencyMs: roundMs(time.Since(start)),
	}, nil
}

// StartScheduler launches a background polling loop that triggers incremental syncs for enabled
// connectors whose poll_interval_seconds > 0 and elapsed time since last sync meets the interval.
func (m *Manager) StartScheduler(parentCtx context.Context, tickInterval time.Duration) {
	m.schedMu.Lock()
	defer m.schedMu.Unlock()
	if m.schedCancel != nil {
		return
	}
	if tickInterval <= 0 {
		tickInterval = 5 * time.Second
	}
	ctx, cancel := context.WithCancel(parentCtx)
	done := make(chan struct{})
	m.schedCancel = cancel
	m.schedDone = done

	go func() {
		defer close(done)
		ticker := time.NewTicker(tickInterval)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				m.runDueConnectors(ctx)
			}
		}
	}()
}

// StopScheduler stops the background polling scheduler and waits for its loop to exit cleanly.
func (m *Manager) StopScheduler() {
	m.schedMu.Lock()
	cancel := m.schedCancel
	done := m.schedDone
	m.schedCancel = nil
	m.schedDone = nil
	m.schedMu.Unlock()

	if cancel != nil {
		cancel()
	}
	if done != nil {
		<-done
	}
}

func (m *Manager) runDueConnectors(ctx context.Context) {
	now := m.nowFn().UTC()
	for _, cfg := range m.store.ListConfigs("") {
		if !cfg.Enabled || cfg.PollIntervalSeconds <= 0 {
			continue
		}
		if m.isRunning(cfg.TenantID, cfg.ConnectorID) {
			continue
		}
		st := m.store.GetState(cfg.TenantID, cfg.ConnectorID)
		due := true
		if st.LastSyncAt != "" {
			if lastTs, err := time.Parse(time.RFC3339, st.LastSyncAt); err == nil {
				if now.Sub(lastTs) < time.Duration(cfg.PollIntervalSeconds)*time.Second {
					due = false
				}
			}
		}
		if !due {
			continue
		}
		c := cfg
		go func() {
			runCtx, cancel := context.WithTimeout(ctx, 2*time.Minute)
			defer cancel()
			_, _ = m.Sync(runCtx, c.TenantID, c.ConnectorID, SyncRequest{
				Mode:   SyncModeIncremental,
				DryRun: false,
			})
		}()
	}
}

func normalizeTypeSettings(cfg *ConnectorConfig) error {
	webhookSecretEnv := strings.TrimSpace(cfg.Settings.WebhookSecretEnv)
	if err := ValidateEnvVarName("settings.webhook_secret_env", webhookSecretEnv); err != nil {
		return err
	}
	switch cfg.Type {
	case ConnectorTypeGit:
		s := cfg.Settings
		s.RepoPath = strings.TrimSpace(s.RepoPath)
		s.RepoURL = strings.TrimSpace(s.RepoURL)
		s.Branch = strings.TrimSpace(s.Branch)
		s.PathPrefix = strings.TrimSpace(s.PathPrefix)
		s.TokenEnv = strings.TrimSpace(s.TokenEnv)
		s.Username = strings.TrimSpace(s.Username)
		if len(s.IncludeGlobs) == 0 {
			s.IncludeGlobs = []string{"*.md", "*.markdown", "*.txt"}
		} else {
			s.IncludeGlobs = cleanStringSlice(s.IncludeGlobs)
		}
		if len(s.ExcludeGlobs) == 0 {
			s.ExcludeGlobs = []string{".git/**", "node_modules/**", "vendor/**"}
		} else {
			s.ExcludeGlobs = cleanStringSlice(s.ExcludeGlobs)
		}
		if s.MaxFileBytes <= 0 {
			s.MaxFileBytes = DefaultMaxFileBytes
		}
		// Strip irrelevant non-git fields
		cfg.Settings = ConnectorSettings{
			RepoPath:         s.RepoPath,
			RepoURL:          s.RepoURL,
			Branch:           s.Branch,
			IncludeGlobs:     s.IncludeGlobs,
			ExcludeGlobs:     s.ExcludeGlobs,
			PathPrefix:       s.PathPrefix,
			MaxFileBytes:     s.MaxFileBytes,
			Username:         s.Username,
			TokenEnv:         s.TokenEnv,
			WebhookSecretEnv: webhookSecretEnv,
		}
	case ConnectorTypeConfluence:
		s := cfg.Settings
		s.BaseURL = strings.TrimRight(strings.TrimSpace(s.BaseURL), "/")
		s.SpaceKey = strings.TrimSpace(s.SpaceKey)
		s.APIMode = strings.ToLower(strings.TrimSpace(s.APIMode))
		if s.APIMode == "" {
			s.APIMode = "v2"
		}
		s.AuthMode = strings.ToLower(strings.TrimSpace(s.AuthMode))
		s.Email = strings.TrimSpace(s.Email)
		if s.AuthMode == "" {
			if s.Email != "" {
				s.AuthMode = "basic"
			} else {
				s.AuthMode = "bearer"
			}
		}
		s.TokenEnv = strings.TrimSpace(s.TokenEnv)
		s.CQLFilter = strings.TrimSpace(s.CQLFilter)
		if s.PageLimit <= 0 || s.PageLimit > 100 {
			s.PageLimit = 50
		}
		cfg.Settings = ConnectorSettings{
			BaseURL:          s.BaseURL,
			SpaceKey:         s.SpaceKey,
			APIMode:          s.APIMode,
			AuthMode:         s.AuthMode,
			Email:            s.Email,
			TokenEnv:         s.TokenEnv,
			PageLimit:        s.PageLimit,
			CQLFilter:        s.CQLFilter,
			WebhookSecretEnv: webhookSecretEnv,
		}
	case ConnectorTypeFeishu:
		s := cfg.Settings
		s.BaseURL = strings.TrimRight(strings.TrimSpace(s.BaseURL), "/")
		if s.BaseURL == "" {
			s.BaseURL = "https://open.feishu.cn"
		}
		s.AppIDEnv = strings.TrimSpace(s.AppIDEnv)
		s.AppSecretEnv = strings.TrimSpace(s.AppSecretEnv)
		s.SpaceID = strings.TrimSpace(s.SpaceID)
		s.FolderToken = strings.TrimSpace(s.FolderToken)
		s.DocumentIDs = cleanStringSlice(s.DocumentIDs)
		if s.PageSize <= 0 || s.PageSize > 50 {
			s.PageSize = 50
		}
		cfg.Settings = ConnectorSettings{
			BaseURL:          s.BaseURL,
			AppIDEnv:         s.AppIDEnv,
			AppSecretEnv:     s.AppSecretEnv,
			SpaceID:          s.SpaceID,
			FolderToken:      s.FolderToken,
			DocumentIDs:      s.DocumentIDs,
			PageSize:         s.PageSize,
			WebhookSecretEnv: webhookSecretEnv,
		}
	}
	return nil
}

func prependRun(existing []SyncRunRecord, run SyncRunRecord) []SyncRunRecord {
	capLen := len(existing) + 1
	if capLen > MaxRecentRuns {
		capLen = MaxRecentRuns
	}
	out := make([]SyncRunRecord, 0, capLen)
	out = append(out, run)
	for i := 0; i < len(existing) && len(out) < MaxRecentRuns; i++ {
		out = append(out, existing[i])
	}
	return out
}

func generateRunID() string {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return fmt.Sprintf("run-%d", time.Now().UnixNano())
	}
	return "run-" + hex.EncodeToString(b[:])
}

func roundMs(d time.Duration) float64 {
	return math.Round(float64(d.Microseconds())/10.0) / 100.0
}

func cleanStringSlice(items []string) []string {
	out := make([]string, 0, len(items))
	seen := make(map[string]struct{}, len(items))
	for _, raw := range items {
		t := strings.TrimSpace(raw)
		if t == "" {
			continue
		}
		if _, ok := seen[t]; !ok {
			seen[t] = struct{}{}
			out = append(out, t)
		}
	}
	return out
}

func dedupSorted(items []string) []string {
	out := cleanStringSlice(items)
	sort.Strings(out)
	return out
}
