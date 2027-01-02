package connectors

import (
	"bytes"
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"know-ai/gateway-sync/internal/model"
)

const defaultGitCommandTimeout = 60 * time.Second

// GitConnector synchronizes documentation files from a local Git repository or read-only remote HTTPS repository.
type GitConnector struct {
	CommandTimeout time.Duration
}

// NewGitConnector constructs a GitConnector with safe default command timeout.
func NewGitConnector() *GitConnector {
	return &GitConnector{
		CommandTimeout: defaultGitCommandTimeout,
	}
}

func (g *GitConnector) Type() string {
	return ConnectorTypeGit
}

func (g *GitConnector) Validate(cfg ConnectorConfig) error {
	s := cfg.Settings
	if s.RepoPath == "" && s.RepoURL == "" {
		return errors.New("git connector requires either settings.repo_path or settings.repo_url")
	}
	if s.RepoPath != "" && s.RepoURL != "" {
		return errors.New("git connector cannot specify both settings.repo_path and settings.repo_url")
	}
	if s.RepoPath != "" {
		if strings.HasPrefix(s.RepoPath, "-") {
			return errors.New("settings.repo_path must not start with '-'")
		}
		if strings.ContainsRune(s.RepoPath, 0) {
			return errors.New("settings.repo_path contains invalid NUL byte")
		}
	}
	if s.RepoURL != "" {
		if _, err := ValidateSafeHTTPURL("settings.repo_url", s.RepoURL); err != nil {
			return err
		}
	}
	if s.Branch != "" {
		if strings.HasPrefix(s.Branch, "-") || strings.Contains(s.Branch, "..") || strings.ContainsAny(s.Branch, " \t\r\n") {
			return fmt.Errorf("invalid settings.branch %q", s.Branch)
		}
	}
	if s.PathPrefix != "" {
		if _, err := SanitizeRelPath(s.PathPrefix); err != nil {
			return fmt.Errorf("invalid settings.path_prefix: %w", err)
		}
	}
	if err := ValidateEnvVarName("settings.token_env", s.TokenEnv); err != nil {
		return err
	}
	if s.MaxFileBytes < 0 || s.MaxFileBytes > 32<<20 {
		return errors.New("settings.max_file_bytes must be between 1 and 33554432")
	}
	return nil
}

// TestConnection verifies repository accessibility and resolves HEAD SHA without writing documents.
func (g *GitConnector) TestConnection(ctx context.Context, cfg ConnectorConfig) (TestConnectionResult, error) {
	if err := g.Validate(cfg); err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	s := cfg.Settings
	if s.RepoPath != "" {
		cleanDir := filepath.Clean(s.RepoPath)
		info, err := os.Stat(cleanDir)
		if err != nil {
			return TestConnectionResult{OK: false, Message: fmt.Sprintf("repo_path not accessible: %v", err)}, err
		}
		if !info.IsDir() {
			err = fmt.Errorf("repo_path %q is not a directory", cleanDir)
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		headSHA, branch, err := g.resolveHead(ctx, cleanDir, s.Branch, nil)
		if err != nil {
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		return TestConnectionResult{
			OK:      true,
			Message: fmt.Sprintf("本地 Git 仓库可达（分支 %s，HEAD %s）", branch, shortSHA(headSHA)),
			Details: map[string]any{
				"repo_path": cleanDir,
				"branch":    branch,
				"head_sha":  headSHA,
			},
		}, nil
	}

	var extraEnv []string
	var redactSecrets []string
	if s.TokenEnv != "" {
		tok, tokErr := ResolveEnvSecret(s.TokenEnv)
		if tokErr != nil {
			return TestConnectionResult{OK: false, Message: tokErr.Error()}, tokErr
		}
		redactSecrets = append(redactSecrets, tok)
		user := s.Username
		if user == "" {
			user = "x-access-token"
		}
		basic := base64.StdEncoding.EncodeToString([]byte(user + ":" + tok))
		extraEnv = append(extraEnv,
			"GIT_CONFIG_COUNT=1",
			"GIT_CONFIG_KEY_0=http.extraHeader",
			"GIT_CONFIG_VALUE_0=AUTHORIZATION: Basic "+basic,
		)
	}
	args := []string{"ls-remote", "--heads", "--", s.RepoURL}
	if s.Branch != "" {
		args = append(args, "refs/heads/"+s.Branch)
	}
	out, err := g.runGit(ctx, "", extraEnv, redactSecrets, args...)
	if err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	lines := strings.Split(strings.TrimSpace(string(out)), "\n")
	headSHA := ""
	branches := make([]string, 0)
	for _, line := range lines {
		fields := strings.Fields(line)
		if len(fields) >= 2 {
			if headSHA == "" {
				headSHA = fields[0]
			}
			branches = append(branches, strings.TrimPrefix(fields[1], "refs/heads/"))
		}
	}
	if s.Branch != "" && len(branches) == 0 {
		err = fmt.Errorf("branch %q not found on remote repository", s.Branch)
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	return TestConnectionResult{
		OK:      true,
		Message: fmt.Sprintf("远端 Git 仓库可达（发现 %d 个分支，HEAD %s）", len(branches), shortSHA(headSHA)),
		Details: map[string]any{
			"repo_url": s.RepoURL,
			"branch":   s.Branch,
			"head_sha": headSHA,
			"branches": branches,
		},
	}, nil
}

func (g *GitConnector) Fetch(ctx context.Context, cfg ConnectorConfig, state ConnectorCursorState, full bool) (SyncBatch, error) {
	if err := g.Validate(cfg); err != nil {
		return SyncBatch{}, err
	}
	s := cfg.Settings
	maxBytes := s.MaxFileBytes
	if maxBytes <= 0 {
		maxBytes = DefaultMaxFileBytes
	}
	pathPrefix, err := SanitizeRelPath(s.PathPrefix)
	if err != nil {
		return SyncBatch{}, err
	}

	repoDir := ""
	var redactSecrets []string

	if s.RepoPath != "" {
		cleanDir := filepath.Clean(s.RepoPath)
		info, statErr := os.Stat(cleanDir)
		if statErr != nil {
			return SyncBatch{}, fmt.Errorf("git repo_path %q not accessible: %w", cleanDir, statErr)
		}
		if !info.IsDir() {
			return SyncBatch{}, fmt.Errorf("git repo_path %q is not a directory", cleanDir)
		}
		repoDir = cleanDir
	} else {
		var extraEnv []string
		if s.TokenEnv != "" {
			tok, tokErr := ResolveEnvSecret(s.TokenEnv)
			if tokErr != nil {
				return SyncBatch{}, tokErr
			}
			redactSecrets = append(redactSecrets, tok)
			user := s.Username
			if user == "" {
				user = "x-access-token"
			}
			basic := base64.StdEncoding.EncodeToString([]byte(user + ":" + tok))
			extraEnv = append(extraEnv,
				"GIT_CONFIG_COUNT=1",
				"GIT_CONFIG_KEY_0=http.extraHeader",
				"GIT_CONFIG_VALUE_0=AUTHORIZATION: Basic "+basic,
			)
		}

		tmpDir, mkErr := os.MkdirTemp("", "knowai-git-sync-*")
		if mkErr != nil {
			return SyncBatch{}, fmt.Errorf("create temp git dir: %w", mkErr)
		}
		defer func() { _ = os.RemoveAll(tmpDir) }()

		cloneArgs := []string{"clone", "--bare"}
		if s.Branch != "" {
			cloneArgs = append(cloneArgs, "--branch", s.Branch)
		}
		cloneArgs = append(cloneArgs, "--", s.RepoURL, tmpDir)
		if _, err := g.runGit(ctx, "", extraEnv, redactSecrets, cloneArgs...); err != nil {
			return SyncBatch{}, fmt.Errorf("git clone failed: %w", err)
		}
		repoDir = tmpDir
	}

	headSHA, resolvedBranch, err := g.resolveHead(ctx, repoDir, s.Branch, redactSecrets)
	if err != nil {
		return SyncBatch{}, err
	}
	commitTimeOut, err := g.runGit(ctx, repoDir, nil, redactSecrets, "show", "-s", "--format=%cI", headSHA)
	if err != nil {
		return SyncBatch{}, fmt.Errorf("git commit timestamp: %w", err)
	}
	commitTime := normalizeRFC3339(strings.TrimSpace(string(commitTimeOut)))

	// Incremental fast path: HEAD unchanged -> 0 reads, 0 writes.
	if !full && state.Cursor != "" && state.Cursor == headSHA {
		return SyncBatch{
			NextCursor:     headSHA,
			NextKnownDocs:  cloneKnownDocs(state.KnownDocs),
			IsFullSnapshot: false,
			ScannedCount:   0,
			UnchangedCount: len(state.KnownDocs),
			Notes:          []string{"HEAD commit unchanged; skipped file reads"},
		}, nil
	}

	var notes []string
	doFull := full || state.Cursor == ""
	if !doFull {
		// Verify last cursor commit is an ancestor of current HEAD (detects force-push / rewritten history).
		if _, ancErr := g.runGit(ctx, repoDir, nil, redactSecrets, "merge-base", "--is-ancestor", state.Cursor, headSHA); ancErr != nil {
			doFull = true
			notes = append(notes, fmt.Sprintf("previous cursor %s is not an ancestor of %s (rewritten history); fell back to full snapshot", shortSHA(state.Cursor), shortSHA(headSHA)))
		}
	}

	if doFull {
		return g.fetchFull(ctx, repoDir, cfg, headSHA, resolvedBranch, commitTime, pathPrefix, maxBytes, notes, redactSecrets)
	}
	return g.fetchIncremental(ctx, repoDir, cfg, state, headSHA, resolvedBranch, commitTime, pathPrefix, maxBytes, notes, redactSecrets)
}

func (g *GitConnector) fetchFull(
	ctx context.Context,
	repoDir string,
	cfg ConnectorConfig,
	headSHA, resolvedBranch, commitTime, pathPrefix string,
	maxBytes int64,
	notes []string,
	redactSecrets []string,
) (SyncBatch, error) {
	out, err := g.runGit(ctx, repoDir, nil, redactSecrets, "ls-tree", "-r", "-z", "--name-only", headSHA)
	if err != nil {
		return SyncBatch{}, fmt.Errorf("git ls-tree: %w", err)
	}

	rawPaths := splitNullTerminated(out)
	sort.Strings(rawPaths)

	batch := SyncBatch{
		Upserts:        make([]model.DocumentEnvelope, 0),
		Deletes:        nil,
		NextCursor:     headSHA,
		NextKnownDocs:  make(map[string]DocTrackEntry),
		IsFullSnapshot: true,
		Notes:          notes,
	}

	for _, rawPath := range rawPaths {
		relPath, pathErr := SanitizeRelPath(rawPath)
		if pathErr != nil || relPath == "" {
			batch.SkippedCount++
			continue
		}
		if !matchesGitFilters(relPath, pathPrefix, cfg.Settings.IncludeGlobs, cfg.Settings.ExcludeGlobs) {
			continue
		}
		batch.ScannedCount++

		env, skipped, readErr := g.readBlobEnvelope(ctx, repoDir, cfg, headSHA, resolvedBranch, commitTime, relPath, maxBytes, redactSecrets)
		if readErr != nil {
			return SyncBatch{}, readErr
		}
		if skipped {
			batch.SkippedCount++
			continue
		}
		batch.Upserts = append(batch.Upserts, env)
		batch.NextKnownDocs[relPath] = DocTrackEntry{
			DocID:       env.DocID,
			Version:     headSHA,
			EditTime:    commitTime,
			ContentHash: env.ContentHash,
		}
	}
	return batch, nil
}

func (g *GitConnector) fetchIncremental(
	ctx context.Context,
	repoDir string,
	cfg ConnectorConfig,
	state ConnectorCursorState,
	headSHA, resolvedBranch, commitTime, pathPrefix string,
	maxBytes int64,
	notes []string,
	redactSecrets []string,
) (SyncBatch, error) {
	diffRange := state.Cursor + ".." + headSHA
	out, err := g.runGit(ctx, repoDir, nil, redactSecrets, "diff", "--name-status", "-M", "-z", diffRange)
	if err != nil {
		return SyncBatch{}, fmt.Errorf("git diff %s: %w", diffRange, err)
	}

	changes := parseGitNameStatusZ(out)
	nextKnown := cloneKnownDocs(state.KnownDocs)

	upsertPaths := make(map[string]struct{})
	deletePaths := make(map[string]struct{})

	for _, ch := range changes {
		switch ch.status {
		case 'A', 'M', 'T':
			rel, pErr := SanitizeRelPath(ch.path)
			if pErr != nil || rel == "" {
				continue
			}
			if matchesGitFilters(rel, pathPrefix, cfg.Settings.IncludeGlobs, cfg.Settings.ExcludeGlobs) {
				upsertPaths[rel] = struct{}{}
				delete(deletePaths, rel)
			}
		case 'D':
			rel, pErr := SanitizeRelPath(ch.path)
			if pErr != nil || rel == "" {
				continue
			}
			if _, known := nextKnown[rel]; known || matchesGitFilters(rel, pathPrefix, cfg.Settings.IncludeGlobs, cfg.Settings.ExcludeGlobs) {
				deletePaths[rel] = struct{}{}
				delete(upsertPaths, rel)
			}
		case 'R':
			oldRel, oldErr := SanitizeRelPath(ch.oldPath)
			newRel, newErr := SanitizeRelPath(ch.path)
			if oldErr == nil && oldRel != "" {
				if _, known := nextKnown[oldRel]; known || matchesGitFilters(oldRel, pathPrefix, cfg.Settings.IncludeGlobs, cfg.Settings.ExcludeGlobs) {
					deletePaths[oldRel] = struct{}{}
				}
			}
			if newErr == nil && newRel != "" {
				if matchesGitFilters(newRel, pathPrefix, cfg.Settings.IncludeGlobs, cfg.Settings.ExcludeGlobs) {
					upsertPaths[newRel] = struct{}{}
					delete(deletePaths, newRel)
				}
			}
		case 'C':
			newRel, newErr := SanitizeRelPath(ch.path)
			if newErr == nil && newRel != "" {
				if matchesGitFilters(newRel, pathPrefix, cfg.Settings.IncludeGlobs, cfg.Settings.ExcludeGlobs) {
					upsertPaths[newRel] = struct{}{}
					delete(deletePaths, newRel)
				}
			}
		}
	}

	sortedDeletes := make([]string, 0, len(deletePaths))
	for p := range deletePaths {
		sortedDeletes = append(sortedDeletes, p)
	}
	sort.Strings(sortedDeletes)

	sortedUpserts := make([]string, 0, len(upsertPaths))
	for p := range upsertPaths {
		sortedUpserts = append(sortedUpserts, p)
	}
	sort.Strings(sortedUpserts)

	batch := SyncBatch{
		Upserts:        make([]model.DocumentEnvelope, 0, len(sortedUpserts)),
		Deletes:        make([]string, 0, len(sortedDeletes)),
		NextCursor:     headSHA,
		NextKnownDocs:  nextKnown,
		IsFullSnapshot: false,
		ScannedCount:   len(sortedUpserts) + len(sortedDeletes),
		Notes:          notes,
	}

	for _, relPath := range sortedDeletes {
		docID := gitDocID(cfg.ConnectorID, relPath)
		if entry, ok := nextKnown[relPath]; ok && entry.DocID != "" {
			docID = entry.DocID
		}
		batch.Deletes = append(batch.Deletes, docID)
		delete(batch.NextKnownDocs, relPath)
	}

	for _, relPath := range sortedUpserts {
		env, skipped, readErr := g.readBlobEnvelope(ctx, repoDir, cfg, headSHA, resolvedBranch, commitTime, relPath, maxBytes, redactSecrets)
		if readErr != nil {
			return SyncBatch{}, readErr
		}
		if skipped {
			batch.SkippedCount++
			continue
		}
		batch.Upserts = append(batch.Upserts, env)
		batch.NextKnownDocs[relPath] = DocTrackEntry{
			DocID:       env.DocID,
			Version:     headSHA,
			EditTime:    commitTime,
			ContentHash: env.ContentHash,
		}
	}

	// Count remaining unchanged docs
	unchanged := 0
	for relPath := range state.KnownDocs {
		if _, up := upsertPaths[relPath]; up {
			continue
		}
		if _, del := deletePaths[relPath]; del {
			continue
		}
		unchanged++
	}
	batch.UnchangedCount = unchanged
	return batch, nil
}

func (g *GitConnector) readBlobEnvelope(
	ctx context.Context,
	repoDir string,
	cfg ConnectorConfig,
	headSHA, resolvedBranch, commitTime, relPath string,
	maxBytes int64,
	redactSecrets []string,
) (model.DocumentEnvelope, bool, error) {
	spec := headSHA + ":" + relPath
	sizeOut, err := g.runGit(ctx, repoDir, nil, redactSecrets, "cat-file", "-s", spec)
	if err != nil {
		return model.DocumentEnvelope{}, false, fmt.Errorf("git cat-file -s %s: %w", relPath, err)
	}
	size, parseErr := strconv.ParseInt(strings.TrimSpace(string(sizeOut)), 10, 64)
	if parseErr != nil {
		return model.DocumentEnvelope{}, false, fmt.Errorf("parse git blob size for %s: %w", relPath, parseErr)
	}
	if size <= 0 || size > maxBytes {
		return model.DocumentEnvelope{}, true, nil
	}

	raw, err := g.runGit(ctx, repoDir, nil, redactSecrets, "show", spec)
	if err != nil {
		return model.DocumentEnvelope{}, false, fmt.Errorf("git show %s: %w", relPath, err)
	}
	// Skip binary files containing NUL bytes or invalid UTF-8
	if bytes.IndexByte(raw, 0) >= 0 || !utf8.Valid(raw) {
		return model.DocumentEnvelope{}, true, nil
	}
	content := strings.TrimSpace(string(raw))
	if content == "" {
		return model.DocumentEnvelope{}, true, nil
	}

	docID := gitDocID(cfg.ConnectorID, relPath)
	srcFmt := inferFormatFromPath(relPath)
	title := ExtractMarkdownTitle(content, path.Base(relPath))

	env := model.DocumentEnvelope{
		DocID:        docID,
		DocFamily:    docID,
		Source:       cfg.SourceSystem,
		TenantID:     cfg.TenantID,
		KBID:         cfg.KBID,
		SourceFormat: srcFmt,
		ACLScopes:    append([]string(nil), cfg.ACLScopes...),
		Version:      shortSHA(headSHA),
		EffectiveAt:  commitTime,
		RawContent:   string(raw),
		Metadata: map[string]any{
			"title":          title,
			"source_path":    relPath,
			"commit_sha":     headSHA,
			"branch":         resolvedBranch,
			"connector_id":   cfg.ConnectorID,
			"connector_type": ConnectorTypeGit,
		},
	}
	env.Normalize()
	return env, false, nil
}

func (g *GitConnector) resolveHead(ctx context.Context, repoDir, branch string, redactSecrets []string) (string, string, error) {
	if branch == "" {
		out, err := g.runGit(ctx, repoDir, nil, redactSecrets, "rev-parse", "--verify", "HEAD^{commit}")
		if err != nil {
			return "", "", fmt.Errorf("resolve git HEAD: %w", err)
		}
		sha := strings.TrimSpace(string(out))
		bName := "HEAD"
		if bOut, bErr := g.runGit(ctx, repoDir, nil, redactSecrets, "symbolic-ref", "--short", "HEAD"); bErr == nil {
			if trimmed := strings.TrimSpace(string(bOut)); trimmed != "" {
				bName = trimmed
			}
		}
		return sha, bName, nil
	}

	candidates := []string{
		"refs/heads/" + branch + "^{commit}",
		"refs/remotes/origin/" + branch + "^{commit}",
		branch + "^{commit}",
	}
	var lastErr error
	for _, ref := range candidates {
		out, err := g.runGit(ctx, repoDir, nil, redactSecrets, "rev-parse", "--verify", ref)
		if err == nil {
			return strings.TrimSpace(string(out)), branch, nil
		}
		lastErr = err
	}
	return "", "", fmt.Errorf("resolve git branch %q: %w", branch, lastErr)
}

func (g *GitConnector) runGit(ctx context.Context, repoDir string, extraEnv, redactSecrets []string, args ...string) ([]byte, error) {
	timeout := g.CommandTimeout
	if timeout <= 0 {
		timeout = defaultGitCommandTimeout
	}
	cmdCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	fullArgs := make([]string, 0, len(args)+2)
	if repoDir != "" {
		fullArgs = append(fullArgs, "-C", repoDir)
	}
	fullArgs = append(fullArgs, args...)

	cmd := exec.CommandContext(cmdCtx, "git", fullArgs...)
	env := append([]string(nil), os.Environ()...)
	env = append(env, "GIT_TERMINAL_PROMPT=0", "LC_ALL=C")
	env = append(env, extraEnv...)
	cmd.Env = env

	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		errMsg := strings.TrimSpace(stderr.String())
		if errMsg == "" {
			errMsg = err.Error()
		}
		return nil, errors.New(RedactString(errMsg, redactSecrets...))
	}
	return stdout.Bytes(), nil
}

type gitDiffChange struct {
	status  byte
	oldPath string
	path    string
}

func parseGitNameStatusZ(raw []byte) []gitDiffChange {
	tokens := splitNullTerminated(raw)
	changes := make([]gitDiffChange, 0)
	for i := 0; i < len(tokens); {
		statusToken := tokens[i]
		i++
		if statusToken == "" {
			continue
		}
		code := statusToken[0]
		switch code {
		case 'R', 'C':
			if i+1 < len(tokens) {
				changes = append(changes, gitDiffChange{
					status:  code,
					oldPath: tokens[i],
					path:    tokens[i+1],
				})
				i += 2
			}
		default:
			if i < len(tokens) {
				changes = append(changes, gitDiffChange{
					status: code,
					path:   tokens[i],
				})
				i++
			}
		}
	}
	return changes
}

func splitNullTerminated(raw []byte) []string {
	if len(raw) == 0 {
		return nil
	}
	parts := bytes.Split(raw, []byte{0})
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		if len(p) > 0 {
			out = append(out, string(p))
		}
	}
	return out
}

func gitDocID(connectorID, relPath string) string {
	return fmt.Sprintf("git:%s:%s", connectorID, relPath)
}

func shortSHA(sha string) string {
	sha = strings.TrimSpace(sha)
	if len(sha) > 12 {
		return sha[:12]
	}
	return sha
}

func inferFormatFromPath(relPath string) string {
	ext := strings.ToLower(strings.TrimPrefix(path.Ext(relPath), "."))
	switch ext {
	case "md", "markdown":
		return "md"
	case "txt":
		return "txt"
	case "csv":
		return "csv"
	case "json":
		return "json"
	default:
		return "md"
	}
}

func normalizeRFC3339(raw string) string {
	if raw == "" {
		return time.Now().UTC().Format(time.RFC3339)
	}
	if t, err := time.Parse(time.RFC3339, raw); err == nil {
		return t.UTC().Format(time.RFC3339)
	}
	return raw
}

func matchesGitFilters(relPath, pathPrefix string, includeGlobs, excludeGlobs []string) bool {
	if pathPrefix != "" {
		if relPath != pathPrefix && !strings.HasPrefix(relPath, pathPrefix+"/") {
			return false
		}
	}
	for _, ex := range excludeGlobs {
		if matchGlob(ex, relPath) {
			return false
		}
	}
	if len(includeGlobs) == 0 {
		return true
	}
	for _, inc := range includeGlobs {
		if matchGlob(inc, relPath) {
			return true
		}
	}
	return false
}

// matchGlob supports '*', '?', and recursive '**' path matching.
// Patterns without '/' match both the full path and the file basename (e.g. "*.md" matches "docs/a.md").
func matchGlob(pattern, relPath string) bool {
	pattern = strings.TrimPrefix(strings.ReplaceAll(strings.TrimSpace(pattern), "\\", "/"), "./")
	relPath = strings.TrimPrefix(strings.ReplaceAll(strings.TrimSpace(relPath), "\\", "/"), "./")
	if pattern == "" {
		return false
	}
	if !strings.Contains(pattern, "/") {
		if ok, _ := path.Match(pattern, path.Base(relPath)); ok {
			return true
		}
		if ok, _ := path.Match(pattern, relPath); ok {
			return true
		}
		return false
	}
	patSegs := strings.Split(pattern, "/")
	pathSegs := strings.Split(relPath, "/")
	return matchSegments(patSegs, pathSegs)
}

func matchSegments(patSegs, pathSegs []string) bool {
	if len(patSegs) == 0 {
		return len(pathSegs) == 0
	}
	if patSegs[0] == "**" {
		// '**' matches zero segments OR consumes one path segment and retries.
		if matchSegments(patSegs[1:], pathSegs) {
			return true
		}
		if len(pathSegs) > 0 && matchSegments(patSegs, pathSegs[1:]) {
			return true
		}
		return false
	}
	if len(pathSegs) == 0 {
		return false
	}
	ok, err := path.Match(patSegs[0], pathSegs[0])
	if err != nil || !ok {
		return false
	}
	return matchSegments(patSegs[1:], pathSegs[1:])
}
