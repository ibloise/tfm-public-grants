import json
import sqlite3
import sys
import types

import numpy as np
import pytest

from public_grants.rag import (DeterministicEmbeddingProvider, EmbeddingBuildService,
    EmbeddingStore, LexicalIndex, LexicalRetriever, RetrievalQuery, RetrievalScope,
    SentenceTransformerProvider, VectorRetriever)
from test_rag_retrieval import _fallback_corpus, _fixture_index


def _build(root, provider=None, **kwargs):
    _fixture_index(root)
    provider = provider or DeterministicEmbeddingProvider(dimensions=3, mapping={
        'Eligibility\neligible applicants receive funding 2.500 euros': [1,0,0],
        'Scope\neligibility and applicant requirements': [0,1,0],
        'Cuantías\nSubvención máxima de 25.000 EUR para beneficiarios': [0,0,1],
        'find Spanish grant amount': [0,0,1],
    })
    service=EmbeddingBuildService(root,provider)
    result=service.build(batch_size=2,**kwargs)
    return service,provider,result


def test_vector_math_ranking_provenance_and_independent_lexical_index(tmp_path):
    service,provider,result=_build(tmp_path)
    assert result['status']=='complete' and result['generated_embeddings']==3
    assert result['store_status']['synchronized']
    # Deliberately do not build FTS: vector retrieval works without the lexical index.
    output=VectorRetriever(tmp_path,service.profile_id,provider).retrieve(
        RetrievalQuery('find Spanish grant amount',top_k=2))
    assert [h.chunk_id for h in output.hits]==['chunk-c','chunk-a']
    assert output.hits[0].score==pytest.approx(1.0)
    assert output.hits[0].score_order=='higher_is_better'
    assert output.hits[0].representation_type=='docling_json'
    assert output.hits[0].occurrences[0]['source_id']=='TOPIC-A'
    assert output.configuration['similarity']=='cosine'
    assert output.configuration['eligible_candidates']==3
    assert output.hits[1].score==pytest.approx(0.0)  # vector ortogonal; empate por chunk_id
    assert provider.query_calls==1
    with service.rag.connect() as db:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='lexical_fts'").fetchone() is None
    provider.mapping['opposite query']=[-1,0,0]
    opposite=VectorRetriever(tmp_path,service.profile_id,provider).retrieve(
        RetrievalQuery('opposite query',top_k=3))
    assert opposite.hits[-1].chunk_id=='chunk-a'
    assert opposite.hits[-1].score==pytest.approx(-1.0)


def test_vector_retrieval_preserves_effective_markdown_fallback_provenance(tmp_path):
    _fallback_corpus(tmp_path)
    provider=DeterministicEmbeddingProvider(dimensions=4)
    service=EmbeddingBuildService(tmp_path,provider)
    result=service.build(batch_size=4)
    assert result['status']=='complete' and result['target_chunks']==1
    found=VectorRetriever(tmp_path,service.profile_id,provider).retrieve(RetrievalQuery(
        'where are applicants eligible',RetrievalScope(representation_types=('markdown',))))
    assert len(found.hits)==1
    assert found.hits[0].representation_type=='markdown'
    assert found.hits[0].representation_sha256==service.rag.chunks_for_documents(['fallback-doc'])['fallback-doc'][0].representation_sha256
    assert found.hits[0].locator['source_refs'][0].startswith('markdown:line:')


def test_profile_incremental_rebuild_and_other_profile_retention(tmp_path):
    service,provider,first=_build(tmp_path)
    second=service.build(batch_size=2)
    assert second['generated_embeddings']==0 and second['reused_embeddings']==3
    second_manifest=json.loads(open(second['manifest_path'],encoding='utf-8').read())
    assert second_manifest['embedding']['effective_tokens_sent_to_model'] == 0
    assert second_manifest['embedding']['generated_input_tokens'] == 0
    assert provider.document_calls==2  # two batches in first run only
    other=DeterministicEmbeddingProvider(dimensions=4,model='fixture-other')
    other_service=EmbeddingBuildService(tmp_path,other)
    other_result=other_service.build(batch_size=10)
    assert other_result['profile_id']!=first['profile_id']
    assert other_result['generated_embeddings']==3
    assert len(EmbeddingStore(tmp_path).profiles())==2
    rebuilt=service.build(rebuild=True,batch_size=10)
    assert rebuilt['generated_embeddings']==3
    store=EmbeddingStore(tmp_path)
    assert store.status(first['profile_id'],service.rag)['stored_rows']==3
    assert store.status(other_result['profile_id'],service.rag)['stored_rows']==3


def test_scope_filters_before_top_k_and_uses_same_occurrence(tmp_path):
    service,provider,_=_build(tmp_path)
    # chunk-a has distinct topic/capture occurrences; conjunction must not cross them.
    result=VectorRetriever(tmp_path,service.profile_id,provider).retrieve(RetrievalQuery(
        'find Spanish grant amount', RetrievalScope(calls=(('sedia','TOPIC-B'),),
            capture_ids=('capture-a',)), top_k=10))
    assert result.hits==()
    valid=VectorRetriever(tmp_path,service.profile_id,provider).retrieve(RetrievalQuery(
        'find Spanish grant amount', RetrievalScope(calls=(('sedia','TOPIC-A'),)), top_k=1))
    assert len(valid.hits)==1
    assert valid.hits[0].occurrences[0]['source_id']=='TOPIC-A'


def test_invalid_vectors_are_rejected_and_dimension_profiles_are_isolated(tmp_path):
    service,provider,_=_build(tmp_path)
    store=EmbeddingStore(tmp_path)
    with store.connect() as db:
        db.execute("UPDATE chunk_embeddings SET vector_blob=?,normalized=0 WHERE profile_id=? AND chunk_id='chunk-a'",
                   (b'bad',service.profile_id))
    with pytest.raises(RuntimeError,match='Vector inválido'):
        VectorRetriever(tmp_path,service.profile_id,provider).retrieve(RetrievalQuery('find Spanish grant amount'))
    diagnostic=store.status(service.profile_id,service.rag)
    assert diagnostic['invalid_vectors']==1
    assert not diagnostic['synchronized'] and diagnostic['diagnostic_inconsistency']


@pytest.mark.parametrize('defect', ['dimension','nonfinite','fingerprint','counters'])
def test_exhaustive_embedding_diagnostics_cover_persisted_integrity_defects(tmp_path, defect):
    service, _, _ = _build(tmp_path)
    store = EmbeddingStore(tmp_path)
    with store.connect() as db:
        if defect == 'dimension':
            db.execute("UPDATE chunk_embeddings SET dimensions=2 WHERE profile_id=? AND chunk_id='chunk-a'",
                       (service.profile_id,))
        elif defect == 'nonfinite':
            blob = np.asarray([float('nan'),0,1],dtype='<f4').tobytes()
            db.execute("UPDATE chunk_embeddings SET vector_blob=?,normalized=1 WHERE profile_id=? AND chunk_id='chunk-a'",
                       (blob,service.profile_id))
        elif defect == 'fingerprint':
            db.execute("UPDATE chunk_embeddings SET input_fingerprint='stale' WHERE profile_id=? AND chunk_id='chunk-a'",
                       (service.profile_id,))
        else:
            db.execute("UPDATE embedding_builds SET target_chunks=target_chunks+1 WHERE profile_id=?",
                       (service.profile_id,))
    status = store.status(service.profile_id, service.rag)
    assert status['diagnostic_inconsistency'] and not status['synchronized']
    if defect == 'fingerprint':
        assert status['stale_input_fingerprints'] == 1
    elif defect == 'nonfinite':
        assert status['invalid_vectors'] == 1
    elif defect == 'dimension':
        assert status['valid_embedding_rows'] == 2
    else:
        assert status['counter_inconsistency']


@pytest.mark.parametrize('bad_vector',[[0,0,0],[float('nan'),0,1]])
def test_zero_and_nonfinite_provider_vectors_are_recorded_as_errors(tmp_path,bad_vector):
    mapping={
        'Eligibility\neligible applicants receive funding 2.500 euros':bad_vector,
        'Scope\neligibility and applicant requirements':[1,0,0],
        'Cuantías\nSubvención máxima de 25.000 EUR para beneficiarios':[0,1,0],
    }
    service,provider,result=_build(tmp_path,DeterministicEmbeddingProvider(dimensions=3,mapping=mapping))
    assert result['status']=='partial'
    assert result['errors']>=1
    assert not result['store_status']['synchronized']


def test_generation_reuses_after_failure_without_claiming_complete(tmp_path):
    full='Eligibility\neligible applicants receive funding 2.500 euros'
    provider=DeterministicEmbeddingProvider(dimensions=3,fail_on={full})
    service,result_provider,_=_build(tmp_path,provider)
    failed=service.build(batch_size=3)
    assert failed['status']=='partial' and failed['errors']==2
    result_provider.fail_on.clear()
    resumed=service.build(batch_size=2)
    assert resumed['status']=='complete'
    assert resumed['generated_embeddings']==2 and resumed['reused_embeddings']==1


def test_embedding_input_and_manifest_are_stable_and_relation_changes_do_not_regenerate(tmp_path):
    service,provider,first=_build(tmp_path)
    with service.rag.connect() as db:
        db.execute("INSERT INTO document_relations(relation_id,indexed_document_id,source,source_id,capture_id,corpus_document_id,document_occurrence_key,relation,language,provenance_json) VALUES ('new-rel','doc-a','sedia','TOPIC-C','capture-c',7,'key-c','relation',NULL,'{}')")
    stale=EmbeddingStore(tmp_path).quick_status(service.profile_id,service.rag)
    assert not stale['synchronized']  # occurrence refresh required, vectors remain content-valid
    with service.rag.connect() as db:
        generation=db.execute("SELECT generation FROM document_relation_state WHERE indexed_document_id='doc-a'").fetchone()[0]
        db.execute("INSERT INTO chunk_occurrences(occurrence_id,chunk_id,source,source_id,capture_id,corpus_document_id,document_occurrence_key,relation,language,provenance_json) VALUES ('occ-new','chunk-a','sedia','TOPIC-C','capture-c',7,'key-c','relation',NULL,'{}')")
        occurrence_generation=db.execute("SELECT generation FROM document_occurrence_state WHERE indexed_document_id='doc-a'").fetchone()[0]
        db.execute("UPDATE chunk_builds SET relations_generation=?,occurrences_generation=? WHERE indexed_document_id='doc-a'",(generation,occurrence_generation))
    resumed=service.build()
    assert resumed['generated_embeddings']==0 and resumed['reused_embeddings']==3
    manifest=json.loads(open(resumed['manifest_path'],encoding='utf-8').read())
    assert manifest['embedding']['reused']==3
    assert manifest['corpus']['chunk_set_fingerprint']


def test_document_input_preparation_has_one_validated_policy():
    from public_grants.rag import prepare_document_input
    from public_grants.rag.embeddings import document_input_fingerprint
    provider=DeterministicEmbeddingProvider(dimensions=3)
    prepared=prepare_document_input('  texto   canónico ', ' contexto  estructural ', provider)
    assert prepared.text == 'contexto estructural\n  texto   canónico '
    assert prepared.input_fingerprint == document_input_fingerprint(
        provider.describe().profile_id,'chunk-context-v1',prepared.text)
    with pytest.raises(ValueError,match='Política'):
        prepare_document_input('texto','',provider,input_policy='unknown')


def test_sentence_transformer_adapter_windows_and_prefixes_without_real_model(monkeypatch):
    class Tokenizer:
        def encode(self,text,add_special_tokens=True):
            pieces=text.split()
            return ([101]+list(range(1,len(pieces)+1))+[102]) if add_special_tokens else list(range(1,len(pieces)+1))
        def num_special_tokens_to_add(self,pair=False): return 2
        def decode(self,ids,skip_special_tokens=True,clean_up_tokenization_spaces=False):
            return ' '.join('w'+str(i) for i in ids)
    class Module:
        auto_model=types.SimpleNamespace(config=types.SimpleNamespace(_commit_hash='a'*40))
    class Model:
        tokenizer=Tokenizer(); max_seq_length=6
        def _first_module(self): return Module()
        def get_sentence_embedding_dimension(self): return 3
        def encode(self,texts,**kwargs): return np.tile(np.array([[1.,0.,0.]],dtype=np.float32),(len(texts),1))
    fake=types.SimpleNamespace(SentenceTransformer=lambda *a,**k:Model())
    monkeypatch.setitem(sys.modules,'sentence_transformers',fake)
    provider=SentenceTransformerProvider('fake/model',revision='a'*40,max_sequence_length=6,
                                         document_prefix='passage: ',query_prefix='query retrieval: ')
    vectors=provider.embed_documents(['one two three four five six'])
    assert vectors.shape==(1,3) and np.linalg.norm(vectors[0])==pytest.approx(1)
    assert provider.last_document_stats[0]['window_count']>=2
    assert provider.token_count('one two',task='query')!=provider.token_count('one two',task='document')


def test_sentence_transformer_rejects_mismatched_effective_hub_revision(monkeypatch):
    class Tokenizer:
        def encode(self,text,add_special_tokens=True): return [1,2]
    class Model:
        tokenizer=Tokenizer(); max_seq_length=16
        def _first_module(self):
            return types.SimpleNamespace(auto_model=types.SimpleNamespace(
                config=types.SimpleNamespace(_commit_hash='a'*40)))
        def get_sentence_embedding_dimension(self): return 3
    monkeypatch.setitem(sys.modules,'sentence_transformers',
        types.SimpleNamespace(SentenceTransformer=lambda *a,**k:Model()))
    with pytest.raises(RuntimeError,match='no coincide'):
        SentenceTransformerProvider('fake/model',revision='b'*40)


def test_raw_match_rejected_and_partial_profile_needs_explicit_option(tmp_path):
    service,provider,_=_build(tmp_path,limit=1)
    assert service.profile_id
    with pytest.raises(RuntimeError,match='incompleto'):
        VectorRetriever(tmp_path,service.profile_id,provider).retrieve(RetrievalQuery('query'))
    with pytest.raises(ValueError,match='raw_match'):
        VectorRetriever(tmp_path,service.profile_id,provider,allow_partial=True).retrieve(
            RetrievalQuery('query',raw_match=True))
    partial = VectorRetriever(tmp_path,service.profile_id,provider,allow_partial=True).retrieve(
        RetrievalQuery('query'))
    assert partial.warnings and partial.configuration['partial_allowed']


def test_partial_vector_profile_is_rejected_when_catalog_occurrences_are_stale(tmp_path):
    service, provider, _ = _build(tmp_path, limit=1)
    index = service.rag
    with index.connect() as db:
        db.execute("INSERT INTO document_relations(relation_id,indexed_document_id,source,source_id,capture_id,corpus_document_id,document_occurrence_key,relation,language,provenance_json) VALUES ('late','doc-a','sedia','TOPIC-LATE','capture-late',9,'late','notice',NULL,'{}')")
    status = EmbeddingStore(tmp_path).quick_status(service.profile_id, index)
    assert not status['pipeline']['occurrences_current']
    with pytest.raises(RuntimeError, match='Perfil incompleto'):
        VectorRetriever(tmp_path, service.profile_id, provider, allow_partial=True).retrieve(
            RetrievalQuery('query'))
