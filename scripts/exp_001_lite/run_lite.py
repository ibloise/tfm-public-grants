#!/usr/bin/env python3
"""Runner EXP-001-LITE reanudable: rankings/bundles, extracción y verificación."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from public_grants.call_context import call_context_from_bundle, resolve_call_context
from public_grants.extraction import ExtractionTask, build_prompt, load_field_catalog, run_from_evidence
from public_grants.experiment_results import resolve_experiment_result
from public_grants.llm import CodexCLIProvider, OllamaProvider
from public_grants.rag.evidence import EvidenceBundle, EvidenceSelectionConfig, EvidenceSelector
from public_grants.rag.hybrid import HybridConfig, HybridRetriever
from public_grants.rag.retrieval import (LexicalRetriever, RetrievalHit, RetrievalQuery,
    RetrievalResult, RetrievalScope)
from public_grants.rag.embeddings import SentenceTransformerProvider
from public_grants.rag.vector import VectorRetriever
from public_grants.verification import SemanticVerifier
import httpx

PROFILE = 'emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27'
MODELS = {'qwen': ('ollama', 'qwen3.5:9b'), 'ministral': ('ollama', 'ministral-3:8b'),
          'luna': ('codex-cli', 'gpt-6-luna')}


def configured_model(args, key):
    config = json.loads(args.config.read_text(encoding='utf-8'))
    item = config.get('models', {}).get(key, {})
    provider = item.get('provider', MODELS[key][0])
    model = item.get('name', MODELS[key][1])
    return provider, model


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def sha256_file(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): digest.update(block)
    return digest.hexdigest()


def write_atomic(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    os.replace(temp, path)


def select_rows(args):
    rows = [row for row in read_jsonl(args.sample) if row.get('sample_role') == 'primary']
    if args.subsample:
        rows = [row for row in rows if row.get('subsamples', {}).get(args.subsample)]
    if args.sample_id:
        rows = [row for row in rows if row['sample_id'] in set(args.sample_id)]
    return rows


def materialize_retrieval(row, args, catalog, retrievers):
    key = row['sample_id']
    bundle_path = args.output / 'bundles' / f'{key}.json'
    result_path = args.output / 'retrieval' / f'{key}.json'
    if result_path.exists() and bundle_path.exists():
        prior = json.loads(result_path.read_text(encoding='utf-8'))
        if prior.get('status') == 'completed':
            return 'skipped'
    scope = RetrievalScope(calls=(('sedia', row['call_id']),))
    call_context=resolve_call_context(args.corpus,'sedia',row['call_id'],title=row.get('title'))
    query = RetrievalQuery(' '.join(catalog[row['field_id']].queries), scope, top_k=30,
        call_context=call_context)
    rankings = {}
    for name in ('bm25', 'e5', 'rrf'):
        started = time.perf_counter()
        result = retrievers[name].retrieve(query)
        rankings[name] = {'retriever': result.retriever, 'query': result.original_query,
            'scope': result.scope.__dict__, 'elapsed_ms': result.elapsed_ms,
            'hits': [{'rank': hit.rank, 'chunk_id': hit.chunk_id, 'document_id': hit.document_id,
                'score': hit.score, 'score_order': hit.score_order,
                'page_start': hit.document_page_start, 'page_end': hit.document_page_end,
                'occurrence_ids': [item.get('occurrence_id') for item in hit.occurrences]}
                for hit in result.hits]}
        if name == 'rrf':
            bundle = EvidenceSelector().select(result, purpose=f"field:{row['field_id']}",
                snapshots=tuple(query.scope.capture_ids))
            bundle.save(bundle_path)
        rankings[name]['wall_ms'] = (time.perf_counter()-started)*1000
    write_atomic(result_path, {'schema_version': 'lite-retrieval-result-v1', 'status': 'completed',
        'sample_id': key, 'call_id': row['call_id'], 'field_id': row['field_id'],
        'bundle_fingerprint': bundle.data['identity']['content_fingerprint'], 'rankings': rankings})
    return 'completed'


def materialize_oracle(row, args):
    """Construye un bundle desde fragmentos ya mapeados a las evidencias Astra, sin rankings."""
    target = args.output/'oracle_bundles'/f"{row['sample_id']}.json"
    plan_path = args.output/'oracle_context_plan.jsonl'
    plans = read_jsonl(plan_path) if plan_path.exists() else []
    prior = next((item for item in plans if item['sample_id']==row['sample_id']),None)
    if target.exists() and prior and prior['status'] in {'ready','no_evaluable'}:
        return prior
    mapping = {item['evidence_id']:item for item in read_jsonl(args.output/'evidence_mapping.jsonl')}
    related = [mapping[eid] for eid in row.get('evidence_ids',[]) if eid in mapping]
    eligible = [item for item in related if item.get('match_type') in {
        'exact_chunk_match','normalized_chunk_match','multiple_chunk_match','partial_chunk_match'}]
    chunk_ids = sorted({cid for item in eligible for cid in item.get('chunk_ids',[])})
    if not chunk_ids:
        outcome={'schema_version':'lite-oracle-context-plan-v1','sample_id':row['sample_id'],
            'call_id':row['call_id'],'field_id':row['field_id'],'status':'no_evaluable',
            'reason':'No hay evidencia asociada a un chunk exacto o candidato parcial no ambiguo.',
            'evidence_ids':row.get('evidence_ids',[]),'chunk_ids':[]}
    else:
        import sqlite3
        from public_grants.rag.retrieval import RetrievalScope
        corpus=args.corpus
        db=sqlite3.connect(f'file:{(corpus/"rag/rag.sqlite3").resolve()}?mode=ro',uri=True);db.row_factory=sqlite3.Row
        hits=[]; occurrences_all=[]
        for rank,cid in enumerate(chunk_ids,1):
            chunk=db.execute('''SELECT c.*,d.language AS document_language FROM chunks c
                JOIN indexed_documents d ON d.document_id=c.indexed_document_id WHERE c.chunk_id=?''',(cid,)).fetchone()
            if not chunk: continue
            occ=[]
            for item in db.execute('''SELECT occurrence_id,source,source_id,capture_id,corpus_document_id,
                document_occurrence_key,relation,provenance_json FROM chunk_occurrences
                WHERE chunk_id=? AND source='sedia' AND source_id=? ORDER BY capture_id,occurrence_id''',(cid,row['call_id'])):
                value=dict(item)
                try: value['provenance']=json.loads(value.pop('provenance_json') or '{}')
                except ValueError: value['provenance']={}
                occ.append(value);occurrences_all.append(value)
            if not occ: continue
            hits.append(RetrievalHit(cid,chunk['indexed_document_id'],chunk['text'],chunk['context_text'],
                chunk['block_type'],rank,float(1/rank),'higher_is_better','reference-evidence-map',
                json.loads(chunk['locator_json']),chunk['page_start'],chunk['page_end'],
                chunk['representation_type'],chunk['representation_sha256'],chunk['document_language'],
                len(occ),False,tuple(occ),{'mapping_types':sorted({x['match_type'] for x in eligible if cid in x.get('chunk_ids',[])})}))
        db.close()
        if not hits:
            outcome={'schema_version':'lite-oracle-context-plan-v1','sample_id':row['sample_id'],
                'call_id':row['call_id'],'field_id':row['field_id'],'status':'no_evaluable',
                'reason':'Los chunks asociados no tienen ocurrencia en el ámbito de la captura seleccionada.',
                'evidence_ids':row.get('evidence_ids',[]),'chunk_ids':chunk_ids}
        else:
            scope=RetrievalScope(calls=(('sedia',row['call_id']),))
            query=' '.join(load_field_catalog()[row['field_id']].queries)
            call_context=resolve_call_context(args.corpus,'sedia',row['call_id'])
            retrieval=RetrievalResult(query,query,scope,'reference-evidence-map',
                {'mapping_sha256':sha256_file(args.output/'evidence_mapping.jsonl'),
                 'independent_of_retriever_rankings':True,'approximate_partial_matches_included':True,
                 'call_context':call_context.to_dict()},
                tuple(hits),0.0)
            snapshots=tuple(sorted({x['capture_id'] for x in occurrences_all if x.get('capture_id')}))
            bundle=EvidenceSelector().select(retrieval,purpose='approximate_reference_context',snapshots=snapshots)
            bundle.save(target)
            outcome={'schema_version':'lite-oracle-context-plan-v1','sample_id':row['sample_id'],
                'call_id':row['call_id'],'field_id':row['field_id'],'status':'ready',
                'reason':'Contexto documental vinculado por el mapa de evidencia; no implica suficiencia validada.',
                'evidence_ids':row.get('evidence_ids',[]),'chunk_ids':[hit.chunk_id for hit in hits],
                'bundle_fingerprint':bundle.data['identity']['content_fingerprint'],
                'approximate_mapping_types':sorted({x['match_type'] for x in eligible})}
    plans=[item for item in plans if item['sample_id']!=row['sample_id']]+[outcome]
    plan_path.write_text(''.join(json.dumps(item,ensure_ascii=False,sort_keys=True)+'\n' for item in sorted(plans,key=lambda x:x['sample_id'])),encoding='utf-8')
    return outcome


def provider_for(name, model, args=None):
    provider, _ = configured_model(args, name) if args else MODELS[name]
    return OllamaProvider() if provider == 'ollama' else CodexCLIProvider(model=model, reasoning_effort='medium')


def warm_local_model(model):
    response = httpx.post('http://127.0.0.1:11434/api/generate', json={
        'model':model,'prompt':'Responde solo: 1','stream':False,'keep_alive':'15m',
        'options':{'num_ctx':8192,'num_predict':1,'num_gpu':99,'temperature':0,'seed':42}},timeout=240)
    response.raise_for_status()
    item = next((x for x in httpx.get('http://127.0.0.1:11434/api/ps',timeout=10).json().get('models',[])
        if x.get('name') == model or x.get('model') == model),None)
    if not item or item.get('size_vram') != item.get('size') or item.get('context_length') != 8192:
        raise RuntimeError(f'No se inicia la fase: Ollama no confirma 100% GPU/contexto 8192: {item}')
    return {'model':model,'digest':item.get('digest'),'gpu':'100% GPU','context':8192}


def extract_row(row, args, model_key, context='rag'):
    provider_name, model = configured_model(args, model_key)
    bundle_path = args.output / ('bundles' if context=='rag' else 'oracle_bundles') / f"{row['sample_id']}.json"
    bundle = EvidenceBundle.load(bundle_path)
    prompt = build_prompt([load_field_catalog()[row['field_id']]], bundle, strategy='fieldwise')
    schema_fingerprint = hashlib.sha256(canonical(prompt['json_schema']).encode()).hexdigest()
    schema_retry_fields = {'eligible_countries', 'eligible_entity_types', 'entity_size_requirements'}
    retry_schema = (getattr(args, 'retry_schema_rejections', False) and model_key == 'luna' and
        row['field_id'] in schema_retry_fields)
    if retry_schema:
        # Los resultados terminales del modelo son inmutables: solo habilitamos
        # nueva identidad para rechazos previos del transporte.
        prior_files = list((args.output / 'runs' / 'extract' / row['sample_id']).glob(f'{context}-luna-*.json'))
        for prior_file in prior_files:
            prior_data = json.loads(prior_file.read_text(encoding='utf-8'))
            if prior_data.get('status') in {'completed', 'completed_with_issues', 'invalid_response'}:
                return 'skipped'
        history = []
        attempts_root = args.output / 'runs' / 'attempts' / 'cli' / row['sample_id']
        if attempts_root.exists():
            for archive in attempts_root.glob('*/attempt-*.json'):
                try:
                    history.append(json.loads(archive.read_text(encoding='utf-8')))
                except (OSError, ValueError):
                    continue
        for prior_file in prior_files:
            try:
                prior_data = json.loads(prior_file.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if any((output.get('provider') or {}).get('error', {}).get('type') ==
                   'provider_schema_incompatible' for output in prior_data.get('outputs', [])):
                history.append(prior_data)
        rejected = [item for item in history if any(
            (output.get('provider') or {}).get('error', {}).get('type') ==
            'provider_schema_incompatible' for output in item.get('outputs', []))]
        # Un rechazo histórico previo a inferencia no consume el presupuesto
        # de reintentos posteriores a la corrección.
        new_rejection_ids = {item.get('execution_fingerprint') for item in rejected
            if item.get('schema_adapter_version') == CodexCLIProvider.ADAPTER_VERSION}
        if len(new_rejection_ids) >= 2:
            return 'failed_retry_limit'
    fingerprint = hashlib.sha256(canonical({'sample_id': row['sample_id'], 'model': model,
        'provider': provider_name, 'bundle': bundle.data['identity']['content_fingerprint'],
        'field': row['field_id'], 'config_sha256': hashlib.sha256(args.config.read_bytes()).hexdigest(),
        'prompt_sha256': prompt['sha256'], 'schema_sha256': schema_fingerprint,
        **({'schema_adapter_version': CodexCLIProvider.ADAPTER_VERSION,
            'transport_schema_sha256': hashlib.sha256(canonical(
                CodexCLIProvider._transport_schema(prompt['json_schema'])[0]).encode()).hexdigest()}
           if retry_schema else {})}).encode()).hexdigest()
    result_path = args.output / 'runs' / 'extract' / row['sample_id'] / f'{context}-{model_key}-{fingerprint}.json'
    if result_path.exists():
        prior = json.loads(result_path.read_text(encoding='utf-8'))
        if prior.get('status') in {'completed', 'completed_with_issues', 'invalid_response'}:
            return 'skipped'
        if prior.get('status') == 'failed':
            if not getattr(args, 'retry_errors', False):
                return 'error_recoverable'
            attempts = args.output / 'runs' / 'attempts' / 'cli' / row['sample_id'] / fingerprint
            attempts.mkdir(parents=True, exist_ok=True)
            prior_attempts = list(attempts.glob('attempt-*.json'))
            if len(prior_attempts) >= 2:
                return 'failed_retry_limit'
            archived = attempts / f'attempt-{len(prior_attempts)+1:03d}.json'
            if not archived.exists():
                archived.write_bytes(result_path.read_bytes())
    if not bundle.data.get('evidence'):
        write_atomic(result_path, {'schema_version':'lite-model-run-v1','status':'not_evaluable',
            'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
            'model':model,'provider':provider_name,'bundle_fingerprint':bundle.data['identity']['content_fingerprint'],
            'reason':'EvidenceBundle vacío; contrato vigente no permite inferencia.'})
        return 'not_evaluable'
    scope = bundle.data['query']['scope']
    source, call_id = (scope.get('calls') or [['sedia', row['call_id']]])[0]
    call_context=call_context_from_bundle(bundle)
    extraction_config=json.loads(args.config.read_text(encoding='utf-8')).get('extraction', {})
    task = ExtractionTask(source=source, call_id=call_id,
        call_context=call_context.to_dict() if call_context else None,
        capture_id=(scope.get('capture_ids') or [None])[0], fields=[row['field_id']],
        model=model, strategy='fieldwise', retriever='prebuilt',
        temperature=extraction_config.get('temperature', 0), seed=extraction_config.get('seed', 42),
        max_tokens=extraction_config.get('max_output_tokens_local', 1024),
        context_window=extraction_config.get('context_window_local', 8192) if provider_name == 'ollama' else None,
        provider_options={'think': extraction_config.get('thinking', False)}, evidence_mode='prebuilt_snapshot',
        bundle_fingerprints=[bundle.data['identity']['content_fingerprint']],
        shared_bundle_fingerprint=bundle.data['identity']['content_fingerprint'])
    run = run_from_evidence(task, [bundle], provider_for(model_key, model, args),
        persist_dir=args.output / 'runs' / 'artifacts' / 'extract' / row['sample_id'] / model_key)
    payload = {'schema_version': 'lite-model-run-v1', 'status': run['status'],
        'run_id': run['run_id'], 'execution_fingerprint': fingerprint, 'sample_id': row['sample_id'],
        'call_id': row['call_id'], 'field_id': row['field_id'], 'provider': provider_name,
        'model': model, 'bundle_fingerprint': bundle.data['identity']['content_fingerprint'],
        'prompt_sha256': prompt['sha256'], 'schema_sha256': schema_fingerprint,
        **({'schema_adapter_version': CodexCLIProvider.ADAPTER_VERSION,
            'transport_schema_sha256': hashlib.sha256(canonical(
                CodexCLIProvider._transport_schema(prompt['json_schema'])[0]).encode()).hexdigest(),
            'original_schema': prompt['json_schema'],
            'transport_schema': CodexCLIProvider._transport_schema(prompt['json_schema'])[0]}
           if provider_name == 'codex-cli' else {}),
        'task': task.model_dump(mode='json'),
        'outputs': run['outputs']}
    if run['status'] in {'completed','completed_with_issues'} and any(
        not (output.get('validation') or {}).get('valid') for output in run.get('outputs', [])):
        payload['status'] = 'completed_with_issues'
    write_atomic(result_path, payload)
    return run['status']


def verify_row(row, args, extractor_key, verifier_key):
    extract_dir = args.output / 'runs' / 'extract' / row['sample_id']
    matches = list(extract_dir.glob(f'rag-{extractor_key}-*.json'))
    resolution = resolve_experiment_result(matches, context='rag', expected={
        'sample_id': row['sample_id'], 'field_id': row['field_id']})
    output_dir = args.output / 'runs' / 'verify' / row['sample_id']
    output_path = output_dir / f'{extractor_key}-by-{verifier_key}-missing-extraction.json'
    if resolution.status == 'identity_conflict':
        conflict_id = hashlib.sha256(canonical(list(resolution.candidates)).encode()).hexdigest()
        output_path = output_dir / f'{extractor_key}-by-{verifier_key}-identity-conflict-{conflict_id}.json'
        if not output_path.exists():
            write_atomic(output_path, {'status': 'identity_conflict', 'reason': resolution.incident,
                'sample_id': row['sample_id'], 'extractor': extractor_key, 'verifier': verifier_key,
                'candidate_artifacts': list(resolution.candidates)})
        return 'identity_conflict'
    if resolution.record is None or not resolution.has_response:
        if output_path.exists(): return 'skipped'
        write_atomic(output_path, {'status': 'no_evaluable', 'reason': 'extractor_result_missing',
            'sample_id': row['sample_id'], 'extractor': extractor_key, 'verifier': verifier_key})
        return 'no_evaluable'
    extraction = resolution.record
    selected_path = Path(resolution.artifact)
    source_bundle_fingerprint = extraction.get('bundle_fingerprint')
    source_run_id = extraction.get('run_id')
    source_result_fingerprint = hashlib.sha256(selected_path.read_bytes()).hexdigest()
    verify_key = hashlib.sha256(canonical({'sample_id':row['sample_id'],
        'source_run_id':source_run_id,'extractor':extractor_key,'verifier':verifier_key,
        'bundle':source_bundle_fingerprint,
        'extractor_result':source_result_fingerprint}).encode()).hexdigest()
    output_path = output_dir / f'{extractor_key}-by-{verifier_key}-{verify_key}.json'
    if output_path.exists():
        prior=json.loads(output_path.read_text(encoding='utf-8'))
        if prior.get('status') in {'completed','no_evaluable'}: return 'skipped'
        if prior.get('status') in {'error_recoverable','error_definitive'}:
            if not getattr(args,'retry_errors',False): return prior['status']
            attempts=args.output/'runs'/'attempts'/'verification'/row['sample_id']/verify_key
            attempts.mkdir(parents=True,exist_ok=True);prior_attempts=list(attempts.glob('attempt-*.json'))
            if len(prior_attempts)>=2:return 'failed_retry_limit'
            archived=attempts/f'attempt-{len(prior_attempts)+1:03d}.json'
            if not archived.exists():archived.write_bytes(output_path.read_bytes())
    output = extraction.get('outputs', [{}])[0]
    parsed = (output.get('validation') or {}).get('parsed')
    candidates = parsed.get('fields', []) if parsed else []
    if not candidates:
        write_atomic(output_path, {'status': 'no_evaluable', 'reason': 'extraction_invalid_or_issues',
            'source_status': extraction.get('status'), 'sample_id': row['sample_id'],
            'extractor': extractor_key, 'verifier': verifier_key,
            'source_result_fingerprint': source_result_fingerprint,
            'source_run_id': source_run_id,'bundle_fingerprint':source_bundle_fingerprint})
        return 'no_evaluable'
    bundle = EvidenceBundle.load(args.output / 'bundles' / f"{row['sample_id']}.json")
    scope_data=bundle.data.get('query',{}).get('scope',{})
    source,call_id=(scope_data.get('calls') or [['sedia',row['call_id']]])[0]
    from public_grants.verification import DeterministicVerifier
    deterministic = DeterministicVerifier().verify(extraction, bundle, task=extraction.get('task'))
    eligible = next((item for item in deterministic.get('fields', []) if item.get('field') == row['field_id']), None)
    candidate = (eligible or {}).get('candidate')
    if not eligible or not eligible.get('semantic_eligible'):
        if output_path.exists() and json.loads(output_path.read_text(encoding='utf-8')).get('status')=='no_evaluable': return 'skipped'
        write_atomic(output_path, {'status': 'no_evaluable', 'reason': 'deterministic_validation_blocked_semantic_verification',
            'sample_id': row['sample_id'],'extractor': extractor_key, 'verifier': verifier_key,
            'source_result_fingerprint':source_result_fingerprint,'source_run_id':source_run_id,
            'bundle_fingerprint':source_bundle_fingerprint,
            'candidate_fingerprint':(eligible or {}).get('candidate_fingerprint'),
            'deterministic':deterministic})
        return 'no_evaluable'
    provider_name, model = configured_model(args, verifier_key)
    verifier = SemanticVerifier(provider_for(verifier_key, model, args), model=model,
        context_window=8192 if provider_name == 'ollama' else None,
        temperature=0, seed=42, max_tokens=384)
    result = verifier.verify_candidate(candidate, bundle, task={'sample_id': row['sample_id']})
    status = str((result.get('verification') or {}).get('verification_status'))
    result.setdefault('candidate_fingerprint',eligible.get('candidate_fingerprint'))
    result.setdefault('bundle_fingerprint',bundle.data['identity']['content_fingerprint'])
    from public_grants.consolidation import consolidate_call
    capture_ids=scope_data.get('capture_ids') or None
    consolidation=consolidate_call(source=source,call_id=call_id,extractions=[extraction],
        verifications=[{'manifest':{'source_run_id':extraction.get('run_id')},'results':[result]}],
        capture_ids=capture_ids,
        fields=[row['field_id']])
    provider_result=result.get('provider') or {}
    execution_status='error_recoverable' if provider_result.get('error') else ('error_definitive' if (result.get('verification') or {}).get('verification_status')=='error' else 'completed')
    payload={'status': execution_status, 'sample_id': row['sample_id'],
        'extractor': extractor_key, 'verifier': verifier_key, 'source_run_id': extraction.get('run_id'),
        'field_id':row['field_id'],'call_id':call_id,'bundle_fingerprint': bundle.data['identity']['content_fingerprint'],
        'source_result_fingerprint':source_result_fingerprint,
        'candidate_fingerprint':eligible.get('candidate_fingerprint'),
        'deterministic':deterministic,'result': result,'consolidation':consolidation}
    write_atomic(output_path,payload)
    write_atomic(args.output/'consolidated'/f'{row["sample_id"]}-{extractor_key}-by-{verifier_key}-{consolidation["fingerprint"][:12]}.json',consolidation)
    return execution_status


def main(argv=None):
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from lite_cli import cli_main
    return cli_main(argv)


if __name__ == '__main__':
    sys.modules.setdefault('run_lite', sys.modules[__name__])
    raise SystemExit(main())
