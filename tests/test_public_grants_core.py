import hashlib
import json
import sqlite3

import pytest

from public_grants.corpus import CorpusIndex, ObjectStore
from public_grants.discovery import DiscoveryService
from public_grants.services import AcquisitionService
from public_grants.discovery import DiscoveryPlan


class FakeBDNS:
    def _iter_latest_calls(self, *, max_records, max_pages, vpd=None):
        return iter([
            {'numeroConvocatoria': '3', 'fechaRecepcion': '2026-10-03'},
            {'numeroConvocatoria': '2', 'fechaRecepcion': '2026-10-02'},
        ][:max_records])


def test_plan_latest_preserves_order_and_received_date():
    plan = DiscoveryService({'bdns': FakeBDNS()}).discover('bdns', latest=2, max_calls=2)
    assert [item['source_id'] for item in plan.selected] == ['3', '2']
    assert [item['selection_date'] for item in plan.selected] == ['2026-10-03', '2026-10-02']
    assert plan.selected[0]['date_status'] == 'resolved'
    assert 'no equivale a publicación' in plan.limitations[0]


def test_plan_latest_rejects_short_or_unordered_selection():
    with pytest.raises(ValueError, match='exactamente'):
        DiscoveryService({'bdns': FakeBDNS()}).discover('bdns', latest=3, max_calls=3)
    class OutOfOrder:
        def _iter_latest_calls(self, **kwargs):
            return iter([{'numeroConvocatoria': '1', 'fechaRecepcion': '2026-10-01'},
                         {'numeroConvocatoria': '2', 'fechaRecepcion': '2026-10-02'}])
    with pytest.raises(ValueError, match='descendente'):
        DiscoveryService({'bdns': OutOfOrder()}).discover('bdns', latest=2, max_calls=2)


def test_explicit_identifiers_deduplicate_and_plan_roundtrip(tmp_path):
    plan = DiscoveryService({'bdns': FakeBDNS()}).discover('bdns', identifiers=['1', '1', '2'], max_calls=2)
    path = tmp_path / 'plan.json'
    plan.save(path)
    loaded = DiscoveryService.load_plan(path)
    assert [x['source_id'] for x in loaded.selected] == ['1', '2']
    assert json.loads(path.read_text())['parameters']['identifiers'] == ['1', '2']


def test_plan_requires_explicit_selection_and_respects_bound():
    service = DiscoveryService({'bdns': FakeBDNS()})
    with pytest.raises(ValueError):
        service.discover('bdns', max_calls=3)
    with pytest.raises(ValueError):
        service.discover('bdns', latest=3, max_calls=2)


def test_object_store_verifies_and_reuses_content(tmp_path):
    store = ObjectStore(tmp_path)
    first = store.put([b'original', b' bytes'])
    assert first['sha256'] == hashlib.sha256(b'original bytes').hexdigest()
    assert store.verify(first['sha256'], 14)
    assert store.put([b'original bytes']) == first
    (tmp_path / first['path']).write_bytes(b'corrupt')
    assert not store.verify(first['sha256'], 14)
    repaired = store.put([b'original bytes'])
    assert store.verify(repaired['sha256'], 14)


def test_reference_identity_versions_shared_content_and_relations(tmp_path):
    index = CorpusIndex(tmp_path)
    index.record_capture('bdns', '123', 'c1', '2026-11-01T00:00:00Z', {'original': True})
    index.record_capture('bdns', '123', 'c2', '2026-11-02T00:00:00Z', {'original': False})
    store = ObjectStore(tmp_path)
    shared = store.put([b'shared bytes'])
    changed = store.put([b'changed bytes'])
    index.record_document('bdns', '123', 'c1', 'doc-a', 'notice', {'version': 1}, shared, 'downloaded')
    index.record_document('bdns', '123', 'c1', 'doc-b', 'notice', {'version': 1}, shared, 'downloaded')
    index.record_document('bdns', '123', 'c2', 'doc-a', 'notice', {'version': 2}, changed, 'downloaded')
    # Pending observations are idempotent even though they have no SHA-256.
    index.record_document('bdns', '123', 'c1', 'https://example.org/reference', 'external', {}, status='pending')
    index.record_document('bdns', '123', 'c1', 'https://example.org/reference', 'external', {}, status='pending')
    index.record_document('bdns', '123', 'c2', 'https://example.org/reference', 'external', {}, status='pending')
    counts = index.status()
    assert counts['documents'] == 3
    assert counts['contents'] == 2
    assert counts['document_observations'] == 5
    assert counts['relations'] == 5
    with index.connect() as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    exported = tmp_path / 'manifest.json'
    payload = index.export(exported)
    assert json.loads(exported.read_text()) == payload
    portable = index.export(tmp_path / 'portable.json', portable=True)
    assert portable['portable'] is True
    for content in portable['tables']['contents']:
        object_path = tmp_path / content['path']
        assert hashlib.sha256(object_path.read_bytes()).hexdigest() == content['sha256']
    with index.connect() as db:
        versions = db.execute('''SELECT o.sha256 FROM document_observations o JOIN documents d ON d.id=o.document_id
            WHERE d.reference='doc-a' ORDER BY o.capture_id''').fetchall()
    assert [row['sha256'] for row in versions] == [shared['sha256'], changed['sha256']]


def test_corrupt_indexed_object_is_demoted_and_export_reports_it(tmp_path):
    index = CorpusIndex(tmp_path)
    index.record_capture('bdns', '1', 'c1', 'time', {})
    stored = ObjectStore(tmp_path).put([b'verified'])
    index.record_document('bdns', '1', 'c1', 'doc', 'convocatoria_documento', {}, stored, 'downloaded')
    (tmp_path / stored['path']).write_bytes(b'corrupt')
    assert index.capture_resources_valid('c1') is False
    pending, = index.pending_documents()
    assert pending['status'] == 'failed'
    manifest = index.export(tmp_path / 'integrity.json')
    assert manifest['object_verification_errors'] == [stored['sha256']]
    portable = index.export(tmp_path / 'invalid-portable.json', portable=True)
    assert portable['portable'] is False


def test_export_preserves_capture_errors_and_portable_zip_reference(tmp_path):
    index = CorpusIndex(tmp_path)
    zipped = ObjectStore(tmp_path).put([b'zip bytes'])
    index.record_capture('bdns', '1', 'c1', 'time', {'original': True},
                         manifest={'source': 'bdns', 'detail_path': 'calls/1/c1.detail.json',
                                   'zip': {'status': 'downloaded', 'error': None, **zipped}})
    zip_record = {'status': 'downloaded', **zipped}
    index.record_document('bdns', '1', 'c1', 'zip:1:GE', 'convocatoria_zip', zip_record,
                          zipped, 'downloaded')
    exported = index.export(tmp_path / 'portable.json', portable=True)
    capture, = exported['tables']['captures']
    manifest = json.loads(capture['manifest_json'])
    assert manifest['detail_embedded'] is True and manifest['detail_path'] is None
    assert manifest['zip']['status'] == 'downloaded'
    content, = exported['tables']['contents']
    assert manifest['zip']['path'] == content['path']
    assert exported['portable'] is True


def test_resume_after_failed_detail_retries_without_refreshing_plan_scope(tmp_path, monkeypatch):
    import public_grants.services as services_module
    class Acquirer:
        calls = 0
        def __init__(self, client, *, directory): self.directory = tmp_path
        def acquire(self, source_id, **kwargs):
            type(self).calls += 1
            if type(self).calls == 1:
                raise OSError('temporary detail failure')
            capture_id = 'capture-1'
            rel = f'calls/{source_id}/{capture_id}.detail.json'
            path = tmp_path / rel; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({'numeroConvocatoria': source_id, 'documentos': []}))
            return {'number': source_id, 'capture_id': capture_id, 'captured_at': 'now',
                    'detail_path': rel, 'documents': [],
                    'coverage': {'technical_status': 'completed', 'failed': [], 'pending': [], 'inconsistent': []}}
        def latest_orphan_detail(self, source_id, not_before, **kwargs): return None
    monkeypatch.setattr(services_module, 'BDNSAcquirer', Acquirer)
    service = AcquisitionService({'bdns': object()}, tmp_path)
    plan = DiscoveryPlan('bdns', {'identifiers': ['1'], 'vpd': None}, [{'source_id': '1', 'order': 1}], 't1', [])
    assert service.acquire_plan(plan, mode='refresh')['status'] == 'failed'
    next_plan = DiscoveryPlan('bdns', plan.parameters, plan.selected, 't2', [])
    outcome = service.acquire_plan(next_plan, mode='resume')
    assert outcome['status'] == 'completed' and outcome['resumed'] is True
    assert Acquirer.calls == 2


def test_legacy_schema_migration_preserves_rows_and_enables_foreign_keys(tmp_path):
    path = tmp_path / 'index.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('''
        CREATE TABLE calls(source TEXT, source_id TEXT, PRIMARY KEY(source,source_id));
        CREATE TABLE captures(id TEXT PRIMARY KEY,source TEXT,source_id TEXT,captured_at TEXT,raw_json TEXT,status TEXT);
        CREATE TABLE documents(id INTEGER PRIMARY KEY,source TEXT,reference TEXT,sha256 TEXT,size_bytes INTEGER,status TEXT,metadata_json TEXT,UNIQUE(source,reference,sha256));
        CREATE TABLE relations(source TEXT,source_id TEXT,document_id INTEGER,relation TEXT,capture_id TEXT);
        CREATE TABLE runs(id TEXT PRIMARY KEY,source TEXT,started_at TEXT,status TEXT,plan_json TEXT);
        INSERT INTO calls VALUES ('bdns','1');
        INSERT INTO captures VALUES ('c1','bdns','1','2026-01-01','{}','partial');
        INSERT INTO captures VALUES ('c2','bdns','1','2026-01-02','{}','partial');
        INSERT INTO documents VALUES (1,'bdns','doc',NULL,NULL,'failed','{}');
        INSERT INTO documents VALUES (2,'bdns','doc',NULL,NULL,'failed','{}');
        INSERT INTO relations VALUES ('bdns','1',1,'notice','c1');
        INSERT INTO relations VALUES ('bdns','1',2,'notice','c2');
        INSERT INTO runs VALUES ('r1','bdns','2026-01-01','partial','{"source":"bdns","parameters":{},"selected":[]}');
        ''')
    index = CorpusIndex(tmp_path)
    assert index.status()['documents'] == 1
    assert index.status()['document_observations'] == 2
    with index.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM legacy_documents_v1').fetchone()[0] == 2
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_same_partial_plan_resumes_execution_and_keeps_capture_history(tmp_path, monkeypatch):
    import public_grants.services as services_module
    class Acquirer:
        calls = 0
        options = []
        def __init__(self, client, *, directory):
            self.directory = tmp_path
        def acquire(self, source_id, **kwargs):
            type(self).options.append(kwargs)
            type(self).calls += 1
            capture_id = f'c{type(self).calls}'
            relative = f'calls/{source_id}/{capture_id}.detail.json'
            target = tmp_path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({'numeroConvocatoria': source_id}))
            return {'number': source_id, 'capture_id': capture_id, 'captured_at': capture_id,
                    'detail_path': relative, 'documents': [],
                    'coverage': {'technical_status': 'partial' if type(self).calls == 1 else 'completed',
                                 'failed': [{'id': 1}] if type(self).calls == 1 else [],
                                 'pending': [], 'inconsistent': []}}
        def resume_capture(self, source_id, capture_id):
            relative = f'calls/{source_id}/{capture_id}.detail.json'
            return {'number': source_id, 'capture_id': capture_id, 'captured_at': capture_id,
                    'detail_path': relative, 'documents': [],
                    'coverage': {'technical_status': 'completed', 'failed': [], 'pending': [], 'inconsistent': []}}
        def latest_orphan_detail(self, source_id, not_before, **kwargs):
            return None
    monkeypatch.setattr(services_module, 'BDNSAcquirer', Acquirer)
    service = AcquisitionService({'bdns': object()}, tmp_path)
    plan = DiscoveryPlan('bdns', {'identifiers': ['1'], 'vpd': 'GE'}, [{'source_id': '1', 'order': 1}], 'now', [])
    first = service.acquire_plan(plan, mode='refresh')
    second_plan = DiscoveryPlan('bdns', plan.parameters, plan.selected, 'different-generated-at', [])
    second = service.acquire_plan(second_plan, mode='resume')
    assert first['status'] == 'partial' and first['resumed'] is False
    assert second['status'] == 'completed' and second['resumed'] is True
    assert first['run_id'] == second['run_id']
    assert service.index.status()['captures'] == 1
    assert Acquirer.calls == 1
    assert Acquirer.options == [{'vpd': 'GE', 'download_zip': False,
                                 'download_ficha_pdf': False, 'refresh': True}]


def test_refresh_creates_new_run_and_external_reference_does_not_make_technical_partial(tmp_path, monkeypatch):
    import public_grants.services as services_module
    class Acquirer:
        calls = 0
        def __init__(self, client, *, directory): self.directory = tmp_path
        def acquire(self, source_id, **kwargs):
            type(self).calls += 1
            cid = f'capture-{type(self).calls}'
            relative = f'calls/{source_id}/{cid}.detail.json'
            target = tmp_path / relative; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({'numeroConvocatoria': source_id, 'urlBasesReguladoras': 'https://example.org/bases', 'descripcionBasesReguladoras': 'Bases'}))
            return {'number': source_id, 'capture_id': cid, 'captured_at': cid, 'detail_path': relative,
                    'documents': [], 'coverage': {'technical_status': 'completed', 'failed': [], 'pending': [], 'inconsistent': []}}
    monkeypatch.setattr(services_module, 'BDNSAcquirer', Acquirer)
    service = AcquisitionService({'bdns': object()}, tmp_path)
    plan = DiscoveryPlan('bdns', {'identifiers': ['1'], 'vpd': None}, [{'source_id': '1', 'order': 1}], 't', [])
    first = service.acquire_plan(plan, mode='refresh')
    second = service.acquire_plan(plan, mode='refresh')
    assert first['status'] == second['status'] == 'completed'
    assert first['run_id'] != second['run_id']
    assert service.index.status()['captures'] == 2
    assert service.index.status()['documents'] == 1
    assert service.index.status()['document_observations'] == 2


def test_plan_identity_ignores_generated_at_but_includes_parameters_and_order():
    a = DiscoveryPlan('bdns', {'vpd': 'GE'}, [{'source_id': '1', 'order': 1}], 'first', []).to_dict()
    b = {**a, 'generated_at': 'second'}
    assert CorpusIndex.plan_identity(a) == CorpusIndex.plan_identity(b)
    c = {**b, 'parameters': {'vpd': 'EU'}}
    assert CorpusIndex.plan_identity(a) != CorpusIndex.plan_identity(c)
    d = {**b, 'selected': [{'source_id': '2', 'order': 1}]}
    assert CorpusIndex.plan_identity(a) != CorpusIndex.plan_identity(d)
    e = {**b, 'selected': [{'source_id': '1', 'order': 2}]}
    assert CorpusIndex.plan_identity(a) != CorpusIndex.plan_identity(e)
    assert CorpusIndex.plan_identity(a, acquisition={'download_zip': False}) != CorpusIndex.plan_identity(a, acquisition={'download_zip': True})
    assert CorpusIndex.plan_identity(a, acquisition={'download_ficha_pdf': False}) != CorpusIndex.plan_identity(a, acquisition={'download_ficha_pdf': True})
