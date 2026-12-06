#!/usr/bin/env python3
"""EXP-004-LITE: extrae candidatos y persiste todas las etapas de diagnóstico."""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
import fcntl
import hashlib
import json
import statistics
import sys
import time
import traceback
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'scripts'))

from public_grants.call_context import CallContext
from public_grants.candidate_extraction import (CANDIDATE_SCHEMA, CANDIDATE_SCHEMA_VERSION,
    build_candidate_prompt, to_verification_candidate, validate_candidate_response)
from public_grants.extraction import load_field_catalog
from public_grants.experimental_extraction import adapt_compact, validate_compact
from public_grants.llm import (CodexCLIProvider, GenerationRequest, GenerationResult,
    OllamaProvider, generation_preflight)
from public_grants.rag.evidence import EvidenceBundle
from public_grants.verification import SemanticVerifier
from public_grants.consolidation import compare_candidates
import exp_002_lite as exp2


OUT = ROOT / 'reports/exp-004-lite'
EXP1 = ROOT / 'reports/exp-001-lite'
EXP2 = ROOT / 'reports/exp-002-lite'
EXP3 = ROOT / 'reports/exp-003-lite'
MODELS = {'qwen': 'qwen3.5:9b', 'ministral': 'ministral-3:8b', 'luna': 'gpt-6-luna'}
LOCAL = {'context_window': 8192, 'max_tokens': 2048, 'temperature': 0, 'seed': 42, 'think': False}
def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
        default=str) + '\n', encoding='utf-8')
    temp.replace(path)


def _read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def load_manifest():
    path = OUT / 'manifest.json'
    if not path.is_file():
        raise RuntimeError('Ejecute prepare primero.')
    return _read_json(path)


def prepare():
    source_manifests = {name: _read_json(path / 'manifest.json')
        for name, path in (('EXP-002', EXP2), ('EXP-003', EXP3))}
    rows2, rows3 = source_manifests['EXP-002']['rows'], source_manifests['EXP-003']['rows']
    identity = lambda rows: [(row['sample_id'], row['call_id'], row['field_id']) for row in rows]
    if len(rows2) != 20 or identity(rows2) != identity(rows3):
        raise RuntimeError('EXP-002 y EXP-003 deben contener los mismos 20 pares y en el mismo orden.')
    rows = []
    for row2, row3 in zip(rows2, rows3):
        bundle_path = ROOT / row3['bundle_path']
        bundle = EvidenceBundle.load(bundle_path)
        fingerprint = bundle.data['identity']['content_fingerprint']
        if fingerprint != row3['bundle_fingerprint']:
            raise RuntimeError(f"Fingerprint de bundle EXP-003 alterado: {row3['sample_id']}")
        if bundle.data.get('retrieval', {}).get('retriever') != 'weighted-rrf-v1':
            raise RuntimeError(f"Bundle no contextualizado de EXP-003: {row3['sample_id']}")
        if not bundle.data.get('query', {}).get('call_context'):
            raise RuntimeError(f"Falta CallContext en bundle EXP-003: {row3['sample_id']}")
        row = dict(row2)
        row.update({'bundle_path': row3['bundle_path'], 'bundle_fingerprint': fingerprint,
            'call_context': row3.get('call_context') or bundle.data['query']['call_context']})
        rows.append(row)
    manifest = {'schema_version': 'exp-004-lite-manifest-v1', 'experiment_id': 'EXP-004-LITE',
        'sample_count': 20, 'planned_inferences': 60,
        'source_manifests': {name: {'path': str((path / 'manifest.json').relative_to(ROOT)),
            'sha256': hashlib.sha256((path / 'manifest.json').read_bytes()).hexdigest()}
            for name, path in (('EXP-002', EXP2), ('EXP-003', EXP3))},
        'sample_fingerprint': digest(identity(rows)), 'source_sample_fingerprint': source_manifests['EXP-002']['sample_fingerprint'],
        'candidate_contract': CANDIDATE_SCHEMA_VERSION,
        'normalization_version': 'candidate-normalization-v1',
        'verification': {'prepared': True, 'automatic_during_extraction': False},
        'candidate_schema': CANDIDATE_SCHEMA,
        'models': MODELS, 'generation_configuration': {'ollama': LOCAL,
            'codex-cli': {'reasoning_effort': 'medium'}},
        'retrieval': {'reused': True, 'source': 'EXP-003', 'new_searches': False,
            'bundle_fingerprints_verified': True}, 'rows': rows}
    OUT.mkdir(parents=True, exist_ok=True)
    write_json(OUT / 'manifest.json', manifest)
    recovered = recover_historical()
    print(f"EXP-004-LITE preparado: 20 pares, {len(MODELS)} modelos, "
          f"{recovered} respuestas Luna recuperadas por postprocesamiento.")


def _request(prompt, model, model_key):
    if model_key == 'luna':
        return GenerationRequest(model=model, messages=prompt['messages'],
            json_schema=prompt['json_schema'], parameters={'reasoning_effort': 'medium'},
            prompt_id=prompt['sha256'], timeout_seconds=600)
    return GenerationRequest(model=model, messages=prompt['messages'],
        json_schema=prompt['json_schema'],
        parameters={'temperature': 0, 'think': False}, prompt_id=prompt['sha256'],
        context_window=8192, seed=42, max_tokens=2048, timeout_seconds=300)


def _attempt_files(model, sample_id):
    folder = OUT / 'runs' / model / sample_id
    return sorted(folder.glob('attempt-*.json')) if folder.exists() else []


def _retryable(record):
    error = (record.get('provider_result') or {}).get('error') or record.get('incidence') or {}
    error_type = str(error.get('type') or '').lower()
    message = str(error.get('message') or '').lower()
    return error_type in {'gpu_not_confirmed', 'gpu_context_mismatch', 'gpu_check_failed',
        'gpu_postcheck_failed', 'gpu_context_postcheck_failed', 'timeout', 'ollama_connectivity',
        'codex_cli_failed', 'codex_response_missing', 'codex_connectivity', 'codex_quota',
        'connecterror', 'readtimeout', 'connecttimeout', 'connectionerror', 'codex_isolation_or_execution_error'} or any(
            item in message for item in ('quota', '429', 'rate limit', 'timed out', 'timeout',
                'connection refused', 'connection reset', 'temporary failure'))


def _generation_config(model_key):
    return {'provider': 'codex-cli' if model_key == 'luna' else 'ollama',
        'model': MODELS[model_key], **({'reasoning_effort': 'medium'} if model_key == 'luna' else LOCAL)}


def run_case(row, model_key, *, retry_errors=False):
    model = MODELS[model_key]
    folder = OUT / 'runs' / model_key / row['sample_id']
    folder.mkdir(parents=True, exist_ok=True)
    prior = [_read_json(path) for path in _attempt_files(model_key, row['sample_id'])]
    if any(item.get('raw_response') or item.get('transport_response') or
           item.get('restored_response') for item in prior):
        return 'response_preserved'
    if prior and (not retry_errors or not all(_retryable(item) for item in prior)):
        return 'error_preserved'
    if len(prior) >= 2:
        return 'retry_limit'
    attempt = len(prior) + 1
    bundle_path = ROOT / row['bundle_path']
    bundle = EvidenceBundle.load(bundle_path)
    if bundle.data['identity']['content_fingerprint'] != row['bundle_fingerprint']:
        raise RuntimeError(f"Fingerprint de bundle cambió: {row['sample_id']}")
    context = CallContext.from_mapping(row.get('call_context'))
    prompt = build_candidate_prompt(row['field_id'], bundle, call_context=context,
        call_title=row.get('call_title'))
    request = _request(prompt, model, model_key)
    preflight = generation_preflight(request)
    total_estimate = (preflight['message_tokens_estimated'] +
        preflight['schema_tokens_estimated_separately'] + preflight['safety_margin_tokens'] +
        preflight['generation_reserved_tokens'])
    preflight.update({'fits_without_schema': preflight['fits'],
        'context_estimated_with_schema': total_estimate,
        'schema_included_in_context_gate': True,
        'fits': model_key == 'luna' or total_estimate <= 8192})
    execution_fingerprint = digest({'experiment': 'EXP-004-LITE', 'sample_id': row['sample_id'],
        'field_id': row['field_id'], 'model': model, 'configuration': _generation_config(model_key),
        'bundle_fingerprint': row['bundle_fingerprint'], 'prompt_sha256': prompt['sha256'],
        'schema_sha256': digest(CANDIDATE_SCHEMA)})
    base = {'schema_version': 'exp-004-lite-attempt-v1', 'experiment_id': 'EXP-004-LITE',
        'sample_id': row['sample_id'], 'call_id': row['call_id'], 'field_id': row['field_id'],
        'model_key': model_key, 'model': model, 'provider': _generation_config(model_key)['provider'],
        'attempt': attempt, 'execution_fingerprint': execution_fingerprint,
        'configuration_fingerprint': digest(_generation_config(model_key)),
        'prompt_sha256': prompt['sha256'], 'bundle_path': row['bundle_path'],
        'bundle_fingerprint': row['bundle_fingerprint'], 'call_context': context.to_dict(),
        'field_definition': prompt['field_definition'], 'system_prompt': prompt['messages'][0]['content'],
        'user_prompt': prompt['messages'][1]['content'], 'messages': prompt['messages'],
        'prompt': prompt, 'original_schema': CANDIDATE_SCHEMA, 'transport_schema': None,
        'schema_sha256': digest(CANDIDATE_SCHEMA), 'preflight': preflight,
        'requested_configuration': _generation_config(model_key),
        'provider_identity': {}, 'inference_invoked': False, 'status': 'failed'}
    attempt_path = folder / f'attempt-{attempt:03d}.json'
    if not preflight['fits']:
        base.update(status='context_incident', incidence={'code': 'context_budget_exceeded',
            'context_estimated': total_estimate, 'context_window': 8192})
        write_json(attempt_path, base)
        return base['status']
    started = time.monotonic()
    provider = None
    result = None
    try:
        if model_key == 'luna':
            provider = CodexCLIProvider(model=model, reasoning_effort='medium')
            base['provider_identity'] = {'model': model, 'reasoning_effort': 'medium',
                'cli_version': provider._cli_version(), 'provider': 'codex-cli'}
            transport_schema, schema_adaptations = provider._transport_schema(CANDIDATE_SCHEMA)
        else:
            provider = OllamaProvider()
            identity = exp2._ensure_local_model_loaded(model, provider)
            base['provider_identity'] = identity
            transport_schema, schema_adaptations = CANDIDATE_SCHEMA, []
    except Exception as exc:
        transport_schema, schema_adaptations = CANDIDATE_SCHEMA, []
        error_type = 'gpu_not_confirmed' if model_key != 'luna' else 'codex_cli_failed'
        result = GenerationResult(response='', provider=base['provider'], requested_model=model,
            total_ms=(time.monotonic() - started) * 1000,
            error={'type': error_type, 'error_type': type(exc).__name__, 'message': str(exc)})
    base['transport_schema'] = transport_schema
    base['transport_schema_sha256'] = digest(transport_schema)
    base['schema_adaptations'] = schema_adaptations
    if result is None:
        try:
            base['inference_invoked'] = True
            result = provider.generate(request)
        except Exception as exc:
            result = GenerationResult(response='', provider=base['provider'], requested_model=model,
                total_ms=(time.monotonic() - started) * 1000,
                error={'type': 'provider_exception', 'error_type': type(exc).__name__, 'message': str(exc)})
    provider_result = asdict(result)
    raw = result.transport_response if model_key == 'luna' and result.transport_response is not None else result.response
    restored = result.response
    validation_error = None
    try:
        validation = validate_candidate_response(restored, row['field_id'], bundle) if restored else None
    except Exception as exc:
        validation = None
        validation_error = {'type': type(exc).__name__, 'message': str(exc)}
    generated = bool(raw or restored)
    if not generated and result.error:
        status = 'failed'
    elif result.error or not validation or not validation.get('valid_json') or not validation.get('schema_valid'):
        status = 'completed_with_issues' if generated else 'failed'
    else:
        status = 'completed'
    base.update({'status': status, 'raw_response': raw,
        'transport_response': result.transport_response,
        'restored_response': restored, 'provider_result': provider_result,
        'restoration_error': result.restoration_error,
        'candidate_validation': validation,
        'candidate_validation_error': validation_error,
        'wall_time_ms': (time.monotonic() - started) * 1000,
        'finish_reason': result.finish_reason,
        'input_tokens': result.input_tokens, 'output_tokens': result.output_tokens,
        'reasoning_tokens': result.reasoning_tokens, 'latency_ms': result.total_ms,
        'effective_model': result.effective_model,
        'effective_configuration': result.effective_parameters,
        'effective_context': ((result.effective_model or {}).get('gpu_execution') or {}).get('context_length'),
        'gpu_confirmed': ((result.effective_model or {}).get('gpu_execution') or {}).get('processor') == '100% GPU'
            if model_key != 'luna' and generated else None,
        'incidence': result.error})
    write_json(attempt_path, base)
    return status


def run_model(model_key, *, retry_errors=False, limit=None):
    if model_key not in MODELS:
        raise ValueError(f'Modelo desconocido: {model_key}')
    rows = load_manifest()['rows']
    pending = []
    for row in rows:
        attempts = [_read_json(path) for path in _attempt_files(model_key, row['sample_id'])]
        if not attempts or (retry_errors and all(_retryable(item) for item in attempts)
                            and len(attempts) < 2):
            pending.append(row)
    if limit is not None:
        pending = pending[:limit]
    errors = 0
    for index, row in enumerate(pending, 1):
        try:
            state = run_case(row, model_key, retry_errors=retry_errors)
        except KeyboardInterrupt:
            print('Ejecución interrumpida; los intentos guardados se reanudarán.', file=sys.stderr)
            return 130
        except Exception as exc:
            state = f'error: {type(exc).__name__}: {exc}'
            errors += 1
            error_dir = OUT / 'runs' / model_key / row['sample_id']
            error_dir.mkdir(parents=True, exist_ok=True)
            prior = _attempt_files(model_key, row['sample_id'])
            write_json(error_dir / f'attempt-{len(prior)+1:03d}.json', {
                'schema_version': 'exp-004-lite-attempt-v1', 'experiment_id': 'EXP-004-LITE',
                'sample_id': row['sample_id'], 'call_id': row['call_id'], 'field_id': row['field_id'],
                'model_key': model_key, 'model': MODELS[model_key], 'status': 'failed',
                'call_context': row.get('call_context'), 'bundle_path': row.get('bundle_path'),
                'bundle_fingerprint': row.get('bundle_fingerprint'),
                'requested_configuration': _generation_config(model_key),
                'error_traceback': traceback.format_exc(),
                'incidence': {'type': type(exc).__name__, 'message': str(exc)}})
        print(f"EXP-004-LITE | {model_key} | {index}/{len(pending)} | "
              f"{row['call_id']} | {row['field_id']} | {state}", flush=True)
    if not pending:
        print(f'EXP-004-LITE | {model_key}: sin casos pendientes.')
    return 2 if errors else 0


def run_model_locked(model_key, *, retry_errors=False, limit=None):
    OUT.mkdir(parents=True, exist_ok=True)
    lock_path = OUT / f'.exp004-{model_key}.lock'
    with lock_path.open('a+') as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f'Ya hay una ejecución EXP-004 activa para {model_key}.') from exc
        try:
            return run_model(model_key, retry_errors=retry_errors, limit=limit)
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _field_output(record, field_id):
    fields = (((record.get('domain_validation') or {}).get('parsed') or {}).get('fields') or [])
    field = next((item for item in fields if item.get('field') == field_id), {})
    return field.get('status'), field.get('value'), field.get('original_value')


def _result_files(directory, sample_id):
    folder = Path(directory) / sample_id
    files = sorted(folder.glob('attempt-*.json')) if folder.exists() else []
    return files[-1] if files else None


def _historical(row, model, experiment):
    sample_id, field_id = row['sample_id'], row['field_id']
    if experiment == 'EXP-001':
        baseline = row.get('baseline', {}).get(model)
        if not baseline and model == 'luna':
            extension = _read_json(EXP2 / 'manifest-luna-baseline-v1.json')
            baseline = next((item for item in extension['rows'] if item['sample_id'] == sample_id), {})
            baseline = baseline if baseline.get('status') == 'available' else None
        if not baseline:
            return {'status': 'baseline_pending', 'value': None, 'artifact': None}
        path = ROOT / baseline['path']
        if hashlib.sha256(path.read_bytes()).hexdigest() != baseline['sha256']:
            return {'status': 'baseline_fingerprint_mismatch', 'value': None, 'artifact': str(path)}
        record = _read_json(path)
        output = next((item for item in record.get('outputs', [])
            if field_id in item.get('fields', [])), {})
        parsed = (output.get('validation') or {}).get('parsed') or {}
        field = next((item for item in parsed.get('fields', []) if item.get('field') == field_id), {})
        return {'status': field.get('status', record.get('status')), 'value': field.get('value'),
            'original_value': field.get('original_value'), 'artifact': str(path)}
    source = EXP2 if experiment == 'EXP-002' else EXP3
    file = _result_files(source / 'runs' / 'v2' / model, sample_id)
    if experiment == 'EXP-003':
        recovered = OUT / 'recovered_historical' / 'exp-003' / 'luna' / sample_id / 'attempt-001.json'
        if model == 'luna' and recovered.is_file():
            record = _read_json(recovered)
            domain = record.get('domain_validation') or {}
            fields = ((domain.get('parsed') or {}).get('fields') or [])
            field = next((item for item in fields if item.get('field') == field_id), {})
            if field:
                return {'status': field.get('status'), 'value': field.get('value'),
                    'original_value': field.get('original_value'), 'artifact': str(recovered)}
    if not file and experiment == 'EXP-003':
        archive = EXP3 / 'runs/v2.zip'
        member = f'v2/{model}/{sample_id}/attempt-001.json'
        if archive.is_file():
            with zipfile.ZipFile(archive) as zf:
                try:
                    record = json.loads(zf.read(member))
                    status, value, original = _field_output(record, field_id)
                    return {'status': status or record.get('status'), 'value': value,
                        'original_value': original, 'artifact': f'{archive}::{member}'}
                except KeyError:
                    pass
        file = OUT / 'recovered_historical' / 'exp-003' / model / sample_id / 'attempt-001.json'
        if file.is_file():
            record = _read_json(file)
            status, value, original = _field_output(record, field_id)
            return {'status': status or record.get('status'), 'value': value,
                'original_value': original, 'artifact': str(file)}
    if not file:
        return {'status': 'pending', 'value': None, 'artifact': None}
    record = _read_json(file)
    status, value, original = _field_output(record, field_id)
    return {'status': status or record.get('status'), 'value': value,
        'original_value': original, 'artifact': str(file)}


def _metrics_rows(manifest):
    rows = []
    for model in MODELS:
        for field_id in sorted({item['field_id'] for item in manifest['rows']}):
            cases = [item for item in manifest['rows'] if item['field_id'] == field_id]
            records = []
            for row in cases:
                path = _result_files(OUT / 'runs' / model, row['sample_id'])
                records.append(_read_json(path) if path else {})
            candidate_lists = [((item.get('candidate_validation') or {}).get('candidates') or [])
                for item in records]
            candidates = [candidate for values in candidate_lists for candidate in values]
            output_count = len(cases)
            responses = [item for item in records if item.get('raw_response') or item.get('restored_response')]
            interpretable = [item for item in responses if (item.get('candidate_validation') or {}).get('valid_json')]
            schema_valid = [item for item in responses if (item.get('candidate_validation') or {}).get('schema_valid')]
            latencies = [item['latency_ms'] for item in responses if isinstance(item.get('latency_ms'), (int, float))]
            rows.append({'model': model, 'field_id': field_id, 'planned': output_count,
                'inference_attempts': sum(len(_attempt_files(model, row['sample_id'])) for row in cases),
                'provider_calls': sum(bool(item.get('inference_invoked')) for item in records),
                'responses': len(responses), 'interpretable_responses': len(interpretable),
                'schema_conforming_responses': len(schema_valid),
                'cases_with_candidate': sum(bool(value) for value in candidate_lists),
                'total_candidates': len(candidates),
                'cases_without_candidates': sum(
                    bool((item.get('candidate_validation') or {}).get('candidates_empty')) and
                    bool((item.get('candidate_validation') or {}).get('valid_json')) and
                    bool((item.get('candidate_validation') or {}).get('schema_valid')) for item in records),
                'candidates_with_valid_citations': sum(bool(item.get('citation_valid')) for item in candidates),
                'candidates_normalizable': sum(item.get('normalization', {}).get('normalization_status') == 'normalized'
                    for item in candidates),
                'candidates_not_normalizable': sum(item.get('normalization', {}).get('normalization_status')
                    in {'not_normalizable', 'normalization_error'} for item in candidates),
                'truncations': sum(item.get('finish_reason') in {'length', 'max_tokens'} for item in records),
                'context_incidents': sum(item.get('status') == 'context_incident' or
                    (item.get('incidence') or {}).get('code') in {'context_budget_exceeded',
                        'gpu_context_mismatch', 'gpu_context_postcheck_failed', 'context_insufficient'}
                    for item in records),
                'operational_errors': sum(item.get('status') == 'failed' or bool(item.get('incidence')) or
                    bool(item.get('candidate_validation_error')) for item in records),
                'input_tokens': sum(item.get('input_tokens') or 0 for item in records),
                'output_tokens': sum(item.get('output_tokens') or 0 for item in records),
                'reasoning_tokens': sum(item.get('reasoning_tokens') or 0 for item in records),
                'latency_mean_ms': statistics.mean(latencies) if latencies else None,
                'latency_median_ms': statistics.median(latencies) if latencies else None})
    return rows


def report():
    manifest = load_manifest()
    metrics = _metrics_rows(manifest)
    paired = []
    queue = []
    for model in MODELS:
        for row in manifest['rows']:
            path = _result_files(OUT / 'runs' / model, row['sample_id'])
            record = _read_json(path) if path else {}
            validation = record.get('candidate_validation') or {}
            candidates = validation.get('candidates') or []
            verification_paths = sorted((OUT / 'runs' / model / row['sample_id']).glob('verification-*.json'))
            verification_records = [_read_json(item) for item in verification_paths]
            historical = {name: _historical(row, model, name)
                for name in ('EXP-001', 'EXP-002', 'EXP-003')}
            item = {'sample_id': row['sample_id'], 'call_id': row['call_id'],
                'call_title': row.get('call_title'), 'field_id': row['field_id'], 'model': model,
                'astra_reference': row.get('reference'),
                'EXP-001': historical['EXP-001'], 'EXP-002': historical['EXP-002'],
                'EXP-003': historical['EXP-003'],
                'EXP-004': {'status': record.get('status'),
                    'valid_json': validation.get('valid_json'), 'schema_valid': validation.get('schema_valid'),
                    'candidate_count': len(candidates), 'candidates': candidates,
                    'finish_reason': record.get('finish_reason'),
                    'incidence': record.get('incidence'), 'input_tokens': record.get('input_tokens'),
                    'output_tokens': record.get('output_tokens'), 'latency_ms': record.get('latency_ms'),
                    'verifications': [{'verifier_model': item.get('verifier_model'),
                        'consolidation': item.get('consolidation')} for item in verification_records]},
                'bundle_fingerprint': row['bundle_fingerprint'],
                'artifact': str(path.relative_to(ROOT)) if path else None}
            paired.append({'sample_id': row['sample_id'], 'call_id': row['call_id'],
                'call_title': row.get('call_title'), 'field_id': row['field_id'], 'model': model,
                'astra_status': (row.get('reference') or {}).get('original_status'),
                'astra_value': (row.get('reference') or {}).get('original_value'),
                **{f'{name.lower().replace("-", "")}_status': historical[name].get('status')
                    for name in historical},
                **{f'{name.lower().replace("-", "")}_value': historical[name].get('value')
                    for name in historical},
                'candidate_count': len(candidates), 'candidates_json': json.dumps(candidates,
                    ensure_ascii=False, sort_keys=True),
                'verification_json': json.dumps([{'verifier_model': item.get('verifier_model'),
                    'consolidation': item.get('consolidation')} for item in verification_records],
                    ensure_ascii=False, sort_keys=True),
                'bundle_fingerprint': row['bundle_fingerprint'],
                'execution_status': record.get('status', 'pending'), 'artifact': item['artifact']})
            if candidates:
                for candidate in candidates:
                    queue.append({'sample_id': row['sample_id'], 'call_id': row['call_id'],
                        'field_id': row['field_id'], 'model': model,
                        'candidate_index': candidate.get('candidate_index'),
                        'value': candidate.get('value_text'), 'normalized_value':
                            candidate.get('normalization', {}).get('normalized_value'),
                        'evidence_ids': candidate.get('valid_evidence_ids', []),
                        'citation_valid': candidate.get('citation_valid'),
                        'reference': row.get('reference'), 'semantic_correctness': 'requires_adjudication',
                        'artifact': item['artifact']})
            else:
                queue.append({'sample_id': row['sample_id'], 'call_id': row['call_id'],
                    'field_id': row['field_id'], 'model': model, 'candidate_index': None,
                    'value': None, 'normalized_value': None, 'evidence_ids': [],
                    'citation_valid': None, 'reference': row.get('reference'),
                    'semantic_correctness': 'review_for_possible_missed_candidate',
                    'artifact': item['artifact']})
    OUT.mkdir(parents=True, exist_ok=True)
    for name, rows in (('metrics.csv', metrics), ('paired_comparison.csv', paired)):
        with (OUT / name).open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader(); writer.writerows(rows)
    (OUT / 'adjudication_queue.jsonl').write_text(''.join(
        json.dumps(item, ensure_ascii=False, sort_keys=True) + '\n' for item in queue), encoding='utf-8')
    lines = ['# EXP-004-LITE — Extracción de candidatos', '',
        'EXP-004 mide detección de candidatos; la conformidad del esquema no implica corrección semántica. '
        'Las 20 parejas y sus bundles contextualizados se reutilizan sin recuperación nueva. '
        'La etapa de verificación es independiente y no se ejecuta en `report`.', '',
        '| Modelo | Campo | Planificados | Intentos | Llamadas proveedor | Respuestas | Interpretables | Esquema válido | Casos con candidato | Candidatos | Sin candidatos | Citas válidas | Normalizables | No normalizables | Truncadas | Incidencias | Errores | Tokens in/out/reasoning | Latencia media ms |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for item in metrics:
        lines.append('| {model} | {field_id} | {planned} | {inference_attempts} | {provider_calls} | {responses} | {interpretable_responses} | {schema_conforming_responses} | {cases_with_candidate} | {total_candidates} | {cases_without_candidates} | {candidates_with_valid_citations} | {candidates_normalizable} | {candidates_not_normalizable} | {truncations} | {context_incidents} | {operational_errors} | {input_tokens}/{output_tokens}/{reasoning_tokens} | {latency_mean_ms} |'.format(**item))
    lines += ['', f'Pares/modelo: 20. Intentos planeados: 60. Candidatos en cola de adjudicación: {len(queue)}.',
        'La detección de candidatos y la exactitud semántica son métricas distintas; sensibilidad y precisión requieren adjudicación respecto a evidencia y referencia Astra.',
        'La validez del esquema no confirma citas, normalización, aplicabilidad ni corrección.',
        'Artefactos: manifest.json, metrics.csv, paired_comparison.csv, adjudication_queue.jsonl, runs/ y recovered_historical/.']
    (OUT / 'REPORT.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f"Informe EXP-004-LITE: {OUT / 'REPORT.md'}")


def verify(*, extractor, verifier, limit=None):
    manifest = load_manifest()
    rows = manifest['rows'][:limit] if limit else manifest['rows']
    model, provider_key = MODELS[verifier], verifier
    if verifier == 'luna':
        provider = CodexCLIProvider(model=model, reasoning_effort='medium')
        context_window, max_tokens = None, 384
    else:
        provider = OllamaProvider()
        exp2._ensure_local_model_loaded(model, provider)
        context_window, max_tokens = 8192, 384
    semantic = SemanticVerifier(provider, model=model, context_window=context_window,
        max_tokens=max_tokens, temperature=0, seed=42, applicability_profile='baseline-v2')
    for row in rows:
        attempts = _attempt_files(extractor, row['sample_id'])
        if not attempts:
            continue
        extraction = _read_json(attempts[-1])
        candidates = ((extraction.get('candidate_validation') or {}).get('candidates') or [])
        bundle = EvidenceBundle.load(ROOT / row['bundle_path'])
        output_path = OUT / 'runs' / extractor / row['sample_id'] / f'verification-{verifier}.json'
        prior_verification = _read_json(output_path) if output_path.exists() else {}
        outcomes = list(prior_verification.get('candidates') or [])
        finished_indexes = {item.get('candidate_index') for item in outcomes}
        for candidate in candidates:
            if candidate.get('candidate_index') in finished_indexes:
                continue
            adapted = to_verification_candidate(row['field_id'], candidate)
            if not candidate.get('valid_evidence_ids'):
                outcome = {'field': row['field_id'], 'verification': {
                    'verification_status': 'indeterminate'}, 'issues': [
                    {'code': 'candidate_has_no_valid_evidence'}], 'provider': None, 'raw_response': ''}
            else:
                try:
                    outcome = semantic.verify_candidate(adapted, bundle)
                except Exception as exc:
                    outcome = {'field': row['field_id'], 'verification': {
                        'verification_status': 'error'}, 'issues': [{'code': 'verification_exception',
                        'type': type(exc).__name__, 'message': str(exc)}], 'provider': None,
                        'raw_response': ''}
            verification = outcome.get('verification') or {}
            original_status = str(verification.get('verification_status', 'indeterminate'))
            mapped = {'partially_supported': 'partial'}.get(original_status, original_status)
            outcomes.append({'candidate_index': candidate.get('candidate_index'),
                'candidate': candidate, 'verification_input': adapted,
                'verification': {**verification, 'status_original': original_status, 'status': mapped},
                'prompt': outcome.get('prompt'), 'provider': outcome.get('provider'),
                'raw_response': outcome.get('raw_response'), 'preflight': outcome.get('preflight'),
                'issues': outcome.get('issues', [])})
            write_json(output_path, {'schema_version': 'exp-004-verification-v1',
                'experiment_id': 'EXP-004-LITE', 'sample_id': row['sample_id'],
                'call_id': row['call_id'], 'field_id': row['field_id'],
                'extractor_model': extraction.get('model'), 'verifier_model': model,
                'provider': provider_key, 'bundle_fingerprint': row['bundle_fingerprint'],
                'call_context': row['call_context'], 'source_extraction': str(attempts[-1].relative_to(ROOT)),
                'candidates': outcomes, 'consolidation': consolidate_candidates(
                    row['field_id'], candidates, outcomes)})
        consolidated = consolidate_candidates(row['field_id'], candidates, outcomes)
        write_json(output_path, {'schema_version': 'exp-004-verification-v1',
            'experiment_id': 'EXP-004-LITE', 'sample_id': row['sample_id'],
            'call_id': row['call_id'], 'field_id': row['field_id'],
            'extractor_model': extraction.get('model'), 'verifier_model': model,
            'provider': provider_key, 'bundle_fingerprint': row['bundle_fingerprint'],
            'call_context': row['call_context'], 'source_extraction': str(attempts[-1].relative_to(ROOT)),
            'candidates': outcomes, 'consolidation': consolidated})
        print(f"Verificación {extractor}/{verifier} | {row['sample_id']} | {len(outcomes)} candidatos")


def consolidate_candidates(field_id, candidates, outcomes):
    by_index = {item.get('candidate_index'): item for item in outcomes}
    consolidated = []
    for candidate in candidates:
        verified = by_index.get(candidate.get('candidate_index'), {})
        status = (verified.get('verification') or {}).get('status', 'indeterminate')
        if not candidate.get('structurally_valid'):
            final = ('unconfirmed_invalid_citations' if not candidate.get('citation_valid') else
                'unconfirmed_structural_invalid')
        elif status == 'supported':
            final = 'resolved' if candidate.get('normalization', {}).get('domain_valid') is True else 'supported_textual'
        elif status == 'partial':
            final = 'partially_resolved'
        elif status in {'unsupported', 'contradicted'}:
            final = status
        else:
            final = 'indeterminate'
        consolidated.append({'candidate_index': candidate.get('candidate_index'),
            'candidate': candidate, 'verification': verified.get('verification'),
            'final_status': final})
    confirmed = [item for item in consolidated if item['final_status'] in {'resolved', 'supported_textual'}]
    if not candidates:
        overall = 'no_candidates'
    elif not outcomes:
        overall = 'pending_verification'
    elif not confirmed:
        overall = ('partially_resolved' if any(item['final_status'] == 'partially_resolved'
            for item in consolidated) else 'unknown')
    elif len(confirmed) == 1:
        overall = confirmed[0]['final_status']
    else:
        comparable = []
        for left_index, left in enumerate(confirmed):
            left_candidate = {'value': left['candidate'].get('normalization', {}).get('normalized_value')
                or left['candidate'].get('value_text')}
            for right in confirmed[left_index + 1:]:
                right_candidate = {'value': right['candidate'].get('normalization', {}).get('normalized_value')
                    or right['candidate'].get('value_text')}
                comparable.append(compare_candidates(field_id, left_candidate, right_candidate))
        if comparable and all(value == 'equivalent' for value in comparable):
            overall = 'resolved' if all(item['final_status'] == 'resolved' for item in confirmed) else 'supported_textual'
        elif any(value in {'incompatible', 'different_scope'} for value in comparable):
            overall = 'conflicting'
        else:
            overall = 'ambiguous'
    return {'status': overall,
        'candidates': consolidated,
        'selection_policy': 'No seleccionar candidatos no citados; solo supported puede confirmarse. '
            'Valores distintos se mantienen como ambiguos o conflictivos.'}


def recover_historical():
    manifest_path = EXP3 / 'manifest.json'
    if not manifest_path.is_file():
        return 0
    manifest = _read_json(manifest_path)
    rows = {row['sample_id']: row for row in manifest.get('rows', [])}
    output_count = 0
    luna_root = EXP3 / 'runs/v2/luna'
    for path in sorted(luna_root.glob('*/attempt-*.json')):
        attempt = _read_json(path)
        if not attempt.get('schema_restoration_error') and not (attempt.get('provider_result') or {}).get('restoration_error'):
            continue
        transport = attempt.get('transport_response') or (attempt.get('provider_result') or {}).get('transport_response')
        adaptations = ((attempt.get('provider_result') or {}).get('effective_parameters') or {}).get('schema_adaptations') or []
        if not transport or not adaptations:
            continue
        sample_id = attempt.get('sample_id') or path.parent.name
        row = rows.get(sample_id)
        if not row:
            continue
        bundle = EvidenceBundle.load(ROOT / row['bundle_path'])
        result = {'schema_version': 'exp-004-historical-recovery-v1',
            'source_experiment': 'EXP-003-LITE', 'source_artifact': str(path.relative_to(ROOT)),
            'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'sample_id': sample_id, 'model': 'gpt-6-luna', 'field_id': row['field_id'],
            'original_attempt_preserved': True, 'transport_response': transport,
            'source_metadata': {'execution_fingerprint': attempt.get('execution_fingerprint'),
                'prompt_sha256': attempt.get('prompt_sha256'),
                'provider_identity': attempt.get('provider_identity'),
                'provider_metrics': {key: (attempt.get('provider_result') or {}).get(key)
                    for key in ('input_tokens', 'output_tokens', 'reasoning_tokens', 'total_ms', 'finish_reason')},
                'configuration_fingerprint': attempt.get('configuration_fingerprint')},
            'transport_schema': attempt.get('transport_schema') or
                (attempt.get('provider_result') or {}).get('effective_schema'),
            'original_schema': attempt.get('original_schema') or attempt.get('schema'),
            'schema_adaptations': adaptations}
        try:
            restored = CodexCLIProvider._restore_transport_response(transport, adaptations)
            validation = validate_compact(restored, row['field_id'], bundle)
            domain = adapter = None
            if validation.get('valid'):
                domain, adapter = adapt_compact(validation['parsed'], field_id=row['field_id'],
                    call_id=row['call_id'], bundle=bundle,
                    execution_metadata={'sample_id': sample_id, 'model': 'gpt-6-luna',
                        'recovered_from': 'EXP-003-LITE'})
            result.update({'recovered': True, 'restored_response': restored,
                'contract_validation': validation, 'domain_validation':
                    adapter.get('validation') if adapter else None,
                'domain_object': domain, 'recovery_error': None})
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            result.update({'recovered': False, 'restored_response': None,
                'contract_validation': None, 'domain_validation': None,
                'recovery_error': {'type': type(exc).__name__,
                    'node': getattr(exc, 'path', None), 'message': str(exc)}})
        target = OUT / 'recovered_historical' / 'exp-003' / 'luna' / sample_id / path.name
        write_json(target, result)
        output_count += int(result.get('recovered') is True)
    return output_count


def export_diagnostics():
    manifest = load_manifest()
    target = OUT / 'EXP-004-LITE-diagnostics.zip'
    allowed_files = ['manifest.json', 'metrics.csv', 'paired_comparison.csv',
        'adjudication_queue.jsonl', 'REPORT.md']
    paths = [OUT / item for item in allowed_files if (OUT / item).is_file()]
    for base in (OUT / 'runs', OUT / 'recovered_historical'):
        if base.exists():
            paths.extend(path for path in base.rglob('*') if path.is_file() and
                not path.name.endswith(('.lock', '.tmp')))
    for path in (OUT / 'recovered_historical').rglob('*.json'):
        recovered = _read_json(path)
        source = recovered.get('source_artifact')
        if source:
            source_path = ROOT / source
            if source_path.is_file() and source_path.is_relative_to(EXP3):
                paths.append(source_path)
    bundle_paths = {row['bundle_path'] for row in manifest['rows']}
    for relative in bundle_paths:
        path = ROOT / relative
        if not path.is_file():
            raise RuntimeError(f'No está disponible el bundle requerido: {relative}')
        paths.append(path)
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(set(paths)):
            if path.is_relative_to(OUT):
                name = str(path.relative_to(OUT))
            elif path.is_relative_to(EXP3):
                name = ('bundles/' + path.name if path.parent.name == 'bundles' else
                    'historical_sources/' + str(path.relative_to(EXP3)))
            else:
                continue
            archive.write(path, name)
    print(f"Diagnósticos exportados: {target} ({len(paths)} archivos)")


def main(argv=None):
    parser = argparse.ArgumentParser(description='EXP-004-LITE: extracción de candidatos V3')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('prepare')
    run = sub.add_parser('run'); run.add_argument('--model', choices=MODELS, required=True)
    run.add_argument('--limit', type=int); run.add_argument('--retry-errors', action='store_true')
    sub.add_parser('report')
    verify_cmd = sub.add_parser('verify'); verify_cmd.add_argument('--extractor', choices=MODELS, required=True)
    verify_cmd.add_argument('--verifier', choices=MODELS, required=True); verify_cmd.add_argument('--limit', type=int)
    sub.add_parser('export-diagnostics')
    args = parser.parse_args(argv)
    if args.command == 'prepare':
        prepare(); return 0
    if args.command == 'report':
        report(); return 0
    if args.command == 'verify':
        verify(extractor=args.extractor, verifier=args.verifier, limit=args.limit); return 0
    if args.command == 'export-diagnostics':
        export_diagnostics(); return 0
    if args.limit is not None and args.limit < 1:
        parser.error('--limit debe ser mayor que cero.')
    return run_model_locked(args.model, retry_errors=args.retry_errors, limit=args.limit)


if __name__ == '__main__':
    raise SystemExit(main())
