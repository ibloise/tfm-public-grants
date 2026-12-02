"""Smoke técnico RAG sobre una copia nueva del corpus piloto, sin descargas."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import time

from public_grants.rag import (
    DeterministicEmbeddingProvider, EmbeddingBuildService, EvidenceBundle,
    EvidenceRenderer, EvidenceSelectionConfig, EvidenceSelector, HybridRetriever,
    LexicalIndex, LexicalRetriever, RAGChunkService, RetrievalQuery,
    RetrievalScope, VectorRetriever, build_catalog,
)


QUERIES = (
    ('bdns-economic', 'importe máximo cuantía subvención presupuesto', 'bdns', '945390'),
    ('bdns-beneficiaries', 'quién puede ser beneficiario requisitos beneficiarios', 'bdns', '945390'),
    ('sedia-economic', 'maximum EU contribution funding rate budget amount', 'sedia',
     'HORIZON-CL6-2027-02-FARM2FORK-03'),
    ('sedia-eligibility', 'eligible applicants eligibility consortium countries', 'sedia',
     'HORIZON-CL6-2027-02-FARM2FORK-03'),
    ('sedia-exceptions', 'funding rate exceptions derogations conditions', 'sedia',
     'HORIZON-CL6-2027-02-FARM2FORK-03'),
    ('sedia-multiple', 'eligible applicants maximum funding rate exceptions budget', 'sedia',
     'HORIZON-CL6-2027-02-FARM2FORK-03'),
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, default=Path('corpus'))
    parser.add_argument('--work-dir', type=Path, required=True)
    args = parser.parse_args()
    source = args.source.resolve()
    work = args.work_dir.resolve()
    if work.exists():
        parser.error(f'El directorio de salida ya existe; elija uno nuevo: {work}')
    work.mkdir(parents=True)
    copy = work / 'corpus'

    def omit_previous_rag(directory, names):
        return {'rag'} if Path(directory).resolve() == source else set()

    shutil.copytree(source, copy, ignore=omit_previous_rag)
    started = time.perf_counter()
    for source_name, identifiers in (
        ('bdns', ['945390', '945403', '945404']),
        ('sedia', ['HORIZON-CL6-2027-02-FARM2FORK-03',
                   'HORIZON-CL6-2027-02-FARM2FORK-09',
                   'HORIZON-NATURE-2027-03-01']),
    ):
        build_catalog(copy, source=source_name, identifiers=identifiers)
    chunk_status = RAGChunkService(copy).build()
    lexical_status = LexicalIndex(copy).sync()
    provider = DeterministicEmbeddingProvider(dimensions=384, model='rag005-close-smoke-v1')
    embedding_service = EmbeddingBuildService(copy, provider)
    embedding_status = embedding_service.build(batch_size=64)
    lexical = LexicalRetriever(copy)
    vector = VectorRetriever(copy, embedding_service.profile_id, provider)
    hybrid = HybridRetriever(lexical, vector)
    renderer = EvidenceRenderer()
    output = work / 'bundles'
    output.mkdir()
    query_results = []
    for name, text, source_name, identifier in QUERIES:
        scope = RetrievalScope(calls=((source_name, identifier),))
        query = RetrievalQuery(text, scope, top_k=12, max_occurrences_per_hit=100)
        results = {method: retriever.retrieve(query) for method, retriever in (
            ('bm25', lexical), ('vector', vector), ('hybrid', hybrid))}
        bundle = EvidenceSelector(config=EvidenceSelectionConfig(
            max_evidence=8, token_budget=1800)).select(results['hybrid'],
                limitations=embedding_service.rag.limitations_for_scope(
                    scope, document_ids={hit.document_id for hit in results['hybrid'].hits}))
        rendered = renderer.render(bundle)
        path = output / f'{name}.json'
        bundle.save(path)
        loaded = EvidenceBundle.load(path)
        resolved = [loaded.resolve_citation(item['evidence_id'])
                    for item in loaded.data['evidence']]
        assert renderer.estimator.count(rendered) <= 1800
        assert all(item['document_id'] and item['representation_sha256'] for item in resolved)
        assert all(item['occurrences'] and item['occurrence_count'] >= len(item['occurrences'])
                   for item in resolved)
        query_results.append({
            'id': name, 'source': source_name, 'identifier': identifier,
            'candidates': {method: len(result.hits) for method, result in results.items()},
            'selected_evidence': len(resolved),
            'estimated_tokens': loaded.data['selection']['estimated_tokens'],
            'token_budget': 1800, 'limitations': len(loaded.data['limitations']),
            'citations_resolved': len(resolved),
            'representations': sorted({item['representation_type'] for item in resolved}),
            'roundtrip_validated': True,
        })
    import sqlite3
    with sqlite3.connect(copy / 'rag' / 'rag.sqlite3') as db:
        counts = {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                  for table in ('indexed_documents', 'document_relations', 'chunks',
                                'chunk_occurrences', 'catalog_limitations', 'chunk_limitations')}
    summary = {
        'status': 'completed', 'copy': str(copy), 'counts': counts,
        'chunking': {'selected_documents': chunk_status['selected_documents'],
                     'generated_documents': chunk_status['generated_documents']},
        'lexical_index_synchronized': lexical_status['synchronized'],
        'embedding_profile': embedding_service.profile_id,
        'stored_vectors': embedding_status['embedded_chunks'],
        'embedding_provider': 'DeterministicEmbeddingProvider (plumbing smoke only)',
        'queries': query_results,
        'elapsed_seconds': round(time.perf_counter() - started, 2),
        'limitations': [
            'No había una base de embeddings previa para reutilizar.',
            'No se usó Sentence Transformers; los vectores deterministas no miden calidad semántica.',
        ],
    }
    (work / 'smoke-results.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
