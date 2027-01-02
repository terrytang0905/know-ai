package connectors

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"know-ai/gateway-sync/internal/model"
)

type feishuCachedToken struct {
	token      string
	expiresAt  time.Time
	credDigest string
}

// FeishuConnector syncs Feishu / Lark Wiki Space and Docx documents via Open Platform APIs.
type FeishuConnector struct {
	HTTPClient *http.Client
	RetryCfg   retryHTTPConfig
	nowFn      func() time.Time

	tokenMu    sync.Mutex
	tokenCache map[string]feishuCachedToken
}

// NewFeishuConnector creates a FeishuConnector with tenant_access_token caching and 429 retry.
func NewFeishuConnector(client *http.Client) *FeishuConnector {
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	return &FeishuConnector{
		HTTPClient: client,
		RetryCfg:   defaultRetryHTTPConfig(),
		nowFn:      time.Now,
		tokenCache: make(map[string]feishuCachedToken),
	}
}

func (f *FeishuConnector) Type() string {
	return ConnectorTypeFeishu
}

func (f *FeishuConnector) Validate(cfg ConnectorConfig) error {
	s := cfg.Settings
	base := s.BaseURL
	if base == "" {
		base = "https://open.feishu.cn"
	}
	if _, err := ValidateSafeHTTPURL("settings.base_url", base); err != nil {
		return err
	}
	if strings.TrimSpace(s.AppIDEnv) == "" {
		return errors.New("settings.app_id_env is required")
	}
	if err := ValidateEnvVarName("settings.app_id_env", s.AppIDEnv); err != nil {
		return err
	}
	if strings.TrimSpace(s.AppSecretEnv) == "" {
		return errors.New("settings.app_secret_env is required")
	}
	if err := ValidateEnvVarName("settings.app_secret_env", s.AppSecretEnv); err != nil {
		return err
	}
	if strings.TrimSpace(s.SpaceID) == "" && strings.TrimSpace(s.FolderToken) == "" && len(s.DocumentIDs) == 0 {
		return errors.New("feishu connector requires at least one of settings.space_id, settings.folder_token, or settings.document_ids")
	}
	return nil
}

// TestConnection verifies Feishu tenant_access_token acquisition and target space/folder/doc reachability.
func (f *FeishuConnector) TestConnection(ctx context.Context, cfg ConnectorConfig) (TestConnectionResult, error) {
	if err := f.Validate(cfg); err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	s := cfg.Settings
	baseURL := strings.TrimRight(s.BaseURL, "/")
	if baseURL == "" {
		baseURL = "https://open.feishu.cn"
	}
	appID, err := ResolveEnvSecret(s.AppIDEnv)
	if err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	appSecret, err := ResolveEnvSecret(s.AppSecretEnv)
	if err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	token, err := f.getTenantAccessToken(ctx, baseURL, s.AppIDEnv, s.AppSecretEnv, appID, appSecret)
	if err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	secrets := []string{appID, appSecret, token}

	if s.SpaceID != "" {
		reqURL := fmt.Sprintf("%s/open-apis/wiki/v2/spaces/%s/nodes?page_size=1", baseURL, url.PathEscape(s.SpaceID))
		st, _, body, err := f.getJSON(ctx, reqURL, token, secrets)
		if err != nil {
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		if st < 200 || st >= 300 {
			err = fmt.Errorf("feishu wiki space probe returned HTTP %d: %s", st, truncateMsg(RedactString(string(body), secrets...)))
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		var resp feishuWikiNodesResp
		if err := json.Unmarshal(body, &resp); err != nil {
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		if resp.Code != 0 {
			err = fmt.Errorf("feishu wiki space probe error code=%d msg=%s", resp.Code, RedactString(resp.Msg, secrets...))
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		return TestConnectionResult{
			OK:      true,
			Message: fmt.Sprintf("飞书知识空间 %s 连通正常（tenant_access_token 有效）", s.SpaceID),
			Details: map[string]any{
				"base_url": baseURL,
				"space_id": s.SpaceID,
			},
		}, nil
	}

	if s.FolderToken != "" {
		reqURL := fmt.Sprintf("%s/open-apis/drive/v1/files?folder_token=%s&page_size=1", baseURL, url.QueryEscape(s.FolderToken))
		st, _, body, err := f.getJSON(ctx, reqURL, token, secrets)
		if err != nil {
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		if st < 200 || st >= 300 {
			err = fmt.Errorf("feishu drive folder probe returned HTTP %d: %s", st, truncateMsg(RedactString(string(body), secrets...)))
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		var resp struct {
			Code int    `json:"code"`
			Msg  string `json:"msg"`
		}
		if err := json.Unmarshal(body, &resp); err != nil {
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		if resp.Code != 0 {
			err = fmt.Errorf("feishu drive folder probe error code=%d msg=%s", resp.Code, RedactString(resp.Msg, secrets...))
			return TestConnectionResult{OK: false, Message: err.Error()}, err
		}
		return TestConnectionResult{
			OK:      true,
			Message: fmt.Sprintf("飞书云空间文件夹 %s 连通正常", s.FolderToken),
			Details: map[string]any{
				"base_url":     baseURL,
				"folder_token": s.FolderToken,
			},
		}, nil
	}

	docID := s.DocumentIDs[0]
	title, rev, err := f.getDocumentMeta(ctx, baseURL, docID, token, secrets)
	if err != nil {
		return TestConnectionResult{OK: false, Message: err.Error()}, err
	}
	return TestConnectionResult{
		OK:      true,
		Message: fmt.Sprintf("飞书文档 %s（rev-%d）连通正常", firstNonEmpty(title, docID), rev),
		Details: map[string]any{
			"base_url":     baseURL,
			"sample_doc":   docID,
			"sample_title": title,
			"revision_id":  rev,
		},
	}, nil
}

type feishuTokenResp struct {
	Code              int    `json:"code"`
	Msg               string `json:"msg"`
	TenantAccessToken string `json:"tenant_access_token"`
	Expire            int    `json:"expire"`
}

type feishuWikiNodesResp struct {
	Code int    `json:"code"`
	Msg  string `json:"msg"`
	Data struct {
		Items     []feishuWikiNode `json:"items"`
		PageToken string           `json:"page_token"`
		HasMore   bool             `json:"has_more"`
	} `json:"data"`
}

type feishuWikiNode struct {
	SpaceID         string `json:"space_id"`
	NodeToken       string `json:"node_token"`
	ObjToken        string `json:"obj_token"`
	ObjType         string `json:"obj_type"`
	ParentNodeToken string `json:"parent_node_token"`
	Title           string `json:"title"`
	ObjEditTime     string `json:"obj_edit_time"`
	HasChild        bool   `json:"has_child"`
}

type feishuDocMetaResp struct {
	Code int    `json:"code"`
	Msg  string `json:"msg"`
	Data struct {
		Document struct {
			DocumentID string `json:"document_id"`
			RevisionID int    `json:"revision_id"`
			Title      string `json:"title"`
		} `json:"document"`
	} `json:"data"`
}

type feishuBlocksResp struct {
	Code int    `json:"code"`
	Msg  string `json:"msg"`
	Data struct {
		Items     []FeishuBlock `json:"items"`
		PageToken string        `json:"page_token"`
		HasMore   bool          `json:"has_more"`
	} `json:"data"`
}

type discoveredFeishuDoc struct {
	ObjToken    string
	Title       string
	ObjEditTime string
	FromWiki    bool
}

func (f *FeishuConnector) Fetch(ctx context.Context, cfg ConnectorConfig, state ConnectorCursorState, full bool) (SyncBatch, error) {
	if err := f.Validate(cfg); err != nil {
		return SyncBatch{}, err
	}
	s := cfg.Settings
	baseURL := strings.TrimRight(s.BaseURL, "/")
	if baseURL == "" {
		baseURL = "https://open.feishu.cn"
	}
	pageSize := s.PageSize
	if pageSize <= 0 || pageSize > 50 {
		pageSize = 50
	}

	appID, err := ResolveEnvSecret(s.AppIDEnv)
	if err != nil {
		return SyncBatch{}, err
	}
	appSecret, err := ResolveEnvSecret(s.AppSecretEnv)
	if err != nil {
		return SyncBatch{}, err
	}

	token, err := f.getTenantAccessToken(ctx, baseURL, s.AppIDEnv, s.AppSecretEnv, appID, appSecret)
	if err != nil {
		return SyncBatch{}, err
	}
	secrets := []string{appID, appSecret, token}

	discovered := make(map[string]discoveredFeishuDoc)
	skipped := 0

	if s.SpaceID != "" {
		wikiDocs, wikiSkipped, err := f.listWikiNodesRecursive(ctx, baseURL, s.SpaceID, pageSize, token, secrets)
		if err != nil {
			return SyncBatch{}, err
		}
		skipped += wikiSkipped
		for _, wd := range wikiDocs {
			discovered[wd.ObjToken] = wd
		}
	}
	if s.FolderToken != "" {
		folderDocs, folderSkipped, err := f.listDriveFolder(ctx, baseURL, s.FolderToken, pageSize, token, secrets)
		if err != nil {
			return SyncBatch{}, err
		}
		skipped += folderSkipped
		for _, fd := range folderDocs {
			if _, exists := discovered[fd.ObjToken]; !exists {
				discovered[fd.ObjToken] = fd
			}
		}
	}
	for _, docID := range s.DocumentIDs {
		id := strings.TrimSpace(docID)
		if id == "" {
			continue
		}
		if _, exists := discovered[id]; !exists {
			discovered[id] = discoveredFeishuDoc{
				ObjToken: id,
				FromWiki: false,
			}
		}
	}

	sortedTokens := make([]string, 0, len(discovered))
	for tok := range discovered {
		sortedTokens = append(sortedTokens, tok)
	}
	sort.Strings(sortedTokens)

	isFull := full || state.Cursor == ""
	batch := SyncBatch{
		Upserts:        make([]model.DocumentEnvelope, 0, len(sortedTokens)),
		Deletes:        make([]string, 0),
		NextCursor:     state.Cursor,
		NextKnownDocs:  make(map[string]DocTrackEntry, len(sortedTokens)),
		IsFullSnapshot: isFull,
		ScannedCount:   len(sortedTokens),
		SkippedCount:   skipped,
	}

	maxEditTime := state.Cursor

	for _, objToken := range sortedTokens {
		item := discovered[objToken]
		docID := feishuDocID(cfg.ConnectorID, objToken)
		if isLaterEditTime(item.ObjEditTime, maxEditTime) {
			maxEditTime = item.ObjEditTime
		}

		prev, hadPrev := state.KnownDocs[objToken]

		// Zero redundant meta/blocks fetch when wiki obj_edit_time is unchanged during incremental sync.
		if !isFull && hadPrev && item.ObjEditTime != "" && prev.EditTime == item.ObjEditTime {
			batch.UnchangedCount++
			batch.NextKnownDocs[objToken] = prev
			continue
		}

		metaTitle, revisionID, err := f.getDocumentMeta(ctx, baseURL, objToken, token, secrets)
		if err != nil {
			return SyncBatch{}, err
		}
		versionStr := fmt.Sprintf("rev-%d", maxInt(revisionID, 1))
		title := firstNonEmpty(metaTitle, item.Title, objToken)

		// Zero redundant blocks fetch when revision_id is unchanged during incremental sync.
		if !isFull && hadPrev && prev.Version == versionStr && (item.ObjEditTime == "" || prev.EditTime == item.ObjEditTime) {
			batch.UnchangedCount++
			batch.NextKnownDocs[objToken] = prev
			continue
		}

		blocks, err := f.listDocumentBlocks(ctx, baseURL, objToken, pageSize, token, secrets)
		if err != nil {
			return SyncBatch{}, err
		}
		md := FeishuBlocksToMarkdown(title, blocks)
		if strings.TrimSpace(md) == "" {
			batch.SkippedCount++
			continue
		}

		effectiveAt := parseFeishuEditTime(item.ObjEditTime, f.nowFn())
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
			RawContent:   md,
			Metadata: map[string]any{
				"title":          title,
				"obj_token":      objToken,
				"space_id":       s.SpaceID,
				"revision_id":    revisionID,
				"obj_edit_time":  item.ObjEditTime,
				"connector_id":   cfg.ConnectorID,
				"connector_type": ConnectorTypeFeishu,
			},
		}
		env.Normalize()

		batch.Upserts = append(batch.Upserts, env)
		batch.NextKnownDocs[objToken] = DocTrackEntry{
			DocID:       docID,
			Version:     versionStr,
			EditTime:    item.ObjEditTime,
			ContentHash: env.ContentHash,
		}
	}

	// Detect nodes removed from Wiki space / explicit list during incremental sync.
	if !isFull {
		for knownToken, entry := range state.KnownDocs {
			if _, stillExists := discovered[knownToken]; !stillExists {
				did := entry.DocID
				if did == "" {
					did = feishuDocID(cfg.ConnectorID, knownToken)
				}
				batch.Deletes = append(batch.Deletes, did)
			}
		}
		sort.Strings(batch.Deletes)
	}

	batch.NextCursor = maxEditTime
	return batch, nil
}

func (f *FeishuConnector) getTenantAccessToken(ctx context.Context, baseURL, appIDEnv, appSecretEnv, appID, appSecret string) (string, error) {
	cacheKey := baseURL + "\x00" + appIDEnv + "\x00" + appSecretEnv
	sum := sha256.Sum256([]byte(appID + "\x00" + appSecret))
	credDigest := hex.EncodeToString(sum[:])

	now := f.nowFn()
	f.tokenMu.Lock()
	if cached, ok := f.tokenCache[cacheKey]; ok && cached.credDigest == credDigest && now.Before(cached.expiresAt) {
		tok := cached.token
		f.tokenMu.Unlock()
		return tok, nil
	}
	f.tokenMu.Unlock()

	payload, err := json.Marshal(map[string]string{
		"app_id":     appID,
		"app_secret": appSecret,
	})
	if err != nil {
		return "", err
	}
	authURL := baseURL + "/open-apis/auth/v3/tenant_access_token/internal"
	status, _, body, err := doWithRetry(ctx, f.HTTPClient, f.RetryCfg, func(ctx context.Context) (*http.Request, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, authURL, bytes.NewReader(payload))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Content-Type", "application/json; charset=utf-8")
		return req, nil
	}, appID, appSecret)
	if err != nil {
		return "", fmt.Errorf("feishu tenant_access_token request failed: %w", err)
	}
	if status < 200 || status >= 300 {
		return "", fmt.Errorf("feishu auth returned HTTP %d: %s", status, truncateMsg(RedactString(string(body), appID, appSecret)))
	}
	var resp feishuTokenResp
	if err := json.Unmarshal(body, &resp); err != nil {
		return "", fmt.Errorf("decode feishu auth response: %w", err)
	}
	if resp.Code != 0 || strings.TrimSpace(resp.TenantAccessToken) == "" {
		return "", fmt.Errorf("feishu auth error code=%d msg=%s", resp.Code, RedactString(resp.Msg, appID, appSecret))
	}

	ttlSec := resp.Expire
	if ttlSec <= 0 {
		ttlSec = 7200
	}
	// Refresh early (120s margin, or 10% for short TTLs)
	margin := 120 * time.Second
	if shortMargin := time.Duration(ttlSec/10) * time.Second; shortMargin < margin {
		margin = shortMargin
	}
	expiresAt := f.nowFn().Add(time.Duration(ttlSec)*time.Second - margin)

	f.tokenMu.Lock()
	f.tokenCache[cacheKey] = feishuCachedToken{
		token:      resp.TenantAccessToken,
		expiresAt:  expiresAt,
		credDigest: credDigest,
	}
	f.tokenMu.Unlock()
	return resp.TenantAccessToken, nil
}

func (f *FeishuConnector) listWikiNodesRecursive(
	ctx context.Context,
	baseURL, spaceID string,
	pageSize int,
	token string,
	secrets []string,
) ([]discoveredFeishuDoc, int, error) {
	queue := []string{""} // empty string fetches root space nodes
	visitedParents := map[string]bool{"": true}
	docs := make([]discoveredFeishuDoc, 0)
	skipped := 0

	for len(queue) > 0 {
		parentToken := queue[0]
		queue = queue[1:]

		pageToken := ""
		for {
			q := url.Values{}
			q.Set("page_size", strconv.Itoa(pageSize))
			if parentToken != "" {
				q.Set("parent_node_token", parentToken)
			}
			if pageToken != "" {
				q.Set("page_token", pageToken)
			}
			reqURL := fmt.Sprintf("%s/open-apis/wiki/v2/spaces/%s/nodes?%s", baseURL, url.PathEscape(spaceID), q.Encode())
			status, _, body, err := f.getJSON(ctx, reqURL, token, secrets)
			if err != nil {
				return nil, skipped, err
			}
			if status < 200 || status >= 300 {
				return nil, skipped, fmt.Errorf("feishu wiki nodes returned HTTP %d: %s", status, truncateMsg(RedactString(string(body), secrets...)))
			}
			var resp feishuWikiNodesResp
			if err := json.Unmarshal(body, &resp); err != nil {
				return nil, skipped, fmt.Errorf("decode feishu wiki nodes: %w", err)
			}
			if resp.Code != 0 {
				return nil, skipped, fmt.Errorf("feishu wiki nodes error code=%d msg=%s", resp.Code, RedactString(resp.Msg, secrets...))
			}

			for _, item := range resp.Data.Items {
				if item.HasChild && item.NodeToken != "" && !visitedParents[item.NodeToken] {
					visitedParents[item.NodeToken] = true
					queue = append(queue, item.NodeToken)
				}
				objType := strings.ToLower(strings.TrimSpace(item.ObjType))
				if objType != "" && objType != "docx" && objType != "doc" {
					skipped++
					continue
				}
				if strings.TrimSpace(item.ObjToken) == "" {
					skipped++
					continue
				}
				docs = append(docs, discoveredFeishuDoc{
					ObjToken:    strings.TrimSpace(item.ObjToken),
					Title:       strings.TrimSpace(item.Title),
					ObjEditTime: strings.TrimSpace(item.ObjEditTime),
					FromWiki:    true,
				})
			}

			if !resp.Data.HasMore || resp.Data.PageToken == "" {
				break
			}
			pageToken = resp.Data.PageToken
		}
	}
	return docs, skipped, nil
}

func (f *FeishuConnector) listDriveFolder(
	ctx context.Context,
	baseURL, folderToken string,
	pageSize int,
	token string,
	secrets []string,
) ([]discoveredFeishuDoc, int, error) {
	docs := make([]discoveredFeishuDoc, 0)
	skipped := 0
	pageToken := ""

	for iter := 0; iter < 100; iter++ {
		q := url.Values{}
		q.Set("folder_token", folderToken)
		q.Set("page_size", strconv.Itoa(pageSize))
		if pageToken != "" {
			q.Set("page_token", pageToken)
		}
		reqURL := fmt.Sprintf("%s/open-apis/drive/v1/files?%s", baseURL, q.Encode())
		status, _, body, err := f.getJSON(ctx, reqURL, token, secrets)
		if err != nil {
			return nil, skipped, err
		}
		if status < 200 || status >= 300 {
			return nil, skipped, fmt.Errorf("feishu drive files returned HTTP %d: %s", status, truncateMsg(RedactString(string(body), secrets...)))
		}
		var resp struct {
			Code int    `json:"code"`
			Msg  string `json:"msg"`
			Data struct {
				HasMore       bool   `json:"has_more"`
				NextPageToken string `json:"next_page_token"`
				Files         []struct {
					Token        string `json:"token"`
					Name         string `json:"name"`
					Type         string `json:"type"`
					ModifiedTime string `json:"modified_time"`
				} `json:"files"`
			} `json:"data"`
		}
		if err := json.Unmarshal(body, &resp); err != nil {
			return nil, skipped, fmt.Errorf("decode feishu drive files: %w", err)
		}
		if resp.Code != 0 {
			return nil, skipped, fmt.Errorf("feishu drive files error code=%d msg=%s", resp.Code, RedactString(resp.Msg, secrets...))
		}
		for _, item := range resp.Data.Files {
			ft := strings.ToLower(strings.TrimSpace(item.Type))
			if ft != "docx" && ft != "doc" {
				skipped++
				continue
			}
			if strings.TrimSpace(item.Token) == "" {
				skipped++
				continue
			}
			docs = append(docs, discoveredFeishuDoc{
				ObjToken:    strings.TrimSpace(item.Token),
				Title:       strings.TrimSpace(item.Name),
				ObjEditTime: strings.TrimSpace(item.ModifiedTime),
				FromWiki:    false,
			})
		}
		if !resp.Data.HasMore || resp.Data.NextPageToken == "" || len(resp.Data.Files) == 0 {
			break
		}
		pageToken = resp.Data.NextPageToken
	}
	return docs, skipped, nil
}

func (f *FeishuConnector) getDocumentMeta(ctx context.Context, baseURL, docID, token string, secrets []string) (string, int, error) {
	reqURL := fmt.Sprintf("%s/open-apis/docx/v1/documents/%s", baseURL, url.PathEscape(docID))
	status, _, body, err := f.getJSON(ctx, reqURL, token, secrets)
	if err != nil {
		return "", 0, err
	}
	if status < 200 || status >= 300 {
		return "", 0, fmt.Errorf("feishu document meta %s returned HTTP %d: %s", docID, status, truncateMsg(RedactString(string(body), secrets...)))
	}
	var resp feishuDocMetaResp
	if err := json.Unmarshal(body, &resp); err != nil {
		return "", 0, fmt.Errorf("decode feishu document meta: %w", err)
	}
	if resp.Code != 0 {
		return "", 0, fmt.Errorf("feishu document meta error code=%d msg=%s", resp.Code, RedactString(resp.Msg, secrets...))
	}
	return strings.TrimSpace(resp.Data.Document.Title), resp.Data.Document.RevisionID, nil
}

func (f *FeishuConnector) listDocumentBlocks(ctx context.Context, baseURL, docID string, pageSize int, token string, secrets []string) ([]FeishuBlock, error) {
	blocks := make([]FeishuBlock, 0)
	pageToken := ""
	for {
		q := url.Values{}
		q.Set("page_size", strconv.Itoa(pageSize))
		if pageToken != "" {
			q.Set("page_token", pageToken)
		}
		reqURL := fmt.Sprintf("%s/open-apis/docx/v1/documents/%s/blocks?%s", baseURL, url.PathEscape(docID), q.Encode())
		status, _, body, err := f.getJSON(ctx, reqURL, token, secrets)
		if err != nil {
			return nil, err
		}
		if status < 200 || status >= 300 {
			return nil, fmt.Errorf("feishu document blocks %s returned HTTP %d: %s", docID, status, truncateMsg(RedactString(string(body), secrets...)))
		}
		var resp feishuBlocksResp
		if err := json.Unmarshal(body, &resp); err != nil {
			return nil, fmt.Errorf("decode feishu blocks: %w", err)
		}
		if resp.Code != 0 {
			return nil, fmt.Errorf("feishu blocks error code=%d msg=%s", resp.Code, RedactString(resp.Msg, secrets...))
		}
		blocks = append(blocks, resp.Data.Items...)
		if !resp.Data.HasMore || resp.Data.PageToken == "" {
			break
		}
		pageToken = resp.Data.PageToken
	}
	return blocks, nil
}

func (f *FeishuConnector) getJSON(ctx context.Context, reqURL, token string, secrets []string) (int, http.Header, []byte, error) {
	return doWithRetry(ctx, f.HTTPClient, f.RetryCfg, func(ctx context.Context) (*http.Request, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, reqURL, nil)
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "Bearer "+token)
		req.Header.Set("Accept", "application/json")
		return req, nil
	}, secrets...)
}

func feishuDocID(connectorID, objToken string) string {
	return fmt.Sprintf("feishu:%s:%s", connectorID, objToken)
}

func parseFeishuEditTime(raw string, fallback time.Time) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return fallback.UTC().Format(time.RFC3339)
	}
	if sec, err := strconv.ParseInt(raw, 10, 64); err == nil {
		if sec > 1e12 { // milliseconds
			return time.UnixMilli(sec).UTC().Format(time.RFC3339)
		}
		return time.Unix(sec, 0).UTC().Format(time.RFC3339)
	}
	if t, ok := parseFlexibleTime(raw); ok {
		return t.UTC().Format(time.RFC3339)
	}
	return fallback.UTC().Format(time.RFC3339)
}

func isLaterEditTime(candidate, current string) bool {
	candidate = strings.TrimSpace(candidate)
	current = strings.TrimSpace(current)
	if candidate == "" {
		return false
	}
	if current == "" {
		return true
	}
	cInt, errC := strconv.ParseInt(candidate, 10, 64)
	curInt, errCur := strconv.ParseInt(current, 10, 64)
	if errC == nil && errCur == nil {
		return cInt > curInt
	}
	return isLaterTimestamp(candidate, current)
}
