"""Auditoría complementaria sin modificar las respuestas de verificación archivadas."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'src'))
from public_grants.verification import candidate_fingerprint

RUN = next((ROOT / 'reports/exp-000/runs/verifications').glob('verify-*'))
SOURCES = {
    'bdns_supported_historical': ('run-969e7e27b523440fb22fb53385ec6f80', 'grant-extraction-v1'),
    'bdns_wrong_amount_counterfactual': ('synthetic-counterfactual-bdns', 'grant-extraction-v1'),
    'sedia_wrong_max_grant_counterfactual': ('synthetic-counterfactual-sedia', 'grant-extraction-v2'),
    'sedia_uncertainty_state': ('synthetic-state-check', 'grant-extraction-v2'),
}
rows = []
for path in sorted(RUN.glob('field-*.json')):
    result = json.loads(path.read_text())
    diagnostic_case = result.get('diagnostic_case')
    source_id, schema_version = SOURCES[diagnostic_case]
    prompt_content = json.loads(result['prompt']['messages'][1]['content'])
    snapshot = prompt_content['candidate']
    bundle_fp = result['bundle_fingerprint']
    computed = candidate_fingerprint(snapshot, source_run_id=source_id,
        output_index=1, bundle_fingerprint=bundle_fp, schema_version=schema_version)
    rows.append({'artifact': str(path.relative_to(ROOT)), 'diagnostic_case': diagnostic_case,
        'stored_run_id': result.get('source_run_id'), 'correct_candidate_source_run_id': source_id,
        'source_output_index': 1, 'schema_version': schema_version,
        'bundle_fingerprint': bundle_fp,
        'stored_candidate_fingerprint': result.get('candidate_fingerprint'),
        'recomputed_from_archived_prompt_candidate': computed,
        'fingerprint_matches': computed == result.get('candidate_fingerprint'),
        'candidate_snapshot_recovered_from_effective_prompt': snapshot})
out = ROOT / 'reports/exp-000/runs/verification-linkage-audit.json'
out.write_text(json.dumps({'schema_version': 'exp-000-verification-linkage-audit-v1',
    'note': 'Overlay de trazabilidad. Los field-*.json originales se conservan intactos.',
    'records': rows}, ensure_ascii=False, indent=2) + '\n')
print(out)
