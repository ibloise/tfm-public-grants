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


class BDNSAcquirer:
    """Guarda capturas inmutables, relaciones y objetos binarios por SHA-256.

    ``client`` debe ser un BDNSClient. Cada llamada a ``acquire`` crea una
    captura nueva; los objetos ya íntegros se reutilizan sin petición HTTP.
    """

    def __init__(self, client, *, directory: str | Path, max_zip_entries=500,
                 max_zip_uncompressed_bytes=100 * 1024 * 1024):
        self.client, self.directory = client, Path(directory)
        self.max_zip_entries = max_zip_entries
        self.max_zip_uncompressed_bytes = max_zip_uncompressed_bytes

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def _object_path(self, digest):
        return self.directory / "objects" / digest[:2] / digest

    def _verified(self, digest, size):
        if not isinstance(digest, str) or len(digest) != 64:
            return False
        path = self._object_path(digest)
        try:
            h, n = hashlib.sha256(), 0
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    h.update(chunk); n += len(chunk)
            return n == size and h.hexdigest() == digest
        except OSError:
            return False

    def _store_stream(self, chunks):
        objects = self.directory / "objects"
        objects.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".partial-", dir=objects)
        digest, size = hashlib.sha256(), 0
        try:
            with os.fdopen(fd, "wb") as stream:
                for chunk in chunks:
                    stream.write(chunk); digest.update(chunk); size += len(chunk)
                stream.flush(); os.fsync(stream.fileno())
            hexdigest = digest.hexdigest()
            target = self._object_path(hexdigest)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if not self._verified(hexdigest, size):
                    os.replace(name, target)
                else:
                    os.unlink(name)
            else:
                os.replace(name, target)
            return hexdigest, size, target
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _record(self, number, capture_id, manifest):
        path = self.directory / "calls" / str(number) / f"{capture_id}.json"
        _atomic_write(path, _json_bytes(manifest))
        return path

    def acquire(self, number, *, vpd=None, download_zip=False):
        """Adquiere una convocatoria; los fallos por documento no abortan el lote."""
        started = self._now()
        call = self.client.get_call(str(number), vpd=vpd)
        capture_id = started.replace(":", "").replace("-", "").replace("+00:00", "Z").replace(".", "")
        raw_path = self.directory / "calls" / str(number) / f"{capture_id}.detail.json"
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
                reliable_size = type(expected) is int and expected >= 0
                if prior and self._verified(prior.get("sha256"), prior.get("size_bytes")) and (not reliable_size or prior["size_bytes"] == expected):
                    result = BDNSDocumentResult(item, "reused", prior["sha256"], prior["size_bytes"], str(self._object_path(prior["sha256"]).relative_to(self.directory)))
                else:
                    digest, size, path = self._store_stream(self.client.iter_bytes("convocatorias/documentos", params={"idDocumento": item["id"]}))
                    if reliable_size and size != expected:
                        # No publicar en manifiesto como válido una longitud contradictoria.
                        result = BDNSDocumentResult(item, "failed", digest, size, str(path.relative_to(self.directory)), f"longitud_declarada:{expected}_recibida:{size}")
                    else:
                        result = BDNSDocumentResult(item, "downloaded", digest, size, str(path.relative_to(self.directory)))
            except (HTTPError, NetworkError, DownloadTooLarge, OSError, ValueError) as exc:
                result = BDNSDocumentResult(item, "failed", error=f"{type(exc).__name__}: {exc}")
            seen_ids[key] = result
            results.append(result)

        zip_record = None
        if download_zip:
            zip_record = self._acquire_zip(number, vpd)
        manifest = {
            "version": 1, "capture_id": capture_id, "captured_at": started,
            "number": str(number), "parameters": {"numConv": str(number), "vpd": vpd},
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
            digest, size, path = self._store_stream(self.client.iter_bytes("convocatorias/zip", params={"id": str(number), "vpd": vpd}))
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
        except (HTTPError, NetworkError, DownloadTooLarge, OSError, ValueError, zipfile.BadZipFile) as exc:
            return {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}

    @staticmethod
    def _coverage(call, results, zip_record):
        docs = call.get("documentos", []) if isinstance(call.get("documentos", []), list) else []
        announcements = call.get("anuncios", []) if isinstance(call.get("anuncios", []), list) else []
        return {
            "declared_count": len(docs), "downloaded_count": sum(r.status == "downloaded" for r in results),
            "reused_count": sum(r.status == "reused" for r in results),
            "failed": [asdict(r) for r in results if r.status == "failed"],
            "skipped": [asdict(r) for r in results if r.status == "skipped"],
            "announcements_count": len(announcements), "announcement_records": announcements,
            "normative_references": {"description": call.get("descripcionBasesReguladoras"), "url": call.get("urlBasesReguladoras"), "resolved": False},
            "zip_status": zip_record.get("status") if zip_record else "not_requested",
            "zip_equivalence": "unresolved" if zip_record else "not_checked",
            "unresolved_resources": ["urlBasesReguladoras"] if call.get("urlBasesReguladoras") else [],
        }

    def _update_corpus(self, number, capture_id, manifest):
        path = self.directory / "corpus.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1: data = {"version": 1, "calls": {}}
        except (FileNotFoundError, json.JSONDecodeError):
            data = {"version": 1, "calls": {}}
        data.setdefault("calls", {}).setdefault(str(number), []).append({"capture_id": capture_id, "captured_at": manifest["captured_at"], "manifest": f"calls/{number}/{capture_id}.json", "coverage": manifest["coverage"]})
        _atomic_write(path, _json_bytes(data))

    def acquire_many(self, numbers, *, vpd=None, download_zip=False):
        """Adquiere solo los números explícitamente proporcionados."""
        return [self.acquire(number, vpd=vpd, download_zip=download_zip) for number in numbers]
