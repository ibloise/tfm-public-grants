"""Catálogo documental RAG reconstruible desde el corpus local."""

from .corpus import CorpusCatalogBuilder, build_catalog
from .chunking import ChunkingConfig, DocumentBlock, RAGChunkService, StructuredDocumentReader, StructuralChunker
from .index import RAGIndex
from .models import Chunk, ChunkOccurrence, DocumentRelation, IndexedDocument, RepresentationArtifact
from .retrieval import (LexicalConfig, LexicalIndex, LexicalRetriever, RetrievalHit,
                        RetrievalQuery, RetrievalResult, RetrievalScope, RetrievalServices, Retriever,
                        build_match_query)
from .embeddings import (DeterministicEmbeddingProvider, EmbeddingModelInfo,
                         EmbeddingProvider, PreparedEmbeddingInput,
                         SentenceTransformerProvider, compose_document_input,
                         prepare_document_input)
from .vector import EmbeddingBuildService, EmbeddingStore, VectorRetriever

__all__ = [
    'Chunk', 'ChunkOccurrence', 'ChunkingConfig', 'CorpusCatalogBuilder', 'DocumentBlock', 'DocumentRelation',
    'IndexedDocument', 'RAGIndex', 'RepresentationArtifact', 'build_catalog',
    'RAGChunkService', 'StructuredDocumentReader', 'StructuralChunker',
    'LexicalConfig', 'LexicalIndex', 'LexicalRetriever', 'RetrievalHit',
    'RetrievalQuery', 'RetrievalResult', 'RetrievalScope', 'Retriever',
    'RetrievalServices', 'EmbeddingModelInfo', 'EmbeddingProvider',
    'PreparedEmbeddingInput', 'SentenceTransformerProvider',
    'DeterministicEmbeddingProvider', 'EmbeddingBuildService', 'EmbeddingStore',
    'VectorRetriever', 'compose_document_input', 'prepare_document_input',
    'build_match_query',
]
