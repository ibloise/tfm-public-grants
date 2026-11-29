"""Reconstrucción local de procedencia y vistas consolidadas SEDIA."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .corpus import CorpusIndex
from .eu_documents import get_document_references
from .processing import normalize_json, _write_json


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _without_weight(value, path='', weights=None):
    top_level = weights is None
    weights = [] if top_level else weights
    if isinstance(value, dict):
        output = {}
        for key, item in value.items():
            if key == 'weight':
                weights.append(f'{path}.weight' if path else 'weight')
            else:
                output[key] = _without_weight(item, f'{path}.{key}' if path else key, weights)
        return (output, weights) if top_level else output
    if isinstance(value, list):
        output = [_without_weight(item, f'{path}[{i}]', weights) for i, item in enumerate(value)]
        return (output, weights) if top_level else output
    return (value, weights) if top_level else value


def _differences(left, right, path=''):
    if type(left) is not type(right):
        return [path or '$']
    if isinstance(left, dict):
        paths = []
        for key in sorted(set(left) | set(right)):
            current = f'{path}.{key}' if path else key
            if key not in left or key not in right:
                paths.append(current)
            else:
                paths.extend(_differences(left[key], right[key], current))
        return paths
    if isinstance(left, list):
        paths = []
        if len(left) != len(right):
            paths.append(f'{path}.length')
        for i, (a, b) in enumerate(zip(left, right)):
            paths.extend(_differences(a, b, f'{path}[{i}]'))
        return paths
    return [] if left == right else [path or '$']


def _safe(value):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(value)).strip('._') or 'identificador'


def reconcile_sedia(directory, *, source_id=None, capture_id=None):
    """Reconstruye ocurrencias y JSON normalizado solo desde capturas locales."""
    root = Path(directory).resolve()
    index = CorpusIndex(root)
    query = "SELECT * FROM captures WHERE source='sedia'"
    params = []
    if source_id is not None:
        query += ' AND source_id=?'; params.append(str(source_id))
    if capture_id is not None:
        query += ' AND id=?'; params.append(str(capture_id))
    query += ' ORDER BY source_id,captured_at,id'
    with index.connect() as db:
        captures = [dict(row) for row in db.execute(query, params)]
    output = []
    for capture in captures:
        if not capture.get('manifest_json'):
            output.append({'capture_id': capture['id'], 'status': 'incomplete',
                           'limitation': 'La captura no tiene manifiesto local.'})
            continue
        try:
            manifest = json.loads(capture['manifest_json'])
        except (ValueError, TypeError) as exc:
            output.append({'capture_id': capture['id'], 'status': 'incomplete',
                           'limitation': f'El manifiesto local no es JSON válido: {exc}'})
            continue
        derived_folder = root / 'derived' / 'calls' / 'sedia' / _safe(capture['source_id']) / capture['id']
        conversion_links = {}
        try:
            previous_processing = json.loads((derived_folder / 'manifest.json').read_text(encoding='utf-8'))
            conversion_links = {item['document_id']: item.get('representations', [])
                                for item in previous_processing.get('documents', [])
                                if item.get('document_id') is not None}
        except (OSError, ValueError, TypeError):
            pass
        pages, limitations = [], []
        page_files = manifest.get('page_captures') or []
        if not page_files:
            detail = manifest.get('detail_path') or manifest.get('original', {}).get('path')
            if detail and (root / detail).is_file():
                page_files = [{'page': 1, 'page_size': None, 'path': detail}]
                limitations.append('Solo se encontró una respuesta original; no hay páginas enumeradas en el manifiesto.')
            else:
                output.append({'capture_id': capture['id'], 'status': 'incomplete',
                               'limitation': 'No se encontraron páginas originales locales.'})
                continue
        received = 0
        groups, records_by_ref, repeated = [], {}, []
        missing_pages = False
        available_page_numbers = []
        for page_entry in page_files:
            if not isinstance(page_entry, dict):
                missing_pages = True
                limitations.append('El manifiesto contiene una entrada de página inválida.')
                continue
            page_number = page_entry.get('page')
            page_path = page_entry.get('path')
            if not isinstance(page_path, str) or not page_path:
                missing_pages = True
                limitations.append(f'La página {page_number} no tiene una ruta local válida.')
                continue
            path = root / page_path
            if not path.is_file():
                missing_pages = True
                limitations.append(f'Falta la página original {page_number}: {page_path}')
                continue
            try:
                page_bytes = path.read_bytes()
                raw = json.loads(page_bytes)
            except (OSError, ValueError) as exc:
                missing_pages = True
                limitations.append(f'La página {page_number} no se puede leer como JSON: {exc}')
                continue
            if not isinstance(raw, dict):
                missing_pages = True
                limitations.append(f'La página {page_number} no contiene un objeto JSON.')
                continue
            results = raw.get('results')
            if not isinstance(results, list):
                missing_pages = True
                limitations.append(f'La página {page_number} no contiene una lista results.')
                continue
            received += len(results)
            page_hash = hashlib.sha256(page_bytes).hexdigest()
            available_page_numbers.append(page_number)
            pages.append({'page': page_number, 'page_size': page_entry.get('page_size'),
                          'path': page_path, 'sha256': page_hash,
                          'declared_total': raw.get('totalResults'), 'received_results': len(results)})
            for position, topic in enumerate(results, start=1):
                if not isinstance(topic, dict):
                    limitations.append(f'Página {page_number}, posición {position}: resultado no es objeto.')
                    continue
                ref = topic.get('reference')
                topic_metadata = topic.get('metadata')
                if not isinstance(topic_metadata, dict):
                    topic_metadata = {}
                identity = {
                    'reference': ref,
                    'identifier': topic.get('identifier') or topic_metadata.get('identifier'),
                    'callIdentifier': topic.get('callIdentifier') or topic_metadata.get('callIdentifier'),
                    'language': topic.get('language') or topic_metadata.get('language'),
                }
                appearance = {'page': page_number, 'position': position, 'identity': identity,
                              'original': {'path': page_path, 'sha256': page_hash},
                              'record': normalize_json(topic), 'document_occurrences': []}
                try:
                    refs = get_document_references(topic)
                except Exception as exc:
                    refs = []
                    limitations.append(f"{page_number}:{position}: no se pudieron extraer referencias ({type(exc).__name__}: {exc}).")
                for ref_ordinal, doc_ref in enumerate(refs, start=1):
                    url, relation, source = doc_ref['url'], doc_ref.get('relation', 'external'), doc_ref.get('source', '$')
                    key_data = [capture['id'], page_number, position, ref, url, relation, source, ref_ordinal]
                    occurrence_key = hashlib.sha256(_json(key_data).encode()).hexdigest()
                    metadata = {'reference': identity, 'document_reference': doc_ref,
                                'page': page_number, 'position': position}
                    try:
                        doc_id = index.record_document_occurrence(
                            occurrence_key=occurrence_key, source='sedia', source_id=capture['source_id'],
                            capture_id=capture['id'], page=page_number, result_position=position,
                            variant_reference=ref, identifier=identity['identifier'],
                            call_identifier=identity['callIdentifier'], language=identity['language'],
                            url=url, relation=f'sedia_{relation}', source_path=source, metadata=metadata)
                        with index.connect() as db:
                            observed = db.execute('''SELECT o.sha256 FROM document_observations o
                                WHERE o.document_id=? AND o.capture_id=?''', (doc_id, capture['id'])).fetchone()
                        appearance['document_occurrences'].append({
                            'occurrence_key': occurrence_key, 'document_id': doc_id,
                            'url': url, 'relation': f'sedia_{relation}', 'source': source,
                            'sha256': observed['sha256'] if observed else None,
                            'representations': conversion_links.get(doc_id, [])})
                    except Exception as exc:
                        limitations.append(f"{page_number}:{position}:{source}: no se pudo indexar aparición ({type(exc).__name__}: {exc}).")
                group_key = _json(ref) if ref is not None else f'$missing:{page_number}:{position}'
                if group_key not in records_by_ref:
                    records_by_ref[group_key] = {'reference': ref, 'appearances': []}
                    groups.append(records_by_ref[group_key])
                group = records_by_ref[group_key]
                if group['appearances']:
                    first = group['appearances'][0]['record_original']
                    without_a, weights_a = _without_weight(first)
                    without_b, weights_b = _without_weight(topic)
                    if _json(first) == _json(topic):
                        classification, differences = 'identical', []
                    elif _json(without_a) == _json(without_b):
                        classification, differences = 'search_metadata_only', _differences(first, topic)
                    else:
                        classification, differences = 'substantive', _differences(without_a, without_b)
                    duplicate = {'reference': ref, 'page': page_number, 'position': position,
                                 'comparison': classification, 'difference_paths': differences,
                                 'weight_paths': sorted(set(weights_a + weights_b)),
                                 'first_page': group['appearances'][0]['page'],
                                 'first_position': group['appearances'][0]['position']}
                    repeated.append(duplicate)
                    appearance['duplicate_comparison'] = duplicate
                group['appearances'].append({**appearance, 'record_original': topic})

        numeric_pages = [number for number in available_page_numbers if type(number) is int]
        if len(numeric_pages) != len(page_files) or sorted(numeric_pages) != list(range(1, len(page_files) + 1)):
            missing_pages = True
            limitations.append('La secuencia de páginas originales no es continua desde la página 1.')

        declared_values = [p['declared_total'] for p in pages if type(p.get('declared_total')) is int]
        declared_total = declared_values[0] if declared_values else None
        if any(value != declared_total for value in declared_values):
            completion = 'uncertain'
            limitations.append('El total declarado varía entre páginas.')
        elif declared_total is not None and received == declared_total and not missing_pages:
            completion = 'complete'
        elif declared_total is not None and received > declared_total:
            completion = 'uncertain'
            limitations.append('Se recibieron más registros que el total declarado.')
        elif declared_total is None:
            completion = 'uncertain'
            limitations.append('La API no declaró totalResults en las páginas disponibles.')
        else:
            completion = 'uncertain'
            limitations.append('El número recibido no coincide con totalResults; no se puede demostrar completitud local.')
        if missing_pages:
            completion = 'uncertain'
            limitations.append('Falta al menos un archivo de página enumerado en el manifiesto.')
        unique_references = sum(1 for group in groups if group['reference'] is not None)
        consolidated = {
            'artifact_type': 'derived_sedia_consolidated_capture', 'artifact_version': 1,
            'source': 'sedia', 'source_id': capture['source_id'], 'capture_id': capture['id'],
            'derived_from': {'capture_manifest': manifest.get('manifest_path'), 'pages': pages},
            'previous_manifest_assessment': manifest.get('pagination'),
            'pagination': {'total_results': declared_total, 'received_results': received,
                           'unique_references': unique_references, 'repeated_references': len(repeated),
                           'pages_consulted': len(page_files), 'pages_available': len(pages),
                           'completion': completion},
            'variants': [{**{k: v for k, v in group.items() if k != 'appearances'},
                          'appearances': [{k: v for k, v in item.items() if k != 'record_original'}
                                          for item in group['appearances']]}
                         for group in groups],
            'duplicate_occurrences': repeated,
            'limitations': limitations,
            'provenance_note': 'Artefacto derivado. Cada respuesta original permanece intacta en derived_from.pages; las variantes se normalizan con normalize_json.',
        }
        output_path = derived_folder / 'normalized.json'
        digest = _write_json(output_path, consolidated)
        processing_manifest_path = derived_folder / 'manifest.json'
        try:
            processing_manifest = json.loads(processing_manifest_path.read_text(encoding='utf-8'))
            normalized_entry = next((item for item in processing_manifest.get('documents', [])
                                     if item.get('document_id') is None
                                     and item.get('relation') == 'api_json_original'), None)
            if normalized_entry is not None:
                normalized_entry['representations'] = [{
                    'kind': 'normalized_sedia_consolidated_capture',
                    'path': output_path.relative_to(root).as_posix(), 'sha256': digest}]
                processing_manifest['normalization'] = {
                    'artifact_type': consolidated['artifact_type'],
                    'pagination': consolidated['pagination']}
                _write_json(processing_manifest_path, processing_manifest)
        except (OSError, ValueError, TypeError):
            pass
        with index.connect() as db:
            indexed_occurrences = db.execute('SELECT COUNT(*) FROM document_occurrences WHERE capture_id=?',
                                             (capture['id'],)).fetchone()[0]
        output.append({'capture_id': capture['id'], 'source_id': capture['source_id'],
                       'status': completion, 'received_results': received,
                       'total_results': declared_total, 'pages_consulted': len(page_files),
                       'pages_available': len(pages),
                       'unique_references': unique_references, 'repeated_references': len(repeated),
                       'document_occurrences': indexed_occurrences,
                       'path': output_path.relative_to(root).as_posix(), 'sha256': digest,
                       'limitations': limitations})
    return {'status': 'completed' if output and all(item['status'] == 'complete' for item in output) else 'partial',
            'captures': output}
