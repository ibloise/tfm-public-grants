"""Recursos complementarios BDNS: ZIP, ficha y procedencia, sin red."""
from datetime import datetime, timezone
import hashlib
import io
import json
import zipfile
from types import SimpleNamespace

import httpx
import pytest

from public_grants.bdns import BDNSClient
from public_grants.bdns_acquisition import BDNSAcquirer
from public_grants.cli import main as cli_main
from public_grants.corpus import CorpusIndex, ObjectStore
from public_grants.discovery import DiscoveryPlan
from public_grants.processing import DocumentProcessingService
from public_grants.services import AcquisitionService
import public_grants.bdns as bdns_module
import public_grants.processing as processing_module
from public_grants.http import RateLimiter


PDF = b'%PDF-1.7\ncontenido oficial\n'
DETAIL = {
    'id': 781, 'codigoBDNS': '123', 'documentos': [
        {'id': 10, 'nombreFic': 'anexo.pdf', 'long': len(PDF), 'descripcion': 'Anexo'},
    ],
    'urlBasesReguladoras': 'https://outside.example/bases.pdf',
    'descripcionBasesReguladoras': 'Bases declaradas por BDNS',
    'anuncios': [{'numAnuncio': 55, 'url': 'https://outside.example/anuncio'}],
}


def make_zip(content=PDF, name='adjunto.pdf'):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(name, content)
    return buffer.getvalue()


class FakeDoclingDocument:
    pages = [object()]
    tables = []

    def export_to_dict(self):
        return {'pages': [{'page_no': 1, 'text': 'contenido oficial'}]}

    def export_to_markdown(self):
        return 'contenido oficial'


class FakeConverter:
    def __init__(self):
        self.paths = []

    def convert(self, path):
        self.paths.append(path)
        return SimpleNamespace(status='success', document=FakeDoclingDocument(), errors=[])


@pytest.fixture
def bdns_transport(monkeypatch):
    monkeypatch.setattr(bdns_module, '_SHARED_LIMITER',
                        RateLimiter(2, clock=lambda: 0, sleep=lambda _: None))
    calls = []
    state = {'detail': json.loads(json.dumps(DETAIL)), 'zip': make_zip(),
             'zip_failures': 0, 'pdf': PDF, 'pdf_status': 200}

    def handle(request):
        calls.append(request)
        path = request.url.path
        if path.endswith('/convocatorias/pdf'):
            return httpx.Response(state['pdf_status'], content=state['pdf'],
                                  headers={'Content-Type': 'application/pdf'})
        if path.endswith('/convocatorias/zip'):
            if state['zip_failures']:
                state['zip_failures'] -= 1
                return httpx.Response(503)
            return httpx.Response(200, content=state['zip'])
        if path.endswith('/convocatorias/documentos'):
            return httpx.Response(200, content=PDF)
        if path.endswith('/convocatorias'):
            return httpx.Response(200, json=state['detail'])
        return httpx.Response(404)

    client = BDNSClient(transport=httpx.MockTransport(handle), max_retries=0)
    yield client, calls, state
    client.close()


def plan(vpd='GE'):
    return DiscoveryPlan('bdns', {'identifiers': ['123'], 'vpd': vpd},
                         [{'source_id': '123', 'order': 1}], '2026-11-29T00:00:00Z', [])


def test_service_indexes_individual_zip_ficha_and_external_references(tmp_path, bdns_transport,
                                                                      monkeypatch):
    client, calls, state = bdns_transport
    service = AcquisitionService({'bdns': client}, tmp_path)
    result = service.acquire_plan(plan(), download_zip=True, download_ficha_pdf=True)
    manifest = result['results'][0]
    assert manifest['zip']['status'] == manifest['ficha_pdf']['status'] == 'downloaded'
    assert manifest['zip']['entries'][0]['equivalence']['status'] == 'exact_match'
    assert manifest['coverage']['normative_coverage']['status'] == 'unverified'
    assert manifest['coverage']['external_references'][0]['resolved'] is False

    with service.index.connect() as db:
        raw = db.execute('SELECT raw_json FROM captures WHERE id=?', (manifest['capture_id'],)).fetchone()[0]
        relations = {row['relation']: row for row in db.execute('''SELECT r.relation,d.reference,
                o.status,o.sha256,o.metadata_json
            FROM relations r JOIN documents d ON d.id=r.document_id
            JOIN document_observations o ON o.document_id=d.id AND o.capture_id=r.capture_id
            WHERE r.capture_id=?''', (manifest['capture_id'],))}
    assert json.loads(raw) == state['detail']
    assert relations['convocatoria_documento']['status'] == 'downloaded'
    assert relations['convocatoria_zip']['status'] == 'downloaded'
    assert relations['convocatoria_ficha_pdf']['status'] == 'downloaded'
    assert relations['convocatoria_ficha_pdf']['sha256'] == hashlib.sha256(PDF).hexdigest()
    ficha_metadata = json.loads(relations['convocatoria_ficha_pdf']['metadata_json'])
    assert ficha_metadata['resource_type'] == 'convocatoria_ficha_pdf'
    assert ficha_metadata['origin']['parameters'] == {'id': 781, 'vpd': 'GE'}
    assert relations['bases_reguladoras_externas']['status'] == 'pending'
    assert relations['anuncio']['status'] == 'pending'

    monkeypatch.setattr(processing_module, '_docling_version', lambda: 'test-version')
    processor = DocumentProcessingService(tmp_path)
    processor._converter_instance = FakeConverter()
    processed = processor.process_call('bdns', '123')
    pdf_entries = [item for item in processed['documents']
                   if item.get('relation') in {'convocatoria_documento', 'convocatoria_ficha_pdf'}]
    assert len(pdf_entries) == 2
    assert all(item['processing_status'] == 'converted' for item in pdf_entries)
    assert len(processor._converter_instance.paths) == 1  # mismo hash, una conversión compartida
    assert any(item.get('relation') == 'convocatoria_zip'
               and item['processing_status'] == 'unsupported' for item in processed['documents'])
    assert any(call.url.path.endswith('/convocatorias/pdf') for call in calls)


def test_zip_resume_retries_only_failed_resource_with_same_identity(tmp_path, bdns_transport):
    client, calls, state = bdns_transport
    state['zip_failures'] = 1
    service = AcquisitionService({'bdns': client}, tmp_path)
    first = service.acquire_plan(plan(), download_zip=True, download_ficha_pdf=True)
    assert first['status'] == 'partial'
    first_manifest = first['results'][0]
    assert first_manifest['zip']['status'] == 'failed'
    assert first_manifest['ficha_pdf']['status'] == 'downloaded'
    first_capture = first_manifest['capture_id']
    first_doc_calls = len([call for call in calls if call.url.path.endswith('/convocatorias/documentos')])

    resumed = service.acquire_plan(plan(), mode='resume', download_zip=True, download_ficha_pdf=True)
    assert resumed['status'] == 'completed' and resumed['resumed'] is True
    assert resumed['run_id'] == first['run_id']
    assert resumed['results'][0]['capture_id'] == first_capture
    assert len([call for call in calls if call.url.path.endswith('/convocatorias/documentos')]) == first_doc_calls
    assert len([call for call in calls if call.url.path.endswith('/convocatorias/pdf')]) == 1
    assert len([call for call in calls if call.url.path.endswith('/convocatorias/zip')]) == 2


def test_prior_corpus_document_can_match_zip_by_hash(tmp_path, bdns_transport):
    client, _, state = bdns_transport
    index = CorpusIndex(tmp_path)
    index.record_capture('bdns', 'older-call', 'old-capture', '2026-01-01T00:00:00Z', {})
    stored = ObjectStore(tmp_path).put([PDF])
    index.record_document('bdns', 'older-call', 'old-capture', 'known-doc-10',
                          'convocatoria_documento', {'nombreFic': 'different-name.pdf'},
                          stored, 'downloaded')
    state['detail']['documentos'] = []
    acquirer = BDNSAcquirer(client, directory=tmp_path, corpus_index=index)
    result = acquirer.acquire('123', vpd='GE', download_zip=True)
    match = result['zip']['entries'][0]['equivalence']['matches'][0]
    assert match['source_id'] == 'older-call'
    assert match['reference'] == 'known-doc-10'
    assert match['match_scope'] == 'indexed_corpus'


def test_service_records_missing_vpd_without_calling_optional_endpoints(tmp_path, bdns_transport):
    client, calls, _ = bdns_transport
    service = AcquisitionService({'bdns': client}, tmp_path)
    outcome = service.acquire_plan(plan(vpd=None), download_zip=True, download_ficha_pdf=True)
    assert outcome['status'] == 'partial'
    manifest = outcome['results'][0]
    assert manifest['zip']['status'] == manifest['ficha_pdf']['status'] == 'unavailable'
    assert not any(call.url.path.endswith(('/convocatorias/zip', '/convocatorias/pdf')) for call in calls)
    with service.index.connect() as db:
        states = {row['relation']: row['status'] for row in db.execute('''SELECT r.relation,o.status
            FROM relations r JOIN document_observations o ON o.document_id=r.document_id
            AND o.capture_id=r.capture_id WHERE r.capture_id=?''', (manifest['capture_id'],))}
    assert states['convocatoria_zip'] == 'unavailable'
    assert states['convocatoria_ficha_pdf'] == 'unavailable'


def test_ficha_without_internal_identifier_is_unavailable(tmp_path, bdns_transport):
    client, calls, state = bdns_transport
    state['detail'].pop('id')
    manifest = BDNSAcquirer(client, directory=tmp_path).acquire(
        '123', vpd='GE', download_ficha_pdf=True)
    assert manifest['ficha_pdf']['status'] == 'unavailable'
    assert manifest['ficha_pdf']['reason'] == 'missing_required_parameter:id'
    assert not any(call.url.path.endswith('/convocatorias/pdf') for call in calls)


def test_ficha_http_error_is_failed(tmp_path, bdns_transport):
    client, _, state = bdns_transport
    state['pdf_status'] = 503
    manifest = BDNSAcquirer(client, directory=tmp_path).acquire(
        '123', vpd='GE', download_ficha_pdf=True)
    assert manifest['ficha_pdf']['status'] == 'failed'
    assert 'HTTP 503' in manifest['ficha_pdf']['error']


def test_empty_document_list_is_not_applicable_and_optional_resources_not_requested(
        tmp_path, bdns_transport):
    client, _, state = bdns_transport
    state['detail']['documentos'] = []
    manifest = BDNSAcquirer(client, directory=tmp_path).acquire('123')
    coverage = manifest['coverage']['bdns_resource_coverage']
    assert coverage['resources']['individual_documents']['status'] == 'not_applicable'
    assert coverage['resources']['zip']['status'] == 'not_requested'
    assert coverage['resources']['ficha_pdf']['status'] == 'not_requested'
    assert coverage['status'] == 'partial'
    assert manifest['coverage']['technical_status'] == 'completed'


def test_cli_validates_vpd_before_discovering_when_supplement_is_requested():
    with pytest.raises(SystemExit) as exc:
        cli_main(['acquire', '--source', 'bdns', '--latest', '1', '--ficha-pdf'])
    assert exc.value.code == 2


def test_cli_can_supply_vpd_missing_from_a_saved_plan(tmp_path, capsys):
    plan_path = tmp_path / 'plan.json'
    plan_path.write_text(json.dumps(plan(vpd=None).to_dict()), encoding='utf-8')
    assert cli_main(['acquire', '--source', 'bdns', '--plan', str(plan_path), '--vpd', 'GE',
                     '--zip', '--ficha-pdf', '--dry-run']) == 0
    output = capsys.readouterr().out
    assert '"vpd": "GE"' in output
