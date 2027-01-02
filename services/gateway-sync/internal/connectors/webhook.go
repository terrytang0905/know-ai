package connectors

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
)

var (
	// ErrWebhookDisabled is returned when a connector has no webhook_secret_env configured (fail-closed).
	ErrWebhookDisabled = errors.New("webhook is disabled: configure settings.webhook_secret_env and export the secret env var")
	// ErrWebhookUnauthorized is returned when HMAC signature or token verification fails.
	ErrWebhookUnauthorized = errors.New("webhook signature verification failed")
	// ErrWebhookAmbiguous is returned when tenant_id is omitted and multiple tenants share the same connector_id.
	ErrWebhookAmbiguous = errors.New("ambiguous connector_id across tenants; specify tenant_id query parameter")
)

// WebhookResult summarizes the outcome of processing an inbound enterprise source webhook.
type WebhookResult struct {
	Accepted    bool           `json:"accepted"`
	TenantID    string         `json:"tenant_id,omitempty"`
	ConnectorID string         `json:"connector_id,omitempty"`
	Challenge   string         `json:"challenge,omitempty"`
	Run         *SyncRunRecord `json:"run,omitempty"`
}

// HandleWebhook verifies an inbound webhook signature/token using settings.webhook_secret_env (fail-closed)
// and triggers an incremental sync for the matched connector.
func (m *Manager) HandleWebhook(ctx context.Context, tenantID, connectorID string, headers http.Header, body []byte) (WebhookResult, error) {
	cfg, err := m.resolveWebhookConnector(strings.TrimSpace(tenantID), strings.TrimSpace(connectorID))
	if err != nil {
		return WebhookResult{}, err
	}
	if !cfg.Enabled {
		return WebhookResult{}, fmt.Errorf("connector %q is disabled", cfg.ConnectorID)
	}
	if strings.TrimSpace(cfg.Settings.WebhookSecretEnv) == "" {
		return WebhookResult{}, ErrWebhookDisabled
	}
	secret, err := ResolveEnvSecret(cfg.Settings.WebhookSecretEnv)
	if err != nil || secret == "" {
		return WebhookResult{}, ErrWebhookDisabled
	}

	// Verify signature/token according to connector protocol (constant-time).
	if cfg.Type == ConnectorTypeFeishu {
		var feishuPayload struct {
			Type      string `json:"type"`
			Challenge string `json:"challenge"`
			Token     string `json:"token"`
			Header    *struct {
				Token string `json:"token"`
			} `json:"header"`
		}
		_ = json.Unmarshal(body, &feishuPayload)

		verified := verifyFeishuWebhook(headers, body, secret, feishuPayload.Token, feishuPayload.Header)
		if !verified {
			return WebhookResult{}, ErrWebhookUnauthorized
		}
		if feishuPayload.Type == "url_verification" && feishuPayload.Challenge != "" {
			return WebhookResult{
				Accepted:    true,
				TenantID:    cfg.TenantID,
				ConnectorID: cfg.ConnectorID,
				Challenge:   feishuPayload.Challenge,
			}, nil
		}
	} else {
		if !verifyHMACOrToken(headers, body, secret) {
			return WebhookResult{}, ErrWebhookUnauthorized
		}
	}

	run, syncErr := m.Sync(ctx, cfg.TenantID, cfg.ConnectorID, SyncRequest{
		Mode:   SyncModeIncremental,
		DryRun: false,
	})
	res := WebhookResult{
		Accepted:    syncErr == nil,
		TenantID:    cfg.TenantID,
		ConnectorID: cfg.ConnectorID,
		Run:         &run,
	}
	return res, syncErr
}

func (m *Manager) resolveWebhookConnector(tenantID, connectorID string) (ConnectorConfig, error) {
	if tenantID != "" {
		cfg, ok := m.store.GetConfig(tenantID, connectorID)
		if !ok {
			return ConnectorConfig{}, ErrNotFound
		}
		return cfg, nil
	}
	all := m.store.ListConfigs("")
	var matches []ConnectorConfig
	for _, c := range all {
		if c.ConnectorID == connectorID {
			matches = append(matches, c)
		}
	}
	if len(matches) == 0 {
		return ConnectorConfig{}, ErrNotFound
	}
	if len(matches) > 1 {
		return ConnectorConfig{}, ErrWebhookAmbiguous
	}
	return matches[0], nil
}

func verifyHMACOrToken(headers http.Header, body []byte, secret string) bool {
	// 1. GitHub / generic HMAC-SHA256 signature header: "sha256=<hex>"
	if sig := strings.TrimSpace(headers.Get("X-Hub-Signature-256")); sig != "" {
		return verifySHA256HMAC(sig, body, secret)
	}
	// 2. GitLab / Confluence / Know AI explicit token headers (constant-time)
	for _, hdr := range []string{"X-Gitlab-Token", "X-Confluence-Webhook-Secret", "X-KnowAI-Webhook-Secret"} {
		if tok := strings.TrimSpace(headers.Get(hdr)); tok != "" {
			return hmac.Equal([]byte(tok), []byte(secret))
		}
	}
	return false
}

func verifySHA256HMAC(sigHeader string, body []byte, secret string) bool {
	const prefix = "sha256="
	if !strings.HasPrefix(strings.ToLower(sigHeader), prefix) {
		return false
	}
	providedHex := strings.TrimSpace(sigHeader[len(prefix):])
	provided, err := hex.DecodeString(providedHex)
	if err != nil {
		return false
	}
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write(body)
	expected := mac.Sum(nil)
	return hmac.Equal(provided, expected)
}

func verifyFeishuWebhook(headers http.Header, body []byte, secret, payloadToken string, headerObj *struct {
	Token string `json:"token"`
}) bool {
	// 1. X-Lark-Signature = sha256(timestamp + nonce + encrypt_key/secret + body)
	if sig := strings.TrimSpace(headers.Get("X-Lark-Signature")); sig != "" {
		ts := strings.TrimSpace(headers.Get("X-Lark-Request-Timestamp"))
		nonce := strings.TrimSpace(headers.Get("X-Lark-Request-Nonce"))
		if ts != "" && nonce != "" {
			h := sha256.New()
			h.Write([]byte(ts + nonce + secret))
			h.Write(body)
			expected := hex.EncodeToString(h.Sum(nil))
			if hmac.Equal([]byte(strings.ToLower(sig)), []byte(expected)) {
				return true
			}
		}
	}
	// 2. Verification token in payload v1 ("token") or v2 ("header.token")
	if payloadToken != "" && hmac.Equal([]byte(payloadToken), []byte(secret)) {
		return true
	}
	if headerObj != nil && headerObj.Token != "" && hmac.Equal([]byte(headerObj.Token), []byte(secret)) {
		return true
	}
	// 3. Fallback standard HMAC-SHA256 header
	if sig := strings.TrimSpace(headers.Get("X-Hub-Signature-256")); sig != "" {
		return verifySHA256HMAC(sig, body, secret)
	}
	return false
}
