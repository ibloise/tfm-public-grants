"""Cuatro juicios diagnósticos acotados, incluyendo un contrafactual explícito."""
import json
import subprocess
import sys
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'src'))
from public_grants.llm import OllamaProvider
from public_grants.rag.evidence import EvidenceBundle
from public_grants.verification import (SemanticVerifier, candidate_fingerprint,
                                        run_semantic_verification)

BASE = 'http://127.0.0.1:11434'
MODEL = 'qwen3.5:9b'
DIGEST = '56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90'
RUNS = ROOT / 'reports/exp-000/runs'


def load_json(path):
    return json.loads(Path(path).read_text())


def ensure_gpu_4096():
    tag = next((x for x in httpx.get(BASE + '/api/tags', timeout=10).json()['models']
        if x.get('name') == MODEL), None)
    if not tag or tag.get('digest') != DIGEST:
        raise RuntimeError(f'Digest inesperado: {tag}')
    ps = httpx.get(BASE + '/api/ps', timeout=10).json().get('models', [])
    loaded = next((x for x in ps if x.get('name') == MODEL), None)
    if not loaded or loaded.get('context_length') != 4096 or loaded.get('size_vram') != loaded.get('size'):
        req = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'Devuelve {"ok":true}.'}],
            'format': {'type': 'object', 'properties': {'ok': {'type': 'boolean'}},
                'required': ['ok'], 'additionalProperties': False}, 'stream': False,
            'think': False, 'keep_alive': '10m', 'options': {'num_ctx': 4096,
                'num_predict': 48, 'temperature': 0, 'seed': 42}}
        response = httpx.post(BASE + '/api/chat', json=req, timeout=300)
        response.raise_for_status()
        ps = httpx.get(BASE + '/api/ps', timeout=10).json().get('models', [])
        loaded = next((x for x in ps if x.get('name') == MODEL), None)
        (RUNS / 'verification-context-probe.json').write_text(json.dumps({
            'request': req, 'response': response.json(), 'loaded_after': loaded}, indent=2) + '\n')
    if not loaded or loaded.get('digest') != DIGEST or loaded.get('context_length') != 4096 or loaded.get('size_vram') != loaded.get('size'):
        raise RuntimeError(f'No se confirma Qwen íntegro en GPU/contexto 4096: {loaded}')


def main():
    ensure_gpu_4096()
    historical = Path('reports/rag-006/runs/run-969e7e27b523440fb22fb53385ec6f80')
    old_bundle = EvidenceBundle.load(ROOT / historical / 'evidence-bundle-01.json')
    old_task = load_json(ROOT / historical / 'task.json')
    good = load_json(ROOT / historical / 'result-01.json')['fields'][0]
    good_fp = candidate_fingerprint(good, source_run_id=historical.name,
        output_index=1, bundle_fingerprint=old_bundle.data['identity']['content_fingerprint'],
        schema_version=old_task.get('schema_version', 'grant-extraction-v2'))
    cases = [{'diagnostic_case': 'bdns_supported_historical', 'candidate': good,
        'candidate_fingerprint': good_fp, 'bundle_fingerprint': old_bundle.data['identity']['content_fingerprint'],
        'source_output_index': 1, 'schema_version': old_task.get('schema_version', 'grant-extraction-v2'),
        'source_run_id': historical.name}]
    wrong = json.loads(json.dumps(good)); wrong['value']['amount'] = '1817000.00'
    wrong_fp = candidate_fingerprint(wrong, source_run_id='synthetic-counterfactual-bdns',
        output_index=1, bundle_fingerprint=old_bundle.data['identity']['content_fingerprint'],
        schema_version=old_task.get('schema_version', 'grant-extraction-v2'))
    cases.append({'diagnostic_case': 'bdns_wrong_amount_counterfactual', 'candidate': wrong,
        'candidate_fingerprint': wrong_fp, 'bundle_fingerprint': old_bundle.data['identity']['content_fingerprint'],
        'source_output_index': 1, 'schema_version': old_task.get('schema_version', 'grant-extraction-v2'),
        'source_run_id': 'synthetic-counterfactual-bdns'})
    financial = EvidenceBundle.load(ROOT / 'reports/rag-007/evidence-runs/sedia-financial.json')
    max_candidate = {'field': 'max_grant', 'status': 'extracted',
        'value': {'amount': '6000000', 'currency': 'EUR', 'operator': 'lte', 'scope': 'project'},
        'original_value': 'up to EUR 6 million per project', 'evidence_ids': ['E001']}
    max_fp = candidate_fingerprint(max_candidate, source_run_id='synthetic-counterfactual-sedia',
        output_index=1, bundle_fingerprint=financial.data['identity']['content_fingerprint'])
    cases.append({'diagnostic_case': 'sedia_wrong_max_grant_counterfactual', 'candidate': max_candidate,
        'candidate_fingerprint': max_fp, 'bundle_fingerprint': financial.data['identity']['content_fingerprint'],
        'source_output_index': 1, 'source_run_id': 'synthetic-counterfactual-sedia'})
    duration = EvidenceBundle.load(ROOT / 'reports/rag-007/evidence-runs/sedia-duration.json')
    uncertain = {'field': 'project_duration', 'status': 'insufficient_evidence',
        'value': None, 'evidence_ids': ['E001'], 'justification': ''}
    uncertain_fp = candidate_fingerprint(uncertain, source_run_id='synthetic-state-check',
        output_index=1, bundle_fingerprint=duration.data['identity']['content_fingerprint'])
    cases.append({'diagnostic_case': 'sedia_uncertainty_state', 'candidate': uncertain,
        'candidate_fingerprint': uncertain_fp, 'bundle_fingerprint': duration.data['identity']['content_fingerprint'],
        'source_output_index': 1, 'source_run_id': 'synthetic-state-check'})
    bundles = {bundle.data['identity']['content_fingerprint']: bundle
        for bundle in (old_bundle, financial, duration)}
    verifier = SemanticVerifier(OllamaProvider(BASE), model=MODEL, context_window=4096,
        temperature=0, seed=42, max_tokens=384, include_extractor_justification=False)
    result = run_semantic_verification(cases, bundles, verifier,
        output_directory=RUNS / 'verifications',
        source_run_id='EXP-000-E', extraction_fingerprint='counterfactual-diagnostic-v1')
    for row in result['results']:
        print(json.dumps({'case': row.get('diagnostic_case'), 'verification_type': row.get('verification_type'),
            'status': (row.get('verification') or {}).get('verification_status'),
            'provider_error': (row.get('provider') or {}).get('error'),
            'tokens_in': (row.get('provider') or {}).get('input_tokens'),
            'tokens_out': (row.get('provider') or {}).get('output_tokens'),
            'latency_ms': (row.get('provider') or {}).get('total_ms')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
