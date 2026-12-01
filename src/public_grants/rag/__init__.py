"""Catálogo documental RAG reconstruible desde el corpus local."""

from .corpus import CorpusCatalogBuilder, build_catalog
from .chunking import ChunkingConfig, DocumentBlock, RAGChunkService, StructuredDocumentReader, StructuralChunker
from .index import RAGIndex
from .models import Chunk, ChunkOccurrence, DocumentRelation, IndexedDocument, RepresentationArtifact
from .retrieval import (LexicalConfig, LexicalIndex, LexicalRetriever, RetrievalHit,
                        RetrievalQuery, RetrievalResult, RetrievalScope, Retriever,
                        build_match_query)

__all__ = [
    'Chunk', 'ChunkOccurrence', 'ChunkingConfig', 'CorpusCatalogBuilder', 'DocumentBlock', 'DocumentRelation',
    'IndexedDocument', 'RAGIndex', 'RepresentationArtifact', 'build_catalog',
    'RAGChunkService', 'StructuredDocumentReader', 'StructuralChunker',
    'LexicalConfig', 'LexicalIndex', 'LexicalRetriever', 'RetrievalHit',
    'RetrievalQuery', 'RetrievalResult', 'RetrievalScope', 'Retriever',
    'build_match_query',
]
