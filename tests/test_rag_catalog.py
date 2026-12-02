import hashlib
import json
import sqlite3

import pytest

from public_grants.corpus import CorpusIndex, ObjectStore
from public_grants.processing import DocumentProcessingService
from public_grants.rag import (Chunk, ChunkOccurrence, DocumentRelation, IndexedDocument,
                               RAGIndex, build_catalog)


PDF = b'%PDF-1.7 shared corpus object'


def _write(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = content if isinstance(content, bytes) else json.dumps(content, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _process_manifest(root, source, source_id, capture_id, corpus_document_id,
                      source_sha, *, normalized_kind, unsupported=False, conversion_duration=1):
    folder = root / 'derived' / 'calls' / source / source_id / capture_id
    normalized_path = f'derived/calls/{source}/{source_id}/{capture_id}/normalized.json'
    if normalized_kind == 'normalized_sedia_consolidated_capture':
        normalized = {'artifact_type': 'derived_sedia_consolidated_capture',
                      'derived_from': {'pages': [{'page': 1, 'sha256': source_sha}]},
                      'pagination': {'completion': 'complete'}, 'variants': []}
    else:
        normalized = {'version': 1, 'record': source_id}
    normalized_hash = _write(root, normalized_path, normalized)
    entries = [{'document_id': None, 'relation': 'api_json_original',
                'processing_status': 'normalized', 'sha256': source_sha,
                'representations': [{'kind': normalized_kind, 'path': normalized_path,
                                     'sha256': normalized_hash}]}]
    if corpus_document_id is not None:
        entry = {'document_id': corpus_document_id, 'reference': 'https://example.test/shared.pdf',
                 'sha256': hashlib.sha256(PDF).hexdigest(),
                 'processing_status': 'unsupported' if unsupported else 'converted',
                 'conversion': None if unsupported else {
                     'docling_version': '2.test', 'configuration': {'ocr': False},
                     'status': 'success', 'partial': False,
                     'duration_seconds': conversion_duration},
                 'representations': []}
        if not unsupported:
            json_path = 'derived/documents/shared/docling/document.json'
            md_path = 'derived/documents/shared/docling/document.md'
            entry['representations'] = [
                {'kind': 'docling_json', 'path': json_path,
                 'sha256': _write(root, json_path, {'texts': ['shared document']})},
                {'kind': 'markdown', 'path': md_path,
                 'sha256': _write(root, md_path, '# shared document')},
            ]
        entries.append(entry)
    manifest = {'version': 2, 'source': source, 'source_id': source_id,
                'capture_id': capture_id, 'documents': entries}
    _write(root, f'derived/calls/{source}/{source_id}/{capture_id}/manifest.json', manifest)
    return entries


def _seed(root):
    index = CorpusIndex(root)
    store = ObjectStore(root)
    stored = store.put([PDF])
    source_sha = hashlib.sha256(b'original source json').hexdigest()

    # Una captura BDNS incompleta anterior no se mezcla con la última completa.
    for capture_id, status in [('bdns-old', 'partial'), ('bdns-new', 'completed')]:
        index.record_capture('bdns', '101', capture_id, capture_id,
                             {'source_id': '101', 'capture': capture_id}, status)
        document_id = None
        if status == 'completed':
            index.record_document('bdns', '101', capture_id, 'https://example.test/shared.pdf',
                                  'convocatoria_documento', {'language': 'es'}, stored, 'downloaded')
            with index.connect() as db:
                document_id = db.execute("SELECT id FROM documents WHERE source='bdns' AND reference=?",
                                         ('https://example.test/shared.pdf',)).fetchone()['id']
        _process_manifest(root, 'bdns', '101', capture_id, document_id, source_sha,
                          normalized_kind='normalized_json')

    # Dos topics SEDIA apuntan al mismo documento, con distintas apariciones.
    for source_id, capture_id, reference in [
            ('TOPIC-A', 'sedia-a', 'variant-en'), ('TOPIC-B', 'sedia-b', 'variant-fr')]:
        index.record_capture('sedia', source_id, capture_id, capture_id,
                             {'source_id': source_id}, 'partial', manifest={})
        index.record_document('sedia', source_id, capture_id, 'https://example.test/shared.pdf',
                              'sedia_topic', {'language': 'en'}, stored, 'downloaded')
        with index.connect() as db:
            document_id = db.execute("SELECT id FROM documents WHERE source='sedia' AND reference=?",
                                     ('https://example.test/shared.pdf',)).fetchone()['id']
        index.record_document_occurrence(
            occurrence_key=f'{capture_id}-occ-1', source='sedia', source_id=source_id,
            capture_id=capture_id, page=1, result_position=1, variant_reference=reference,
            identifier=[source_id], call_identifier=['CALL'], language='en' if source_id == 'TOPIC-A' else 'fr',
            url='https://example.test/shared.pdf', relation='sedia_topic',
            source_path='metadata.additionalDossiers[0].url', metadata={'reference': reference})
        if source_id == 'TOPIC-A':
            index.record_document_occurrence(
                occurrence_key=f'{capture_id}-occ-2', source='sedia', source_id=source_id,
                capture_id=capture_id, page=2, result_position=4, variant_reference=reference,
                identifier=[source_id], call_identifier=['CALL'], language='en',
                url='https://example.test/shared.pdf', relation='sedia_topic',
                source_path='metadata.topicConditions[0].url', metadata={'reference': reference})
        topic_source_sha = hashlib.sha256(source_id.encode()).hexdigest()
        _process_manifest(root, 'sedia', source_id, capture_id, document_id, topic_source_sha,
                          normalized_kind='normalized_sedia_consolidated_capture')
    return index


def _add_chunk(index, document_id, *, occurrence=True):
    chunk_id = f'chunk-{document_id[:12]}'
    with index.connect() as db:
        db.execute('''INSERT OR IGNORE INTO chunks(
            chunk_id,indexed_document_id,text,position,block_type,section_hierarchy_json,
            locator_json,page_start,page_end,chunking_version)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            (chunk_id, document_id, 'fixture', 0, 'paragraph', '[]', '{}', None, None, 'test-v1'))
        if occurrence:
            relation = db.execute('''SELECT * FROM document_relations
                WHERE indexed_document_id=? ORDER BY source,source_id LIMIT 1''',
                (document_id,)).fetchone()
            db.execute('''INSERT OR IGNORE INTO chunk_occurrences(
                occurrence_id,chunk_id,source,source_id,capture_id,corpus_document_id,
                document_occurrence_key,relation,language,provenance_json)
                VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (f'occ-{chunk_id}', chunk_id, relation['source'], relation['source_id'],
                 relation['capture_id'], relation['corpus_document_id'],
                 relation['document_occurrence_key'], relation['relation'], relation['language'],
                 relation['provenance_json']))
    return chunk_id


def test_rag_index_creates_schema_and_typed_chunk_contracts(tmp_path):
    index = RAGIndex(tmp_path)
    assert index.path == tmp_path / 'rag' / 'rag.sqlite3'
    assert index.status() == {'indexed_documents': 0, 'document_relations': 0, 'chunks': 0,
                              'chunk_occurrences': 0, 'catalog_limitations': 0,
                              'build_config_version': None, 'schema_version': 4,
                              'documents_chunked': 0, 'chunking_limitations': 0,
                              'pipeline': {'catalog_built': False, 'catalog_version': None,
                                  'catalog_generation': 0, 'chunk_generation': 0,
                                  'document_count': 0, 'relation_count': 0, 'chunked_documents': 0,
                                  'pending_documents': 0, 'failed_documents': 0,
                                  'not_processable_documents': 0,
                                  'stale_alternative_documents': 0,
                                  'chunking_configuration_fingerprint': None,
                                  'chunker_code_version': None, 'occurrences_current': False}}
    assert Chunk('c', 'd', 'text', 0, 'paragraph').position == 0
    assert ChunkOccurrence('o', 'c', 'bdns', '1', 'cap', 1, None, 'notice', 'es').capture_id == 'cap'


def test_build_is_idempotent_preserves_corpus_and_docling_has_one_primary(tmp_path, monkeypatch):
    source_index = _seed(tmp_path)
    before = hashlib.sha256(source_index.path.read_bytes()).hexdigest()
    original_files = {path.relative_to(tmp_path).as_posix(): path.read_bytes()
                      for path in tmp_path.rglob('*') if path.is_file()}
    def forbidden(*_args, **_kwargs):
        raise AssertionError('rag build no debe usar red ni conversores')
    monkeypatch.setattr('httpx.Client.send', forbidden)
    monkeypatch.setattr(DocumentProcessingService, '_converter', forbidden)
    first = build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    docs_first = index.list_documents()
    with index.connect() as db:
        relations_first = [dict(row) for row in db.execute(
            'SELECT * FROM document_relations ORDER BY relation_id')]
        fk = db.execute('PRAGMA foreign_key_check').fetchall()
        integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
    second = build_catalog(tmp_path)
    docs_second = index.list_documents()
    with index.connect() as db:
        relations_second = [dict(row) for row in db.execute(
            'SELECT * FROM document_relations ORDER BY relation_id')]
    assert first['documents'] == second['documents']
    assert first['relations'] == second['relations']
    assert docs_first == docs_second and relations_first == relations_second
    assert fk == [] and integrity == 'ok'
    assert hashlib.sha256(source_index.path.read_bytes()).hexdigest() == before
    assert all((tmp_path / path).read_bytes() == content for path, content in original_files.items())
    docling = [row for row in docs_first if row['representation_type'] == 'docling_json']
    assert len(docling) == 1  # El mismo SHA y conversión se comparte entre fuentes y topics.
    assert json.loads(docling[0]['alternate_representations_json'])[0]['kind'] == 'markdown'
    assert not docling[0]['path'].startswith('/')
    assert hashlib.sha256((tmp_path / docling[0]['path']).read_bytes()).hexdigest() == docling[0]['representation_sha256']
    assert docling[0]['source_content_sha256'] == hashlib.sha256(PDF).hexdigest()
    assert sum(row['representation_type'] == 'normalized_json' for row in docs_first) == 1
    assert sum(row['representation_type'] == 'normalized_sedia_consolidated_capture'
               for row in docs_first) == 2
    assert first['reused_document_count'] >= 1


def test_sedia_relations_preserve_occurrences_and_languages(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path, source='sedia')
    index = RAGIndex(tmp_path)
    with index.connect() as db:
        rows = [dict(row) for row in db.execute('''SELECT * FROM document_relations
            WHERE source='sedia' AND corpus_document_id IS NOT NULL
            ORDER BY source_id,document_occurrence_key''')]
    assert len(rows) == 3
    assert [row['document_occurrence_key'] for row in rows] == [
        'sedia-a-occ-1', 'sedia-a-occ-2', 'sedia-b-occ-1']
    assert {row['language'] for row in rows} == {None}
    assert {json.loads(row['provenance_json'])['variant_language'] for row in rows} == {'en', 'fr'}
    assert json.loads(rows[1]['provenance_json'])['result_page'] == 2


def test_capture_selection_uses_latest_complete_or_explicit_capture(tmp_path):
    _seed(tmp_path)
    latest = build_catalog(tmp_path, source='bdns', identifiers=['101'])
    assert [item['capture_id'] for item in latest['selected_captures']] == ['bdns-new']
    explicit = build_catalog(tmp_path, source='bdns', identifiers=['101'], capture_id='bdns-old')
    assert [item['capture_id'] for item in explicit['selected_captures']] == ['bdns-old']
    assert any(item['code'] == 'explicit_incomplete_capture' for item in explicit['details'])


def test_missing_representation_is_reported_without_inventing_content(tmp_path):
    corpus = _seed(tmp_path)
    corpus.record_capture('bdns', '202', 'unsupported', 'later', {}, 'completed')
    stored = ObjectStore(tmp_path).put([PDF])
    corpus.record_document('bdns', '202', 'unsupported', 'unsupported-doc', 'notice', {},
                           stored, 'downloaded')
    with corpus.connect() as db:
        document_id = db.execute("SELECT id FROM documents WHERE source='bdns' AND reference='unsupported-doc'").fetchone()['id']
    _process_manifest(tmp_path, 'bdns', '202', 'unsupported', document_id,
                      hashlib.sha256(b'raw').hexdigest(), normalized_kind='normalized_json', unsupported=True)
    with corpus.connect() as db:
        db.execute('UPDATE captures SET status=? WHERE id=?', ('completed', 'unsupported'))
    result = build_catalog(tmp_path, source='bdns', identifiers=['202'])
    assert result['documents'] == 1  # Solo el JSON normalizado de la convocatoria.
    assert any(item['code'] == 'representation_missing' for item in result['details'])


def test_cli_rag_build_and_status_are_local(tmp_path, capsys, monkeypatch):
    _seed(tmp_path)
    def no_network(*_args, **_kwargs):
        raise AssertionError('No se permite HTTP durante rag build')
    monkeypatch.setattr('httpx.Client.send', no_network)
    from public_grants.cli import main
    assert main(['rag', 'build', '--directory', str(tmp_path), '--source', 'sedia']) == 0
    built = json.loads(capsys.readouterr().out)
    assert built['documents'] > 0 and built['relations'] > 0
    assert main(['rag', 'status', '--directory', str(tmp_path)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['indexed_documents'] == built['documents']


def test_missing_selection_does_not_destroy_existing_catalog(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    prior = RAGIndex(tmp_path).status()
    with pytest.raises(ValueError, match='no coincide'):
        build_catalog(tmp_path, source='bdns', identifiers=['absent'])
    assert RAGIndex(tmp_path).status() == prior


def test_scoped_sync_preserves_other_sources_shared_docs_and_chunks(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    docs = index.list_documents()
    shared = next(row for row in docs if row['representation_type'] == 'docling_json')
    chunk_id = _add_chunk(index, shared['document_id'])
    bdns_json = next(row for row in docs if row['representation_type'] == 'normalized_json')
    bdns_chunk = _add_chunk(index, bdns_json['document_id'])

    build_catalog(tmp_path, source='sedia')
    with index.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM document_relations WHERE source='bdns'").fetchone()[0] == 2
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE chunk_id IN (?,?)',
                          (chunk_id, bdns_chunk)).fetchone()[0] == 2
        assert db.execute('SELECT COUNT(*) FROM chunk_occurrences WHERE occurrence_id=?',
                          (f'occ-{chunk_id}',)).fetchone()[0] == 1
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_scoped_topic_sync_removes_only_its_old_relations(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    shared = next(row for row in index.list_documents()
                  if row['representation_type'] == 'docling_json')
    chunk_id = _add_chunk(index, shared['document_id'])
    build_catalog(tmp_path, source='sedia', identifiers=['TOPIC-A'])
    with index.connect() as db:
        topics = {row[0] for row in db.execute(
            "SELECT DISTINCT source_id FROM document_relations WHERE source='sedia'")}
        assert topics == {'TOPIC-A', 'TOPIC-B'}
        # La relación seleccionada se repone de forma determinista y la de TOPIC-B sigue presente.
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE chunk_id=?', (chunk_id,)).fetchone()[0] == 1
        assert db.execute('SELECT COUNT(*) FROM chunk_occurrences WHERE chunk_id=?',
                          (chunk_id,)).fetchone()[0] == 1
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_filtered_bdns_sync_preserves_sedia_and_single_identifier(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    build_catalog(tmp_path, source='bdns', identifiers=['101'])
    index = RAGIndex(tmp_path)
    with index.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM document_relations WHERE source='sedia'").fetchone()[0] == 5
        assert db.execute("SELECT COUNT(*) FROM document_relations WHERE source='bdns'").fetchone()[0] == 2


def test_explicit_historical_capture_replaces_only_its_call_and_keeps_shared_chunk(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    shared = next(row for row in index.list_documents()
                  if row['representation_type'] == 'docling_json')
    chunk_id = _add_chunk(index, shared['document_id'])
    build_catalog(tmp_path, source='bdns', identifiers=['101'], capture_id='bdns-old')
    with index.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM document_relations "
                          "WHERE source='bdns' AND corpus_document_id IS NOT NULL").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM document_relations "
                          "WHERE source='sedia' AND indexed_document_id=?",
                          (shared['document_id'],)).fetchone()[0] == 3
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE chunk_id=?', (chunk_id,)).fetchone()[0] == 1
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_removed_topic_relation_does_not_remove_shared_document_or_chunk(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    shared = next(row for row in index.list_documents()
                  if row['representation_type'] == 'docling_json')
    chunk_id = _add_chunk(index, shared['document_id'], occurrence=False)
    with index.connect() as db:
        relation = db.execute("SELECT * FROM document_relations WHERE source='sedia' "
                              "AND source_id='TOPIC-A' AND corpus_document_id IS NOT NULL LIMIT 1").fetchone()
        db.execute('''INSERT INTO chunk_occurrences(
            occurrence_id,chunk_id,source,source_id,capture_id,corpus_document_id,
            document_occurrence_key,relation,language,provenance_json)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            ('occ-topic-a', chunk_id, relation['source'], relation['source_id'],
             relation['capture_id'], relation['corpus_document_id'],
             relation['document_occurrence_key'], relation['relation'], relation['language'],
             relation['provenance_json']))
    folder = tmp_path / 'derived/calls/sedia/TOPIC-A/sedia-a'
    manifest_path = folder / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['documents'] = [entry for entry in manifest['documents']
                             if entry.get('document_id') is None]
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    build_catalog(tmp_path, source='sedia', identifiers=['TOPIC-A'])
    with index.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM document_relations WHERE source='sedia' "
                          "AND source_id='TOPIC-A' AND corpus_document_id IS NOT NULL").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM document_relations WHERE source='sedia' "
                          "AND source_id='TOPIC-B' AND indexed_document_id=?",
                          (shared['document_id'],)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM chunk_occurrences WHERE occurrence_id='occ-topic-a'").fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE chunk_id=?', (chunk_id,)).fetchone()[0] == 1
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_explicit_rebuild_drops_chunks_but_not_corpus(tmp_path):
    corpus = _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    document = next(row for row in index.list_documents()
                    if row['representation_type'] == 'docling_json')
    _add_chunk(index, document['document_id'])
    before = hashlib.sha256(corpus.path.read_bytes()).hexdigest()
    result = build_catalog(tmp_path, rebuild=True)
    assert result['mode'] == 'rebuild'
    assert RAGIndex(tmp_path).status()['chunks'] == 0
    assert hashlib.sha256(corpus.path.read_bytes()).hexdigest() == before


def test_markdown_alternative_change_does_not_change_document_identity(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    old = next(row for row in index.list_documents() if row['representation_type'] == 'docling_json')
    chunk_id = _add_chunk(index, old['document_id'])
    md_path = tmp_path / 'derived/documents/shared/docling/document.md'
    md_hash = _write(tmp_path, 'derived/documents/shared/docling/document.md', '# revised markdown')
    for manifest in tmp_path.glob('derived/calls/*/*/*/manifest.json'):
        data = json.loads(manifest.read_text())
        for entry in data['documents']:
            for artifact in entry.get('representations', []):
                if artifact.get('kind') == 'markdown':
                    artifact['sha256'] = md_hash
        manifest.write_text(json.dumps(data, ensure_ascii=False))
    build_catalog(tmp_path)
    new = next(row for row in index.list_documents() if row['representation_type'] == 'docling_json')
    assert new['document_id'] == old['document_id']
    assert json.loads(new['alternate_representations_json'])[0]['sha256'] == md_hash
    assert index.status()['chunks'] == 1
    assert index.status()['chunk_occurrences'] == 1


def test_primary_representation_change_creates_new_identity_and_prunes_old_derivatives(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    old = next(row for row in index.list_documents() if row['representation_type'] == 'docling_json')
    _add_chunk(index, old['document_id'])
    new_hash = _write(tmp_path, 'derived/documents/shared/docling/document.json', {'texts': ['changed']})
    for manifest in tmp_path.glob('derived/calls/*/*/*/manifest.json'):
        data = json.loads(manifest.read_text())
        for entry in data['documents']:
            for artifact in entry.get('representations', []):
                if artifact.get('kind') == 'docling_json':
                    artifact['sha256'] = new_hash
        manifest.write_text(json.dumps(data, ensure_ascii=False))
    build_catalog(tmp_path)
    docs = [row for row in index.list_documents() if row['representation_type'] == 'docling_json']
    assert len(docs) == 1 and docs[0]['document_id'] != old['document_id']
    assert index.status()['chunks'] == 0


def test_cli_rebuild_flag_and_source_filter_keep_catalog_scope(tmp_path, capsys):
    _seed(tmp_path)
    build_catalog(tmp_path)
    from public_grants.cli import main
    assert main(['rag', 'build', '--directory', str(tmp_path), '--source', 'sedia']) == 0
    ordinary = json.loads(capsys.readouterr().out)
    assert ordinary['mode'] == 'sync'
    assert main(['rag', 'build', '--directory', str(tmp_path), '--rebuild']) == 0
    rebuilt = json.loads(capsys.readouterr().out)
    assert rebuilt['mode'] == 'rebuild'
    with RAGIndex(tmp_path).connect() as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_failed_scoped_sync_rolls_back_all_changes(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    with index.connect() as db:
        before = [tuple(row) for row in db.execute(
            "SELECT relation_id,indexed_document_id FROM document_relations "
            "WHERE source='bdns' ORDER BY relation_id")]
    invalid = DocumentRelation('invalid-relation', 'missing-document', 'bdns', '101',
                               'new-capture', None, None, 'notice', 'es')
    with pytest.raises(sqlite3.IntegrityError):
        index.sync([], [invalid], [], config_version='test', scope_calls={('bdns', '101')})
    with index.connect() as db:
        after = [tuple(row) for row in db.execute(
            "SELECT relation_id,indexed_document_id FROM document_relations "
            "WHERE source='bdns' ORDER BY relation_id")]
        assert before == after
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
