package connectors

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"sync"
)

// ErrNotFound is returned when a requested connector does not exist in the tenant namespace.
var ErrNotFound = errors.New("connector not found")

type persistedStore struct {
	Version    int                             `json:"version"`
	Connectors map[string]ConnectorConfig      `json:"connectors"`
	States     map[string]ConnectorCursorState `json:"states"`
}

// StateStore persists connector configs and incremental cursor/run states keyed by (tenant_id, connector_id).
// When filePath is empty, it operates cleanly in memory.
// It NEVER writes any resolved credential values to disk.
type StateStore struct {
	mu         sync.RWMutex
	filePath   string
	connectors map[string]ConnectorConfig
	states     map[string]ConnectorCursorState
}

func storeKey(tenantID, connectorID string) string {
	return tenantID + "\x00" + connectorID
}

// NewStateStore creates a StateStore and hydrates existing state from filePath if present.
func NewStateStore(filePath string) (*StateStore, error) {
	s := &StateStore{
		filePath:   filePath,
		connectors: make(map[string]ConnectorConfig),
		states:     make(map[string]ConnectorCursorState),
	}
	if filePath != "" {
		if err := s.loadLocked(); err != nil {
			return nil, err
		}
	}
	return s, nil
}

func (s *StateStore) loadLocked() error {
	raw, err := os.ReadFile(s.filePath)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return fmt.Errorf("read connector state file %s: %w", s.filePath, err)
	}
	if len(raw) == 0 {
		return nil
	}
	var ps persistedStore
	if err := json.Unmarshal(raw, &ps); err != nil {
		return fmt.Errorf("decode connector state file %s: %w", s.filePath, err)
	}
	if ps.Connectors != nil {
		for k, cfg := range ps.Connectors {
			if cfg.TenantID != "" && cfg.ConnectorID != "" {
				s.connectors[storeKey(cfg.TenantID, cfg.ConnectorID)] = cfg.Clone()
			} else {
				s.connectors[k] = cfg.Clone()
			}
		}
	}
	if ps.States != nil {
		for k, st := range ps.States {
			if st.TenantID != "" && st.ConnectorID != "" {
				s.states[storeKey(st.TenantID, st.ConnectorID)] = st.Clone()
			} else {
				s.states[k] = st.Clone()
			}
		}
	}
	return nil
}

func (s *StateStore) saveLocked() error {
	if s.filePath == "" {
		return nil
	}
	dir := filepath.Dir(s.filePath)
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return fmt.Errorf("create connector state dir %s: %w", dir, err)
	}

	// Persist under readable JSON keys ("tenant_id::connector_id") so files are inspectable & safe.
	connectorsOut := make(map[string]ConnectorConfig, len(s.connectors))
	for _, cfg := range s.connectors {
		connectorsOut[cfg.TenantID+"::"+cfg.ConnectorID] = cfg.Clone()
	}
	statesOut := make(map[string]ConnectorCursorState, len(s.states))
	for _, st := range s.states {
		statesOut[st.TenantID+"::"+st.ConnectorID] = st.Clone()
	}

	payload := persistedStore{
		Version:    1,
		Connectors: connectorsOut,
		States:     statesOut,
	}
	encoded, err := json.MarshalIndent(payload, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal connector state: %w", err)
	}

	tmpFile, err := os.CreateTemp(dir, ".connectors_state_*.tmp")
	if err != nil {
		return fmt.Errorf("create connector state temp file: %w", err)
	}
	tmpPath := tmpFile.Name()
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = os.Remove(tmpPath)
		}
	}()

	if err := tmpFile.Chmod(0o600); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("chmod connector state temp file: %w", err)
	}
	if _, err := tmpFile.Write(encoded); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("write connector state temp file: %w", err)
	}
	if err := tmpFile.Sync(); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("sync connector state temp file: %w", err)
	}
	if err := tmpFile.Close(); err != nil {
		return fmt.Errorf("close connector state temp file: %w", err)
	}
	if err := os.Rename(tmpPath, s.filePath); err != nil {
		return fmt.Errorf("rename connector state temp file: %w", err)
	}
	cleanupTmp = false
	return nil
}

// UpsertConfig stores or updates a connector config while preserving any existing cursor state.
func (s *StateStore) UpsertConfig(cfg ConnectorConfig) (created bool, err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	k := storeKey(cfg.TenantID, cfg.ConnectorID)
	prev, existed := s.connectors[k]
	next := cfg.Clone()
	if existed && prev.CreatedAt != "" {
		next.CreatedAt = prev.CreatedAt
	}
	s.connectors[k] = next
	if _, hasState := s.states[k]; !hasState {
		s.states[k] = ConnectorCursorState{
			TenantID:    cfg.TenantID,
			ConnectorID: cfg.ConnectorID,
			KnownDocs:   make(map[string]DocTrackEntry),
		}
	}
	if err := s.saveLocked(); err != nil {
		return false, err
	}
	return !existed, nil
}

// GetConfig fetches a connector config by (tenantID, connectorID).
func (s *StateStore) GetConfig(tenantID, connectorID string) (ConnectorConfig, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	cfg, ok := s.connectors[storeKey(tenantID, connectorID)]
	if !ok {
		return ConnectorConfig{}, false
	}
	return cfg.Clone(), true
}

// ListConfigs returns all connectors for tenantID (or all tenants when tenantID == "").
func (s *StateStore) ListConfigs(tenantID string) []ConnectorConfig {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]ConnectorConfig, 0, len(s.connectors))
	for _, cfg := range s.connectors {
		if tenantID != "" && cfg.TenantID != tenantID {
			continue
		}
		out = append(out, cfg.Clone())
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].TenantID != out[j].TenantID {
			return out[i].TenantID < out[j].TenantID
		}
		if out[i].CreatedAt != out[j].CreatedAt {
			return out[i].CreatedAt < out[j].CreatedAt
		}
		return out[i].ConnectorID < out[j].ConnectorID
	})
	return out
}

// GetState returns a deep copy of the connector cursor state for (tenantID, connectorID).
func (s *StateStore) GetState(tenantID, connectorID string) ConnectorCursorState {
	s.mu.RLock()
	defer s.mu.RUnlock()
	st, ok := s.states[storeKey(tenantID, connectorID)]
	if !ok {
		return ConnectorCursorState{
			TenantID:    tenantID,
			ConnectorID: connectorID,
			KnownDocs:   make(map[string]DocTrackEntry),
		}
	}
	cp := st.Clone()
	if cp.KnownDocs == nil {
		cp.KnownDocs = make(map[string]DocTrackEntry)
	}
	return cp
}

// SaveState atomically persists an updated ConnectorCursorState.
func (s *StateStore) SaveState(state ConnectorCursorState) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	cp := state.Clone()
	if len(cp.RecentRuns) > MaxRecentRuns {
		cp.RecentRuns = cp.RecentRuns[:MaxRecentRuns]
	}
	s.states[storeKey(cp.TenantID, cp.ConnectorID)] = cp
	return s.saveLocked()
}

// Delete removes both connector config and cursor state for (tenantID, connectorID).
func (s *StateStore) Delete(tenantID, connectorID string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	k := storeKey(tenantID, connectorID)
	if _, exists := s.connectors[k]; !exists {
		return ErrNotFound
	}
	delete(s.connectors, k)
	delete(s.states, k)
	return s.saveLocked()
}
