"""Calibración pequeña de truncamientos sobre bundles históricos fijos."""
import json
import subprocess
import time
from pathlib import Path
import sys

import httpx

from public_grants.extraction import ExtractionTask, run_from_evidence
from public_grants.llm import OllamaProvider
from public_grants.rag.evidence import EvidenceBundle

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'src'))
BASE = 'http://127.0.0.1:11434'
MODEL = 'qwen3.5:9b'
DIGEST = '56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90'
RUNS = ROOT / 'reports/exp-000/runs'


def gpu_memory():
    result = subprocess.run(['nvidia-smi', '--query-gpu=memory.used',
        '--format=csv,noheader,nounits'], text=True, capture_output=True, check=True)
    return int(result.stdout.strip().splitlines()[0])


def loaded():
    rows = httpx.get(BASE + '/api/ps', timeout=10).json().get('models', [])
    return next((row for row in rows if row.get('name') == MODEL or row.get('model') == MODEL), None)


def probe_context(context):
    tag = next((row for row in httpx.get(BASE + '/api/tags', timeout=10).json()['models']
        if row.get('name') == MODEL), None)
    if not tag or tag.get('digest') != DIGEST:
        raise RuntimeError(f'digest del tag no coincide: {tag}')
    before = loaded()
    if before and before.get('context_length') == context and before.get('size_vram') == before.get('size'):
        return None
    mem_before = gpu_memory()
    request = {'model': MODEL, 'messages': [{'role': 'user',
        'content': 'Devuelve únicamente el JSON {"ready":true}.'}], 'stream': False,
        'think': False, 'keep_alive': '10m', 'format': {'type': 'object',
            'properties': {'ready': {'type': 'boolean'}}, 'required': ['ready'],
            'additionalProperties': False}, 'options': {'num_ctx': context,
            'num_predict': 64, 'temperature': 0, 'seed': 42}}
    started = time.monotonic()
    response = httpx.post(BASE + '/api/chat', json=request, timeout=300)
    response.raise_for_status()
    data = response.json()
    after = loaded()
    record = {'purpose': 'context_gpu_probe', 'requested_context': context,
        'model_digest': tag['digest'], 'gpu_memory_before_mib': mem_before,
        'gpu_memory_after_mib': gpu_memory(), 'loaded_before': before,
        'loaded_after': after, 'response': data, 'wall_ms': (time.monotonic()-started)*1000}
    path = RUNS / f'context-{context}' / 'probe.json'
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    if not after or after.get('digest') != DIGEST or after.get('context_length') != context:
        raise RuntimeError(f'Contexto/digest posterior no coincide: {after}')
    if not isinstance(after.get('size_vram'), int) or after['size_vram'] != after.get('size'):
        raise RuntimeError(f'No se confirma descarga íntegra en GPU: {after}')
    return record


def main():
    tags = httpx.get(BASE + '/api/tags', timeout=10).json()['models']
    tag = next((row for row in tags if row.get('name') == MODEL), None)
    if not tag or tag.get('digest') != DIGEST:
        raise SystemExit(f'No se ejecuta: digest local inesperado: {tag}')
    cases = [
        ('max_grant', 'reports/rag-007/evidence-runs/sedia-financial.json',
         [(4096, 512), (4096, 1024), (8192, 1024), (8192, 2048)]),
        ('project_duration', 'reports/rag-007/evidence-runs/sedia-duration.json',
         [(4096, 512), (4096, 1024)]),
    ]
    provider = OllamaProvider(BASE)
    rows = []
    active_context = None
    for field, bundle_path, settings in cases:
        bundle = EvidenceBundle.load(ROOT / bundle_path)
        for context, max_tokens in settings:
            if active_context != context:
                probe_context(context)
                active_context = context
            task = ExtractionTask(source='sedia', call_id='HORIZON-CL6-2027-02-FARM2FORK-03',
                capture_id='5c910bfe-1749-432f-8326-4dea314930a2', fields=[field],
                strategy='fieldwise', retriever='prebuilt', model=MODEL, temperature=0,
                seed=42, max_tokens=max_tokens, context_window=context,
                provider_options={'think': False}, evidence_mode='historical_fixed_bundle',
                shared_bundle_fingerprint=bundle.data['identity']['content_fingerprint'])
            run = run_from_evidence(task, [bundle], provider,
                persist_dir=ROOT / 'reports/exp-000/runs/extractions')
            run_path = ROOT / 'reports/exp-000/runs/extractions' / run['run_id']
            config = {'experiment_block': 'EXP-000-B', 'case': f'SEDIA:{field}',
                'variable': {'context_window': context, 'max_tokens': max_tokens},
                'controlled': {'bundle_fingerprint': bundle.data['identity']['content_fingerprint'],
                    'model': MODEL, 'digest': DIGEST, 'temperature': 0, 'seed': 42,
                    'think': False, 'strategy': 'fieldwise', 'schema': task.schema_version,
                    'prompt': task.prompt_version}}
            (run_path / 'experiment-config.json').write_text(
                json.dumps(config, ensure_ascii=False, indent=2) + '\n')
            output = run['outputs'][0]
            result = {'case': config['case'], 'context': context, 'max_tokens': max_tokens,
                'run_id': run['run_id'], 'finish_reason': output['provider'].get('finish_reason'),
                'input_tokens': output['provider'].get('input_tokens'),
                'output_tokens': output['provider'].get('output_tokens'),
                'visible_characters': len(output['provider'].get('response', '')),
                'valid': output['validation'].get('valid'), 'errors': output['validation'].get('errors'),
                'field_statuses': [row.get('status') for row in (output['validation'].get('parsed') or {}).get('fields', [])],
                'total_ms': output['provider'].get('total_ms'), 'gpu': output['provider'].get('effective_model', {}).get('gpu_execution')}
            rows.append(result)
            print(json.dumps(result, ensure_ascii=False))
    (ROOT / 'reports/exp-000/runs/truncation-summary.json').write_text(
        json.dumps(rows, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
