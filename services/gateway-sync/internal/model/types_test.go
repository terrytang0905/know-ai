package model

import "testing"

func TestDocumentEnvelopeValidateAndHash(t *testing.T) {
	env := DocumentEnvelope{
		DocID:       " doc-1 ",
		TenantID:    " tenant-a ",
		ACLScopes:   []string{"support", "engineering", "engineering", ""},
		RawContent:  "# Hello\nWorld",
		EffectiveAt: "2026-01-01T00:00:00Z",
	}
	if err := env.Validate(); err != nil {
		t.Fatalf("expected valid envelope, got error: %v", err)
	}
	if env.DocID != "doc-1" || env.DocFamily != "doc-1" || env.Version != "v1.0" {
		t.Fatalf("unexpected normalized fields: %+v", env)
	}
	if len(env.ACLScopes) != 2 || env.ACLScopes[0] != "engineering" || env.ACLScopes[1] != "support" {
		t.Fatalf("expected sorted deduplicated acl_scopes, got %v", env.ACLScopes)
	}
	h1 := env.ContentHash
	h2 := ComputeEnvelopeHash(env)
	if h1 == "" || h1 != h2 {
		t.Fatalf("expected deterministic envelope hash, got %q vs %q", h1, h2)
	}
	legacy := ComputeContentHash("# Hello\nWorld", "v1.0", []string{"support", "engineering"})
	if legacy == "" {
		t.Fatalf("expected non-empty legacy content hash")
	}

	// Missing required fields
	bad := DocumentEnvelope{DocID: "", TenantID: "t1", ACLScopes: []string{"eng"}}
	if err := bad.Validate(); err == nil {
		t.Fatalf("expected error for empty doc_id")
	}
	badScope := DocumentEnvelope{DocID: "d1", TenantID: "t1"}
	if err := badScope.Validate(); err == nil {
		t.Fatalf("expected error for empty acl_scopes")
	}
}

func TestComputeEnvelopeHashSensitiveToGovernanceMetadata(t *testing.T) {
	exp1 := "2026-12-31T00:00:00Z"
	exp2 := "2025-12-31T00:00:00Z"
	base := DocumentEnvelope{
		DocID:        "pol-1",
		DocFamily:    "family-a",
		Source:       "policy-portal",
		TenantID:     "acme-corp",
		KBID:         "default",
		SourceFormat: "md",
		ACLScopes:    []string{"engineering"},
		Version:      "v1.0",
		EffectiveAt:  "2026-01-01T00:00:00Z",
		ExpiresAt:    &exp1,
		RawContent:   "# Policy\nRetain logs for 365 days.",
		Metadata: map[string]any{
			"title":        "Retention Policy",
			"policy_topic": "audit_retention",
			"policy_value": "365 days",
		},
	}
	base.Normalize()

	mutations := []struct {
		name   string
		mutate func(d *DocumentEnvelope)
	}{
		{"expires_at", func(d *DocumentEnvelope) { d.ExpiresAt = &exp2 }},
		{"clear_expires_at", func(d *DocumentEnvelope) { d.ExpiresAt = nil }},
		{"effective_at", func(d *DocumentEnvelope) { d.EffectiveAt = "2026-03-01T00:00:00Z" }},
		{"kb_id", func(d *DocumentEnvelope) { d.KBID = "kb-custom" }},
		{"doc_family", func(d *DocumentEnvelope) { d.DocFamily = "family-b" }},
		{"source", func(d *DocumentEnvelope) { d.Source = "upload" }},
		{"source_format", func(d *DocumentEnvelope) { d.SourceFormat = "txt" }},
		{"title", func(d *DocumentEnvelope) { d.Metadata["title"] = "Updated Policy Title" }},
		{"policy_topic", func(d *DocumentEnvelope) { d.Metadata["policy_topic"] = "other_topic" }},
		{"policy_value", func(d *DocumentEnvelope) { d.Metadata["policy_value"] = "180 days" }},
	}

	for _, tc := range mutations {
		t.Run(tc.name, func(t *testing.T) {
			cp := base
			cp.ContentHash = ""
			cp.Metadata = make(map[string]any, len(base.Metadata))
			for k, v := range base.Metadata {
				cp.Metadata[k] = v
			}
			tc.mutate(&cp)
			cp.Normalize()
			if cp.ContentHash == base.ContentHash {
				t.Fatalf("expected hash to change when %s changes, stayed %s", tc.name, base.ContentHash)
			}
		})
	}

	// Verify exact SHA-256 parity with Python know_ai.models.compute_envelope_hash
	parityExp := "2026-12-31T00:00:00Z"
	parityEnv := DocumentEnvelope{
		DocID:        "pol-1",
		DocFamily:    "fam-a",
		Source:       "policy-portal",
		TenantID:     "acme-corp",
		KBID:         "default",
		SourceFormat: "md",
		ACLScopes:    []string{"support", "engineering"},
		Version:      "v1.0",
		EffectiveAt:  "2026-01-01T00:00:00Z",
		ExpiresAt:    &parityExp,
		RawContent:   "# Policy\nRetain logs 365 days.",
		Metadata: map[string]any{
			"title":        "Retention",
			"policy_topic": "audit",
			"policy_value": "365 days",
		},
	}
	parityEnv.Normalize()
	const expectedPyHash = "13944a2ae8ee09c488cd479890a92b2855360b0f26f9538dcd34da217b4463f3"
	if parityEnv.ContentHash != expectedPyHash {
		t.Fatalf("Go/Python envelope hash mismatch: got %s want %s", parityEnv.ContentHash, expectedPyHash)
	}
}

func TestQueryRequestValidate(t *testing.T) {
	q := QueryRequest{Query: " test ", TenantID: "t1", ACLScopes: []string{"eng"}}
	if err := q.Validate(); err != nil {
		t.Fatalf("expected valid query, got %v", err)
	}
	if q.TopK != 5 {
		t.Fatalf("expected default top_k=5, got %d", q.TopK)
	}
	q.TopK = 999
	_ = q.Validate()
	if q.TopK != 50 {
		t.Fatalf("expected clamped top_k=50, got %d", q.TopK)
	}

	if err := (&QueryRequest{Query: "", TenantID: "t1", ACLScopes: []string{"eng"}}).Validate(); err == nil {
		t.Fatalf("expected error for blank query")
	}
	if err := (&QueryRequest{Query: "ok", TenantID: "", ACLScopes: []string{"eng"}}).Validate(); err == nil {
		t.Fatalf("expected error for blank tenant_id")
	}
	if err := (&QueryRequest{Query: "ok", TenantID: "t1"}).Validate(); err == nil {
		t.Fatalf("expected error for empty acl_scopes")
	}
}
