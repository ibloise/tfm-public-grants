import json

import pytest

from public_grants.rag import (ChunkingConfig, IndexedDocument, LexicalConfig, LexicalIndex,
    LexicalRetriever, RAGIndex, RetrievalQuery, RetrievalScope, build_match_query)


def _fixture_index(root, *, occurrences=1):
    index = RAGIndex(root)
    document = IndexedDocument('doc-a', 'sha256:source-a', 'a'*64, 'rep-a', 'b'*64,
        'docling_json', 'derived/a.json', None, 'processing-v1')
    relation = {
        'relation_id':'rel-a','indexed_document_id':'doc-a','source':'sedia',
        'source_id':'TOPIC-A','capture_id':'capture-a','corpus_document_id':7,
        'document_occurrence_key':'occ-a','relation':'sedia_regulatory_or_complementary',
        'language':None,'provenance':{'variant_language':'es','result_page':2,
                                    'result_position':4,'url':'https://example.test/a.pdf'}
    }
    index.sync([document], [__import__('public_grants.rag.models', fromlist=['DocumentRelation']).DocumentRelation(**relation)],
        [], config_version='rag-catalog-v2')
    with index.connect() as db:
        db.execute("INSERT OR REPLACE INTO rag_meta(key,value) VALUES ('chunker_code_version','structural-v2')")
        db.execute("INSERT OR REPLACE INTO rag_meta(key,value) VALUES ('chunking_configuration_fingerprint',?)",
                   (ChunkingConfig().fingerprint,))
        for chunk_id, text, context, position in [
            ('chunk-a','eligible applicants receive funding 2.500 euros','Eligibility',0),
            ('chunk-b','eligibility and applicant requirements','Scope',1),
            ('chunk-c','Subvención máxima de 25.000 EUR para beneficiarios','Cuantías',2),
        ]:
            db.execute('''INSERT INTO chunks(chunk_id,indexed_document_id,text,position,block_type,
                section_hierarchy_json,locator_json,page_start,page_end,chunking_version,
                representation_type,representation_sha256,token_estimate,context_text)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (chunk_id,'doc-a',text,position,'paragraph','[]',json.dumps({'source_refs':['#/texts/0']}),
                 7,7,'config-v2','docling_json','b'*64,len(text.split()),context))
        relation_generation = db.execute('''SELECT generation FROM document_relation_state
            WHERE indexed_document_id='doc-a' ''').fetchone()[0]
        db.execute('''INSERT INTO chunk_builds(indexed_document_id,representation_type,representation_sha256,
            chunking_version,source_representation_type,source_representation_sha256,relations_generation)
            VALUES ('doc-a','docling_json',? ,?,'docling_json',?,?)''',
            ('b'*64,ChunkingConfig().fingerprint,'b'*64,relation_generation))
        for i in range(occurrences):
            source_id, capture_id = ('TOPIC-A','capture-a') if i == 0 else ('TOPIC-B','capture-b')
            db.execute('''INSERT INTO chunk_occurrences(occurrence_id,chunk_id,source,source_id,capture_id,
                corpus_document_id,document_occurrence_key,relation,language,provenance_json)
                VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (f'occ-{i}','chunk-a','sedia',source_id,capture_id,7,f'key-{i}',
                 'sedia_regulatory_or_complementary',None,
                 json.dumps({'variant_language':'en' if i == 0 else 'fr','result_page':i+1,
                             'result_position':i+1,'url':f'https://example.test/{i}.pdf'})))
        db.execute('''INSERT INTO chunk_occurrences(occurrence_id,chunk_id,source,source_id,capture_id,
            corpus_document_id,document_occurrence_key,relation,language,provenance_json)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            ('occ-b','chunk-b','sedia','TOPIC-A','capture-a',7,'key-b',
             'sedia_regulatory_or_complementary',None,json.dumps({'variant_language':'es'})))
        db.execute('''INSERT INTO chunk_occurrences(occurrence_id,chunk_id,source,source_id,capture_id,
            corpus_document_id,document_occurrence_key,relation,language,provenance_json)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            ('occ-c','chunk-c','sedia','TOPIC-A','capture-a',7,'key-c',
             'sedia_regulatory_or_complementary',None,json.dumps({'variant_language':'es'})))
        occurrence_generation=db.execute("SELECT generation FROM document_occurrence_state WHERE indexed_document_id='doc-a'").fetchone()[0]
        db.execute("UPDATE chunk_builds SET occurrences_generation=? WHERE indexed_document_id='doc-a'",
                   (occurrence_generation,))
    return index


def test_standard_match_quotes_terms_and_preserves_original_query():
    assert build_match_query('eligible OR "applicant" (funding)-2027') == (
        '"eligible" OR "OR" OR "applicant" OR "funding" OR "2027"')
    with pytest.raises(ValueError):
        build_match_query(' --- ')
    assert build_match_query('NEAR(eligible applicant)', raw_match=True) == 'NEAR(eligible applicant)'


def test_lexical_sync_bm25_scope_provenance_and_cardinality(tmp_path):
    index = _fixture_index(tmp_path, occurrences=125)
    lexical = LexicalIndex(tmp_path)
    first = lexical.sync()
    assert first['indexed_chunks'] == first['chunks'] == 3
    assert first['fts_entries'] == 3
    assert lexical.sync()['changed_entries'] == 0
    before_occurrences = index.status()['chunk_occurrences']
    rebuilt = lexical.sync(rebuild=True)
    assert rebuilt['changed_entries'] == 3 and rebuilt['indexed_chunks'] == 3
    assert index.status()['chunk_occurrences'] == before_occurrences
    retriever = LexicalRetriever(tmp_path, config=LexicalConfig())
    result = retriever.retrieve(RetrievalQuery('eligible applicant funding',
        RetrievalScope(calls=(('sedia','TOPIC-A'),), capture_ids=('capture-a',),
                       variant_languages=('en',)), top_k=10, max_occurrences_per_hit=3))
    assert [hit.chunk_id for hit in result.hits] == ['chunk-a']
    hit = result.hits[0]
    assert hit.rank == 1 and hit.score_order == 'lower_is_better'
    assert hit.occurrence_count == 1
    assert len(hit.occurrences) == 1 and not hit.occurrences_truncated
    assert hit.document_language is None
    assert hit.occurrences[0]['variant_language'] == 'en'
    accent = retriever.retrieve(RetrievalQuery('subvencion',
        RetrievalScope(calls=(('sedia','TOPIC-A'),))))
    assert [item.chunk_id for item in accent.hits] == ['chunk-c']
    cardinality = retriever.retrieve(RetrievalQuery('eligible',
        RetrievalScope(), max_occurrences_per_hit=3))
    assert cardinality.hits[0].chunk_id == 'chunk-a'
    assert cardinality.hits[0].occurrence_count == 125
    assert len(cardinality.hits[0].occurrences) == 3
    assert cardinality.hits[0].occurrences_truncated


def test_relational_filters_must_match_same_occurrence_and_limit_after_scope(tmp_path):
    _fixture_index(tmp_path, occurrences=3)
    lexical = LexicalIndex(tmp_path); lexical.sync()
    retriever = LexicalRetriever(tmp_path)
    # TOPIC-B and capture-a occur on different rows; their conjunction matches none.
    impossible = retriever.retrieve(RetrievalQuery('eligible',
        RetrievalScope(calls=(('sedia','TOPIC-B'),), capture_ids=('capture-a',))))
    assert impossible.hits == ()
    # A globally matching chunk is eligible in the requested call and is not lost to a global top-k.
    scoped = retriever.retrieve(RetrievalQuery('eligible applicant requirements',
        RetrievalScope(calls=(('sedia','TOPIC-A'),)), top_k=1))
    assert len(scoped.hits) == 1
    assert scoped.hits[0].occurrences[0]['source_id'] == 'TOPIC-A'


def test_obsolete_index_detected_and_rebuild_only_reindexes_chunks(tmp_path):
    index = _fixture_index(tmp_path)
    lexical = LexicalIndex(tmp_path); lexical.sync()
    with index.connect() as db:
        db.execute("UPDATE chunks SET text='changed content' WHERE chunk_id='chunk-a'")
    with pytest.raises(RuntimeError, match='obsoleto'):
        LexicalRetriever(tmp_path).retrieve(RetrievalQuery('changed'))
    rebuilt = lexical.sync()
    assert rebuilt['synchronized'] and rebuilt['changed_entries'] == 1
    assert LexicalRetriever(tmp_path).retrieve(RetrievalQuery('changed')).hits
    with index.connect() as db:
        db.execute("DELETE FROM chunk_occurrences WHERE chunk_id='chunk-b'")
        db.execute("DELETE FROM chunks WHERE chunk_id='chunk-b'")
        generation=db.execute("SELECT generation FROM document_occurrence_state WHERE indexed_document_id='doc-a'").fetchone()[0]
        db.execute("UPDATE chunk_builds SET occurrences_generation=? WHERE indexed_document_id='doc-a'",(generation,))
    assert not lexical.status()['synchronized']
    assert lexical.sync()['indexed_chunks'] == 2


def test_query_validation_capture_validation_and_raw_syntax_error(tmp_path):
    _fixture_index(tmp_path)
    LexicalIndex(tmp_path).sync()
    retriever = LexicalRetriever(tmp_path)
    with pytest.raises(ValueError, match='captura'):
        retriever.retrieve(RetrievalQuery('eligible', RetrievalScope(capture_ids=('missing',))))
    with pytest.raises(ValueError, match='Sintaxis FTS5'):
        retriever.retrieve(RetrievalQuery('NEAR(', raw_match=True))
    with pytest.raises(ValueError, match='top_k'):
        RetrievalQuery('eligible', top_k=0)


def test_cli_builds_and_searches_lexical_index_as_json(tmp_path, capsys):
    from public_grants.cli import main
    _fixture_index(tmp_path)
    assert main(['rag','index-lexical','--directory',str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)['synchronized']
    assert main(['rag','search','--directory',str(tmp_path),'--source','sedia','--id','TOPIC-A',
                 '--query','eligible applicants','--top-k','1']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['retriever'] == 'sqlite-fts5-bm25'
    assert result['hits'][0]['occurrences'][0]['source_id'] == 'TOPIC-A'


def test_hit_and_representation_scope_use_effective_fallback_representation(tmp_path):
    index=_fixture_index(tmp_path)
    with index.connect() as db:
        db.execute("UPDATE indexed_documents SET alternate_representations_json=? WHERE document_id='doc-a'",
                   (json.dumps([{'kind':'markdown','path':'fallback.md','sha256':'c'*64}]),))
        db.execute("UPDATE chunks SET representation_type='markdown',representation_sha256=? WHERE chunk_id='chunk-a'",('c'*64,))
        db.execute("UPDATE chunk_builds SET representation_type='markdown',representation_sha256=? WHERE indexed_document_id='doc-a'",('c'*64,))
    lexical=LexicalIndex(tmp_path); lexical.sync()
    result=LexicalRetriever(tmp_path).retrieve(RetrievalQuery('eligible',
        RetrievalScope(representation_types=('markdown',))))
    assert result.hits and result.hits[0].chunk_id=='chunk-a'
    assert result.hits[0].representation_type=='markdown'
    assert result.hits[0].representation_sha256=='c'*64
    assert not LexicalRetriever(tmp_path).retrieve(RetrievalQuery('eligible',
        RetrievalScope(representation_types=('docling_json',)))).hits


def test_search_uses_quick_freshness_check_not_exhaustive_diagnostic(tmp_path,monkeypatch):
    _fixture_index(tmp_path); LexicalIndex(tmp_path).sync()
    retriever=LexicalRetriever(tmp_path)
    monkeypatch.setattr(retriever.lexical,'status',lambda: (_ for _ in ()).throw(AssertionError('full scan')))
    assert retriever.retrieve(RetrievalQuery('eligible')).hits


def test_catalogue_relation_addition_invalidates_retrievers_until_chunk_refresh(tmp_path):
    index=_fixture_index(tmp_path); LexicalIndex(tmp_path).sync()
    with index.connect() as db:
        db.execute("INSERT INTO document_relations(relation_id,indexed_document_id,source,source_id,capture_id,corpus_document_id,document_occurrence_key,relation,language,provenance_json) VALUES ('rel-new','doc-a','sedia','TOPIC-C','capture-c',7,'key-c','relation',NULL,'{}')")
    assert not LexicalIndex(tmp_path).quick_status()['synchronized']
    with pytest.raises(RuntimeError,match='obsoletos'):
        LexicalRetriever(tmp_path).retrieve(RetrievalQuery('eligible'))


def test_no_accidentally_shadowed_test_functions():
    import ast
    from pathlib import Path
    tree=ast.parse(Path(__file__).read_text(encoding='utf-8'))
    names=[node.name for node in tree.body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef))
           and node.name.startswith('test_')]
    assert len(names)==len(set(names))


def test_catalog_sync_invalidates_changed_or_missing_used_markdown_fallback(tmp_path):
    import hashlib
    from public_grants.rag import DocumentRelation, IndexedDocument, RepresentationArtifact
    index = _fallback_corpus(tmp_path)
    LexicalIndex(tmp_path).sync()
    before = index.chunks_for_documents(['fallback-doc'])['fallback-doc']
    old = index.list_documents()[0]
    changed = '# Eligibility\nApplicants must be registered in a region.'
    new_hash = hashlib.sha256(changed.encode()).hexdigest()
    document = IndexedDocument(old['document_id'], old['source_content_id'],
        old['source_content_sha256'], old['representation_id'], old['representation_sha256'],
        old['representation_type'], old['path'], old['language'], old['processing_fingerprint'],
        json.loads(old['metadata_json']), (RepresentationArtifact('markdown','derived/fallback.md',new_hash),))
    raw_relation = index.relations_for_documents(['fallback-doc'])[0]
    relation = DocumentRelation(raw_relation['relation_id'], raw_relation['indexed_document_id'],
        raw_relation['source'], raw_relation['source_id'], raw_relation['capture_id'],
        raw_relation['corpus_document_id'], raw_relation['document_occurrence_key'],
        raw_relation['relation'], raw_relation['language'], json.loads(raw_relation['provenance_json']))
    index.sync([document], [relation], [], config_version='rag-catalog-v2')
    status = index.pipeline_status()
    assert not status['occurrences_current'] and status['stale_alternative_documents'] == 1
    with pytest.raises(RuntimeError, match='obsoletos'):
        LexicalRetriever(tmp_path).retrieve(RetrievalQuery('registered'))
    assert index.chunks_for_documents(['fallback-doc'])['fallback-doc'] == before
    document_without_fallback = IndexedDocument(old['document_id'], old['source_content_id'],
        old['source_content_sha256'], old['representation_id'], old['representation_sha256'],
        old['representation_type'], old['path'], old['language'], old['processing_fingerprint'],
        json.loads(old['metadata_json']), ())
    index.sync([document_without_fallback], [relation], [], config_version='rag-catalog-v2')
    assert index.pipeline_status()['stale_alternative_documents'] == 1


def test_unused_markdown_alternative_change_does_not_invalidate_primary(tmp_path):
    import hashlib
    from public_grants.rag import (DocumentRelation, IndexedDocument,
        RepresentationArtifact, RAGChunkService, RAGIndex)
    primary = tmp_path/'primary.json'
    primary.write_text('{"title":"eligible applicants"}', encoding='utf-8')
    markdown = tmp_path/'alternate.md'; markdown.write_text('# Old', encoding='utf-8')
    alt_hash = hashlib.sha256(markdown.read_bytes()).hexdigest()
    doc = IndexedDocument('doc-primary','content','a'*64,'rep','b'*64,'normalized_json',
        'primary.json',None,'processing',{},(RepresentationArtifact('markdown','alternate.md',alt_hash),))
    rel = DocumentRelation('rel','doc-primary','bdns','CALL','capture',1,'occ','notice',None,{})
    index=RAGIndex(tmp_path); index.sync([doc],[rel],[],config_version='rag-catalog-v2')
    RAGChunkService(tmp_path).build()
    markdown.write_text('# Changed but unused',encoding='utf-8')
    doc2=IndexedDocument('doc-primary','content','a'*64,'rep','b'*64,'normalized_json',
        'primary.json',None,'processing',{},(RepresentationArtifact('markdown','alternate.md',
        hashlib.sha256(markdown.read_bytes()).hexdigest()),))
    index.sync([doc2],[rel],[],config_version='rag-catalog-v2')
    assert index.pipeline_status()['stale_alternative_documents'] == 0


def test_recovered_primary_representation_replaces_previously_used_markdown(tmp_path):
    import hashlib
    docling_core = pytest.importorskip('docling_core')
    from docling_core.types.doc import DoclingDocument, DocItemLabel
    from public_grants.rag import (DocumentRelation, IndexedDocument,
        RepresentationArtifact, RAGChunkService, RAGIndex)
    model = DoclingDocument(name='primary-recovered')
    model.add_text(label=DocItemLabel.PARAGRAPH, text='Texto principal recuperado.')
    planned_primary = json.dumps(model.export_to_dict(),ensure_ascii=False)
    primary_hash = hashlib.sha256(planned_primary.encode()).hexdigest()
    markdown_text = '# Fallback\nTexto alternativo previo.'
    (tmp_path/'fallback.md').write_text(markdown_text,encoding='utf-8')
    doc = IndexedDocument('doc-recovery','content','a'*64,'rep',primary_hash,
        'docling_json','primary.json',None,'processing',{},
        (RepresentationArtifact('markdown','fallback.md',hashlib.sha256(markdown_text.encode()).hexdigest()),))
    rel = DocumentRelation('rel','doc-recovery','bdns','CALL','capture',1,'occ','notice',None,{})
    index = RAGIndex(tmp_path); index.sync([doc],[rel],[],config_version='rag-catalog-v2')
    chunker = RAGChunkService(tmp_path)
    initial = chunker.build()
    assert initial['generated_documents'] == 1
    assert index.chunks_for_documents(['doc-recovery'])['doc-recovery'][0].representation_type == 'markdown'
    (tmp_path/'primary.json').write_text(planned_primary,encoding='utf-8')
    refreshed = chunker.build()
    assert refreshed['generated_documents'] == 1
    chunks = index.chunks_for_documents(['doc-recovery'])['doc-recovery']
    assert chunks[0].representation_type == 'docling_json'
    assert chunks[0].representation_sha256 == primary_hash


def _fallback_corpus(root):
    import hashlib
    from public_grants.rag import DocumentRelation, RepresentationArtifact, RAGChunkService
    from public_grants.rag import IndexedDocument
    markdown='# Eligibility\nApplicants must be established in an eligible region.'
    (root/'derived').mkdir(parents=True,exist_ok=True)
    (root/'derived/fallback.md').write_text(markdown,encoding='utf-8')
    markdown_hash=hashlib.sha256(markdown.encode()).hexdigest()
    document=IndexedDocument('fallback-doc','content','a'*64,'primary-rep','b'*64,
        'docling_json','derived/missing.json',None,'processing',
        alternate_representations=(RepresentationArtifact('markdown','derived/fallback.md',markdown_hash),))
    relation=DocumentRelation('fallback-rel','fallback-doc','bdns','CALL-1','capture-1',1,
        'occ-1','notice',None,{'reference':'bases'})
    index=RAGIndex(root); index.sync([document],[relation],[],config_version='rag-catalog-v2')
    built=RAGChunkService(root).build()
    assert built['pipeline']['occurrences_current']
    return index


def test_real_markdown_fallback_representation_is_the_lexical_evidence(tmp_path):
    index=_fallback_corpus(tmp_path)
    lexical=LexicalIndex(tmp_path); lexical.sync()
    result=LexicalRetriever(tmp_path).retrieve(RetrievalQuery('eligible region',
        RetrievalScope(representation_types=('markdown',))))
    assert len(result.hits)==1
    hit=result.hits[0]
    assert hit.representation_type=='markdown'
    assert hit.representation_sha256==__import__('hashlib').sha256(
        (tmp_path/'derived/fallback.md').read_bytes()).hexdigest()
    assert hit.locator['source_refs'][0].startswith('markdown:line:')
    assert hit.occurrences[0]['source_id']=='CALL-1'




def test_existing_but_unmaterialized_acquisition_capture_is_not_a_valid_empty_search(tmp_path):
    from public_grants.rag import RAGChunkService, build_catalog
    from test_rag_catalog import _seed
    _seed(tmp_path); build_catalog(tmp_path)
    RAGChunkService(tmp_path).build()
    LexicalIndex(tmp_path).sync()
    with pytest.raises(ValueError, match='adquisición pero no en el catálogo'):
        LexicalRetriever(tmp_path).retrieve(RetrievalQuery('funding',
            RetrievalScope(capture_ids=('bdns-old',))))
