package connectors

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"

	"know-ai/gateway-sync/internal/model"
)

// ConfluenceConnector syncs pages from Confluence Cloud REST v2 or Server/DC REST v1.
type ConfluenceConnector struct {
	HTTPClient *http.Client
	RetryCfg   retryHTTPConfig
}

// NewConfluenceConnector creates a ConfluenceConnector with bounded 429 Retry-After backoff.
func NewConfluenceConnector(client *http.Client) *ConfluenceConnector {
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	return &ConfluenceConnector{
		HTTPClient: client,
		RetryCfg:   defaultRetryHTTPConfig(),
	}
}

func (c *ConfluenceConnector) Type() string {
	return ConnectorTypeConfluence
}

func (c *ConfluenceConnector) Validate(cfg ConnectorConfig) error {
	s := cfg.Settings
	if _, err := ValidateSafeHTTPURL("settings.base_url", s.BaseURL); err != nil {
		return err
	}
	if strings.TrimSpace(s.SpaceKey) == "" {
		return errors.New("settings.space_key is required")
	}
	apiMode := strings.ToLower(strings.TrimSpace(s.APIMode))
	if apiMode != "" && apiMode != "v1" && apiMode != "v2" {
		return fmt.Errorf("settings.api_mode must be 'v1' or 'v2', got %q", s.APIMode)
	}
	authMode := strings.ToLower(strings.TrimSpace(s.AuthMode))
	if authMode != "" && authMode != "bearer" && authMode != "basic" {
		return fmt.Errorf("settings.auth_mode must be 'bearer' or 'basic', got %q", s.AuthMode)
	}
	if authMode == "basic" && strings.TrimSpace(s.Email) == "" {
		return errors.New("settings.email is required when settings.auth_mode is 'basic'")
	}
	if strings.TrimSpace(s.TokenEnv) == "" {
		return errors.New("settings.token_env is required")
	}
	if err := ValidateEnvVarName("settings.token_env", s.TokenEnv); err != nil {
		return err
	}
	return nil
}

// TestConnection verifies Confluence credentials and target space reachability without fetching pages.
func (c *ConfluenceConnector) TestConnection(ctx context.Context, cfg ConnectorConfig) (TestConnectionResult, error) {
	if err := c.Validate(cfg); err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	s := cfg.Settings
	token, err := ResolveEnvSecret(s.TokenEnv)
	if err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	authHeader := buildConfluenceAuthHeader(s.AuthMode, s.Email, token)
	mode := strings.ToLower(strings.TrimSpace(s.APIMode))
	if mode == "" {
		mode = "v2"
	}

	if mode == "v1" {
		reqURL := fmt.Sprintf("%s/rest/api/space/%s", strings.TrimRight(s.BaseURL, "/"), url.PathEscape(s.SpaceKey))
		st, _, body, err := c.getJSON(ctx, reqURL, authHeader, token)
		if err != nil {
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		if st < 200 || st >= 300 {
			err = fmt.Errorf("confluence v1 space probe returned HTTP %d: %s", st, truncateMsg(RedactString(string(body), token)))
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		var sp struct {
			Key  string `json:"key"`
			Name string `json:"name"`
			Type string `json:"type"`
		}
		_ = json.Unmarshal(body, &sp)
		return TestConnectionResult{
			OK:      true,
			Message: fmt.Sprintf("Confluence v1 空间 %s（%s）连通正常", firstNonEmpty(sp.Key, s.SpaceKey), sp.Name),
			Details: map[string]any{
				"api_mode":   "v1",
				"space_key":  firstNonEmpty(sp.Key, s.SpaceKey),
				"space_name": sp.Name,
			},
		}, nil
	}

	reqURL := fmt.Sprintf("%s/api/v2/spaces?keys=%s&limit=1", strings.TrimRight(s.BaseURL, "/"), url.QueryEscape(s.SpaceKey))
	st, _, body, err := c.getJSON(ctx, reqURL, authHeader, token)
	if err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	if st < 200 || st >= 300 {
		err = fmt.Errorf("confluence v2 space probe returned HTTP %d: %s", st, truncateMsg(RedactString(string(body), token)))
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	var resp struct {
		Results []struct {
			ID   string `json:"id"`
			Key  string `json:"key"`
			Name string `json:"name"`
		} `json:"results"`
	}
	if err := json.Unmarshal(body, &resp); err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	if len(resp.Results) == 0 {
		err = fmt.Errorf("confluence space %q not found", s.SpaceKey)
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	sp := resp.Results[0]
	return TestConnectionResult{
		OK:      true,
		Message: fmt.Sprintf("Confluence v2 空间 %s（ID %s）连通正常", firstNonEmpty(sp.Key, s.SpaceKey), sp.ID),
		Details: map[string]any{
			"api_mode":   "v2",
			"space_id":   sp.ID,
			"space_key":  firstNonEmpty(sp.Key, s.SpaceKey),
			"space_name": sp.Name,
		},
	}, nil
}

func (c *ConfluenceConnector) Fetch(ctx context.Context, cfg ConnectorConfig, state ConnectorCursorState, full bool) (SyncBatch, error) {
	if err := c.Validate(cfg); err != nil {
		return SyncBatch{}, err
	}
	token, err := ResolveEnvSecret(cfg.Settings.TokenEnv)
	if err != nil {
		return SyncBatch{}, err
	}
	authHeader := buildConfluenceAuthHeader(cfg.Settings.AuthMode, cfg.Settings.Email, token)
	mode := strings.ToLower(strings.TrimSpace(cfg.Settings.APIMode))
	if mode == "" {
		mode = "v2"
	}
	if mode == "v1" {
		return c.fetchV1(ctx, cfg, state, full, authHeader, token)
	}
	return c.fetchV2(ctx, cfg, state, full, authHeader, token)
}

func buildConfluenceAuthHeader(authMode, email, token string) string {
	if strings.ToLower(strings.TrimSpace(authMode)) == "basic" {
		cred := base64.StdEncoding.EncodeToString([]byte(email + ":" + token))
		return "Basic " + cred
	}
	return "Bearer " + token
}

type confluenceV1Response struct {
	Results []confluenceV1Page `json:"results"`
	Start   int                `json:"start"`
	Limit   int                `json:"limit"`
	Size    int                `json:"size"`
	Links   struct {
		Next string `json:"next"`
		Base string `json:"base"`
	} `json:"_links"`
}

type confluenceV1Page struct {
	ID      string `json:"id"`
	Type    string `json:"type"`
	Status  string `json:"status"`
	Title   string `json:"title"`
	Version struct {
		Number int    `json:"number"`
		When   string `json:"when"`
	} `json:"version"`
	Body struct {
		Storage struct {
			Value string `json:"value"`
		} `json:"storage"`
	} `json:"body"`
	Links struct {
		WebUI string `json:"webui"`
	} `json:"_links"`
}

type confluenceV2SpacesResp struct {
	Results []struct {
		ID  string `json:"id"`
		Key string `json:"key"`
	} `json:"results"`
}

type confluenceV2PagesResp struct {
	Results []confluenceV2Page `json:"results"`
	Links   struct {
		Next string `json:"next"`
		Base string `json:"base"`
	} `json:"_links"`
}

type confluenceV2Page struct {
	ID      string `json:"id"`
	Status  string `json:"status"`
	Title   string `json:"title"`
	SpaceID string `json:"spaceId"`
	Version struct {
		Number    int    `json:"number"`
		CreatedAt string `json:"createdAt"`
		When      string `json:"when"`
	} `json:"version"`
	Body struct {
		Storage struct {
			Value string `json:"value"`
		} `json:"storage"`
	} `json:"body"`
	Links struct {
		WebUI string `json:"webui"`
	} `json:"_links"`
}

func (c *ConfluenceConnector) fetchV1(
	ctx context.Context,
	cfg ConnectorConfig,
	state ConnectorCursorState,
	full bool,
	authHeader, secret string,
) (SyncBatch, error) {
	s := cfg.Settings
	limit := s.PageLimit
	if limit <= 0 || limit > 100 {
		limit = 50
	}

	isFull := full || state.Cursor == ""
	cqlParts := []string{
		fmt.Sprintf(`space = "%s"`, escapeCQL(s.SpaceKey)),
		`type = "page"`,
	}
	if !isFull && state.Cursor != "" {
		cqlDate := formatConfluenceCQLDate(state.Cursor)
		if cqlDate != "" {
			cqlParts = append(cqlParts, fmt.Sprintf(`lastModified >= "%s"`, cqlDate))
		}
	}
	if s.CQLFilter != "" {
		cqlParts = append(cqlParts, "("+s.CQLFilter+")")
	}
	cql := strings.Join(cqlParts, " AND ") + " order by lastModified asc"

	start := 0
	var nextURL string
	pages := make([]confluenceV1Page, 0)
	visitedURLs := make(map[string]struct{})

	for pageCount := 0; pageCount < 1000; pageCount++ {
		reqURL := nextURL
		if reqURL == "" {
			q := url.Values{}
			q.Set("cql", cql)
			q.Set("expand", "body.storage,version,space")
			q.Set("limit", strconv.Itoa(limit))
			q.Set("start", strconv.Itoa(start))
			reqURL = s.BaseURL + "/rest/api/content/search?" + q.Encode()
		}
		if _, seen := visitedURLs[reqURL]; seen {
			break
		}
		visitedURLs[reqURL] = struct{}{}

		status, _, body, err := c.getJSON(ctx, reqURL, authHeader, secret)
		if err != nil {
			return SyncBatch{}, err
		}
		if status < 200 || status >= 300 {
			return SyncBatch{}, fmt.Errorf("confluence v1 search returned HTTP %d: %s", status, truncateMsg(RedactString(string(body), secret)))
		}
		var resp confluenceV1Response
		if err := json.Unmarshal(body, &resp); err != nil {
			return SyncBatch{}, fmt.Errorf("decode confluence v1 response: %w", err)
		}
		pages = append(pages, resp.Results...)

		if resp.Links.Next != "" {
			nextURL = resolveNextURL(s.BaseURL, resp.Links.Next)
		} else if len(resp.Results) >= limit && limit > 0 && (resp.Size == 0 || resp.Size >= limit) {
			start += len(resp.Results)
			nextURL = ""
		} else {
			break
		}
	}

	nextKnown := make(map[string]DocTrackEntry)
	if !isFull {
		nextKnown = cloneKnownDocs(state.KnownDocs)
	}
	batch := SyncBatch{
		Upserts:        make([]model.DocumentEnvelope, 0, len(pages)),
		Deletes:        make([]string, 0),
		NextCursor:     state.Cursor,
		NextKnownDocs:  nextKnown,
		IsFullSnapshot: isFull,
		ScannedCount:   len(pages),
	}

	maxCursor := state.Cursor
	deletedSet := make(map[string]struct{})

	for _, p := range pages {
		pageID := strings.TrimSpace(p.ID)
		if pageID == "" {
			batch.SkippedCount++
			continue
		}
		docID := confluenceDocID(cfg.ConnectorID, pageID)
		pageStatus := strings.ToLower(strings.TrimSpace(p.Status))
		when := normalizeConfluenceTime(p.Version.When)
		if isLaterTimestamp(when, maxCursor) {
			maxCursor = when
		}

		if pageStatus != "" && pageStatus != "current" {
			if !isFull {
				deletedSet[docID] = struct{}{}
			}
			delete(batch.NextKnownDocs, pageID)
			continue
		}

		versionStr := fmt.Sprintf("v%d", maxInt(p.Version.Number, 1))
		if !isFull {
			if prev, ok := state.KnownDocs[pageID]; ok && prev.Version == versionStr && (prev.EditTime == when || when == "") {
				batch.UnchangedCount++
				batch.NextKnownDocs[pageID] = prev
				continue
			}
		}

		md := ConfluenceHTMLToMarkdown(p.Title, p.Body.Storage.Value)
		if strings.TrimSpace(md) == "" {
			batch.SkippedCount++
			continue
		}

		env := buildConfluenceEnvelope(cfg, pageID, p.Title, versionStr, when, p.Links.WebUI, md)
		batch.Upserts = append(batch.Upserts, env)
		batch.NextKnownDocs[pageID] = DocTrackEntry{
			DocID:       docID,
			Version:     versionStr,
			EditTime:    when,
			ContentHash: env.ContentHash,
		}
	}

	// Incremental archive/delete detection via lightweight active page ID listing (no body expand).
	if !isFull && len(state.KnownDocs) > 0 {
		activeIDs, supported, listErr := c.listV1ActivePageIDs(ctx, cfg, limit, authHeader, secret)
		if listErr != nil {
			return SyncBatch{}, listErr
		}
		if supported {
			for knownPageID, entry := range state.KnownDocs {
				if _, stillActive := activeIDs[knownPageID]; !stillActive {
					did := entry.DocID
					if did == "" {
						did = confluenceDocID(cfg.ConnectorID, knownPageID)
					}
					deletedSet[did] = struct{}{}
					delete(batch.NextKnownDocs, knownPageID)
				}
			}
		}
	}

	for did := range deletedSet {
		batch.Deletes = append(batch.Deletes, did)
	}
	sort.Strings(batch.Deletes)
	batch.NextCursor = maxCursor
	return batch, nil
}

func (c *ConfluenceConnector) listV1ActivePageIDs(
	ctx context.Context,
	cfg ConnectorConfig,
	limit int,
	authHeader, secret string,
) (map[string]struct{}, bool, error) {
	active := make(map[string]struct{})
	start := 0
	nextURL := ""
	visited := make(map[string]struct{})

	for pageCount := 0; pageCount < 1000; pageCount++ {
		reqURL := nextURL
		if reqURL == "" {
			q := url.Values{}
			q.Set("spaceKey", cfg.Settings.SpaceKey)
			q.Set("type", "page")
			q.Set("status", "current")
			q.Set("limit", strconv.Itoa(limit))
			q.Set("start", strconv.Itoa(start))
			reqURL = cfg.Settings.BaseURL + "/rest/api/content?" + q.Encode()
		}
		if _, seen := visited[reqURL]; seen {
			break
		}
		visited[reqURL] = struct{}{}

		status, _, body, err := c.getJSON(ctx, reqURL, authHeader, secret)
		if err != nil {
			return nil, false, err
		}
		if status == http.StatusNotFound || status == http.StatusMethodNotAllowed || status == http.StatusNotImplemented {
			return nil, false, nil
		}
		if status < 200 || status >= 300 {
			return nil, false, fmt.Errorf("confluence v1 active page list returned HTTP %d: %s", status, truncateMsg(RedactString(string(body), secret)))
		}
		var resp confluenceV1Response
		if err := json.Unmarshal(body, &resp); err != nil {
			return nil, false, fmt.Errorf("decode confluence v1 active list: %w", err)
		}
		for _, p := range resp.Results {
			if id := strings.TrimSpace(p.ID); id != "" {
				if st := strings.ToLower(strings.TrimSpace(p.Status)); st == "" || st == "current" {
					active[id] = struct{}{}
				}
			}
		}
		if resp.Links.Next != "" {
			nextURL = resolveNextURL(cfg.Settings.BaseURL, resp.Links.Next)
		} else if len(resp.Results) >= limit && limit > 0 {
			start += len(resp.Results)
			nextURL = ""
		} else {
			break
		}
	}
	return active, true, nil
}

func (c *ConfluenceConnector) fetchV2(
	ctx context.Context,
	cfg ConnectorConfig,
	state ConnectorCursorState,
	full bool,
	authHeader, secret string,
) (SyncBatch, error) {
	s := cfg.Settings
	limit := s.PageLimit
	if limit <= 0 || limit > 100 {
		limit = 50
	}

	// 1. Resolve space_key -> spaceId via /api/v2/spaces?keys=<space_key>
	spaceURL := s.BaseURL + "/api/v2/spaces?keys=" + url.QueryEscape(s.SpaceKey)
	status, _, spaceBody, err := c.getJSON(ctx, spaceURL, authHeader, secret)
	if err != nil {
		return SyncBatch{}, err
	}
	if status < 200 || status >= 300 {
		return SyncBatch{}, fmt.Errorf("confluence v2 spaces lookup returned HTTP %d: %s", status, truncateMsg(RedactString(string(spaceBody), secret)))
	}
	var spacesResp confluenceV2SpacesResp
	if err := json.Unmarshal(spaceBody, &spacesResp); err != nil {
		return SyncBatch{}, fmt.Errorf("decode confluence v2 spaces response: %w", err)
	}
	if len(spacesResp.Results) == 0 || strings.TrimSpace(spacesResp.Results[0].ID) == "" {
		return SyncBatch{}, fmt.Errorf("confluence space %q not found", s.SpaceKey)
	}
	spaceID := strings.TrimSpace(spacesResp.Results[0].ID)

	// 2. Paginate pages in space following _links.next
	q := url.Values{}
	q.Set("body-format", "storage")
	q.Set("limit", strconv.Itoa(limit))
	q.Set("status", "current")
	nextURL := fmt.Sprintf("%s/api/v2/spaces/%s/pages?%s", s.BaseURL, url.PathEscape(spaceID), q.Encode())

	pages := make([]confluenceV2Page, 0)
	visited := make(map[string]struct{})
	for nextURL != "" {
		if _, seen := visited[nextURL]; seen {
			break
		}
		visited[nextURL] = struct{}{}

		st, _, body, err := c.getJSON(ctx, nextURL, authHeader, secret)
		if err != nil {
			return SyncBatch{}, err
		}
		if st < 200 || st >= 300 {
			return SyncBatch{}, fmt.Errorf("confluence v2 pages returned HTTP %d: %s", st, truncateMsg(RedactString(string(body), secret)))
		}
		var resp confluenceV2PagesResp
		if err := json.Unmarshal(body, &resp); err != nil {
			return SyncBatch{}, fmt.Errorf("decode confluence v2 pages response: %w", err)
		}
		pages = append(pages, resp.Results...)
		if resp.Links.Next != "" {
			nextURL = resolveNextURL(s.BaseURL, resp.Links.Next)
		} else {
			nextURL = ""
		}
	}

	isFull := full || state.Cursor == ""
	batch := SyncBatch{
		Upserts:        make([]model.DocumentEnvelope, 0, len(pages)),
		Deletes:        make([]string, 0),
		NextCursor:     state.Cursor,
		NextKnownDocs:  make(map[string]DocTrackEntry),
		IsFullSnapshot: isFull,
		ScannedCount:   len(pages),
	}

	maxCursor := state.Cursor
	activePageIDs := make(map[string]struct{}, len(pages))

	for _, p := range pages {
		pageID := strings.TrimSpace(p.ID)
		if pageID == "" {
			batch.SkippedCount++
			continue
		}
		pageStatus := strings.ToLower(strings.TrimSpace(p.Status))
		when := normalizeConfluenceTime(firstNonEmpty(p.Version.CreatedAt, p.Version.When))
		if isLaterTimestamp(when, maxCursor) {
			maxCursor = when
		}
		if pageStatus != "" && pageStatus != "current" {
			continue
		}

		activePageIDs[pageID] = struct{}{}
		docID := confluenceDocID(cfg.ConnectorID, pageID)
		versionStr := fmt.Sprintf("v%d", maxInt(p.Version.Number, 1))

		if !isFull {
			if prev, ok := state.KnownDocs[pageID]; ok && prev.Version == versionStr && (prev.EditTime == when || when == "") {
				batch.UnchangedCount++
				batch.NextKnownDocs[pageID] = prev
				continue
			}
		}

		md := ConfluenceHTMLToMarkdown(p.Title, p.Body.Storage.Value)
		if strings.TrimSpace(md) == "" {
			batch.SkippedCount++
			continue
		}
		env := buildConfluenceEnvelope(cfg, pageID, p.Title, versionStr, when, p.Links.WebUI, md)
		batch.Upserts = append(batch.Upserts, env)
		batch.NextKnownDocs[pageID] = DocTrackEntry{
			DocID:       docID,
			Version:     versionStr,
			EditTime:    when,
			ContentHash: env.ContentHash,
		}
	}

	// Detect archived/deleted pages missing from active v2 listing
	if !isFull {
		for knownID, entry := range state.KnownDocs {
			if _, stillPresent := activePageIDs[knownID]; !stillPresent {
				did := entry.DocID
				if did == "" {
					did = confluenceDocID(cfg.ConnectorID, knownID)
				}
				batch.Deletes = append(batch.Deletes, did)
			}
		}
		sort.Strings(batch.Deletes)
	}

	batch.NextCursor = maxCursor
	return batch, nil
}

func (c *ConfluenceConnector) getJSON(ctx context.Context, reqURL, authHeader, secret string) (int, http.Header, []byte, error) {
	return doWithRetry(ctx, c.HTTPClient, c.RetryCfg, func(ctx context.Context) (*http.Request, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, reqURL, nil)
		if err != nil {
			return nil, err
		}
		req.Header.Set("Accept", "application/json")
		if authHeader != "" {
			req.Header.Set("Authorization", authHeader)
		}
		return req, nil
	}, secret, authHeader)
}

func buildConfluenceEnvelope(cfg ConnectorConfig, pageID, title, versionStr, effectiveAt, webUI, markdown string) model.DocumentEnvelope {
	docID := confluenceDocID(cfg.ConnectorID, pageID)
	pageURL := ""
	if webUI != "" {
		pageURL = resolveNextURL(cfg.Settings.BaseURL, webUI)
	}
	env := model.DocumentEnvelope{
		DocID:        docID,
		DocFamily:    docID,
		Source:       cfg.SourceSystem,
		TenantID:     cfg.TenantID,
		KBID:         cfg.KBID,
		SourceFormat: "md",
		ACLScopes:    append([]string(nil), cfg.ACLScopes...),
		Version:      versionStr,
		EffectiveAt:  effectiveAt,
		RawContent:   markdown,
		Metadata: map[string]any{
			"title":          title,
			"page_id":        pageID,
			"space_key":      cfg.Settings.SpaceKey,
			"page_url":       pageURL,
			"connector_id":   cfg.ConnectorID,
			"connector_type": ConnectorTypeConfluence,
		},
	}
	env.Normalize()
	return env
}

func confluenceDocID(connectorID, pageID string) string {
	return fmt.Sprintf("confluence:%s:%s", connectorID, pageID)
}

func escapeCQL(s string) string {
	s = strings.ReplaceAll(s, `\`, `\\`)
	return strings.ReplaceAll(s, `"`, `\"`)
}

func formatConfluenceCQLDate(cursor string) string {
	if t, ok := parseFlexibleTime(cursor); ok {
		return t.UTC().Format("2006-01-02 15:04")
	}
	return ""
}

func normalizeConfluenceTime(raw string) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return ""
	}
	if t, ok := parseFlexibleTime(raw); ok {
		return t.UTC().Format(time.RFC3339)
	}
	return raw
}

func parseFlexibleTime(raw string) (time.Time, bool) {
	layouts := []string{
		time.RFC3339Nano,
		time.RFC3339,
		"2006-01-02T15:04:05.000-0700",
		"2006-01-02T15:04:05-0700",
		"2006-01-02 15:04",
	}
	for _, layout := range layouts {
		if t, err := time.Parse(layout, raw); err == nil {
			return t, true
		}
	}
	return time.Time{}, false
}

func isLaterTimestamp(candidate, current string) bool {
	if candidate == "" {
		return false
	}
	if current == "" {
		return true
	}
	tc, okC := parseFlexibleTime(candidate)
	tCur, okCur := parseFlexibleTime(current)
	if okC && okCur {
		return tc.After(tCur)
	}
	return candidate > current
}

func resolveNextURL(baseURL, next string) string {
	next = strings.TrimSpace(next)
	if next == "" {
		return ""
	}
	if strings.HasPrefix(next, "http://") || strings.HasPrefix(next, "https://") {
		return next
	}
	base, err := url.Parse(baseURL)
	if err != nil {
		return strings.TrimRight(baseURL, "/") + "/" + strings.TrimLeft(next, "/")
	}
	rel, err := url.Parse(next)
	if err != nil {
		return strings.TrimRight(baseURL, "/") + "/" + strings.TrimLeft(next, "/")
	}
	// Preserve base path prefix when next starts with /rest or /api and base has e.g. /wiki
	if strings.HasPrefix(next, "/") && base.Path != "" && base.Path != "/" && !strings.HasPrefix(next, base.Path) {
		rel.Path = strings.TrimRight(base.Path, "/") + rel.Path
	}
	return base.ResolveReference(rel).String()
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if trimmed := strings.TrimSpace(v); trimmed != "" {
			return trimmed
		}
	}
	return ""
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}

func truncateMsg(s string) string {
	s = strings.TrimSpace(s)
	if len(s) > 300 {
		return s[:300] + "..."
	}
	return s
}
