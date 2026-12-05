#!/usr/bin/env python3
"""CLI diagnóstica independiente para EXP-002-LITE; no altera EXP-001-LITE."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from public_grants.extraction import (ExtractionResponse, ExtractionTask, ExtractionValidator,
    build_prompt, load_field_catalog)
from public_grants.experimental_extraction import (ADAPTER_VERSION, CONTRACT_VERSION,
    PROMPT_VERSION, adapt_compact, build_compact_prompt, build_compact_schema, validate_compact)
from public_grants.llm import GenerationRequest, OllamaProvider, generation_preflight
from public_grants.rag.evidence import EvidenceBundle

OUT = ROOT / 'reports/exp-002-lite'
SOURCE = ROOT / 'reports/exp-001-lite'
SAMPLE = SOURCE / 'sample.jsonl'
MODELS = {'qwen': 'qwen3.5:9b', 'ministral': 'ministral-3:8b'}
FIELDS = tuple(load_field_catalog())
SEED = 20261206
CONTEXT = 8192
MAX_TOKENS = 2048


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line]


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def baseline_path(sample_id, model):
    paths = sorted((SOURCE / 'runs/extract' / sample_id).glob(f'rag-{model}-*.json'))
    eligible = []
    for path in paths:
        value = json.loads(path.read_text(encoding='utf-8'))
        if value.get('status') in {'completed', 'completed_with_issues', 'invalid_response'}:
            eligible.append(path)
    if len(eligible) > 1:
        raise RuntimeError(f'Baseline duplicado para {model}/{sample_id}: {eligible}')
    return eligible[0] if eligible else None


def prepare():
    rows = [row for row in read_jsonl(SAMPLE) if row.get('sample_role') == 'primary']
    selected = []
    rng = random.Random(SEED)
    for field in FIELDS:
        candidates = sorted((row for row in rows if row['field_id'] == field), key=lambda row: row['sample_id'])
        if len(candidates) < 2: raise RuntimeError(f'No hay dos candidatos de {field}')
        selected.extend(rng.sample(candidates, 2))
    with (SOURCE / 'reference_comparability.csv').open(encoding='utf-8', newline='') as stream:
        comparability = {item['annotation_id']: item for item in csv.DictReader(stream)}
    normalized = {item['annotation_id']: item for item in read_jsonl(SOURCE / 'normalized_reference.jsonl')}
    manifest_rows = []
    for row in selected:
        bundle_path = SOURCE / 'bundles' / f"{row['sample_id']}.json"
        bundle = EvidenceBundle.load(bundle_path)
        if not bundle.data.get('evidence'): raise RuntimeError(f"Bundle vacío: {row['sample_id']}")
        bases = {}
        for model in MODELS:
            path = baseline_path(row['sample_id'], model)
            if not path: raise RuntimeError(f"Falta baseline {model}/{row['sample_id']}")
            bases[model] = {'path': str(path.relative_to(ROOT)), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        manifest_rows.append({'sample_id': row['sample_id'], 'annotation_id': row['annotation_id'],
            'call_id': row['call_id'], 'call_title': row['title'], 'field_id': row['field_id'],
            'family': row['family'], 'bundle_path': str(bundle_path.relative_to(ROOT)),
            'bundle_fingerprint': bundle.data['identity']['content_fingerprint'], 'baseline': bases,
            'reference': {'original_status': row['original_status'],
                'original_value': row['original_value'], 'evidence_ids': row['evidence_ids'],
                'comparability': comparability.get(row['annotation_id'], {}).get('comparability'),
                'fit_for_comparison': comparability.get(row['annotation_id'], {}).get('fit_for_comparison') == 'True',
                'normalized_candidate_state': normalized.get(row['annotation_id'], {}).get('candidate_state')}})
    manifest = {'schema_version': 'exp-002-lite-manifest-v1', 'experiment_id': 'EXP-002-LITE',
        'seed': SEED, 'selection': '2 pares aleatorios por campo sobre los 200 pares RAG primarios; '
        'selección independiente de validez baseline y común entre modelos',
        'baseline': {'variant': 'V0', 'reused_only': True, 'max_tokens': 1024,
            'context_window': CONTEXT, 'prompt_version': 'grant-field-extraction-v3'},
        'variants': {'V1': {'contract': 'grant-field-extraction-v3', 'max_tokens': MAX_TOKENS},
            'V2': {'contract': CONTRACT_VERSION, 'adapter': ADAPTER_VERSION,
                   'prompt': 'grant-field-prompt-applicability-v1', 'max_tokens': MAX_TOKENS}},
        'models': MODELS, 'context_window': CONTEXT, 'temperature': 0, 'seed_model': 42,
        'thinking': False, 'rows': manifest_rows}
    contracts = {'V1': {'version': 'grant-field-extraction-v3',
            'sha256': digest(ExtractionResponse.model_json_schema())},
        'V2': {'version': CONTRACT_VERSION, 'sha256': digest({field: build_compact_schema(field)
            for field in FIELDS}), 'adapter_version': ADAPTER_VERSION}}
    configs = {}
    for variant, max_tokens in (('V0', 1024), ('V1', MAX_TOKENS), ('V2', MAX_TOKENS)):
        for model_key, model_name in MODELS.items():
            configs[f'{variant}/{model_key}'] = digest({'provider': 'ollama', 'model': model_name,
                'temperature': 0, 'seed': 42, 'think': False, 'context_window': CONTEXT,
                'max_tokens': max_tokens, 'evidence_mode': 'prebuilt_snapshot',
                'strategy': 'fieldwise'})
    manifest['contract_fingerprints'] = contracts
    manifest['configuration_fingerprints'] = configs
    manifest['variant_fingerprints'] = {'V0': digest({'variant': 'V0', 'contract': contracts['V1'],
            'prompt_version': 'grant-field-extraction-v3'}),
        'V1': digest({'variant': 'V1', 'contract': contracts['V1'],
            'prompt_version': 'grant-field-extraction-v3'}),
        'V2': digest({'variant': 'V2', 'contract': contracts['V2'],
            'prompt_version': PROMPT_VERSION})}
    manifest['sample_fingerprint'] = digest(manifest_rows)
    write_json(OUT / 'manifest.json', manifest)
    print(json.dumps({'experiment_id': 'EXP-002-LITE', 'selected': len(manifest_rows),
        'per_field': {field: sum(row['field_id'] == field for row in manifest_rows) for field in FIELDS},
        'sample_fingerprint': manifest['sample_fingerprint']}, indent=2))


def load_manifest():
    path = OUT / 'manifest.json'
    if not path.exists(): raise RuntimeError('Ejecute prepare primero.')
    return json.loads(path.read_text(encoding='utf-8'))


def _output_metrics(record):
    provider = record.get('provider') or {}
    validation = record.get('validation') or {}
    errors = validation.get('errors') or []
    parsed = validation.get('parsed') or {}
    fields = parsed.get('fields') or []
    field = fields[0] if fields else {}
    return {'response_generated': bool(provider.get('response')),
        'json_interpretable': bool(fields), 'schema_valid': validation.get('valid'),
        'domain_valid': validation.get('valid'), 'grounding_valid': not any(
            error.get('code') in {'invalid_citation', 'invalid_alternative_citation',
                                  'extracted_requires_value_original_and_evidence'} for error in errors),
        'truncated': provider.get('finish_reason') in {'length', 'max_tokens'} or
            any(error.get('code') == 'response_truncated' for error in errors),
        'citation_errors': sum('citation' in error.get('code', '') for error in errors),
        'state_errors': sum('status' in error.get('code', '') or 'state' in error.get('code', '') for error in errors),
        'representation_errors': sum(error.get('code') in {'invalid_field_value', 'invalid_alternative_value'} for error in errors),
        'alternatives': len(field.get('alternatives') or []), 'status': field.get('status'),
        'abstention': field.get('status') in {'not_found', 'not_stated', 'insufficient_evidence', 'not_applicable'},
        'positive_coverage': field.get('status') == 'extracted',
        'input_tokens': provider.get('input_tokens'), 'output_tokens': provider.get('output_tokens'),
        'latency_ms': provider.get('total_ms'), 'errors': errors}


def _baseline_metrics(row, model):
    path = ROOT / row['baseline'][model]['path']
    if hashlib.sha256(path.read_bytes()).hexdigest() != row['baseline'][model]['sha256']:
        raise RuntimeError(f'Fingerprint baseline alterado: {path}')
    result = json.loads(path.read_text(encoding='utf-8'))
    output = next((item for item in result.get('outputs', []) if row['field_id'] in item.get('fields', [])), {})
    metrics = _output_metrics(output)
    metrics.update({'sample_id': row['sample_id'], 'field_id': row['field_id'], 'call_id': row['call_id'],
        'model': model, 'variant': 'V0', 'baseline_path': row['baseline'][model]['path'],
        'baseline_fingerprint': row['baseline'][model]['sha256'],
        'original_schema_sha256': digest(output.get('prompt', {}).get('json_schema')),
        'astra_comparability': row['reference'].get('comparability'),
        'astra_fit_for_comparison': row['reference'].get('fit_for_comparison'),
        'astra_reference_status': row['reference'].get('original_status'),
        'astra_normalized_candidate_state': row['reference'].get('normalized_candidate_state')})
    return metrics


def _variant_prompt(row, bundle, variant):
    if variant == 'V1':
        return build_prompt([load_field_catalog()[row['field_id']]], bundle, strategy='fieldwise')
    return build_compact_prompt(row['field_id'], bundle, call_id=row['call_id'], call_title=row['call_title'])


def _validate_domain(raw, row, bundle, task, variant):
    if variant == 'V1':
        return None, None, ExtractionValidator().validate(raw, [row['field_id']], bundle, task=task)
    compact_validation = validate_compact(raw, row['field_id'], bundle)
    if not compact_validation.get('valid'):
        return compact_validation, None, None
    domain, adaptation = adapt_compact(compact_validation['parsed'], field_id=row['field_id'],
        call_id=row['call_id'], bundle=bundle, task=task,
        execution_metadata={'sample_id': row['sample_id'], 'model': task.model,
                            'strategy': task.strategy})
    return compact_validation, adaptation, adaptation['validation']


def run_case(row, model_key, variant, *, retry_errors=False):
    model = MODELS[model_key]
    target_dir = OUT / 'runs' / variant.lower() / model_key / row['sample_id']
    target_dir.mkdir(parents=True, exist_ok=True)
    fingerprint = digest({'experiment': 'EXP-002-LITE', 'sample': row['sample_id'],
        'model': model, 'variant': variant, 'bundle': row['bundle_fingerprint'],
        'max_tokens': MAX_TOKENS, 'context': CONTEXT, 'temperature': 0, 'seed': 42,
        'contract': 'original-v3' if variant == 'V1' else CONTRACT_VERSION,
        'adapter': None if variant == 'V1' else ADAPTER_VERSION})
    prior_files = sorted(target_dir.glob('attempt-*.json'))
    for path in prior_files:
        prior = json.loads(path.read_text(encoding='utf-8'))
        if prior.get('status') == 'completed' or (prior.get('provider_result') or {}).get('response'):
            return 'skipped'
    prior_records = [json.loads(path.read_text(encoding='utf-8')) for path in prior_files]
    retryable_preflight = all(record.get('status') == 'context_incident' or
        (record.get('provider_result') or {}).get('error', {}).get('type') in {
            'gpu_not_confirmed', 'gpu_context_mismatch', 'gpu_check_failed'} for record in prior_records)
    if prior_files and (not retry_errors or not retryable_preflight): return 'error_preserved'
    if len(prior_files) >= 2: return 'retry_limit'
    attempt = len(prior_files) + 1
    bundle = EvidenceBundle.load(ROOT / row['bundle_path'])
    prompt = _variant_prompt(row, bundle, variant)
    schema = prompt['json_schema']
    if not isinstance(schema, dict) or not schema:
        raise RuntimeError('La variante no generó un esquema JSON: no se permite generación libre.')
    task = ExtractionTask(source='sedia', call_id=row['call_id'], fields=[row['field_id']],
        model=model, strategy='fieldwise', retriever='prebuilt', temperature=0, seed=42,
        max_tokens=MAX_TOKENS, context_window=CONTEXT, provider_options={'think': False},
        evidence_mode='prebuilt_snapshot', bundle_fingerprints=[row['bundle_fingerprint']],
        shared_bundle_fingerprint=row['bundle_fingerprint'])
    request = GenerationRequest(model=model, messages=prompt['messages'], json_schema=schema,
        parameters={'temperature': 0, 'think': False}, prompt_id=prompt['sha256'],
        context_window=CONTEXT, seed=42, max_tokens=MAX_TOKENS, timeout_seconds=300)
    preflight = generation_preflight(request)
    prompt_plus_schema = (preflight['message_tokens_estimated'] +
        preflight['schema_tokens_estimated_separately'] + preflight['safety_margin_tokens'] + MAX_TOKENS)
    preflight.update({'fits_without_schema': preflight['fits'],
        'context_estimated_with_schema': prompt_plus_schema,
        'fits': preflight['context_requested'] is None or prompt_plus_schema <= CONTEXT,
        'schema_included_in_context_gate': True,
        'context_gate_components': ['messages', 'schema', 'safety_margin', 'generation_reserved_tokens']})
    base = {'schema_version': 'exp-002-lite-case-v1', 'experiment_id': 'EXP-002-LITE',
        'variant': variant, 'model_key': model_key, 'model': model,
        'sample_id': row['sample_id'], 'call_id': row['call_id'], 'field_id': row['field_id'],
        'bundle_fingerprint': row['bundle_fingerprint'], 'execution_fingerprint': fingerprint,
        'prompt_sha256': prompt['sha256'], 'prompt_version': prompt.get('version'),
        'prompt': prompt,
        'contract_version': 'grant-field-extraction-v3' if variant == 'V1' else CONTRACT_VERSION,
        'adapter_version': None if variant == 'V1' else ADAPTER_VERSION,
        'contract_fingerprint': (digest(ExtractionResponse.model_json_schema()) if variant == 'V1' else
            digest({field: build_compact_schema(field) for field in FIELDS})),
        'variant_fingerprint': digest({'variant': variant,
            'contract': 'grant-field-extraction-v3' if variant == 'V1' else CONTRACT_VERSION,
            'prompt_version': prompt.get('version')}),
        'configuration_fingerprint': digest({'provider': 'ollama', 'model': model,
            'temperature': 0, 'seed': 42, 'think': False, 'context_window': CONTEXT,
            'max_tokens': MAX_TOKENS, 'evidence_mode': 'prebuilt_snapshot', 'strategy': 'fieldwise'}),
        'schema_sha256': digest(schema), 'schema': schema, 'preflight': preflight,
        'status': 'context_incident' if not preflight['fits'] else 'failed'}
    if not preflight['fits']:
        base['incidence'] = {'code': 'context_budget_exceeded',
            'message': 'Entrada + margen de seguridad + salida exceden 8192; bundle no modificado.'}
        write_json(target_dir / f'attempt-{attempt:03d}.json', base)
        return base['status']
    started = time.monotonic()
    result = OllamaProvider().generate(request)
    provider_result = result.__dict__
    compact_validation = adaptation = domain_validation = None
    if not result.error:
        compact_validation, adaptation, domain_validation = _validate_domain(
            result.response, row, bundle, task, variant)
    status = 'failed' if result.error else ('completed' if (domain_validation or {}).get('valid') else 'completed_with_issues')
    base.update({'status': status, 'raw_response': result.response,
        'provider_result': provider_result,
        'effective_schema_sha256': digest(result.effective_schema) if result.effective_schema else None,
        'effective_schema_matches_requested': result.effective_schema == schema,
        'compact_schema_validation': compact_validation,
        'adaptation': adaptation, 'domain_validation': domain_validation,
        'wall_time_ms': (time.monotonic() - started) * 1000})
    if result.error: base['incidence'] = result.error
    write_json(target_dir / f'attempt-{attempt:03d}.json', base)
    return status


def status():
    manifest = load_manifest(); summary = {}
    for variant in ('v1', 'v2'):
        for model in MODELS:
            paths = list((OUT / 'runs' / variant / model).glob('*/attempt-*.json')) if (OUT / 'runs' / variant / model).exists() else []
            by_case = {}
            for path in paths:
                by_case.setdefault(path.parent.name, []).append(path)
            states = {}
            for attempts in by_case.values():
                latest = json.loads(sorted(attempts)[-1].read_text(encoding='utf-8'))
                state = latest.get('status', 'unknown')
                states[state] = states.get(state, 0) + 1
            summary[f'{variant}/{model}'] = {'cases': len(by_case), 'attempts': len(paths), 'states': states,
                'planned': len(manifest['rows'])}
    print(json.dumps({'experiment_id': 'EXP-002-LITE', 'sample_fingerprint': manifest['sample_fingerprint'],
        'baseline_reused': len(manifest['rows']) * len(MODELS), 'variants': summary}, indent=2))


def report():
    manifest = load_manifest()
    records = []
    for row in manifest['rows']:
        for model in MODELS:
            records.append(_baseline_metrics(row, model))
            for variant in ('v1', 'v2'):
                files = sorted((OUT / 'runs' / variant / model / row['sample_id']).glob('attempt-*.json'))
                if not files: continue
                item = json.loads(files[-1].read_text(encoding='utf-8'))
                provider = item.get('provider_result') or {}
                domain = item.get('domain_validation') or {}
                compact = item.get('compact_schema_validation') or {}
                domain_parsed = domain.get('parsed') or {}
                parsed = (compact.get('parsed') if variant == 'v2' else
                    (domain_parsed.get('fields') or [{}])[0]) or {}
                records.append({'sample_id': row['sample_id'], 'call_id': row['call_id'],
                    'field_id': row['field_id'], 'model': model, 'variant': variant.upper(),
                    'response_generated': bool(item.get('raw_response')),
                    'json_interpretable': bool(compact.get('parsed')) if variant == 'v2' else bool(domain.get('parsed')),
                    'schema_valid': compact.get('valid') if variant == 'v2' else domain.get('valid'),
                    'schema_conformance_scope': 'simplified_contract' if variant == 'v2' else 'domain_contract',
                    'domain_valid': domain.get('valid'),
                    'grounding_valid': domain.get('valid') and not (domain.get('errors') or []),
                    'truncated': provider.get('finish_reason') in {'length', 'max_tokens'},
                    'citation_errors': sum('citation' in error.get('code', '') for error in compact.get('errors', []) + domain.get('errors', [])),
                    'state_errors': sum('status' in error.get('code', '') or 'state' in error.get('code', '') for error in compact.get('errors', []) + domain.get('errors', [])),
                    'representation_errors': sum(error.get('code') in {'invalid_typed_value', 'invalid_field_value', 'invalid_alternative_value'} for error in compact.get('errors', []) + domain.get('errors', [])),
                    'state': parsed.get('status'), 'positive_coverage': parsed.get('status') == 'extracted',
                    'abstention': parsed.get('status') in {'not_found', 'not_stated', 'insufficient_evidence', 'not_applicable'},
                    'alternatives': len(parsed.get('alternatives') or []),
                    'input_tokens': provider.get('input_tokens'), 'output_tokens': provider.get('output_tokens'),
                    'latency_ms': provider.get('total_ms'), 'artifact': str(files[-1].relative_to(ROOT)),
                    'effective_schema_matches_requested': item.get('effective_schema_matches_requested'),
                    'provider_error': (provider.get('error') or {}).get('type'),
                    'incidence_code': (item.get('incidence') or {}).get('type') or
                        (item.get('incidence') or {}).get('code'),
                    'astra_comparability': row['reference'].get('comparability'),
                    'astra_fit_for_comparison': row['reference'].get('fit_for_comparison'),
                    'astra_reference_status': row['reference'].get('original_status'),
                    'astra_normalized_candidate_state': row['reference'].get('normalized_candidate_state')})
    fields = sorted({key for row in records for key in row})
    csv_path = OUT / 'metrics.csv'; csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields); writer.writeheader(); writer.writerows(records)
    pairs = {}
    for record in records:
        pairs.setdefault((record['sample_id'], record['model']), {})[record['variant']] = record
    pair_rows = []
    for key, variants in pairs.items():
        if not {'V0', 'V1', 'V2'} <= variants.keys(): continue
        v0, v1, v2 = variants['V0'], variants['V1'], variants['V2']
        pair_rows.append({'sample_id': key[0], 'model': key[1], 'field_id': v0['field_id'],
            'v0_truncated_completed_v1': bool(v0.get('truncated') and v1.get('response_generated') and not v1.get('truncated')),
            'v0_invalid_valid_v1': bool(not v0.get('domain_valid') and v1.get('domain_valid')),
            'v1_invalid_valid_v2': bool(not v1.get('domain_valid') and v2.get('domain_valid')),
            'v2_lost_information_review': '', 'v2_avoided_nonapplicable_review': '',
            'abstention_v0': v0.get('state') in {'not_found', 'not_stated', 'insufficient_evidence'},
            'abstention_v1': v1.get('state') in {'not_found', 'not_stated', 'insufficient_evidence'},
            'abstention_v2': v2.get('state') in {'not_found', 'not_stated', 'insufficient_evidence'}})
    pair_fields = sorted({key for row in pair_rows for key in row})
    with (OUT / 'paired_comparison.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=pair_fields); writer.writeheader(); writer.writerows(pair_rows)
    adjudication = []
    for record in records:
        if record['variant'] == 'V0' or record.get('response_generated'):
            adjudication.append({'sample_id': record['sample_id'], 'model': record['model'],
                'variant': record['variant'], 'field_id': record['field_id'],
                'artifact': record.get('artifact'), 'baseline_path': record.get('baseline_path'),
                'state': record.get('state'), 'valid': record.get('domain_valid')})
    (OUT / 'adjudication_queue.jsonl').write_text(''.join(json.dumps(item, ensure_ascii=False) + '\n'
        for item in adjudication), encoding='utf-8')
    report_lines = ['# EXP-002-LITE — Informe diagnóstico', '',
        'V0 reutiliza artefactos de EXP-001-LITE. V1 modifica solo el presupuesto de salida; '
        'V2 combina contrato simplificado e instrucciones de aplicabilidad. El diseño no separa '
        'completamente ambos efectos. Una mejora de conformidad contractual no prueba mejora semántica.', '',
        '| Modelo | Variante | Casos | JSON interpretable | Contrato/esquema válido | Dominio válido | Truncadas | Abstenciones |',
        '|---|---:|---:|---:|---:|---:|---:|---:|']
    for model in MODELS:
        for variant in ('V0', 'V1', 'V2'):
            subset = [item for item in records if item['model'] == model and item['variant'] == variant]
            count = len(subset)
            if not count: continue
            schema_valid = sum(bool(item.get('schema_valid', item.get('domain_valid'))) for item in subset)
            report_lines.append(f"| {model} | {variant} | {count} | "
                f"{sum(bool(item.get('json_interpretable')) for item in subset)} | {schema_valid} | "
                f"{sum(bool(item.get('domain_valid')) for item in subset)} | "
                f"{sum(bool(item.get('truncated')) for item in subset)} | "
                f"{sum(bool(item.get('abstention')) for item in subset)} |")
    report_lines += ['', f'Pares completos: {len(pair_rows)} de {len(manifest["rows"]) * len(MODELS)}.',
        f'Referencias Astra marcadas comparables: {sum(bool(row["reference"].get("fit_for_comparison")) for row in manifest["rows"])} de {len(manifest["rows"])} pares.',
        'Los estados Astra y los artefactos por caso quedan enlazados en manifest.json y metrics.csv. '
        'La revisión de aplicabilidad, pérdidas de información y adecuación semántica requiere adjudicación; '
        'paired_comparison.csv deja esos juicios sin completar automáticamente.', '',
        'Artefactos: metrics.csv, paired_comparison.csv, adjudication_queue.jsonl y runs/.']
    (OUT / 'REPORT.md').write_text('\n'.join(report_lines) + '\n', encoding='utf-8')
    print(f'Informe EXP-002-LITE: {OUT / "REPORT.md"}; métricas: {OUT / "metrics.csv"}')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Ejecución diagnóstica separada EXP-002-LITE')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('prepare'); sub.add_parser('status'); sub.add_parser('report')
    run = sub.add_parser('run'); run.add_argument('--variant', choices=['v1', 'v2'], required=True)
    run.add_argument('--model', choices=MODELS, required=True); run.add_argument('--limit', type=int)
    run.add_argument('--retry-errors', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'prepare': prepare(); return 0
    if args.command == 'status': status(); return 0
    if args.command == 'report': report(); return 0
    manifest = load_manifest(); rows = manifest['rows'][:args.limit] if args.limit else manifest['rows']
    model_name = MODELS[args.model]
    loaded = OllamaProvider()._loaded_model_status(model_name)
    if not loaded or loaded.get('processor') != '100% GPU' or loaded.get('context_length') != CONTEXT:
        raise RuntimeError(f'No se inicia la variante: se requiere GPU íntegra y contexto {CONTEXT}; estado={loaded!r}')
    print(f"GPU confirmada: {loaded.get('name')}; {loaded.get('processor')}; contexto={loaded.get('context_length')}")
    for index, row in enumerate(rows, 1):
        state = run_case(row, args.model, args.variant.upper(), retry_errors=args.retry_errors)
        print(f"EXP-002-LITE | {args.variant.upper()} | {args.model} | {index}/{len(rows)} | "
              f"{row['call_id']} | {row['field_id']} | {state}", flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
