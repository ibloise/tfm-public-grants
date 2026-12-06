#!/usr/bin/env python3
"""CLI diagnóstica independiente para EXP-002-LITE; no altera EXP-001-LITE."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from contextlib import contextmanager
import fcntl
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
from public_grants.llm import (CodexCLIProvider, GenerationRequest, GenerationResult,
    OllamaProvider, generation_preflight)
from public_grants.rag.evidence import EvidenceBundle
from public_grants.experiment_results import resolve_experiment_result
from public_grants.call_context import CallContext, call_context_from_bundle

OUT = ROOT / 'reports/exp-002-lite'
EXPERIMENT_ID = 'EXP-002-LITE'
SOURCE = ROOT / 'reports/exp-001-lite'
SAMPLE = SOURCE / 'sample.jsonl'
MODELS = {'qwen': 'qwen3.5:9b', 'ministral': 'ministral-3:8b'}
ALL_MODELS = {**MODELS, 'luna': 'gpt-6-luna'}
FIELDS = tuple(load_field_catalog())
SEED = 20261206
CONTEXT = 8192
MAX_TOKENS = 2048
ABSTENTION_STATES = {'ambiguous', 'conflicting', 'insufficient_evidence', 'not_found',
    'not_stated', 'not_applicable'}


@contextmanager
def writer_lock():
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / f'.{EXPERIMENT_ID.lower()}-writer.lock').open('a+') as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f'Ya hay otro escritor de {EXPERIMENT_ID} activo.') from exc
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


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
    paths = list((SOURCE / 'runs/extract' / sample_id).glob(f'rag-{model}-*.json'))
    resolution=resolve_experiment_result(paths,context='rag',expected={'sample_id':sample_id})
    if resolution.status=='identity_conflict':
        raise RuntimeError(f'Baseline EXP-001 con conflicto de identidad para {model}/{sample_id}: {resolution.incident}')
    return Path(resolution.artifact) if resolution.status=='resolved' else None


def _luna_extension(manifest):
    rows=[]
    for row in manifest['rows']:
        try:path=baseline_path(row['sample_id'],'luna')
        except RuntimeError as exc:
            rows.append({'sample_id':row['sample_id'],'model':'luna','status':'identity_conflict',
                'incident':str(exc)});continue
        if path:
            rows.append({'sample_id':row['sample_id'],'model':'luna','status':'available',
                'path':str(path.relative_to(ROOT)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
        else:
            rows.append({'sample_id':row['sample_id'],'model':'luna','status':'baseline_pending'})
    return {'schema_version':'exp-002-lite-luna-baseline-extension-v1',
        'sample_fingerprint':manifest['sample_fingerprint'],
        'luna_configuration':{'provider':'codex-cli','model':ALL_MODELS['luna'],
            'reasoning_effort':'medium','context_window':None,'max_tokens':None,
            'contract_version':CONTRACT_VERSION,'prompt_version':PROMPT_VERSION,
            'codex_schema_adapter_version':CodexCLIProvider.ADAPTER_VERSION},'rows':rows}


def ensure_luna_extension(manifest):
    path=OUT/'manifest-luna-baseline-v1.json'
    metadata={'provider':'codex-cli','model':ALL_MODELS['luna'],'reasoning_effort':'medium',
        'context_window':None,'max_tokens':None,'contract_version':CONTRACT_VERSION,
        'prompt_version':PROMPT_VERSION,'codex_schema_adapter_version':CodexCLIProvider.ADAPTER_VERSION}
    if path.exists():
        current=json.loads(path.read_text(encoding='utf-8'))
        if current.get('sample_fingerprint')!=manifest.get('sample_fingerprint'):
            raise RuntimeError('La extensión Luna pertenece a otra muestra; no se reescribe.')
        existing={row['sample_id']:row for row in current.get('rows',[])};changed=False
        if current.get('luna_configuration')!=metadata:
            current['luna_configuration']=metadata;changed=True
        for sample_id,item in existing.items():
            if item.get('status')!='baseline_pending':continue
            try:resolved=baseline_path(sample_id,'luna')
            except RuntimeError as exc:
                item.update(status='identity_conflict',incident=str(exc));changed=True;continue
            if resolved:
                item.update(status='available',path=str(resolved.relative_to(ROOT)),
                    sha256=hashlib.sha256(resolved.read_bytes()).hexdigest());changed=True
        if changed:
            current['version']=int(current.get('version',1))+1
            write_json(path,current)
        return current
    extension=_luna_extension(manifest);extension['version']=1
    write_json(path,extension)
    return extension


def prepare():
    if (OUT/'manifest.json').exists():
        manifest=load_manifest()
        extension=ensure_luna_extension(manifest)
        print(json.dumps({'experiment_id':'EXP-002-LITE','preserved_manifest':True,
            'selected':len(manifest['rows']),'sample_fingerprint':manifest['sample_fingerprint'],
            'luna_baseline':dict(Counter(row['status'] for row in extension['rows']))},indent=2))
        return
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
    ensure_luna_extension(manifest)
    print(json.dumps({'experiment_id': 'EXP-002-LITE', 'selected': len(manifest_rows),
        'per_field': {field: sum(row['field_id'] == field for row in manifest_rows) for field in FIELDS},
        'sample_fingerprint': manifest['sample_fingerprint']}, indent=2))


def load_manifest():
    path = OUT / 'manifest.json'
    if not path.exists(): raise RuntimeError('Ejecute prepare primero.')
    return json.loads(path.read_text(encoding='utf-8'))


def _output_metrics(record):
    # Historical rows may store a provider name in `provider`, while the
    # inference payload lives in `provider_result`. V0 projections can also
    # place that payload directly in `provider`.
    provider_result = record.get('provider_result')
    provider_metadata = record.get('provider')
    provider = (provider_result if isinstance(provider_result, dict) else
        provider_metadata if isinstance(provider_metadata, dict) else {})
    validation = record.get('validation') or {}
    compact = record.get('compact_schema_validation') or {}
    domain = record.get('domain_validation') or validation
    all_errors = (validation.get('errors') or []) + (compact.get('errors') or []) + (domain.get('errors') or [])
    compact_parsed = compact.get('parsed') or {}
    parsed = validation.get('parsed') or {}
    domain_fields = (domain.get('parsed') or {}).get('fields') or []
    compact_field = compact_parsed if isinstance(compact_parsed, dict) else {}
    domain_field = next((field for field in domain_fields if field.get('field') == record.get('field_id')),
        domain_fields[0] if domain_fields else {})
    field = compact_field if record.get('variant') == 'V2' else domain_field
    state = field.get('status') or field.get('state')
    raw_response = record.get('raw_response') or provider.get('response') or ''
    transport_response = record.get('transport_response') or provider.get('transport_response')
    response_generated = bool(raw_response or transport_response)
    parsed_ok = bool(domain_fields or isinstance(compact_parsed, dict) and compact_parsed)
    state_set=ABSTENTION_STATES|{'extracted','error'}
    if state not in state_set:state='error' if response_generated else None
    repr_codes={'invalid_typed_value','invalid_field_value','invalid_alternative_value',
        'invalid_alternative_shape','invalid_alternative_scope','invalid_alternative_conditions'}
    consistency_codes={'status_value_mismatch','alternatives_incompatible_with_status',
        'uncertainty_main_value_forbidden','two_founded_alternatives_required',
        'positive_requires_value_quote_and_citations'}
    citation_codes={'invalid_citation','invalid_alternative_citation','quote_not_in_cited_evidence',
        'not_stated_requires_explicit_quote','literal_quote_required',
        'extracted_requires_value_original_and_evidence'}
    if not response_generated:
        parse_status = schema_status = representation_status = citation_status = domain_status = 'not_evaluable'
        consistency_status='not_evaluable'
    else:
        parse_status = 'valid' if parsed_ok else 'invalid'
        compact_layers=compact.get('layers') or {}
        schema_errors = compact.get('errors') if record.get('variant') == 'V2' else validation.get('errors')
        if record.get('variant')=='V2':schema_status=compact_layers.get('schema','invalid' if schema_errors else 'not_evaluable')
        else:schema_status='valid' if parsed_ok else 'invalid'
        representation_status='invalid' if any(e.get('code') in repr_codes for e in all_errors) else (
            'valid' if parsed_ok else 'not_evaluable')
        consistency_status='invalid' if any(e.get('code') in consistency_codes for e in all_errors) else (
            'valid' if parsed_ok else 'not_evaluable')
        citation_status='invalid' if any(e.get('code') in citation_codes for e in all_errors) else (
            'valid' if parsed_ok else 'not_evaluable')
        domain_status='valid' if domain.get('valid') is True else (
            'invalid' if domain.get('valid') is False else 'not_evaluable')
    return {'response_generated': response_generated, 'json_interpretable': parsed_ok,
        'parse_status':parse_status,'schema_conformance_status':schema_status,
        'representation_status':representation_status,'state_consistency_status':consistency_status,
        'citation_validity_status':citation_status,
        'domain_validity_status':domain_status,'grounding_status':'not_evaluable',
        'truncated': provider.get('finish_reason') in {'length', 'max_tokens'} or
            any(error.get('code') == 'response_truncated' for error in all_errors),
        'citation_errors':sum('citation' in error.get('code','') or 'quote' in error.get('code','') for error in all_errors),
        'state_errors':sum('status' in error.get('code','') or 'state' in error.get('code','') for error in all_errors),
        'representation_errors':sum(error.get('code') in repr_codes for error in all_errors),
        'alternatives':len(field.get('alternatives') or []) if isinstance(field.get('alternatives'),list) else None,
        'state':state,'abstention':state in ABSTENTION_STATES if parsed_ok and state in state_set else None,
        'positive_coverage':state=='extracted' if parsed_ok and state in state_set else None,
        'input_tokens':provider.get('input_tokens'),'output_tokens':provider.get('output_tokens'),
        'reasoning_tokens':provider.get('reasoning_tokens'),'latency_ms':provider.get('total_ms'),
        'errors':all_errors}


def _baseline_metrics(row, model):
    if row.get('baseline',{}).get(model,{}).get('status')=='baseline_pending':
        return {'sample_id':row['sample_id'],'field_id':row['field_id'],'call_id':row['call_id'],
            'model':model,'variant':'V0','execution_status':'baseline_pending','response_generated':False,
            'parse_status':'not_evaluable','schema_conformance_status':'not_evaluable',
            'representation_status':'not_evaluable','citation_validity_status':'not_evaluable',
            'domain_validity_status':'not_evaluable','grounding_status':'not_evaluable',
            'abstention':None,'positive_coverage':None,'baseline_path':None,
            'baseline_fingerprint':None,'astra_comparability':row['reference'].get('comparability'),
            'astra_fit_for_comparison':row['reference'].get('fit_for_comparison'),
            'astra_reference_status':row['reference'].get('original_status')}
    if row.get('baseline',{}).get(model,{}).get('status')=='identity_conflict':
        return {'sample_id':row['sample_id'],'field_id':row['field_id'],'call_id':row['call_id'],
            'model':model,'variant':'V0','execution_status':'identity_conflict','response_generated':False,
            'identity_incident':row['baseline'][model].get('incident'),
            'parse_status':'not_evaluable','schema_conformance_status':'not_evaluable',
            'representation_status':'not_evaluable','citation_validity_status':'not_evaluable',
            'domain_validity_status':'not_evaluable','grounding_status':'not_evaluable',
            'abstention':None,'positive_coverage':None,'baseline_path':None,'baseline_fingerprint':None}
    path = ROOT / row['baseline'][model]['path']
    if hashlib.sha256(path.read_bytes()).hexdigest() != row['baseline'][model]['sha256']:
        raise RuntimeError(f'Fingerprint baseline alterado: {path}')
    result = json.loads(path.read_text(encoding='utf-8'))
    resolution=resolve_experiment_result([path],context='rag',expected={'sample_id':row['sample_id'],'field_id':row['field_id']})
    if resolution.status!='resolved':
        raise RuntimeError(f'Baseline V0 no resoluble para {model}/{row["sample_id"]}: {resolution.status}')
    result=resolution.record
    output = next((item for item in result.get('outputs', []) if row['field_id'] in item.get('fields', [])), {})
    metrics = _output_metrics({**output,'variant':'V0','field_id':row['field_id'],
        'raw_response':(output.get('provider') or {}).get('response'),
        'provider_result':output.get('provider'),'validation':output.get('validation')})
    metrics.update({'sample_id': row['sample_id'], 'field_id': row['field_id'], 'call_id': row['call_id'],
        'model': model, 'variant': 'V0','execution_status':'completed' if metrics['response_generated'] else 'invalid_response',
        'baseline_path': row['baseline'][model]['path'],
        'baseline_fingerprint': row['baseline'][model]['sha256'],
        'original_schema_sha256': digest(output.get('prompt', {}).get('json_schema')),
        'astra_comparability': row['reference'].get('comparability'),
        'astra_fit_for_comparison': row['reference'].get('fit_for_comparison'),
        'astra_reference_status': row['reference'].get('original_status'),
        'astra_normalized_candidate_state': row['reference'].get('normalized_candidate_state')})
    return metrics


def _variant_prompt(row, bundle, variant):
    context=call_context_from_bundle(bundle)
    if context is None:
        calls=(bundle.data.get('query',{}).get('scope') or {}).get('calls') or []
        source=str(calls[0][0]) if calls else 'unknown'
        context=CallContext(source,str(row['call_id']),
            topic_id=str(row['call_id']) if source=='sedia' else None,title=row['call_title'])
    elif not context.title:
        context=CallContext(context.source,context.identifier,context.topic_id,
            context.parent_call_id,row['call_title'],context.programme,context.alternate_ids)
    if variant == 'V1':
        return build_prompt([load_field_catalog()[row['field_id']]], bundle,
            strategy='fieldwise',call_context=context.to_dict())
    return build_compact_prompt(row['field_id'], bundle, call_id=row['call_id'], call_title=row['call_title'])


def _validate_domain(raw, row, bundle, task, variant):
    if variant == 'V1':
        return None, None, ExtractionValidator().validate(raw, [row['field_id']], bundle, task=task)
    compact_validation = validate_compact(raw, row['field_id'], bundle)
    if not compact_validation.get('valid'):
        return compact_validation, None, None
    try:
        domain, adaptation = adapt_compact(compact_validation['parsed'], field_id=row['field_id'],
            call_id=row['call_id'], bundle=bundle, task=task,
            execution_metadata={'sample_id': row['sample_id'], 'model': task.model,
                                'strategy': task.strategy})
    except Exception as exc:
        domain={'valid':False,'errors':[{'code':'domain_adaptation_error',
            'error_type':type(exc).__name__,'message':str(exc)}]}
        adaptation={'version':ADAPTER_VERSION,'valid':False,'validation':domain,
            'error':{'type':type(exc).__name__,'message':str(exc)}}
    return compact_validation, adaptation, adaptation['validation']


def _ensure_local_model_loaded(model, provider=None):
    provider=provider or OllamaProvider()
    loaded=provider._loaded_model_status(model)
    if (not loaded or loaded.get('name') not in (None, model)
            or loaded.get('processor')!='100% GPU'
            or loaded.get('context_length')!=CONTEXT):
        scripts_dir=ROOT/'scripts/exp_001_lite'
        if str(scripts_dir) not in sys.path:sys.path.insert(0,str(scripts_dir))
        import run_lite as exp001
        exp001.warm_local_model(model)
        loaded=provider._loaded_model_status(model)
    if not loaded or loaded.get('processor')!='100% GPU' or loaded.get('context_length')!=CONTEXT:
        raise RuntimeError(f'Modelo local no confirmado íntegramente en GPU con contexto {CONTEXT}: {loaded!r}')
    identity=provider._model_identity(model)
    actual=loaded.get('digest') or identity.get('digest')
    if not actual or not identity.get('digest'):
        raise RuntimeError(f'Ollama no confirmó la identidad/digest del modelo {model}.')
    if loaded.get('digest') and identity.get('digest') and loaded['digest']!=identity['digest']:
        raise RuntimeError(f'El digest del modelo cargado no coincide con la identidad Ollama de {model}.')
    if loaded.get('name')!=model:
        raise RuntimeError(f'Identidad Ollama inesperada: solicitado {model}, cargado {loaded.get("name")}.')
    return {'provider':'ollama','model':model,'digest':actual,'processor':loaded.get('processor'),
        'context_length':loaded.get('context_length')}


def run_case(row, model_key, variant, *, retry_errors=False):
    if model_key not in ALL_MODELS:
        raise ValueError(f'Modelo desconocido: {model_key}')
    if model_key == 'luna' and variant.upper() == 'V1':
        raise ValueError('V1 no es aplicable a Luna; use --variant v2.')
    if variant.upper() not in {'V1','V2'}:
        raise ValueError('Solo V1 y V2 ejecutan nuevas inferencias.')
    model = ALL_MODELS[model_key]
    provider_name = 'codex-cli' if model_key == 'luna' else 'ollama'
    target_dir = OUT / 'runs' / variant.lower() / model_key / row['sample_id']
    target_dir.mkdir(parents=True, exist_ok=True)
    generation_config=({'reasoning_effort':'medium'} if provider_name=='codex-cli' else {
        'max_tokens':MAX_TOKENS,'context_window':CONTEXT,'temperature':0,'seed':42,'think':False})
    fingerprint = digest({'experiment': EXPERIMENT_ID, 'sample': row['sample_id'],
        'model': model,'provider':provider_name, 'variant': variant, 'bundle': row['bundle_fingerprint'],
        'sample_seed':SEED,'generation_config':generation_config,
        'contract': 'original-v3' if variant == 'V1' else CONTRACT_VERSION,
        'adapter': None if variant == 'V1' else ADAPTER_VERSION})
    prior_files = sorted(target_dir.glob('attempt-*.json'))
    for path in prior_files:
        prior = json.loads(path.read_text(encoding='utf-8'))
        if prior.get('status') in {'completed','completed_with_issues'} or any(
            (prior.get(key) or '').strip() for key in ('raw_response','transport_response')) or \
            (prior.get('provider_result') or {}).get('response') or (prior.get('provider_result') or {}).get('transport_response'):
            return 'skipped'
    prior_records = [json.loads(path.read_text(encoding='utf-8')) for path in prior_files]
    retryable_preflight = all(record.get('status') in {'context_incident','failed'} and (
        record.get('status') == 'context_incident' or
        (record.get('provider_result') or {}).get('error', {}).get('type') in {
            'gpu_not_confirmed', 'gpu_context_mismatch', 'gpu_check_failed', 'codex_cli_failed',
            'codex_response_missing','codex_timeout','codex_connectivity','codex_quota'} ) for record in prior_records)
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
        max_tokens=MAX_TOKENS if provider_name=='ollama' else 2048,
        context_window=CONTEXT if provider_name=='ollama' else None,
        provider_options=({'think':False} if provider_name=='ollama' else {'reasoning_effort':'medium'}),
        evidence_mode='prebuilt_snapshot', bundle_fingerprints=[row['bundle_fingerprint']],
        shared_bundle_fingerprint=row['bundle_fingerprint'])
    request = GenerationRequest(model=model, messages=prompt['messages'], json_schema=schema,
        parameters=({'reasoning_effort':'medium'} if provider_name=='codex-cli' else
            {'temperature':0,'think':False}), prompt_id=prompt['sha256'],
        context_window=CONTEXT if provider_name=='ollama' else None,
        seed=42 if provider_name=='ollama' else None,
        max_tokens=MAX_TOKENS if provider_name=='ollama' else None, timeout_seconds=600 if provider_name=='codex-cli' else 300)
    preflight = generation_preflight(request)
    reserved_tokens=MAX_TOKENS if provider_name=='ollama' else 0
    prompt_plus_schema = (preflight['message_tokens_estimated'] +
        preflight['schema_tokens_estimated_separately'] + preflight['safety_margin_tokens'] + reserved_tokens)
    preflight.update({'fits_without_schema': preflight['fits'],
        'context_estimated_with_schema': prompt_plus_schema,
        'fits': provider_name=='codex-cli' or preflight['context_requested'] is None or prompt_plus_schema <= CONTEXT,
        'schema_included_in_context_gate': True,
        'context_gate_components': (['messages','schema','safety_margin','generation_reserved_tokens']
            if provider_name=='ollama' else [])})
    if provider_name=='codex-cli':
        preflight.update({'context_gate_applicable':False,'reasoning_effort':'medium',
            'no_local_context_or_generation_budget_applied':True})
    base = {'schema_version': f'{EXPERIMENT_ID.lower()}-case-v1', 'experiment_id': EXPERIMENT_ID,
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
        'provider':provider_name,
        'configuration_fingerprint': digest({'provider':provider_name,'model':model,
            **generation_config,'evidence_mode':'prebuilt_snapshot','strategy':'fieldwise'}),
        'schema_sha256': digest(schema), 'schema': schema, 'preflight': preflight,
        'status': 'context_incident' if not preflight['fits'] else 'failed'}
    if not preflight['fits']:
        base['incidence'] = {'code': 'context_budget_exceeded',
            'message': 'Entrada + margen de seguridad + salida exceden 8192; bundle no modificado.'}
        write_json(target_dir / f'attempt-{attempt:03d}.json', base)
        return base['status']
    started = time.monotonic();identity={}
    try:
        if provider_name=='ollama':
            provider=OllamaProvider()
            identity=_ensure_local_model_loaded(model,provider)
        else:
            provider=CodexCLIProvider(model=model,reasoning_effort='medium')
            identity={'provider':'codex-cli','model':model,'reasoning_effort':'medium',
                'cli_version':provider._cli_version()}
        result = provider.generate(request)
    except Exception as exc:
        message=str(exc).lower()
        if provider_name=='ollama' and any(x in message for x in ('gpu','cuda','driver','nvidia')):
            error_type='gpu_check_failed'
        elif any(x in message for x in ('quota','429')):error_type='codex_quota'
        elif any(x in message for x in ('timeout','connect','network','routing')):error_type='codex_connectivity' if provider_name=='codex-cli' else 'ollama_connectivity'
        else:error_type='codex_cli_failed' if provider_name=='codex-cli' else 'ollama_provider_failed'
        result=GenerationResult(response='',provider=provider_name,requested_model=model,
            error={'type':error_type,'message':f'{type(exc).__name__}: {exc}'})
    provider_result = result.__dict__
    compact_validation = adaptation = domain_validation = None
    if not result.error:
        compact_validation, adaptation, domain_validation = _validate_domain(
            result.response, row, bundle, task, variant)
    generated_transport = bool(result.response or result.transport_response)
    status = ('completed_with_issues' if result.error and generated_transport else
        'failed' if result.error else ('completed' if (domain_validation or {}).get('valid') else 'completed_with_issues'))
    base.update({'status': status, 'raw_response': result.response,
        'transport_response':result.transport_response,
        'schema_restoration_error':result.restoration_error,
        'provider_result': provider_result,
        'provider_identity':identity,
        'original_schema':schema,'transport_schema':result.effective_schema,
        'codex_schema_adapter_version':(result.effective_parameters or {}).get('schema_adapter_version'),
        'effective_schema_sha256': digest(result.effective_schema) if result.effective_schema else None,
        'effective_schema_matches_requested': result.effective_schema == schema,
        'compact_schema_validation': compact_validation,
        'adaptation': adaptation, 'domain_validation': domain_validation,
        'wall_time_ms': (time.monotonic() - started) * 1000})
    if result.error: base['incidence'] = result.error
    write_json(target_dir / f'attempt-{attempt:03d}.json', base)
    return status


def rows_with_luna_baseline(manifest):
    extension_path=OUT/'manifest-luna-baseline-v1.json'
    extension=json.loads(extension_path.read_text(encoding='utf-8')) if extension_path.exists() else _luna_extension(manifest)
    if extension.get('sample_fingerprint')!=manifest.get('sample_fingerprint'):
        raise RuntimeError('La extensión Luna no coincide con la muestra congelada.')
    baseline={row['sample_id']:row for row in extension.get('rows',[])}
    result=[]
    for row in manifest['rows']:
        current=dict(row);current['baseline']=dict(row.get('baseline',{}))
        luna=baseline.get(row['sample_id'],{'status':'baseline_pending'})
        current['baseline']['luna']=luna
        result.append(current)
    return result


def _attempt_resolution(variant, model, sample_id):
    folder=OUT/'runs'/variant.lower()/model/sample_id
    paths=list(folder.glob('attempt-*.json')) if folder.exists() else []
    return resolve_experiment_result(paths,expected={'sample_id':sample_id,'model_key':model,
        'variant':variant.upper()})


def _result_record(row, model, variant):
    resolution=_attempt_resolution(variant,model,row['sample_id'])
    if resolution.status=='identity_conflict':
        return {'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
            'model':model,'variant':variant.upper(),'execution_status':'identity_conflict',
            'response_generated':False,'parse_status':'not_evaluable','schema_conformance_status':'not_evaluable',
            'representation_status':'not_evaluable','citation_validity_status':'not_evaluable',
            'domain_validity_status':'not_evaluable','grounding_status':'not_evaluable',
            'abstention':None,'positive_coverage':None,'identity_incident':resolution.incident,
            'candidate_artifacts':list(resolution.candidates)}
    if resolution.record is None:
        return {'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
            'model':model,'variant':variant.upper(),'execution_status':'pending',
            'response_generated':False,'parse_status':'not_evaluable','schema_conformance_status':'not_evaluable',
            'representation_status':'not_evaluable','citation_validity_status':'not_evaluable',
            'domain_validity_status':'not_evaluable','grounding_status':'not_evaluable',
            'abstention':None,'positive_coverage':None}
    item=resolution.record
    metrics=_output_metrics({**item,'variant':variant.upper(),'field_id':row['field_id']})
    provider_result=item.get('provider_result')
    provider_result=provider_result if isinstance(provider_result,dict) else {}
    provider_error=provider_result.get('error')
    provider_error=provider_error if isinstance(provider_error,dict) else {}
    status=('completed' if item.get('status')=='completed' else
        'completed_with_issues' if resolution.has_response else item.get('status','unknown'))
    metrics.update({'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
        'model':model,'variant':variant.upper(),'execution_status':status,
        'execution_fingerprint':item.get('execution_fingerprint'),
        'configuration_fingerprint':item.get('configuration_fingerprint'),
        'bundle_fingerprint':item.get('bundle_fingerprint'),
        'artifact':str(Path(resolution.artifact).relative_to(ROOT)) if resolution.artifact else None,
        'provider_error':provider_error.get('type'),
        'incidence_code':(item.get('incidence') or {}).get('code')})
    return metrics


def status():
    manifest=load_manifest();rows=rows_with_luna_baseline(manifest);summary={}
    for model in ALL_MODELS:
        if model=='luna':
            baseline_states=Counter()
            for row in rows:
                try:state='available' if baseline_path(row['sample_id'],'luna') else 'baseline_pending'
                except RuntimeError:state='identity_conflict'
                baseline_states[state]+=1
        else:baseline_states=Counter({'available':len(rows)})
        summary[f'v0/{model}']={'planned':len(rows),'cases':sum(v for k,v in baseline_states.items() if k=='available'),
            'attempts':0,'states':dict(baseline_states)}
        for variant in ('v1','v2'):
            if model=='luna' and variant=='v1':
                summary[f'{variant}/{model}']={'planned':0,'cases':0,'attempts':0,'states':{'not_applicable':len(rows)}}
                continue
            case_states=Counter();attempts=0
            for row in rows:
                folder=OUT/'runs'/variant/model/row['sample_id']
                paths=list(folder.glob('attempt-*.json')) if folder.exists() else [];attempts+=len(paths)
                resolution=resolve_experiment_result(paths,expected={'sample_id':row['sample_id'],
                    'model_key':model,'variant':variant.upper()})
                if resolution.status=='resolved':
                    state=resolution.record.get('status','unknown')
                elif resolution.status=='identity_conflict':state='identity_conflict'
                elif resolution.record:state=resolution.record.get('status','unknown')
                else:state='pending'
                case_states[state]+=1
            summary[f'{variant}/{model}']={'planned':len(rows),'cases':len(rows)-case_states['pending'],
                'attempts':attempts,'states':dict(case_states)}
    print(json.dumps({'experiment_id':'EXP-002-LITE','sample_fingerprint':manifest['sample_fingerprint'],
        'baseline_reused':len(rows)*len(ALL_MODELS),'variants':summary},indent=2))


def _pair_record(sample_id,model,field_id,left,right,left_record,right_record):
    if left_record.get('execution_status')=='baseline_pending' and left=='V0':
        status='baseline_pending'
    elif left_record.get('execution_status')=='pending' or right_record.get('execution_status')=='pending':
        status='pending'
    elif left_record.get('execution_status')=='identity_conflict' or right_record.get('execution_status')=='identity_conflict':
        status='identity_conflict'
    elif not left_record.get('response_generated') or not right_record.get('response_generated'):
        status='not_paired'
    else:status='paired'
    both=status=='paired'
    return {'sample_id':sample_id,'model':model,'field_id':field_id,'comparison':f'{left}_vs_{right}',
        'comparison_status':status,
        'left_truncated':left_record.get('truncated') if left_record.get('response_generated') else None,
        'right_truncated':right_record.get('truncated') if right_record.get('response_generated') else None,
        'truncation_changed':(left_record.get('truncated')!=right_record.get('truncated')) if both else None,
        'left_parse_status':left_record.get('parse_status'),'right_parse_status':right_record.get('parse_status'),
        'left_schema_status':left_record.get('schema_conformance_status'),
        'right_schema_status':right_record.get('schema_conformance_status'),
        'left_domain_status':left_record.get('domain_validity_status'),
        'right_domain_status':right_record.get('domain_validity_status'),
        'validity_changed':(left_record.get('domain_validity_status')!=right_record.get('domain_validity_status')) if both else None,
        'left_state':left_record.get('state'),'right_state':right_record.get('state'),
        'state_changed':(left_record.get('state')!=right_record.get('state')) if both and
            left_record.get('parse_status')=='valid' and right_record.get('parse_status')=='valid' else None,
        'left_abstention':left_record.get('abstention'),'right_abstention':right_record.get('abstention'),
        'abstention_changed':(left_record.get('abstention')!=right_record.get('abstention')) if both and
            left_record.get('abstention') is not None and right_record.get('abstention') is not None else None,
        'left_positive_coverage':left_record.get('positive_coverage'),
        'right_positive_coverage':right_record.get('positive_coverage'),
        'positive_coverage_changed':(left_record.get('positive_coverage')!=right_record.get('positive_coverage')) if both and
            left_record.get('positive_coverage') is not None and right_record.get('positive_coverage') is not None else None,
        'input_tokens_delta':(right_record.get('input_tokens')-left_record.get('input_tokens')) if both and
            isinstance(left_record.get('input_tokens'),int) and isinstance(right_record.get('input_tokens'),int) else None,
        'output_tokens_delta':(right_record.get('output_tokens')-left_record.get('output_tokens')) if both and
            isinstance(left_record.get('output_tokens'),int) and isinstance(right_record.get('output_tokens'),int) else None,
        'latency_ms_delta':(right_record.get('latency_ms')-left_record.get('latency_ms')) if both and
            isinstance(left_record.get('latency_ms'),(int,float)) and isinstance(right_record.get('latency_ms'),(int,float)) else None,
        'semantic_exactness':'adjudication_pending'}


def report():
    manifest=load_manifest();ensure_luna_extension(manifest);rows=rows_with_luna_baseline(manifest);records=[]
    for row in rows:
        for model in ALL_MODELS:
            if model=='luna':
                baseline=_baseline_metrics(row,model)
            else:baseline=_baseline_metrics(row,model)
            baseline['execution_status']=baseline.get('execution_status','completed')
            records.append(baseline)
            for variant in ('V1','V2'):
                if model=='luna' and variant=='V1':continue
                records.append(_result_record(row,model,variant))
    csv_path=OUT/'metrics.csv';csv_path.parent.mkdir(parents=True,exist_ok=True)
    fields=sorted({key for item in records for key in item})
    with csv_path.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(records)
    by_case={(item['sample_id'],item['model'],item['variant']):item for item in records}
    pair_rows=[]
    comparisons=(('V0','V1'),('V1','V2'),('V0','V2'))
    for row in rows:
        for model in ALL_MODELS:
            pairs=comparisons if model!='luna' else (('V0','V2'),)
            for left,right in pairs:
                left_record=by_case[(row['sample_id'],model,left)]
                right_record=by_case.get((row['sample_id'],model,right),{
                    'execution_status':'pending','response_generated':False,
                    'parse_status':'not_evaluable','schema_conformance_status':'not_evaluable',
                    'representation_status':'not_evaluable','citation_validity_status':'not_evaluable',
                    'domain_validity_status':'not_evaluable','grounding_status':'not_evaluable'})
                pair_rows.append(_pair_record(row['sample_id'],model,row['field_id'],left,right,left_record,right_record))
    pair_fields=sorted({key for item in pair_rows for key in item})
    with (OUT/'paired_comparison.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=pair_fields);writer.writeheader();writer.writerows(pair_rows)
    queue=[{'sample_id':r['sample_id'],'model':r['model'],'variant':r['variant'],'field_id':r['field_id'],
        'artifact':r.get('artifact'),'baseline_path':r.get('baseline_path'),'state':r.get('state'),
        'execution_status':r.get('execution_status'),'reference':{
            'comparability':r.get('astra_comparability'),'state':r.get('astra_reference_status')},
        'adjudication_required':'semantic exactness/applicability and information preservation are not determined automatically'}
        for r in records if r.get('response_generated')]
    (OUT/'adjudication_queue.jsonl').write_text(''.join(json.dumps(item,ensure_ascii=False)+'\n' for item in queue),encoding='utf-8')
    report_lines=['# EXP-002-LITE — Informe diagnóstico','',
        'V0 reutiliza EXP-001. V1 cambia el límite de generación local; V2 usa el contrato compacto y las instrucciones de aplicabilidad. Luna solo ejecuta V2 con Codex CLI, reasoning effort medium y sin límites de contexto/salida de Ollama. La adecuación semántica requiere adjudicación.','',
        '| Modelo | Variante | Planificados | Respuestas | Parse válido | Dominio válido | Truncadas | Abstenciones | Errores operativos/conflictos | Pendientes |','|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for model in ALL_MODELS:
        for variant in ('V0','V1','V2'):
            if model=='luna' and variant=='V1':continue
            subset=[r for r in records if r['model']==model and r['variant']==variant]
            report_lines.append(f"| {model} | {variant} | {len(subset)} | "
                f"{sum(r.get('response_generated') is True for r in subset)} | "
                f"{sum(r.get('parse_status')=='valid' for r in subset)} | "
                f"{sum(r.get('domain_validity_status')=='valid' for r in subset)} | "
                f"{sum(r.get('truncated') is True for r in subset)} | "
                f"{sum(r.get('abstention') is True for r in subset)} | "
                f"{sum(r.get('execution_status') in {'failed','error_recoverable','error_definitive','identity_conflict'} for r in subset)} | "
                f"{sum(r.get('execution_status') in {'pending','baseline_pending'} for r in subset)} |")
    report_lines+=['',f"Muestra congelada: {len(rows)} pares; fingerprint {manifest['sample_fingerprint']}.",
        f'Comparaciones pareadas registradas: {len(pair_rows)}. La exactitud frente a Astra y la fundamentación semántica permanecen pendientes de adjudicación.',
        'Artefactos: metrics.csv, paired_comparison.csv, adjudication_queue.jsonl, manifest.json y runs/.']
    (OUT/'REPORT.md').write_text('\n'.join(report_lines)+'\n',encoding='utf-8')
    print(f'Informe EXP-002-LITE: {OUT/"REPORT.md"}; métricas: {csv_path}; pares: {OUT/"paired_comparison.csv"}')


def _retryable_attempt(record):
    error=(record.get('provider_result') or {}).get('error') or {}
    error_type=str(error.get('type') or '').lower();message=str(error.get('message') or '').lower()
    if error_type in {'gpu_not_confirmed','gpu_context_mismatch','gpu_check_failed','codex_timeout',
        'codex_connectivity','codex_quota','timeout','connecterror','readtimeout','connecttimeout'}:return True
    return any(token in message for token in ('quota','429','rate limit','timed out','timeout',
        'connection refused','connection reset','network is unreachable','temporary failure'))


def _pending_run_rows(rows, model, variant, retry_errors):
    result=[]
    for row in rows:
        resolution=_attempt_resolution(variant,model,row['sample_id'])
        if resolution.status=='resolved' or resolution.status=='identity_conflict':continue
        if not resolution.record:
            result.append(row);continue
        if retry_errors and _retryable_attempt(resolution.record):result.append(row)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Ejecución diagnóstica separada EXP-002-LITE')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('prepare'); sub.add_parser('status'); sub.add_parser('report')
    run = sub.add_parser('run'); run.add_argument('--variant', choices=['v1', 'v2'], required=True)
    run.add_argument('--model', choices=ALL_MODELS, required=True); run.add_argument('--limit', type=int)
    run.add_argument('--retry-errors', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'prepare':
        with writer_lock():prepare()
        return 0
    if args.command == 'status': status(); return 0
    if args.command == 'report':
        with writer_lock():report()
        return 0
    if args.model=='luna' and args.variant=='v1':parser.error('Luna no ejecuta V1; utiliza --variant v2.')
    if args.limit is not None and args.limit<1:parser.error('--limit debe ser mayor que cero.')
    with writer_lock():
        manifest=load_manifest();rows=manifest['rows']
        pending=_pending_run_rows(rows,args.model,args.variant.upper(),args.retry_errors)
        if args.limit is not None:pending=pending[:args.limit]
        if args.model!='luna' and pending:
            identity=_ensure_local_model_loaded(ALL_MODELS[args.model])
            print(f"GPU confirmada: {identity['model']}; {identity['processor']}; contexto={identity['context_length']}; digest={identity['digest']}")
        if not pending:print(f'{EXPERIMENT_ID} | {args.variant.upper()} | {args.model}: no hay casos pendientes.')
        consecutive_errors=0; operational_errors=0; partial=False
        for index,row in enumerate(pending,1):
            try:
                state=run_case(row,args.model,args.variant.upper(),retry_errors=args.retry_errors)
            except KeyboardInterrupt:
                print('Ejecución interrumpida; los casos persistidos se reanudarán en la próxima invocación.',file=sys.stderr)
                return 130
            except Exception as exc:
                state='error_definitive';operational_errors+=1;consecutive_errors+=1
                print(f"Caso {row['sample_id']} suspendido: {type(exc).__name__}: {exc}",file=sys.stderr)
            print(f"{EXPERIMENT_ID} | {args.variant.upper()} | {args.model} | {index}/{len(pending)} | "
                  f"{row['call_id']} | {row['field_id']} | {state}",flush=True)
            if state in {'failed','context_incident','error_definitive','retry_limit'}:
                operational_errors+=state in {'failed','error_definitive'}
                consecutive_errors+=1
            else:
                consecutive_errors=0
            if consecutive_errors>=3:
                print('Bloque suspendido tras tres fallos consecutivos; conserva lo ya persistido.',file=sys.stderr)
                partial=True
                break
    return 2 if operational_errors or partial else 0


if __name__ == '__main__':
    raise SystemExit(main())
