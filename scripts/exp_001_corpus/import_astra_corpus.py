#!/usr/bin/env python3
"""Importa retrospectivamente el paquete local Astra al modelo de corpus existente."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

from public_grants.corpus import CorpusIndex, ObjectStore


SCRIPT_VERSION = 'exp-001-corpus-import-v1'


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')


def inventory(source_root: Path) -> dict[str, Any]:
    source_root = source_root.resolve()
    files = []
    formats = Counter()
    for path in sorted(p for p in source_root.rglob('*') if p.is_file()):
        relative = path.relative_to(source_root).as_posix()
        digest = sha256_file(path)
        size = path.stat().st_size
        suffix = path.suffix.lower() or '[sin extensión]'
        formats[suffix] += 1
        files.append({'path': relative, 'size_bytes': size,
                      'sha256': digest, 'format': suffix})
    fingerprint = hashlib.sha256(canonical(files)).hexdigest()
    return {'schema_version': 'astra-corpus-inventory-v1',
            'source_root_name': source_root.name,
            'file_count': len(files), 'total_bytes': sum(x['size_bytes'] for x in files),
            'format_counts': dict(sorted(formats.items())),
            'snapshot_fingerprint': fingerprint, 'files': files}


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding='utf-8'))


def _strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value} if value else set()
    if isinstance(value, list):
        return set().union(*(_strings(item) for item in value)) if value else set()
    return set()


def _identifiers(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key in ('identifier', 'topicId', 'topic_id'):
            found.update(_strings(value.get(key)))
        metadata = value.get('metadata')
        if isinstance(metadata, dict):
            found.update(_strings(metadata.get('identifier')))
        for child in value.values():
            if isinstance(child, (dict, list)):
                found.update(_identifiers(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_identifiers(child))
    return found


def topic_directories(source_root: Path, selected: list[dict]) -> dict[str, Path]:
    wanted = {str(row['identifier']) for row in selected}
    found: dict[str, Path] = {}
    for directory in sorted((source_root / 'topics').iterdir()):
        if not directory.is_dir():
            continue
        candidates = []
        for filename in ('topic_record.json', 'search_response.json'):
            path = directory / filename
            if path.is_file():
                try:
                    candidates.append(_identifiers(_json(path)) & wanted)
                except (OSError, ValueError):
                    continue
        matched = set().union(*candidates) if candidates else set()
        if not matched:
            normalized = directory.name.replace('_', '/')
            matched = {call for call in wanted if call == directory.name or
                       (call.startswith(directory.name) and call in wanted)}
            if normalized in wanted:
                matched.add(normalized)
        for call in matched:
            if call in found:
                raise ValueError(f'Identificador de topic duplicado en directorios: {call}')
            found[call] = directory
    missing = wanted - set(found)
    extra = set(found) - wanted
    if missing or extra or len(found) != len(wanted):
        raise ValueError(f'No se pudo resolver el inventario topic; faltantes={sorted(missing)}, extra={sorted(extra)}')
    return found


def _identity_fields(topic: dict) -> dict[str, Any]:
    metadata = topic.get('metadata') if isinstance(topic.get('metadata'), dict) else {}
    def first(*values):
        for value in values:
            if isinstance(value, list):
                value = next((x for x in value if x not in (None, '')), None)
            if value not in (None, ''):
                return value
        return None
    return {'identifier': first(topic.get('identifier'), metadata.get('identifier')),
            'reference': first(topic.get('reference'), metadata.get('REFERENCE')),
            'callIdentifier': first(topic.get('callIdentifier'), metadata.get('callIdentifier')),
            'language': first(topic.get('language'), metadata.get('language'))}


def _safe(value: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', value).strip('._') or 'topic'


def _read_topic(directory: Path, source_id: str) -> tuple[dict | None, dict, Path]:
    topic_path = directory / 'topic_record.json'
    response_path = directory / 'search_response.json'
    response = _json(response_path) if response_path.is_file() else {}
    if topic_path.is_file():
        topic = _json(topic_path)
        if not isinstance(topic, dict):
            raise ValueError(f'Registro topic no es objeto: {topic_path}')
        identifiers = _identifiers(topic)
        if source_id not in identifiers:
            raise ValueError(f'El topic_record no confirma el ID {source_id}: {topic_path}')
        return topic, response, topic_path
    return None, response, response_path


def _verified_object(source_root: Path, manifest_row: dict) -> Path:
    digest = manifest_row.get('sha256')
    size = manifest_row.get('size_bytes')
    candidates = list((source_root / 'objects' / str(digest)[:2]).glob(f'{digest}.*'))
    valid = [path for path in candidates if path.is_file() and path.stat().st_size == size
             and sha256_file(path) == digest]
    if len(valid) != 1:
        raise ValueError(f'Hash/objeto ambiguo o no válido para {digest}: {len(valid)} copias')
    return valid[0]


def import_corpus(source_root: Path, corpus_root: Path, *, audit_zip_sha256: str,
                  imported_at: str | None = None) -> dict[str, Any]:
    source_root = source_root.resolve()
    corpus_root = corpus_root.resolve()
    imported_at = imported_at or datetime.now(timezone.utc).isoformat()
    source_inventory = inventory(source_root)
    report = _json(source_root / 'report.json')
    selected = _json(source_root / 'selection.json')
    doc_manifest = _json(source_root / 'document_manifest.json')
    relations = _json(source_root / 'document_relations.json')
    non_pdf = _json(source_root / 'references_non_pdf.json')
    if len(selected) != 60 or len({str(x.get('identifier')) for x in selected}) != len(selected):
        raise ValueError('selection.json no contiene 60 identificadores únicos')
    topic_dirs = topic_directories(source_root, selected)
    if len(doc_manifest) != int(report.get('pdf_urls_unique', -1)):
        raise ValueError('El manifiesto de documentos no reconcilia con el reporte original')
    if int(report.get('pdf_urls_verified', -1)) != len(doc_manifest):
        raise ValueError('El número de PDFs verificados declarado no reconcilia')
    relation_by_call: dict[str, list[tuple[str, dict, int]]] = {}
    for url, rows in relations.items():
        if url not in doc_manifest:
            raise ValueError(f'Relación documental sin manifiesto: {url}')
        for position, row in enumerate(rows):
            relation_by_call.setdefault(str(row['topic_id']), []).append((url, row, position))
    if set(relation_by_call) - set(topic_dirs):
        raise ValueError('Hay relaciones de documentos a topics fuera de la selección')
    objects = {}
    for url, row in doc_manifest.items():
        source_object = _verified_object(source_root, row)
        objects[url] = {'source_path': source_object, 'sha256': row['sha256'],
                        'size_bytes': int(row['size_bytes']), 'retrieved_at_utc': row.get('retrieved_at_utc'),
                        'status': row.get('status'), 'source': row.get('source')}
    if len({item['sha256'] for item in objects.values()}) != len(objects):
        raise ValueError('El manifiesto contiene URLs redundantes con SHA duplicado; requiere deduplicación revisada')

    corpus_root.mkdir(parents=True, exist_ok=True)
    index = CorpusIndex(corpus_root)
    store = ObjectStore(corpus_root)
    capture_ids = {}
    processed_ids = []
    issue_rows = []
    with index.connect() as db:
        prior_captures = [dict(row) for row in db.execute(
            'SELECT id,source_id,manifest_json FROM captures')]
    existing = len(prior_captures)
    if existing:
        marker = corpus_root / 'import-manifest.json'
        if marker.is_file():
            previous = _json(marker)
            if previous.get('source_snapshot_fingerprint') != source_inventory['snapshot_fingerprint']:
                raise ValueError('El corpus destino ya contiene otra identidad de corpus; no se mezcla.')
        else:
            valid_partial = True
            for capture in prior_captures:
                expected_id = 'astra-' + hashlib.sha256(
                    (source_inventory['snapshot_fingerprint'] + '\0' + capture['source_id']).encode()).hexdigest()[:32]
                try:
                    prior_manifest = json.loads(capture['manifest_json'] or '{}')
                except ValueError:
                    prior_manifest = {}
                if (capture['id'] != expected_id or
                        prior_manifest.get('source_snapshot_fingerprint') != source_inventory['snapshot_fingerprint']):
                    valid_partial = False
                    break
            if not valid_partial:
                raise FileExistsError('El corpus destino contiene capturas ajenas o sin procedencia verificable')

    dirs_by_id = topic_dirs
    for item in sorted(selected, key=lambda x: str(x['identifier'])):
        call_id = str(item['identifier'])
        topic_dir = dirs_by_id[call_id]
        topic, response, source_json = _read_topic(topic_dir, call_id)
        topic_status = report.get('topic_coverage', {}).get(call_id, {}).get('topic_status')
        imported_ok = topic is not None and topic_status == 'ok'
        capture_id = 'astra-' + hashlib.sha256(
            (source_inventory['snapshot_fingerprint'] + '\0' + call_id).encode()).hexdigest()[:32]
        capture_ids[call_id] = capture_id
        raw = {'results': [topic]} if imported_ok else response
        if not isinstance(raw, dict):
            raw = {'source_payload': raw}
        source_rel = source_json.relative_to(source_root).as_posix() if source_json.is_file() else None
        source_sha = sha256_file(source_json) if source_json.is_file() else None
        capture_manifest = {
            'artifact_type': 'retrospective_astra_import', 'imported_at': imported_at,
            'source_dataset_generated_at_utc': report.get('generated_at_utc'),
            'source_capture_at': None, 'source_acquisition_at': None,
            'source_payload_path': source_rel, 'source_payload_sha256': source_sha,
            'source_payload_kind': 'topic_record' if topic is not None else 'search_response',
            'source_snapshot_fingerprint': source_inventory['snapshot_fingerprint'],
            'audit_v2_zip_sha256': audit_zip_sha256,
            'import_status': 'completed_technically' if imported_ok else 'partial',
            'source_topic_status': topic_status,
            'source_errors': report.get('topic_coverage', {}).get(call_id, {}).get('errors'),
        }
        index.record_capture('sedia', call_id, capture_id, 'unknown', raw,
                             'completed_technically' if imported_ok else 'partial', capture_manifest)
        index.set_call_status('sedia', call_id, 'retrospective_import')
        if not imported_ok:
            issue_rows.append({'call_id': call_id, 'type': 'source_topic_unavailable_or_ambiguous',
                               'source_topic_status': topic_status,
                               'detail': capture_manifest['source_errors']})
            continue

        source_snapshot_folder = corpus_root / 'imports' / 'source_records'
        source_snapshot_folder.mkdir(parents=True, exist_ok=True)
        page_path = source_snapshot_folder / f'{capture_id}.json'
        envelope = {'results': [topic]}
        envelope_bytes = json.dumps(envelope, ensure_ascii=False, indent=2).encode('utf-8') + b'\n'
        if page_path.exists():
            if page_path.read_bytes() != envelope_bytes:
                raise ValueError(f'La captura local derivada no coincide con su identidad: {page_path}')
        else:
            page_path.write_bytes(envelope_bytes)
        relative_page = page_path.relative_to(corpus_root).as_posix()
        capture_manifest.update({'detail_path': relative_page,
                                 'page_captures': [{'page': 1, 'page_size': 1, 'path': relative_page}],
                                 'source_page_sha256': hashlib.sha256(envelope_bytes).hexdigest()})
        index.record_capture('sedia', call_id, capture_id, 'unknown', raw,
                             'completed_technically', capture_manifest)
        processed_ids.append(call_id)

        identity = _identity_fields(topic)
        for url, occurrence, position in sorted(relation_by_call.get(call_id, []),
                                                key=lambda x: (x[2], x[0])):
            obj = objects[url]
            digest = obj['sha256']
            original_path = obj['source_path']
            expected = store.path_for(digest)
            expected.parent.mkdir(parents=True, exist_ok=True)
            if expected.exists() or expected.is_symlink():
                if not expected.is_file() or sha256_file(expected) != digest:
                    raise ValueError(f'Objeto local previo no coincide con SHA: {expected}')
            else:
                relative_target = os.path.relpath(original_path, expected.parent)
                expected.symlink_to(relative_target)
            stored = {'sha256': digest, 'size_bytes': obj['size_bytes'],
                      'path': expected.relative_to(corpus_root).as_posix()}
            ref = occurrence.get('reference') or {}
            relation = str(ref.get('relation') or 'regulatory_or_complementary')
            metadata = {'source_url': url, 'sha256': digest, 'size_bytes': obj['size_bytes'],
                        'format': 'application/pdf', 'language': identity.get('language'),
                        'title': ref.get('title'), 'relation': relation,
                        'source': 'Astra audit corpus export; original PDF stored by hash',
                        'retrieved_at_utc': obj['retrieved_at_utc'],
                        'source_file': original_path.relative_to(source_root).as_posix(),
                        'source_manifest': 'document_manifest.json',
                        'source_snapshot_fingerprint': source_inventory['snapshot_fingerprint'],
                        'imported_at': imported_at, 'capture_date': None,
                        'acquisition_date': obj['retrieved_at_utc']}
            index.record_document('sedia', call_id, capture_id, url, relation,
                                  metadata, stored, status='downloaded')
            occurrence_key = hashlib.sha256(canonical([
                source_inventory['snapshot_fingerprint'], call_id, url, relation,
                position, occurrence])).hexdigest()
            index.record_document_occurrence(
                occurrence_key=occurrence_key, source='sedia', source_id=call_id,
                capture_id=capture_id, page=None, result_position=position,
                variant_reference=ref.get('title'), identifier=identity.get('reference'),
                call_identifier=identity.get('callIdentifier'), language=identity.get('language'),
                url=url, relation=relation,
                source_path=f'document_relations.json#{url}', metadata={**metadata, 'source_reference': ref})

    # Actual imported dataset generation time is provenance, not a capture timestamp.
    import_manifest = {
        'schema_version': 'exp-001-corpus-import-manifest-v1',
        'corpus_id': 'astra-audit-eu-60', 'imported_at': imported_at,
        'source_capture_time_recorded': False,
        'source_dataset_generated_at_utc': report.get('generated_at_utc'),
        'source_dataset_generated_at_is_not_capture_time': True,
        'source_root_name': source_root.name,
        'source_snapshot_fingerprint': source_inventory['snapshot_fingerprint'],
        'source_file_count': source_inventory['file_count'],
        'source_total_bytes': source_inventory['total_bytes'],
        'source_format_counts': source_inventory['format_counts'],
        'audit_v2_zip_sha256': audit_zip_sha256,
        'calls_selected': len(selected), 'calls_with_topic_record': len(processed_ids),
        'calls_with_source_error': len(selected)-len(processed_ids),
        'pdf_urls': len(objects), 'pdf_object_sha256': sorted(x['sha256'] for x in objects.values()),
        'document_relation_rows': sum(len(rows) for rows in relations.values()),
        'non_pdf_references': len(non_pdf), 'capture_ids': capture_ids,
        'source_processing_issues': issue_rows,
        'originals_are_external_relative_symlinks': True,
        'source_objects_copied': 0,
        'limitations': ['No se inventan fecha original de captura ni adquisición de topics; captured_at es unknown.',
            'retrieved_at_utc solo está disponible para los documentos PDF del manifiesto.',
            'Los 7 topics con error de resolución SEDIA se conservan como capturas parciales sin documentos inventados.']}
    marker = corpus_root / 'import-manifest.json'
    if marker.is_file():
        previous = _json(marker)
        if previous.get('source_snapshot_fingerprint') != source_inventory['snapshot_fingerprint']:
            raise ValueError('El manifiesto local corresponde a otro corpus; no se sobrescribe.')
    marker.write_text(json.dumps(import_manifest, ensure_ascii=False, indent=2, sort_keys=True)+'\n',
                      encoding='utf-8')
    return {'inventory': source_inventory, 'import_manifest': import_manifest,
            'corpus_status': index.status(), 'corpus_status_summary': index.status_summary()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='Directorio local corpus_eu_60')
    parser.add_argument('--corpus', type=Path, required=True, help='Destino ignorado corpus_exp001')
    parser.add_argument('--audit-zip', type=Path, required=True)
    parser.add_argument('--inventory-out', type=Path, required=True)
    parser.add_argument('--manifest-out', type=Path, required=True)
    args = parser.parse_args(argv)
    audit_hash = sha256_file(args.audit_zip.resolve())
    result = import_corpus(args.source, args.corpus, audit_zip_sha256=audit_hash)
    args.inventory_out.parent.mkdir(parents=True, exist_ok=True)
    args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
    args.inventory_out.write_text(json.dumps(result['inventory'], ensure_ascii=False, indent=2,
                                             sort_keys=True)+'\n', encoding='utf-8')
    args.manifest_out.write_text(json.dumps(result['import_manifest'], ensure_ascii=False, indent=2,
                                            sort_keys=True)+'\n', encoding='utf-8')
    print(json.dumps({'corpus_status': result['corpus_status'],
                      'corpus_status_summary': result['corpus_status_summary'],
                      'snapshot_fingerprint': result['inventory']['snapshot_fingerprint']},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
