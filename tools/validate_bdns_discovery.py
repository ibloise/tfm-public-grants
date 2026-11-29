"""Consultas puntuales de descubrimiento; no descarga documentos ni corpus."""
import json
from pathlib import Path
from datetime import datetime, timezone
from public_grants import BDNSClient


def nodes(tree):
    if isinstance(tree, dict):
        yield tree
        yield from nodes(tree.get('children', []))
    elif isinstance(tree, list):
        for node in tree:
            yield from nodes(node)


def validate():
    records = []
    def observe(response):
        records.append({'url': str(response.request.url), 'status': response.status_code})
    with BDNSClient(follow_redirects=True, max_retries=0) as client:
        client._client.event_hooks['response'] = [observe]
        detail = client.get_call('406718')
        records[-1].update(keys=list(detail), codigoBDNS=detail.get('codigoBDNS'), id=detail.get('id'))
        for admin, name in [('C', 'CDTI'), ('A', 'SPRI')]:
            tree = client.get_organs(admin, vpd='GE')
            terms = ('DESARROLLO TECNOL',) if name == 'CDTI' else ('AGENCIA VASCA DE DESARROLLO EMPRESARIAL',)
            matches = [n for n in nodes(tree) if any(term in str(n.get('descripcion', '')).upper() for term in terms)]
            records[-1].update(response_type=type(tree).__name__, matches=[
                {'id': n.get('id'), 'descripcion': n.get('descripcion')} for n in matches])
            if len(matches) != 1:
                records.append({'provider': name, 'pending': 'No hay coincidencia única por sigla; requiere selección explícita'})
                continue
            organ_id = str(matches[0]['id'])
            # Solo dos páginas de un registro por organismo; sin recorrido exhaustivo.
            for page in range(2):
                result = client.search_calls(page=page, page_size=1, tipoAdministracion=admin,
                    organos=[organ_id], vpd='GE', order='numeroConvocatoria', direccion='asc')
                records[-1].update(keys=list(result), number=result.get('number'), last=result.get('last'),
                    totalElements=result.get('totalElements'), content=result.get('content'))
                if result.get('last') or not result.get('content'):
                    break
    return records


if __name__ == '__main__':
    # Si falla, no se presenta una simulación como validación real.
    records = validate()
    Path('docs/api/bdns/discovery-results.json').write_text(json.dumps(
        {'checked_at': datetime.now(timezone.utc).isoformat(), 'requests': records},
        ensure_ascii=False, indent=2) + '\n')
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
