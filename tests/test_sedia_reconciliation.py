import json

import pytest

from public_grants.corpus import CorpusIndex
from public_grants.sedia_reconciliation import reconcile_sedia


def _topic(reference, *, weight=1, substantive=None, url='https://ec.europa.eu/shared.pdf'):
    metadata = {
        'identifier': ['TOPIC-1'], 'callIdentifier': ['CALL-1'], 'language': ['en'],
        'weight': [weight], 'descriptionByte': ['<p>Regla <strong>común</strong></p>'],
        'additionalDossiers': json.dumps([{'url': url, 'mimeType': 'application/pdf'}]),
        'topicConditions': json.dumps([{'url': url, 'mimeType': 'application/pdf'}]),
    }
    if substantive is not None:
        metadata['title'] = [substantive]
    return {'reference': reference, 'identifier': ['TOPIC-1'], 'callIdentifier': ['CALL-1'],
            'language': 'en', 'weight': weight, 'metadata': metadata}


def _capture(root, source_id, records, *, capture_id='capture-1', page_size=10, docling=False):
    index = CorpusIndex(root)
    folder = root / 'calls' / 'sedia' / source_id
    folder.mkdir(parents=True, exist_ok=True)
    pages = [records[start:start + page_size] for start in range(0, len(records), page_size)]
    pages.append([])  # La consulta de la página final vacía también se conserva.
    page_entries = []
    for number, items in enumerate(pages, 1):
        raw = {'totalResults': len(records), 'pageNumber': number, 'results': items,
               'server_marker': {'page': number}}
        path = folder / f'{capture_id}.page-{number}.json'
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        page_entries.append({'page': number, 'page_size': page_size,
                             'path': path.relative_to(root).as_posix()})
    first = json.loads((root / page_entries[0]['path']).read_text())
    unique = len({record.get('reference') for record in records})
    manifest = {'capture_id': capture_id, 'identifier': source_id,
                'page_captures': page_entries, 'variant_count': len(records),
                'detail_path': page_entries[0]['path'],
                'pagination': {'declared_total': len(records), 'recovered': unique,
                               'complete': unique == len(records),
                               'incomplete_reason': 'duplicate_reference' if unique < len(records) else None}}
    index.record_capture('sedia', source_id, capture_id, '2026-01-01T00:00:00Z', first,
                         'partial', manifest=manifest)
    if docling:
        derived = root / 'derived' / 'calls' / 'sedia' / source_id / capture_id
        derived.mkdir(parents=True, exist_ok=True)
        (derived / 'manifest.json').write_text(json.dumps({'documents': [
            {'document_id': 1, 'sha256': 'f' * 64, 'representations': [
                {'kind': 'docling_json', 'path': 'derived/documents/example/document.json'}]}]}))
    return index, manifest, page_entries


@pytest.mark.parametrize('duplicate_count,expected_unique', [(1, 23), (2, 22)])
def test_reconcile_counts_received_and_unique_without_losing_duplicate_occurrences(
        tmp_path, duplicate_count, expected_unique):
    records = [_topic(f'ref-{i}') for i in range(24)]
    for i in range(duplicate_count):
        records[20 + i]['reference'] = records[i]['reference']
        records[20 + i]['weight'] = 100 + i
        records[20 + i]['metadata']['weight'] = [100 + i]
    if duplicate_count == 2:
        records[21]['metadata']['title'] = ['cambio sustantivo']
    root_id = 'TOPIC-1'
    _, _, page_entries = _capture(tmp_path, root_id, records)
    original_pages = [(tmp_path / item['path']).read_bytes() for item in page_entries]
    result = reconcile_sedia(tmp_path, source_id=root_id)
    capture, = result['captures']
    assert capture['status'] == 'complete'
    assert capture['received_results'] == 24
    assert capture['unique_references'] == expected_unique
    assert capture['repeated_references'] == duplicate_count
    assert capture['document_occurrences'] == 48
    artifact = json.loads((tmp_path / capture['path']).read_text())
    assert artifact['artifact_type'] == 'derived_sedia_consolidated_capture'
    assert artifact['pagination'] == {'total_results': 24, 'received_results': 24,
        'unique_references': expected_unique, 'repeated_references': duplicate_count,
        'pages_consulted': 4, 'pages_available': 4, 'completion': 'complete'}
    assert artifact['previous_manifest_assessment']['incomplete_reason'] == 'duplicate_reference'
    assert artifact['previous_manifest_assessment']['recovered'] == expected_unique
    assert sum(len(item['appearances']) for item in artifact['variants']) == 24
    assert [(tmp_path / item['path']).read_bytes() for item in page_entries] == original_pages
    assert all(item['comparison'] == 'search_metadata_only' for item in artifact['duplicate_occurrences'][:1])
    if duplicate_count == 2:
        assert artifact['duplicate_occurrences'][1]['comparison'] == 'substantive'
        assert artifact['duplicate_occurrences'][1]['difference_paths']


def test_reconcile_preserves_original_pages_and_same_variant_resource_locations(tmp_path):
    record = _topic('same-ref')
    _, _, pages = _capture(tmp_path, 'TOPIC-1', [record])
    originals = [(tmp_path / item['path']).read_bytes() for item in pages]
    outcome = reconcile_sedia(tmp_path, source_id='TOPIC-1')
    artifact_path = tmp_path / outcome['captures'][0]['path']
    artifact = json.loads(artifact_path.read_text())
    occs = artifact['variants'][0]['appearances'][0]['document_occurrences']
    assert len(occs) == 2
    assert {item['source'] for item in occs} == {
        'metadata.additionalDossiers[0].url', 'metadata.topicConditions[0].url'}
    assert [(tmp_path / item['path']).read_bytes() for item in pages] == originals
    assert artifact['variants'][0]['appearances'][0]['record']['metadata']['descriptionByte'] == [
        'Regla **común**']


def test_reconcile_shared_document_across_topics_foreign_keys_and_idempotency(tmp_path, monkeypatch):
    index1, _, _ = _capture(tmp_path, 'TOPIC-1', [_topic('a')], capture_id='capture-a')
    _capture(tmp_path, 'TOPIC-2', [_topic('b')], capture_id='capture-b')
    def no_network(*_args, **_kwargs):
        raise AssertionError('La reconciliación no debe hacer peticiones HTTP')
    monkeypatch.setattr('httpx.Client.send', no_network)
    first = reconcile_sedia(tmp_path)
    first_bytes = [(tmp_path / item['path']).read_bytes() for item in first['captures']]
    second = reconcile_sedia(tmp_path)
    assert [(tmp_path / item['path']).read_bytes() for item in second['captures']] == first_bytes
    assert [x['document_occurrences'] for x in first['captures']] == [2, 2]
    assert [x['document_occurrences'] for x in second['captures']] == [2, 2]
    with index1.connect() as db:
        docs = db.execute("SELECT COUNT(*) FROM documents WHERE source='sedia' AND reference LIKE '%shared.pdf'").fetchone()[0]
        occurrences = db.execute('SELECT COUNT(*) FROM document_occurrences').fetchone()[0]
        topics = db.execute('SELECT COUNT(DISTINCT source_id) FROM v_corpus_document_occurrences').fetchone()[0]
        violations = db.execute('PRAGMA foreign_key_check').fetchall()
    assert docs == 1 and occurrences == 4 and topics == 2 and violations == []


def test_reconcile_links_existing_docling_artifacts_without_reprocessing(tmp_path):
    _capture(tmp_path, 'TOPIC-1', [_topic('a')], docling=True)
    outcome = reconcile_sedia(tmp_path, source_id='TOPIC-1')
    artifact = json.loads((tmp_path / outcome['captures'][0]['path']).read_text())
    links = artifact['variants'][0]['appearances'][0]['document_occurrences']
    assert all(item['representations'] == [
        {'kind': 'docling_json', 'path': 'derived/documents/example/document.json'}]
        for item in links)


def test_reconcile_marks_missing_original_page_uncertain(tmp_path):
    _, _, pages = _capture(tmp_path, 'TOPIC-1', [_topic(f'ref-{i}') for i in range(24)])
    (tmp_path / pages[1]['path']).unlink()
    result = reconcile_sedia(tmp_path, source_id='TOPIC-1')['captures'][0]
    assert result['status'] == 'uncertain'
    assert result['pages_consulted'] == 4 and result['pages_available'] == 3
    assert any('Falta la página original' in item for item in result['limitations'])


def test_v2_migration_preserves_bdns_rows_and_adds_occurrence_view(tmp_path):
    index = CorpusIndex(tmp_path)
    index.record_capture('bdns', '123', 'bdns-capture', '2026-01-01', {'ok': True})
    index.record_document('bdns', '123', 'bdns-capture', 'doc-ref', 'notice', {'title': 'preserve'},
                          status='pending')
    with index.connect() as db:
        db.execute('DROP VIEW IF EXISTS v_corpus_document_occurrences')
        db.execute('DROP TABLE document_occurrences')
        db.execute('PRAGMA user_version=2')
    migrated = CorpusIndex(tmp_path)
    with migrated.connect() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM documents WHERE source='bdns'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM captures WHERE source='bdns'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM document_observations WHERE status='pending'").fetchone()[0] == 1
        assert db.execute('SELECT COUNT(*) FROM v_corpus_document_occurrences').fetchone()[0] == 0
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_corpus_reconcile_cli_is_explicit_and_local(tmp_path, capsys):
    from public_grants.cli import main
    _capture(tmp_path, 'TOPIC-CLI', [_topic('cli-ref')])
    assert main(['corpus', 'reconcile', '--source', 'sedia', '--id', 'TOPIC-CLI',
                 '--directory', str(tmp_path)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output['captures'][0]['source_id'] == 'TOPIC-CLI'
    assert output['captures'][0]['received_results'] == 1
