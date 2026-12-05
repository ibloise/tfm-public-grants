#!/usr/bin/env python3
"""Construye el catálogo/chunks/FTS5 y el perfil E5 vigente del corpus experimental."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import torch

from public_grants.rag.corpus import build_catalog
from public_grants.rag.chunking import RAGChunkService
from public_grants.rag.embeddings import SentenceTransformerProvider, document_input_fingerprint
from public_grants.rag.index import RAGIndex
from public_grants.rag.retrieval import LexicalIndex
from public_grants.rag.vector import EmbeddingBuildService, EmbeddingStore

VERSION = 'exp-001-lite-index-build-v1'
MODEL = 'intfloat/multilingual-e5-small'
REVISION = 'd2648e288f5fe1641aeab663a7fa6d1f0d1daff2'
PROFILE = 'emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27'


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def copy_compatible_embeddings(source: Path, target: Path, profile_id: str,
                                provider: SentenceTransformerProvider) -> dict:
    source_rag = RAGIndex(source)
    target_rag = RAGIndex(target)
    source_store = EmbeddingStore(source)
    target_store = EmbeddingStore(target)
    source_profile = source_store.profile(profile_id)
    if not source_profile:
        raise ValueError(f'No existe el perfil E5 compatible en {source}')
    info = provider.describe()
    if info.profile_id != profile_id or source_profile['profile_fingerprint'] != info.semantic_fingerprint:
        raise ValueError('Perfil/revisión del E5 local incompatible con el corpus operativo')
    with target_store.connect() as db:
        target_store.ensure_profile(db, info)
    with source_rag.connect() as src_rag, target_rag.connect() as dst_rag, source_store.connect() as src_vec:
        old = {row['chunk_id']: dict(row) for row in src_rag.execute(
            'SELECT chunk_id,text,context_text,representation_sha256 FROM chunks')}
        new = {row['chunk_id']: dict(row) for row in dst_rag.execute(
            'SELECT chunk_id,text,context_text,representation_sha256 FROM chunks')}
        common = set(old) & set(new)
        candidates = src_vec.execute('''SELECT chunk_id,input_fingerprint,vector_blob,dimensions,dtype,
            normalized,window_count,token_count,truncated,created_at FROM chunk_embeddings WHERE profile_id=?''',
            (profile_id,)).fetchall()
    now_rows = []
    reused = invalid = 0
    for row in candidates:
        chunk_id = row['chunk_id']
        if chunk_id not in common:
            continue
        before, after = old[chunk_id], new[chunk_id]
        if (before['text'] != after['text'] or before['context_text'] != after['context_text'] or
                before['representation_sha256'] != after['representation_sha256']):
            invalid += 1
            continue
        expected = document_input_fingerprint(profile_id, 'chunk-context-v1',
            after['text'], after['context_text'])
        if row['input_fingerprint'] != expected or row['dimensions'] != info.dimensions or row['dtype'] != 'float32' or not row['normalized']:
            invalid += 1
            continue
        vector = np.frombuffer(row['vector_blob'], dtype='<f4')
        if vector.shape != (info.dimensions,) or not np.isfinite(vector).all() or abs(float(np.linalg.norm(vector))-1) > 1e-4:
            invalid += 1
            continue
        now_rows.append((profile_id, chunk_id, row['input_fingerprint'], row['vector_blob'],
            row['dimensions'], row['dtype'], row['normalized'], row['window_count'],
            row['token_count'], row['truncated'], row['created_at']))
    with target_store.connect() as dest:
        before_count = dest.execute('SELECT COUNT(*) FROM chunk_embeddings WHERE profile_id=?',
            (profile_id,)).fetchone()[0]
        dest.executemany('''INSERT OR IGNORE INTO chunk_embeddings(profile_id,chunk_id,input_fingerprint,
            vector_blob,dimensions,dtype,normalized,window_count,token_count,truncated,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)''', now_rows)
        after_count = dest.execute('SELECT COUNT(*) FROM chunk_embeddings WHERE profile_id=?',
            (profile_id,)).fetchone()[0]
        reused = after_count - before_count
    return {'common_chunk_ids': len(common), 'source_profile_rows_examined': len(candidates),
        'compatible_rows_copied': reused, 'incompatible_or_invalid_rows_skipped': invalid}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus', type=Path, default=Path('corpus_exp001'))
    parser.add_argument('--source-corpus', type=Path, default=Path('corpus'))
    parser.add_argument('--config', type=Path, default=Path('reports/exp-001-lite/experiment_config.json'))
    parser.add_argument('--output', type=Path, default=Path('reports/exp-001-lite'))
    parser.add_argument('--batch-size', type=int, default=128)
    args = parser.parse_args(argv)
    corpus = args.corpus.resolve(); source = args.source_corpus.resolve(); output = args.output.resolve()
    config = json.loads(args.config.read_text(encoding='utf-8'))
    selected = config['selection']['selected_primary_calls']
    if not torch.cuda.is_available() or torch.cuda.device_count() < 1:
        raise RuntimeError('CUDA no disponible; no se ejecutan embeddings ni se cae a CPU.')
    torch.cuda.init()
    gpu_name = torch.cuda.get_device_name(0)
    if 'RTX 3060' not in gpu_name:
        raise RuntimeError(f'La GPU esperada es RTX 3060; se detectó {gpu_name}')

    started = time.perf_counter()
    catalog = build_catalog(corpus, source='sedia', identifiers=selected)
    catalog_ms = round((time.perf_counter()-started)*1000, 3)
    started = time.perf_counter()
    chunks = RAGChunkService(corpus).build(source='sedia', identifiers=selected)
    chunk_ms = round((time.perf_counter()-started)*1000, 3)
    lexical_index = LexicalIndex(corpus)
    started = time.perf_counter()
    lexical = lexical_index.sync()
    lexical_ms = round((time.perf_counter()-started)*1000, 3)

    provider = SentenceTransformerProvider(MODEL, revision=REVISION, device='cuda',
        batch_size=args.batch_size, allow_download=False, max_sequence_length=512,
        length_policy='window_mean')
    info = provider.describe()
    if info.profile_id != PROFILE or info.dimensions != 384 or info.effective_revision != REVISION:
        raise RuntimeError(f'El perfil E5 no coincide con el baseline: {info}')
    actual_device = str(next(provider.model.parameters()).device)
    if not actual_device.startswith('cuda:'):
        raise RuntimeError(f'El modelo SentenceTransformer no quedó cargado en CUDA: {actual_device}')
    reuse = copy_compatible_embeddings(source, corpus, PROFILE, provider)
    manifest_path = output / 'embedding-build.json'
    embed_started = time.perf_counter()
    if manifest_path.exists():
        prior = json.loads(manifest_path.read_text(encoding='utf-8'))
        if prior.get('status') != 'complete' or prior.get('embedding', {}).get('errors', 0):
            raise RuntimeError(f'El manifiesto E5 existente no está completo; no se sobrescribe: {manifest_path}')
        prior_embedding = prior['embedding']
        embedding = {'status':'complete','errors':prior_embedding['errors'],
            'generated_embeddings':prior_embedding['generated'],'reused_embeddings':prior_embedding['reused'],
            'target_chunks':prior_embedding['embedded'],'embedded_chunks':prior_embedding['embedded'],
            'manifest_path':str(manifest_path),'timing_ms':prior.get('performance',{})}
        embedding_ms = prior.get('performance',{}).get('generation_total_ms',0)
        reuse['compatible_rows_copied_current_pass'] = reuse['compatible_rows_copied']
        reuse['compatible_rows_copied'] = prior_embedding['reused']
    else:
        embedding = EmbeddingBuildService(corpus, provider).build(batch_size=args.batch_size,
            manifest_path=manifest_path)
        embedding_ms = round((time.perf_counter()-embed_started)*1000,3)
    if embedding['status'] != 'complete' or embedding['errors']:
        raise RuntimeError(f'El índice E5 no completó la cobertura: {embedding}')

    rag_status = RAGIndex(corpus).status()
    lexical_status = lexical_index.status()
    store = EmbeddingStore(corpus)
    vector_status = store.status(PROFILE, RAGIndex(corpus))
    db = sqlite3.connect(corpus / 'index.sqlite3'); db.row_factory = sqlite3.Row
    doc_capture = {call: capture for call, capture in db.execute(
        'SELECT source_id,id FROM captures WHERE source="sedia" AND source_id IN ('+
        ','.join('?' for _ in selected)+')', selected)}
    docs_by_call = {}
    for call_id in selected:
        capture = doc_capture.get(call_id)
        if not capture:
            continue
        docs_by_call[call_id] = db.execute('''SELECT DISTINCT d.id AS document_id,o.sha256,o.status,o.path
            FROM relations r JOIN documents d ON d.id=r.document_id
            LEFT JOIN document_observations o ON o.document_id=d.id AND o.capture_id=r.capture_id
            WHERE r.source='sedia' AND r.source_id=? AND r.capture_id=?''',(call_id,capture)).fetchall()
    processing = json.loads((output/'processing_metrics.json').read_text(encoding='utf-8'))
    processing_results = processing['results']
    rows=[]
    with RAGIndex(corpus).connect() as rdb, store.connect() as edb:
        for call_id in selected:
            docs=docs_by_call.get(call_id,[])
            available=sum(bool(x['sha256'] and x['status'] in {'downloaded','reused'} and
                x['path'] and (corpus/x['path']).exists()) for x in docs)
            indexed=rdb.execute('''SELECT COUNT(DISTINCT i.document_id) FROM indexed_documents i
                JOIN document_relations r ON r.indexed_document_id=i.document_id
                WHERE r.source='sedia' AND r.source_id=?''',(call_id,)).fetchone()[0]
            chunk_count=rdb.execute('''SELECT COUNT(DISTINCT c.chunk_id) FROM chunks c
                JOIN chunk_occurrences o ON o.chunk_id=c.chunk_id WHERE o.source='sedia' AND o.source_id=?''',(call_id,)).fetchone()[0]
            occurrence_count=rdb.execute('SELECT COUNT(*) FROM chunk_occurrences WHERE source="sedia" AND source_id=?',(call_id,)).fetchone()[0]
            call_proc=processing_results.get(call_id,{})
            statuses=call_proc.get('document_statuses',{})
            processed=sum(n for status,n in statuses.items() if status in {'converted','partial'})
            rows.append({'call_id':call_id,'available_documents':available,
                'processed_documents':processed,'indexed_documents':indexed,
                'chunks':chunk_count,'occurrences':occurrence_count,
                'embeddings_generated':'','embeddings_reused':'',
                'processing_errors':sum(n for status,n in call_proc.get('document_statuses',{}).items()
                    if status in {'failed','partial','pending','not_processed'}),
                'processing_ms':call_proc.get('elapsed_ms'),'indexing_ms':'','embedding_ms':'',
                'index_bytes':'','embedding_index_bytes':''})
        total_chunks=rdb.execute('SELECT COUNT(*) FROM chunks').fetchone()[0]
        total_occurrences=rdb.execute('SELECT COUNT(*) FROM chunk_occurrences').fetchone()[0]
        total_docs=rdb.execute('SELECT COUNT(*) FROM indexed_documents').fetchone()[0]
        total_embeddings=edb.execute('SELECT COUNT(*) FROM chunk_embeddings WHERE profile_id=?',(PROFILE,)).fetchone()[0]
    db.close()
    rows.append({'call_id':'__TOTAL__','available_documents':sum(x['available_documents'] for x in rows),
        'processed_documents':sum(x['processed_documents'] for x in rows),'indexed_documents':total_docs,
        'chunks':total_chunks,'occurrences':total_occurrences,
        'embeddings_generated':embedding['generated_embeddings'],
        'embeddings_reused':embedding['reused_embeddings'],
        'processing_errors':sum(x['processing_errors'] for x in rows),
        'processing_ms':sum(x['processing_ms'] or 0 for x in rows),
        'indexing_ms':catalog_ms+chunk_ms+lexical_ms,'index_bytes':(corpus/'rag/rag.sqlite3').stat().st_size,
        'embedding_ms':embedding_ms,
        'embedding_index_bytes':(corpus/'rag/embeddings.sqlite3').stat().st_size})
    metrics_path=output/'corpus_metrics.csv'
    with metrics_path.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    manifest_path=output/'experiment_manifest.json'
    manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
    manifest.update({'index_build': {'script_version':VERSION,'gpu':gpu_name,'torch_cuda':torch.version.cuda,
        'model_loaded_device':actual_device,'catalog':catalog,'catalog_ms':catalog_ms,
        'chunking':{'documents':len(chunks.get('documents',[])),
            'generated_documents':sum(bool(row.get('generated')) for row in chunks.get('documents',[])),
            'chunks':sum(len(row.get('chunks',[])) for row in chunks.get('documents',[])),
            'occurrences':chunks.get('occurrences',0),'limitations':len(chunks.get('limitations',[]))},
        'chunking_ms':chunk_ms,
        'lexical':{key:lexical.get(key) for key in ('changed_entries','rebuilt','fts5_available',
            'index_exists','chunks','indexed_chunks','fts_entries','pending_chunks','synchronized')},
        'lexical_ms':lexical_ms,
        'embedding':embedding,'embedding_ms':embedding_ms,'embedding_reuse':reuse,
        'lexical_status':lexical_status,'vector_status':vector_status,
        'rag_status':rag_status,
        'index_hashes':{str(path.relative_to(corpus)):sha256_file(path) for path in
            (corpus/'rag/rag.sqlite3',corpus/'rag/embeddings.sqlite3')},
        'runtime_seconds':round(time.perf_counter()-started,3)}})
    manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    print(json.dumps({'selected_calls':len(selected),'chunks':total_chunks,
        'lexical_indexed':lexical_status.get('indexed_chunks'),
        'vector_status':vector_status.get('status'),'profile_id':PROFILE,
        'reused_from_operational_corpus':reuse,'generated_embeddings':embedding['generated_embeddings'],
        'reused_embeddings':embedding['reused_embeddings'],'gpu':gpu_name,'device':actual_device,
        'runtime_seconds':round(time.perf_counter()-started,3)},ensure_ascii=False,indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
