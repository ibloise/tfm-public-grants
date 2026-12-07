import csv
import json
import importlib.util
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace
from types import SimpleNamespace

import pytest

from public_grants.agent001.classification import (
    CLASSIFIER_VERSION, OUTPUT_SCHEMA, CallClassificationStore, CallClassifier, CallRepository,
    build_call_context, classification_prompt, validate_characterization, ClassificationSchemaError,
)
from public_grants.agent001.search import CallSearchIndex, CallSearchService
from public_grants.llm import SyntheticProvider
from public_grants.rag.embeddings import DeterministicEmbeddingProvider
from public_grants.rag.index import RAGIndex
from public_grants.rag.retrieval import RetrievalQuery


def characterization(**overrides):
    value={'summary':'Financiación de proyectos de energía limpia.','topics':['energía limpia'],
        'sectors':['industria'],'activities':['I+D energética'],'target_entities':[],
        'geographic_scope':['Unión Europea'],'participation_mode':'consortium','funding_type':'grant'}
    value.update(overrides);return value


def make_corpus(tmp_path,calls=None):
    root=tmp_path/'corpus';root.mkdir()
    db=sqlite3.connect(root/'index.sqlite3')
    db.executescript('''CREATE TABLE calls(source TEXT,source_id TEXT,acquisition_status TEXT,PRIMARY KEY(source,source_id));
      CREATE TABLE captures(id TEXT PRIMARY KEY,source TEXT,source_id TEXT,captured_at TEXT,raw_json TEXT,status TEXT,manifest_json TEXT);''')
    for i,call in enumerate(calls or [{'identifier':'C-1','title':'Clean energy','description':'Support clean energy research.'}]):
        ident=call['identifier'];payload={'results':[{'identifier':ident,'title':call['title'],'summary':call['description'],
            'url':f'https://example.test/{ident}','metadata':{'identifier':[ident],'title':[call['title']],
            'summary':[call['description']],'deadlineDate':['2028-01-01'],'frameworkProgramme':['Horizon']}}]}
        db.execute('INSERT INTO calls VALUES(?,?,?)',('sedia',ident,'acquired'))
        db.execute('INSERT INTO captures VALUES(?,?,?,?,?,?,?)',(f'cap-{i}','sedia',ident,'2026-01-01',json.dumps(payload),'completed','{}'))
    db.commit();db.close();return root


def test_context_tracks_call_identity_and_compact_fingerprint(tmp_path):
    root=make_corpus(tmp_path)
    repo=CallRepository(root);call=repo.get('sedia','C-1')
    prepared=build_call_context(call,repo)
    assert call['call_context']['identifier']=='C-1'
    assert call['title']=='Clean energy'
    assert 'legal conditions' not in prepared['serialized'].lower()
    assert len(prepared['fingerprint'])==64
    assert prepared['context']['description']=='Support clean energy research.'


def test_call_identity_matches_all_official_identifier_variants(tmp_path):
    root=make_corpus(tmp_path)
    with sqlite3.connect(root/'index.sqlite3') as db:
        raw=json.loads(db.execute('SELECT raw_json FROM captures').fetchone()[0])
        item=raw['results'][0];item.pop('identifier');item['metadata']['identifier']=['ALIAS','C-1']
        db.execute('UPDATE captures SET raw_json=?',(json.dumps(raw),))
    assert CallRepository(root).get('sedia','C-1')['title']=='Clean energy'


def test_call_identity_matches_all_official_identifier_variants(tmp_path):
    root=make_corpus(tmp_path)
    with sqlite3.connect(root/'index.sqlite3') as db:
        raw=json.loads(db.execute('SELECT raw_json FROM captures').fetchone()[0])
        item=raw['results'][0];item.pop('identifier');item['metadata']['identifier']=['ALIAS','C-1']
        db.execute('UPDATE captures SET raw_json=?',(json.dumps(raw),))
    assert CallRepository(root).get('sedia','C-1')['title']=='Clean energy'


def test_structural_validation_accepts_unknown_and_rejects_bad_dimensions():
    assert validate_characterization(characterization(funding_type='unknown'))['funding_type']=='unknown'
    with pytest.raises(ClassificationSchemaError):validate_characterization(characterization(topics='energy'))
    with pytest.raises(ClassificationSchemaError):validate_characterization({'summary':'incompleta'})


def test_participation_mode_prompt_uses_documented_evidence_and_new_version():
    assert CLASSIFIER_VERSION=='agent-001-v2'
    _,user=classification_prompt({'identifier':'C-1'})
    assert 'participación individual como única modalidad' in user
    assert 'exige participar mediante consorcio' in user
    assert 'permite explícitamente ambas modalidades' in user
    assert 'la ausencia de una prohibición expresa no demuestra' in user
    assert 'No completes información ausente con conocimiento externo' in user


def test_persistence_coexists_by_model_and_resume_skips_completed(tmp_path):
    root=make_corpus(tmp_path);repo=CallRepository(root);call=repo.get('sedia','C-1')
    prepared=build_call_context(call,repo);store=CallClassificationStore(root);store.ensure_schema()
    provider=SyntheticProvider(characterization())
    classifier=CallClassifier(provider,model='fixture-qwen',model_key='qwen',store=store,output_root=tmp_path/'out')
    first=classifier.classify(call,prepared);second=classifier.classify(call,prepared)
    assert first['status']=='completed' and second['status']=='skipped_completed'
    other=CallClassifier(SyntheticProvider(characterization()),model='fixture-ministral',model_key='ministral',store=store,output_root=tmp_path/'out')
    assert other.classify(call,prepared)['status']=='completed'
    assert {x['model'] for x in store.rows()}=={'qwen','ministral'}
    revised=CallClassifier(SyntheticProvider(characterization(summary='Versión revisada.')),model='fixture-qwen',
        model_key='qwen',classifier_version='agent-001-v1',store=store,output_root=tmp_path/'out')
    assert revised.classify(call,prepared)['status']=='completed'
    qwen_versions={x['classifier_version'] for x in store.rows() if x['model']=='qwen'}
    assert qwen_versions=={'agent-001-v1','agent-001-v2'}
    with sqlite3.connect(root/'index.sqlite3') as db:
        assert db.execute('select count(*) from calls').fetchone()[0]==1
        assert db.execute('select count(*) from agent001_classifications').fetchone()[0]==3


def test_failed_attempt_is_preserved_and_retried_only_explicitly(tmp_path):
    root=make_corpus(tmp_path);repo=CallRepository(root);call=repo.get('sedia','C-1')
    prepared=build_call_context(call,repo);store=CallClassificationStore(root);store.ensure_schema()
    provider=SyntheticProvider('not-json')
    classifier=CallClassifier(provider,model='fixture',model_key='qwen',store=store,output_root=tmp_path/'out')
    assert classifier.classify(call,prepared)['status']=='failed'
    assert classifier.classify(call,prepared)['status']=='skipped_error'
    assert classifier.classify(call,prepared,retry_errors=True)['status']=='failed'
    assert len(provider.requests)==2 and len(store.rows())==2


def test_baseline_and_enriched_call_profiles_search_without_inferred_exclusion(tmp_path):
    root=make_corpus(tmp_path);call=CallRepository(root).get('sedia','C-1')
    embedder=DeterministicEmbeddingProvider(dimensions=16)
    index=CallSearchIndex(root)
    base=index.build([call],embedder,model='baseline')
    enriched=index.build([call],embedder,model='qwen',classifications={('sedia','C-1'):{
        'characterization':characterization(target_entities=['research organization'])}})
    assert base['documents']==enriched['documents']==1
    service=CallSearchService(index,embedder)
    baseline=service.search_calls('SME clean energy funding',top_k=3,index_profile='baseline')
    enriched_result=service.search_calls('SME clean energy funding',top_k=3,index_profile=enriched['profile'])
    assert baseline[0]['identifier']=='C-1' and enriched_result[0]['identifier']=='C-1'
    assert 'vector' not in baseline[0] and 'representation' not in baseline[0]
    assert service.search_calls('clean energy',filters={'source':'different'},index_profile='baseline')==[]


def test_enriched_index_keeps_parent_classification_identity(tmp_path):
    root=make_corpus(tmp_path);call=CallRepository(root).get('sedia','C-1')
    index=CallSearchIndex(root);embedder=DeterministicEmbeddingProvider(dimensions=16)
    index.build([call],embedder,model='qwen',classifications={('sedia','C-1'):{
        'classification_id':'classification-123','context_fingerprint':'context-456',
        'characterization':characterization()}})
    with sqlite3.connect(index.path) as db:
        identity=db.execute('SELECT classification_id,classification_context_fingerprint FROM call_search_documents').fetchone()
    assert identity==('classification-123','context-456')


def test_pilot_selection_requires_version_and_frozen_context(tmp_path):
    root=make_corpus(tmp_path);repo=CallRepository(root);call=repo.get('sedia','C-1')
    store=CallClassificationStore(root);store.ensure_schema()
    for version,fingerprint,summary in [('agent-001-v1','old-context','old'),
            ('agent-001-v2','wrong-context','wrong'),('agent-001-v2','pilot-context','pilot')]:
        store.save(call=call,model='qwen',classifier_version=version,context_fp=fingerprint,
            status='completed',characterization=characterization(summary=summary))
    pilot={'classifier_version':'agent-001-v2','calls':[{'source':'sedia','identifier':'C-1','context_fingerprint':'pilot-context'}]}
    found=store.for_pilot(pilot,model='qwen')
    assert found[('sedia','C-1','qwen')]['characterization']['summary']=='pilot'


def test_call_index_returns_compact_embedding_window_statistics(tmp_path):
    root=make_corpus(tmp_path);call=CallRepository(root).get('sedia','C-1')
    result=CallSearchIndex(root).build([call],DeterministicEmbeddingProvider(dimensions=16),model='baseline')
    assert result['embedding_stats']=={'inputs':1,'inputs_over_limit':0,'windows':1,
        'truncated_inputs':0,'max_input_tokens':6}


def test_incremental_operational_index_keeps_history_and_reuses_embeddings(tmp_path):
    root=make_corpus(tmp_path,calls=[{'identifier':'C-1','title':'Clean energy','description':'Energy grant.'}])
    repo=CallRepository(root);calls=repo.calls();index=CallSearchIndex(root)
    class CountingEmbedder(DeterministicEmbeddingProvider):
        calls=0
        def embed_documents(self,texts):
            self.calls+=len(texts);return super().embed_documents(texts)
    embedder=CountingEmbedder(dimensions=16)
    # Un perfil histórico del piloto sobrevive al flujo operativo.
    index.build(calls,embedder,model='qwen',version='agent-001-v1',profile_name='enriched:qwen:agent-001-v1')
    index.build(calls,embedder,model='baseline',version='operational-v1',profile_name='baseline:operational-v1')
    operational='enriched:qwen:operational-v1'
    index.build(calls,embedder,model='qwen',version='operational-v1',profile_name=operational)
    first_count=embedder.calls
    index.build(calls,embedder,model='qwen',version='operational-v1',profile_name=operational)
    assert embedder.calls==first_count
    with sqlite3.connect(index.path) as db:
        assert db.execute('SELECT representation_kind FROM call_search_documents WHERE profile=?',(operational,)).fetchone()==('original',)
    assert 'enriched:qwen:agent-001-v1' in {x['profile'] for x in index.profiles()}
    assert index.contains(operational,'sedia','C-1')
    new_call={**calls[0],'identifier':'C-2','title':'Solar energy support'}
    result=index.build([*calls,new_call],embedder,model='qwen',version='operational-v1',profile_name=operational)
    assert result['documents']==2 and result['embedded']==1
    assert index.contains(operational,'sedia','C-1') and index.contains(operational,'sedia','C-2')


def test_incremental_index_uses_compatible_classification_and_updates_changed_context(tmp_path):
    root=make_corpus(tmp_path,calls=[{'identifier':'C-1','title':'Clean energy','description':'Energy grant.'}])
    repo=CallRepository(root);call=repo.calls()[0];index=CallSearchIndex(root)
    embedder=DeterministicEmbeddingProvider(dimensions=16)
    profile='enriched:qwen:operational-v1'
    cls={'execution_status':'completed','classification_id':'cls-1','context_fingerprint':'ctx-1',
        'characterization':characterization(summary='Clean energy research funding.')}
    index.build([call],embedder,model='qwen',version='operational-v1',profile_name=profile,
        classifications={('sedia','C-1'):cls})
    with sqlite3.connect(index.path) as db:
        row=db.execute('SELECT representation_kind,classification_id FROM call_search_documents WHERE profile=?',(profile,)).fetchone()
    assert row==('classification','cls-1')
    changed={**call,'description':'Updated energy grant.'}
    index.build([changed],embedder,model='qwen',version='operational-v1',profile_name=profile,
        classifications={})
    with sqlite3.connect(index.path) as db:
        row=db.execute('SELECT representation_kind,classification_id,official_description FROM call_search_documents WHERE profile=?',(profile,)).fetchone()
    assert row==('original',None,'Updated energy grant.')


def test_context_uses_existing_retriever_only_for_sparse_official_description(tmp_path):
    root=make_corpus(tmp_path);call=CallRepository(root).get('sedia','C-1');call['description']=''
    class Retriever:
        def retrieve(self,query):
            assert isinstance(query,RetrievalQuery)
            assert query.scope.calls==( ('sedia','C-1'), )
            return SimpleNamespace(hits=[SimpleNamespace(chunk_id='historic-chunk',text='Expected impact: clean energy.',
                context_text='Objectives',locator={'section_hierarchy':['Scope']},document_page_start=2,document_page_end=2)])
    prepared=build_call_context(call,CallRepository(root),retriever=Retriever())
    assert prepared['context']['supplementary_fragments'][0]['chunk_id']=='historic-chunk'
    assert prepared['references']==[{'chunk_id':'historic-chunk'}]


def test_rag_index_can_be_opened_in_read_only_mode(tmp_path):
    root=tmp_path/'corpus';RAGIndex(root)
    reader=RAGIndex(root,read_only=True)
    with reader.connect() as db, pytest.raises(sqlite3.OperationalError):
        db.execute("INSERT INTO rag_meta(key,value) VALUES('blocked','yes')")
    with sqlite3.connect(root/'rag'/'rag.sqlite3') as db:
        assert db.execute("SELECT 1 FROM rag_meta WHERE key='blocked'").fetchone() is None


def test_exports_are_compact_and_include_pending_model_rows(tmp_path):
    root=make_corpus(tmp_path);repo=CallRepository(root);call=repo.get('sedia','C-1')
    store=CallClassificationStore(root);store.ensure_schema()
    context=build_call_context(call,repo)
    store.save(call=call,model='qwen',context_fp=context['fingerprint'],status='completed',characterization=characterization())
    output=tmp_path/'reports';output.mkdir()
    (output/'pilot.json').write_text(json.dumps({'classifier_version':'agent-001-v2','calls':[
        {'source':'sedia','identifier':'C-1','context_fingerprint':context['fingerprint'],
         'context_path':'contexts/missing.json'}]}))
    spec=importlib.util.spec_from_file_location('agent001_cli_test',Path(__file__).resolve().parents[1]/'scripts'/'agent_001.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    module._exports(SimpleNamespace(corpus=str(root),output=str(output)))
    with (output/'classifications.csv').open(encoding='utf-8-sig') as stream:
        rows=list(csv.DictReader(stream))
    assert {row['model']:row['execution_status'] for row in rows}=={'qwen':'completed','ministral':'pending'}
    packaged=zipfile.ZipFile(output/'AGENT-001-review.zip')
    assert 'classifications.jsonl' in packaged.namelist()
    assert all(not name.startswith(('logs/','evidence-bundles/')) for name in packaged.namelist())
