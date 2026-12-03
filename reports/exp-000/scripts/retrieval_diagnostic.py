"""Comparación de recuperadores sobre una captura BDNS ya materializada."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / 'reports/exp-000/runs/bdns-budget-retrieval'
OUT.mkdir(parents=True, exist_ok=True)
QUERY = ('presupuesto importe total subvención importe máximo ayuda por proyecto '
         'maximum grant amount total budget')
PROFILE = 'emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27'
TARGET = 'La cuantía máxima prevista para la presente convocatoria es de 1.817.944,00 euros'

for retriever in ('lexical', 'vector', 'hybrid'):
    command = [str(ROOT / '.venv/bin/public-grants'), 'rag', 'search', '--directory',
        str(ROOT / 'corpus'), '--query', QUERY, '--source', 'bdns', '--id', '945390',
        '--capture-id', '20261129T142156042109+0000', '--retriever', retriever,
        '--top-k', '50', '--all-provenance']
    if retriever != 'lexical':
        command.extend(['--profile', PROFILE, '--device', 'cuda'])
    result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
    if result.returncode:
        (OUT / f'{retriever}-error.json').write_text(json.dumps({
            'command': command, 'returncode': result.returncode,
            'stdout': result.stdout, 'stderr': result.stderr}, ensure_ascii=False, indent=2) + '\n')
        continue
    data = json.loads(result.stdout)
    rows = []
    for rank, hit in enumerate(data.get('hits', []), 1):
        rows.append({'rank': rank, 'chunk_id': hit.get('chunk_id'),
            'document_id': hit.get('document_id'), 'text': hit.get('text'),
            'target_match': TARGET in (hit.get('text') or ''),
            'score': hit.get('score'), 'locator': hit.get('locator'),
            'representation_sha256': hit.get('representation_sha256'),
            'occurrences': hit.get('occurrences')})
    (OUT / f'{retriever}.json').write_text(json.dumps({
        'query': QUERY, 'scope': data.get('scope'), 'retriever': data.get('retriever'),
        'configuration': data.get('configuration'), 'elapsed_ms': data.get('elapsed_ms'),
        'target_ranks': [row['rank'] for row in rows if row['target_match']],
        'hits': rows}, ensure_ascii=False, indent=2) + '\n')
    print(retriever, 'target ranks:', [row['rank'] for row in rows if row['target_match']])
