"""Adquisición explícita de topics SEDIA sobre el índice común del corpus."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import uuid

from .corpus import CorpusIndex, ObjectStore
from .eu_document_downloader import EUDocumentDownloader


class SEDIAAcquirer:
    def __init__(self, client, *, directory, index=None):
        self.client, self.directory = client, Path(directory).resolve()
        self.index = index or CorpusIndex(self.directory)
        self.store = ObjectStore(self.directory, max_bytes=client.max_download_bytes)
        self.downloader = EUDocumentDownloader(client, directory=self.directory,
                                                object_store=self.store)

    @staticmethod
    def _write_json(path, value):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        temporary.replace(path)

    @staticmethod
    def _safe(value):
        return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(value)).strip('._') or 'topic'

    def acquire(self, identifier, response):
        """Registra íntegro el sobre search y procesa todas sus variantes."""
        if not isinstance(response, dict) or not isinstance(response.get('results'), list):
            raise ValueError('La respuesta SEDIA debe conservar una lista results')
        pagination = response.get('_sedia_pagination')
        captured_at = datetime.now(timezone.utc).isoformat()
        capture_id = str(uuid.uuid4())
        folder = self.directory / 'calls' / 'sedia' / self._safe(identifier)
        raw_path = folder / f'{capture_id}.json'
        if pagination and pagination.get('pages'):
            page_captures = []
            for page_data in pagination['pages']:
                page_path = folder / f"{capture_id}.page-{page_data['page']}.json"
                self._write_json(page_path, page_data['response'])
                page_captures.append({'page': page_data['page'], 'page_size': page_data['page_size'],
                                      'path': page_path.relative_to(self.directory).as_posix()})
            first_response = pagination['pages'][0]['response']
            self._write_json(raw_path, first_response)
        else:
            page_captures, first_response = [], response
            self._write_json(raw_path, response)
        self.index.record_capture('sedia', str(identifier), capture_id, captured_at,
                                  first_response, 'running')
        variants, document_observations = [], []
        errors = []
        for ordinal, topic in enumerate(response['results'], start=1):
            if not isinstance(topic, dict):
                variants.append({'ordinal': ordinal, 'status': 'failed', 'error': 'variant_not_object'})
                errors.append('variant_not_object')
                continue
            topic_metadata = topic.get('metadata') if isinstance(topic.get('metadata'), dict) else {}
            identity = {
                'identifier': topic.get('identifier') or topic_metadata.get('identifier'),
                'reference': topic.get('reference'),
                'callIdentifier': topic.get('callIdentifier') or topic_metadata.get('callIdentifier'),
                'language': topic.get('language') or topic_metadata.get('language'),
            }
            variant = {'ordinal': ordinal, **identity, 'documents': [], 'status': 'completed'}
            try:
                downloads = self.downloader.download_documents(topic)
                references = [ref for result in downloads for ref in result.references]
                for result in downloads:
                    metadata = {'url': result.url, 'references': result.references,
                                'variant': identity, 'status': result.status,
                                'sha256': result.sha256, 'size_bytes': result.size_bytes,
                                'path': (result.corpus_path if result.status in {'downloaded', 'reused'} else None),
                                'reason': result.reason, 'detail': result.detail,
                                '_origin': {'operation': 'search_topic_by_identifier + get_document_references',
                                    'endpoint': 'POST /search', 'identifier': identity['identifier'],
                                    'reference': identity['reference'],
                                    'callIdentifier': identity['callIdentifier'],
                                    'language': identity['language'],
                                    'page': (pagination['variant_pages'][ordinal - 1]
                                             if pagination and 'variant_pages' in pagination else None)}}
                    formats = [ref.get('format') for ref in result.references if ref.get('format')]
                    names = [ref.get('name') for ref in result.references if ref.get('name')]
                    if formats:
                        metadata['format'] = formats[0]
                    if names:
                        metadata['name'] = names[0]
                    for relation in dict.fromkeys(ref.get('relation', 'external') for ref in result.references):
                        stored = ({'sha256': result.sha256, 'size_bytes': result.size_bytes,
                                   'path': result.corpus_path or result.path.relative_to(self.directory).as_posix()}
                                  if result.status in {'downloaded', 'reused'} else None)
                        db_status = result.status
                        try:
                            self.index.record_document('sedia', str(identifier), capture_id,
                                result.url, f'sedia_{relation}', metadata, stored, db_status,
                                error=result.detail or result.reason)
                        except Exception as exc:
                            message = f'{type(exc).__name__}: {exc}'
                            errors.append(message)
                            variant['status'] = 'partial'
                            metadata.setdefault('index_errors', []).append(message)
                    variant['documents'].append(metadata)
                    document_observations.append(metadata)
                    if result.status == 'failed':
                        errors.append(result.reason or 'download_failed')
                        variant['status'] = 'partial'
                variant['reference_count'] = len(references)
            except Exception as exc:
                message = f'{type(exc).__name__}: {exc}'
                variant.update(status='failed', error=message)
                errors.append(message)
            variants.append(variant)

        if pagination and not pagination.get('complete', True):
            errors.append(f"paginacion_incompleta:{pagination.get('incomplete_reason')}")
        status = 'unavailable' if not response['results'] else ('partial' if errors else 'completed')
        manifest = {
            'version': 1, 'source': 'sedia', 'identifier': str(identifier),
            'capture_id': capture_id, 'captured_at': captured_at,
            'origin': {'operation': 'search_topic_by_identifier',
                       'endpoint': 'POST /search', 'query_identifier': str(identifier)},
            'original': {'path': raw_path.relative_to(self.directory).as_posix(),
                         'format': 'application/json'},
            'page_captures': page_captures,
            'pagination': ({k: pagination.get(k) for k in ('declared_total', 'recovered', 'complete', 'incomplete_reason')}
                           if pagination else None),
            'detail_path': raw_path.relative_to(self.directory).as_posix(),
            'variant_count': len(response['results']), 'variants': variants,
            'documents': document_observations, 'errors': errors,
            'status': status,
            'limitations': ['SEDIA search may return multiple document variants; all are retained.',
                            'External and unsupported references are recorded but never crawled.',
                            'SEDIA has no separate detail endpoint in the implemented API contract.'],
        }
        manifest_path = folder / f'{capture_id}.manifest.json'
        self._write_json(manifest_path, manifest)
        manifest['manifest_path'] = manifest_path.relative_to(self.directory).as_posix()
        self.index.record_capture('sedia', str(identifier), capture_id, captured_at,
                                  first_response, status, manifest=manifest)
        return manifest


def acquire_sedia_plan(service, plan, *, mode='refresh'):
    """Ejecuta un plan SEDIA explícito con captura, reanudación e índice comunes."""
    if plan.source != 'sedia' or not plan.selected:
        raise ValueError('Se requiere un plan SEDIA con identificadores explícitos')
    if mode not in {'refresh', 'resume'}:
        raise ValueError("mode debe ser 'refresh' o 'resume'")
    identity = service.index.plan_identity(plan.to_dict(), acquisition={'documents': True})
    plan_json = json.dumps({'plan': plan.to_dict(), 'acquisition': {'documents': True}},
                           ensure_ascii=False, sort_keys=True)
    now = datetime.now(timezone.utc).isoformat()
    run_id, resumed = str(uuid.uuid4()), False
    with service.index.connect() as db:
        if mode == 'resume':
            prior = db.execute("SELECT id FROM runs WHERE source='sedia' AND plan_identity=? AND status IN ('partial','running','failed') ORDER BY started_at DESC LIMIT 1", (identity,)).fetchone()
            if not prior:
                raise ValueError('No hay una ejecución SEDIA incompleta con el mismo plan')
            run_id, resumed = prior['id'], True
            db.execute("UPDATE runs SET status='running' WHERE id=?", (run_id,))
        else:
            db.execute('INSERT INTO runs(id,source,started_at,status,plan_json,plan_identity,mode) VALUES (?,?,?,?,?,?,?)',
                       (run_id, 'sedia', now, 'running', plan_json, identity, mode))

    acquirer = SEDIAAcquirer(service.clients['sedia'], directory=service.directory,
                             index=service.index)
    results = []
    for selected in plan.selected:
        identifier = str(selected['source_id'])
        with service.index.connect() as db:
            prior = db.execute('SELECT * FROM run_calls WHERE run_id=? AND source_id=?',
                               (run_id, identifier)).fetchone() if resumed else None
        if prior and prior['status'] == 'completed' and prior['capture_id']:
            if service.index.capture_resources_valid(prior['capture_id']):
                results.append({'source_id': identifier, 'status': 'completed', 'skipped': True,
                                'capture_id': prior['capture_id']})
                continue
        service.index.set_call_status('sedia', identifier, 'running')
        service._progress(run_id, identifier, 'running', prior['capture_id'] if prior else None)
        try:
            if mode == 'refresh':
                paged = getattr(service.clients['sedia'], 'search_topic_by_identifier_all_pages', None)
                response = paged(identifier) if paged else service.clients['sedia'].search_topic_by_identifier(identifier)
            else:
                response = selected.get('record')
            if not isinstance(response, dict):
                response = service.clients['sedia'].search_topic_by_identifier(identifier)
            manifest = acquirer.acquire(identifier, response)
            service.index.record_capture('sedia', identifier, manifest['capture_id'],
                manifest['captured_at'], response, manifest['status'], manifest=manifest)
            call_status = 'completed' if manifest['status'] == 'completed' else 'partial'
            service.index.set_call_status('sedia', identifier, call_status)
            service._progress(run_id, identifier, call_status, manifest['capture_id'],
                              '; '.join(manifest['errors']) or None)
            results.append(manifest)
        except Exception as exc:
            message = f'{type(exc).__name__}: {exc}'
            service.index.set_call_status('sedia', identifier, 'failed')
            service._progress(run_id, identifier, 'failed', None, message)
            results.append({'source_id': identifier, 'status': 'failed', 'error': message})
    with service.index.connect() as db:
        statuses = [row['status'] for row in db.execute('SELECT status FROM run_calls WHERE run_id=?', (run_id,))]
        state = 'failed' if statuses and all(s == 'failed' for s in statuses) else (
            'completed' if statuses and all(s == 'completed' for s in statuses) else 'partial')
        db.execute('UPDATE runs SET status=? WHERE id=?', (state, run_id))
    return {'run_id': run_id, 'status': state, 'resumed': resumed, 'mode': mode,
            'results': results}
