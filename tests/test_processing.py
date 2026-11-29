"""Pruebas locales del procesamiento y caché documental."""
import hashlib
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from public_grants.corpus import CorpusIndex, ObjectStore
from public_grants import processing
from public_grants.processing import DocumentProcessingService


PDF = b'%PDF-1.7\ncontenido de prueba\n'
RAW = {'codigoBDNS': '123', 'descripcion': '<p>Texto original</p>'}


class FakeDocument:
    pages = [object(), object()]
    tables = [object()]

    def export_to_dict(self):
        return {'pages': [{'page_no': 1, 'bbox': [0, 0, 1, 1]}], 'tables': [{'data': 'x'}]}

    def export_to_markdown(self):
        return '# Documento\n\nTexto'


class FakeConverter:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.calls = []

    def convert(self, path):
        with open(path, 'rb') as stream:
            content = stream.read()
        self.calls.append((path, content))
        outcome = self.outcomes.pop(0) if self.outcomes else 'success'
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(status=outcome, document=FakeDocument(), errors=[])


def docx_bytes():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', '<document/>')
    return stream.getvalue()


def zip_bytes():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('notice.txt', 'no es un documento compatible')
    return stream.getvalue()


def add_call(root, source_id, capture_id, *, docs=(), raw=None):
    index = CorpusIndex(root)
    index.record_capture('bdns', source_id, capture_id, '2026-01-01T00:00:00Z', raw or RAW,
                         manifest={'detail_path': None})
    store = ObjectStore(root)
    for reference, content, metadata, status in docs:
        stored = store.put([content]) if content is not None else None
        index.record_document('bdns', source_id, capture_id, reference, 'convocatoria_documento',
                              metadata, stored, status)
    return index


def service_with_converter(root, monkeypatch, outcomes=None):
    service = DocumentProcessingService(root)
    service._converter_instance = FakeConverter(outcomes)
    monkeypatch.setattr(processing, '_docling_version', lambda: '9.8.7-test')
    return service


def test_html_to_markdown_keeps_independent_requirements_and_table_structure():
    html = ('<h2>Requisitos</h2><p>Debe cumplir <b>todos</b> los criterios.</p>'
            '<ol><li>Estar al corriente &amp; sin deudas.</li><li>No incurrir en prohibiciones.</li></ol>'
            '<ul><li>Presentar memoria</li><li>Aportar presupuesto</li></ul>'
            '<table><tr><th>Requisito</th><th>Documento</th></tr>'
            '<tr><td>Representación</td><td><a href="https://example.test/poder">Poder</a></td></tr>'
            '<tr><td>Plazo</td><td>Antes del 30/06</td></tr></table>')
    text = processing._strip_html(html)
    assert '## Requisitos' in text
    assert 'Debe cumplir **todos** los criterios.\n\n1.' in text
    assert '1. Estar al corriente & sin deudas.' in text
    assert '2. No incurrir en prohibiciones.' in text
    assert '- Presentar memoria' in text and '- Aportar presupuesto' in text
    assert '| Requisito | Documento |' in text and '| Representación | [Poder](https://example.test/poder) |' in text
    assert 'Antes del 30/06' in text
    assert '<script>' not in processing._strip_html('<p>Visible</p><script>alert(1)</script>')


def test_normalization_preserves_shape_and_does_not_change_original(tmp_path):
    original = {'detalle': '<p>Uno</p><p>Dos</p>', 'lista': ['<ul><li>A</li><li>B</li></ul>'], 'id': 123}
    before = json.dumps(original, ensure_ascii=False)
    add_call(tmp_path, '123', 'capture-1', raw=original)
    result = DocumentProcessingService(tmp_path).process_call('bdns', '123')
    normalized_path = tmp_path / result['documents'][0]['representations'][0]['path']
    normalized = json.loads(normalized_path.read_text(encoding='utf-8'))
    assert normalized.keys() == original.keys()
    assert normalized['lista'][0] == '- A\n- B'
    assert json.dumps(original, ensure_ascii=False) == before
    with CorpusIndex(tmp_path).connect() as db:
        captured = json.loads(db.execute('SELECT raw_json FROM captures WHERE id=?', ('capture-1',)).fetchone()[0])
    assert captured == original


@pytest.mark.parametrize(('content', 'expected'), [(PDF, '.pdf'), (docx_bytes(), '.docx')])
def test_detects_pdf_and_docx_without_extension(tmp_path, content, expected):
    path = tmp_path / hashlib.sha256(content).hexdigest()
    path.write_bytes(content)
    assert processing._detect_extension(path, {}) == expected


@pytest.mark.parametrize(('content', 'expected'), [
    (b'{"json": true}', None), (zip_bytes(), None), (b'unknown format', None),
])
def test_unsupported_files_are_not_sent_to_docling_and_remain_in_manifest(tmp_path, monkeypatch, content, expected):
    add_call(tmp_path, '123', 'capture-1', docs=[('opaque', content, {}, 'downloaded')])
    service = service_with_converter(tmp_path, monkeypatch)
    manifest = service.process_call('bdns', '123')
    doc = next(item for item in manifest['documents'] if item['document_id'] is not None)
    assert doc['processing_status'] == 'unsupported'
    assert doc['detected_format'] == expected
    assert service._converter_instance.calls == []


def test_reliable_unsupported_mime_overrides_filename(tmp_path, monkeypatch):
    add_call(tmp_path, '123', 'capture-1', docs=[
        ('notice.pdf', PDF, {'nombreFic': 'notice.pdf', 'mimeType': 'application/zip'}, 'downloaded'),
    ])
    service = service_with_converter(tmp_path, monkeypatch)
    manifest = service.process_call('bdns', '123')
    entry = next(item for item in manifest['documents'] if item['document_id'] is not None)
    assert entry['processing_status'] == 'unsupported'
    assert service._converter_instance.calls == []


def test_manifest_includes_pending_failed_and_unsupported_documents(tmp_path, monkeypatch):
    add_call(tmp_path, '123', 'capture-1', docs=[
        ('pending.pdf', None, {'nombreFic': 'pending.pdf'}, 'pending'),
        ('failed.pdf', None, {'nombreFic': 'failed.pdf'}, 'failed'),
        ('bundle.zip', b'PK\x03\x04not-docx', {'nombreFic': 'bundle.zip'}, 'downloaded'),
    ])
    manifest = service_with_converter(tmp_path, monkeypatch).process_call('bdns', '123')
    entries = {item['reference']: item for item in manifest['documents'] if item['document_id'] is not None}
    assert entries['pending.pdf']['processing_status'] == 'pending'
    assert entries['failed.pdf']['processing_status'] == 'not_processed'
    assert entries['bundle.zip']['processing_status'] == 'unsupported'
    assert manifest['status'] == 'partial'


def test_successful_conversion_is_reused_and_corruption_invalidates_cache(tmp_path, monkeypatch):
    add_call(tmp_path, '123', 'capture-1', docs=[('file.pdf', PDF, {'nombreFic': 'file.pdf'}, 'downloaded')])
    service = service_with_converter(tmp_path, monkeypatch)
    first = service.process_call('bdns', '123')
    entry = next(item for item in first['documents'] if item['document_id'] is not None)
    assert entry['processing_status'] == 'converted' and entry['cache_hit'] is False
    assert entry['conversion']['docling_version'] == '9.8.7-test'
    assert entry['conversion']['configuration']['pdf']['do_ocr'] is False
    assert entry['conversion']['input_sha256'] == hashlib.sha256(PDF).hexdigest()
    assert entry['conversion']['page_count'] == 2 and entry['conversion']['table_count'] == 1
    assert service._converter_instance.calls[0][0].endswith('.pdf')
    docling_json = tmp_path / entry['representations'][0]['path']
    assert json.loads(docling_json.read_text(encoding='utf-8'))['pages'][0]['bbox'] == [0, 0, 1, 1]
    second = service.process_call('bdns', '123')
    entry2 = next(item for item in second['documents'] if item['document_id'] is not None)
    assert entry2['processing_status'] == 'converted' and entry2['cache_hit'] is True
    assert len(service._converter_instance.calls) == 1
    output = tmp_path / entry['representations'][0]['path']
    output.write_text('corrupto', encoding='utf-8')
    third = service.process_call('bdns', '123')
    assert next(item for item in third['documents'] if item['document_id'] is not None)['cache_hit'] is False
    assert len(service._converter_instance.calls) == 2


def test_same_content_shared_between_calls_reuses_conversion(tmp_path, monkeypatch):
    add_call(tmp_path, '123', 'capture-1', docs=[('shared-a.pdf', PDF, {'nombreFic': 'a.pdf'}, 'downloaded')])
    add_call(tmp_path, '456', 'capture-2', docs=[('shared-b.pdf', PDF, {'nombreFic': 'b.pdf'}, 'downloaded')])
    service = service_with_converter(tmp_path, monkeypatch)
    one = service.process_call('bdns', '123')
    two = service.process_call('bdns', '456')
    first = next(item for item in one['documents'] if item['document_id'] is not None)
    second = next(item for item in two['documents'] if item['document_id'] is not None)
    assert second['cache_hit'] is True
    assert first['representations'] == second['representations']
    assert len(service._converter_instance.calls) == 1


def test_cache_identity_changes_with_version_and_configuration():
    first, _ = processing._identity('a' * 64, '1.0', {'ocr': False})
    other_version, _ = processing._identity('a' * 64, '2.0', {'ocr': False})
    other_config, _ = processing._identity('a' * 64, '1.0', {'ocr': True})
    assert len({first, other_version, other_config}) == 3


def test_docling_failure_does_not_discard_other_documents(tmp_path, monkeypatch):
    add_call(tmp_path, '123', 'capture-1', docs=[
        ('bad.pdf', PDF, {'nombreFic': 'bad.pdf'}, 'downloaded'),
        ('good.pdf', b'%PDF-1.7\ngood\n', {'nombreFic': 'good.pdf'}, 'downloaded'),
    ])
    service = service_with_converter(tmp_path, monkeypatch, [RuntimeError('fallo simulado'), 'success'])
    manifest = service.process_call('bdns', '123')
    docs = [item for item in manifest['documents'] if item['document_id'] is not None]
    assert [doc['processing_status'] for doc in docs] == ['failed', 'converted']
    assert 'fallo simulado' in docs[0]['error']
    assert manifest['status'] == 'partial'


def test_partial_docling_result_is_recorded_but_not_reused(tmp_path, monkeypatch):
    add_call(tmp_path, '123', 'capture-1', docs=[('file.pdf', PDF, {'nombreFic': 'file.pdf'}, 'downloaded')])
    service = service_with_converter(tmp_path, monkeypatch, ['partial_success', 'success'])
    first = service.process_call('bdns', '123')
    entry = next(item for item in first['documents'] if item['document_id'] is not None)
    assert entry['processing_status'] == 'partial'
    assert entry['conversion']['partial'] is True
    second = service.process_call('bdns', '123')
    assert next(item for item in second['documents'] if item['document_id'] is not None)['cache_hit'] is False
    assert len(service._converter_instance.calls) == 2


def test_missing_cache_artifact_is_reconverted(tmp_path, monkeypatch):
    add_call(tmp_path, '123', 'capture-1', docs=[('file.pdf', PDF, {'nombreFic': 'file.pdf'}, 'downloaded')])
    service = service_with_converter(tmp_path, monkeypatch)
    first = service.process_call('bdns', '123')
    entry = next(item for item in first['documents'] if item['document_id'] is not None)
    (tmp_path / entry['representations'][1]['path']).unlink()
    second = service.process_call('bdns', '123')
    assert next(item for item in second['documents'] if item['document_id'] is not None)['cache_hit'] is False
    assert len(service._converter_instance.calls) == 2
