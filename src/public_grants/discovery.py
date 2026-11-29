"""Descubrimiento acotado y planes portables de selección."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import json
from pathlib import Path


@dataclass
class DiscoveryPlan:
    source: str
    parameters: dict
    selected: list[dict]
    generated_at: str
    limitations: list[str]
    truncated: bool = False

    def to_dict(self):
        return asdict(self)

    def save(self, path):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class DiscoveryService:
    """Coordina selección controlada; no accede al almacén ni descarga archivos."""

    def __init__(self, clients):
        self.clients = clients

    def discover(self, source, *, latest=None, identifiers=None, max_calls=100, vpd=None):
        if (latest is None) == (identifiers is None):
            raise ValueError('Indica exactamente una modalidad: latest o identifiers')
        if type(max_calls) is not int or max_calls < 1:
            raise ValueError('max_calls debe ser positivo')
        if source not in {'bdns', 'sedia'}:
            raise ValueError(f'Fuente no admitida: {source}')
        if source == 'sedia':
            if latest is not None:
                raise ValueError('SEDIA solo admite selección explícita por --id; latest no está habilitado')
            ids = list(dict.fromkeys(str(item) for item in identifiers))
            if not ids or len(ids) > max_calls:
                raise ValueError('La selección explícita debe contener entre 1 y max_calls identificadores')
            selected = []
            client = self.clients[source]
            for order, identifier in enumerate(ids, start=1):
                paged = getattr(client, 'search_topic_by_identifier_all_pages', None)
                response = (paged(identifier) if paged else
                            client.search_topic_by_identifier(identifier))
                if not isinstance(response, dict) or not isinstance(response.get('results'), list):
                    raise ValueError(f'Respuesta SEDIA sin results válidos para {identifier}')
                selected.append({'source_id': identifier, 'identifier': identifier,
                                 'selection_date': None, 'date_status': 'not_applicable',
                                 'order': order, 'record': response})
            return DiscoveryPlan(source, {'identifiers': ids, 'max_calls': max_calls}, selected,
                                 datetime.now(timezone.utc).isoformat(), [
                                     'SEDIA no ofrece aquí un endpoint de detalle separado; se conserva el sobre JSON íntegro de search_topic_by_identifier.',
                                     'La búsqueda puede devolver varias variantes por identifier; se conservan todas sin elegir una arbitrariamente.',
                                     'La selección latest y la búsqueda masiva SEDIA no están habilitadas.'], False)
        client = self.clients[source]
        params, records, limits = {}, [], []
        if latest is not None:
            if type(latest) is not int or latest < 1:
                raise ValueError('latest debe ser positivo')
            if latest > max_calls:
                raise ValueError('latest supera max_calls')
            records = list(client._iter_latest_calls(max_records=latest,
                            max_pages=min(100, (latest + 49) // 50 + 1), vpd=vpd))
            if len(records) != latest:
                raise ValueError(f'BDNS no permitió seleccionar exactamente {latest} convocatorias')
            params = {'latest': latest, 'date_field': 'received', 'vpd': vpd,
                      'max_calls': max_calls}
            limits.append('BDNS ordena por fechaRecepcion; no equivale a publicación o apertura.')
            limits.append('La API no ofrece una instantánea entre páginas; puede haber cambios durante el recorrido.')
            limits.append('Los empates conservan el orden de respuesta; el OpenAPI no declara un desempate secundario.')
        else:
            ids = list(dict.fromkeys(str(item) for item in identifiers))
            if not ids or len(ids) > max_calls:
                raise ValueError('La selección explícita debe contener entre 1 y max_calls identificadores')
            records = [{'numeroConvocatoria': item} for item in ids]
            params = {'identifiers': ids, 'max_calls': max_calls, 'vpd': vpd}
        selected = []
        for i, item in enumerate(records, start=1):
            raw_date = item.get('fechaRecepcion')
            try:
                parsed = date.fromisoformat(raw_date).isoformat() if isinstance(raw_date, str) else None
                date_status = 'resolved' if parsed else 'missing'
            except ValueError:
                parsed, date_status = None, 'invalid'
            if latest is not None and date_status != 'resolved':
                raise ValueError(f'fechaRecepcion {date_status} en selección latest para {item.get("numeroConvocatoria")}')
            if latest is not None and i > 1 and parsed > selected[-1]['selection_date']:
                raise ValueError('Las fechas fechaRecepcion de latest no están en orden descendente')
            selected.append({'source_id': str(item['numeroConvocatoria']), 'selection_date': parsed,
                             'date_status': date_status, 'order': i, 'record': item})
        return DiscoveryPlan(source, params, selected, datetime.now(timezone.utc).isoformat(), limits,
                             truncated=len(selected) < (latest or len(selected)))

    @staticmethod
    def load_plan(path):
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        selected = data.get('selected') if isinstance(data, dict) else None
        if (not isinstance(data, dict) or data.get('source') not in {'bdns', 'sedia'} or not isinstance(selected, list)
                or not selected or any(not isinstance(item, dict) or not item.get('source_id') for item in selected)
                or len({str(item['source_id']) for item in selected}) != len(selected)):
            raise ValueError('Plan inválido')
        return DiscoveryPlan(**data)
