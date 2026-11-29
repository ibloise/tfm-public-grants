"""Representaciones derivadas del corpus; no modifica recursos adquiridos."""
from __future__ import annotations

from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import zipfile

from .corpus import CorpusIndex, ObjectStore

REPRESENTATION_VERSION = 2
CONVERSION_CONFIG = {
    'allowed_formats': ['pdf', 'docx'],
    'pdf': {'do_ocr': False},
    'docx': 'WordFormatOption default options',
}
MIME_EXTENSIONS = {
    'application/pdf': '.pdf',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
}
SUPPORTED_EXTENSIONS = {'.pdf', '.docx'}


class _HTMLToMarkdown(HTMLParser):
    """Conversión acotada de HTML descriptivo a Markdown conservando bloques."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = []
        self.inline = []
        self.prefix = ''
        self.list_stack = []
        self.links = []
        self.table_rows = []
        self.row = None
        self.cell = None
        self.header_row = False
        self.ignored_tags = 0

    def _blank(self):
        if self.lines and self.lines[-1] != '':
            self.lines.append('')

    def _text(self):
        return ''.join(self.inline).strip()

    def _flush(self):
        value = re.sub(r'[\t\r\f\v \xa0]+', ' ', self._text())
        if value:
            self.lines.append(self.prefix + value)
        self.inline.clear()
        self.prefix = ''

    def _append(self, value):
        if self.cell is not None:
            self.cell.append(value)
        else:
            self.inline.append(value)

    def handle_starttag(self, tag, attrs):
        if tag in {'style', 'script'}:
            self.ignored_tags += 1
            return
        if self.ignored_tags:
            return
        attrs = dict(attrs)
        if self.cell is not None and tag in {'p', 'div', 'br'}:
            self._append(' ')
            return
        if self.cell is not None and tag not in {'strong', 'b', 'em', 'i', 'a'}:
            return
        if tag in {'p', 'div', 'section', 'article', 'blockquote'}:
            self._flush()
            self._blank()
        elif re.fullmatch(r'h[1-6]', tag):
            self._flush()
            self._blank()
            self.prefix = '#' * int(tag[1]) + ' '
        elif tag in {'ul', 'ol'}:
            self._flush()
            self._blank()
            self.list_stack.append({'tag': tag, 'n': int(attrs.get('start', 1) or 1)})
        elif tag == 'li':
            self._flush()
            depth = max(0, len(self.list_stack) - 1)
            current = self.list_stack[-1] if self.list_stack else {'tag': 'ul', 'n': 1}
            marker = f"{current['n']}. " if current['tag'] == 'ol' else '- '
            if current['tag'] == 'ol':
                current['n'] += 1
            self.prefix = '  ' * depth + marker
        elif tag == 'br':
            self._flush()
        elif tag == 'a':
            href = attrs.get('href')
            self.links.append(href)
            if href:
                self._append('[')
        elif tag in {'strong', 'b'}:
            self._append('**')
        elif tag in {'em', 'i'}:
            self._append('*')
        elif tag == 'table':
            self._flush()
            self._blank()
            self.table_rows = []
            self.header_row = False
        elif tag == 'tr':
            self.row = []
            self.header_row = False
        elif tag in {'td', 'th'} and self.row is not None:
            self.cell = []
            if tag == 'th':
                self.header_row = True

    def handle_endtag(self, tag):
        if tag in {'style', 'script'} and self.ignored_tags:
            self.ignored_tags -= 1
            return
        if self.ignored_tags:
            return
        if tag == 'a' and self.links:
            href = self.links.pop()
            if href:
                self._append(f']({href})')
        elif tag in {'strong', 'b'}:
            self._append('**')
        elif tag in {'em', 'i'}:
            self._append('*')
        elif tag in {'td', 'th'} and self.cell is not None and self.row is not None:
            self.row.append(re.sub(r'\s+', ' ', ''.join(self.cell)).strip().replace('|', r'\|'))
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            cells = self.row
            self.table_rows.append((cells, self.header_row))
            self.row = None
        elif tag == 'table':
            self._flush()
            for index, (cells, header) in enumerate(self.table_rows):
                self.lines.append('| ' + ' | '.join(cells) + ' |')
                if index == 0 and header:
                    self.lines.append('| ' + ' | '.join('---' for _ in cells) + ' |')
            self.table_rows = []
        elif tag in {'ul', 'ol'}:
            self._flush()
            if self.list_stack:
                self.list_stack.pop()
            self._blank()
        elif tag in {'p', 'div', 'section', 'article', 'blockquote', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
            self._flush()

    def handle_data(self, data):
        if not self.ignored_tags:
            self._append(data)

    def text(self):
        self._flush()
        # Empty blocks and redundant whitespace do not add information.
        compact = []
        for line in self.lines:
            line = line.rstrip()
            if line:
                compact.append(line)
            elif compact and compact[-1] != '':
                compact.append('')
        return '\n'.join(compact).strip()


def _strip_html(value):
    parser = _HTMLToMarkdown()
    parser.feed(value)
    parser.close()
    return parser.text()


def normalize_json(value):
    """Crea una vista HTML→Markdown sin alterar claves ni valores originales."""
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


def _extension_from_metadata(metadata):
    # MIME is the strongest signal; otherwise use common original-name fields.
    for key in ('mimeType', 'mime_type', 'contentType', 'content_type', 'tipoMime', 'format', 'formato'):
        mime = str(metadata.get(key, '')).split(';', 1)[0].strip().lower()
        if mime in MIME_EXTENSIONS:
            return MIME_EXTENSIONS[mime]
        if mime and '/' in mime:
            if mime not in {'application/octet-stream', 'binary/octet-stream'}:
                return '.unsupported-mime'
    for key in ('nombreFic', 'nombreFichero', 'nombreArchivo', 'fileName', 'filename', 'nombre', 'name'):
        suffix = Path(str(metadata.get(key, '')).split('?', 1)[0]).suffix.lower()
        if suffix:
            return suffix
    return None


def _detect_extension(path, metadata):
    extension = _extension_from_metadata(metadata)
    if extension:
        return extension
    # If a filename explicitly declares an unsupported format, do not sniff it
    # into a supported format (e.g. a ZIP bundle that happens to contain DOCX).
    for key in ('nombreFic', 'nombreFichero', 'nombreArchivo', 'fileName', 'filename', 'nombre', 'name'):
        suffix = Path(str(metadata.get(key, '')).split('?', 1)[0]).suffix.lower()
        if suffix:
            return suffix
    if Path(str(metadata.get('_reference', '')).split('?', 1)[0]).suffix:
        return Path(str(metadata['_reference']).split('?', 1)[0]).suffix.lower()
    with path.open('rb') as stream:
        header = stream.read(8)
    if header.startswith(b'%PDF-'):
        return '.pdf'
    if zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
            if '[Content_Types].xml' in names and 'word/document.xml' in names:
                return '.docx'
        except (OSError, zipfile.BadZipFile):
            pass
    return None


def _docling_version():
    return importlib.metadata.version('docling')


def _identity(sha256, version, config):
    identity = {'sha256': sha256, 'docling_version': version,
                'configuration': config, 'representation_version': REPRESENTATION_VERSION}
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest(), identity


class DocumentProcessingService:
    """Procesa capturas locales y mantiene conversiones reutilizables por contenido."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.index = CorpusIndex(directory)
        self.store = ObjectStore(directory)
        self._converter_instance = None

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
            docs = db.execute('''SELECT d.id AS document_id,d.reference,d.metadata_json,o.status,o.sha256,o.size_bytes,o.path,
                    o.metadata_json AS observation_metadata,r.relation
                FROM relations r JOIN documents d ON d.id=r.document_id
                LEFT JOIN document_observations o ON o.document_id=d.id AND o.capture_id=r.capture_id
                WHERE r.capture_id=? ORDER BY d.id''', (capture['id'],)).fetchall()
        raw = json.loads(capture['raw_json'])
        safe_id = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(source_id)).strip('._') or 'identificador'
        folder = self.directory / 'derived' / 'calls' / source / safe_id / str(capture['id'])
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
        entries = [{'document_id': None, 'reference': original_ref['path'], 'relation': 'api_json_original',
                    'acquisition_status': 'captured', 'processing_status': 'normalized',
                    'sha256': original_ref['sha256'], 'representations': [
                        {'kind': 'normalized_json', 'path': normalized_path.relative_to(self.directory).as_posix(),
                         'sha256': normalized_hash}], 'omission_reason': None, 'error': None}]
        for row in docs:
            entries.append(self._process_document(row))
        failures = [item for item in entries if item['processing_status'] in {'failed', 'partial'}]
        pending = [item for item in entries if item['processing_status'] in {'pending', 'not_processed'}]
        global_status = 'failed' if failures and len(failures) == len(entries) else (
            'partial' if failures or pending else 'completed')
        manifest = {
            'version': 2, 'source': source, 'source_id': str(source_id), 'capture_id': capture['id'],
            'captured_at': capture['captured_at'], 'processed_at': datetime.now(timezone.utc).isoformat(),
            'status': global_status, 'processing_status': global_status,
            'original': original_ref, 'documents': entries,
            'provenance_note': 'Las salidas derivadas no sustituyen ni corrigen el JSON de API ni los documentos oficiales.',
        }
        manifest_path = folder / 'manifest.json'
        manifest['manifest_path'] = manifest_path.relative_to(self.directory).as_posix()
        _write_json(manifest_path, manifest)
        if source == 'sedia':
            # La consolidación es local y conserva las páginas API originales aparte.
            from .sedia_reconciliation import reconcile_sedia
            reconciled = reconcile_sedia(self.directory, source_id=source_id, capture_id=capture['id'])
            capture_result = next((item for item in reconciled['captures']
                                   if item['capture_id'] == capture['id']), None)
            if capture_result and capture_result.get('path'):
                normalized_entry = next(item for item in manifest['documents']
                                        if item.get('document_id') is None)
                normalized_entry['representations'] = [{
                    'kind': 'normalized_sedia_consolidated_capture',
                    'path': capture_result['path'], 'sha256': capture_result['sha256']}]
                manifest['normalization'] = {
                    'artifact_type': 'derived_sedia_consolidated_capture',
                    **{key: capture_result.get(key) for key in (
                        'status', 'total_results', 'received_results', 'unique_references',
                        'repeated_references', 'pages_consulted', 'pages_available')}}
                _write_json(manifest_path, manifest)
        return manifest

    def _process_document(self, row):
        status = row['status'] or 'unobserved'
        entry = {'document_id': row['document_id'], 'reference': row['reference'],
                 'relation': row['relation'], 'acquisition_status': status,
                 'processing_status': 'pending', 'sha256': row['sha256'],
                 'representations': [], 'omission_reason': None, 'error': None}
        if status not in {'downloaded', 'reused'}:
            entry['processing_status'] = 'pending' if status == 'pending' else 'not_processed'
            entry['omission_reason'] = ('acquisition_pending' if status == 'pending'
                                        else f'acquisition_{status}')
            return entry
        if not row['path'] or not row['sha256']:
            entry.update(processing_status='failed', error='Faltan path o SHA-256 del objeto descargado.')
            return entry
        source_path = self.directory / row['path']
        metadata = json.loads(row['metadata_json'] or '{}')
        if not self.store.verify(row['sha256'], row['size_bytes']) or not source_path.is_file():
            entry.update(processing_status='failed', error='El objeto original no supera la verificación SHA-256/tamaño.')
            return entry
        try:
            extension = _detect_extension(source_path, {**metadata, '_reference': row['reference']})
        except OSError as exc:
            entry.update(processing_status='failed', error=f'{type(exc).__name__}: {exc}')
            return entry
        if extension not in SUPPORTED_EXTENSIONS:
            entry.update(processing_status='unsupported', omission_reason='formato_no_soportado')
            entry['detected_format'] = extension
            return entry
        try:
            version = None
            started = time.monotonic()
            result = None
            version = _docling_version()
            fingerprint, identity = _identity(row['sha256'], version, CONVERSION_CONFIG)
            cache_dir = self.directory / 'derived' / 'documents' / row['sha256'] / fingerprint
            cached = self._read_valid_cache(cache_dir, identity)
            if cached:
                entry.update(processing_status='converted', cache_hit=True, detected_format=extension,
                             conversion=cached['conversion'])
                entry['representations'] = cached['representations']
                return entry
            converter = self._converter()
            # Docling detects formats from the path. Hash-named objects receive
            # a temporary suffix based on verified metadata/content inspection.
            with tempfile.TemporaryDirectory(prefix='public-grants-docling-') as temp_dir:
                input_path = Path(temp_dir) / f'input{extension}'
                shutil.copyfile(source_path, input_path)
                if _hash_file(input_path) != row['sha256']:
                    raise ValueError('La copia temporal no conserva el SHA-256 del objeto original.')
                result = converter.convert(str(input_path))
            duration = time.monotonic() - started
            conversion_status = _status_value(getattr(result, 'status', None))
            document = getattr(result, 'document', None)
            if conversion_status not in {'success', 'partial_success'} or document is None:
                raise RuntimeError(_docling_error(result) or f'Estado Docling no válido: {conversion_status}')
            doc_json = document.export_to_dict()
            markdown = document.export_to_markdown()
            md_bytes = markdown.encode('utf-8') if isinstance(markdown, str) else str(markdown).encode('utf-8')
            json_path = cache_dir / 'document.json'
            md_path = cache_dir / 'document.md'
            json_hash = _write_json(json_path, doc_json)
            _write_atomic(md_path, md_bytes)
            pages = getattr(document, 'pages', None)
            tables = getattr(document, 'tables', None)
            conversion = {
                'docling_version': version, 'configuration': CONVERSION_CONFIG,
                'input_sha256': row['sha256'], 'status': conversion_status,
                'duration_seconds': duration, 'page_count': len(pages) if pages is not None else None,
                'table_count': len(tables) if tables is not None else None,
                'partial': conversion_status == 'partial_success',
                'error': _docling_error(result),
            }
            metadata_path = cache_dir / 'metadata.json'
            _write_json(metadata_path, {'identity': identity, 'fingerprint': fingerprint,
                                        'conversion': conversion,
                                        'artifacts': {'document.json': json_hash,
                                                      'document.md': hashlib.sha256(md_bytes).hexdigest()}})
            representations = [
                {'kind': 'docling_json', 'path': json_path.relative_to(self.directory).as_posix(), 'sha256': json_hash},
                {'kind': 'markdown', 'path': md_path.relative_to(self.directory).as_posix(),
                 'sha256': hashlib.sha256(md_bytes).hexdigest()},
            ]
            entry.update(processing_status='partial' if conversion['partial'] else 'converted',
                         cache_hit=False, detected_format=extension, conversion=conversion,
                         representations=representations)
            if conversion['partial']:
                entry['error'] = conversion['error'] or 'Docling devolvió una conversión parcial.'
            return entry
        except Exception as exc:
            message = _docling_error(result) if result is not None else None
            message = message or f'{type(exc).__name__}: {exc}'
            entry.update(processing_status='failed', error=message, conversion={
                'docling_version': version, 'configuration': CONVERSION_CONFIG,
                'input_sha256': row['sha256'], 'status': 'failure',
                'duration_seconds': time.monotonic() - started,
                'page_count': None, 'table_count': None, 'partial': False, 'error': message,
            })
            return entry

    def _read_valid_cache(self, cache_dir, identity):
        try:
            metadata = json.loads((cache_dir / 'metadata.json').read_text(encoding='utf-8'))
            if metadata.get('identity') != identity or metadata.get('conversion', {}).get('status') != 'success':
                return None
            json_path, md_path = cache_dir / 'document.json', cache_dir / 'document.md'
            artifacts = metadata['artifacts']
            if _hash_file(json_path) != artifacts.get('document.json') or _hash_file(md_path) != artifacts.get('document.md'):
                return None
            representations = [
                {'kind': 'docling_json', 'path': json_path.relative_to(self.directory).as_posix(), 'sha256': artifacts['document.json']},
                {'kind': 'markdown', 'path': md_path.relative_to(self.directory).as_posix(), 'sha256': artifacts['document.md']},
            ]
            return {'conversion': metadata['conversion'], 'representations': representations}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _converter(self):
        if self._converter_instance is None:
            try:
                from docling.document_converter import DocumentConverter
            except ImportError as exc:
                raise RuntimeError("Docling no está instalado; instale public-grants[documents]") from exc
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions
            from docling.document_converter import PdfFormatOption, WordFormatOption
            pdf_options = PdfPipelineOptions()
            pdf_options.do_ocr = False
            self._converter_instance = DocumentConverter(
                allowed_formats=[InputFormat.PDF, InputFormat.DOCX],
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_options),
                    InputFormat.DOCX: WordFormatOption(),
                },
            )
        return self._converter_instance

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


def _status_value(status):
    return str(getattr(status, 'value', status) or '').lower().rsplit('.', 1)[-1]


def _docling_error(result):
    errors = getattr(result, 'errors', None) or []
    messages = [getattr(error, 'error_message', str(error)) for error in errors]
    return '; '.join(messages) if messages else None
