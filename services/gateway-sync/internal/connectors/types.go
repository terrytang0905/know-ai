package connectors

import (
	"context"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path"
	"regexp"
	"sort"
	"strings"

	"know-ai/gateway-sync/internal/model"
)

const (
	ConnectorTypeGit        = "git"
	ConnectorTypeConfluence = "confluence"
	ConnectorTypeFeishu     = "feishu"

	SyncModeIncremental = "incremental"
	SyncModeFull        = "full"

	DefaultMaxFileBytes = 2 << 20 // 2 MiB
	MaxRecentRuns       = 20
)

var (
	validConnectorIDPattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`)
	validEnvVarNamePattern  = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,127}$`)
	nonSlugChars            = regexp.MustCompile(`[^a-zA-Z0-9._-]+`)

	// ForbiddenSecretKeys lists raw credential JSON keys that must NEVER be accepted or stored.
	ForbiddenSecretKeys = []string{
		"token",
		"api_token",
		"access_token",
		"app_id",
		"app_secret",
		"password",
		"secret",
		"client_secret",
		"webhook_secret",
		"private_key",
	}
)

// ConnectorSettings stores non-sensitive connector parameters and credential environment variable names (*_env).
// Plaintext secrets are strictly forbidden by design.
type ConnectorSettings struct {
	// Git settings
	RepoPath     string   `json:"repo_path,omitempty"`
	RepoURL      string   `json:"repo_url,omitempty"`
	Branch       string   `json:"branch,omitempty"`
	IncludeGlobs []string `json:"include_globs,omitempty"`
	ExcludeGlobs []string `json:"exclude_globs,omitempty"`
	PathPrefix   string   `json:"path_prefix,omitempty"`
	MaxFileBytes int64    `json:"max_file_bytes,omitempty"`
	Username     string   `json:"username,omitempty"`

	// Shared env-var credential name for Git (HTTPS PAT) and Confluence (API token / PAT)
	TokenEnv string `json:"token_env,omitempty"`

	// Optional env-var name for inbound webhook HMAC/token signature verification (never plaintext)
	WebhookSecretEnv string `json:"webhook_secret_env,omitempty"`

	// Shared base URL for Confluence and Feishu Open API
	BaseURL string `json:"base_url,omitempty"`

	// Confluence settings
	SpaceKey  string `json:"space_key,omitempty"`
	APIMode   string `json:"api_mode,omitempty"`  // v2 | v1
	AuthMode  string `json:"auth_mode,omitempty"` // bearer | basic
	Email     string `json:"email,omitempty"`
	PageLimit int    `json:"page_limit,omitempty"`
	CQLFilter string `json:"cql_filter,omitempty"`

	// Feishu settings
	AppIDEnv     string   `json:"app_id_env,omitempty"`
	AppSecretEnv string   `json:"app_secret_env,omitempty"`
	SpaceID      string   `json:"space_id,omitempty"`
	FolderToken  string   `json:"folder_token,omitempty"`
	DocumentIDs  []string `json:"document_ids,omitempty"`
	PageSize     int      `json:"page_size,omitempty"`
}

// Clone returns a deep copy of ConnectorSettings.
func (s ConnectorSettings) Clone() ConnectorSettings {
	out := s
	if s.IncludeGlobs != nil {
		out.IncludeGlobs = append([]string(nil), s.IncludeGlobs...)
	}
	if s.ExcludeGlobs != nil {
		out.ExcludeGlobs = append([]string(nil), s.ExcludeGlobs...)
	}
	if s.DocumentIDs != nil {
		out.DocumentIDs = append([]string(nil), s.DocumentIDs...)
	}
	return out
}

// ConnectorConfig defines an enterprise knowledge data source configuration.
type ConnectorConfig struct {
	ConnectorID         string            `json:"connector_id"`
	Type                string            `json:"type"` // git | confluence | feishu
	Name                string            `json:"name"`
	TenantID            string            `json:"tenant_id"`
	KBID                string            `json:"kb_id"`
	SourceSystem        string            `json:"source_system"`
	ACLScopes           []string          `json:"acl_scopes"`
	Enabled             bool              `json:"enabled"`
	PollIntervalSeconds int               `json:"poll_interval_seconds,omitempty"`
	Settings            ConnectorSettings `json:"settings"`
	CreatedAt           string            `json:"created_at,omitempty"`
	UpdatedAt           string            `json:"updated_at,omitempty"`
}

// Clone returns a deep copy of ConnectorConfig.
func (c ConnectorConfig) Clone() ConnectorConfig {
	out := c
	if c.ACLScopes != nil {
		out.ACLScopes = append([]string(nil), c.ACLScopes...)
	}
	out.Settings = c.Settings.Clone()
	return out
}

// CredentialStatus returns a sanitized map reporting whether referenced *_env variables are set.
// It NEVER returns actual secret values.
func (c ConnectorConfig) CredentialStatus() map[string]bool {
	status := make(map[string]bool)
	switch NormalizeConnectorType(c.Type) {
	case ConnectorTypeGit:
		if strings.TrimSpace(c.Settings.TokenEnv) != "" {
			status["token_env_configured"] = LookupEnvNonEmpty(c.Settings.TokenEnv)
		}
	case ConnectorTypeConfluence:
		if strings.TrimSpace(c.Settings.TokenEnv) != "" {
			status["token_env_configured"] = LookupEnvNonEmpty(c.Settings.TokenEnv)
		}
	case ConnectorTypeFeishu:
		if strings.TrimSpace(c.Settings.AppIDEnv) != "" {
			status["app_id_env_configured"] = LookupEnvNonEmpty(c.Settings.AppIDEnv)
		}
		if strings.TrimSpace(c.Settings.AppSecretEnv) != "" {
			status["app_secret_env_configured"] = LookupEnvNonEmpty(c.Settings.AppSecretEnv)
		}
	}
	if strings.TrimSpace(c.Settings.WebhookSecretEnv) != "" {
		status["webhook_secret_env_configured"] = LookupEnvNonEmpty(c.Settings.WebhookSecretEnv)
	}
	return status
}

// DocTrackEntry tracks an upstream external document mapped to a Know AI doc_id for update/delete detection.
type DocTrackEntry struct {
	DocID       string `json:"doc_id"`
	Version     string `json:"version,omitempty"`
	EditTime    string `json:"edit_time,omitempty"`
	ContentHash string `json:"content_hash,omitempty"`
}

// SyncRunSummary captures compact counts of a connector sync execution.
type SyncRunSummary struct {
	Mode           string `json:"mode"`
	DryRun         bool   `json:"dry_run"`
	IsFullSnapshot bool   `json:"is_full_snapshot"`
	ScannedCount   int    `json:"scanned_count"`
	UpsertedCount  int    `json:"upserted_count"`
	DeletedCount   int    `json:"deleted_count"`
	UnchangedCount int    `json:"unchanged_count"`
	SkippedCount   int    `json:"skipped_count"`
	EventsEmitted  int    `json:"events_emitted"`
	WritesApplied  int    `json:"writes_applied"`
	DedupSkipped   int    `json:"dedup_skipped"`
	DLQCount       int    `json:"dlq_count"`
}

// SyncRunRecord records full telemetry and outcomes for one connector sync run.
type SyncRunRecord struct {
	RunID          string   `json:"run_id"`
	TenantID       string   `json:"tenant_id"`
	ConnectorID    string   `json:"connector_id"`
	Type           string   `json:"type"`
	Mode           string   `json:"mode"`
	DryRun         bool     `json:"dry_run"`
	Status         string   `json:"status"` // succeeded | failed | dry_run
	IsFullSnapshot bool     `json:"is_full_snapshot"`
	StartedAt      string   `json:"started_at"`
	FinishedAt     string   `json:"finished_at"`
	DurationMs     float64  `json:"duration_ms"`
	CursorBefore   string   `json:"cursor_before,omitempty"`
	CursorAfter    string   `json:"cursor_after,omitempty"`
	ScannedCount   int      `json:"scanned_count"`
	UpsertedCount  int      `json:"upserted_count"`
	DeletedCount   int      `json:"deleted_count"`
	UnchangedCount int      `json:"unchanged_count"`
	SkippedCount   int      `json:"skipped_count"`
	EventsEmitted  int      `json:"events_emitted"`
	WritesApplied  int      `json:"writes_applied"`
	DedupSkipped   int      `json:"dedup_skipped"`
	DLQCount       int      `json:"dlq_count"`
	PlannedUpserts []string `json:"planned_upserts,omitempty"`
	PlannedDeletes []string `json:"planned_deletes,omitempty"`
	Error          string   `json:"error,omitempty"`
	Notes          []string `json:"notes,omitempty"`
}

// Summary converts a SyncRunRecord to a compact SyncRunSummary.
func (r SyncRunRecord) Summary() SyncRunSummary {
	return SyncRunSummary{
		Mode:           r.Mode,
		DryRun:         r.DryRun,
		IsFullSnapshot: r.IsFullSnapshot,
		ScannedCount:   r.ScannedCount,
		UpsertedCount:  r.UpsertedCount,
		DeletedCount:   r.DeletedCount,
		UnchangedCount: r.UnchangedCount,
		SkippedCount:   r.SkippedCount,
		EventsEmitted:  r.EventsEmitted,
		WritesApplied:  r.WritesApplied,
		DedupSkipped:   r.DedupSkipped,
		DLQCount:       r.DLQCount,
	}
}

// ConnectorCursorState stores persistent incremental sync watermarks and run history per (tenant_id, connector_id).
type ConnectorCursorState struct {
	TenantID    string                   `json:"tenant_id"`
	ConnectorID string                   `json:"connector_id"`
	Cursor      string                   `json:"cursor,omitempty"`
	KnownDocs   map[string]DocTrackEntry `json:"known_docs,omitempty"`
	LastSyncAt  string                   `json:"last_sync_at,omitempty"`
	LastMode    string                   `json:"last_mode,omitempty"`
	LastStatus  string                   `json:"last_status,omitempty"`
	LastError   string                   `json:"last_error,omitempty"`
	LastSummary *SyncRunSummary          `json:"last_summary,omitempty"`
	RecentRuns  []SyncRunRecord          `json:"recent_runs,omitempty"`
}

// Clone returns a deep copy of ConnectorCursorState.
func (s ConnectorCursorState) Clone() ConnectorCursorState {
	out := s
	if len(s.KnownDocs) > 0 {
		out.KnownDocs = make(map[string]DocTrackEntry, len(s.KnownDocs))
		for k, v := range s.KnownDocs {
			out.KnownDocs[k] = v
		}
	}
	if s.LastSummary != nil {
		cp := *s.LastSummary
		out.LastSummary = &cp
	}
	if len(s.RecentRuns) > 0 {
		out.RecentRuns = make([]SyncRunRecord, len(s.RecentRuns))
		for i, r := range s.RecentRuns {
			rc := r
			if r.PlannedUpserts != nil {
				rc.PlannedUpserts = append([]string(nil), r.PlannedUpserts...)
			}
			if r.PlannedDeletes != nil {
				rc.PlannedDeletes = append([]string(nil), r.PlannedDeletes...)
			}
			if r.Notes != nil {
				rc.Notes = append([]string(nil), r.Notes...)
			}
			out.RecentRuns[i] = rc
		}
	}
	return out
}

// ConnectorView is the sanitized API response payload for a connector.
type ConnectorView struct {
	Config           ConnectorConfig      `json:"config"`
	CredentialStatus map[string]bool      `json:"credential_status"`
	State            ConnectorCursorState `json:"state"`
	KnownDocsCount   int                  `json:"known_docs_count"`
	Running          bool                 `json:"running"`
	WebhookURL       string               `json:"webhook_url,omitempty"`
}

// TestConnectionResult reports lightweight connectivity and credential validation status.
type TestConnectionResult struct {
	OK        bool           `json:"ok"`
	Type      string         `json:"type"`
	Message   string         `json:"message"`
	Details   map[string]any `json:"details,omitempty"`
	LatencyMs float64        `json:"latency_ms"`
}

// ConnectionTester is optionally implemented by SourceConnector adapters for lightweight connectivity probes.
type ConnectionTester interface {
	TestConnection(ctx context.Context, cfg ConnectorConfig) (TestConnectionResult, error)
}

// SyncBatch is the canonical output returned by a SourceConnector.Fetch invocation.
type SyncBatch struct {
	Upserts        []model.DocumentEnvelope
	Deletes        []string
	NextCursor     string
	NextKnownDocs  map[string]DocTrackEntry
	IsFullSnapshot bool
	ScannedCount   int
	UnchangedCount int
	SkippedCount   int
	Notes          []string
}

// SyncRequest controls a single connector sync invocation.
type SyncRequest struct {
	Mode   string `json:"mode,omitempty"` // incremental | full
	DryRun bool   `json:"dry_run,omitempty"`
}

// DeleteResult reports the outcome of deleting a connector (and optionally purging its synced documents).
type DeleteResult struct {
	Status      string                 `json:"status"`
	TenantID    string                 `json:"tenant_id"`
	ConnectorID string                 `json:"connector_id"`
	PurgeDocs   bool                   `json:"purge_docs"`
	PurgeReport *model.ReconcileReport `json:"purge_report,omitempty"`
}

// SourceConnector defines the unified enterprise knowledge source adapter interface.
type SourceConnector interface {
	Type() string
	Validate(cfg ConnectorConfig) error
	Fetch(ctx context.Context, cfg ConnectorConfig, state ConnectorCursorState, full bool) (SyncBatch, error)
}

// NormalizeConnectorType maps aliases (e.g. lark -> feishu) to canonical connector types.
func NormalizeConnectorType(raw string) string {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "git", "github", "gitlab":
		return ConnectorTypeGit
	case "confluence":
		return ConnectorTypeConfluence
	case "feishu", "lark":
		return ConnectorTypeFeishu
	default:
		return strings.ToLower(strings.TrimSpace(raw))
	}
}

// ValidateEnvVarName verifies that an env-var reference is a safe identifier and not an inline secret.
func ValidateEnvVarName(field, name string) error {
	name = strings.TrimSpace(name)
	if name == "" {
		return nil
	}
	if !validEnvVarNamePattern.MatchString(name) {
		return fmt.Errorf("%s must be a valid environment variable name (matching ^[A-Za-z_][A-Za-z0-9_]*$), never a plaintext secret", field)
	}
	return nil
}

// LookupEnvNonEmpty reports whether an environment variable is set to a non-empty value.
func LookupEnvNonEmpty(envName string) bool {
	envName = strings.TrimSpace(envName)
	if envName == "" {
		return false
	}
	return strings.TrimSpace(os.Getenv(envName)) != ""
}

// ResolveEnvSecret reads a credential from the named environment variable.
func ResolveEnvSecret(envName string) (string, error) {
	envName = strings.TrimSpace(envName)
	if envName == "" {
		return "", nil
	}
	if err := ValidateEnvVarName("env_var", envName); err != nil {
		return "", err
	}
	val := strings.TrimSpace(os.Getenv(envName))
	if val == "" {
		return "", fmt.Errorf("environment variable %s is not set or empty", envName)
	}
	return val, nil
}

// NormalizeCommonConfig canonicalizes shared connector metadata before type-specific validation.
func NormalizeCommonConfig(cfg *ConnectorConfig) error {
	cfg.Type = NormalizeConnectorType(cfg.Type)
	cfg.TenantID = strings.TrimSpace(cfg.TenantID)
	if cfg.TenantID == "" {
		return errors.New("tenant_id is required")
	}
	cfg.Name = strings.TrimSpace(cfg.Name)
	cfg.ConnectorID = strings.TrimSpace(cfg.ConnectorID)
	if cfg.ConnectorID == "" {
		base := slugify(cfg.Name)
		if base == "" {
			base = cfg.Type + "-source"
		}
		cfg.ConnectorID = base
	}
	if !validConnectorIDPattern.MatchString(cfg.ConnectorID) {
		return fmt.Errorf("invalid connector_id %q: must match ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$", cfg.ConnectorID)
	}
	if cfg.Name == "" {
		cfg.Name = cfg.ConnectorID
	}
	cfg.KBID = strings.TrimSpace(cfg.KBID)
	if cfg.KBID == "" {
		cfg.KBID = "default"
	}
	cfg.SourceSystem = strings.TrimSpace(cfg.SourceSystem)
	if cfg.SourceSystem == "" {
		cfg.SourceSystem = fmt.Sprintf("connector:%s:%s", cfg.Type, cfg.ConnectorID)
	}
	if cfg.PollIntervalSeconds < 0 {
		return errors.New("poll_interval_seconds must be >= 0")
	}

	cleanedScopes, err := sanitizeACLScopes(cfg.ACLScopes)
	if err != nil {
		return err
	}
	if len(cleanedScopes) == 0 {
		return errors.New("acl_scopes must contain at least one valid scope (wildcard '*' is forbidden)")
	}
	cfg.ACLScopes = cleanedScopes
	return nil
}

// ValidateSafeHTTPURL checks that rawURL is an http/https URL without embedded userinfo credentials.
func ValidateSafeHTTPURL(field, rawURL string) (string, error) {
	rawURL = strings.TrimRight(strings.TrimSpace(rawURL), "/")
	if rawURL == "" {
		return "", fmt.Errorf("%s is required", field)
	}
	u, err := url.Parse(rawURL)
	if err != nil {
		return "", fmt.Errorf("invalid %s: %w", field, err)
	}
	scheme := strings.ToLower(u.Scheme)
	if scheme != "http" && scheme != "https" {
		return "", fmt.Errorf("%s must use http or https scheme", field)
	}
	if strings.TrimSpace(u.Host) == "" {
		return "", fmt.Errorf("%s must include a valid host", field)
	}
	if u.User != nil {
		return "", fmt.Errorf("%s must not embed credentials in URL; use *_env instead", field)
	}
	return rawURL, nil
}

// SanitizeRelPath cleans a slash-separated relative path and rejects traversal outside root.
func SanitizeRelPath(raw string) (string, error) {
	s := strings.ReplaceAll(strings.TrimSpace(raw), "\\", "/")
	if s == "" {
		return "", nil
	}
	if strings.HasPrefix(s, "/") {
		return "", fmt.Errorf("path %q must be relative, not absolute", raw)
	}
	if strings.HasPrefix(s, "-") {
		return "", fmt.Errorf("path %q must not start with '-'", raw)
	}
	cleaned := path.Clean(s)
	if cleaned == "." {
		return "", nil
	}
	if cleaned == ".." || strings.HasPrefix(cleaned, "../") {
		return "", fmt.Errorf("path %q escapes repository root", raw)
	}
	return cleaned, nil
}

// RedactString replaces all non-empty secret values in s with [REDACTED].
func RedactString(s string, secrets ...string) string {
	out := s
	for _, sec := range secrets {
		if sec != "" {
			out = strings.ReplaceAll(out, sec, "[REDACTED]")
		}
	}
	return out
}

func sanitizeACLScopes(scopes []string) ([]string, error) {
	out := make([]string, 0, len(scopes))
	seen := make(map[string]struct{}, len(scopes))
	for _, raw := range scopes {
		s := strings.TrimSpace(raw)
		if s == "" {
			continue
		}
		if s == "*" {
			return nil, errors.New("wildcard '*' is forbidden in acl_scopes")
		}
		if _, ok := seen[s]; !ok {
			seen[s] = struct{}{}
			out = append(out, s)
		}
	}
	sort.Strings(out)
	return out, nil
}

func slugify(raw string) string {
	s := strings.ToLower(strings.TrimSpace(raw))
	s = nonSlugChars.ReplaceAllString(s, "-")
	s = strings.Trim(s, "-._")
	if len(s) > 48 {
		s = strings.TrimRight(s[:48], "-._")
	}
	return s
}

func cloneKnownDocs(src map[string]DocTrackEntry) map[string]DocTrackEntry {
	out := make(map[string]DocTrackEntry, len(src))
	for k, v := range src {
		out[k] = v
	}
	return out
}
