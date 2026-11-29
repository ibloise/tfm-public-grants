"""Validación real puntual: una búsqueda y un PDF, sin persistencia de binarios.

Ejecutar con PYTHONPATH=src; registra únicamente evidencia de transporte.
"""
import json
from pathlib import Path
import zlib

from public_grants import EUClient

ROOT = Path(__file__).resolve().parents[1]


def main():
    evidence = {}
    with EUClient(max_retries=0, requests_per_second=1) as client:
        response = client.search_topic_by_identifier(
            'ICT-26-2018-2020', language='en', page=1, page_size=2,
            statuses=['31094503'], programmes=['31045243'],
            start_date={'gte': 1509321600000, 'lte': 1509494400000},
            deadline_date={'gte': 1523836800000, 'lte': 1524096000000})
        evidence['search'] = {key: response.get(key) for key in ('totalResults', 'pageNumber', 'pageSize', 'warnings')}
        evidence['search']['identifiers'] = [r['metadata'].get('identifier') for r in response['results']]
        topic = json.loads((ROOT / 'tests/fixtures/eu/search.json').read_text())['results'][0]
        ref, = [r for r in client.get_document_references(topic) if r['relation'] == 'topic']
        try:
            data = client.download_document(ref['url'], max_bytes=1024 * 1024,
                                            expected_size=ref['size'],
                                            expected_content_type=ref['format'],
                                            expected_crc32=ref['crc32'])
            evidence['download'] = {'url': ref['url'], 'size': len(data), 'crc32': zlib.crc32(data),
                                    'pdf_signature': data.startswith(b'%PDF-'), 'validated': True}
        except Exception as exc:
            evidence['download'] = {'url': ref['url'], 'validated': False, 'error': str(exc)}
    target = ROOT / 'docs/api/eu/client-verification.json'
    target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
    print(target.read_text())
    assert evidence['search']['totalResults'] == 1
    assert evidence['download']['validated']


if __name__ == '__main__':
    main()
