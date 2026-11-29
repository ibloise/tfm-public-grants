import hashlib
import json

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


def test_index_records_captures_versions_and_shared_relations(tmp_path):
    index = CorpusIndex(tmp_path)
    index.record_capture('bdns', '123', 'c1', '2026-11-01T00:00:00Z', {'original': True})
    index.record_capture('bdns', '123', 'c2', '2026-11-02T00:00:00Z', {'original': False})
    stored = {'sha256': 'a' * 64, 'size_bytes': 10}
    index.record_document('bdns', '123', 'c1', 'doc-a', 'notice', {}, stored, 'downloaded')
    index.record_document('bdns', '456', 'c1', 'doc-a', 'notice', {}, stored, 'reused')
    index.record_document('bdns', '123', 'c2', 'doc-a', 'notice', {}, {'sha256': 'b' * 64, 'size_bytes': 11}, 'downloaded')
    assert index.status() == {'calls': 2, 'captures': 2, 'documents': 2, 'relations': 3, 'runs': 0}
    exported = tmp_path / 'manifest.json'
    payload = index.export(exported)
    assert json.loads(exported.read_text()) == payload
    assert len(payload['captures']) == 2


def test_same_partial_plan_resumes_execution_and_keeps_capture_history(tmp_path, monkeypatch):
    import public_grants.services as services_module
    class Acquirer:
        calls = 0
        def __init__(self, client, *, directory):
            self.directory = tmp_path
        def acquire(self, source_id):
            type(self).calls += 1
            capture_id = f'c{type(self).calls}'
            relative = f'calls/{source_id}/{capture_id}.detail.json'
            target = tmp_path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({'numeroConvocatoria': source_id}))
            return {'number': source_id, 'capture_id': capture_id, 'captured_at': capture_id,
                    'detail_path': relative, 'documents': [],
                    'coverage': {'failed': [{'id': 1}] if type(self).calls == 1 else [],
                                 'skipped': [], 'unresolved_resources': []}}
    monkeypatch.setattr(services_module, 'BDNSAcquirer', Acquirer)
    service = AcquisitionService({'bdns': object()}, tmp_path)
    plan = DiscoveryPlan('bdns', {'identifiers': ['1']}, [{'source_id': '1'}], 'now', [])
    first = service.acquire_plan(plan)
    second = service.acquire_plan(plan)
    assert first['status'] == 'partial' and first['resumed'] is False
    assert second['status'] == 'completed_technically' and second['resumed'] is True
    assert first['run_id'] == second['run_id']
    assert service.index.status()['captures'] == 2
