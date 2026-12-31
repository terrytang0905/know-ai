"""Knowledge compilation layer: structure parser, ontology graph, version governance."""

from know_ai.compiler.governance import VersionGovernanceEngine
from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.compiler.ontology import GraphStore, InMemoryGraphStore, OntologyGraphBuilder
from know_ai.compiler.parser import (
    MarkdownStructureParser,
    SUPPORTED_UPLOAD_FORMATS,
    parse_uploaded_document,
)

# Backward-compatible alias for Phase 1 imports
Neo4jGraphStoreAdapter = Neo4jGraphStore

__all__ = [
    "GraphStore",
    "InMemoryGraphStore",
    "MarkdownStructureParser",
    "Neo4jGraphStore",
    "Neo4jGraphStoreAdapter",
    "OntologyGraphBuilder",
    "SUPPORTED_UPLOAD_FORMATS",
    "VersionGovernanceEngine",
    "parse_uploaded_document",
]
