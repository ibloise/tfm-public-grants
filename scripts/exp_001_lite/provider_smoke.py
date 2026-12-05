#!/usr/bin/env python3
"""Prueba funcional acotada de extractor y verificador por proveedor."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from public_grants.extraction import ExtractionTask, run_from_evidence, load_field_catalog, build_prompt
from public_grants.llm import CodexCLIProvider, OllamaProvider
from public_grants.rag.evidence import EvidenceBundle
from public_grants.verification import SemanticVerifier

MODELS = {'qwen': ('ollama', 'qwen3.5:9b'), 'ministral': ('ollama', 'ministral-3:8b'),
          'luna': ('codex-cli', 'gpt-6-luna')}


def load_dev_bundles(limit=2) -> list[EvidenceBundle]:
    paths = sorted((ROOT / 'reports/rag-007').glob('extraction-runs/*/evidence-bundle-01.json'))
    bundles, fingerprints, calls_seen = [], set(), set()
    for path in paths:
        try:
            bundle = EvidenceBundle.load(path)
            fingerprint = bundle.data['identity']['content_fingerprint']
            calls = tuple(tuple(call) for call in (bundle.data['query']['scope'].get('calls') or []))
            if bundle.data.get('evidence') and fingerprint not in fingerprints and calls not in calls_seen:
                bundles.append(bundle)
                fingerprints.add(fingerprint)
                calls_seen.add(calls)
                if len(bundles) == limit:
                    return bundles
        except (OSError, ValueError, KeyError):
            continue
    raise RuntimeError(f'Se encontraron {len(bundles)} casos distintos; se requieren {limit}')


def provider_for(name, model):
    return OllamaProvider() if name == 'ollama' else CodexCLIProvider(model=model, reasoning_effort='medium')


def warm_and_check_ollama(model: str) -> dict:
    response = httpx.post('http://127.0.0.1:11434/api/generate', json={
        'model': model, 'prompt': 'Responde solo: 1', 'stream': False, 'keep_alive': '15m',
        'options': {'num_ctx': 8192, 'num_predict': 1, 'temperature': 0, 'seed': 42, 'num_gpu': 99}}, timeout=240)
    response.raise_for_status()
    data = response.json()
    models = httpx.get('http://127.0.0.1:11434/api/ps', timeout=10).json().get('models', [])
    loaded = next((item for item in models if item.get('name') == model or item.get('model') == model), None)
    if not loaded:
        raise RuntimeError(f'{model} no aparece cargado en Ollama')
    size, vram = loaded.get('size'), loaded.get('size_vram')
    gpu = '100% GPU' if isinstance(size, int) and size > 0 and vram == size else 'partial/unknown GPU'
    if gpu != '100% GPU' or loaded.get('context_length') != 8192:
        raise RuntimeError(f'No se confirma GPU/contexto; estado={loaded}')
    return {'warmup_done': bool(data.get('done')), 'model_digest': loaded.get('digest'),
            'gpu': gpu, 'size_bytes': size, 'size_vram_bytes': vram,
            'effective_context': loaded.get('context_length'), 'runner': loaded.get('runner')}


def smoke_one(label: str, provider_name: str, model: str, bundle: EvidenceBundle,
              output_dir: Path, gpu_status=None, stages=('extraction', 'verification')) -> dict:
    provider = provider_for(provider_name, model)
    scope = bundle.data['query']['scope']
    calls = scope.get('calls') or []
    source, call_id = calls[0] if calls else (None, None)
    capture = (scope.get('capture_ids') or [None])[0]
    field = 'project_duration'
    result = extraction_output = None
    extraction_provider = {}
    if 'extraction' in stages:
        task = ExtractionTask(source=source, call_id=call_id, capture_id=capture,
            fields=[field], model=model, strategy='fieldwise', retriever='prebuilt',
            temperature=0, seed=42, max_tokens=1024, context_window=8192,
            provider_options={'think': False}, evidence_mode='prebuilt_snapshot',
            bundle_fingerprints=[bundle.data['identity']['content_fingerprint']],
            shared_bundle_fingerprint=bundle.data['identity']['content_fingerprint'])
        result = run_from_evidence(task, [bundle], provider,
            persist_dir=output_dir / 'provider-smoke-runs' / label / 'extraction')
        extraction_output = result['outputs'][0]
        extraction_provider = extraction_output.get('provider') or {}

    evidence_id = bundle.data['evidence'][0]['evidence_id']
    load_field_catalog()[field]
    fixture = {'field': field, 'status': 'extracted',
        'value': {'value': '12', 'unit': 'months', 'operator': None, 'minimum': None, 'maximum': None},
        'original_value': 'Smoke fixture; no reference assertion.', 'evidence_ids': [evidence_id],
        'justification': 'Fixture técnico para comprobar el contrato del verificador.',
        'warnings': [], 'alternatives': [], 'error': None,
        'scope': 'unknown', 'conditions': []}
    verifier = SemanticVerifier(provider, model=model, context_window=8192, temperature=0,
        seed=42, max_tokens=384, include_extractor_justification=False)
    verify = verifier.verify_candidate(fixture, bundle, task={'smoke_test': True})
    verification_dir = output_dir / 'provider-smoke-runs' / label / 'verification'
    verification_dir.mkdir(parents=True, exist_ok=True)
    verification_file = verification_dir / (
        f"{time.time_ns()}-{bundle.data['identity']['content_fingerprint']}.json")
    verification_temp = verification_file.with_suffix('.tmp')
    verification_temp.write_text(json.dumps({'schema_version': 'provider-smoke-verification-v1',
        'case_id': label, 'model': model, 'provider': provider_name,
        'bundle_fingerprint': bundle.data['identity']['content_fingerprint'],
        'result': verify}, ensure_ascii=False, sort_keys=True, indent=2), encoding='utf-8')
    os.replace(verification_temp, verification_file)
    smoke_path = output_dir / 'provider_smoke_tests.jsonl'
    smoke_path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    if smoke_path.exists():
        rows = [json.loads(line) for line in smoke_path.read_text(encoding='utf-8').splitlines() if line]
    verification_provider = verify.get('provider') or {}
    rows.append({'schema_version': 'provider-smoke-v2', 'model_key': label.split('-case-')[0],
        'case_id': label,
        'provider': provider_name, 'model': model, 'bundle_fingerprint': bundle.data['identity']['content_fingerprint'],
        'stages': list(stages),
        'extraction': ({'status': result['status'], 'provider_error': extraction_output['provider'].get('error'),
            'response_received': bool(extraction_output['provider'].get('response')),
            'schema_valid': extraction_output['validation'].get('parsed') is not None,
            'validation_valid': extraction_output['validation'].get('valid'),
            'validation_errors': [item.get('code') for item in extraction_output['validation'].get('errors', [])],
            'latency_ms': extraction_output['provider'].get('total_ms'),
            'input_tokens': extraction_output['provider'].get('input_tokens'),
            'cached_input_tokens': extraction_provider.get('cached_input_tokens'),
            'cache_write_input_tokens': extraction_provider.get('cache_write_input_tokens'),
            'output_tokens': extraction_output['provider'].get('output_tokens'),
            'reasoning_tokens': extraction_provider.get('reasoning_tokens'),
            'effective_model': extraction_provider.get('effective_model'),
            'effective_parameters': extraction_provider.get('effective_parameters')} if extraction_output else None),
        'verification': {'verification_status': str((verify.get('verification') or {}).get('verification_status')),
            'provider_error': (verify.get('provider') or {}).get('error'),
            'response_received': bool(verify.get('raw_response')),
            'latency_ms': (verify.get('provider') or {}).get('total_ms'),
            'input_tokens': (verify.get('provider') or {}).get('input_tokens'),
            'cached_input_tokens': verification_provider.get('cached_input_tokens'),
            'cache_write_input_tokens': verification_provider.get('cache_write_input_tokens'),
            'output_tokens': verification_provider.get('output_tokens'),
            'reasoning_tokens': verification_provider.get('reasoning_tokens'),
            'effective_model': verification_provider.get('effective_model'),
            'effective_parameters': verification_provider.get('effective_parameters')},
        'gpu': gpu_status})
    temp = smoke_path.with_suffix('.tmp')
    temp.write_text(''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n' for row in rows), encoding='utf-8')
    os.replace(temp, smoke_path)
    return rows[-1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--models', nargs='+', choices=MODELS, default=list(MODELS))
    parser.add_argument('--output', type=Path, default=ROOT / 'reports/exp-001-lite')
    parser.add_argument('--stage', choices=['both', 'extraction', 'verification'], default='both')
    args = parser.parse_args(argv)
    bundles = load_dev_bundles(limit=2 if 'luna' in args.models else 1)
    results = []
    for label in args.models:
        provider, model = MODELS[label]
        gpu = warm_and_check_ollama(model) if provider == 'ollama' else None
        cases = bundles if label == 'luna' else bundles[:1]
        for case_index, bundle in enumerate(cases, 1):
            case_label = f'{label}-case-{case_index}'
            stages = ('extraction', 'verification') if args.stage == 'both' else (args.stage,)
            results.append(smoke_one(case_label, provider, model, bundle, args.output, gpu, stages))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
