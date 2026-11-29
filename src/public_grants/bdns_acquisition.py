"""Adquisición local, verificable y reanudable de convocatorias BDNS."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import zipfile

from .corpus import ObjectSizeMismatch, ObjectStore, ObjectTooLarge
from .http import DownloadTooLarge, HTTPError, NetworkError


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@dataclass
class BDNSDocumentResult:
    document: dict
    status: str
    sha256: str | None = None
    size_bytes: int | None = None
    path: str | None = None
    error: str | None = None
    observed_sha256: str | None = None


class BDNSAcquirer:
    """Guarda capturas inmutables, relaciones y objetos binarios por SHA-256.

    ``client`` debe ser un BDNSClient. Cada llamada a ``acquire`` crea una
    captura nueva; los objetos ya íntegros se reutilizan sin petición HTTP.
    """

    def __init__(self, client, *, directory: str | Path, object_store=None, max_zip_entries=500,
                 max_zip_uncompressed_bytes=100 * 1024 * 1024, corpus_index=None):
        self.client, self.directory = client, Path(directory)
        self.object_store = object_store or ObjectStore(
            directory, max_bytes=getattr(client, 'max_download_bytes', 50 * 1024 * 1024))
        self.max_zip_entries = max_zip_entries
        self.max_zip_uncompressed_bytes = max_zip_uncompressed_bytes
        self.corpus_index = corpus_index

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _discard_state(path):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _store(self, chunks, *, expected_size=None):
        stored = self.object_store.put(chunks, expected_size=expected_size)
        return stored['sha256'], stored['size_bytes'], self.directory / stored['path']

    def _record(self, number, capture_id, manifest):
        path = self.directory / "calls" / str(number) / f"{capture_id}.json"
        _atomic_write(path, _json_bytes(manifest))
        return path

    def acquire(self, number, *, vpd=None, download_zip=False, download_ficha_pdf=False, refresh=False):
        """Adquiere una convocatoria; los fallos por documento no abortan el lote."""
        started = self._now()
        call = self.client.get_call(str(number), vpd=vpd)
        capture_id = started.replace(":", "").replace("-", "").replace("+00:00", "Z").replace(".", "")
        raw_path = self.directory / "calls" / str(number) / f"{capture_id}.detail.json"
        state_path = self.directory / 'calls' / str(number) / f'{capture_id}.state.json'
        _atomic_write(state_path, _json_bytes({'version': 1, 'capture_id': capture_id,
                                               'captured_at': started,
                                               'parameters': {'vpd': vpd, 'download_zip': download_zip,
                                                              'download_ficha_pdf': download_ficha_pdf}}))
        _atomic_write(raw_path, _json_bytes(call))
        declared = call.get("documentos", [])
        if not isinstance(declared, list):
            declared = []
        results = []
        seen_ids = {}
        for item in declared:
            if not isinstance(item, dict) or type(item.get('id')) is not int:
                results.append(BDNSDocumentResult(
                    item if isinstance(item, dict) else {'raw': item}, 'skipped',
                    error='idDocumento_ausente_o_no_entero'))
                continue
            key = str(item["id"])
            if key in seen_ids:
                # La relación duplicada queda representada; se reaprovecha el resultado previo.
                previous = asdict(seen_ids[key]); previous["document"] = item; previous["status"] = "reused"
                results.append(BDNSDocumentResult(**previous)); continue
            try:
                # No hay índice URL: el registro de captura anterior es la fuente de caché.
                prior = self._latest_document(number, key)
                expected = item.get("long")
                comparable_size = type(expected) is int and expected >= 0
                if not refresh and prior and prior.get('status') in {'downloaded', 'reused'} and self.object_store.verify(prior.get("sha256"), prior.get("size_bytes")) and (not comparable_size or prior["size_bytes"] == expected):
                    result = BDNSDocumentResult(item, "reused", prior["sha256"], prior["size_bytes"], str(self.object_store.path_for(prior["sha256"]).relative_to(self.directory)))
                else:
                    try:
                        digest, size, path = self._store(
                            self.client.iter_bytes("convocatorias/documentos", params={"idDocumento": item["id"]}),
                            expected_size=expected if comparable_size else None)
                        result = BDNSDocumentResult(item, "downloaded", digest, size, str(path.relative_to(self.directory)))
                    except ObjectSizeMismatch as exc:
                        result = BDNSDocumentResult(item, "inconsistent", size_bytes=exc.actual,
                                                    error=str(exc), observed_sha256=exc.sha256)
            except (HTTPError, NetworkError, DownloadTooLarge, ObjectTooLarge, OSError, ValueError) as exc:
                result = BDNSDocumentResult(item, "failed", error=f"{type(exc).__name__}: {exc}")
            seen_ids[key] = result
            results.append(result)

        zip_record = (self._acquire_zip(number, vpd, document_results=results)
                      if download_zip else self._resource_record(
                          'not_requested', 'convocatorias/zip', {'id': str(number), 'vpd': vpd},
                          resource_type='convocatoria_zip'))
        ficha_record = (self._acquire_call_pdf(number, call, vpd)
                        if download_ficha_pdf else self._resource_record(
                            'not_requested', 'convocatorias/pdf', {'id': call.get('id'), 'vpd': vpd},
                            resource_type='convocatoria_ficha_pdf'))
        manifest = {
            "version": 2, "source": "bdns", "capture_id": capture_id, "captured_at": started,
            "number": str(number), "parameters": {"numConv": str(number), "vpd": vpd,
                "download_zip": download_zip, "download_ficha_pdf": download_ficha_pdf},
            "detail_path": str(raw_path.relative_to(self.directory)),
            "documents_declared": declared,
            "documents": [asdict(result) for result in results],
            "announcements": call.get("anuncios", []),
            "references": {"bases_reguladoras": {"descripcion": call.get("descripcionBasesReguladoras"), "url": call.get("urlBasesReguladoras")}},
            "zip": zip_record,
            "ficha_pdf": ficha_record,
            "coverage": self._coverage(call, results, zip_record, ficha_record,
                                       number=number, vpd=vpd),
        }
        self._record(number, capture_id, manifest)
        self._update_corpus(number, capture_id, manifest)
        self._discard_state(state_path)
        return manifest

    def latest_orphan_detail(self, number, not_before, *, vpd=None, download_zip=False,
                             download_ficha_pdf=False):
        """Busca un detalle reciente sin manifiesto, dejado por una interrupción."""
        folder = self.directory / 'calls' / str(number)
        try:
            cutoff = datetime.fromisoformat(not_before).timestamp()
            details = sorted(folder.glob('*.detail.json'), key=lambda path: path.stat().st_mtime, reverse=True)
        except (OSError, ValueError):
            return None
        for detail_path in details:
            capture_id = detail_path.name.removesuffix('.detail.json')
            if (folder / f'{capture_id}.json').exists() or detail_path.stat().st_mtime < cutoff:
                continue
            state_path = folder / f'{capture_id}.state.json'
            try:
                state = json.loads(state_path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError):
                continue
            if state.get('version') != 1 or state.get('capture_id') != capture_id:
                continue
            parameters = state.get('parameters', {})
            if (parameters.get('vpd') != vpd or parameters.get('download_zip', False) != download_zip
                    or parameters.get('download_ficha_pdf', False) != download_ficha_pdf):
                continue
            return detail_path
        return None

    def resume_orphan_detail(self, number, detail_path, *, vpd=None, download_zip=False,
                             download_ficha_pdf=False):
        """Reconstruye un manifiesto pendiente a partir del detalle ya capturado."""
        detail_path = Path(detail_path)
        capture_id = detail_path.name.removesuffix('.detail.json')
        state_path = detail_path.with_name(f'{capture_id}.state.json')
        state = json.loads(state_path.read_text(encoding='utf-8'))
        if state.get('version') != 1 or state.get('capture_id') != capture_id:
            raise ValueError('Metadatos de recuperación no coinciden con la captura')
        captured_at = state.get('captured_at')
        vpd = state.get('parameters', {}).get('vpd')
        download_zip = state.get('parameters', {}).get('download_zip', False)
        download_ficha_pdf = state.get('parameters', {}).get('download_ficha_pdf', False)
        call = json.loads(detail_path.read_text(encoding='utf-8'))
        declared = call.get('documentos', [])
        if not isinstance(declared, list):
            declared = []
        pending = [BDNSDocumentResult(item if isinstance(item, dict) else {'raw': item},
                                      'pending', error='reanudar_captura_interrumpida') for item in declared]
        zip_record = (self._resource_record('pending', 'convocatorias/zip',
                       {'id': str(number), 'vpd': vpd}, resource_type='convocatoria_zip') if download_zip else
                      self._resource_record('not_requested', 'convocatorias/zip',
                       {'id': str(number), 'vpd': vpd}, resource_type='convocatoria_zip'))
        ficha_record = (self._resource_record('pending', 'convocatorias/pdf',
                         {'id': call.get('id'), 'vpd': vpd}, resource_type='convocatoria_ficha_pdf') if download_ficha_pdf else
                        self._resource_record('not_requested', 'convocatorias/pdf',
                         {'id': call.get('id'), 'vpd': vpd}, resource_type='convocatoria_ficha_pdf'))
        manifest = {
            'version': 2, 'source': 'bdns', 'capture_id': capture_id, 'captured_at': captured_at,
            'number': str(number), 'parameters': {'numConv': str(number), 'vpd': vpd,
                'download_zip': download_zip, 'download_ficha_pdf': download_ficha_pdf},
            'detail_path': str(detail_path.relative_to(self.directory)),
            'documents_declared': declared, 'documents': [asdict(item) for item in pending],
            'announcements': call.get('anuncios', []),
            'references': {'bases_reguladoras': {'descripcion': call.get('descripcionBasesReguladoras'),
                                                  'url': call.get('urlBasesReguladoras')}},
            'zip': zip_record, 'ficha_pdf': ficha_record,
            'coverage': self._coverage(call, pending, zip_record, ficha_record,
                                       number=number, vpd=vpd),
        }
        self._record(number, capture_id, manifest)
        self._update_corpus(number, capture_id, manifest)
        return self.resume_capture(number, capture_id)

    def resume_capture(self, number, capture_id):
        """Reintenta solo referencias incompletas de una captura ya creada."""
        manifest_path = self.directory / 'calls' / str(number) / f'{capture_id}.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        updated = []
        for prior in manifest.get('documents', []):
            doc = prior.get('document', {})
            if (prior.get('status') in {'downloaded', 'reused'}
                    and self.object_store.verify(prior.get('sha256'), prior.get('size_bytes'))):
                updated.append(BDNSDocumentResult(doc, prior['status'], prior.get('sha256'),
                                                  prior.get('size_bytes'), prior.get('path'), prior.get('error')))
                continue
            if not isinstance(doc, dict) or type(doc.get('id')) is not int:
                updated.append(BDNSDocumentResult(doc, 'skipped', error='idDocumento_ausente_o_no_entero'))
                continue
            expected = doc.get('long')
            comparable_size = type(expected) is int and expected >= 0
            try:
                stored = self.object_store.put(
                    self.client.iter_bytes('convocatorias/documentos', params={'idDocumento': doc['id']}),
                    expected_size=expected if comparable_size else None)
                updated.append(BDNSDocumentResult(doc, 'downloaded', stored['sha256'],
                                                  stored['size_bytes'], stored['path']))
            except ObjectSizeMismatch as exc:
                updated.append(BDNSDocumentResult(doc, 'inconsistent', size_bytes=exc.actual,
                                                  error=str(exc), observed_sha256=exc.sha256))
            except (HTTPError, NetworkError, DownloadTooLarge, ObjectTooLarge, OSError, ValueError) as exc:
                updated.append(BDNSDocumentResult(doc, 'failed', error=f'{type(exc).__name__}: {exc}'))
        manifest['documents'] = [asdict(result) for result in updated]
        detail = json.loads((self.directory / manifest['detail_path']).read_text(encoding='utf-8'))
        zip_record = manifest.get('zip') or {}
        parameters = manifest.get('parameters', {})
        zip_valid = (zip_record.get('status') == 'downloaded' and self.object_store.verify(
            zip_record.get('sha256'), zip_record.get('size_bytes')))
        if parameters.get('download_zip') and not zip_valid and not (
                zip_record.get('status') in {'unavailable', 'not_applicable'}):
            manifest['zip'] = self._acquire_zip(number, parameters.get('vpd'), document_results=updated)
        elif not parameters.get('download_zip'):
            manifest['zip'] = self._resource_record('not_requested', 'convocatorias/zip',
                {'id': str(number), 'vpd': parameters.get('vpd')}, resource_type='convocatoria_zip')
        ficha_record = manifest.get('ficha_pdf') or {}
        ficha_valid = ficha_record.get('status') == 'downloaded' and self.object_store.verify(
            ficha_record.get('sha256'), ficha_record.get('size_bytes'))
        if parameters.get('download_ficha_pdf') and not ficha_valid and not (
                ficha_record.get('status') in {'unavailable', 'not_applicable'}):
            manifest['ficha_pdf'] = self._acquire_call_pdf(number, detail, parameters.get('vpd'))
        elif not parameters.get('download_ficha_pdf'):
            manifest['ficha_pdf'] = self._resource_record('not_requested', 'convocatorias/pdf',
                {'id': detail.get('id'), 'vpd': parameters.get('vpd')},
                resource_type='convocatoria_ficha_pdf')
        manifest['documents'] = [asdict(result) for result in updated]
        manifest['coverage'] = self._coverage(detail, updated, manifest.get('zip'),
            manifest.get('ficha_pdf'), number=number, vpd=parameters.get('vpd'))
        self._record(number, capture_id, manifest)
        self._update_corpus(number, capture_id, manifest)
        self._discard_state(self.directory / 'calls' / str(number) / f'{capture_id}.state.json')
        return manifest

    def _latest_document(self, number, document_id):
        folder = self.directory / "calls" / str(number)
        try:
            manifests = sorted(folder.glob("*.json"), reverse=True)
        except OSError:
            return None
        for path in manifests:
            if path.name.endswith(".detail.json"):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            for item in data.get("documents", []):
                if str(item.get("document", {}).get("id")) == document_id and item.get("sha256"):
                    return item
        return None

    @staticmethod
    def _resource_record(status, endpoint, parameters, **details):
        return {'status': status, 'origin': {'operation': f'GET /{endpoint}',
                'endpoint': f'/{endpoint}', 'parameters': parameters}, **details}

    def _acquire_zip(self, number, vpd, *, document_results=()):
        endpoint, params = 'convocatorias/zip', {'id': str(number), 'vpd': vpd}
        if not isinstance(vpd, str) or not vpd.strip():
            return self._resource_record('unavailable', endpoint, params,
                resource_type='convocatoria_zip', reason='missing_required_parameter:vpd')
        stored = None
        entries = []
        try:
            payload = self.client.download_documents(number, vpd=vpd)
            stored = self.object_store.put([payload])
            path = self.directory / stored['path']
            total, matched_entries, unmatched_entries = 0, [], 0
            indexed_matches = {}
            with zipfile.ZipFile(path) as archive:
                infos = archive.infolist()
                if len(infos) > self.max_zip_entries:
                    raise ValueError('demasiadas entradas ZIP')
                for info in infos:
                    entry = {'name': info.filename, 'size_bytes': info.file_size, 'crc': info.CRC,
                             'sha256': None, 'equivalence': {'status': 'not_checked',
                             'method': 'sha256', 'matches': []}}
                    entries.append(entry)
                    name = PurePosixPath(info.filename)
                    if (name.is_absolute() or '..' in name.parts or '\\' in info.filename
                            or (name.parts and name.parts[0].endswith(':')) or info.flag_bits & 1):
                        raise ValueError(f'entrada ZIP sospechosa: {info.filename}')
                    total += info.file_size
                    if total > self.max_zip_uncompressed_bytes:
                        raise ValueError('expansión ZIP superior al límite')
                bad = archive.testzip()
                if bad:
                    raise ValueError(f'CRC ZIP incorrecto: {bad}')
                for info, entry in zip(infos, entries):
                    if info.is_dir():
                        entry['equivalence']['status'] = 'not_applicable'
                        continue
                    digest = hashlib.sha256()
                    with archive.open(info) as stream:
                        for block in iter(lambda: stream.read(64 * 1024), b''):
                            digest.update(block)
                    entry_sha = digest.hexdigest()
                    matches = self._matching_documents(entry_sha, document_results,
                                                       indexed_matches)
                    equivalence_status = 'exact_match' if matches else 'no_exact_match_found'
                    entry['sha256'] = entry_sha
                    entry['equivalence'] = {'status': equivalence_status,
                                            'method': 'sha256', 'matches': matches}
                    if matches:
                        matched_entries.append({'name': info.filename, 'sha256': entry_sha,
                                                'matches': matches})
                    else:
                        unmatched_entries += 1
            return self._resource_record('downloaded', endpoint, params,
                resource_type='convocatoria_zip', **stored, entries=entries,
                equivalence={'status': 'checked_exact_hash', 'matched_entry_count': len(matched_entries),
                             'unmatched_entry_count': unmatched_entries,
                             'matches': matched_entries},
                matching_declared_documents=matched_entries,
                note='La coincidencia SHA-256 prueba identidad binaria; no establece procedencia normativa ni equivalencia semántica.')
        except (HTTPError, NetworkError, DownloadTooLarge, ObjectTooLarge, OSError,
                ValueError, zipfile.BadZipFile) as exc:
            details = {'resource_type': 'convocatoria_zip', 'error': f'{type(exc).__name__}: {exc}',
                       'entries': entries, 'equivalence': {'status': 'not_checked', 'matches': []}}
            if stored:
                details.update(stored, path=stored['path'])
            return self._resource_record('failed', endpoint, params, **details)

    def _matching_documents(self, sha256, document_results, indexed_cache):
        matches, seen = [], set()
        for result in document_results:
            if isinstance(result, dict):
                status, result_sha = result.get('status'), result.get('sha256')
                document = result.get('document') or {}
            else:
                status, result_sha = getattr(result, 'status', None), getattr(result, 'sha256', None)
                document = getattr(result, 'document', {}) or {}
            if status not in {'downloaded', 'reused'} or result_sha != sha256:
                continue
            key = ('current', str(document.get('id')))
            if key not in seen:
                matches.append({'source': 'bdns', 'relation': 'convocatoria_documento',
                                'document_identifier': document.get('id'), 'match_scope': 'current_capture'})
                seen.add(key)
        if self.corpus_index is not None and sha256 not in indexed_cache:
            with self.corpus_index.connect() as db:
                rows = db.execute('''SELECT d.source,d.reference,r.source_id,r.capture_id,r.relation,
                        o.size_bytes,o.sha256
                    FROM contents c JOIN document_observations o ON o.sha256=c.sha256
                    JOIN documents d ON d.id=o.document_id
                    JOIN relations r ON r.document_id=d.id AND r.capture_id=o.capture_id
                    WHERE c.sha256=? AND c.verified=1 AND o.status IN ('downloaded','reused')
                      AND r.relation='convocatoria_documento'
                    ORDER BY d.source,r.source_id,r.capture_id,d.reference''', (sha256,)).fetchall()
            indexed_cache[sha256] = [dict(row) for row in rows
                if self.object_store.verify(sha256, row['size_bytes'])]
        for row in indexed_cache.get(sha256, []):
            key = (row['source'], row['source_id'], row['capture_id'], row['reference'])
            if key not in seen:
                matches.append({'source': row['source'], 'source_id': row['source_id'],
                                'capture_id': row['capture_id'], 'reference': row['reference'],
                                'relation': row['relation'], 'match_scope': 'indexed_corpus'})
                seen.add(key)
        return matches

    def _acquire_call_pdf(self, number, call, vpd):
        endpoint = 'convocatorias/pdf'
        raw_id = call.get('id') if isinstance(call, dict) else None
        call_id = raw_id if type(raw_id) is int else (
            int(raw_id) if type(raw_id) is float and raw_id.is_integer() else None)
        params = {'id': call_id if call_id is not None else raw_id, 'vpd': vpd}
        if call_id is None or not isinstance(vpd, str) or not vpd.strip():
            missing = 'id' if call_id is None else 'vpd'
            return self._resource_record('unavailable', endpoint, params,
                resource_type='convocatoria_ficha_pdf',
                reason=f'missing_required_parameter:{missing}')
        stored = None
        try:
            payload = self.client.download_call_pdf(call_id, vpd=vpd)
            stored = self.object_store.put([payload])
            is_pdf = payload.startswith(b'%PDF-')
            if not is_pdf:
                return self._resource_record('failed', endpoint, params,
                    resource_type='convocatoria_ficha_pdf', **stored,
                    error='La respuesta no comienza con la firma PDF esperada.')
            return self._resource_record('downloaded', endpoint, params,
                resource_type='convocatoria_ficha_pdf', **stored,
                media_type='application/pdf', pdf_signature_valid=True)
        except (HTTPError, NetworkError, DownloadTooLarge, ObjectTooLarge, OSError, ValueError) as exc:
            details = {'resource_type': 'convocatoria_ficha_pdf', 'error': f'{type(exc).__name__}: {exc}'}
            if stored:
                details.update(stored, path=stored['path'])
            return self._resource_record('failed', endpoint, params, **details)

    @staticmethod
    def _coverage(call, results, zip_record, ficha_record=None, *, number=None, vpd=None):
        docs = call.get("documentos", []) if isinstance(call.get("documentos", []), list) else []
        announcements = call.get("anuncios", []) if isinstance(call.get("anuncios", []), list) else []
        zip_status = zip_record.get("status") if zip_record else "not_requested"
        ficha_status = ficha_record.get('status') if ficha_record else 'not_requested'
        incomplete = any(r.status in {"failed", "inconsistent", "pending", "skipped"} for r in results)
        incomplete = incomplete or zip_status in {"failed", "unavailable", "skipped"}
        incomplete = incomplete or ficha_status in {'failed', 'unavailable', 'skipped'}
        docs_status = ('not_applicable' if not docs else
                       'completed' if all(r.status in {'downloaded', 'reused'} for r in results)
                       else 'partial')
        resource_coverage_status = ('completed'
            if docs_status in {'completed', 'not_applicable'}
            and zip_status in {'downloaded', 'not_applicable'}
            and ficha_status in {'downloaded', 'not_applicable'}
            else 'partial')
        external_references = []
        if call.get('urlBasesReguladoras'):
            external_references.append({'relation': 'bases_reguladoras',
                'url': call.get('urlBasesReguladoras'), 'resolved': False})
        external_references.extend({'relation': 'anuncio', 'announcement': item, 'resolved': False}
            for item in announcements)
        return {
            "declared_count": len(docs), "downloaded_count": sum(r.status == "downloaded" for r in results),
            "reused_count": sum(r.status == "reused" for r in results),
            "failed": [asdict(r) for r in results if r.status == "failed"],
            "inconsistent": [asdict(r) for r in results if r.status == "inconsistent"],
            "pending": [asdict(r) for r in results if r.status in {"pending", "skipped"}],
            "technical_status": "partial" if incomplete else "completed",
            "announcements_count": len(announcements), "announcement_records": announcements,
            "normative_references": {"description": call.get("descripcionBasesReguladoras"), "url": call.get("urlBasesReguladoras"), "resolved": False},
            "zip_status": zip_status,
            "ficha_pdf_status": ficha_status,
            "zip_equivalence": zip_record.get('equivalence', {}).get('status', 'not_checked') if zip_record else 'not_checked',
            "bdns_resource_coverage": {
                'status': resource_coverage_status,
                'resources': {
                    'detail_json': {'status': 'downloaded', 'endpoint': '/convocatorias',
                                    'parameters': {'numConv': str(number) if number is not None else call.get('codigoBDNS'),
                                                   'vpd': vpd}},
                    'individual_documents': {'status': docs_status, 'declared_count': len(docs),
                                             'downloaded_count': sum(r.status == 'downloaded' for r in results),
                                             'reused_count': sum(r.status == 'reused' for r in results)},
                    'zip': zip_record or {'status': 'not_requested'},
                    'ficha_pdf': ficha_record or {'status': 'not_requested'},
                },
            },
            'normative_coverage': {'status': 'unverified',
                                   'message': 'La cobertura de recursos BDNS no demuestra cobertura normativa completa.'},
            "external_references": external_references,
            "coverage_status": "unverified",
        }

    def _update_corpus(self, number, capture_id, manifest):
        path = self.directory / "corpus.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1: data = {"version": 1, "calls": {}}
        except (FileNotFoundError, json.JSONDecodeError):
            data = {"version": 1, "calls": {}}
        entries = data.setdefault("calls", {}).setdefault(str(number), [])
        entry = {"capture_id": capture_id, "captured_at": manifest["captured_at"], "manifest": f"calls/{number}/{capture_id}.json", "coverage": manifest["coverage"]}
        for index, existing in enumerate(entries):
            if existing.get('capture_id') == capture_id:
                entries[index] = entry
                break
        else:
            entries.append(entry)
        _atomic_write(path, _json_bytes(data))

    def acquire_many(self, numbers, *, vpd=None, download_zip=False, download_ficha_pdf=False):
        """Adquiere solo los números explícitamente proporcionados."""
        return [self.acquire(number, vpd=vpd, download_zip=download_zip,
                             download_ficha_pdf=download_ficha_pdf) for number in numbers]
