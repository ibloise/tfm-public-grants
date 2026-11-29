"""Servicios de aplicación reutilizables por CLI y futuras interfaces."""
from datetime import datetime, timezone
import json
import uuid

from .bdns_acquisition import BDNSAcquirer
from .corpus import CorpusIndex


class AcquisitionService:
    def __init__(self, clients, directory):
        self.clients, self.directory = clients, directory
        self.index = CorpusIndex(directory)

    def acquire_plan(self, plan, *, mode='refresh', download_zip=False, download_ficha_pdf=False):
        """Ejecuta un plan como actualización nueva o reanudación explícita."""
        if plan.source == 'sedia':
            if download_zip or download_ficha_pdf:
                raise ValueError('Las opciones --zip y --ficha-pdf son exclusivas de BDNS')
            from .sedia_acquisition import acquire_sedia_plan
            return acquire_sedia_plan(self, plan, mode=mode)
        if plan.source != 'bdns':
            raise ValueError(f'Fuente no admitida: {plan.source}')
        if not plan.selected or any(not item.get('source_id') for item in plan.selected):
            raise ValueError('El plan debe contener convocatorias con identificador')
        if mode not in {'resume', 'refresh'}:
            raise ValueError("mode debe ser 'resume' o 'refresh'")
        vpd = plan.parameters.get('vpd')
        acquisition = {'download_zip': bool(download_zip),
                       'download_ficha_pdf': bool(download_ficha_pdf)}
        identity = self.index.plan_identity(plan.to_dict(), acquisition=acquisition)
        plan_json = json.dumps({'plan': plan.to_dict(), 'acquisition': acquisition},
                               ensure_ascii=False, sort_keys=True)
        started = datetime.now(timezone.utc).isoformat()
        run_id, resumed = str(uuid.uuid4()), False
        with self.index.connect() as db:
            if mode == 'resume':
                prior = db.execute('''SELECT id FROM runs WHERE source=? AND plan_identity=?
                    AND status IN ('partial','running','failed') ORDER BY started_at DESC LIMIT 1''',
                                   (plan.source, identity)).fetchone()
                if not prior:
                    raise ValueError('No existe una ejecución incompleta con el mismo alcance; use --refresh para consultar la fuente')
                run_id, resumed = prior['id'], True
                db.execute("UPDATE runs SET status='running' WHERE id=?", (run_id,))
            else:
                db.execute('INSERT INTO runs(id,source,started_at,status,plan_json,plan_identity,mode) VALUES (?,?,?,?,?,?,?)',
                           (run_id, plan.source, started, 'running', plan_json, identity, mode))

        acquirer = BDNSAcquirer(self.clients['bdns'], directory=self.directory)
        acquirer.corpus_index = self.index
        results = []
        for selected in plan.selected:
            source_id = str(selected['source_id'])
            prior_call = None
            if mode == 'resume':
                with self.index.connect() as db:
                    prior_call = db.execute('SELECT * FROM run_calls WHERE run_id=? AND source_id=?',
                                            (run_id, source_id)).fetchone()
                if prior_call and prior_call['status'] == 'completed':
                    if prior_call['capture_id'] and self.index.capture_resources_valid(prior_call['capture_id']):
                        results.append({'number': source_id, 'status': 'completed', 'skipped': True,
                                        'capture_id': prior_call['capture_id']})
                        continue
                    self._progress(run_id, source_id, 'partial', prior_call['capture_id'],
                                   'Se detectó un objeto local inválido; se reanudará la captura.')
                    prior_call = {**dict(prior_call), 'status': 'partial'}
            self.index.set_call_status('bdns', source_id, 'running')
            self._progress(run_id, source_id, 'running', prior_call['capture_id'] if prior_call else None)
            active_capture_id = prior_call['capture_id'] if prior_call else None
            try:
                if mode == 'resume' and prior_call and prior_call['capture_id']:
                    manifest = acquirer.resume_capture(source_id, prior_call['capture_id'])
                elif mode == 'resume' and prior_call:
                    with self.index.connect() as db:
                        recent_capture = db.execute('''SELECT id FROM captures WHERE source=? AND source_id=?
                            AND captured_at>=? ORDER BY captured_at DESC LIMIT 1''',
                            ('bdns', source_id, prior_call['updated_at'])).fetchone()
                    if recent_capture:
                        manifest = acquirer.resume_capture(source_id, recent_capture['id'])
                    else:
                        orphan = acquirer.latest_orphan_detail(source_id, prior_call['updated_at'],
                            vpd=vpd, download_zip=download_zip,
                            download_ficha_pdf=download_ficha_pdf)
                        if orphan:
                            manifest = acquirer.resume_orphan_detail(source_id, orphan, vpd=vpd,
                                download_zip=download_zip, download_ficha_pdf=download_ficha_pdf)
                        else:
                            manifest = acquirer.acquire(source_id, vpd=vpd, download_zip=download_zip,
                                download_ficha_pdf=download_ficha_pdf, refresh=False)
                else:
                    manifest = acquirer.acquire(source_id, vpd=vpd, download_zip=download_zip,
                        download_ficha_pdf=download_ficha_pdf, refresh=(mode == 'refresh'))
                call_status = manifest['coverage']['technical_status']
                detail = json.loads((self.index.root / manifest['detail_path']).read_text(encoding='utf-8'))
                self.index.record_capture('bdns', source_id, manifest['capture_id'],
                                          manifest['captured_at'], detail, call_status, manifest=manifest)
                active_capture_id = manifest['capture_id']
                self._progress(run_id, source_id, 'running', active_capture_id)
                indexed_statuses = []
                for index, item in enumerate(manifest['documents']):
                    doc = item.get('document') or {}
                    reference = str(doc.get('id')) if doc.get('id') is not None else f"pending:{manifest['capture_id']}:{index}"
                    metadata = {**doc, '_origin': {
                        'operation': 'GET /convocatorias/documentos',
                        'endpoint': '/convocatorias/documentos',
                        'document_identifier': doc.get('id'),
                        'parameters': {'idDocumento': doc.get('id')},
                    }}
                    stored = None
                    if item.get('status') in {'downloaded', 'reused'} and item.get('sha256') and item.get('path'):
                        stored = {'sha256': item['sha256'], 'size_bytes': item['size_bytes'], 'path': item['path']}
                    document_status = 'pending' if item.get('status') in {'pending', 'skipped'} else item.get('status', 'pending')
                    indexed_statuses.append(self.index.record_document('bdns', source_id, manifest['capture_id'], reference,
                                               'convocatoria_documento', metadata, stored, document_status,
                                               error=item.get('error'), observed_sha256=item.get('observed_sha256')))
                zip_record = manifest.get('zip')
                if zip_record:
                    zip_status = zip_record.get('status', 'pending')
                    zip_stored = None
                    if zip_record.get('sha256') and zip_record.get('path'):
                        zip_stored = {'sha256': zip_record['sha256'], 'size_bytes': zip_record['size_bytes'],
                                      'path': zip_record['path']}
                    indexed_statuses.append(self.index.record_document(
                        'bdns', source_id, manifest['capture_id'],
                        f"zip:{source_id}:{vpd or ''}", 'convocatoria_zip', zip_record,
                        zip_stored, zip_status, error=zip_record.get('error')))
                ficha_record = manifest.get('ficha_pdf')
                if ficha_record:
                    ficha_status = ficha_record.get('status', 'pending')
                    ficha_stored = None
                    if ficha_record.get('sha256') and ficha_record.get('path'):
                        ficha_stored = {'sha256': ficha_record['sha256'],
                                        'size_bytes': ficha_record['size_bytes'],
                                        'path': ficha_record['path']}
                    identifier = ficha_record.get('origin', {}).get('parameters', {}).get('id')
                    ficha_metadata = {**ficha_record, 'resource_type': 'convocatoria_ficha_pdf',
                        'call_identifier': source_id, 'call_internal_identifier': identifier,
                        'filename': f'ficha-{source_id}.pdf', 'nombreFic': f'ficha-{source_id}.pdf'}
                    indexed_statuses.append(self.index.record_document(
                        'bdns', source_id, manifest['capture_id'], f'ficha-pdf:{source_id}',
                        'convocatoria_ficha_pdf', ficha_metadata, ficha_stored, ficha_status,
                        error=ficha_record.get('error')))
                if any(status not in {'downloaded', 'reused', 'not_requested', 'not_applicable'}
                       for status in indexed_statuses):
                    call_status = 'partial'
                self._record_external_references(source_id, manifest, detail)
                self.index.record_capture('bdns', source_id, manifest['capture_id'],
                                          manifest['captured_at'], detail, call_status, manifest=manifest)
                self.index.set_call_status('bdns', source_id, call_status)
                self._progress(run_id, source_id, call_status, manifest['capture_id'], None)
                results.append(manifest)
            except Exception as exc:
                error = f'{type(exc).__name__}: {exc}'
                self.index.set_call_status('bdns', source_id, 'failed')
                self._progress(run_id, source_id, 'failed', active_capture_id, error)
                results.append({'number': source_id, 'status': 'failed', 'error': error})

        with self.index.connect() as db:
            statuses = [row['status'] for row in db.execute('SELECT status FROM run_calls WHERE run_id=?', (run_id,))]
            if statuses and all(status == 'failed' for status in statuses):
                state = 'failed'
            elif any(status != 'completed' for status in statuses):
                state = 'partial'
            else:
                state = 'completed'
            db.execute('UPDATE runs SET status=? WHERE id=?', (state, run_id))
        return {'run_id': run_id, 'status': state, 'resumed': resumed, 'mode': mode, 'results': results}

    def _progress(self, run_id, source_id, status, capture_id=None, error=None):
        with self.index.connect() as db:
            db.execute('''INSERT INTO run_calls(run_id,source_id,status,capture_id,error,updated_at)
                VALUES (?,?,?,?,?,?) ON CONFLICT(run_id,source_id) DO UPDATE SET
                status=excluded.status,capture_id=COALESCE(excluded.capture_id,run_calls.capture_id),
                error=excluded.error,updated_at=excluded.updated_at''',
                       (run_id, source_id, status, capture_id, error, datetime.now(timezone.utc).isoformat()))

    def _record_external_references(self, source_id, manifest, detail):
        url = detail.get('urlBasesReguladoras')
        description = detail.get('descripcionBasesReguladoras')
        if url:
            self.index.record_document('bdns', source_id, manifest['capture_id'], str(url),
                                       'bases_reguladoras_externas', {'url': url, 'description': description,
                                       'resolved': False, '_origin': {
                                           'operation': 'GET /convocatorias',
                                           'endpoint': '/convocatorias',
                                           'parameters': manifest.get('parameters', {}),
                                       }, 'reason': 'external_reference_not_downloaded'}, status='pending')
        for announcement in detail.get('anuncios', []) if isinstance(detail.get('anuncios', []), list) else []:
            if isinstance(announcement, dict):
                reference = f"anuncio:{announcement.get('numAnuncio', json.dumps(announcement, sort_keys=True))}"
                self.index.record_document('bdns', source_id, manifest['capture_id'], reference,
                    'anuncio', {**announcement, '_origin': {
                        'operation': 'GET /convocatorias', 'endpoint': '/convocatorias',
                        'parameters': manifest.get('parameters', {}),
                    }, 'reason': 'announcement_content_not_downloaded'}, status='pending')
