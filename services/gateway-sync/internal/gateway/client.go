package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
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
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+"/healthz", nil)
	if err != nil {
		return err
	}
	resp, err := c.client.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) || osTimeout(err) {
			return fmt.Errorf("%w: %v", ErrUpstreamTimeout, err)
		}
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("knowledge engine unhealthy: status %d", resp.StatusCode)
	}
	return nil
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
