"""Contratos de datos del catálogo y de las etapas RAG posteriores."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RepresentationArtifact:
    kind: str
    path: str
    sha256: str


@dataclass(frozen=True)
class IndexedDocument:
    document_id: str
    source_content_id: str
    source_content_sha256: str | None
    representation_id: str
    representation_sha256: str
    representation_type: str
    path: str
    language: str | None
    processing_fingerprint: str
    metadata: dict[str, Any] = field(default_factory=dict)
    alternate_representations: tuple[RepresentationArtifact, ...] = ()


@dataclass(frozen=True)
class DocumentRelation:
    relation_id: str
    indexed_document_id: str
    source: str
    source_id: str
    capture_id: str
    corpus_document_id: int | None
    document_occurrence_key: str | None
    relation: str
    language: str | None
    provenance: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    indexed_document_id: str
    text: str
    position: int
    block_type: str
    section_hierarchy: tuple[str, ...] = ()
    locator: dict[str, Any] = field(default_factory=dict)
    page_start: int | None = None
    page_end: int | None = None
    chunking_version: str = ''
    representation_type: str = ''
    representation_sha256: str = ''
    token_estimate: int = 0
    context_text: str = ''


@dataclass(frozen=True)
class ChunkOccurrence:
    occurrence_id: str
    chunk_id: str
    source: str
    source_id: str
    capture_id: str
    corpus_document_id: int | None
    document_occurrence_key: str | None
    relation: str
    language: str | None
    provenance: dict[str, Any] = field(default_factory=dict)
