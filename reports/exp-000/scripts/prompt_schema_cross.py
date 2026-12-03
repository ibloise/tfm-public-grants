"""Comparación combinada de prompts/esquemas con bundle BDNS histórico fijo."""
import json
import sys
import time
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'src'))
from public_grants.extraction import ExtractionTask, ExtractionValidator, build_prompt, load_field_catalog, run_from_evidence
from public_grants.llm import GenerationRequest, OllamaProvider
from public_grants.rag.evidence import EvidenceBundle

BASE = 'http://127.0.0.1:11434'
MODEL = 'qwen3.5:9b'
DIGEST = '56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90'
ROOT_RUN = ROOT / 'reports/rag-006/runs/run-969e7e27b523440fb22fb53385ec6f80'


def main():
    tag = next((x for x in httpx.get(BASE + '/api/tags', timeout=10).json()['models']
        if x.get('name') == MODEL), None)
    if not tag or tag.get('digest') != DIGEST:
        raise SystemExit(f'Digest inesperado: {tag}')
    ps = httpx.get(BASE + '/api/ps', timeout=10).json()['models']
    loaded = next((x for x in ps if x.get('name') == MODEL), None)
    if not loaded or loaded.get('context_length') != 8192:
        probe = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'Devuelve {"ok":true}.'}],
            'format': {'type': 'object', 'properties': {'ok': {'type': 'boolean'}},
                'required': ['ok'], 'additionalProperties': False}, 'stream': False,
            'think': False, 'keep_alive': '10m', 'options': {'num_ctx': 8192,
                'num_predict': 48, 'temperature': 0, 'seed': 42}}
        start = time.monotonic()
        probe_response = httpx.post(BASE + '/api/chat', json=probe, timeout=300)
        probe_response.raise_for_status()
        ps = httpx.get(BASE + '/api/ps', timeout=10).json()['models']
        loaded = next((x for x in ps if x.get('name') == MODEL), None)
        probe_dir = ROOT / 'reports/exp-000/runs/prompt-schema-cross'
        probe_dir.mkdir(parents=True, exist_ok=True)
        (probe_dir / 'context-probe.json').write_text(json.dumps({'request': probe,
            'response': probe_response.json(), 'loaded_after': loaded,
            'wall_ms': (time.monotonic()-start)*1000}, ensure_ascii=False, indent=2)+'\n')
    if loaded.get('size_vram') != loaded.get('size'):
        raise SystemExit(f'GPU parcial: {loaded}')
    bundle = EvidenceBundle.load(ROOT_RUN / 'evidence-bundle-01.json')
    old_prompt = json.loads((ROOT_RUN / 'prompt-01.json').read_text())
    old_root = ROOT / 'reports/exp-000/runs/prompt-schema-cross/old'
    old_root.mkdir(parents=True, exist_ok=False)
    old_request = GenerationRequest(model=MODEL, messages=old_prompt['messages'],
        json_schema=old_prompt['json_schema'], parameters={'temperature': 0, 'think': False},
        prompt_id=old_prompt.get('sha256'), context_window=8192, seed=42,
        max_tokens=1024, timeout_seconds=300)
    old_result = OllamaProvider(BASE).generate(old_request)
    (old_root / 'prompt.json').write_text(json.dumps(old_prompt, ensure_ascii=False, indent=2)+'\n')
    (old_root / 'raw-response.json').write_text(json.dumps(old_result.__dict__, ensure_ascii=False, indent=2)+'\n')
    old_validation = ExtractionValidator().validate(old_result.response, ['total_budget'], bundle)
    (old_root / 'validation-current-contract.json').write_text(json.dumps(old_validation, ensure_ascii=False, indent=2)+'\n')
    current_task = ExtractionTask(source='bdns', call_id='945390', fields=['total_budget'],
        strategy='fieldwise', retriever='historical_fixed_bundle', model=MODEL, temperature=0,
        seed=42, max_tokens=1024, context_window=8192, provider_options={'think': False},
        evidence_mode='historical_fixed_bundle',
        shared_bundle_fingerprint=bundle.data['identity']['content_fingerprint'])
    current_run = run_from_evidence(current_task, [bundle], OllamaProvider(BASE),
        persist_dir=ROOT / 'reports/exp-000/runs/extractions')
    current_output = current_run['outputs'][0]
    summary = {'bundle_fingerprint': bundle.data['identity']['content_fingerprint'],
        'model_digest': DIGEST, 'controlled': {'context': 8192, 'max_tokens': 1024,
            'temperature': 0, 'seed': 42, 'think': False},
        'comparison_type': 'combined prompt-and-schema version change',
        'historical': {'prompt_id': old_prompt.get('sha256'),
            'finish_reason': old_result.finish_reason, 'input_tokens': old_result.input_tokens,
            'output_tokens': old_result.output_tokens, 'valid_current_contract': old_validation['valid'],
            'errors': old_validation['errors']},
        'current': {'run_id': current_run['run_id'],
            'prompt_id': current_output['prompt']['sha256'],
            'finish_reason': current_output['provider'].get('finish_reason'),
            'input_tokens': current_output['provider'].get('input_tokens'),
            'output_tokens': current_output['provider'].get('output_tokens'),
            'valid_current_contract': current_output['validation']['valid'],
            'errors': current_output['validation']['errors']}}
    path = ROOT / 'reports/exp-000/runs/prompt-schema-cross/summary.json'
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
