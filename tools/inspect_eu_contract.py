"""Comprobación puntual EU: pocas peticiones, sin reintentos ni recorrido masivo.

Ejecutar explícitamente con acceso de red. Guarda una sola respuesta íntegra
como fixture y un resumen de evidencia; no forma parte de la biblioteca.
"""
import json
from pathlib import Path
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = 'https://api.tech.ec.europa.eu/search-api/prod/rest/search'


def main():
    evidence = []
    with httpx.Client(timeout=45) as client:
        cases = [
            ('topics', {'pageSize': 2, 'pageNumber': 1}, {}, [{'terms': {'DATASOURCE': ['SEDIA']}}]),
            ('page2_topics', {'pageSize': 2, 'pageNumber': 2}, {}, [{'terms': {'DATASOURCE': ['SEDIA']}}]),
            ('topic_en', {'pageSize': 2}, {'languages': (None, '["en"]', 'application/json')}, [{'terms': {'DATASOURCE': ['SEDIA']}}, {'term': {'identifier': 'ICT-26-2018-2020'}}]),
            ('fields', {'pageSize': 1}, {'displayFields': (None, '["identifier","title"]', 'application/json')}, [{'terms': {'DATASOURCE': ['SEDIA']}}]),
        ]
        for name, params, parts, filters in cases:
            query = {'bool': {'must': [{'terms': {'type': ['1']}}] + filters}}
            response = client.post(BASE, params={'apiKey': 'SEDIA', 'text': '"ICT-26-2018-2020"', **params},
                                   files={'query': ('query.json', json.dumps(query), 'application/json'), **parts})
            row = {'case': name, 'params': params, 'parts': list(parts), 'query': query, 'status': response.status_code}
            if response.is_success:
                body = response.json()
                row.update({key: body.get(key) for key in ('totalResults', 'pageNumber', 'pageSize', 'warnings')})
                row['results'] = [{key: item.get(key) for key in ('apiKey', 'reference', 'language', 'metadata')} for item in body.get('results', [])]
                if name == 'topic_en':
                    target = ROOT / 'tests/fixtures/eu/search.json'
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(body, ensure_ascii=False, indent=2))
                # Resumen sin repetir los metadatos grandes del fixture.
                row['results'] = [{**{k: v for k, v in item.items() if k != 'metadata'}, 'identity': {k: item['metadata'].get(k) for k in ('identifier', 'DATASOURCE', 'type', 'language', 'callIdentifier', 'status', 'frameworkProgramme', 'startDate', 'deadlineDate')}, 'metadata_fields': list(item['metadata'])} for item in row['results']]
            else:
                row['error'] = response.text[:300]
            evidence.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            time.sleep(1)
    target = ROOT / 'docs/api/eu/verification.json'
    previous = json.loads(target.read_text()) if target.exists() else []
    target.write_text(json.dumps(previous + evidence, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
