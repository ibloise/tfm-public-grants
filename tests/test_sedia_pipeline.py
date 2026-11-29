import hashlib
import io
import json
import zipfile

import httpx
import pytest

from public_grants.corpus import CorpusIndex, ObjectStore
from public_grants.discovery import DiscoveryService
from public_grants.processing import DocumentProcessingService
from public_grants.services import AcquisitionService


PDF = b'%PDF-1.7\nfixture document'
TOPIC_IDS = [
    'HORIZON-CL6-2027-02-FARM2FORK-03',
    'HORIZON-CL6-2027-02-FARM2FORK-09',
    'HORIZON-NATURE-2027-03-01',
]


def variant(identifier, reference, *, url='https://ec.europa.eu/documents/shared.pdf', language='en'):
    return {
        'reference': reference,
        'language': language,
        'contentType': 'application/json',
        'metadata': {
            'callIdentifier': [f'CALL-{reference}'],
            'language': [language],
            'identifier': [identifier],
            'descriptionByte': [f'<p>Regla {reference}</p>'],
            'additionalDossiers': json.dumps([{'url': url, 'mimeType': 'application/pdf',
                                               'title': f'Documento {reference}'}]),
            'topicConditions': json.dumps([{'url': 'https://outside.example/rules.html',
                                            'mimeType': 'text/html'}]),
        },
    }


class FakeSEDIAClient:
    max_download_bytes = 1024 * 1024

    def __init__(self, responses=None, *, error_urls=()):
        self.responses = responses or {}
        self.error_urls = set(error_urls)
        self.searches = []
        self.downloads = []

    def __enter__(self): return self
    def __exit__(self, *_args): return None

    def search_topic_by_identifier(self, identifier):
        self.searches.append(identifier)
        return self.responses[identifier]

    def get_document_references(self, topic):
        from public_grants.eu_documents import get_document_references
        return get_document_references(topic)

    def download_document(self, url, **kwargs):
        self.downloads.append((url, kwargs))
        if url in self.error_urls:
            raise ValueError('Se requiere HTTPS y un host documental oficial permitido')
        return PDF


def envelope(identifier, variants):
    return {'query': identifier, 'totalResults': len(variants),
            'server_extension': {'keep': True}, 'results': variants}


def test_sedia_discovery_explicit_only_preserves_all_variants_and_fields():
    raw = envelope(TOPIC_IDS[0], [variant(TOPIC_IDS[0], 'ref-en'),
                                  variant(TOPIC_IDS[0], 'ref-fr', language='fr')])
    client = FakeSEDIAClient({TOPIC_IDS[0]: raw})
    plan = DiscoveryService({'sedia': client}).discover(
        'sedia', identifiers=[TOPIC_IDS[0], TOPIC_IDS[0]], max_calls=1)
    assert client.searches == [TOPIC_IDS[0]]
    assert plan.selected[0]['record'] == raw
    assert [x['reference'] for x in plan.selected[0]['record']['results']] == ['ref-en', 'ref-fr']
    assert plan.selected[0]['source_id'] == TOPIC_IDS[0]
    with pytest.raises(ValueError, match='latest'):
        DiscoveryService({'sedia': client}).discover('sedia', latest=1)


def test_three_topics_share_objects_and_preserve_api_capture(tmp_path):
    responses = {
        identifier: envelope(identifier, [variant(identifier, f'ref-{i}')])
        for i, identifier in enumerate(TOPIC_IDS)
    }
    client = FakeSEDIAClient(responses)
    plan = DiscoveryService({'sedia': client}).discover('sedia', identifiers=TOPIC_IDS, max_calls=3)
    original = json.loads(json.dumps(plan.selected[0]['record']))
    outcome = AcquisitionService({'sedia': client}, tmp_path).acquire_plan(plan)
    assert outcome['status'] == 'completed'
    assert len(client.downloads) == 1  # URL cache across the three selected topics.
    index = CorpusIndex(tmp_path)
    capture_ids = []
    for identifier in TOPIC_IDS:
        inspected = index.inspect('sedia', identifier)
        capture, = inspected['captures']
        capture_ids.append(capture['id'])
        assert json.loads(capture['raw_json']) == responses[identifier]
        manifest = json.loads(capture['manifest_json'])
        assert manifest['variants'][0]['reference'] == f'ref-{TOPIC_IDS.index(identifier)}'
        assert manifest['variants'][0]['identifier'] == [identifier]
        assert manifest['variants'][0]['callIdentifier'] == [f"CALL-ref-{TOPIC_IDS.index(identifier)}"]
        assert manifest['variants'][0]['language'] == 'en'
        assert len(manifest['documents']) == 2  # downloaded file and unresolved external reference
        assert manifest['documents'][0]['references'][0]['source'].startswith('metadata.additionalDossiers')
        assert index.capture_resources_valid(capture['id']) is True
        trace = [doc for doc in inspected['documents'] if doc['sha256']]
        assert trace[0]['sha256'] == hashlib.sha256(PDF).hexdigest()
    with index.connect() as db:
        linked = db.execute("SELECT COUNT(DISTINCT source_id) FROM v_corpus_document_trace WHERE source='sedia' AND sha256=?",
                            (hashlib.sha256(PDF).hexdigest(),)).fetchone()[0]
    assert linked == 3
    assert original == plan.selected[0]['record']  # discovery plan input remained untouched
    assert ObjectStore(tmp_path).verify(hashlib.sha256(PDF).hexdigest(), len(PDF))


def test_multiple_variants_are_not_collapsed_and_bad_url_is_recorded(tmp_path):
    identifier = TOPIC_IDS[0]
    raw = envelope(identifier, [variant(identifier, 'reference-a', url='https://outside.example/a.pdf'),
                                variant(identifier, 'reference-b', url='https://ec.europa.eu/b.pdf')])
    client = FakeSEDIAClient({identifier: raw}, error_urls={'https://outside.example/a.pdf'})
    plan = DiscoveryService({'sedia': client}).discover('sedia', identifiers=[identifier])
    outcome = AcquisitionService({'sedia': client}, tmp_path).acquire_plan(plan)
    assert outcome['status'] == 'partial'
    result, = outcome['results']
    assert [v['reference'] for v in result['variants']] == ['reference-a', 'reference-b']
    assert result['variants'][0]['documents'][0]['detail']
    assert result['variants'][0]['documents'][0]['url'] == 'https://outside.example/a.pdf'
    assert client.downloads == [('https://outside.example/a.pdf', {
        'expected_content_type': 'application/pdf', 'expected_size': None, 'expected_crc32': None}),
        ('https://ec.europa.eu/b.pdf', {
        'expected_content_type': 'application/pdf', 'expected_size': None, 'expected_crc32': None})]
    assert result['variants'][0]['documents'][0]['status'] == 'failed'


def test_process_sedia_normalizes_html_and_docling_cache_is_shared(tmp_path, monkeypatch):
    responses = {identifier: envelope(identifier, [variant(identifier, f'r-{i}')])
                 for i, identifier in enumerate(TOPIC_IDS[:2])}
    client = FakeSEDIAClient(responses)
    plan = DiscoveryService({'sedia': client}).discover('sedia', identifiers=TOPIC_IDS[:2])
    acquired = AcquisitionService({'sedia': client}, tmp_path).acquire_plan(plan)
    assert acquired['status'] == 'completed'

    class Document:
        pages = {'1': object()}
        tables = []
        def export_to_dict(self): return {'pages': {'1': {'label': 'page'}}}
        def export_to_markdown(self): return '# Converted'

    class Result:
        status = 'success'
        document = Document()

    class Converter:
        calls = 0
        def convert(self, _path):
            type(self).calls += 1
            return Result()

    monkeypatch.setattr('public_grants.processing._docling_version', lambda: 'test-version')
    processing = DocumentProcessingService(tmp_path)
    converter = Converter()
    processing._converter = lambda: converter
    results = processing.process('sedia', TOPIC_IDS[:2])
    assert results['status'] == 'partial'  # referencias HTML quedan registradas, pero no se descargan ni procesan
    assert converter.calls == 1
    manifests = [json.loads((tmp_path / item['manifest_path']).read_text()) for item in results['results']]
    for manifest in manifests:
        original_path = tmp_path / manifest['original']['path']
        original_capture = json.loads(original_path.read_text())
        assert original_capture == responses[manifest['source_id']]
        normalized = json.loads((tmp_path / manifest['manifest_path']).with_name('normalized.json').read_text())
        description = normalized['variants'][0]['appearances'][0]['record']['metadata']['descriptionByte'][0]
        assert 'Regla' in description and '<p>' not in description
    assert any(doc.get('cache_hit') for doc in manifests[1]['documents'])


def test_docx_is_supported_and_stored_in_common_object_store(tmp_path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', '<document/>')
    content = buffer.getvalue()
    client = FakeSEDIAClient()
    client.download_document = lambda url, **kwargs: content
    topic = {'metadata': {'additionalDossiers': json.dumps([
        {'url': 'https://ec.europa.eu/file.docx',
         'mimeType': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}])}}
    from public_grants.eu_document_downloader import EUDocumentDownloader
    result, = EUDocumentDownloader(client, directory=tmp_path,
        object_store=ObjectStore(tmp_path)).download_documents(topic)
    assert result.status == 'downloaded'
    assert result.path.read_bytes() == content
    assert ObjectStore(tmp_path).verify(result.sha256, len(content))


@pytest.mark.parametrize('absolute', [False, True])
def test_sedia_download_registers_relative_object_path_for_relative_and_absolute_roots(tmp_path, monkeypatch, absolute):
    identifier = TOPIC_IDS[0]
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / 'corpus' if absolute else 'corpus'
    client = FakeSEDIAClient({identifier: envelope(identifier, [variant(identifier, 'route-test')])})
    plan = DiscoveryService({'sedia': client}).discover('sedia', identifiers=[identifier])
    outcome = AcquisitionService({'sedia': client}, directory).acquire_plan(plan)
    assert outcome['status'] == 'completed'
    manifest = outcome['results'][0]
    stored = manifest['documents'][0]['path']
    assert stored.startswith('objects/')
    assert not stored.startswith('/')
    index = CorpusIndex(tmp_path / 'corpus')
    record = index.inspect('sedia', identifier)['documents']
    assert any(item['path'] == stored for item in record if item.get('path'))


def test_sedia_paged_search_keeps_original_pages_and_variant_trace(tmp_path):
    from public_grants.eu import EUClient
    identifier = TOPIC_IDS[0]
    pages = [envelope(identifier, [variant(identifier, f'ref-{n}') for n in range(i, i + 8)])
             for i in (0, 8, 16)]
    for raw in pages: raw['totalResults'] = 24
    client = FakeSEDIAClient()
    client.search_topic_by_identifier = lambda _id, **params: pages[params['page'] - 1]
    client.search_topic_by_identifier_all_pages = lambda _id: EUClient.search_topic_by_identifier_all_pages(client, _id, page_size=8)
    result = client.search_topic_by_identifier_all_pages(identifier)
    assert len(result['results']) == 24
    assert result['_sedia_pagination']['variant_pages'] == [1] * 8 + [2] * 8 + [3] * 8
    acquired = __import__('public_grants.sedia_acquisition', fromlist=['SEDIAAcquirer']).SEDIAAcquirer(
        client, directory=tmp_path).acquire(identifier, result)
    assert acquired['pagination']['complete'] is True
    assert [x['page'] for x in acquired['page_captures']] == [1, 2, 3]
    assert [x['page'] for x in (v['documents'][0]['_origin'] for v in acquired['variants'])] == [1] * 8 + [2] * 8 + [3] * 8
    assert [json.loads((tmp_path / x['path']).read_text()) for x in acquired['page_captures']] == pages


def test_sedia_pagination_stops_on_repeated_page_and_marks_incomplete():
    from public_grants.eu import EUClient
    identifier = TOPIC_IDS[0]
    raw = envelope(identifier, [variant(identifier, 'same')]); raw['totalResults'] = 24
    client = FakeSEDIAClient()
    client.search_topic_by_identifier = lambda _id, **params: raw
    result = EUClient.search_topic_by_identifier_all_pages(client, identifier, page_size=10, max_pages=4)
    assert len(result['_sedia_pagination']['pages']) == 2
    assert result['_sedia_pagination']['complete'] is False
    assert result['_sedia_pagination']['incomplete_reason'] == 'repeated_page'


def test_downloader_reuse_exposes_root_relative_path(tmp_path):
    from public_grants.eu_document_downloader import EUDocumentDownloader
    from public_grants.corpus import ObjectStore
    topic = {'metadata': {'additionalDossiers': json.dumps([
        {'url': 'https://ec.europa.eu/reuse.pdf', 'mimeType': 'application/pdf'}])}}
    client = FakeSEDIAClient()
    store = ObjectStore(tmp_path)
    first, = EUDocumentDownloader(client, directory=tmp_path, object_store=store).download_documents(topic)
    second, = EUDocumentDownloader(client, directory=tmp_path, object_store=store).download_documents(topic)
    assert first.status == 'downloaded' and second.status == 'reused'
    assert first.corpus_path == second.corpus_path
    assert first.corpus_path.startswith('objects/')


def test_sedia_error_on_later_resource_keeps_earlier_document_indexed(tmp_path):
    identifier = TOPIC_IDS[0]
    topic = variant(identifier, 'partial-docs', url='https://ec.europa.eu/first.pdf')
    topic['metadata']['additionalDossiers'] = json.dumps([
        {'url': 'https://ec.europa.eu/first.pdf', 'mimeType': 'application/pdf'},
        {'url': 'https://ec.europa.eu/second.pdf', 'mimeType': 'application/pdf'},
    ])
    client = FakeSEDIAClient(error_urls={'https://ec.europa.eu/second.pdf'})
    from public_grants.sedia_acquisition import SEDIAAcquirer
    manifest = SEDIAAcquirer(client, directory=tmp_path).acquire(identifier, envelope(identifier, [topic]))
    assert manifest['status'] == 'partial'
    docs = manifest['variants'][0]['documents']
    assert [item['status'] for item in docs] == ['downloaded', 'failed', 'skipped']
    indexed = CorpusIndex(tmp_path).inspect('sedia', identifier)['documents']
    assert any(item.get('sha256') == hashlib.sha256(PDF).hexdigest() for item in indexed)


def test_cli_acquire_and_process_accept_sedia(tmp_path, monkeypatch):
    identifier = TOPIC_IDS[0]
    client = FakeSEDIAClient({identifier: envelope(identifier, [variant(identifier, 'ref')])})
    monkeypatch.setattr('public_grants.cli.EUClient', lambda: client)
    from public_grants.cli import main
    assert main(['acquire', '--source', 'sedia', '--id', identifier,
                 '--directory', str(tmp_path)]) == 0
    assert client.searches == [identifier, identifier]  # selección y captura de adquisición

    called = {}
    class Processor:
        def __init__(self, directory): called['directory'] = directory
        def process(self, source, identifiers, *, capture_id=None):
            called.update(source=source, identifiers=identifiers)
            return {'status': 'completed'}
    monkeypatch.setattr('public_grants.cli.DocumentProcessingService', Processor)
    assert main(['process', '--source', 'sedia', '--id', identifier,
                 '--directory', str(tmp_path)]) == 0
    assert called['source'] == 'sedia' and called['identifiers'] == [identifier]
