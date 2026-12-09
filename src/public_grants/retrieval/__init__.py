"""Recuperación léxica y vectorial sobre el corpus documental unificado."""

from .embeddings import (
    DeterministicEmbeddingProvider,
    EmbeddingModelInfo,
    SentenceTransformerProvider,
)
from .query import lexical_terms

__all__ = [
    "DeterministicEmbeddingProvider",
    "EmbeddingModelInfo",
    "SentenceTransformerProvider",
    "lexical_terms",
]
