import json
import pytest

from public_grants.rag import (DeterministicEmbeddingProvider, EmbeddingBuildService,
    EvidenceBundle, EvidenceRenderer, EvidenceSelectionConfig, EvidenceSelector,
    HybridConfig, HybridRetriever, LexicalIndex, LexicalRetriever, RetrievalHit,
    RetrievalQuery, RetrievalResult, RetrievalScope, VectorRetriever,
    annotation_covers_hit, evaluate_retrieval, reciprocal_rank_fusion)
from test_rag_retrieval import _fixture_index


def test_local_model_identity_hashes_weights_tokenizer_pooling_and_ignores_path(tmp_path):
    from public_grants.rag.embeddings import SentenceTransformerProvider
    first = tmp_path / 'model-a'; second = tmp_path / 'model-b'
    for root in (first, second):
        (root / '1_Pooling').mkdir(parents=True)
        (root / 'config.json').write_text('{"hidden_size":384}', encoding='utf-8')
        (root / 'model.safetensors').write_bytes(b'weights-v1')
        (root / 'tokenizer.json').write_text('{"vocab":{"a":0}}', encoding='utf-8')
        (root / '1_Pooling/config.json').write_text('{"pooling_mode_mean_tokens":true}', encoding='utf-8')
    baseline = SentenceTransformerProvider._local_config_hash(first)
    assert baseline == SentenceTransformerProvider._local_config_hash(second)
    (second / 'model.safetensors').write_bytes(b'weights-v2')
    assert baseline != SentenceTransformerProvider._local_config_hash(second)
    (second / 'model.safetensors').write_bytes(b'weights-v1')
    (second / 'tokenizer.json').write_text('{"vocab":{"b":0}}', encoding='utf-8')
    assert baseline != SentenceTransformerProvider._local_config_hash(second)
    (second / 'tokenizer.json').write_text('{"vocab":{"a":0}}', encoding='utf-8')
    (second / '1_Pooling/config.json').write_text('{"pooling_mode_mean_tokens":false}', encoding='utf-8')
    assert baseline != SentenceTransformerProvider._local_config_hash(second)


def test_local_model_profile_identity_ignores_location_but_keeps_operational_path(tmp_path, monkeypatch):
    from public_grants.rag.embeddings import SentenceTransformerProvider
    first, second = tmp_path/'local-a', tmp_path/'local-b'
    for root in (first,second):
        root.mkdir()
        (root/'config.json').write_text('{"hidden_size":3}',encoding='utf-8')
        (root/'model.bin').write_bytes(b'identical-local-weights')
    class Tokenizer:
        def encode(self,text,add_special_tokens=True): return [1,2]
    class Model:
        tokenizer=Tokenizer(); max_seq_length=16
        def _first_module(self):
            return __import__('types').SimpleNamespace(auto_model=__import__('types').SimpleNamespace(
                config=__import__('types').SimpleNamespace(_commit_hash=None)))
        def get_sentence_embedding_dimension(self): return 3
    monkeypatch.setitem(__import__('sys').modules,'sentence_transformers',
        __import__('types').SimpleNamespace(SentenceTransformer=lambda *a,**k:Model()))
    a=SentenceTransformerProvider(str(first)); b=SentenceTransformerProvider(str(second))
    assert a.describe().profile_id == b.describe().profile_id
    assert a.describe().operational_configuration['model_location'] == str(first)
    assert b.describe().operational_configuration['model_location'] == str(second)


def test_missing_embedding_row_is_explicitly_incomplete_and_manifest_is_not_overwritten(tmp_path):
    _fixture_index(tmp_path)
    provider = DeterministicEmbeddingProvider(dimensions=4)
    service = EmbeddingBuildService(tmp_path, provider)
    result = service.build()
    store = __import__('public_grants.rag', fromlist=['EmbeddingStore']).EmbeddingStore(tmp_path)
    with store.connect() as db:
        db.execute('DELETE FROM chunk_embeddings WHERE profile_id=? AND chunk_id=?',
                   (service.profile_id, 'chunk-a'))
    status = store.quick_status(service.profile_id, service.rag)
    assert not status['synchronized'] and not status['coverage_complete']
    assert status['valid_embedding_rows'] == 2 and status['eligible_chunks'] == 3
    with pytest.raises(RuntimeError, match='Cobertura vectorial inconsistente'):
        __import__('public_grants.rag', fromlist=['VectorRetriever']).VectorRetriever(
            tmp_path, service.profile_id, provider).retrieve(RetrievalQuery('query'))
    with pytest.raises(FileExistsError, match='inmutable'):
        service.build(manifest_path=result['manifest_path'])


def _hit(chunk_id, score=1.0, text=None, rank=1):
    return RetrievalHit(chunk_id, 'doc-a', text or f'text {chunk_id}', 'section', 'paragraph',
        rank, score, 'higher_is_better', 'fixture', {'source_refs': ['para:1']}, 2, 2,
        'docling_json', 'a' * 64, None, 1, False,
        ({'source': 'sedia', 'source_id': 'TOPIC-A', 'capture_id': 'capture-a',
          'corpus_document_id': 7, 'relation': 'regulatory',
          'provenance': {'reference': 'Bases'}},))


def test_rrf_math_union_weights_empty_and_deterministic_ties():
    fused = reciprocal_rank_fusion([_hit('a'), _hit('b', rank=2)],
        [_hit('b', rank=1), _hit('c', rank=2)], rrf_k=2,
        lexical_weight=1, vector_weight=2)
    assert fused['a']['score'] == pytest.approx(1 / 3)
    assert fused['b']['score'] == pytest.approx(1 / 4 + 2 / 3)
    assert fused['c']['score'] == pytest.approx(2 / 4)
    assert reciprocal_rank_fusion([], []) == {}
    assert reciprocal_rank_fusion([_hit('x')], [])['x']['contributions']['lexical']['rank'] == 1
    assert HybridConfig(lexical_top_k=3, vector_top_k=5, top_k=2).lexical_top_k == 3
    with pytest.raises(ValueError):
        HybridConfig(rrf_k=0)


def test_hybrid_reuses_retrievers_and_records_both_contributions(tmp_path):
    _fixture_index(tmp_path)
    lexical_index = LexicalIndex(tmp_path); lexical_index.sync()
    provider = DeterministicEmbeddingProvider(dimensions=3, mapping={
        'Eligibility\neligible applicants receive funding 2.500 euros': [1, 0, 0],
        'Scope\neligibility and applicant requirements': [0, 1, 0],
        'Cuantías\nSubvención máxima de 25.000 EUR para beneficiarios': [0, 0, 1],
        'eligible applicants': [0, 0, 1],
    })
    build = EmbeddingBuildService(tmp_path, provider); build.build()
    hybrid = HybridRetriever(LexicalRetriever(tmp_path),
        VectorRetriever(tmp_path, build.profile_id, provider),
        config=HybridConfig(lexical_top_k=3, vector_top_k=3, top_k=3))
    result = hybrid.retrieve(RetrievalQuery('eligible applicants'))
    assert result.retriever == 'weighted-rrf-v1'
    assert len(result.hits) == 3
    assert result.hits[0].retrieval_details['rrf_score'] == result.hits[0].score
    assert result.hits[0].retrieval_details['lexical_rank'] is not None
    assert result.hits[0].retrieval_details['vector_rank'] is not None
    assert result.hits[0].retrieval_details['bm25_score'] is not None
    with pytest.raises(ValueError, match='raw_match'):
        hybrid.retrieve(RetrievalQuery('eligible', raw_match=True))


def test_hybrid_rejects_relation_change_between_component_rankings(tmp_path, monkeypatch):
    index = _fixture_index(tmp_path)
    lexical_index = LexicalIndex(tmp_path); lexical_index.sync()
    provider = DeterministicEmbeddingProvider(dimensions=3)
    build = EmbeddingBuildService(tmp_path, provider); build.build()
    lexical = LexicalRetriever(tmp_path)
    hybrid = HybridRetriever(lexical, VectorRetriever(tmp_path, build.profile_id, provider))
    original = lexical.retrieve
    def retrieve_then_mutate(query):
        result = original(query)
        with index.connect() as db:
            db.execute("INSERT INTO document_relations(relation_id,indexed_document_id,source,source_id,capture_id,corpus_document_id,document_occurrence_key,relation,language,provenance_json) VALUES ('late-rel','doc-a','sedia','TOPIC-C','capture-c',8,'late-key','notice',NULL,'{}')")
            db.execute("UPDATE chunk_builds SET relations_generation=(SELECT generation FROM document_relation_state WHERE indexed_document_id='doc-a') WHERE indexed_document_id='doc-a'")
        return result
    monkeypatch.setattr(lexical, 'retrieve', retrieve_then_mutate)
    with pytest.raises(RuntimeError, match='cambiaron'):
        hybrid.retrieve(RetrievalQuery('eligible'))


def test_hybrid_rejects_catalog_generation_change_between_rankings(tmp_path, monkeypatch):
    index = _fixture_index(tmp_path)
    LexicalIndex(tmp_path).sync()
    provider = DeterministicEmbeddingProvider(dimensions=3)
    build = EmbeddingBuildService(tmp_path, provider); build.build()
    lexical = LexicalRetriever(tmp_path)
    hybrid = HybridRetriever(lexical, VectorRetriever(tmp_path, build.profile_id, provider))
    original = lexical.retrieve
    def retrieve_then_edit_catalog(query):
        result = original(query)
        with index.connect() as db:
            db.execute("UPDATE indexed_documents SET language='en' WHERE document_id='doc-a'")
        return result
    monkeypatch.setattr(lexical, 'retrieve', retrieve_then_edit_catalog)
    with pytest.raises(RuntimeError, match='cambiaron'):
        hybrid.retrieve(RetrievalQuery('eligible'))


@pytest.mark.parametrize('state', ['lexical-index','vector-profile'])
def test_hybrid_rejects_index_or_vector_profile_change_between_rankings(tmp_path, monkeypatch, state):
    index = _fixture_index(tmp_path)
    lexical_index = LexicalIndex(tmp_path); lexical_index.sync()
    provider = DeterministicEmbeddingProvider(dimensions=3)
    build = EmbeddingBuildService(tmp_path, provider); build.build()
    lexical = LexicalRetriever(tmp_path)
    vector = VectorRetriever(tmp_path, build.profile_id, provider)
    hybrid = HybridRetriever(lexical, vector)
    original = lexical.retrieve
    def retrieve_then_mutate(query):
        result = original(query)
        if state == 'lexical-index':
            with index.connect() as db:
                db.execute("UPDATE lexical_entries SET content_fingerprint='changed' WHERE chunk_id='chunk-a'")
        else:
            with vector.store.connect() as db:
                db.execute("UPDATE embedding_meta SET value=CAST(value AS INTEGER)+1 WHERE key='embedding_generation'")
        return result
    monkeypatch.setattr(lexical, 'retrieve', retrieve_then_mutate)
    with pytest.raises(RuntimeError, match='cambiaron'):
        hybrid.retrieve(RetrievalQuery('eligible'))


def test_evidence_selection_budget_duplicate_consolidation_and_bundle_roundtrip(tmp_path):
    scope = RetrievalScope(calls=(('sedia', 'TOPIC-A'),))
    hits = (_hit('chunk-a', text='  Clause   exacta '),
            _hit('chunk-b', text='clause exacta'),
            _hit('chunk-c', text='Importe: 25.000 EUR, fecha distinta'))
    result = RetrievalResult('query', 'query', scope, 'fixture', {}, hits, 0.1)
    selector = EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=4, token_budget=1000))
    bundle = selector.select(result, corpus_generation=4, snapshots=['capture-a'])
    assert len(bundle.data['evidence']) == 2
    assert bundle.data['evidence'][0]['chunk_ids'] == ['chunk-a', 'chunk-b']
    assert any(d['decision'] == 'duplicate_text' for d in bundle.data['selection']['decisions'])
    assert bundle.data['identity']['content_fingerprint']
    context = EvidenceRenderer().render(bundle)
    assert '[E001]' in context and 'Contexto:' in context
    assert bundle.resolve_citation('E001')['chunk_ids'] == ['chunk-a', 'chunk-b']
    path = tmp_path / 'bundle.json'; bundle.save(path)
    loaded = EvidenceBundle.load(path)
    assert loaded.data == bundle.data
    assert EvidenceRenderer().render(loaded) == context


def test_duplicate_text_merged_provenance_count_cannot_understate_retained_rows():
    from dataclasses import replace
    first = _hit('one', text='cláusula común')
    occurrence = {'source':'sedia','source_id':'TOPIC-B','capture_id':'capture-b',
        'corpus_document_id':8,'relation':'call_document','language':'es',
        'provenance':{'variant_reference':'Bases ES'}}
    second = replace(_hit('two', text='cláusula común'), occurrences=(occurrence,),
                     occurrence_count=1)
    bundle = EvidenceSelector().select(RetrievalResult('q','q',RetrievalScope(),
        'fixture',{},(first,second),0))
    evidence = bundle.data['evidence'][0]
    assert len(evidence['occurrences']) == 2
    assert evidence['occurrence_count'] == 2


def test_selector_skips_oversized_candidate_and_continues_to_later_fitting_one():
    scope = RetrievalScope()
    hits = (_hit('large', text='dato ' * 2000), _hit('small', text='evidencia breve'))
    result = RetrievalResult('q', 'q', scope, 'fixture', {}, hits, 0)
    bundle = EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=3, token_budget=80)).select(result)
    assert [item['chunk_ids'][0] for item in bundle.data['evidence']] == ['small']
    assert bundle.data['selection']['decisions'][0]['decision'] == 'budget_exceeded'
    assert bundle.data['selection']['estimated_tokens'] <= 80


@pytest.mark.parametrize('clause', [
    'Importe: 25.000 EUR', 'Importe: 30.000 EUR', 'Fecha: 2026-01-01',
    'Fecha: 2026-02-01', 'Unidad: EUR', 'Unidad: porcentaje',
    'Excepto entidades asociadas', 'Sin excepción para entidades asociadas',
    'Solo pymes', 'Pymes y autónomos', 'Aplicable al artículo 4', 'No aplicable al artículo 4',
])
def test_conservative_deduplication_preserves_distinct_clauses(clause):
    base = 'Importe: 25.000 EUR'
    hits = (_hit('first', text=base), _hit('second', text=clause))
    result = RetrievalResult('q', 'q', RetrievalScope(), 'fixture', {}, hits, 0)
    bundle = EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=4,
        token_budget=3000)).select(result)
    assert len(bundle.data['evidence']) == (1 if clause == base else 2)


def test_evaluation_metrics_require_human_validation_and_never_treat_unjudged_as_negative():
    hits = [_hit('first', text='requisito solicitado'), _hit('second', text='texto incidental')]
    annotation = {'query_id':'q','annotation_status':'human_validated',
        'answerability':'present','judged_chunk_ids':['first'],
        'evidence_annotations':[{'annotation_status':'human_validated','relevance':2,
            'required':True,'document_id':'doc-a','representation_sha256':'a'*64,
            'locator':{'source_ref':'para:1'},'reference_text':'requisito solicitado'}]}
    assert annotation_covers_hit(annotation['evidence_annotations'][0], hits[0])
    assert not annotation_covers_hit(annotation['evidence_annotations'][0], hits[1])
    report = evaluate_retrieval({'q':hits}, [annotation], ks=(1,2))
    assert report['summary']['1']['recall_known_evidence'] == 1
    assert report['summary']['1']['precision_judged_only'] == 1
    assert report['summary']['1']['hit_rate'] == 1
    assert report['summary']['1']['mrr'] == 1
    assert report['summary']['1']['ndcg'] == 1
    assert report['summary']['2']['judgment_coverage'] == 0.5
    pending = evaluate_retrieval({'q':hits}, [{**annotation,'annotation_status':'pending'}],ks=(1,))
    assert pending['status'] == 'preliminary'
    assert pending['summary']['1']['validated_queries'] == 0
    insufficient = evaluate_retrieval({'q':[]}, [{**annotation,'evidence_annotations':[]}],ks=(1,))
    assert insufficient['excluded_queries']['no_positive_evidence'] == 1
    assert insufficient['summary']['1']['recall_known_evidence'] is None
    assert insufficient['summary']['1']['precision_judged_only'] is None
    assert insufficient['summary']['1']['ndcg'] is None


def test_evaluation_metrics_handle_multiple_evidence_and_short_rankings():
    first = _hit('first', text='requisito solicitado')
    second = _hit('second', text='importe aplicable')
    annotation = {'query_id':'q','annotation_status':'human_validated',
        'answerability':'present','judged_chunk_ids':['first','second'],
        'evidence_annotations':[
            {'annotation_status':'human_validated','relevance':3,'required':True,
             'document_id':'doc-a','representation_sha256':'a'*64,
             'locator':{'source_ref':'para:1'},'reference_text':'requisito solicitado'},
            {'annotation_status':'human_validated','relevance':1,'required':True,
             'document_id':'doc-a','representation_sha256':'a'*64,
             'locator':{'source_ref':'para:1'},'reference_text':'importe aplicable'}]}
    report = evaluate_retrieval({'q':[first,second]}, [annotation], ks=(1,5))
    assert report['per_query']['q']['1']['recall_known_evidence'] == .5
    assert report['per_query']['q']['1']['all_required_evidence_recovered'] is False
    assert report['per_query']['q']['5']['all_required_evidence_recovered'] is True
    assert report['per_query']['q']['5']['judgment_coverage'] == 1


def test_bundle_fingerprint_validation_and_historical_roundtrip(tmp_path):
    result = RetrievalResult('q','q',RetrievalScope(), 'fixture', {}, (_hit('x'),), 4.2)
    bundle = EvidenceSelector(config=EvidenceSelectionConfig(token_budget=1000)).select(result)
    path = bundle.save(tmp_path/'historical.json')
    loaded = EvidenceBundle.load(path)
    assert loaded.resolve_citation('E001')['document_id'] == 'doc-a'
    loaded.data['evidence'][0]['text'] += ' alterado'
    with pytest.raises(ValueError, match='Fingerprint'):
        EvidenceBundle(loaded.data)


def test_bundle_fingerprint_excludes_runtime_metrics_and_includes_provenance():
    from dataclasses import replace
    hit = _hit('x')
    first = RetrievalResult('q','q',RetrievalScope(),'fixture',
        {'timings_ms':{'retrieval':10}},(hit,),10)
    second = RetrievalResult('q','q',RetrievalScope(),'fixture',
        {'timings_ms':{'retrieval':900}},(hit,),900)
    selector = EvidenceSelector()
    bundle_a = selector.select(first)
    bundle_b = selector.select(second)
    assert bundle_a.data['identity']['content_fingerprint'] == bundle_b.data['identity']['content_fingerprint']
    occurrence = dict(hit.occurrences[0])
    occurrence['provenance'] = {**occurrence['provenance'], 'url':'https://example.test/other'}
    changed = selector.select(replace(first,
        hits=(replace(hit, occurrences=(occurrence,)),)))
    assert changed.data['identity']['content_fingerprint'] != bundle_a.data['identity']['content_fingerprint']


def test_empty_bundle_distinguishes_index_scope_and_selection_limitations():
    no_docs = RetrievalResult('q','q',RetrievalScope(),'fixture',
        {'eligible_candidates':0},(),0)
    bundle = EvidenceSelector().select(no_docs,
        limitations=[{'stage':'catalog','code':'processing_missing'}])
    assert bundle.data['empty_reason'] == 'no_indexable_documents'
    assert bundle.data['limitations'][0]['code'] == 'processing_missing'
    no_match = RetrievalResult('q','q',RetrievalScope(),'fixture',
        {'eligible_candidates':2},(),0)
    assert EvidenceSelector().select(no_match).data['empty_reason'] == 'no_candidates'
    big = RetrievalResult('q','q',RetrievalScope(),'fixture',
        {'eligible_candidates':1},(_hit('big',text='x '*2000),),0)
    assert EvidenceSelector(config=EvidenceSelectionConfig(token_budget=20)).select(big).data[
        'empty_reason'] == 'budget_excluded'


def test_scoped_limitations_can_be_limited_to_retrieved_documents(tmp_path):
    index = _fixture_index(tmp_path)
    with index.connect() as db:
        db.execute("INSERT INTO chunk_limitations(limitation_id,indexed_document_id,code,path,detail) VALUES ('la','doc-a','table_limit','$.a','a')")
        db.execute("INSERT INTO indexed_documents(document_id,source_content_id,representation_id,representation_sha256,representation_type,path,processing_fingerprint,metadata_json,alternate_representations_json,config_version) VALUES ('doc-other','content-other','rep-other','b','normalized_json','other.json','fp','{}','[]','rag-catalog-v2')")
        db.execute("INSERT INTO document_relations(relation_id,indexed_document_id,source,source_id,capture_id,relation,provenance_json) VALUES ('rel-other','doc-other','sedia','TOPIC-A','capture-a','notice','{}')")
        db.execute("INSERT INTO chunk_limitations(limitation_id,indexed_document_id,code,path,detail) VALUES ('lb','doc-other','table_limit','$.b','b')")
    scope = RetrievalScope(calls=(('sedia','TOPIC-A'),))
    all_scope = index.limitations_for_scope(scope)
    retrieved_only = index.limitations_for_scope(scope, document_ids=['doc-a'])
    assert len(all_scope) == 2
    assert {row['document_id'] for row in retrieved_only} == {'doc-a'}


def test_bundle_keeps_multilingual_shared_provenance_and_truncation_flags():
    from dataclasses import replace
    first = {'source':'sedia','source_id':'TOPIC-A','capture_id':'capture-a',
        'corpus_document_id':7,'relation':'call_document','language':'en',
        'provenance':{'variant_reference':'Part B','variant_language':'en',
                      'url':'https://example.test/en','result_page':2}}
    second = {'source':'sedia','source_id':'TOPIC-B','capture_id':'capture-b',
        'corpus_document_id':7,'relation':'call_document','language':'es',
        'provenance':{'variant_reference':'Parte B','variant_language':'es',
                      'url':'https://example.test/es','result_page':1}}
    hit = replace(_hit('shared'), occurrences=(first,second), occurrence_count=3,
                  occurrences_truncated=True, document_page_start=11, document_page_end=12)
    bundle = EvidenceSelector().select(RetrievalResult('q','q',
        RetrievalScope(calls=(('sedia','TOPIC-A'),)), 'fixture', {}, (hit,), 0))
    evidence = bundle.resolve_citation('E001')
    assert evidence['occurrence_count'] == 3 and evidence['occurrences_truncated']
    assert {row['provenance']['variant_language'] for row in evidence['occurrences']} == {'en','es'}
    assert {row['reference'] for row in evidence['document_references']} == {'Part B','Parte B'}
    assert evidence['page_start'] == 11 and evidence['page_end'] == 12


def test_evidence_cli_persists_bundle_and_renderer_does_not_append_retrieval_json(tmp_path, capsys):
    from public_grants.cli import main
    _fixture_index(tmp_path)
    LexicalIndex(tmp_path).sync()
    output = tmp_path / 'bundle.json'
    code = main(['rag','evidence','--directory',str(tmp_path),'--retriever','lexical',
        '--query','eligible applicants','--candidate-top-k','3','--max-evidence','2',
        '--token-budget','500','--output',str(output)])
    assert code == 0
    bundle = json.loads(capsys.readouterr().out)
    assert bundle['schema_version'] == 'evidence-bundle-v1'
    assert output.exists()
    code = main(['rag','evidence-render','--input',str(output)])
    rendered = capsys.readouterr().out
    assert code == 0 and rendered.startswith('[E001]')
    assert not rendered.rstrip().endswith('null')
