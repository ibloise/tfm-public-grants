"""Catálogo documental RAG reconstruible desde el corpus local."""

from .corpus import CorpusCatalogBuilder, build_catalog
from .index import RAGIndex
from .models import Chunk, ChunkOccurrence, DocumentRelation, IndexedDocument, RepresentationArtifact

__all__ = [
    'Chunk', 'ChunkOccurrence', 'CorpusCatalogBuilder', 'DocumentRelation',
    'IndexedDocument', 'RAGIndex', 'RepresentationArtifact', 'build_catalog',
]
