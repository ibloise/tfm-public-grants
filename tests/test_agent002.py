import json
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from public_grants.agent002.evaluator import EvaluationController
from public_grants.agent002.exports import export_evaluations
from public_grants.agent002.models import ActionValidationError,validate_action
from public_grants.agent002.persistence import EvaluationStore
from public_grants.agent002.tools import EvaluationTools
from public_grants.call_context import CallContext
from public_grants.llm import GenerationResult
from public_grants.rag.evidence import EvidenceBundle
from public_grants.rag.index import RAGIndex
from public_grants.rag.retrieval import RetrievalHit,RetrievalResult
from public_grants.rag.vector import EmbeddingStore,VectorRetriever


def make_rag(root):
    rag=RAGIndex(root)
    with rag.connect() as db:
        db.execute('''INSERT INTO indexed_documents(document_id,source_content_id,representation_id,
            representation_sha256,representation_type,path,processing_fingerprint,metadata_json,
            alternate_representations_json,config_version) VALUES(?,?,?,?,?,?,?,?,?,?)''',
            ('doc-1','content-1','repr-1','sha-doc','markdown','local.md','fp-doc','{}','[]','test'))
        db.execute('''INSERT INTO document_relations(relation_id,indexed_document_id,source,source_id,
            capture_id,relation,provenance_json) VALUES(?,?,?,?,?,?,?)''',
            ('rel-1','doc-1','sedia','CALL-1','cap-1','call_document','{}'))
        for i,text in enumerate(('Previous general conditions.','A consortium of three entities is required.','Exception: affiliated entities count as one.')):
            chunk=f'chunk-{i}'
            db.execute('''INSERT INTO chunks(chunk_id,indexed_document_id,text,position,block_type,
                section_hierarchy_json,locator_json,page_start,page_end,chunking_version,
                representation_type,representation_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (chunk,'doc-1',text,i,'paragraph',json.dumps(['Eligibility']),json.dumps({'label':f'Section {i}'}),i+1,i+1,'test','markdown','sha-doc'))
            db.execute('''INSERT INTO chunk_occurrences(occurrence_id,chunk_id,source,source_id,capture_id,
                relation,provenance_json) VALUES(?,?,?,?,?,?,?)''',
                (f'occ-{i}',chunk,'sedia','CALL-1','cap-1','call_document',json.dumps({'reference':'call.pdf'})))
    return rag


def hit(chunk_id,text,position=1):
    occurrence={'source':'sedia','source_id':'CALL-1','capture_id':'cap-1','relation':'call_document',
        'provenance':{'reference':'call.pdf'}}
    return RetrievalHit(chunk_id,'doc-1',text,'Eligibility','paragraph',1,0.8,'higher_is_better',
        'fake',{'label':f'Section {position}','section_hierarchy':['Eligibility']},position,position,
        'markdown','sha-doc','en',1,False,(occurrence,),{})


class FakeRetriever:
    def __init__(self):self.scopes=[];self.calls=0
    def retrieve(self,query):
        self.calls+=1;self.scopes.append(query.scope)
        item=hit(f'chunk-{self.calls-1}',f'Documentary requirement {self.calls}.',self.calls)
        return RetrievalResult(query.text,query.text,query.scope,'fixture',
            {'candidate_count':1,'catalog_generation':1,'chunk_generation':1},(item,),1.0)


class FakeProvider:
    def __init__(self,actions,*,error=None):self.actions=list(actions);self.requests=[];self.error=error
    def generate(self,request):
        self.requests.append(request)
        if self.error:return GenerationResult('', 'synthetic',request.model,error=self.error,total_ms=2)
        response=self.actions.pop(0)
        return GenerationResult(json.dumps(response,ensure_ascii=False),'synthetic',request.model,
            effective_model={'name':request.model},input_tokens=20,output_tokens=8,total_ms=3)


def make_tools(tmp_path,evaluation_id='eval-test'):
    corpus=tmp_path/'corpus';make_rag(corpus)
    store=EvaluationStore(tmp_path/'reports');store.create(evaluation_id,
        {'schema_version':'agent-002-evaluation-v1','evaluation_id':evaluation_id,
         'call':{'source':'sedia','identifier':'CALL-1','title':'Example call'},
         'call_context':CallContext('sedia','CALL-1',title='Example call').to_dict(),
         'objective':'Consortium requirements','model':'qwen','max_iterations':12,'iterations':0,
         'status':'initializing','document_identity':{'fingerprint':'docs-v1'}},
        {'evaluation_id':evaluation_id,'call_id':'CALL-1','objective':'Consortium requirements',
         'findings':[],'pending_questions':[],'contradictions':[],'coverage_limitations':[]})
    memory=store.memory(evaluation_id);retriever=FakeRetriever()
    tools=EvaluationTools(corpus=corpus,store=store,evaluation_id=evaluation_id,
        source='sedia',call_id='CALL-1',call_context=CallContext('sedia','CALL-1'),
        retriever=retriever,memory=memory)
    return corpus,store,tools,retriever,memory


def controller(store,tools,memory,provider,*,evaluation_id='eval-test',max_iterations=12):
    manifest=store.manifest(evaluation_id)
    return EvaluationController(store=store,evaluation_id=evaluation_id,manifest=manifest,
        memory=memory,tools=tools,provider=provider,model='qwen3.5:9b',
        model_identity={'model':'qwen3.5:9b','digest':'fixture','processor':'100% GPU','context_length':8192})


def test_action_contract_is_validated_without_arbitrary_tool_arguments():
    assert validate_action({'action':'search_evidence','arguments':{'query':'consortium','top_k':3}})=={
        'action':'search_evidence','arguments':{'query':'consortium','top_k':3}}
    with pytest.raises(ActionValidationError):validate_action({'action':'run_sql','arguments':{'sql':'DROP TABLE'}})
    with pytest.raises(ActionValidationError):validate_action({'action':'search_evidence','arguments':{'query':'x','top_k':99}})


def test_search_scope_is_fixed_evidence_ids_are_stable_and_memory_requires_known_citations(tmp_path):
    _,store,tools,retriever,memory=make_tools(tmp_path)
    first=tools.search_evidence('consortium composition',top_k=3)
    second=tools.search_evidence('exception rules',top_k=3)
    repeated=tools.search_evidence('consortium composition',top_k=3)
    assert first['evidence_ids']==['E001'] and second['evidence_ids']==['E002']
    assert repeated['repeated'] is True and repeated['evidence_ids']==['E001']
    assert retriever.calls==2
    assert all(scope.calls==( ('sedia','CALL-1'), ) for scope in retriever.scopes)
    assert tools.read_evidence(['E001'])['evidence'][0]['text']=='Documentary requirement 1.'
    result=tools.update_memory({'findings':[{'statement':'A consortium is required.',
        'obligation':'mandatory','evidence_ids':['E001']}]})
    assert result['finding_count']==1 and memory['findings'][0]['verification_status']=='unverified'
    with pytest.raises(ValueError):tools.update_memory({'findings':[{'statement':'Unsupported citation',
        'evidence_ids':['E999']}]})
    assert len(store.evidences('eval-test'))==2
    restored=EvaluationTools(corpus=tmp_path/'corpus',store=store,evaluation_id='eval-test',
        source='sedia',call_id='CALL-1',call_context=CallContext('sedia','CALL-1'),
        retriever=FakeRetriever(),memory=store.memory('eval-test'))
    assert restored.search_evidence('same first query')['evidence_ids']==['E001']


def test_memory_rejects_uncited_or_invalid_finding_atomically_and_never_reuses_ids(tmp_path):
    _,_,tools,_,memory=make_tools(tmp_path)
    tools.search_evidence('eligibility')
    with pytest.raises(ValueError):
        tools.update_memory({'pending_questions':['should not apply'], 'findings':[{'statement':'No citation','evidence_ids':[]}]})
    assert memory['pending_questions']==[] and memory['findings']==[]
    tools.update_memory({'findings':[{'statement':'Requirement','evidence_ids':['E001']}]})
    tools.update_memory({'retire_findings':['F001']})
    with pytest.raises(ValueError):tools.update_memory({'findings':[{'id':'F001','statement':'Reused','evidence_ids':['E001']}]})


def test_read_memory_supports_compact_selection_and_pagination(tmp_path):
    _,_,tools,_,memory=make_tools(tmp_path)
    tools.search_evidence('eligibility')
    tools.update_memory({'findings':[{'statement':'Requirement one','evidence_ids':['E001']} ]})
    assert tools.read_memory(limit=1)['findings'][0]['id']=='F001'
    assert tools.read_memory(finding_ids=['F001'])['returned_count']==1


def test_expand_evidence_returns_neighboring_chunks_in_same_call_scope(tmp_path):
    _,store,tools,_,_=make_tools(tmp_path)
    item=tools._from_chunk_row({'chunk_id':'chunk-1','indexed_document_id':'doc-1','text':'A consortium of three entities is required.',
        'position':1,'block_type':'paragraph','section_hierarchy_json':'["Eligibility"]','locator_json':'{"label":"Section 1"}',
        'page_start':2,'page_end':2,'chunking_version':'test','representation_type':'markdown',
        'representation_sha256':'sha-doc','context_text':'','document_language':'en','capture_id':'cap-1',
        'corpus_document_id':None,'relation':'call_document','provenance_json':'{}'},origin='fixture')
    center=tools._register(item,origin='fixture')
    expanded=tools.expand_evidence(center['evidence_id'])
    assert {row['text'] for row in expanded['expanded_evidence']}=={
        'Previous general conditions.','Exception: affiliated entities count as one.'}
    assert all(row['evidence_id']!='E001' for row in expanded['expanded_evidence'])


def test_end_to_end_synthetic_search_memory_and_finish(tmp_path):
    _,store,tools,_,memory=make_tools(tmp_path)
    provider=FakeProvider([
        {'action':'search_evidence','arguments':{'query':'mandatory consortium composition','top_k':3}},
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'A consortium is required.',
            'kind':'requirement','obligation':'mandatory','conditions':['Three participating entities'],
            'exceptions':[],'evidence_ids':['E001']}]}}},
        {'action':'finish_evaluation','arguments':{'conclusion':'F001: The document requires a consortium; other eligibility conditions remain outside this search.'}},
    ])
    result=controller(store,tools,memory,provider).run(12)
    assert result['status']=='completed' and len(result['findings'])==1
    assert result['findings'][0]['verification_status']=='unverified'
    assert result['findings'][0]['references'][0]['evidence_id']=='E001'
    assert len(store.actions('eval-test'))==3 and len(provider.requests)==3
    third_context=json.loads(provider.requests[2].messages[1]['content'])
    assert 'Documentary requirement 1.' not in json.dumps(third_context)
    assert 'A consortium is required.' in json.dumps(third_context)


def test_iteration_limit_is_partial_and_can_resume_from_persisted_memory(tmp_path):
    _,store,tools,_,memory=make_tools(tmp_path)
    first=FakeProvider([
        {'action':'search_evidence','arguments':{'query':'consortium','top_k':1}},
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Consortium required.',
            'obligation':'mandatory','evidence_ids':['E001']}]}}},
    ])
    partial=controller(store,tools,memory,first).run(2)
    assert partial['status']=='partial' and partial['findings'][0]['statement']=='Consortium required.'
    restored_memory=store.memory('eval-test')
    resumed_tools=EvaluationTools(corpus=tmp_path/'corpus',store=store,evaluation_id='eval-test',
        source='sedia',call_id='CALL-1',call_context=CallContext('sedia','CALL-1'),
        retriever=FakeRetriever(),memory=restored_memory)
    finished=controller(store,resumed_tools,restored_memory,FakeProvider([
        {'action':'finish_evaluation','arguments':{'conclusion':'F001: La memoria persistida conserva el requisito.'}}])).run(12)
    assert finished['status']=='completed' and len(store.evidences('eval-test'))==1
    assert len(store.actions('eval-test'))==3


def test_repeated_searches_stop_as_partial_without_requerying(tmp_path):
    _,store,tools,retriever,memory=make_tools(tmp_path)
    provider=FakeProvider([{'action':'search_evidence','arguments':{'query':'same search','top_k':2}}]*3)
    result=controller(store,tools,memory,provider).run(3)
    assert result['status']=='partial' and retriever.calls==1
    assert len(store.actions('eval-test'))==3


def test_context_preflight_stops_without_calling_provider_and_keeps_memory(tmp_path):
    _,store,tools,memory_retriever,memory=make_tools(tmp_path)
    memory['pending_questions']=['x'*40000];store.save_memory('eval-test',memory)
    provider=FakeProvider([])
    result=controller(store,tools,memory,provider).run(12)
    assert result['status']=='partial' and provider.requests==[]
    assert len(store.memory('eval-test')['pending_questions'][0])==40000


def test_provider_operational_error_is_interrupted(tmp_path):
    _,store,tools,_,memory=make_tools(tmp_path)
    result=controller(store,tools,memory,FakeProvider([],error={'type':'gpu_not_confirmed','message':'no GPU'})).run(12)
    assert result['status']=='interrupted'
    assert store.manifest('eval-test')['status']=='interrupted'


def test_three_invalid_actions_fail_without_running_tools(tmp_path):
    _,store,tools,retriever,memory=make_tools(tmp_path)
    provider=FakeProvider([{'action':'execute_python','arguments':{'code':'print(1)'}}]*3)
    result=controller(store,tools,memory,provider).run(12)
    assert result['status']=='failed' and retriever.calls==0
    assert [row['status'] for row in store.actions('eval-test')]==['invalid']*3


def test_export_contains_human_readable_review_files_without_model_logs(tmp_path):
    _,store,tools,_,memory=make_tools(tmp_path)
    provider=FakeProvider([
        {'action':'search_evidence','arguments':{'query':'consortium','top_k':1}},
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'A consortium is required.',
            'obligation':'mandatory','evidence_ids':['E001']}]}}},
        {'action':'finish_evaluation','arguments':{'conclusion':'The source text states the requirement.'}},
    ])
    controller(store,tools,memory,provider).run(3)
    path=export_evaluations(store,['eval-test'])
    with zipfile.ZipFile(path) as archive:
        names=set(archive.namelist())
        assert names=={'eval-test/REPORT.md','eval-test/findings.csv','eval-test/evidence.jsonl',
            'eval-test/actions.csv','eval-test/metrics.json'}
        assert 'A consortium is required.' in archive.read('eval-test/REPORT.md').decode()
        assert not any('logs/' in name for name in names)


def test_streamlit_document_evaluation_screen_renders_findings_and_evidence(tmp_path,monkeypatch):
    pytest.importorskip('streamlit.testing.v1')
    from streamlit.testing.v1 import AppTest
    output=tmp_path/'reports';store=EvaluationStore(output)
    manifest={'evaluation_id':'eval-ui','call':{'source':'sedia','identifier':'CALL-1','title':'Example call'},
        'objective':'Consortium conditions','model':'qwen','status':'completed','max_iterations':12,'iterations':2}
    store.create('eval-ui',manifest,{'findings':[]})
    store.append_evidence('eval-ui',{'evidence_id':'E001','identity_key':'fixture','chunk_ids':['chunk-1'],
        'text':'A consortium of three entities is required.','context_text':'Eligibility','section_hierarchy':['Scope'],
        'page_start':7,'page_end':7,'document_references':[]})
    store.save_result('eval-ui',{'evaluation_id':'eval-ui','call':manifest['call'],'objective':manifest['objective'],
        'model':'qwen','status':'completed','conclusion':'The document requires consortium participation.',
        'findings':[{'id':'F001','statement':'A consortium is required.','kind':'requirement',
            'obligation':'mandatory','verification_status':'unverified','conditions':[],'exceptions':[],
            'evidence_ids':['E001']}],'pending_questions':[],'contradictions':[],'coverage_limitations':[]})
    monkeypatch.setenv('AGENT002_OUTPUT',str(output))
    app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'scripts'/'review_experiments.py'),
        default_timeout=15).run()
    app.sidebar.radio[0].set_value('Evaluaciones documentales').run()
    assert not app.exception
    rendered=' '.join(str(item.value) for item in app.markdown)+ ' '.join(str(item.value) for item in app.text)
    assert 'The document requires consortium participation.' in rendered
    assert app.expander[0].label=='F001 · A consortium is required.'
    assert store.evidences('eval-ui')[0]['text']=='A consortium of three entities is required.'


def test_read_only_embedding_store_does_not_create_or_modify_database(tmp_path):
    missing=tmp_path/'missing'/'rag'/'embeddings.sqlite3'
    with pytest.raises(FileNotFoundError):EmbeddingStore(tmp_path/'missing',read_only=True)
    assert not missing.exists()
    root=tmp_path/'ready';EmbeddingStore(root);RAGIndex(root)
    reader=EmbeddingStore(root,read_only=True)
    with reader.connect() as db,pytest.raises(sqlite3.OperationalError):
        db.execute("INSERT INTO embedding_meta(key,value) VALUES('blocked','1')")
    retriever=VectorRetriever(root,'fixture-profile',SimpleNamespace(),read_only=True)
    assert retriever.rag.read_only and retriever.store.read_only
