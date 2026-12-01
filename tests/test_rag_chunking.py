import hashlib
import json
import sqlite3

import pytest

from public_grants.corpus import CorpusIndex, ObjectStore
from public_grants.rag import (ChunkingConfig, RAGChunkService, RAGIndex,
                               StructuredDocumentReader, StructuralChunker, build_catalog)

from test_rag_catalog import PDF, _process_manifest, _seed, _write


def _blocks(texts, *, section=('Bases',), block_type='paragraph', group='section'):
    from public_grants.rag import DocumentBlock
    return [DocumentBlock(block_type, text, position, section, f'#/texts/{position}',
                          (f'#/texts/{position}',), page_start=position + 1,
                          group_key=group)
            for position, text in enumerate(texts)]


def test_deterministic_ids_section_grouping_and_header_boundaries():
    chunker = StructuralChunker(ChunkingConfig(5, 8, 2))
    blocks = _blocks(['uno dos', 'tres cuatro'], group='one') + _blocks(
        ['cinco seis'], section=('Otra',), group='two')
    first, limits = chunker.chunk('doc', 'docling_json', 'a' * 64, blocks)
    second, _ = chunker.chunk('doc', 'docling_json', 'a' * 64, blocks)
    assert [item.chunk_id for item in first] == [item.chunk_id for item in second]
    assert len(first) == 2 and limits == []
    assert first[0].text == 'uno dos\n\ntres cuatro'
    assert first[1].section_hierarchy == ('Otra',)


def test_long_text_is_divided_with_configured_overlap():
    text = ' '.join(f't{i}' for i in range(20))
    chunker = StructuralChunker(ChunkingConfig(6, 8, 2))
    chunks, _ = chunker.chunk('doc', 'normalized_json', 'b' * 64,
                              _blocks([text], group='long'))
    assert len(chunks) == 3
    left = chunks[0].text.split()
    right = chunks[1].text.split()
    assert left[-2:] == right[:2]
    assert all(chunk.token_estimate <= 8 for chunk in chunks)


def test_lists_remain_lists_and_tables_keep_header_and_split_rows():
    from public_grants.rag import DocumentBlock
    table = DocumentBlock('table', 'too big table', 0, ('Eligibility',), '#/tables/0',
        ('#/tables/0',), page_start=3, page_end=3, group_key='table',
        metadata={'table_ref': '#/tables/0', 'table_headers': ['Name', 'Value'],
                  'table_rows': [[f'row{i}', 'longvalue'] for i in range(7)],
                  'table_data_row_start': 1})
    blocks = [DocumentBlock('list', '- item A', 0, ('List section',), '#/texts/0',
                            ('#/texts/0',), group_key='list'), table]
    chunks, _ = StructuralChunker(ChunkingConfig(5, 10, 1)).chunk('d', 'docling_json', 'c'*64, blocks)
    assert chunks[0].block_type == 'list' and chunks[0].text == '- item A'
    table_chunks = chunks[1:]
    assert len(table_chunks) > 1
    assert all('| Name | Value |' in item.text for item in table_chunks)
    assert all(item.locator['table_ref'] == '#/tables/0' for item in table_chunks)
    assert table_chunks[0].locator['row_range'][0] == 1


def test_bdns_reader_keeps_nested_key_value_and_skips_technical_metadata(tmp_path):
    path = tmp_path / 'bdns.json'
    content = {'codigoBDNS': '945404', 'descripcion': 'Ayuda para agricultura',
               'entidad': {'nombre': 'Ministerio'},
               'processing_status': 'completed', 'sha256': 'secret',
               'documentos': [{'url': 'https://example.test/file.pdf'}]}
    sha = _write(tmp_path, 'bdns.json', content)
    reader = StructuredDocumentReader(tmp_path)
    result = reader.read({'representation_type': 'normalized_json', 'path': 'bdns.json',
                          'representation_sha256': sha})
    joined = '\n'.join(block.text for block in result.blocks)
    assert 'descripcion: Ayuda para agricultura' in joined
    assert 'entidad.nombre: Ministerio' in joined
    assert 'sha256' not in joined and 'processing_status' not in joined and 'example.test' not in joined
    assert all(block.source_path.startswith(('codigoBDNS', 'descripcion', 'entidad'))
               for block in result.blocks)


def test_bdns_ambiguous_business_keys_are_kept_but_known_technical_values_are_skipped(tmp_path):
    value = {'reference': 'Orden de bases 4/2026', 'identifier': 'ID-AYUDA-17',
             'language': 'es', 'original': 'Texto original de finalidad',
             'flags': [True, False], 'importe': 1250.5,
             'execution': {'run_id': 'run-secret'},
             'documentos': [{'url': 'https://example.test/convocatoria.pdf'}]}
    digest = _write(tmp_path, 'ambiguous.json', value)
    result = StructuredDocumentReader(tmp_path).read({'representation_type':'normalized_json',
        'path':'ambiguous.json','representation_sha256':digest})
    joined = '\n'.join(block.text for block in result.blocks)
    for expected in ('reference: Orden de bases 4/2026','identifier: ID-AYUDA-17',
                     'language: es','original: Texto original de finalidad',
                     'flags: true','flags: false','importe: 1250.5'):
        assert expected in joined
    assert 'run-secret' not in joined and 'example.test' not in joined


def test_table_without_explicit_header_keeps_first_economic_row(tmp_path):
    from types import SimpleNamespace
    from public_grants.rag import DocumentBlock
    from public_grants.rag.chunking import estimate_tokens
    cells = [
        SimpleNamespace(text='Importe máximo', column_header=False,
            start_row_offset_idx=0,end_row_offset_idx=1,start_col_offset_idx=0,end_col_offset_idx=1),
        SimpleNamespace(text='25.000 EUR', column_header=False,
            start_row_offset_idx=0,end_row_offset_idx=1,start_col_offset_idx=1,end_col_offset_idx=2),
        SimpleNamespace(text='Duración', column_header=False,
            start_row_offset_idx=1,end_row_offset_idx=2,start_col_offset_idx=0,end_col_offset_idx=1),
        SimpleNamespace(text='24 meses', column_header=False,
            start_row_offset_idx=1,end_row_offset_idx=2,start_col_offset_idx=1,end_col_offset_idx=2),
    ]
    item = SimpleNamespace(data=SimpleNamespace(grid=[cells[:2],cells[2:]]), captions=[],
        self_ref='#/tables/3', export_to_markdown=lambda doc: '| Importe máximo | 25.000 EUR |')
    text, metadata = StructuredDocumentReader._table_text(item, None)
    assert metadata['table_headers'] == []
    assert metadata['table_rows'][0] == ['Importe máximo','25.000 EUR']
    assert metadata['header_explicit'] is False
    assert '25.000 EUR' in text and '---' not in text
    block = DocumentBlock('table', text, 0, (), '#/tables/3', ('#/tables/3',),
        group_key='table', metadata=metadata)
    chunks, limitations = StructuralChunker(ChunkingConfig(2,3,0)).chunk(
        'doc','docling_json','a'*64,[block])
    assert any('Importe máximo' in chunk.text and '25.000 EUR' in chunk.text for chunk in chunks)
    oversized = next((item for item in limitations if item['code']=='chunk_exceeds_max_tokens'),None)
    assert oversized and chunks[0].chunk_id in oversized['detail']
    assert str(estimate_tokens(chunks[0].text)) in oversized['detail']


def test_bdns_ambiguous_business_keys_are_kept_but_known_technical_values_are_skipped(tmp_path):
    value = {'reference': 'Orden de bases 4/2026', 'identifier': 'ID-AYUDA-17',
             'language': 'es', 'original': 'Texto original de finalidad',
             'flags': [True, False], 'importe': 1250.5,
             'execution': {'run_id': 'run-secret'},
             'documentos': [{'url': 'https://example.test/convocatoria.pdf'}]}
    digest = _write(tmp_path, 'ambiguous.json', value)
    result = StructuredDocumentReader(tmp_path).read({'representation_type':'normalized_json',
        'path':'ambiguous.json','representation_sha256':digest})
    joined = '\n'.join(block.text for block in result.blocks)
    for expected in ('reference: Orden de bases 4/2026','identifier: ID-AYUDA-17',
                     'language: es','original: Texto original de finalidad',
                     'flags: true','flags: false','importe: 1250.5'):
        assert expected in joined
    assert 'run-secret' not in joined and 'example.test' not in joined


def test_table_without_explicit_header_keeps_first_economic_row(tmp_path):
    from types import SimpleNamespace
    from public_grants.rag import DocumentBlock
    from public_grants.rag.chunking import estimate_tokens
    cells = [
        SimpleNamespace(text='Importe máximo', column_header=False,
            start_row_offset_idx=0,end_row_offset_idx=1,start_col_offset_idx=0,end_col_offset_idx=1),
        SimpleNamespace(text='25.000 EUR', column_header=False,
            start_row_offset_idx=0,end_row_offset_idx=1,start_col_offset_idx=1,end_col_offset_idx=2),
        SimpleNamespace(text='Duración', column_header=False,
            start_row_offset_idx=1,end_row_offset_idx=2,start_col_offset_idx=0,end_col_offset_idx=1),
        SimpleNamespace(text='24 meses', column_header=False,
            start_row_offset_idx=1,end_row_offset_idx=2,start_col_offset_idx=1,end_col_offset_idx=2),
    ]
    item = SimpleNamespace(data=SimpleNamespace(grid=[cells[:2],cells[2:]]), captions=[],
        self_ref='#/tables/3', export_to_markdown=lambda doc: '| Importe máximo | 25.000 EUR |')
    text, metadata = StructuredDocumentReader._table_text(item, None)
    assert metadata['table_headers'] == []
    assert metadata['table_rows'][0] == ['Importe máximo','25.000 EUR']
    assert metadata['header_explicit'] is False
    assert '25.000 EUR' in text and '---' not in text
    block = DocumentBlock('table', text, 0, (), '#/tables/3', ('#/tables/3',),
        group_key='table', metadata=metadata)
    chunks, limitations = StructuralChunker(ChunkingConfig(2,3,0)).chunk(
        'doc','docling_json','a'*64,[block])
    assert any('Importe máximo' in chunk.text and '25.000 EUR' in chunk.text for chunk in chunks)
    oversized = next((item for item in limitations if item['code']=='chunk_exceeds_max_tokens'),None)
    assert oversized and chunks[0].chunk_id in oversized['detail']
    assert str(estimate_tokens(chunks[0].text)) in oversized['detail']


def _sedia_artifact(variants):
    return {'artifact_type': 'derived_sedia_consolidated_capture',
        'artifact_version': 1, 'source': 'sedia', 'source_id': 'TOPIC-X', 'capture_id': 'cap',
        'pagination': {'completion': 'complete'}, 'derived_from': {'pages': []},
        'variants': variants}


def test_sedia_variants_are_separate_duplicate_appearances_deduplicate_content(tmp_path):
    record = {'language': 'en', 'content': 'English conditions',
              'metadata': {'title': ['English title'], 'url': ['https://example.test/doc']},
              'document_occurrences': [{'url': 'https://example.test/doc'}]}
    variants = [
        {'reference': 'V-en', 'appearances': [
            {'page': 1, 'position': 2, 'identity': {'language': 'en'}, 'original': {'path': 'page-1.json'}, 'record': record},
            {'page': 2, 'position': 1, 'identity': {'language': 'en'}, 'original': {'path': 'page-2.json'}, 'record': record}]},
        {'reference': 'V-fr', 'appearances': [
            {'page': 1, 'position': 3, 'identity': {'language': 'fr'}, 'original': {'path': 'page-1.json'},
             'record': {'language': 'fr', 'content': 'Conditions françaises'}}]},
    ]
    sha = _write(tmp_path, 'sedia.json', _sedia_artifact(variants))
    result = StructuredDocumentReader(tmp_path).read({'representation_type':
        'normalized_sedia_consolidated_capture', 'path': 'sedia.json', 'representation_sha256': sha})
    chunks, _ = StructuralChunker().chunk('sedia-doc', result.representation_type,
                                          result.representation_sha256, result.blocks)
    en = [item for item in chunks if item.locator.get('variant_reference') == 'V-en']
    fr = [item for item in chunks if item.locator.get('variant_reference') == 'V-fr']
    assert len(en) == 2  # content y título; las dos apariciones idénticas comparten chunks.
    assert all(len(item.locator['variant_occurrences']) == 2 for item in en)
    assert len(fr) == 1 and fr[0].locator['variant_language'] == 'fr'
    assert all('example.test' not in item.text for item in chunks)
    assert all('V-en' not in item.text for item in en)


def test_sedia_substantive_duplicate_appearance_is_not_lost(tmp_path):
    artifact = _sedia_artifact([{'reference': 'same-ref', 'appearances': [
        {'page': 1, 'position': 1, 'record': {'content': 'Texto inicial'}},
        {'page': 2, 'position': 3, 'record': {'content': 'Texto modificado'}}]}])
    sha = _write(tmp_path, 'sedia.json', artifact)
    read = StructuredDocumentReader(tmp_path).read({'representation_type':
        'normalized_sedia_consolidated_capture', 'path': 'sedia.json', 'representation_sha256': sha})
    chunks, _ = StructuralChunker().chunk('doc', read.representation_type,
                                          read.representation_sha256, read.blocks)
    assert {item.text for item in chunks} == {'content: Texto inicial', 'content: Texto modificado'}


def test_sedia_variant_chunks_get_occurrences_for_only_their_appearances(tmp_path):
    corpus = _seed(tmp_path)
    manifest_path = tmp_path / 'derived/calls/sedia/TOPIC-A/sedia-a/manifest.json'
    manifest = json.loads(manifest_path.read_text())
    normalized_entry = manifest['documents'][0]
    normalized_path = normalized_entry['representations'][0]['path']
    artifact = _sedia_artifact([
        {'reference': 'A-en', 'appearances': [
            {'page': 1, 'position': 1, 'identity': {'language': 'en'},
             'original': {'path': 'pages/p1.json', 'sha256': 'a'*64},
             'record': {'content': 'Specific English text'}},
            {'page': 2, 'position': 1, 'identity': {'language': 'en'},
             'original': {'path': 'pages/p2.json', 'sha256': 'b'*64},
             'record': {'content': 'Specific English text'}}]},
        {'reference': 'A-fr', 'appearances': [
            {'page': 1, 'position': 2, 'identity': {'language': 'fr'},
             'original': {'path': 'pages/p1.json', 'sha256': 'a'*64},
             'record': {'content': 'Texte français'}}]},
    ])
    artifact['derived_from']['pages'] = [{'page': 1, 'sha256': 'a'*64}, {'page': 2, 'sha256': 'b'*64}]
    digest = _write(tmp_path, normalized_path, artifact)
    normalized_entry['representations'][0]['sha256'] = digest
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    build_catalog(tmp_path, source='sedia', identifiers=['TOPIC-A'])
    RAGChunkService(tmp_path).build(source='sedia', identifiers=['TOPIC-A'])
    with RAGIndex(tmp_path).connect() as db:
        rows = [dict(row) for row in db.execute('''SELECT c.text,o.source_id,o.language,
            o.document_occurrence_key,o.provenance_json FROM chunk_occurrences o
            JOIN chunks c USING(chunk_id) WHERE o.source='sedia' AND o.source_id='TOPIC-A'
            AND o.relation='sedia_variant_content' ORDER BY o.language,o.document_occurrence_key''')]
    assert len(rows) == 3
    assert all(row['language'] is None for row in rows)
    assert sum(json.loads(row['provenance_json'])['variant_language'] == 'en' for row in rows) == 2
    assert sum(json.loads(row['provenance_json'])['variant_language'] == 'fr' for row in rows) == 1
    assert {row['text'] for row in rows} == {'content: Specific English text', 'content: Texte français'}
    assert all(json.loads(row['provenance_json'])['result_page'] in {1, 2} for row in rows)


def test_docling_reader_uses_public_docling_core_model_and_page_provenance(tmp_path):
    docling_core = pytest.importorskip('docling_core')
    from docling_core.types.doc import (DoclingDocument, DocItemLabel, GroupLabel,
                                        ProvenanceItem, BoundingBox, TableData, TableCell)
    document = DoclingDocument(name='fixture')
    provenance = ProvenanceItem(page_no=7, bbox=BoundingBox(l=0, t=1, r=1, b=0), charspan=(0, 12))
    document.add_heading('Eligibility', level=1, prov=provenance)
    document.add_text(label=DocItemLabel.PARAGRAPH, text='Applicants must be eligible.',
                      orig='Applicants must be eligible.', prov=provenance)
    document.add_text(label=DocItemLabel.FOOTNOTE, text='Except as provided in Article 4.',
                      orig='Except as provided in Article 4.', prov=provenance)
    document.add_text(label=DocItemLabel.FOOTNOTE, text='Except as provided in Article 4.',
                      orig='Except as provided in Article 4.', prov=provenance)
    list_group = document.add_group(label=GroupLabel.LIST, name='requirements')
    document.add_text(label=DocItemLabel.LIST_ITEM, text='Submit a signed form.',
                      prov=provenance, parent=list_group)
    table_data = TableData(num_rows=2, num_cols=2, table_cells=[
        TableCell(start_row_offset_idx=0, end_row_offset_idx=1,
                  start_col_offset_idx=0, end_col_offset_idx=1, text='Requirement', column_header=True),
        TableCell(start_row_offset_idx=0, end_row_offset_idx=1,
                  start_col_offset_idx=1, end_col_offset_idx=2, text='Value', column_header=True),
        TableCell(start_row_offset_idx=1, end_row_offset_idx=2,
                  start_col_offset_idx=0, end_col_offset_idx=1, text='Duration'),
        TableCell(start_row_offset_idx=1, end_row_offset_idx=2,
                  start_col_offset_idx=1, end_col_offset_idx=2, text='12 months'),
    ])
    document.add_table(data=table_data, prov=provenance)
    sha = _write(tmp_path, 'docling.json', document.export_to_dict())
    result = StructuredDocumentReader(tmp_path).read({'representation_type': 'docling_json',
        'path': 'docling.json', 'representation_sha256': sha,
        'alternate_representations_json': '[]'})
    assert result.valid and result.blocks
    paragraph = result.blocks[0]
    assert paragraph.block_type == 'paragraph'
    assert paragraph.section_hierarchy == ('Eligibility',)
    assert (paragraph.page_start, paragraph.page_end) == (7, 7)
    assert paragraph.source_path.startswith('#/texts/')
    assert any(block.block_type == 'list' for block in result.blocks)
    assert any(block.block_type == 'footnote' and 'Article 4' in block.text for block in result.blocks)
    assert any(block.block_type == 'footnote' and 'Article 4' in block.text for block in result.blocks)
    table = next(block for block in result.blocks if block.block_type == 'table')
    assert table.metadata['table_headers'] == ['Requirement', 'Value']
    assert table.metadata['table_rows'] == [['Duration', '12 months']]
    assert table.page_start == 7 and table.metadata['table_ref'].startswith('#/tables/')


def test_docling_markdown_fallback_hash_is_chunk_identity(tmp_path):
    _write(tmp_path, 'broken.json', {'not': 'docling'})
    md_hash = _write(tmp_path, 'document.md', '# Heading\n\nFallback content.')
    document = {'representation_type': 'docling_json', 'path': 'broken.json',
        'representation_sha256': hashlib.sha256((tmp_path/'broken.json').read_bytes()).hexdigest(),
        'alternate_representations_json': json.dumps([{'kind': 'markdown', 'path': 'document.md', 'sha256': md_hash}])}
    first = StructuredDocumentReader(tmp_path).read(document)
    chunks_a, _ = StructuralChunker().chunk('d', first.representation_type, first.representation_sha256, first.blocks)
    _write(tmp_path, 'document.md', '# Heading\n\nChanged fallback content.')
    document['alternate_representations_json'] = json.dumps([{'kind': 'markdown', 'path': 'document.md',
        'sha256': hashlib.sha256((tmp_path/'document.md').read_bytes()).hexdigest()}])
    second = StructuredDocumentReader(tmp_path).read(document)
    chunks_b, _ = StructuralChunker().chunk('d', second.representation_type, second.representation_sha256, second.blocks)
    assert first.representation_type == 'markdown'
    assert chunks_a[0].chunk_id != chunks_b[0].chunk_id


def test_malformed_docling_without_markdown_records_limitation(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    doc = next(item for item in index.list_documents() if item['representation_type'] == 'docling_json')
    with index.connect() as db:
        db.execute("UPDATE indexed_documents SET alternate_representations_json='[]' WHERE document_id=?",
                   (doc['document_id'],))
    result = RAGChunkService(tmp_path).build()
    with index.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE indexed_document_id=?',
                          (doc['document_id'],)).fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM chunk_limitations WHERE indexed_document_id=?',
                          (doc['document_id'],)).fetchone()[0] > 0
    assert any(item['code'] in {'docling_json_unusable', 'docling_json_empty'}
               for item in result['details'])


def test_reused_chunks_preserve_existing_limitations(tmp_path):
    _seed(tmp_path); build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    document = index.list_documents()[0]
    limitation = {'limitation_id':'stable-limit','code':'table_header_structure_unknown',
                  'path':'#/tables/0','detail':'No hay marca explícita de cabecera'}
    index.sync_chunks([{'document_id':document['document_id'],'replace':True,'valid':False,
        'representation_type':document['representation_type'],'representation_sha256':document['representation_sha256'],
        'source_representation_type':document['representation_type'],
        'source_representation_sha256':document['representation_sha256'],
        'chunking_version':'test','chunks':[],'limitations':[limitation]}],{})
    index.sync_chunks([{'document_id':document['document_id'],'replace':False,'valid':True,
        'chunks':[],'limitations':[]}],{})
    with index.connect() as db:
        row=db.execute('SELECT code,detail FROM chunk_limitations WHERE limitation_id=?',
                       ('stable-limit',)).fetchone()
    assert tuple(row)==('table_header_structure_unknown','No hay marca explícita de cabecera')


def test_reused_chunks_preserve_existing_limitations(tmp_path):
    _seed(tmp_path); build_catalog(tmp_path)
    index = RAGIndex(tmp_path)
    document = index.list_documents()[0]
    limitation = {'limitation_id':'stable-limit','code':'table_header_structure_unknown',
                  'path':'#/tables/0','detail':'No hay marca explícita de cabecera'}
    index.sync_chunks([{'document_id':document['document_id'],'replace':True,'valid':False,
        'representation_type':document['representation_type'],'representation_sha256':document['representation_sha256'],
        'source_representation_type':document['representation_type'],
        'source_representation_sha256':document['representation_sha256'],
        'chunking_version':'test','chunks':[],'limitations':[limitation]}],{})
    index.sync_chunks([{'document_id':document['document_id'],'replace':False,'valid':True,
        'chunks':[],'limitations':[]}],{})
    with index.connect() as db:
        row=db.execute('SELECT code,detail FROM chunk_limitations WHERE limitation_id=?',
                       ('stable-limit',)).fetchone()
    assert tuple(row)==('table_header_structure_unknown','No hay marca explícita de cabecera')


def test_chunk_service_persists_shared_occurrences_idempotently_and_is_local(tmp_path, monkeypatch):
    corpus = _seed(tmp_path)
    build_catalog(tmp_path)
    before_db = hashlib.sha256(corpus.path.read_bytes()).hexdigest()
    before_files = {p.relative_to(tmp_path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in tmp_path.rglob('*') if p.is_file() and 'rag' not in p.parts}
    def forbidden(*args, **kwargs):
        raise AssertionError('chunking no debe usar HTTP ni Docling converter')
    monkeypatch.setattr('httpx.Client.send', forbidden)
    monkeypatch.setattr('public_grants.processing.DocumentProcessingService._converter', forbidden)
    service = RAGChunkService(tmp_path)
    first = service.build()
    first_rows = service.inspect(limit=100)
    second = service.build()
    second_rows = service.inspect(limit=100)
    index = RAGIndex(tmp_path)
    with index.connect() as db:
        shared = db.execute("SELECT document_id FROM indexed_documents WHERE representation_type='docling_json'").fetchone()[0]
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE indexed_document_id=?', (shared,)).fetchone()[0] > 0
        assert db.execute('SELECT COUNT(DISTINCT source_id) FROM chunk_occurrences o JOIN chunks c USING(chunk_id) '
                          'WHERE c.indexed_document_id=?', (shared,)).fetchone()[0] == 3
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert first['chunks'] == second['chunks']
    assert [r['chunk_id'] for r in first_rows] == [r['chunk_id'] for r in second_rows]
    assert first['generated_documents'] > 0 and second['reused_documents'] == second['selected_documents']
    assert hashlib.sha256(corpus.path.read_bytes()).hexdigest() == before_db
    assert before_files == {p.relative_to(tmp_path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in tmp_path.rglob('*') if p.is_file() and 'rag' not in p.parts}


def test_chunk_filter_and_relation_refresh_preserve_other_source(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    service = RAGChunkService(tmp_path)
    service.build()
    index = RAGIndex(tmp_path)
    with index.connect() as db:
        before = db.execute("SELECT COUNT(*) FROM chunks c JOIN indexed_documents d "
                            "ON c.indexed_document_id=d.document_id "
                            "WHERE d.representation_type='normalized_json'").fetchone()[0]
    result = service.build(source='sedia', identifiers=['TOPIC-A'])
    with index.connect() as db:
        after = db.execute("SELECT COUNT(*) FROM chunks c JOIN indexed_documents d "
                           "ON c.indexed_document_id=d.document_id "
                           "WHERE d.representation_type='normalized_json'").fetchone()[0]
        assert before == after
        assert db.execute("SELECT COUNT(*) FROM chunk_occurrences WHERE source='bdns'").fetchone()[0] > 0
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    assert result['selected_documents'] > 0


def test_chunk_config_change_replaces_only_selected_document_chunks(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    base = RAGChunkService(tmp_path)
    base.build()
    index = RAGIndex(tmp_path)
    doc = next(item for item in index.list_documents() if item['representation_type'] == 'normalized_json')
    old = index.chunks_for_documents([doc['document_id']])[doc['document_id']]
    changed = RAGChunkService(tmp_path, config=ChunkingConfig(20, 30, 5))
    changed.build(source='bdns', identifiers=['101'])
    new = index.chunks_for_documents([doc['document_id']])[doc['document_id']]
    assert old and new and old[0].chunking_version != new[0].chunking_version
    assert all(item.chunking_version == ChunkingConfig(20, 30, 5).fingerprint for item in new)


def test_changed_primary_representation_invalidates_only_its_chunks(tmp_path):
    _seed(tmp_path)
    build_catalog(tmp_path)
    service = RAGChunkService(tmp_path)
    service.build()
    index = RAGIndex(tmp_path)
    old_document = next(item for item in index.list_documents()
                        if item['representation_type'] == 'normalized_json')
    old_chunks = index.chunks_for_documents([old_document['document_id']])[old_document['document_id']]
    shared_document = next(item for item in index.list_documents()
                           if item['representation_type'] == 'docling_json')
    shared_chunks = index.chunks_for_documents([shared_document['document_id']])[shared_document['document_id']]
    manifest_path = tmp_path / 'derived/calls/bdns/101/bdns-new/manifest.json'
    manifest = json.loads(manifest_path.read_text())
    entry = next(item for item in manifest['documents'] if item.get('document_id') is None)
    normalized_path = entry['representations'][0]['path']
    digest = _write(tmp_path, normalized_path, {'version': 1, 'record': 'modified 101'})
    entry['representations'][0]['sha256'] = digest
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    build_catalog(tmp_path, source='bdns', identifiers=['101'])
    with index.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE indexed_document_id=?',
                          (old_document['document_id'],)).fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM chunks WHERE indexed_document_id=?',
                          (shared_document['document_id'],)).fetchone()[0] == len(shared_chunks)
    service.build(source='bdns', identifiers=['101'])
    with index.connect() as db:
        new_doc_id = db.execute("SELECT document_id FROM indexed_documents "
                                "WHERE representation_type='normalized_json'").fetchone()[0]
        new_chunks = db.execute('SELECT chunk_id FROM chunks WHERE indexed_document_id=?',
                                (new_doc_id,)).fetchall()
        assert new_doc_id != old_document['document_id']
        assert new_chunks and {row['chunk_id'] for row in new_chunks}.isdisjoint(
            {item.chunk_id for item in old_chunks})


def test_markdown_alternative_change_does_not_rechunk_docling_primary(tmp_path, monkeypatch):
    pytest.importorskip('docling_core')
    from docling_core.types.doc import DoclingDocument, DocItemLabel
    _seed(tmp_path)
    document = DoclingDocument(name='shared')
    document.add_heading('Shared section', level=1)
    document.add_text(label=DocItemLabel.PARAGRAPH, text='Stable structured primary content.')
    json_path = 'derived/documents/shared/docling/document.json'
    md_path = 'derived/documents/shared/docling/document.md'
    json_hash = _write(tmp_path, json_path, document.export_to_dict())
    for manifest_path in tmp_path.glob('derived/calls/*/*/*/manifest.json'):
        manifest = json.loads(manifest_path.read_text())
        for entry in manifest['documents']:
            for artifact in entry.get('representations', []):
                if artifact.get('kind') == 'docling_json':
                    artifact['sha256'] = json_hash
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    build_catalog(tmp_path)
    service = RAGChunkService(tmp_path)
    service.build()
    index = RAGIndex(tmp_path)
    doc_id = next(item['document_id'] for item in index.list_documents()
                  if item['representation_type'] == 'docling_json')
    old_chunks = [item.chunk_id for item in index.chunks_for_documents([doc_id])[doc_id]]
    md_hash = _write(tmp_path, md_path, '# changed alternative')
    for manifest_path in tmp_path.glob('derived/calls/*/*/*/manifest.json'):
        manifest = json.loads(manifest_path.read_text())
        for entry in manifest['documents']:
            for artifact in entry.get('representations', []):
                if artifact.get('kind') == 'markdown':
                    artifact['sha256'] = md_hash
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False))
    build_catalog(tmp_path)
    monkeypatch.setattr(StructuredDocumentReader, 'read',
                        lambda *_args, **_kwargs: pytest.fail('No debe releer la primaria Docling'))
    result = service.build()
    new_chunks = [item.chunk_id for item in index.chunks_for_documents([doc_id])[doc_id]]
    assert new_chunks == old_chunks
    assert result['reused_documents'] == result['selected_documents']


def test_schema_v1_migration_keeps_existing_documents_and_chunks(tmp_path):
    path = tmp_path / 'old.sqlite3'
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE rag_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE indexed_documents(document_id TEXT PRIMARY KEY, source_content_id TEXT NOT NULL,
          source_content_sha256 TEXT, representation_id TEXT NOT NULL, representation_sha256 TEXT NOT NULL,
          representation_type TEXT NOT NULL,path TEXT NOT NULL,language TEXT,processing_fingerprint TEXT NOT NULL,
          metadata_json TEXT NOT NULL,alternate_representations_json TEXT NOT NULL,config_version TEXT NOT NULL,
          UNIQUE(source_content_id,representation_id));
        CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY,indexed_document_id TEXT NOT NULL,text TEXT NOT NULL,
          position INTEGER NOT NULL,block_type TEXT NOT NULL,section_hierarchy_json TEXT NOT NULL,
          locator_json TEXT NOT NULL,page_start INTEGER,page_end INTEGER,chunking_version TEXT NOT NULL,
          FOREIGN KEY(indexed_document_id) REFERENCES indexed_documents(document_id));
        INSERT INTO indexed_documents VALUES('d','c',NULL,'r','a','normalized_json','x.json',NULL,'fp','{}','[]','v1');
        INSERT INTO chunks VALUES('c1','d','text',0,'field','[]','{}',NULL,NULL,'v1');
        PRAGMA user_version=1;
    ''')
    db.close()
    index = RAGIndex(tmp_path, path=path)
    with index.connect() as db:
        row = db.execute("SELECT text,representation_type,representation_sha256 FROM chunks WHERE chunk_id='c1'").fetchone()
        assert tuple(row) == ('text', '', '')
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_cli_chunk_status_and_inspect(tmp_path, capsys):
    _seed(tmp_path)
    build_catalog(tmp_path)
    from public_grants.cli import main
    assert main(['rag', 'chunk', '--directory', str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['chunks'] > 0 and result['chunk_occurrences'] > 0
    assert main(['rag', 'status', '--directory', str(tmp_path)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['documents_chunked'] > 0
    assert main(['rag', 'inspect', '--directory', str(tmp_path), '--source', 'bdns', '--id', '101', '--limit', '2']) == 0
    inspect = json.loads(capsys.readouterr().out)
    assert len(inspect) <= 2
    assert {'chunk_id', 'text', 'locator', 'section_hierarchy', 'provenance'} <= set(inspect[0])
