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


def test_selector_skips_oversized_candidate_and_continues_to_later_fitting_one():
    scope = RetrievalScope()
    hits = (_hit('large', text='dato ' * 2000), _hit('small', text='evidencia breve'))
    result = RetrievalResult('q', 'q', scope, 'fixture', {}, hits, 0)
    bundle = EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=3, token_budget=80)).select(result)
    assert [item['chunk_ids'][0] for item in bundle.data['evidence']] == ['small']
    assert bundle.data['selection']['decisions'][0]['decision'] == 'budget_exceeded'
    assert bundle.data['selection']['estimated_tokens'] <= 80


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
    assert report['summary']['2']['judgment_coverage'] == 0.5
    pending = evaluate_retrieval({'q':hits}, [{**annotation,'annotation_status':'pending'}],ks=(1,))
    assert pending['status'] == 'preliminary'
    assert pending['summary']['1']['validated_queries'] == 0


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
