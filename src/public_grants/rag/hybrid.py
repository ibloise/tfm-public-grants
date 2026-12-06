"""Fusión reproducible de rankings léxico y vectorial mediante RRF."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
import time

from .retrieval import (LexicalConfig, LexicalRetriever, RetrievalQuery,
                        RetrievalResult, RetrievalScope)
from .vector import VectorRetriever


@dataclass(frozen=True)
class HybridConfig:
    lexical_top_k: int = 30
    vector_top_k: int = 30
    rrf_k: int = 60
    lexical_weight: float = 1.0
    vector_weight: float = 1.0
    top_k: int = 10
    version: str = 'weighted-rrf-v1'
    error_policy: str = 'fail'

    def __post_init__(self):
        if min(self.lexical_top_k, self.vector_top_k, self.rrf_k, self.top_k) < 1:
            raise ValueError('Profundidades y rrf_k deben ser mayores que cero')
        if self.lexical_weight <= 0 or self.vector_weight <= 0:
            raise ValueError('Los pesos RRF deben ser positivos')
        if self.version != 'weighted-rrf-v1' or self.error_policy != 'fail':
            raise ValueError('Estrategia o política de error no soportada')


def reciprocal_rank_fusion(lexical, vector, *, rrf_k=60,
                           lexical_weight=1.0, vector_weight=1.0):
    """Devuelve un mapa por chunk_id con puntuación y contribuciones explicables."""
    if rrf_k < 1 or lexical_weight <= 0 or vector_weight <= 0:
        raise ValueError('rrf_k y pesos deben ser positivos')
    fused = {}
    for source, hits, weight in (('lexical', lexical, lexical_weight),
                                 ('vector', vector, vector_weight)):
        seen = set()
        for rank, hit in enumerate(hits, 1):
            chunk_id = hit.chunk_id
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            row = fused.setdefault(chunk_id, {'score': 0.0, 'contributions': {}})
            contribution = weight / (rrf_k + rank)
            row['score'] += contribution
            row['contributions'][source] = {
                'rank': rank, 'source_score': hit.score,
                'score_order': hit.score_order, 'weight': weight,
                'rrf_contribution': contribution,
            }
    return fused


class HybridRetriever:
    """Compone recuperadores existentes; ambos reciben literalmente el mismo ámbito."""
    def __init__(self, lexical: LexicalRetriever, vector: VectorRetriever, *, config=None):
        self.lexical = lexical
        self.vector = vector
        self.config = config or HybridConfig()
        self.rag = lexical.index
        if lexical.root != vector.root:
            raise ValueError('Los recuperadores deben apuntar al mismo directorio de catálogo')

    def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        if query.raw_match:
            raise ValueError('raw_match es exclusivo del recuperador léxico; no se acepta en híbrido')
        started = time.perf_counter()
        before = self._generation()
        lexical_query = replace(query, top_k=self.config.lexical_top_k, raw_match=False)
        vector_query = replace(query, top_k=self.config.vector_top_k, raw_match=False)
        lexical_result = self.lexical.retrieve(lexical_query)
        vector_result = self.vector.retrieve(vector_query)
        after = self._generation()
        if before != after:
            raise RuntimeError('El catálogo o los chunks cambiaron durante la recuperación híbrida')
        if lexical_result.scope != vector_result.scope or lexical_result.scope != query.scope:
            raise RuntimeError('Los recuperadores aplicaron ámbitos documentales diferentes')
        fused = reciprocal_rank_fusion(lexical_result.hits, vector_result.hits,
            rrf_k=self.config.rrf_k, lexical_weight=self.config.lexical_weight,
            vector_weight=self.config.vector_weight)
        hits_by_id = {hit.chunk_id: hit for hit in vector_result.hits}
        hits_by_id.update({hit.chunk_id: hit for hit in lexical_result.hits})
        ordered = sorted(fused, key=lambda key: (-fused[key]['score'], key))[:query.top_k]
        output = []
        for rank, chunk_id in enumerate(ordered, 1):
            hit = hits_by_id[chunk_id]
            output.append(replace(hit, rank=rank, score=fused[chunk_id]['score'],
                score_order='higher_is_better', retriever='weighted-rrf-v1',
                retrieval_details={
                    'lexical_rank': fused[chunk_id]['contributions'].get('lexical', {}).get('rank'),
                    'bm25_score': fused[chunk_id]['contributions'].get('lexical', {}).get('source_score'),
                    'vector_rank': fused[chunk_id]['contributions'].get('vector', {}).get('rank'),
                    'cosine_similarity': fused[chunk_id]['contributions'].get('vector', {}).get('source_score'),
                    'rrf_contributions': fused[chunk_id]['contributions'],
                    'rrf_score': fused[chunk_id]['score'],
                }))
        result = RetrievalResult(query.text, query.text, query.scope, 'weighted-rrf-v1',
            {'version': self.config.version, **asdict(self.config),
             'profile_id': self.vector.profile_id,
             'lexical': lexical_result.configuration,
             'vector': vector_result.configuration,
             'candidate_counts': {'lexical': len(lexical_result.hits), 'vector': len(vector_result.hits)},
             'chunk_generation': before[0],
             'catalog_generation': before[1],
             'state_fingerprint': hashlib.sha256(json.dumps(before, sort_keys=True,
                 default=str).encode()).hexdigest(),
             'timings_ms': {'lexical': lexical_result.elapsed_ms,
                            'vector': vector_result.elapsed_ms,
                            'fusion_and_hydration': max(0.0, (time.perf_counter()-started)*1000
                                - lexical_result.elapsed_ms - vector_result.elapsed_ms)}},
            tuple(output), (time.perf_counter()-started)*1000,
            tuple(lexical_result.warnings + vector_result.warnings))
        if query.call_context:
            from .applicability import prioritize_call_scope
            result = prioritize_call_scope(result, self.rag, query)
        return result

    def _generation(self):
        with self.rag.connect() as db:
            meta = {row['key']: row['value'] for row in db.execute(
                "SELECT key,value FROM rag_meta WHERE key IN ('chunk_generation',"
                "'catalog_generation','build_config_version','chunking_configuration_fingerprint','chunker_code_version')")}
            relations = db.execute('SELECT COALESCE(SUM(generation),0) FROM document_relation_state').fetchone()[0]
            occurrences = db.execute('SELECT COALESCE(SUM(generation),0) FROM document_occurrence_state').fetchone()[0]
            relation_count = db.execute('SELECT COUNT(*) FROM document_relations').fetchone()[0]
            lexical = {row['key']: row['value'] for row in db.execute(
                "SELECT key,value FROM lexical_meta ORDER BY key")} if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lexical_meta'").fetchone() else {}
            lexical_source = db.execute("SELECT value FROM rag_meta WHERE key='lexical_source_generation'").fetchone()
        profile = self.vector.store.profile(self.vector.profile_id)
        with self.vector.store.connect() as db:
            build = db.execute('SELECT status,chunk_generation,target_chunks,embedded_chunks,pending_chunks,error_count '
                               'FROM embedding_builds WHERE profile_id=?', (self.vector.profile_id,)).fetchone()
            embedding_generation = db.execute(
                "SELECT value FROM embedding_meta WHERE key='embedding_generation'").fetchone()
        return (int(meta.get('chunk_generation', 0)), int(meta.get('catalog_generation', 0)),
                meta.get('build_config_version'),
                meta.get('chunking_configuration_fingerprint'), meta.get('chunker_code_version'),
                relations, occurrences, relation_count,
                lexical_source['value'] if lexical_source else None,
                tuple(sorted(lexical.items())),
                profile.get('profile_fingerprint') if profile else None,
                tuple(build) if build else None,
                int(embedding_generation['value']) if embedding_generation else 0)
