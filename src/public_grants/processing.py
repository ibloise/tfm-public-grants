"""Representaciones derivadas del corpus; nunca altera los recursos adquiridos."""
from __future__ import annotations

from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from .corpus import CorpusIndex, ObjectStore


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _strip_html(value):
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def normalize_json(value):
    """Crea una vista sin etiquetas HTML; el valor recibido no se modifica."""
    if isinstance(value, dict):
        return {key: normalize_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_json(item) for item in value]
    if isinstance(value, str) and re.search(r"</?[A-Za-z][^>]*>", value):
        return _strip_html(value)
    return value


def _write_atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.tmp-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_json(path, value):
    data = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')
    _write_atomic(path, data)
    return hashlib.sha256(data).hexdigest()


def _hash_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(64 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


class DocumentProcessingService:
    """Procesa capturas locales y guarda salidas en ``derived/``."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.index = CorpusIndex(directory)
        self.store = ObjectStore(directory)

    def process_call(self, source, source_id, *, capture_id=None):
        with self.index.connect() as db:
            if capture_id:
                capture = db.execute('SELECT * FROM captures WHERE id=? AND source=? AND source_id=?',
                                     (capture_id, source, str(source_id))).fetchone()
            else:
                capture = db.execute('SELECT * FROM captures WHERE source=? AND source_id=? ORDER BY captured_at DESC,id DESC LIMIT 1',
                                     (source, str(source_id))).fetchone()
            if not capture:
                raise ValueError(f'No existe captura local para {source}:{source_id}')
            docs = db.execute('''SELECT d.reference,d.metadata_json,o.status,o.sha256,o.size_bytes,o.path,
                    o.metadata_json AS observation_metadata,r.relation
                FROM relations r JOIN documents d ON d.id=r.document_id
                LEFT JOIN document_observations o ON o.document_id=d.id AND o.capture_id=r.capture_id
                WHERE r.capture_id=? ORDER BY d.id''', (capture['id'],)).fetchall()
        raw = json.loads(capture['raw_json'])
        safe_id = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(source_id)).strip('._') or 'identificador'
        folder = self.directory / 'derived' / source / safe_id / str(capture['id'])
        raw_bytes = capture['raw_json'].encode('utf-8')
        original_ref = {'type': 'api_json', 'capture_id': capture['id'],
                        'sha256': hashlib.sha256(raw_bytes).hexdigest(),
                        'path': f"index.sqlite3#captures/{capture['id']}/raw_json"}
        manifest_json = json.loads(capture['manifest_json']) if capture['manifest_json'] else {}
        detail_path = manifest_json.get('detail_path')
        if detail_path:
            original = self.directory / detail_path
            if original.is_file():
                original_ref.update(path=detail_path, sha256=_hash_file(original))
        normalized_path = folder / 'normalized.json'
        normalized_hash = _write_json(normalized_path, normalize_json(raw))
        items = [{'kind': 'normalized_json', 'path': normalized_path.relative_to(self.directory).as_posix(),
                  'sha256': normalized_hash, 'derived_from': original_ref}]
        failures = []
        for row in docs:
            path, sha = row['path'], row['sha256']
            name = str(row['reference'])
            suffix = Path(name.split('?', 1)[0]).suffix.lower()
            metadata = json.loads(row['metadata_json'] or '{}')
            suffix = suffix or Path(str(metadata.get('nombre', metadata.get('name', '')))).suffix.lower()
            if suffix not in {'.pdf', '.docx'} or row['status'] not in {'downloaded', 'reused'} or not path or not sha:
                continue
            source_path = self.directory / path
            entry = {'kind': 'docling', 'source_path': path, 'source_sha256': sha,
                     'reference': name, 'relation': row['relation'], 'outputs': []}
            try:
                if not self.store.verify(sha, row['size_bytes']) or not source_path.is_file():
                    raise ValueError('El objeto original no supera la verificación SHA-256/tamaño')
                converter = self._converter()
                result = converter.convert(str(source_path))
                document = result.document
                safe_name = hashlib.sha256(name.encode('utf-8')).hexdigest()[:16]
                json_path = folder / 'documents' / f'{safe_name}.docling.json'
                md_path = folder / 'documents' / f'{safe_name}.md'
                json_hash = _write_json(json_path, document.export_to_dict())
                markdown = document.export_to_markdown()
                if not isinstance(markdown, str):
                    markdown = str(markdown)
                md_bytes = markdown.encode('utf-8')
                _write_atomic(md_path, md_bytes)
                entry['outputs'] = [
                    {'kind': 'docling_json', 'path': json_path.relative_to(self.directory).as_posix(), 'sha256': json_hash},
                    {'kind': 'markdown', 'path': md_path.relative_to(self.directory).as_posix(),
                     'sha256': hashlib.sha256(md_bytes).hexdigest()},
                ]
            except Exception as exc:
                entry['status'] = 'failed'
                entry['error'] = f'{type(exc).__name__}: {exc}'
                failures.append(entry['error'])
            else:
                entry['status'] = 'completed'
            items.append(entry)
        manifest = {
            'version': 1, 'source': source, 'source_id': str(source_id), 'capture_id': capture['id'],
            'captured_at': capture['captured_at'], 'processed_at': datetime.now(timezone.utc).isoformat(),
            'status': 'partial' if failures else 'completed', 'original': original_ref,
            'representations': items, 'errors': failures,
            'provenance_note': 'Las salidas derivadas no sustituyen ni corrigen el JSON de API ni los documentos oficiales.',
        }
        manifest_path = folder / 'manifest.json'
        manifest['manifest_path'] = manifest_path.relative_to(self.directory).as_posix()
        _write_json(manifest_path, manifest)
        return manifest

    @staticmethod
    def _converter():
        try:
            from docling.document_converter import DocumentConverter
        except ImportError as exc:
            raise RuntimeError("Docling no está instalado; instale public-grants[documents]") from exc
        return DocumentConverter()

    def process(self, source, identifiers, *, capture_id=None):
        results = []
        for identifier in identifiers:
            try:
                results.append(self.process_call(source, identifier, capture_id=capture_id))
            except Exception as exc:
                results.append({'source': source, 'source_id': str(identifier), 'status': 'failed',
                                'error': f'{type(exc).__name__}: {exc}'})
        return {'status': 'completed' if all(item['status'] == 'completed' for item in results) else 'partial',
                'results': results}
