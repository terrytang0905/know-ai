package connectors

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"
)

const (
	defaultMaxHTTPRetries    = 3
	defaultMaxRetryDelay     = 5 * time.Second
	defaultBaseRetryBackoff  = 250 * time.Millisecond
	defaultHTTPResponseLimit = 16 << 20 // 16 MiB
)

type retryHTTPConfig struct {
	MaxRetries  int
	BaseBackoff time.Duration
	MaxDelay    time.Duration
}

func defaultRetryHTTPConfig() retryHTTPConfig {
	return retryHTTPConfig{
		MaxRetries:  defaultMaxHTTPRetries,
		BaseBackoff: defaultBaseRetryBackoff,
		MaxDelay:    defaultMaxRetryDelay,
	}
}

// doWithRetry executes an HTTP request builder with bounded retry/backoff for HTTP 429 (Retry-After)
// and transient 502/503/504 responses. Secrets passed in redactSecrets are scrubbed from returned errors.
func doWithRetry(
	ctx context.Context,
	client *http.Client,
	cfg retryHTTPConfig,
	buildReq func(ctx context.Context) (*http.Request, error),
	redactSecrets ...string,
) (int, http.Header, []byte, error) {
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	if cfg.MaxRetries <= 0 {
		cfg.MaxRetries = defaultMaxHTTPRetries
	}
	if cfg.BaseBackoff <= 0 {
		cfg.BaseBackoff = defaultBaseRetryBackoff
	}
	if cfg.MaxDelay <= 0 {
		cfg.MaxDelay = defaultMaxRetryDelay
	}

	var lastStatus int
	var lastHeader http.Header
	var lastBody []byte
	var lastErr error

	for attempt := 0; attempt <= cfg.MaxRetries; attempt++ {
		req, err := buildReq(ctx)
		if err != nil {
			return 0, nil, nil, fmt.Errorf("%s", RedactString(err.Error(), redactSecrets...))
		}
		resp, err := client.Do(req)
		if err != nil {
			lastErr = err
			if attempt == cfg.MaxRetries || ctx.Err() != nil {
				return 0, nil, nil, fmt.Errorf("http request failed: %s", RedactString(err.Error(), redactSecrets...))
			}
			if waitErr := sleepWithContext(ctx, boundedBackoff(cfg.BaseBackoff, cfg.MaxDelay, attempt)); waitErr != nil {
				return 0, nil, nil, waitErr
			}
			continue
		}

		body, readErr := io.ReadAll(io.LimitReader(resp.Body, defaultHTTPResponseLimit))
		_ = resp.Body.Close()
		if readErr != nil {
			return resp.StatusCode, resp.Header, nil, fmt.Errorf("read response body: %s", RedactString(readErr.Error(), redactSecrets...))
		}
		lastStatus = resp.StatusCode
		lastHeader = resp.Header
		lastBody = body

		if resp.StatusCode == http.StatusTooManyRequests ||
			resp.StatusCode == http.StatusBadGateway ||
			resp.StatusCode == http.StatusServiceUnavailable ||
			resp.StatusCode == http.StatusGatewayTimeout {
			if attempt == cfg.MaxRetries {
				break
			}
			delay := parseRetryAfter(resp.Header.Get("Retry-After"), boundedBackoff(cfg.BaseBackoff, cfg.MaxDelay, attempt), cfg.MaxDelay)
			if waitErr := sleepWithContext(ctx, delay); waitErr != nil {
				return lastStatus, lastHeader, lastBody, waitErr
			}
			continue
		}
		return resp.StatusCode, resp.Header, body, nil
	}

	if lastErr != nil {
		return lastStatus, lastHeader, lastBody, fmt.Errorf("http request failed after retries: %s", RedactString(lastErr.Error(), redactSecrets...))
	}
	return lastStatus, lastHeader, lastBody, nil
}

func boundedBackoff(base, maxDelay time.Duration, attempt int) time.Duration {
	delay := base * (1 << attempt)
	if delay > maxDelay {
		return maxDelay
	}
	return delay
}

func parseRetryAfter(header string, fallback, maxDelay time.Duration) time.Duration {
	h := strings.TrimSpace(header)
	if h == "" {
		return fallback
	}
	if secs, err := strconv.ParseFloat(h, 64); err == nil && secs >= 0 {
		d := time.Duration(secs * float64(time.Second))
		if d > maxDelay {
			return maxDelay
		}
		return d
	}
	if ts, err := http.ParseTime(h); err == nil {
		d := time.Until(ts)
		if d < 0 {
			return 0
		}
		if d > maxDelay {
			return maxDelay
		}
		return d
	}
	return fallback
}

func sleepWithContext(ctx context.Context, d time.Duration) error {
	if d <= 0 {
		return nil
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}
