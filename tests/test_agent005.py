import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

from public_grants.agent004.exports import export_conversation
from public_grants.agent004.persistence import ConversationStore
from public_grants.agent004.tools import ConversationTools
from public_grants.agent004.service import chat


def _tools(tmp_path, conversation, *, search=None):
    return ConversationTools(store=ConversationStore(tmp_path/'agent004'),
        conversation_id=conversation['conversation_id'],corpus=tmp_path,
        agent002_output=tmp_path/'agent002',agent003_output=tmp_path/'agent003',
        search_profiles={'baseline'},search_function=search)


def test_search_results_are_retrieved_but_not_automatically_recommended(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    tools=_tools(tmp_path,conversation,search=lambda *args:[{'source':'sedia','identifier':f'A-{i}',
        'title':'Programa','description':'Resumen extenso','programme':'EU','topics':['IA'],
        'closing_date':'2030-01-01','status':'open','url':'https://example.test/a','score':0.8-i/10}
        for i in range(1,7)])
    tools.begin_turn('message-1','turn-1')
    result=tools.search_calls('IA sanitaria',top_k=3)
    saved=store.load(conversation['conversation_id'])
    assert result['candidates'][0]['call_id']=='A-1'
    assert result['recommendations']==[]
    assert saved['selected_calls']==[]
    assert len(saved['recovered_calls'])==6 and saved['recommended_calls']==[]
    assert result['candidates'][0]['call_ref']=='C001'
    with pytest.raises(ValueError,match='Selecciona explícitamente'):
        tools.assess_call('sedia','A-1')
    assert tools.select_call('sedia','A-1')['selected']['call_id']=='A-1'


def test_search_uses_explicit_default_profile_and_records_requested_and_effective(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create();seen=[]
    tools=ConversationTools(store=store,conversation_id=conversation['conversation_id'],corpus=tmp_path,
        search_profiles={'enriched:qwen:v2'},default_search_profile='enriched:qwen:v2',lock_search_profile=True,
        search_function=lambda query,filters,k,profile:(seen.append(profile) or []))
    tools.begin_turn('message','turn')
    result=tools.search_calls('energía')
    _,artifact=store.result(conversation['conversation_id'],result['result_id'])
    assert seen==['enriched:qwen:v2']
    assert artifact['requested_index_profile'] is None
    assert artifact['index_profile']=='enriched:qwen:v2'
    with pytest.raises(ValueError,match='Perfil experimental fijo'):
        tools.search_calls('energía',index_profile='baseline')


def test_context_uses_recent_history_and_persisted_result_references(tmp_path):
    from public_grants.agent004.controller import ChatController
    store=ConversationStore(tmp_path/'agent004');conversation=store.create();cid=conversation['conversation_id']
    data=store.load(cid)
    data['messages']=[{'role':'user','content':f'mensaje {i} '+('antiguo '*80)} for i in range(30)]
    store.save(cid,data)
    for i in range(12):store.save_result(cid,'search',{'candidates':[]},f'Resultado {i}')
    tools=_tools(tmp_path,conversation)
    controller=ChatController(store=store,conversation_id=cid,provider=object(),model='mock',
        model_identity=None,tools=tools,context_window=4096,max_tokens=400)
    context=controller._context('consulta actual',None)
    assert context['current_message']=='consulta actual'
    assert len(context['iteration_history'])<30
    assert len(context['recent_results'])<=4
    assert len(store.load(cid)['messages'])==30
    assert context['context_budget']['estimated_context_tokens']>0


def test_retry_can_deterministically_reuse_completed_tool_result(tmp_path):
    from public_grants.agent004.controller import ChatController
    store=ConversationStore(tmp_path/'agent004');conversation=store.create();cid=conversation['conversation_id']
    user=store.append_message(cid,'user','Busca convocatorias de IA.')
    data=store.load(cid);data['turns'].append({'turn_id':'old-turn','user_message_id':user['message_id'],'status':'failed'})
    store.save(cid,data)
    store.append_log(cid,'old-turn',1,{'action':'search_calls','arguments':{'query':'IA','filters':{},'top_k':3},
        'status':'completed','result':{'result_id':'R1','candidates':[]}})
    controller=ChatController(store=store,conversation_id=cid,provider=object(),model='mock',model_identity=None,
        tools=_tools(tmp_path,conversation),turn_id='retry-turn')
    cached=controller._completed_action_for_retry(user['message_id'],'search_calls',{'query':'IA','filters':{},'top_k':3})
    assert cached['reused'] is True and cached['result_id']=='R1'
    assert controller._completed_action_for_retry(user['message_id'],'search_calls',{'query':'IA','filters':{},'top_k':3}) is None


def test_profile_provenance_updates_without_semantic_version_and_inferred_is_excluded(tmp_path,monkeypatch):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    tools=_tools(tmp_path,conversation)
    one=store.append_message(conversation['conversation_id'],'user','Somos una PYME española.')
    tools.begin_turn(one['message_id'],'turn-1')
    tools.update_profile(changes=[{'field':'entity_type','value':'PYME','certainty':'explicit'}])
    first=store.load(conversation['conversation_id'])['profile']
    two=store.append_message(conversation['conversation_id'],'user','Confirmo de nuevo que somos una PYME.')
    tools.begin_turn(two['message_id'],'turn-2')
    tools.update_profile(changes=[{'field':'entity_type','value':'PYME','certainty':'explicit'}])
    profile=store.load(conversation['conversation_id'])['profile']
    assert profile['version']==first['version']==1
    assert len(profile['facts']['entity_type']['source_message_ids'])==2
    tools.update_profile(changes=[{'field':'sector','value':'biotecnología','certainty':'inferred'}])
    assert store.load(conversation['conversation_id'])['profile']['version']==1
    data=store.load(conversation['conversation_id'])
    data['selected_calls'].append({'source':'sedia','call_id':'CALL-9'});store.save(conversation['conversation_id'],data)
    received={}
    def fake_assess(call_id,applicant_profile,**kwargs):
        received.update(applicant_profile)
        return {'assessment_id':'A1','evaluation_id':'E1','profile_fingerprint':'fp',
            'call':{'source':'sedia','identifier':call_id},'conclusion':{'status':'indeterminate'},'requirements':[]}
    import public_grants.agent003.service as a3
    monkeypatch.setattr(a3,'assess_eligibility',fake_assess)
    tools.assess_call('sedia','CALL-9')
    assert 'sector' not in received['facts']


def test_documentary_references_resolve_to_result_and_origin_evaluation(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    result=store.save_result(conversation['conversation_id'],'investigation',{
        'evaluation_id':'E-BASE','followup_evaluation_id':'E-FOLLOW',
        'findings':[{'id':'F1','evidence_ids':['E-FOLLOW::DOC-1'],'source_evaluation_id':'E-FOLLOW'}]},'Investigación')
    tools=_tools(tmp_path,conversation)
    with pytest.raises(ValueError,match='evaluation_id'):
        tools.validate_references([{'result_id':result['result_id'],'evidence_ids':['E-FOLLOW::DOC-1']}])
    with pytest.raises(ValueError,match='no pertenece'):
        tools.validate_references([{'result_id':result['result_id'],'evaluation_id':'E-OTHER',
            'evidence_ids':['E-FOLLOW::DOC-1']}])
    validated=tools.validate_references([{'result_id':result['result_id'],'evaluation_id':'E-FOLLOW',
        'evidence_ids':['E-FOLLOW::DOC-1']}])
    assert validated[0]['evaluation_id']=='E-FOLLOW'


def test_previous_result_can_be_filtered_to_a_single_requirement(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    result=store.save_result(conversation['conversation_id'],'assessment',{'evaluation_id':'E1',
        'requirements':[{'requirement':{'id':'F1','statement':'Residencia española'},'verification':{},'outcome':{}},
            {'requirement':{'id':'F2','statement':'Tamaño de empresa'},'verification':{},'outcome':{}}]},'Evaluación')
    tools=_tools(tmp_path,conversation)
    selected=tools.read_previous_result(result['result_id'],requirement_id='F2')
    assert selected['requirement']['requirement']['statement']=='Tamaño de empresa'
    with pytest.raises(KeyError):tools.read_previous_result(result['result_id'],requirement_id='F9')


def test_logs_keep_inference_and_actions_separate_and_export_compact_package(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    store.append_log(conversation['conversation_id'],'turn-1',1,{'model':'qwen','input_tokens':7,'output_tokens':3})
    store.append_log(conversation['conversation_id'],'turn-1',1,{'action':'search_calls','status':'completed'})
    store.save_result(conversation['conversation_id'],'search',{'query':'IA','candidates':[
        {'source':'sedia','identifier':'C1','title':'Call','programme':'EU','description':'Resumen',
         'topics':['IA'],'closing_date':None,'status':'open','url':'https://example.test'}]},'1 convocatoria',turn_id='turn-1')
    data=store.load(conversation['conversation_id']);data['messages']=[{'role':'user','content':'Busco IA'},
        {'role':'assistant','content':'Hay una convocatoria relevante.','references':[]}];store.save(conversation['conversation_id'],data)
    assert len((store.path(conversation['conversation_id'])/'logs'/'inference.jsonl').read_text().splitlines())==1
    assert len((store.path(conversation['conversation_id'])/'logs'/'actions.jsonl').read_text().splitlines())==1
    destination=export_conversation(conversation['conversation_id'],output=tmp_path/'agent004',
        agent002_output=tmp_path/'agent002')
    with zipfile.ZipFile(destination) as archive:
        names=set(archive.namelist())
        assert {'REPORT.md','messages.jsonl','profile.json','search_results.csv','requirements.csv',
            'verification.csv','eligibility.csv','evidence.jsonl','metrics.json','configuration.json'}<=names
        metrics=json.loads(archive.read('metrics.json'))
        assert metrics['inference_calls']==1 and metrics['searches']==1


def test_export_separates_historical_cached_investigation_cost(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create();cid=conversation['conversation_id']
    store.save_result(cid,'investigation',{'evaluation_id':'old-eval','status':'completed','reused':True,
        'metrics':{'iterations':7,'input_tokens':1400,'output_tokens':250,'latency_ms':18000},'findings':[]},
        'Investigación reutilizada.',turn_id='turn-1')
    destination=export_conversation(cid,output=tmp_path/'agent004',agent002_output=tmp_path/'agent002')
    with zipfile.ZipFile(destination) as archive:metrics=json.loads(archive.read('metrics.json'))
    assert metrics['components']['document_evaluator']['calls']==0
    assert metrics['historical_reuse_cost']['document_evaluator']['calls']==7
    assert metrics['historical_reuse_cost']['document_evaluator']['input_tokens']==1400


def test_failed_turn_can_retry_without_duplicating_user_message(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    class Flaky:
        def __init__(self):self.fail=True
        def generate(self,request):
            if self.fail:
                self.fail=False;raise RuntimeError('transient provider failure')
            from public_grants.llm import GenerationResult
            return GenerationResult(json.dumps({'action':'respond','arguments':{'answer':'Retomado.',
                'references':[],'pending_questions':[]}}),provider='mock',requested_model=request.model,
                effective_model={'name':'mock'},input_tokens=5,output_tokens=2,total_ms=1)
    provider=Flaky();common={'conversation_id':conversation['conversation_id'],'provider':provider,
        'corpus':tmp_path,'output':tmp_path/'agent004','agent002_output':tmp_path/'agent002',
        'agent003_output':tmp_path/'agent003','search_profiles':{'baseline'}}
    failed=chat('Busco financiación.',**common)
    assert failed['status']=='failed'
    resumed=chat('',retry=True,retry_turn_id=store.load(conversation['conversation_id'])['turns'][0]['turn_id'],**common)
    saved=store.load(conversation['conversation_id'])
    assert resumed['status']=='completed'
    assert sum(x['role']=='user' for x in saved['messages'])==1
    assert [x['status'] for x in saved['turns']]==['failed','completed']


def test_provider_initialization_failure_does_not_persist_user_message(tmp_path,monkeypatch):
    import public_grants.agent004.service as service
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    monkeypatch.setattr(service,'_provider',lambda *args,**kwargs:(_ for _ in ()).throw(RuntimeError('unavailable')))
    with pytest.raises(RuntimeError,match='unavailable'):
        service.chat('Este mensaje debe poder reenviarse.',conversation_id=conversation['conversation_id'],
            output=tmp_path/'agent004',corpus=tmp_path,search_profiles={'baseline'})
    saved=store.load(conversation['conversation_id'])
    assert saved['messages']==[] and saved.get('turns',[])==[]


def test_conversation_lock_rejects_overlapping_turns(tmp_path):
    store=ConversationStore(tmp_path/'agent004');conversation=store.create()
    with store.lock(conversation['conversation_id']):
        with pytest.raises(RuntimeError,match='Ya hay un turno'):
            with store.lock(conversation['conversation_id']):pass


def test_orchestrator_is_restored_after_tool_and_progress_events_are_emitted(tmp_path,monkeypatch):
    import public_grants.agent004.service as service
    from public_grants.llm import GenerationResult
    class Provider:
        def __init__(self):self.calls=0
        def generate(self,request):
            self.calls+=1
            if self.calls==1:
                action={'action':'search_calls','arguments':{'query':'IA','top_k':1,'index_profile':'baseline'}}
            else:
                context=json.loads(request.messages[1]['content']);call_ref=context['recent_tool_result']['candidates'][0]['call_ref']
                action={'action':'respond','arguments':{'answer':'Convocatoria encontrada; relevancia temática no implica elegibilidad.',
                    'references':[call_ref],
                    'pending_questions':[]}}
            return GenerationResult(json.dumps(action),provider='mock',requested_model=request.model,
                effective_model={'name':'mock'},input_tokens=8,output_tokens=4,total_ms=2)
    provider=Provider();prepared=[];events=[];identity={'model':'qwen3.5:9b','digest':'mock'}
    def prepare():prepared.append(True);return identity
    monkeypatch.setattr(service,'_provider',lambda model,provider=None:(provider,'qwen3.5:9b',identity,prepare))
    result=chat('Busco IA.',provider=provider,corpus=tmp_path,output=tmp_path/'agent004',
        agent002_output=tmp_path/'agent002',agent003_output=tmp_path/'agent003',
        search_profiles={'baseline'},search_function=lambda *args:[{'source':'sedia','identifier':'CALL-1',
            'title':'Convocatoria','description':'IA sanitaria','score':0.9}],on_event=events.append)
    assert result['status']=='completed'
    assert len(prepared)==2
    assert any(event['event']=='search_calls' and event['status']=='started' for event in events)


def test_streamlit_app_starts_without_initializing_models(tmp_path,monkeypatch):
    import yaml
    config={'version':1,'database':str(tmp_path/'data/public_grants.sqlite3'),'storage':str(tmp_path/'data/storage'),
        'embedding':{'model':'synthetic','dimensions':8,'device':'cuda'},
        'models':{x:'synthetic' for x in ('classification','orchestration','investigation','verification','compliance')},
        'processing':{'processor':'synthetic','version':'1','options':{}}}
    manifest={'version':1,'sources':{x:{'enabled':True,'selection':{'mode':'explicit','identifiers':[]}} for x in ('bdns','sedia')}}
    cfg=tmp_path/'application.yaml';corpus=tmp_path/'corpus.yaml';cfg.write_text(yaml.safe_dump(config));corpus.write_text(yaml.safe_dump(manifest))
    monkeypatch.setenv('PUBLIC_GRANTS_CONFIG_PATH',str(cfg));monkeypatch.setenv('PUBLIC_GRANTS_MANIFEST_PATH',str(corpus))
    import public_grants.agent004.service as service
    monkeypatch.setattr(service,'_provider',lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('No debe inicializar modelos al abrir.')))
    from public_grants.streamlit_app import _service
    _service.clear()
    AppTest=pytest.importorskip('streamlit.testing.v1').AppTest
    app=AppTest.from_file(str(Path(__file__).parents[1]/'scripts'/'review_experiments.py')).run()
    assert not app.exception
    assert app.title[0].value=='Public Grants' and 'Asistente' in app.sidebar.radio[0].options
    assert (tmp_path/'data/public_grants.sqlite3').exists()
    _service.clear()


def test_streamlit_renders_recommendations_and_structured_references(tmp_path,monkeypatch):
    import yaml
    # Los datos legacy existen deliberadamente, pero la interfaz nueva no los importa.
    legacy=tmp_path/'reports'/'agent-004';legacy.mkdir(parents=True)
    (legacy/'conversation.json').write_text(json.dumps({'recommended_calls':[{'title':'Programa piloto'}]}),encoding='utf-8')
    config={'version':1,'database':str(tmp_path/'data/public_grants.sqlite3'),'storage':str(tmp_path/'data/storage'),
        'embedding':{'model':'synthetic','dimensions':8,'device':'cuda'},
        'models':{x:'synthetic' for x in ('classification','orchestration','investigation','verification','compliance')},
        'processing':{'processor':'synthetic','version':'1','options':{}}}
    manifest={'version':1,'sources':{x:{'enabled':True,'selection':{'mode':'explicit','identifiers':[]}} for x in ('bdns','sedia')}}
    cfg=tmp_path/'application.yaml';corpus=tmp_path/'corpus.yaml';cfg.write_text(yaml.safe_dump(config));corpus.write_text(yaml.safe_dump(manifest))
    monkeypatch.setenv('PUBLIC_GRANTS_CONFIG_PATH',str(cfg));monkeypatch.setenv('PUBLIC_GRANTS_MANIFEST_PATH',str(corpus))
    import public_grants.agent004.service as service
    monkeypatch.setattr(service,'_provider',lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('No debe inicializar modelos.')))
    from public_grants.streamlit_app import _service
    _service.clear()
    AppTest=pytest.importorskip('streamlit.testing.v1').AppTest
    app=AppTest.from_file(str(Path(__file__).parents[1]/'scripts'/'review_experiments.py')).run()
    assert not app.exception
    assert app.title[0].value=='Public Grants'
    assert all('Comparación' not in option and 'Experimentos' not in option for option in app.sidebar.radio[0].options)
    assert len(list((tmp_path/'data').rglob('*.sqlite3')))==1
    _service.clear()


def test_scenario_listing_does_not_initialize_models():
    runner=Path(__file__).parents[1]/'scripts'/'agent_005_scenarios.py'
    spec=importlib.util.spec_from_file_location('agent005_runner',runner)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    assert module.main(['--list'])==0


def test_scenario_resume_retries_same_logical_message_without_skipping(tmp_path,monkeypatch):
    runner=Path(__file__).parents[1]/'scripts'/'agent_005_scenarios.py'
    spec=importlib.util.spec_from_file_location('agent005_resume_runner',runner)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    scenario_file=tmp_path/'scenarios.json';scenario_file.write_text(json.dumps({'scenarios':[
        {'id':'tiny','purpose':'mock','turns':['uno','dos']}]}),encoding='utf-8')
    monkeypatch.setattr(module,'SCENARIOS',scenario_file);monkeypatch.setattr(module,'OUT',tmp_path/'runs')
    monkeypatch.setattr(module,'available_search_profiles',lambda corpus:{'enriched:qwen:agent-001-v1'})
    calls=[]
    def fake_chat(message,*,conversation_id,output,existing_user_message_id,turn_id,retry=False,retry_turn_id=None,**kwargs):
        store=ConversationStore(output);data=store.load(conversation_id);calls.append((message,retry,retry_turn_id))
        if not retry and len(calls)==1:
            data['turns'].append({'turn_id':turn_id,'user_message_id':existing_user_message_id,'status':'failed'})
            store.save(conversation_id,data)
            return {'turn_id':turn_id,'status':'failed','answer':'fallo'}
        data['turns'].append({'turn_id':turn_id,'user_message_id':existing_user_message_id,'status':'completed'})
        store.save(conversation_id,data)
        return {'turn_id':turn_id,'status':'completed','answer':'ok','references':[],'result_ids':[]}
    monkeypatch.setattr(module,'chat',fake_chat)
    common=['--scenario','tiny','--corpus',str(tmp_path),'--output',str(tmp_path/'agent004'),
        '--agent002-output',str(tmp_path/'agent002'),'--agent003-output',str(tmp_path/'agent003')]
    assert module.main(common)==2
    run_path=next((tmp_path/'runs').glob('*.json'));run_id=run_path.stem
    assert module.main(['--resume',run_id])==0
    run=json.loads(run_path.read_text(encoding='utf-8'))
    saved=ConversationStore(tmp_path/'agent004').load(run['conversation_id'])
    assert [x['state'] for x in run['messages']]==['completed','completed']
    assert [x['content'] for x in saved['messages'] if x['role']=='user']==['uno','dos']
    assert calls[1][1] is True and calls[1][2] is not None
