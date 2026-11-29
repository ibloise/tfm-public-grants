"""Catálogo documental RAG reconstruible desde el corpus local."""

from .corpus import CorpusCatalogBuilder, build_catalog
from .chunking import ChunkingConfig, DocumentBlock, RAGChunkService, StructuredDocumentReader, StructuralChunker
from .index import RAGIndex
from .models import Chunk, ChunkOccurrence, DocumentRelation, IndexedDocument, RepresentationArtifact

__all__ = [
    'Chunk', 'ChunkOccurrence', 'ChunkingConfig', 'CorpusCatalogBuilder', 'DocumentBlock', 'DocumentRelation',
    'IndexedDocument', 'RAGIndex', 'RepresentationArtifact', 'build_catalog',
    'RAGChunkService', 'StructuredDocumentReader', 'StructuralChunker',
]
