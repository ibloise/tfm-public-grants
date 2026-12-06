#!/usr/bin/env python3
"""EXP-005-LITE: verificación ciega, individual y multidimensional de candidatos V3."""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from contextlib import contextmanager
import fcntl
import hashlib
import itertools
import json
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'scripts'))

from public_grants.call_context import CallContext
from public_grants.exp005_verification import (DIMENSIONS, DIMENSION_STATES,
    EXP005_CONTRACT_VERSION, EXP005_PROMPT_VERSION, JUDGMENT_SCHEMA,
    acceptance_policy, build_verification_prompt, compare_assertions,
    derive_global_status, fingerprint, structural_decision, validate_judgment)
from public_grants.extraction import load_field_catalog
from public_grants.llm import (CodexCLIProvider, GenerationRequest, OllamaProvider,
    generation_preflight)
from public_grants.rag.evidence import EvidenceBundle
import exp_002_lite as exp2

OUT = ROOT / 'reports/exp-005-lite'
EXP4 = ROOT / 'reports/exp-004-lite'
MODELS = {'qwen': 'qwen3.5:9b', 'ministral': 'ministral-3:8b', 'luna': 'gpt-6-luna'}
EXTRACTORS = tuple(MODELS)
LOCAL = {'context_window': 8192, 'max_tokens': 512, 'temperature': 0, 'seed': 42, 'think': False}
PREPARATION_VERSION = 'exp-005-preparation-v1'
def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
        default=str) + '\n', encoding='utf-8')
    temp.replace(path)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def manifest_path():
    return OUT / 'manifest.json'


def load_manifest():
    if not manifest_path().is_file():
        raise RuntimeError('Ejecute prepare primero.')
    return read_json(manifest_path())


def _attempt_files(extractor, sample_id):
    folder = EXP4 / 'runs' / extractor / sample_id
    return sorted(folder.glob('attempt-*.json')) if folder.is_dir() else []


def _candidate_identity(sample_id, field_id, value, normalized, bundle_fp, evidence_ids):
    citations = None if not isinstance(evidence_ids, list) else sorted(
        {json.dumps(item, ensure_ascii=False, sort_keys=True) for item in evidence_ids})
    return {'sample_id': sample_id, 'field_id': field_id, 'value': value,
        'normalized_value': normalized, 'bundle_fingerprint': bundle_fp,
        'evidence_ids': citations if citations is not None else evidence_ids}


def _reference_evidence(row, bundle):
    ids = set((row.get('reference') or {}).get('evidence_ids') or [])
    return [item for item in bundle.data.get('evidence', []) if item.get('evidence_id') in ids]


def _append_provenance(record, provenance):
    """Deduplica la inferencia, pero conserva cada procedencia de extracción."""
    if provenance not in record['provenance']:
        record['provenance'].append(provenance)


def prepare():
    source_manifest_path = EXP4 / 'manifest.json'
    source = read_json(source_manifest_path)
    if source.get('experiment_id') != 'EXP-004-LITE' or len(source.get('rows', [])) != 20:
        raise RuntimeError('EXP-004 debe aportar sus mismos 20 pares experimentales.')
    exp2_manifest_path = ROOT / 'reports/exp-002-lite/manifest.json'
    exp3_manifest_path = ROOT / 'reports/exp-003-lite/manifest.json'
    exp2_manifest, exp3_manifest = read_json(exp2_manifest_path), read_json(exp3_manifest_path)
    for source_key, path in (('EXP-002', exp2_manifest_path), ('EXP-003', exp3_manifest_path)):
        registered = (source.get('source_manifests') or {}).get(source_key, {}).get('sha256')
        if registered and registered != sha256_file(path):
            raise RuntimeError(f"El manifiesto fuente {source_key} cambió desde EXP-004.")
    identity = lambda rows: [(row['sample_id'], row['call_id'], row['field_id']) for row in rows]
    source_identity = identity(source['rows'])
    if source_identity != identity(exp2_manifest.get('rows', [])) or source_identity != identity(exp3_manifest.get('rows', [])):
        raise RuntimeError('Los casos de EXP-004 no coinciden exactamente con EXP-002 y EXP-003.')
    source_hash = sha256_file(source_manifest_path)
    source_bundle_rows = {row['sample_id']: row for row in exp3_manifest['rows']}
    unique = {}
    source_results = []
    case_payloads = []
    planned = Counter()
    for row in source['rows']:
        bundle_path = ROOT / row['bundle_path']
        bundle = EvidenceBundle.load(bundle_path)
        bundle_fp = bundle.data['identity']['content_fingerprint']
        if bundle_fp != row['bundle_fingerprint']:
            raise RuntimeError(f"Fingerprint de bundle EXP-003 incorrecto: {row['sample_id']}")
        exp3_row = source_bundle_rows[row['sample_id']]
        if row['bundle_path'] != exp3_row['bundle_path'] or bundle_fp != exp3_row['bundle_fingerprint']:
            raise RuntimeError(f"EXP-004 no reutiliza el bundle registrado por EXP-003: {row['sample_id']}")
        if bundle.data.get('retrieval', {}).get('retriever') != 'weighted-rrf-v1':
            raise RuntimeError(f"Bundle sin recuperación contextualizada EXP-003: {row['sample_id']}")
        context = row.get('call_context') or bundle.data.get('query', {}).get('call_context')
        if not context:
            raise RuntimeError(f"Falta CallContext: {row['sample_id']}")
        CallContext.from_mapping(context)
        if context != bundle.data.get('query', {}).get('call_context'):
            raise RuntimeError(f"CallContext distinto entre EXP-004 y bundle EXP-003: {row['sample_id']}")
        if str(context.get('identifier')) != str(row['call_id']):
            raise RuntimeError(f"CallContext no corresponde al caso: {row['sample_id']}")
        case_info = {'sample_id': row['sample_id'], 'call_id': row['call_id'],
            'call_title': row.get('call_title'), 'field_id': row['field_id'],
            'call_context': context, 'bundle_path': row['bundle_path'],
            'bundle_fingerprint': bundle_fp, 'reference': row.get('reference'),
            'bundle_hash': sha256_file(bundle_path)}
        case_payloads.append(case_info)
        for extractor in EXTRACTORS:
            attempts = _attempt_files(extractor, row['sample_id'])
            if not attempts:
                source_results.append({'sample_id': row['sample_id'], 'extractor': extractor,
                    'status': 'source_attempt_missing', 'candidate_ids': []})
                continue
            artifact_path = attempts[-1]
            artifact_hash = sha256_file(artifact_path)
            attempt = read_json(artifact_path)
            case_matches = (attempt.get('sample_id') == row['sample_id'] and
                attempt.get('call_id') == row['call_id'] and attempt.get('field_id') == row['field_id'] and
                attempt.get('model_key') == extractor)
            validation = attempt.get('candidate_validation') or {}
            candidates = validation.get('candidates') or []
            candidate_ids = []
            for candidate in candidates:
                value = candidate.get('value_text')
                normalization = candidate.get('normalization') or {}
                normalized = normalization.get('normalized_value')
                identity = _candidate_identity(row['sample_id'], row['field_id'], value,
                    normalized, bundle_fp, candidate.get('evidence_ids'))
                cid = fingerprint(identity)
                candidate_ids.append(cid)
                decision = structural_decision(candidate, expected_sample_id=row['sample_id'],
                    row=case_info, bundle=bundle)
                if not case_matches:
                    decision['structurally_valid'] = False
                    decision['decision'] = 'excluded_structural'
                    decision['issues'].append('source_artifact_case_identity_mismatch')
                record = unique.setdefault(cid, {'candidate_id': cid, 'case': case_info,
                    'value_original': value, 'normalized_value': normalized,
                    'normalization_status': normalization.get('normalization_status'),
                    'normalization_issues': normalization.get('issues', []),
                    'evidence_ids': candidate.get('evidence_ids') or [],
                    'bundle_fingerprint': bundle_fp, 'candidate_fingerprint': cid,
                    'structural_validation': decision, 'provenance': [],
                    'verifiers': [], 'deduplicated_from': []})
                if record['candidate_fingerprint'] != cid:
                    raise RuntimeError('Colisión de fingerprint de candidato.')
                provenance = {'extractor': extractor, 'source_artifact': str(artifact_path.relative_to(ROOT)),
                    'source_artifact_sha256': artifact_hash, 'candidate_index': candidate.get('candidate_index'),
                    'raw_candidate': candidate.get('raw_candidate'),
                    'source_candidate_structurally_valid': candidate.get('structurally_valid') is True}
                _append_provenance(record, provenance)
                assignment = record.setdefault('_assignments', [])
                for verifier in EXTRACTORS:
                    if verifier != extractor:
                        pair = {'extractor': extractor, 'verifier': verifier}
                        if pair not in assignment:
                            assignment.append(pair)
                        planned[(extractor, verifier, row['field_id'])] += 1
                if decision['structurally_valid']:
                    for verifier in EXTRACTORS:
                        if any(p['extractor'] != verifier for p in record['provenance']):
                            if verifier not in record['verifiers']:
                                record['verifiers'].append(verifier)
            source_results.append({'sample_id': row['sample_id'], 'extractor': extractor,
                'source_artifact': str(artifact_path.relative_to(ROOT)),
                'source_artifact_sha256': artifact_hash, 'status': attempt.get('status'),
                'schema_valid': validation.get('schema_valid'),
                'candidate_ids': candidate_ids, 'candidate_count': len(candidates),
                'candidate_empty': len(candidates) == 0})

    # Assignments are built after provenance is complete to support duplicates across extractors.
    for record in unique.values():
        provenance_extractors = {item['extractor'] for item in record['provenance']}
        record['verifiers'] = sorted(verifier for verifier in EXTRACTORS
            if any(extractor != verifier for extractor in provenance_extractors))
        record['assignments'] = sorted({(item['extractor'], verifier)
            for item in record['provenance'] for verifier in EXTRACTORS
            if verifier != item['extractor']})
        record['assignments'] = [{'extractor': extractor, 'verifier': verifier}
            for extractor, verifier in record['assignments']]
        record['deduplicated_from'] = [{'extractor': item['extractor'],
            'candidate_index': item['candidate_index'], 'source_artifact': item['source_artifact']}
            for item in record['provenance']]
        record.pop('_assignments', None)

    manifest = {'schema_version': 'exp-005-lite-manifest-v1', 'preparation_version': PREPARATION_VERSION,
        'experiment_id': 'EXP-005-LITE',
        'source': {'experiment': 'EXP-004-LITE', 'manifest': str(source_manifest_path.relative_to(ROOT)),
            'manifest_sha256': source_hash, 'sample_fingerprint': source.get('sample_fingerprint'),
            'upstream_manifests': {
                'EXP-002-LITE': {'path': str(exp2_manifest_path.relative_to(ROOT)), 'sha256': sha256_file(exp2_manifest_path)},
                'EXP-003-LITE': {'path': str(exp3_manifest_path.relative_to(ROOT)), 'sha256': sha256_file(exp3_manifest_path)}}},
        'prompt_version': EXP005_PROMPT_VERSION, 'contract_version': EXP005_CONTRACT_VERSION,
        'judgment_schema': JUDGMENT_SCHEMA, 'models': MODELS,
        'generation_configuration': {'ollama': LOCAL, 'codex-cli': {'reasoning_effort': 'medium'}},
        'context_scope': 'cited_evidence_only_not_exhaustive', 'autoverification': False,
        'candidate_count_after_strict_deduplication': len(unique),
        'source_candidate_count': sum(len(item['candidate_ids']) for item in source_results),
        'planned_evaluations_by_pair': [
            {'extractor': extractor, 'verifier': verifier, 'field_id': field_id, 'planned': count}
            for (extractor, verifier, field_id), count in sorted(planned.items())],
        'cases': case_payloads, 'source_extractions': source_results,
        'candidates': list(unique.values())}
    refresh_preparation = False
    if manifest_path().exists():
        existing = read_json(manifest_path())
        if fingerprint(existing) != fingerprint(manifest):
            if existing.get('source', {}).get('manifest_sha256') != source_hash:
                raise RuntimeError('El manifiesto EXP-005 está congelado y EXP-004 cambió desde prepare.')
            if any((OUT / 'runs').rglob('attempt-*.json')):
                raise RuntimeError('No se puede actualizar el manifiesto con verificaciones ya iniciadas.')
            print('Actualizando la preparación offline EXP-005; no hay inferencias previas.')
            refresh_preparation = True
        else:
            print(f"Manifiesto congelado sin cambios: {manifest_path()}")
            return 0
    OUT.mkdir(parents=True, exist_ok=True)
    write_json(manifest_path(), manifest)
    queue_path = OUT / 'adjudication_queue.jsonl'
    if not queue_path.exists() or refresh_preparation:
        prior_adjudications = {}
        if queue_path.exists():
            for line in queue_path.read_text(encoding='utf-8').splitlines():
                if line.strip():
                    old_entry=json.loads(line)
                    prior_adjudications[old_entry['candidate_id']] = old_entry.get('adjudication') or {}
        with queue_path.open('w', encoding='utf-8') as stream:
            for item in manifest['candidates']:
                case = item['case']; bundle = EvidenceBundle.load(ROOT / case['bundle_path'])
                cited = [bundle.resolve_citation(eid) for eid in item['evidence_ids']
                    if any(e.get('evidence_id') == eid for e in bundle.data.get('evidence', []))]
                entry = {'candidate_id': item['candidate_id'], 'case': {key: case[key]
                    for key in ('sample_id', 'call_id', 'call_title', 'field_id', 'call_context')},
                    'value_original': item['value_original'], 'normalized_value': item['normalized_value'],
                    'evidence_ids': item['evidence_ids'], 'evidence': cited,
                    'reference_evidence_auxiliary': _reference_evidence(case, bundle),
                    'reference_astra_auxiliary': case.get('reference'), 'provenance': item['provenance'],
                    'adjudication': prior_adjudications.get(item['candidate_id']) or {
                        'grounding': None, 'concept': None, 'applicability': None,
                        'global_correctness': None, 'normalization_correct': None, 'observations': ''}}
                stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n')
    print(f"EXP-005 preparado offline: {len(case_payloads)} casos, "
        f"{manifest['source_candidate_count']} candidatos fuente, {len(unique)} candidatos únicos; "
        f"cola: {queue_path}")
    return 0


def _provider(verifier):
    model = MODELS[verifier]
    if verifier == 'luna':
        return CodexCLIProvider(model=model, reasoning_effort='medium'), None, None
    provider = OllamaProvider()
    identity = exp2._ensure_local_model_loaded(model, provider)
    return provider, identity, 8192


def _make_request(prompt, verifier):
    model = MODELS[verifier]
    if verifier == 'luna':
        return GenerationRequest(model=model, messages=prompt['messages'],
            json_schema=prompt['json_schema'], parameters={'reasoning_effort': 'medium'},
            prompt_id=prompt['sha256'], timeout_seconds=600)
    return GenerationRequest(model=model, messages=prompt['messages'],
        json_schema=prompt['json_schema'], parameters={'temperature': 0, 'think': False},
        prompt_id=prompt['sha256'], context_window=8192, seed=42, max_tokens=512,
        timeout_seconds=300)


def _result_files(verifier, candidate_id):
    directory = OUT / 'runs' / verifier / candidate_id
    return sorted(directory.glob('attempt-*.json')) if directory.is_dir() else []


def _recoverable(record):
    if record.get('status') == 'started':
        return True
    error = record.get('error') or {}
    kind, message = str(error.get('type', '')).lower(), str(error.get('message', '')).lower()
    return any(token in kind + ' ' + message for token in (
        'timeout', 'connect', 'temporar', 'quota', '429', 'rate limit', 'gpu_not_confirmed',
        'gpu_context', 'codex_cli_failed', 'codex_connectivity', 'readtimeout'))


def _run_one(item, verifier, provider, gpu_identity, *, retry_errors=False):
    cid = item['candidate_id']; directory = OUT / 'runs' / verifier / cid
    directory.mkdir(parents=True, exist_ok=True)
    prior_paths = _result_files(verifier, cid)
    for path in prior_paths:
        old = read_json(path)
        if old.get('status') in {'completed', 'invalid_response', 'truncated', 'excluded_structural'}:
            return 'preserved'
    if prior_paths and (not retry_errors or not all(_recoverable(read_json(path)) for path in prior_paths)):
        return 'error_preserved'
    if len(prior_paths) >= 2:
        return 'retry_limit'
    attempt_number = len(prior_paths) + 1
    case = item['case']; bundle = EvidenceBundle.load(ROOT / case['bundle_path'])
    decision = item['structural_validation']
    if not decision['structurally_valid']:
        # A deterministic exclusion is persisted and never sent to an LLM.
        record = {'schema_version': 'exp-005-verification-attempt-v1', 'experiment_id': 'EXP-005-LITE',
            'candidate_id': cid, 'verifier': verifier, 'attempt': attempt_number,
            'status': 'excluded_structural', 'deterministic_decision': decision,
            'inference_invoked': False, 'started_at': time.time()}
        write_json(directory / f'attempt-{attempt_number:03}.json', record)
        return 'excluded'
    candidate = {'value': item['value_original'], 'normalized_value': item['normalized_value'],
        'evidence_ids': item['evidence_ids']}
    prompt = build_verification_prompt(call_context=case['call_context'], field_id=case['field_id'],
        candidate=candidate, bundle=bundle)
    request = _make_request(prompt, verifier)
    preflight = generation_preflight(request)
    execution_fp = fingerprint({'candidate_id': cid, 'verifier': verifier, 'model': MODELS[verifier],
        'prompt_sha256': prompt['sha256'], 'schema': JUDGMENT_SCHEMA,
        'configuration': LOCAL if verifier != 'luna' else {'reasoning_effort': 'medium'}})
    started = time.time()
    record = {'schema_version': 'exp-005-verification-attempt-v1', 'experiment_id': 'EXP-005-LITE',
        'candidate_id': cid, 'sample_id': case['sample_id'], 'call_id': case['call_id'],
        'field_id': case['field_id'], 'verifier': verifier, 'provider': 'codex-cli' if verifier == 'luna' else 'ollama',
        'model': MODELS[verifier], 'attempt': attempt_number, 'status': 'started',
        'started_at': time.time(),
        'value_original': item['value_original'], 'normalized_value': item['normalized_value'],
        'normalization_status': item['normalization_status'], 'evidence_ids': item['evidence_ids'],
        'bundle_path': case['bundle_path'], 'bundle_fingerprint': item['bundle_fingerprint'],
        'call_context': case['call_context'], 'system_prompt': prompt['messages'][0]['content'],
        'user_prompt': prompt['messages'][1]['content'], 'messages': prompt['messages'],
        'original_schema': JUDGMENT_SCHEMA, 'transport_schema': None, 'prompt_version': EXP005_PROMPT_VERSION,
        'contract_version': EXP005_CONTRACT_VERSION, 'prompt_sha256': prompt['sha256'],
        'candidate_fingerprint': cid, 'execution_fingerprint': execution_fp,
        'requested_configuration': LOCAL if verifier != 'luna' else {'reasoning_effort': 'medium'},
        'effective_configuration': None, 'preflight': preflight, 'context_requested': request.context_window,
        'context_effective': None, 'gpu_confirmed': bool(gpu_identity),
        'gpu_identity': gpu_identity, 'model_identity': gpu_identity, 'inference_invoked': False,
        'raw_response': None, 'transport_response': None, 'restored_response': None,
        'restoration_error': None, 'validation': None, 'global_status': None,
        'acceptance': None, 'error': None,
        'input_tokens': None, 'output_tokens': None, 'reasoning_tokens': None,
        'finish_reason': None, 'latency_ms': None, 'provider_metadata': None}
    if not preflight['fits']:
        record.update(status='context_incident', error={'type': 'context_insufficient',
            'message': 'El preflight excede el contexto; no se llamó al proveedor.'},
            latency_ms=(time.time() - started) * 1000)
        write_json(directory / f'attempt-{attempt_number:03}.json', record)
        return 'error'
    try:
        record['inference_invoked'] = True
        write_json(directory / f'attempt-{attempt_number:03}.json', record)
        generated = provider.generate(request)
        response = generated.response
        original_response = generated.transport_response if verifier == 'luna' and generated.transport_response is not None else response
        record.update({'raw_response': original_response, 'transport_response': generated.transport_response,
            'restored_response': response,
            'restoration_error': generated.restoration_error,
            'transport_schema': generated.effective_schema,
            'provider_metadata': generated.__dict__, 'effective_configuration': generated.effective_parameters,
            'model_identity': generated.effective_model or gpu_identity,
            'context_effective': ((generated.effective_model or {}).get('gpu_execution') or {}).get('context_length'),
            'gpu_confirmed': verifier == 'luna' or (((generated.effective_model or {}).get('gpu_execution') or {}).get('processor') == '100% GPU'),
            'input_tokens': generated.input_tokens, 'output_tokens': generated.output_tokens,
            'reasoning_tokens': generated.reasoning_tokens, 'finish_reason': generated.finish_reason,
            'latency_ms': generated.total_ms or (time.time() - started) * 1000})
        if generated.error:
            record.update(status='technical_error', error=generated.error)
        elif generated.restoration_error:
            record.update(status='technical_error', error={'type': 'schema_restoration_error',
                'details': generated.restoration_error})
        elif verifier != 'luna' and record['gpu_confirmed'] is not True:
            record.update(status='technical_error', error={'type': 'gpu_postcheck_failed',
                'message': 'La respuesta del runtime no confirma ejecución íntegra en GPU.'})
        elif generated.finish_reason in {'length', 'max_tokens'}:
            record.update(status='truncated', error={'type': 'response_truncated',
                'message': generated.finish_reason})
        else:
            validation = validate_judgment(response)
            record['validation'] = validation
            if not validation['schema_valid']:
                record.update(status='invalid_response', error={'type': 'contract_invalid',
                    'details': validation['errors']})
            else:
                judgment = validation['parsed']
                global_status = derive_global_status(judgment)
                record.update(status='completed', judgment=judgment, global_status=global_status,
                    acceptance=acceptance_policy(global_status, True))
    except Exception as exc:
        record.update(status='technical_error', error={'type': type(exc).__name__, 'message': str(exc)},
            latency_ms=(time.time() - started) * 1000)
    write_json(directory / f'attempt-{attempt_number:03}.json', record)
    return record['status']


def run(extractor=None, verifier=None, *, run_all=False, retry_errors=False, limit=None):
    manifest = load_manifest()
    combinations = [(assignment['extractor'], assignment['verifier'])
        for candidate in manifest['candidates'] for assignment in candidate['assignments']]
    wanted = sorted(set(combinations), key=lambda x: (x[1], x[0])) if run_all else [(extractor, verifier)]
    completed_errors = 0
    for extractor_key, verifier_key in wanted:
        if extractor_key not in EXTRACTORS or verifier_key not in EXTRACTORS or extractor_key == verifier_key:
            raise ValueError('Combinación extractor/verificador inválida o autoverificación no permitida.')
        candidates = [item for item in manifest['candidates']
            if {'extractor': extractor_key, 'verifier': verifier_key} in item['assignments']]
        if limit is not None:
            candidates = candidates[:limit]
        lock_key = 'ollama-gpu' if verifier_key != 'luna' else 'codex-cli'
        lock_path = OUT / f'.exp005-{lock_key}.lock'
        OUT.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a+') as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(f'Ya hay una ejecución EXP-005 activa con {verifier_key}.') from exc
            try:
                provider, gpu_identity, _ = _provider(verifier_key)
                for index, item in enumerate(candidates, 1):
                    status = _run_one(item, verifier_key, provider, gpu_identity,
                        retry_errors=retry_errors)
                    completed_errors += status in {'technical_error', 'context_incident',
                        'invalid_response', 'truncated', 'error_preserved', 'retry_limit'}
                    print(f"EXP-005 | {extractor_key}/{verifier_key} | {index}/{len(candidates)} | "
                        f"{item['case']['sample_id']} | {item['candidate_id'][:10]} | {status}", flush=True)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    return 1 if completed_errors else 0


def _latest_attempt(verifier, candidate_id):
    paths = _result_files(verifier, candidate_id)
    return read_json(paths[-1]) if paths else None


def _adjudications():
    path = OUT / 'adjudication_queue.jsonl'
    results = {}
    if path.is_file():
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip(): continue
            item = json.loads(line); results[item['candidate_id']] = item.get('adjudication') or {}
    return results


def _kappa(left, right, categories):
    if not left: return None
    observed = sum(a == b for a, b in zip(left, right)) / len(left)
    left_counts, right_counts = Counter(left), Counter(right)
    expected = sum(left_counts[c] * right_counts[c] for c in categories) / (len(left) ** 2)
    return None if expected == 1 else (observed - expected) / (1 - expected)


def report():
    manifest = load_manifest()
    candidate_map = {item['candidate_id']: item for item in manifest['candidates']}
    records = []
    for candidate in manifest['candidates']:
        for verifier in candidate['verifiers']:
            attempt = _latest_attempt(verifier, candidate['candidate_id'])
            records.append({'candidate': candidate, 'verifier': verifier, 'attempt': attempt})
    paired = []
    for record in records:
        candidate = record['candidate']; attempt = record['attempt'] or {}
        judgment = attempt.get('judgment') or {}
        paired.append({'candidate_id': candidate['candidate_id'], 'sample_id': candidate['case']['sample_id'],
            'call_id': candidate['case']['call_id'], 'field_id': candidate['case']['field_id'],
            'verifier': record['verifier'], 'extractors': ','.join(sorted({p['extractor'] for p in candidate['provenance']})),
            'value_original': candidate['value_original'], 'normalized_value': json.dumps(candidate['normalized_value'], ensure_ascii=False),
            'evidence_ids': json.dumps(candidate['evidence_ids'], ensure_ascii=False),
            'normalization_status': candidate['normalization_status'],
            'normalization_issues': json.dumps(candidate.get('normalization_issues', []), ensure_ascii=False),
            'structural_valid': candidate['structural_validation']['structurally_valid'],
            'status': attempt.get('status', 'not_run'), **{key: judgment.get(key) for key in DIMENSIONS},
            'global_status': attempt.get('global_status'), 'acceptance': attempt.get('acceptance'),
            'explanation': judgment.get('explanation'), 'bundle_fingerprint': candidate['bundle_fingerprint'],
            'input_tokens': attempt.get('input_tokens'), 'output_tokens': attempt.get('output_tokens'),
            'reasoning_tokens': attempt.get('reasoning_tokens'), 'latency_ms': attempt.get('latency_ms'),
            'truncated': attempt.get('status') == 'truncated',
            'context_incident': attempt.get('status') == 'context_incident',
            'technical_error': attempt.get('status') == 'technical_error',
            'issues': json.dumps({'structural': candidate['structural_validation'].get('issues'),
                'validation': (attempt.get('validation') or {}).get('errors'), 'error': attempt.get('error')},
                ensure_ascii=False, sort_keys=True)})

    metrics = []
    group_keys = {(extractor, verifier, case['field_id']) for case in manifest['cases']
        for extractor in EXTRACTORS for verifier in EXTRACTORS if extractor != verifier}
    for extractor, verifier, field_id in sorted(group_keys):
        source_rows = [item for item in manifest['source_extractions']
            if item['extractor'] == extractor and
            next((case['field_id'] for case in manifest['cases'] if case['sample_id'] == item['sample_id']), None) == field_id]
        assigned = [item for item in manifest['candidates'] if item['case']['field_id'] == field_id and
            {'extractor': extractor, 'verifier': verifier} in item['assignments']]
        unique_ids = {item['candidate_id'] for item in assigned}
        attempts = [_latest_attempt(verifier, cid) for cid in unique_ids]
        valid = [item for item in attempts if item and item.get('status') == 'completed']
        counts = Counter(item.get('global_status') for item in valid)
        planned = sum(1 for source in manifest['source_extractions'] if source['extractor'] == extractor
            for cid in source['candidate_ids'] if candidate_map[cid]['case']['field_id'] == field_id)
        invalid_source = sum(1 for source in manifest['source_extractions'] if source['extractor'] == extractor
            for cid in source['candidate_ids'] if candidate_map[cid]['case']['field_id'] == field_id
            and not candidate_map[cid]['structural_validation']['structurally_valid'])
        reused = sum(bool(set(p['extractor'] for p in item['provenance']) - {extractor})
            for item in assigned)
        valid_unique = sum(item['structural_validation']['structurally_valid'] for item in assigned)
        metrics.append({'model': verifier, 'extractor': extractor, 'field_id': field_id,
            'source_cases': len(source_rows),
            'source_cases_with_candidates': sum(item.get('candidate_count', 0) > 0 for item in source_rows),
            'source_cases_without_candidates': sum(item.get('candidate_count', 0) == 0 for item in source_rows),
            'source_candidates': sum(item.get('candidate_count', 0) for item in source_rows),
            'planned_evaluations': planned, 'unique_inferences': valid_unique,
            'deduplicated_evaluations': max(0, planned - valid_unique - invalid_source),
            'evaluations_reused_across_extractors': reused,
            'structurally_excluded': sum(not item['structural_validation']['structurally_valid'] for item in assigned),
            'inferences_made': sum(bool(item and item.get('inference_invoked')) for item in attempts),
            'inferences_completed': sum(bool(item and item.get('status') == 'completed') for item in attempts),
            'interpretable': sum(bool(item and item.get('validation', {}).get('valid_json')) for item in attempts),
            'schema_conforming': len(valid), 'accepted': counts['supported'], 'rejected': counts['unsupported'],
            'partial': counts['partially_supported'], 'indeterminate': counts['indeterminate'],
            'technical_errors': sum(bool(item and item.get('status') in {'technical_error','context_incident','started'}) for item in attempts),
            'truncations': sum(bool(item and item.get('status') == 'truncated') for item in attempts),
            'context_incidents': sum(bool(item and item.get('status') == 'context_incident') for item in attempts),
            'input_tokens': sum(item.get('input_tokens') or 0 for item in valid),
            'output_tokens': sum(item.get('output_tokens') or 0 for item in valid),
            'reasoning_tokens': sum(item.get('reasoning_tokens') or 0 for item in valid),
            'latency_mean_ms': round(sum(item.get('latency_ms') or 0 for item in valid) / len(valid), 2) if valid else None,
            **{f'{dimension}_{state}': sum(item.get('judgment', {}).get(dimension) == state for item in valid)
                for dimension in DIMENSIONS for state in DIMENSION_STATES},
            'acceptance_rate': round(counts['supported'] / len(valid), 4) if valid else None,
            'rejection_rate': round(counts['unsupported'] / len(valid), 4) if valid else None,
            'partial_rate': round(counts['partially_supported'] / len(valid), 4) if valid else None,
            'indeterminate_rate': round(counts['indeterminate'] / len(valid), 4) if valid else None})

    # Totales por verificador/campo: contabiliza una sola llamada para candidatos deduplicados
    # entre extractores y mantiene aparte exclusiones y reutilizaciones.
    for verifier in EXTRACTORS:
        for field_id in sorted({item['field_id'] for item in manifest['cases']}):
            assigned = [item for item in manifest['candidates'] if item['case']['field_id'] == field_id
                and verifier in item['verifiers']]
            source_rows = [item for item in manifest['source_extractions'] if item['extractor'] != verifier
                and next((case['field_id'] for case in manifest['cases'] if case['sample_id'] == item['sample_id']), None) == field_id]
            attempts = [_latest_attempt(verifier, item['candidate_id']) for item in assigned]
            valid = [item for item in attempts if item and item.get('status') == 'completed']
            counts = Counter(item.get('global_status') for item in valid)
            provenance_evaluations = sum(sum(a['verifier'] == verifier for a in item['assignments']) for item in assigned)
            metric = {'model': verifier, 'extractor': 'ALL', 'field_id': field_id,
                'source_cases': len(source_rows),
                'source_cases_with_candidates': sum(item.get('candidate_count', 0) > 0 for item in source_rows),
                'source_cases_without_candidates': sum(item.get('candidate_count', 0) == 0 for item in source_rows),
                'source_candidates': sum(item.get('candidate_count', 0) for item in source_rows),
                'planned_evaluations': provenance_evaluations,
                'unique_inferences': sum(item['structural_validation']['structurally_valid'] for item in assigned),
                'deduplicated_evaluations': max(0, provenance_evaluations - len(assigned)),
                'evaluations_reused_across_extractors': sum(len({p['extractor'] for p in item['provenance']}) > 1 for item in assigned),
                'structurally_excluded': sum(not item['structural_validation']['structurally_valid'] for item in assigned),
                'inferences_made': sum(bool(item and item.get('inference_invoked')) for item in attempts),
                'inferences_completed': sum(bool(item and item.get('status') == 'completed') for item in attempts),
                'interpretable': sum(bool(item and item.get('validation', {}).get('valid_json')) for item in attempts),
                'schema_conforming': len(valid), 'accepted': counts['supported'], 'rejected': counts['unsupported'],
                'partial': counts['partially_supported'], 'indeterminate': counts['indeterminate'],
                'technical_errors': sum(bool(item and item.get('status') in {'technical_error','context_incident','started'}) for item in attempts),
                'truncations': sum(bool(item and item.get('status') == 'truncated') for item in attempts),
                'context_incidents': sum(bool(item and item.get('status') == 'context_incident') for item in attempts),
                'input_tokens': sum(item.get('input_tokens') or 0 for item in valid),
                'output_tokens': sum(item.get('output_tokens') or 0 for item in valid),
                'reasoning_tokens': sum(item.get('reasoning_tokens') or 0 for item in valid),
                'latency_mean_ms': round(sum(item.get('latency_ms') or 0 for item in valid)/len(valid),2) if valid else None,
                **{f'{dimension}_{state}':sum(item.get('judgment',{}).get(dimension)==state for item in valid)
                    for dimension in DIMENSIONS for state in DIMENSION_STATES},
                'acceptance_rate':round(counts['supported']/len(valid),4) if valid else None,
                'rejection_rate':round(counts['unsupported']/len(valid),4) if valid else None,
                'partial_rate':round(counts['partially_supported']/len(valid),4) if valid else None,
                'indeterminate_rate':round(counts['indeterminate']/len(valid),4) if valid else None}
            metrics.append(metric)

    agreements = []
    by_candidate = defaultdict(dict)
    for record in records:
        if record['attempt'] and record['attempt'].get('status') == 'completed':
            by_candidate[record['candidate']['candidate_id']][record['verifier']] = record['attempt']
    for field_id in sorted({item['field_id'] for item in manifest['cases']}):
        for left, right in itertools.combinations(EXTRACTORS, 2):
            shared = [(candidate_map[cid], judgments[left], judgments[right])
                for cid, judgments in by_candidate.items() if left in judgments and right in judgments
                and candidate_map[cid]['case']['field_id'] == field_id]
            if not shared: continue
            for dimension in (*DIMENSIONS, 'global_status', 'acceptance_binary'):
                a, b = [], []
                categories = DIMENSION_STATES if dimension in DIMENSIONS else (
                    ('supported','partially_supported','unsupported','indeterminate') if dimension == 'global_status'
                    else ('accepted','not_accepted'))
                for _, ja, jb in shared:
                    if dimension == 'acceptance_binary':
                        a.append('accepted' if ja.get('global_status') == 'supported' else 'not_accepted')
                        b.append('accepted' if jb.get('global_status') == 'supported' else 'not_accepted')
                    elif dimension == 'global_status':
                        a.append(ja.get('global_status')); b.append(jb.get('global_status'))
                    else:
                        a.append(ja.get('judgment', {}).get(dimension)); b.append(jb.get('judgment', {}).get(dimension))
                matrix = {f'{x}|{y}': sum(a1 == x and b1 == y for a1,b1 in zip(a,b))
                    for x in categories for y in categories}
                agreements.append({'field_id': field_id, 'verifier_a': left, 'verifier_b': right,
                    'dimension': dimension, 'n': len(a), 'agreement': round(sum(x == y for x,y in zip(a,b))/len(a), 4),
                    'cohen_kappa': _kappa(a,b,categories), 'discrepancy_matrix': json.dumps(matrix, sort_keys=True)})

    # Conserva afirmaciones aceptadas separadas; solo etiqueta relaciones deterministas.
    consolidation = []
    accepted = [item for item in paired if item['status'] == 'completed' and item['global_status'] == 'supported'
        and item['structural_valid']]
    for key in sorted({(x['sample_id'], x['verifier'], x['extractors']) for x in accepted}):
        group = [x for x in accepted if (x['sample_id'], x['verifier'], x['extractors']) == key]
        candidate_items = [candidate_map[item['candidate_id']] for item in group]
        comparisons = []
        for left, right in itertools.combinations(candidate_items, 2):
            comparisons.append({'left': left['candidate_id'], 'right': right['candidate_id'],
                'relation': compare_assertions(left['case']['field_id'],
                    {'value': left['value_original'], 'normalized_value': left['normalized_value']},
                    {'value': right['value_original'], 'normalized_value': right['normalized_value']})})
        consolidation.append({'sample_id': key[0], 'verifier': key[1], 'extractor_provenance': key[2],
            'candidate_ids': [item['candidate_id'] for item in candidate_items],
            'policy': 'Conservar cada afirmación aceptada; no seleccionar ni declarar contradicción semántica automáticamente.',
            'pairwise_relations': comparisons})

    adjudication = _adjudications()
    judged = [(item, adjudication.get(item['candidate_id'], {})) for item in manifest['candidates']]
    judged = [(item, value) for item,value in judged if value.get('global_correctness') in (True, False)]
    adjudication_metrics = []
    if judged:
        for verifier in EXTRACTORS:
            outcomes = [(item, human, _latest_attempt(verifier, item['candidate_id'])) for item,human in judged]
            outcomes = [(item,human,attempt) for item,human,attempt in outcomes if attempt and attempt.get('status') == 'completed']
            tp=sum(human['global_correctness'] is True and attempt.get('global_status') == 'supported' for _,human,attempt in outcomes)
            fp=sum(human['global_correctness'] is False and attempt.get('global_status') == 'supported' for _,human,attempt in outcomes)
            fn=sum(human['global_correctness'] is True and attempt.get('global_status') != 'supported' for _,human,attempt in outcomes)
            tn=sum(human['global_correctness'] is False and attempt.get('global_status') != 'supported' for _,human,attempt in outcomes)
            adjudication_metrics.append({'verifier': verifier, 'n_adjudicated_with_result': len(outcomes),
                'acceptance_definition': 'solo global_status=supported', 'tp':tp,'fp':fp,'fn':fn,'tn':tn,
                'sensitivity': tp/(tp+fn) if tp+fn else None, 'specificity':tn/(tn+fp) if tn+fp else None,
                'ppv':tp/(tp+fp) if tp+fp else None,
                'npv':tn/(tn+fn) if tn+fn else None,
                'coverage':len(outcomes)/len(judged) if judged else 0,
                'conclusive_coverage':sum(attempt.get('global_status') in {'supported','unsupported'}
                    for _,_,attempt in outcomes)/len(outcomes) if outcomes else None})
            for dimension in DIMENSIONS:
                dimension_pairs = [(human.get(dimension), attempt.get('judgment', {}).get(dimension))
                    for _, human, attempt in outcomes if human.get(dimension) in DIMENSION_STATES]
                matrix = {f'{a}|{b}': sum(x == a and y == b for x,y in dimension_pairs)
                    for a in DIMENSION_STATES for b in DIMENSION_STATES}
                adjudication_metrics.append({'verifier': verifier, 'metric': f'{dimension}_exact_agreement',
                    'n_adjudicated_with_result': len(dimension_pairs),
                    'accuracy': sum(a == b for a,b in dimension_pairs)/len(dimension_pairs) if dimension_pairs else None,
                    'confusion_matrix': json.dumps(matrix, sort_keys=True),
                    'coverage': len(dimension_pairs)/len(judged) if judged else 0})

    OUT.mkdir(parents=True, exist_ok=True)
    _write_csv(OUT / 'metrics.csv', metrics)
    _write_csv(OUT / 'paired_comparison.csv', paired)
    _write_csv(OUT / 'agreement.csv', agreements)
    write_json(OUT / 'consolidation' / 'candidate_relations.json', {
        'schema_version': 'exp-005-consolidation-v1', 'candidate_groups': consolidation})
    planned_total = sum(item['planned'] for item in manifest['planned_evaluations_by_pair'])
    actual_calls = sum(bool(item['attempt'] and item['attempt'].get('inference_invoked')) for item in records)
    excluded_total = sum(not item['structural_validation']['structurally_valid']
        for item in manifest['candidates'] if item['assignments'])
    source_summary = []
    for extractor in EXTRACTORS:
        items = [item for item in manifest['source_extractions'] if item['extractor'] == extractor]
        source_summary.append({'extractor': extractor, 'cases': len(items),
            'cases_with_candidates': sum(item.get('candidate_count', 0) > 0 for item in items),
            'cases_without_candidates': sum(item.get('candidate_count', 0) == 0 for item in items),
            'candidates': sum(item.get('candidate_count', 0) for item in items),
            'structurally_invalid_candidates': sum(not candidate_map[cid]['structural_validation']['structurally_valid']
                for item in items for cid in item['candidate_ids'])})
    lines = ['# EXP-005-LITE — Verificación semántica multidimensional', '',
        f"Candidatos fuente: {manifest['source_candidate_count']}; candidatos únicos tras deduplicación estricta: {len(manifest['candidates'])}.",
        f"Evaluaciones planificadas por procedencia: {planned_total}; unidades únicas candidato-verificador: {len(paired)}; "
        f"llamadas realizadas: {actual_calls}; exclusiones estructurales: {excluded_total}.", '',
        '| Extractor | Casos | Casos con candidatos | Casos vacíos | Candidatos | Estructuralmente inválidos |',
        '|---|---:|---:|---:|---:|---:|']
    for item in source_summary:
        lines.append('| {extractor} | {cases} | {cases_with_candidates} | {cases_without_candidates} | {candidates} | {structurally_invalid_candidates} |'.format(**item))
    lines += [
        'El modelo evaluó candidatos individuales usando solo las evidencias citadas; no se comprobó exhaustivamente toda la documentación. La concordancia entre verificadores no mide exactitud.', '',
        'La aceptación binaria se define como `supported` en las tres dimensiones. `partial`, `indeterminate`, errores y truncamientos permanecen separados. No se estiman métricas semánticas sin adjudicación disponible.', '',
        '| Verificador | Extractor | Campo | Planificados | Únicos | Excluidos | Conformes | Aceptados | Parciales | Indeterminados | Rechazados | Errores | Truncamientos | Latencia media ms |',
        '|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for item in metrics:
        lines.append('| {model} | {extractor} | {field_id} | {planned_evaluations} | {unique_inferences} | {structurally_excluded} | {schema_conforming} | {accepted} | {partial} | {indeterminate} | {rejected} | {technical_errors} | {truncations} | {latency_mean_ms} |'.format(**item))
    lines += ['', f"Candidatos con adjudicación global: {len(judged)}.",
        'Resultados exploratorios: la muestra es pequeña y los candidatos se agrupan por convocatoria-campo.',
        'Artefactos pareados y logs completos permiten inspeccionar cada unidad y combinación extractor-verificador.']
    if adjudication_metrics:
        lines += ['', '| Verificador | Métrica | N | Sensibilidad | Especificidad | VPP | VPN | Acuerdo exacto | Cobertura |', '|---|---|---:|---:|---:|---:|---:|---:|---:|']
        for item in adjudication_metrics:
            lines.append(f"| {item['verifier']} | {item.get('metric', 'global_correctness')} | "
                f"{item.get('n_adjudicated_with_result')} | {item.get('sensitivity')} | "
                f"{item.get('specificity')} | {item.get('ppv')} | {item.get('npv')} | "
                f"{item.get('accuracy')} | {item.get('coverage')} |")
    else:
        lines += ['', 'Sin adjudicación global disponible: no se calculan sensibilidad, especificidad, VPP ni VPN.']
    (OUT / 'REPORT.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    write_json(OUT / 'adjudication_metrics.json', {'acceptance_definition': 'global_status=supported',
        'metrics': adjudication_metrics, 'available': bool(judged)})
    print(f"Informe EXP-005 generado: {OUT / 'REPORT.md'}")


def _write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text('', encoding='utf-8'); return
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer=csv.DictWriter(stream, fieldnames=keys); writer.writeheader(); writer.writerows(rows)


def export_diagnostics():
    manifest = load_manifest()
    report()
    target = OUT / 'EXP-005-LITE-diagnostics.zip'
    required = ['manifest.json','metrics.csv','paired_comparison.csv','agreement.csv',
        'adjudication_queue.jsonl','adjudication_metrics.json','REPORT.md']
    paths = [OUT / item for item in required if (OUT / item).is_file()]
    paths.append(EXP4 / 'manifest.json')
    for folder in ('runs','consolidation'):
        base=OUT/folder
        if base.exists(): paths.extend(p for p in base.rglob('*') if p.is_file() and not p.name.endswith(('.tmp','.lock')))
    for item in manifest['cases']:
        bundle_path=ROOT/item['bundle_path']
        if sha256_file(bundle_path) != item['bundle_hash']:
            raise RuntimeError(f"Bundle cambió tras prepare: {item['sample_id']}")
        paths.append(bundle_path)
    for extraction in manifest['source_extractions']:
        rel=extraction.get('source_artifact')
        if rel:
            path=ROOT/rel
            if sha256_file(path) != extraction['source_artifact_sha256']:
                raise RuntimeError(f"Artefacto EXP-004 cambió tras prepare: {rel}")
            paths.append(path)
    with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(set(paths)):
            if path.is_relative_to(OUT): name=str(path.relative_to(OUT))
            elif path.is_relative_to(EXP4): name='exp-004-source/'+str(path.relative_to(EXP4))
            else: name='evidence-bundles/'+path.name
            archive.write(path,name)
    print(f"Diagnósticos EXP-005: {target} ({len(paths)} archivos)")


def main(argv=None):
    parser=argparse.ArgumentParser(description='EXP-005-LITE: verificación multidimensional de candidatos')
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('prepare')
    run_parser=sub.add_parser('run')
    run_parser.add_argument('--extractor',choices=EXTRACTORS)
    run_parser.add_argument('--verifier',choices=EXTRACTORS)
    run_parser.add_argument('--all',action='store_true')
    run_parser.add_argument('--retry-errors',action='store_true')
    run_parser.add_argument('--limit',type=int)
    sub.add_parser('report'); sub.add_parser('export-diagnostics')
    args=parser.parse_args(argv)
    if args.command=='prepare': return prepare()
    if args.command=='report': report(); return 0
    if args.command=='export-diagnostics': export_diagnostics(); return 0
    if args.limit is not None and args.limit < 1: parser.error('--limit debe ser > 0')
    if args.all:
        if args.extractor or args.verifier: parser.error('--all no admite --extractor/--verifier')
        return run(run_all=True,retry_errors=args.retry_errors,limit=args.limit)
    if not args.extractor or not args.verifier: parser.error('run requiere --extractor y --verifier, o --all')
    if args.extractor==args.verifier: parser.error('No se permite autoverificación en EXP-005.')
    return run(args.extractor,args.verifier,retry_errors=args.retry_errors,limit=args.limit)


if __name__=='__main__':
    raise SystemExit(main())
