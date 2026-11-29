"""Adquisición local, verificable y reanudable de convocatorias BDNS."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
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
                 max_zip_uncompressed_bytes=100 * 1024 * 1024):
        self.client, self.directory = client, Path(directory)
        self.object_store = object_store or ObjectStore(
            directory, max_bytes=getattr(client, 'max_download_bytes', 50 * 1024 * 1024))
        self.max_zip_entries = max_zip_entries
        self.max_zip_uncompressed_bytes = max_zip_uncompressed_bytes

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

    def acquire(self, number, *, vpd=None, download_zip=False, refresh=False):
        """Adquiere una convocatoria; los fallos por documento no abortan el lote."""
        started = self._now()
        call = self.client.get_call(str(number), vpd=vpd)
        capture_id = started.replace(":", "").replace("-", "").replace("+00:00", "Z").replace(".", "")
        raw_path = self.directory / "calls" / str(number) / f"{capture_id}.detail.json"
        state_path = self.directory / 'calls' / str(number) / f'{capture_id}.state.json'
        _atomic_write(state_path, _json_bytes({'version': 1, 'capture_id': capture_id,
                                               'captured_at': started,
                                               'parameters': {'vpd': vpd, 'download_zip': download_zip}}))
        _atomic_write(raw_path, _json_bytes(call))
        declared = call.get("documentos", [])
        if not isinstance(declared, list):
            declared = []
        results = []
        seen_ids = {}
        for item in declared:
            if not isinstance(item, dict) or item.get("id") is None:
                results.append(BDNSDocumentResult(item if isinstance(item, dict) else {"raw": item}, "skipped", error="sin_id_documento"))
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

        zip_record = None
        if download_zip:
            zip_record = self._acquire_zip(number, vpd)
        manifest = {
            "version": 2, "source": "bdns", "capture_id": capture_id, "captured_at": started,
            "number": str(number), "parameters": {"numConv": str(number), "vpd": vpd, "download_zip": download_zip},
            "detail_path": str(raw_path.relative_to(self.directory)),
            "documents_declared": declared,
            "documents": [asdict(result) for result in results],
            "announcements": call.get("anuncios", []),
            "references": {"bases_reguladoras": {"descripcion": call.get("descripcionBasesReguladoras"), "url": call.get("urlBasesReguladoras")}},
            "zip": zip_record,
            "coverage": self._coverage(call, results, zip_record),
        }
        self._record(number, capture_id, manifest)
        self._update_corpus(number, capture_id, manifest)
        self._discard_state(state_path)
        return manifest

    def latest_orphan_detail(self, number, not_before, *, vpd=None, download_zip=False):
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
            if state.get('parameters') != {'vpd': vpd, 'download_zip': download_zip}:
                continue
            return detail_path
        return None

    def resume_orphan_detail(self, number, detail_path, *, vpd=None, download_zip=False):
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
        call = json.loads(detail_path.read_text(encoding='utf-8'))
        declared = call.get('documentos', [])
        if not isinstance(declared, list):
            declared = []
        pending = [BDNSDocumentResult(item if isinstance(item, dict) else {'raw': item},
                                      'pending', error='reanudar_captura_interrumpida') for item in declared]
        zip_record = {'status': 'pending'} if download_zip else None
        manifest = {
            'version': 2, 'source': 'bdns', 'capture_id': capture_id, 'captured_at': captured_at,
            'number': str(number), 'parameters': {'numConv': str(number), 'vpd': vpd,
                                                   'download_zip': download_zip},
            'detail_path': str(detail_path.relative_to(self.directory)),
            'documents_declared': declared, 'documents': [asdict(item) for item in pending],
            'announcements': call.get('anuncios', []),
            'references': {'bases_reguladoras': {'descripcion': call.get('descripcionBasesReguladoras'),
                                                  'url': call.get('urlBasesReguladoras')}},
            'zip': zip_record, 'coverage': self._coverage(call, pending, zip_record),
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
            if not isinstance(doc, dict) or doc.get('id') is None:
                updated.append(BDNSDocumentResult(doc, 'pending', error='sin_id_documento'))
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
        zip_valid = zip_record.get('status') == 'downloaded' and self.object_store.verify(
            zip_record.get('sha256'), zip_record.get('size_bytes'))
        if manifest.get('parameters', {}).get('download_zip') and not zip_valid:
            manifest['zip'] = self._acquire_zip(number, manifest.get('parameters', {}).get('vpd'))
        manifest['coverage'] = self._coverage(detail, updated, manifest.get('zip'))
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

    def _acquire_zip(self, number, vpd):
        if vpd is None:
            return {"status": "skipped", "reason": "vpd_requerido_por_openapi"}
        try:
            digest, size, path = self._store(self.client.iter_bytes("convocatorias/zip", params={"id": str(number), "vpd": vpd}))
            entries, total = [], 0
            with zipfile.ZipFile(path) as archive:
                infos = archive.infolist()
                if len(infos) > self.max_zip_entries:
                    raise ValueError("demasiadas entradas ZIP")
                for info in infos:
                    name = PurePosixPath(info.filename)
                    if name.is_absolute() or ".." in name.parts or "\\" in info.filename or info.flag_bits & 1:
                        raise ValueError(f"entrada ZIP sospechosa: {info.filename}")
                    total += info.file_size
                    if total > self.max_zip_uncompressed_bytes:
                        raise ValueError("expansión ZIP superior al límite")
                    entries.append({"name": info.filename, "size_bytes": info.file_size, "crc": info.CRC})
                bad = archive.testzip()
                if bad:
                    raise ValueError(f"CRC ZIP incorrecto: {bad}")
            return {"status": "downloaded", "sha256": digest, "size_bytes": size, "path": str(path.relative_to(self.directory)), "entries": entries, "matching_declared_documents": None, "note": "La API no declara relación entre entradas ZIP e IDs del detalle; no se infiere equivalencia."}
        except (HTTPError, NetworkError, DownloadTooLarge, ObjectTooLarge, OSError, ValueError, zipfile.BadZipFile) as exc:
            return {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}

    @staticmethod
    def _coverage(call, results, zip_record):
        docs = call.get("documentos", []) if isinstance(call.get("documentos", []), list) else []
        announcements = call.get("anuncios", []) if isinstance(call.get("anuncios", []), list) else []
        zip_status = zip_record.get("status") if zip_record else "not_requested"
        incomplete = any(r.status in {"failed", "inconsistent", "pending", "skipped"} for r in results)
        incomplete = incomplete or zip_status in {"failed", "skipped"}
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
            "zip_equivalence": "unresolved" if zip_record else "not_checked",
            "external_references": ([{"relation": "bases_reguladoras", "url": call.get("urlBasesReguladoras"), "resolved": False}]
                                    if call.get("urlBasesReguladoras") else []),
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

    def acquire_many(self, numbers, *, vpd=None, download_zip=False):
        """Adquiere solo los números explícitamente proporcionados."""
        return [self.acquire(number, vpd=vpd, download_zip=download_zip) for number in numbers]
