# KnowledgeEngine Hybrid Retrieval Spec

## Overview
KnowledgeEngine (知识引擎, alias `KAE`) implements the veKnow 4-layer enterprise knowledge intelligence pipeline: structure-preserving compilation, ontology/graph modeling, hybrid retrieval with Cross-Encoder reranking, and citation-grounded generation with an Abstention Gate.

- Belongs-To: Team-AI-Platform
- Depends-On: QdrantCluster, Neo4jGraph

## Retrieval & Reranking Pipeline
Queries execute three parallel retrieval channels — Okapi BM25, dense vector search (`QdrantCluster`), and 1-2 hop ontology traversal (`Neo4jGraph`) — fused via Reciprocal Rank Fusion (`k=60`) and re-scored by a pairwise Cross-Encoder.

## Abstention Gate
When rerank confidence drops below `0.36`, required identifiers are absent, or ACL filtering yields zero authorized active chunks, KnowledgeEngine abstains with an explicit machine-readable reason instead of fabricating an ungrounded answer.
