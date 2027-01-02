package gateway

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"

	"know-ai/gateway-sync/internal/connectors"
)

type upsertConnectorPayload struct {
	ConnectorID         string                       `json:"connector_id"`
	Type                string                       `json:"type"`
	Name                string                       `json:"name"`
	TenantID            string                       `json:"tenant_id"`
	KBID                string                       `json:"kb_id"`
	SourceSystem        string                       `json:"source_system"`
	ACLScopes           []string                     `json:"acl_scopes"`
	Enabled             *bool                        `json:"enabled"`
	PollIntervalSeconds int                          `json:"poll_interval_seconds"`
	Settings            connectors.ConnectorSettings `json:"settings"`
}

func (s *Server) handleConnectors(w http.ResponseWriter, r *http.Request) {
	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	if !s.requireRoles(w, claims, "admin", "sync") {
		return
	}
	if s.connectors == nil {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "connector manager is not configured"})
		return
	}

	switch r.Method {
	case http.MethodGet:
		tenantID, allowed, errMsg := s.resolveTenant(r, claims, r.URL.Query().Get("tenant_id"))
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		items := s.connectors.ListConnectors(tenantID)
		writeJSON(w, http.StatusOK, map[string]any{
			"tenant_id":  tenantID,
			"connectors": items,
		})

	case http.MethodPost:
		rawBody, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1<<20))
		if err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "failed reading request body: " + err.Error()})
			return
		}
		if err := rejectPlaintextSecretKeys(rawBody); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}

		var payload upsertConnectorPayload
		if err := json.NewDecoder(bytes.NewReader(rawBody)).Decode(&payload); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
			return
		}

		tenantID, allowed, errMsg := s.resolveTenant(r, claims, payload.TenantID)
		if !allowed {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
			return
		}
		if tenantID == "" {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
			return
		}

		enabled := true
		if payload.Enabled != nil {
			enabled = *payload.Enabled
		}

		cfg := connectors.ConnectorConfig{
			ConnectorID:         payload.ConnectorID,
			Type:                payload.Type,
			Name:                payload.Name,
			TenantID:            tenantID,
			KBID:                payload.KBID,
			SourceSystem:        payload.SourceSystem,
			ACLScopes:           payload.ACLScopes,
			Enabled:             enabled,
			PollIntervalSeconds: payload.PollIntervalSeconds,
			Settings:            payload.Settings,
		}

		view, created, err := s.connectors.UpsertConnector(cfg)
		if err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}
		status := http.StatusOK
		if created {
			status = http.StatusCreated
		}
		writeJSON(w, status, view)

	default:
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
	}
}

func (s *Server) handleConnectorSubroutes(w http.ResponseWriter, r *http.Request) {
	if s.connectors == nil {
		writeJSON(w, http.StatusNotImplemented, map[string]string{"error": "connector manager is not configured"})
		return
	}

	subpath := strings.Trim(strings.TrimPrefix(r.URL.Path, "/v1/connectors/"), "/")
	if subpath == "" {
		writeJSON(w, http.StatusNotFound, map[string]string{"error": "connector_id is required"})
		return
	}
	parts := strings.Split(subpath, "/")
	connectorID, err := url.PathUnescape(parts[0])
	connectorID = strings.TrimSpace(connectorID)
	if err != nil || connectorID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid connector_id"})
		return
	}

	action := ""
	if len(parts) == 2 {
		action = parts[1]
	} else if len(parts) > 2 {
		writeJSON(w, http.StatusNotFound, map[string]string{"error": "unknown connector route"})
		return
	}

	// Inbound webhook authenticates via fail-closed HMAC/token signature from settings.webhook_secret_env.
	if action == "webhook" {
		s.handleConnectorWebhook(w, r, connectorID)
		return
	}

	claims, ok := s.authenticateRequest(w, r)
	if !ok {
		return
	}
	if !s.requireRoles(w, claims, "admin", "sync") {
		return
	}

	tenantID, allowed, errMsg := s.resolveTenant(r, claims, r.URL.Query().Get("tenant_id"))
	if !allowed {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": errMsg})
		return
	}
	if tenantID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "tenant_id is required"})
		return
	}

	switch action {
	case "":
		switch r.Method {
		case http.MethodGet:
			view, found := s.connectors.GetConnector(tenantID, connectorID)
			if !found {
				writeJSON(w, http.StatusNotFound, map[string]string{"error": connectors.ErrNotFound.Error()})
				return
			}
			writeJSON(w, http.StatusOK, view)

		case http.MethodDelete:
			purgeRaw := strings.TrimSpace(r.URL.Query().Get("purge_docs"))
			purgeDocs := strings.EqualFold(purgeRaw, "true") || purgeRaw == "1"
			res, err := s.connectors.DeleteConnector(r.Context(), tenantID, connectorID, purgeDocs)
			if err != nil {
				if errors.Is(err, connectors.ErrNotFound) {
					writeJSON(w, http.StatusNotFound, map[string]string{"error": err.Error()})
					return
				}
				writeJSON(w, http.StatusBadGateway, map[string]any{
					"error":  err.Error(),
					"result": res,
				})
				return
			}
			writeJSON(w, http.StatusOK, res)

		default:
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		}

	case "test":
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		res, err := s.connectors.TestConnection(r.Context(), tenantID, connectorID)
		if err != nil {
			if errors.Is(err, connectors.ErrNotFound) {
				writeJSON(w, http.StatusNotFound, map[string]string{"error": err.Error()})
				return
			}
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, res)

	case "sync":
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		var req connectors.SyncRequest
		if r.Body != nil {
			dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64<<10))
			if err := dec.Decode(&req); err != nil && !errors.Is(err, io.EOF) {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json: " + err.Error()})
				return
			}
		}
		run, err := s.connectors.Sync(r.Context(), tenantID, connectorID, req)
		if err != nil {
			if errors.Is(err, connectors.ErrNotFound) {
				writeJSON(w, http.StatusNotFound, map[string]string{"error": err.Error()})
				return
			}
			if run.RunID != "" {
				writeJSON(w, http.StatusBadGateway, map[string]any{
					"error": err.Error(),
					"run":   run,
				})
				return
			}
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, run)

	case "runs":
		if r.Method != http.MethodGet {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		limit := connectors.MaxRecentRuns
		if rawLimit := strings.TrimSpace(r.URL.Query().Get("limit")); rawLimit != "" {
			if parsed, pErr := strconv.Atoi(rawLimit); pErr == nil && parsed > 0 && parsed <= connectors.MaxRecentRuns {
				limit = parsed
			}
		}
		runs, err := s.connectors.ListRuns(tenantID, connectorID, limit)
		if err != nil {
			if errors.Is(err, connectors.ErrNotFound) {
				writeJSON(w, http.StatusNotFound, map[string]string{"error": err.Error()})
				return
			}
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"tenant_id":    tenantID,
			"connector_id": connectorID,
			"runs":         runs,
		})

	default:
		writeJSON(w, http.StatusNotFound, map[string]string{"error": "unknown connector action"})
	}
}

func (s *Server) handleConnectorWebhook(w http.ResponseWriter, r *http.Request, connectorID string) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 4<<20))
	if err != nil {
		writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "webhook payload too large"})
		return
	}
	tenantID := strings.TrimSpace(r.URL.Query().Get("tenant_id"))
	if tenantID == "" {
		tenantID = strings.TrimSpace(r.Header.Get("X-Tenant-ID"))
	}
	res, err := s.connectors.HandleWebhook(r.Context(), tenantID, connectorID, r.Header, body)
	if err != nil {
		switch {
		case errors.Is(err, connectors.ErrNotFound):
			writeJSON(w, http.StatusNotFound, map[string]string{"error": err.Error()})
		case errors.Is(err, connectors.ErrWebhookDisabled):
			writeJSON(w, http.StatusForbidden, map[string]string{"error": err.Error()})
		case errors.Is(err, connectors.ErrWebhookUnauthorized):
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": err.Error()})
		case errors.Is(err, connectors.ErrWebhookAmbiguous):
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		default:
			writeJSON(w, http.StatusBadGateway, map[string]any{"error": err.Error(), "result": res})
		}
		return
	}
	if res.Challenge != "" {
		writeJSON(w, http.StatusOK, map[string]string{"challenge": res.Challenge})
		return
	}
	writeJSON(w, http.StatusOK, res)
}

// rejectPlaintextSecretKeys enforces the zero-plaintext-secret policy on incoming connector payloads.
func rejectPlaintextSecretKeys(raw []byte) error {
	var obj map[string]any
	if err := json.Unmarshal(raw, &obj); err != nil {
		return nil // let typed decoder report JSON syntax error
	}
	forbidden := make(map[string]struct{}, len(connectors.ForbiddenSecretKeys))
	for _, k := range connectors.ForbiddenSecretKeys {
		forbidden[k] = struct{}{}
	}
	var walk func(prefix string, m map[string]any) error
	walk = func(prefix string, m map[string]any) error {
		for k, v := range m {
			lk := strings.ToLower(strings.TrimSpace(k))
			if _, banned := forbidden[lk]; banned {
				if str, ok := v.(string); !ok || strings.TrimSpace(str) != "" {
					return fmt.Errorf("plaintext credential field %q is forbidden; configure the corresponding *_env environment variable name instead", prefix+k)
				}
			}
			if sub, ok := v.(map[string]any); ok {
				if err := walk(prefix+k+".", sub); err != nil {
					return err
				}
			}
		}
		return nil
	}
	return walk("", obj)
}
