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
	h2 := ComputeContentHash("# Hello\nWorld", "v1.0", []string{"support", "engineering"})
	if h1 == "" || h1 != h2 {
		t.Fatalf("expected deterministic content hash, got %q vs %q", h1, h2)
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
