package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"know-ai/gateway-sync/internal/model"
)

// ErrUpstreamTimeout is returned when the downstream Python Knowledge Engine exceeds timeout.
var ErrUpstreamTimeout = errors.New("knowledge engine request timed out")

// EngineHTTPError preserves downstream HTTP status codes from Knowledge Engine (e.g. 400, 403, 404).
type EngineHTTPError struct {
	StatusCode int
	Path       string
	Body       string
}

func (e *EngineHTTPError) Error() string {
	return fmt.Sprintf("knowledge engine %s returned HTTP %d: %s", e.Path, e.StatusCode, e.Body)
}

// EngineClient defines the Gateway -> Knowledge Engine RPC interface.
type EngineClient interface {
	Healthz(ctx context.Context) error
	CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error
	DeleteDocument(ctx context.Context, tenantID, docID string) error
	Query(ctx context.Context, req model.QueryRequest) (model.QueryResponse, error)
}

// EngineInspector is optionally implemented by EngineClient to expose backend health and overview metadata.
type EngineInspector interface {
	HealthDetails(ctx context.Context) (map[string]any, error)
	Overview(ctx context.Context, tenantID string) (map[string]any, error)
}

// EngineScopedInspector is optionally implemented by EngineClient to enforce ACL/role filtering on overview.
type EngineScopedInspector interface {
	OverviewScoped(ctx context.Context, tenantID string, aclScopes []string, isAdmin bool) (map[string]any, error)
}

// EngineEvalClient is optionally implemented by EngineClient to expose ablation reports and sample corpus payloads.
type EngineEvalClient interface {
	Ablations(ctx context.Context) (map[string]any, error)
	CorpusSamples(ctx context.Context) (map[string]any, error)
}

// EngineOntologyClient is optionally implemented by EngineClient to register tenant ontology terms.
type EngineOntologyClient interface {
	RegisterOntology(ctx context.Context, tenantID string, terms []map[string]any) (map[string]any, error)
}

// EngineDocumentLister is optionally implemented by EngineClient to hydrate IndexState at startup.
type EngineDocumentLister interface {
	ListDocuments(ctx context.Context, tenantID string) ([]model.IndexedDocumentSummary, error)
}

// EngineKBClient is optionally implemented by EngineClient for Phase 3A Multi-KB space management.
type EngineKBClient interface {
	UpsertKB(ctx context.Context, payload map[string]any) (map[string]any, error)
	ListKBs(ctx context.Context, tenantID string) (map[string]any, error)
	DeleteKB(ctx context.Context, tenantID, kbID string) (map[string]any, error)
	ListKBDocuments(ctx context.Context, tenantID, kbID, status string) (map[string]any, error)
}

// EngineScopedKBClient is optionally implemented by EngineClient to pass caller ACL scopes to KB document listing.
type EngineScopedKBClient interface {
	ListKBDocumentsScoped(ctx context.Context, tenantID, kbID, status string, aclScopes []string, isAdmin bool) (map[string]any, error)
}

// EngineMemoryClient is optionally implemented by EngineClient for Phase 3B Layered Agent Memory.
type EngineMemoryClient interface {
	WriteMemory(ctx context.Context, payload map[string]any) (map[string]any, error)
	ListMemories(ctx context.Context, tenantID, userID, memoryType, status, agentID, sessionID string) (map[string]any, error)
	SearchMemories(ctx context.Context, payload map[string]any) (map[string]any, error)
	ConsolidateMemories(ctx context.Context, payload map[string]any) (map[string]any, error)
	ForgetMemory(ctx context.Context, tenantID, userID, memoryID string) (map[string]any, error)
}

// EngineSkillContextClient is optionally implemented by EngineClient for Phase 3C Skills & Context Assembly.
type EngineSkillContextClient interface {
	RegisterSkill(ctx context.Context, payload map[string]any) (map[string]any, error)
	ListSkills(ctx context.Context, tenantID, status string, aclScopes []string, includeAll bool) (map[string]any, error)
	DeleteSkill(ctx context.Context, tenantID, skillID string) (map[string]any, error)
	RouteSkills(ctx context.Context, payload map[string]any) (map[string]any, error)
	AssembleContext(ctx context.Context, payload map[string]any) (map[string]any, error)
}

// HTTPEngineClient calls the Python Knowledge Engine over HTTP/JSON with strict timeouts.
type HTTPEngineClient struct {
	baseURL       string
	internalToken string
	client        *http.Client
}

func NewHTTPEngineClient(baseURL string, timeout time.Duration) *HTTPEngineClient {
	if timeout <= 0 {
		timeout = 5 * time.Second
	}
	return &HTTPEngineClient{
		baseURL:       strings.TrimRight(baseURL, "/"),
		internalToken: strings.TrimSpace(os.Getenv("INTERNAL_AUTH_TOKEN")),
		client: &http.Client{
			Timeout: timeout,
		},
	}
}

// SetInternalToken configures the shared X-Internal-Token header sent to the Python Knowledge Engine.
func (c *HTTPEngineClient) SetInternalToken(token string) {
	c.internalToken = strings.TrimSpace(token)
}

func (c *HTTPEngineClient) applyInternalAuth(req *http.Request) {
	if c.internalToken != "" {
		req.Header.Set("X-Internal-Token", c.internalToken)
	}
}

func (c *HTTPEngineClient) Healthz(ctx context.Context) error {
	_, err := c.HealthDetails(ctx)
	return err
}

func (c *HTTPEngineClient) HealthDetails(ctx context.Context) (map[string]any, error) {
	return c.getJSON(ctx, "/healthz")
}

func (c *HTTPEngineClient) Overview(ctx context.Context, tenantID string) (map[string]any, error) {
	return c.OverviewScoped(ctx, tenantID, nil, true)
}

func (c *HTTPEngineClient) OverviewScoped(ctx context.Context, tenantID string, aclScopes []string, isAdmin bool) (map[string]any, error) {
	path := "/internal/overview"
	params := url.Values{}
	if strings.TrimSpace(tenantID) != "" {
		params.Set("tenant_id", strings.TrimSpace(tenantID))
	}
	if isAdmin {
		params.Set("is_admin", "true")
	} else {
		params.Set("is_admin", "false")
		params.Set("enforce_acl", "true")
		if len(aclScopes) > 0 {
			params.Set("acl_scopes", strings.Join(aclScopes, ","))
		}
	}
	if encoded := params.Encode(); encoded != "" {
		path += "?" + encoded
	}
	return c.getJSON(ctx, path)
}

func (c *HTTPEngineClient) Ablations(ctx context.Context) (map[string]any, error) {
	return c.getJSON(ctx, "/internal/eval/ablations")
}

func (c *HTTPEngineClient) CorpusSamples(ctx context.Context) (map[string]any, error) {
	return c.getJSON(ctx, "/internal/corpus/samples")
}

func (c *HTTPEngineClient) ListDocuments(ctx context.Context, tenantID string) ([]model.IndexedDocumentSummary, error) {
	path := "/internal/documents"
	if strings.TrimSpace(tenantID) != "" {
		path += "?tenant_id=" + url.QueryEscape(strings.TrimSpace(tenantID))
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+path, nil)
	if err != nil {
		return nil, err
	}
	c.applyInternalAuth(req)
	resp, err := c.client.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) || osTimeout(err) {
			return nil, fmt.Errorf("%w: %v", ErrUpstreamTimeout, err)
		}
		return nil, err
	}
	defer resp.Body.Close()
	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("knowledge engine %s returned HTTP %d: %s", path, resp.StatusCode, strings.TrimSpace(string(respBytes)))
	}
	var payload struct {
		Documents []model.IndexedDocumentSummary `json:"documents"`
	}
	if len(bytes.TrimSpace(respBytes)) > 0 {
		if err := json.Unmarshal(respBytes, &payload); err != nil {
			return nil, fmt.Errorf("decode knowledge engine %s response: %w", path, err)
		}
	}
	return payload.Documents, nil
}

func (c *HTTPEngineClient) getJSON(ctx context.Context, path string) (map[string]any, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+path, nil)
	if err != nil {
		return nil, err
	}
	c.applyInternalAuth(req)
	resp, err := c.client.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) || osTimeout(err) {
			return nil, fmt.Errorf("%w: %v", ErrUpstreamTimeout, err)
		}
		return nil, err
	}
	defer resp.Body.Close()
	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, &EngineHTTPError{StatusCode: resp.StatusCode, Path: path, Body: strings.TrimSpace(string(respBytes))}
	}
	var out map[string]any
	if len(bytes.TrimSpace(respBytes)) > 0 {
		if err := json.Unmarshal(respBytes, &out); err != nil {
			return nil, fmt.Errorf("decode knowledge engine %s response: %w", path, err)
		}
	}
	return out, nil
}

func (c *HTTPEngineClient) deleteJSON(ctx context.Context, path string) (map[string]any, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodDelete, c.baseURL+path, nil)
	if err != nil {
		return nil, err
	}
	c.applyInternalAuth(req)
	resp, err := c.client.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) || osTimeout(err) {
			return nil, fmt.Errorf("%w: %v", ErrUpstreamTimeout, err)
		}
		return nil, err
	}
	defer resp.Body.Close()
	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, &EngineHTTPError{StatusCode: resp.StatusCode, Path: path, Body: strings.TrimSpace(string(respBytes))}
	}
	var out map[string]any
	if len(bytes.TrimSpace(respBytes)) > 0 {
		if err := json.Unmarshal(respBytes, &out); err != nil {
			return nil, fmt.Errorf("decode knowledge engine %s response: %w", path, err)
		}
	}
	return out, nil
}

func (c *HTTPEngineClient) UpsertKB(ctx context.Context, payload map[string]any) (map[string]any, error) {
	var out map[string]any
	err := c.postJSON(ctx, "/internal/kbs", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) ListKBs(ctx context.Context, tenantID string) (map[string]any, error) {
	path := "/internal/kbs"
	if strings.TrimSpace(tenantID) != "" {
		path += "?tenant_id=" + url.QueryEscape(strings.TrimSpace(tenantID))
	}
	return c.getJSON(ctx, path)
}

func (c *HTTPEngineClient) DeleteKB(ctx context.Context, tenantID, kbID string) (map[string]any, error) {
	path := "/internal/kbs/" + url.PathEscape(strings.TrimSpace(kbID))
	if strings.TrimSpace(tenantID) != "" {
		path += "?tenant_id=" + url.QueryEscape(strings.TrimSpace(tenantID))
	}
	return c.deleteJSON(ctx, path)
}

func (c *HTTPEngineClient) ListKBDocuments(ctx context.Context, tenantID, kbID, status string) (map[string]any, error) {
	return c.ListKBDocumentsScoped(ctx, tenantID, kbID, status, nil, true)
}

func (c *HTTPEngineClient) ListKBDocumentsScoped(ctx context.Context, tenantID, kbID, status string, aclScopes []string, isAdmin bool) (map[string]any, error) {
	path := "/internal/kbs/" + url.PathEscape(strings.TrimSpace(kbID)) + "/documents"
	params := url.Values{}
	if strings.TrimSpace(tenantID) != "" {
		params.Set("tenant_id", strings.TrimSpace(tenantID))
	}
	if strings.TrimSpace(status) != "" {
		params.Set("status", strings.TrimSpace(status))
	}
	if isAdmin {
		params.Set("is_admin", "true")
	} else {
		params.Set("is_admin", "false")
		params.Set("enforce_acl", "true")
		if len(aclScopes) > 0 {
			params.Set("acl_scopes", strings.Join(aclScopes, ","))
		}
	}
	if encoded := params.Encode(); encoded != "" {
		path += "?" + encoded
	}
	return c.getJSON(ctx, path)
}

func (c *HTTPEngineClient) WriteMemory(ctx context.Context, payload map[string]any) (map[string]any, error) {
	var out map[string]any
	err := c.postJSON(ctx, "/internal/memories", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) ListMemories(ctx context.Context, tenantID, userID, memoryType, status, agentID, sessionID string) (map[string]any, error) {
	path := "/internal/memories"
	params := url.Values{}
	if strings.TrimSpace(tenantID) != "" {
		params.Set("tenant_id", strings.TrimSpace(tenantID))
	}
	if strings.TrimSpace(userID) != "" {
		params.Set("user_id", strings.TrimSpace(userID))
	}
	if strings.TrimSpace(memoryType) != "" {
		params.Set("memory_type", strings.TrimSpace(memoryType))
	}
	if strings.TrimSpace(status) != "" {
		params.Set("status", strings.TrimSpace(status))
	}
	if strings.TrimSpace(agentID) != "" {
		params.Set("agent_id", strings.TrimSpace(agentID))
	}
	if strings.TrimSpace(sessionID) != "" {
		params.Set("session_id", strings.TrimSpace(sessionID))
	}
	if encoded := params.Encode(); encoded != "" {
		path += "?" + encoded
	}
	return c.getJSON(ctx, path)
}

func (c *HTTPEngineClient) SearchMemories(ctx context.Context, payload map[string]any) (map[string]any, error) {
	var out map[string]any
	err := c.postJSON(ctx, "/internal/memories/search", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) ConsolidateMemories(ctx context.Context, payload map[string]any) (map[string]any, error) {
	var out map[string]any
	err := c.postJSON(ctx, "/internal/memories/consolidate", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) ForgetMemory(ctx context.Context, tenantID, userID, memoryID string) (map[string]any, error) {
	path := "/internal/memories/" + url.PathEscape(strings.TrimSpace(memoryID))
	params := url.Values{}
	if strings.TrimSpace(tenantID) != "" {
		params.Set("tenant_id", strings.TrimSpace(tenantID))
	}
	if strings.TrimSpace(userID) != "" {
		params.Set("user_id", strings.TrimSpace(userID))
	}
	if encoded := params.Encode(); encoded != "" {
		path += "?" + encoded
	}
	return c.deleteJSON(ctx, path)
}

func (c *HTTPEngineClient) RegisterSkill(ctx context.Context, payload map[string]any) (map[string]any, error) {
	var out map[string]any
	err := c.postJSON(ctx, "/internal/skills", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) ListSkills(ctx context.Context, tenantID, status string, aclScopes []string, includeAll bool) (map[string]any, error) {
	path := "/internal/skills"
	params := url.Values{}
	if strings.TrimSpace(tenantID) != "" {
		params.Set("tenant_id", strings.TrimSpace(tenantID))
	}
	if strings.TrimSpace(status) != "" {
		params.Set("status", strings.TrimSpace(status))
	}
	if len(aclScopes) > 0 {
		params.Set("acl_scopes", strings.Join(aclScopes, ","))
	}
	if includeAll {
		params.Set("include_all", "true")
	}
	if encoded := params.Encode(); encoded != "" {
		path += "?" + encoded
	}
	return c.getJSON(ctx, path)
}

func (c *HTTPEngineClient) DeleteSkill(ctx context.Context, tenantID, skillID string) (map[string]any, error) {
	path := "/internal/skills/" + url.PathEscape(strings.TrimSpace(skillID))
	if strings.TrimSpace(tenantID) != "" {
		path += "?tenant_id=" + url.QueryEscape(strings.TrimSpace(tenantID))
	}
	return c.deleteJSON(ctx, path)
}

func (c *HTTPEngineClient) RouteSkills(ctx context.Context, payload map[string]any) (map[string]any, error) {
	var out map[string]any
	err := c.postJSON(ctx, "/internal/skills/route", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) AssembleContext(ctx context.Context, payload map[string]any) (map[string]any, error) {
	var out map[string]any
	err := c.postJSON(ctx, "/internal/context/assemble", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) CompileUpsert(ctx context.Context, env model.DocumentEnvelope) error {
	return c.postJSON(ctx, "/internal/compile_upsert", env, nil)
}

func (c *HTTPEngineClient) DeleteDocument(ctx context.Context, tenantID, docID string) error {
	payload := map[string]string{
		"tenant_id": tenantID,
		"doc_id":    docID,
	}
	return c.postJSON(ctx, "/internal/delete", payload, nil)
}

func (c *HTTPEngineClient) Query(ctx context.Context, req model.QueryRequest) (model.QueryResponse, error) {
	var out model.QueryResponse
	err := c.postJSON(ctx, "/internal/query", req, &out)
	return out, err
}

func (c *HTTPEngineClient) RegisterOntology(ctx context.Context, tenantID string, terms []map[string]any) (map[string]any, error) {
	payload := map[string]any{
		"tenant_id": tenantID,
		"terms":     terms,
	}
	var out map[string]any
	err := c.postJSON(ctx, "/internal/ontology", payload, &out)
	return out, err
}

func (c *HTTPEngineClient) postJSON(ctx context.Context, path string, body any, out any) error {
	raw, err := json.Marshal(body)
	if err != nil {
		return err
	}
	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+path, bytes.NewReader(raw))
	if err != nil {
		return err
	}
	httpReq.Header.Set("Content-Type", "application/json")
	c.applyInternalAuth(httpReq)

	resp, err := c.client.Do(httpReq)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) || osTimeout(err) {
			return fmt.Errorf("%w: %v", ErrUpstreamTimeout, err)
		}
		return err
	}
	defer resp.Body.Close()

	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return &EngineHTTPError{StatusCode: resp.StatusCode, Path: path, Body: strings.TrimSpace(string(respBytes))}
	}
	if out != nil {
		if err := json.Unmarshal(respBytes, out); err != nil {
			return fmt.Errorf("decode knowledge engine response: %w", err)
		}
	}
	return nil
}

type netTimeoutErr interface {
	Timeout() bool
}

func osTimeout(err error) bool {
	var te netTimeoutErr
	return errors.As(err, &te) && te.Timeout()
}
