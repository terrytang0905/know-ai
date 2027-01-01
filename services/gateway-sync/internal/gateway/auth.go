package gateway

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"sort"
	"strings"
	"time"
)

const (
	AuthModeDevHeader        = "dev-header"
	AuthModeJWT              = "jwt"
	MinJWTSecretLength       = 32
	InsecureDefaultJWTSecret = "knowai-local-dev-jwt-secret-change-me"
)

// AuthConfig controls authentication, RBAC, and dev helper endpoints for the Go gateway.
type AuthConfig struct {
	Mode               string
	JWTSecret          string
	JWTIssuer          string
	EnableDevAuthToken bool
	EnableDevSamples   bool
}

// DefaultDevAuthConfig returns the safe offline dev-header configuration (dev helpers disabled by default).
func DefaultDevAuthConfig() AuthConfig {
	return AuthConfig{
		Mode:               AuthModeDevHeader,
		JWTIssuer:          "know-ai",
		EnableDevAuthToken: false,
		EnableDevSamples:   false,
	}
}

// ValidateAuthConfig enforces fail-closed authentication invariants.
func ValidateAuthConfig(cfg AuthConfig) error {
	mode := strings.ToLower(strings.TrimSpace(cfg.Mode))
	if mode != AuthModeDevHeader && mode != AuthModeJWT {
		return fmt.Errorf("unsupported AUTH_MODE %q (expected %q or %q)", cfg.Mode, AuthModeDevHeader, AuthModeJWT)
	}
	if mode == AuthModeJWT {
		if strings.TrimSpace(cfg.JWTSecret) == "" {
			return errors.New("JWT_SECRET is required when AUTH_MODE=jwt")
		}
		if !cfg.EnableDevAuthToken {
			if len(cfg.JWTSecret) < MinJWTSecretLength {
				return fmt.Errorf("JWT_SECRET must be at least %d bytes when AUTH_MODE=jwt and ENABLE_DEV_AUTH_TOKEN=false", MinJWTSecretLength)
			}
			if strings.TrimSpace(cfg.JWTSecret) == InsecureDefaultJWTSecret {
				return errors.New("JWT_SECRET must not use the default placeholder when ENABLE_DEV_AUTH_TOKEN=false")
			}
		}
	}
	return nil
}

// LoadAuthConfigFromEnv parses AUTH_MODE, JWT_SECRET, JWT_ISSUER, ENABLE_DEV_AUTH_TOKEN, and ENABLE_DEV_SAMPLES.
func LoadAuthConfigFromEnv() (AuthConfig, error) {
	mode := strings.ToLower(strings.TrimSpace(os.Getenv("AUTH_MODE")))
	if mode == "" {
		mode = AuthModeDevHeader
	}
	secret := os.Getenv("JWT_SECRET")
	issuer := strings.TrimSpace(os.Getenv("JWT_ISSUER"))
	if issuer == "" {
		issuer = "know-ai"
	}

	devAuth := parseEnvBool("ENABLE_DEV_AUTH_TOKEN", false)
	devSamples := parseEnvBool("ENABLE_DEV_SAMPLES", false)

	cfg := AuthConfig{
		Mode:               mode,
		JWTSecret:          secret,
		JWTIssuer:          issuer,
		EnableDevAuthToken: devAuth,
		EnableDevSamples:   devSamples,
	}
	if err := ValidateAuthConfig(cfg); err != nil {
		return AuthConfig{}, err
	}
	return cfg, nil
}

func parseEnvBool(key string, fallback bool) bool {
	raw, exists := os.LookupEnv(key)
	if !exists || strings.TrimSpace(raw) == "" {
		return fallback
	}
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "1", "true", "yes", "on":
		return true
	case "0", "false", "no", "off":
		return false
	default:
		return fallback
	}
}

// JWTClaims represents verified identity, tenant, ACL scope, and RBAC role claims.
type JWTClaims struct {
	Sub       string   `json:"sub"`
	Iss       string   `json:"iss"`
	Exp       int64    `json:"exp"`
	Nbf       int64    `json:"nbf,omitempty"`
	Iat       int64    `json:"iat,omitempty"`
	TenantID  string   `json:"tenant_id"`
	ACLScopes []string `json:"acl_scopes"`
	Roles     []string `json:"roles"`
}

// VerifiedPrincipal represents the normalized authenticated principal extracted from JWTClaims.
type VerifiedPrincipal struct {
	Sub       string   `json:"sub"`
	TenantID  string   `json:"tenant_id"`
	ACLScopes []string `json:"acl_scopes"`
	Roles     []string `json:"roles"`
}

// Principal projects verified JWTClaims into a VerifiedPrincipal summary.
func (c JWTClaims) Principal() VerifiedPrincipal {
	return VerifiedPrincipal{
		Sub:       strings.TrimSpace(c.Sub),
		TenantID:  strings.TrimSpace(c.TenantID),
		ACLScopes: c.SanitizedACLScopes(),
		Roles:     append([]string(nil), c.Roles...),
	}
}

// SanitizedACLScopes returns deduplicated, non-empty ACL scopes with wildcard "*" strictly stripped.
func (c JWTClaims) SanitizedACLScopes() []string {
	seen := make(map[string]struct{}, len(c.ACLScopes))
	out := make([]string, 0, len(c.ACLScopes))
	for _, raw := range c.ACLScopes {
		s := strings.TrimSpace(raw)
		if s == "" || s == "*" {
			continue
		}
		if _, ok := seen[s]; !ok {
			seen[s] = struct{}{}
			out = append(out, s)
		}
	}
	sort.Strings(out)
	return out
}

// HasAnyRole reports whether the verified claims include at least one of the required roles.
func (c JWTClaims) HasAnyRole(required ...string) bool {
	if len(required) == 0 {
		return true
	}
	reqSet := make(map[string]struct{}, len(required))
	for _, r := range required {
		reqSet[strings.ToLower(strings.TrimSpace(r))] = struct{}{}
	}
	for _, role := range c.Roles {
		if _, ok := reqSet[strings.ToLower(strings.TrimSpace(role))]; ok {
			return true
		}
	}
	return false
}

type jwtHeader struct {
	Alg string `json:"alg"`
	Typ string `json:"typ"`
}

// SignHS256Token signs JWTClaims using pure Go stdlib HMAC-SHA256 (HS256).
func SignHS256Token(claims JWTClaims, secret string) (string, error) {
	if strings.TrimSpace(secret) == "" {
		return "", errors.New("jwt secret must not be empty")
	}
	headerBytes, err := json.Marshal(jwtHeader{Alg: "HS256", Typ: "JWT"})
	if err != nil {
		return "", err
	}
	payloadBytes, err := json.Marshal(claims)
	if err != nil {
		return "", err
	}
	headerSeg := base64.RawURLEncoding.EncodeToString(headerBytes)
	payloadSeg := base64.RawURLEncoding.EncodeToString(payloadBytes)
	signingInput := headerSeg + "." + payloadSeg

	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(signingInput))
	sigSeg := base64.RawURLEncoding.EncodeToString(mac.Sum(nil))
	return signingInput + "." + sigSeg, nil
}

// VerifyHS256Token validates an HS256 JWT signature, alg, exp, nbf, iss, and tenant_id.
func VerifyHS256Token(token, secret, expectedIssuer string, now time.Time) (JWTClaims, error) {
	var zero JWTClaims
	if strings.TrimSpace(secret) == "" {
		return zero, errors.New("jwt verification secret is not configured")
	}
	parts := strings.Split(strings.TrimSpace(token), ".")
	if len(parts) != 3 || parts[0] == "" || parts[1] == "" || parts[2] == "" {
		return zero, errors.New("malformed jwt")
	}

	headerBytes, err := base64.RawURLEncoding.DecodeString(parts[0])
	if err != nil {
		return zero, errors.New("invalid jwt header encoding")
	}
	var hdr jwtHeader
	if err := json.Unmarshal(headerBytes, &hdr); err != nil {
		return zero, errors.New("invalid jwt header json")
	}
	if hdr.Alg != "HS256" {
		return zero, fmt.Errorf("unsupported jwt alg %q", hdr.Alg)
	}

	sigBytes, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil {
		return zero, errors.New("invalid jwt signature encoding")
	}
	signingInput := parts[0] + "." + parts[1]
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(signingInput))
	expectedSig := mac.Sum(nil)
	if !hmac.Equal(sigBytes, expectedSig) {
		return zero, errors.New("invalid jwt signature")
	}

	payloadBytes, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return zero, errors.New("invalid jwt payload encoding")
	}
	var claims JWTClaims
	if err := json.Unmarshal(payloadBytes, &claims); err != nil {
		return zero, errors.New("invalid jwt payload json")
	}

	nowUnix := now.Unix()
	if claims.Exp <= 0 || nowUnix >= claims.Exp {
		return zero, errors.New("jwt token expired")
	}
	if claims.Nbf > 0 && nowUnix < claims.Nbf {
		return zero, errors.New("jwt token not yet valid")
	}
	if expectedIssuer != "" && claims.Iss != expectedIssuer {
		return zero, fmt.Errorf("invalid jwt issuer %q", claims.Iss)
	}
	claims.TenantID = strings.TrimSpace(claims.TenantID)
	if claims.TenantID == "" {
		return zero, errors.New("jwt missing tenant_id claim")
	}
	claims.ACLScopes = claims.SanitizedACLScopes()
	normRoles := make([]string, 0, len(claims.Roles))
	for _, r := range claims.Roles {
		if nr := strings.ToLower(strings.TrimSpace(r)); nr != "" {
			normRoles = append(normRoles, nr)
		}
	}
	claims.Roles = normRoles
	return claims, nil
}

// ExtractBearerToken parses "Authorization: Bearer <token>".
func ExtractBearerToken(r *http.Request) (string, error) {
	authHeader := strings.TrimSpace(r.Header.Get("Authorization"))
	if authHeader == "" {
		return "", errors.New("missing Authorization header")
	}
	parts := strings.SplitN(authHeader, " ", 2)
	if len(parts) != 2 || !strings.EqualFold(parts[0], "Bearer") || strings.TrimSpace(parts[1]) == "" {
		return "", errors.New("invalid Authorization header format (expected Bearer token)")
	}
	return strings.TrimSpace(parts[1]), nil
}

type demoPersonaSpec struct {
	Sub       string
	TenantID  string
	ACLScopes []string
	Roles     []string
}

var demoPersonas = map[string]demoPersonaSpec{
	"admin": {
		Sub:       "admin@acme-corp",
		TenantID:  "acme-corp",
		ACLScopes: []string{"engineering", "exec-confidential", "hr-compensation", "legal-restricted", "public", "security", "support"},
		Roles:     []string{"admin", "sync", "reader"},
	},
	"executive": {
		Sub:       "executive@acme-corp",
		TenantID:  "acme-corp",
		ACLScopes: []string{"engineering", "exec-confidential", "legal-restricted", "public", "security", "support"},
		Roles:     []string{"reader"},
	},
	"security": {
		Sub:       "security@acme-corp",
		TenantID:  "acme-corp",
		ACLScopes: []string{"engineering", "public", "security"},
		Roles:     []string{"reader"},
	},
	"engineering": {
		Sub:       "engineering@acme-corp",
		TenantID:  "acme-corp",
		ACLScopes: []string{"engineering", "public"},
		Roles:     []string{"reader"},
	},
	"support": {
		Sub:       "support@acme-corp",
		TenantID:  "acme-corp",
		ACLScopes: []string{"public", "support"},
		Roles:     []string{"reader"},
	},
	"other-tenant": {
		Sub:       "user@other-tenant",
		TenantID:  "globex-inc",
		ACLScopes: []string{"engineering", "public"},
		Roles:     []string{"reader"},
	},
}

// MintDemoPersonaToken issues a short-lived HS256 JWT for a predefined demo persona.
func MintDemoPersonaToken(persona string, cfg AuthConfig, ttl time.Duration, now time.Time) (string, JWTClaims, error) {
	key := strings.ToLower(strings.TrimSpace(persona))
	spec, ok := demoPersonas[key]
	if !ok {
		return "", JWTClaims{}, fmt.Errorf("unknown persona %q (supported: admin, executive, security, engineering, support, other-tenant)", persona)
	}
	if ttl <= 0 {
		ttl = time.Hour
	}
	claims := JWTClaims{
		Sub:       spec.Sub,
		Iss:       cfg.JWTIssuer,
		Iat:       now.Unix(),
		Nbf:       now.Unix(),
		Exp:       now.Add(ttl).Unix(),
		TenantID:  spec.TenantID,
		ACLScopes: append([]string(nil), spec.ACLScopes...),
		Roles:     append([]string(nil), spec.Roles...),
	}
	tok, err := SignHS256Token(claims, cfg.JWTSecret)
	if err != nil {
		return "", JWTClaims{}, err
	}
	return tok, claims, nil
}
