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
	"strings"
	"time"

	"know-ai/gateway-sync/internal/model"
)

// ErrUpstreamTimeout is returned when the downstream Python Knowledge Engine exceeds timeout.
var ErrUpstreamTimeout = errors.New("knowledge engine request timed out")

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

// HTTPEngineClient calls the Python Knowledge Engine over HTTP/JSON with strict timeouts.
type HTTPEngineClient struct {
	baseURL string
	client  *http.Client
}

func NewHTTPEngineClient(baseURL string, timeout time.Duration) *HTTPEngineClient {
	if timeout <= 0 {
		timeout = 5 * time.Second
	}
	return &HTTPEngineClient{
		baseURL: strings.TrimRight(baseURL, "/"),
		client: &http.Client{
			Timeout: timeout,
		},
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
	path := "/internal/overview"
	if strings.TrimSpace(tenantID) != "" {
		path += "?tenant_id=" + url.QueryEscape(strings.TrimSpace(tenantID))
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
		return nil, fmt.Errorf("knowledge engine %s returned HTTP %d: %s", path, resp.StatusCode, strings.TrimSpace(string(respBytes)))
	}
	var out map[string]any
	if len(bytes.TrimSpace(respBytes)) > 0 {
		if err := json.Unmarshal(respBytes, &out); err != nil {
			return nil, fmt.Errorf("decode knowledge engine %s response: %w", path, err)
		}
	}
	return out, nil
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
		return fmt.Errorf("knowledge engine %s returned HTTP %d: %s", path, resp.StatusCode, strings.TrimSpace(string(respBytes)))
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
