"""Validación sintética DATA-004: interfaz, reanudación, lectura y exportación."""
import json, zipfile
from datetime import datetime, timezone
from io import BytesIO

import yaml
from sqlalchemy import func,select
from streamlit.testing.v1 import AppTest

from corpus_fixture import build
from test_domain_services import ActionSequenceProvider,ChatProvider,ScriptedProvider,StructuredProvider
from public_grants.investigation.service import investigation_fingerprint
from public_grants.assistant.service import run_turn
from public_grants.assistant.service import ConversationStore
from public_grants.llm import GenerationResult
from public_grants.application import ApplicationService
from public_grants.knowledge import KnowledgeService
from public_grants.persistence.models import (ActionExecution,Conversation,ConversationResult,Message,Turn,SearchRun,Grant)


class FailedOnceProvider:
    model_identity={'model':'synthetic-chat'}
    def generate(self,request):
        return GenerationResult(response='',provider='fixture',requested_model=request.model,
            effective_model={'name':'synthetic-chat'},error={'type':'fixture','message':'interrupción simulada'},total_ms=1)


class GetCallThenFailureProvider:
    model_identity={'model':'synthetic-chat'}
    def __init__(self): self.calls=0
    def generate(self,request):
        self.calls+=1
        if self.calls==1:
            response={'action':'get_call','arguments':{'source':'bdns','call_id':'B-1'}}
            return GenerationResult(response=json.dumps(response),provider='fixture',requested_model=request.model,
                effective_model={'name':'synthetic-chat'},input_tokens=10,output_tokens=5,total_ms=1)
        return GenerationResult(response='',provider='fixture',requested_model=request.model,
            effective_model={'name':'synthetic-chat'},error={'type':'fixture','message':'fallo posterior'},total_ms=1)


def test_conversation_view_defers_artifacts_until_requested(tmp_path):
    pipe,engine=build(tmp_path);store=ConversationStore(pipe.sessions)
    state=store.create();cid=state['conversation_id'];turn_id='artifact-turn'
    with pipe.sessions.begin() as session:
        session.add(Turn(id=turn_id,conversation_id=cid,sequence=1,status='completed',attempt=1))
    store.save_result(cid,'search',{'payload':'x'*100000},'resultado',turn_id=turn_id)
    app=ApplicationService(pipe.config,pipe.manifest,pipe.sessions,pipeline=pipe)
    light=app.conversation_data(cid)
    assert light['results'][0].artifact is None
    assert light['events']==[] and light['inferences']==[]
    detail=app.conversation_data(cid,debug_turn_id=turn_id,include_artifacts=True)
    assert detail['results'][0].artifact['payload']=='x'*100000
    engine.dispose()


def _providers():
    return {'model':'synthetic-chat','investigator_provider':ScriptedProvider(),
        'verifier_provider':StructuredProvider({'grounding':'supported','interpretation':'supported',
            'applicability':'supported','explanation':'Fuente sintética.'}),
        'compliance_provider':StructuredProvider({'status':'unknown','applicability':'unknown',
            'condition_status':'unresolved','justification':'Información insuficiente.',
            'profile_facts_used':[],'additional_information_needed':['Datos de entidad'],
            'condition_unresolved':True,'unresolved_alternatives':True,'exceptions_unresolved':True})}


def test_retry_keeps_user_message_and_conversation_bundle_is_complete(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    initial=run_turn(knowledge=knowledge,conversation_id=None,message='Busca ayudas de energía',
        provider=FailedOnceProvider(),**_providers())
    assert initial['status']=='failed'
    with pipe.sessions() as session:
        first=session.scalar(select(Turn).where(Turn.id==initial['turn_id']))
        conversation=session.get(Conversation,initial['conversation_id'])
        assert first.status=='failed'
        assert sum(x['role']=='user' for x in conversation.state['messages'])==1
    retried=run_turn(knowledge=knowledge,conversation_id=initial['conversation_id'],retry_turn_id=initial['turn_id'],
        message=None,provider=ChatProvider(),max_iterations=3,**_providers())
    assert retried['status']=='completed',retried
    store=ApplicationService(pipe.config,pipe.manifest,pipe.sessions,pipeline=pipe)
    state=store.conversation_data(initial['conversation_id'])['state']
    assert sum(x['role']=='user' for x in state['messages'])==1
    assert len(state['turns'])==2
    assert state['turns'][1]['retry_of_turn_id']==initial['turn_id']
    assert state['turns'][1]['attempt']==2
    assert state['turns'][1]['user_message_id']==state['turns'][0]['user_message_id']
    try:run_turn(knowledge=knowledge,conversation_id=initial['conversation_id'],retry_turn_id=initial['turn_id'],
        provider=ChatProvider(),**_providers())
    except ValueError as exc:assert 'completado' in str(exc)
    else:raise AssertionError('No debe duplicarse un turno con un intento completado.')
    assessed=run_turn(knowledge=knowledge,conversation_id=initial['conversation_id'],message='Evalúa la convocatoria seleccionada',
        provider=ChatProvider([{'action':'assess_call','arguments':{'call_ref':'C001'}},
            {'action':'respond','arguments':{'answer':'La evaluación documental es conservadora y requiere los datos indicados.',
                'references':['C001'],'pending_questions':[],'recommended_refs':[]}}]),
        max_iterations=3,**_providers())
    assert assessed['status']=='completed',assessed
    archive=zipfile.ZipFile(BytesIO(store.export_conversation(initial['conversation_id'])))
    expected={'REPORT.md','messages.jsonl','profile.json','search_results.csv','recommendations.csv','requirements.csv',
        'verification.csv','eligibility.csv','evidence.jsonl','actions.jsonl','metrics.json','configuration.json','corpus_snapshot.json'}
    assert expected.issubset(set(archive.namelist()))
    assert json.loads(archive.read('metrics.json'))['turns']==3
    assert b'Presentar memoria' in archive.read('requirements.csv')
    with pipe.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Message).where(Message.conversation_id==initial['conversation_id'],Message.role=='user'))==2
        assert session.scalar(select(func.count()).select_from(ConversationResult).where(ConversationResult.conversation_id==initial['conversation_id']))>=1
    engine.dispose()


def test_post_tool_error_preserves_result_and_retry_reuses_compatible_action(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval,storage=pipe.storage)
    failed=run_turn(knowledge=knowledge,conversation_id=None,message='Consulta la convocatoria B-1',
        provider=GetCallThenFailureProvider(),model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
    assert failed['status']=='partial'
    assert 'Ficha oficial' in failed['answer']
    assert failed['result_ids']
    retried=run_turn(knowledge=knowledge,conversation_id=failed['conversation_id'],
        retry_turn_id=failed['turn_id'],provider=ChatProvider([
            {'action':'get_call','arguments':{'source':'bdns','call_id':'B-1'}},
            {'action':'respond','arguments':{'answer':'La ficha de B-1 está disponible en C001.',
                'references':['C001'],'pending_questions':[],'recommended_refs':[]}},
        ]),model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
    assert retried['status']=='completed',retried
    with pipe.sessions() as session:
        rows=list(session.scalars(select(ActionExecution).where(
            ActionExecution.conversation_id==failed['conversation_id'],ActionExecution.name=='get_call')))
        assert [row.status for row in rows]==['completed','reused']
    engine.dispose()


def test_retry_does_not_reuse_action_from_previous_behavior_version(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval,storage=pipe.storage)
    failed=run_turn(knowledge=knowledge,conversation_id=None,message='Consulta la convocatoria B-1',
        provider=GetCallThenFailureProvider(),model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
    with pipe.sessions.begin() as session:
        row=session.scalar(select(ActionExecution).where(
            ActionExecution.conversation_id==failed['conversation_id'],ActionExecution.name=='get_call'))
        attempts=list(row.attempts)
        attempts[0]={**attempts[0],'behavior_version':'chat-orchestration-v1'}
        row.attempts=attempts
    retried=run_turn(knowledge=knowledge,conversation_id=failed['conversation_id'],
        retry_turn_id=failed['turn_id'],provider=ChatProvider([
            {'action':'get_call','arguments':{'source':'bdns','call_id':'B-1'}},
            {'action':'respond','arguments':{'answer':'La ficha de B-1 está disponible en C001.',
                'references':['C001'],'pending_questions':[],'recommended_refs':[]}},
        ]),model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
    assert retried['status']=='completed',retried
    with pipe.sessions() as session:
        rows=list(session.scalars(select(ActionExecution).where(
            ActionExecution.conversation_id==failed['conversation_id'],ActionExecution.name=='get_call')))
        assert [row.status for row in rows]==['completed','completed']
    engine.dispose()


def test_catalog_readiness_and_fingerprint_are_scoped_to_official_documents(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    service=ApplicationService(pipe.config,pipe.manifest,pipe.sessions,pipeline=pipe)
    assert len(service.catalog())==2
    overview=service.corpus_overview()
    assert overview['grant_count']==2 and overview['recoverable']==2
    with pipe.sessions.begin() as session:
        grant=service.knowledge.get_grant('bdns','B-1')
        before=investigation_fingerprint(service.knowledge,grant['id'])
        from public_grants.persistence.models import GrantCapture
        capture=session.scalar(select(GrantCapture).where(GrantCapture.grant_id==grant['id']))
        capture.captured_at=capture.captured_at.replace(year=capture.captured_at.year+1)
    assert investigation_fingerprint(service.knowledge,grant['id'])==before
    with pipe.sessions.begin() as session:
        capture=session.scalar(select(GrantCapture).where(GrantCapture.grant_id==grant['id']))
        capture.raw_payload={**capture.raw_payload,'descripcion':'Contenido oficial modificado.'}
    assert investigation_fingerprint(service.knowledge,grant['id'])!=before
    chunks=service.search_chunks('presupuesto técnico',grant_id=grant['id'],limit=5)
    assert chunks
    engine.dispose()


def test_streamlit_starts_on_an_empty_configured_database(tmp_path,monkeypatch):
    from public_grants.ui.streamlit_app import _service
    config={'version':1,'database':str(tmp_path/'data/public_grants.sqlite3'),'storage':str(tmp_path/'data/storage'),
        'embedding':{'model':'synthetic','dimensions':8,'device':'cuda'},
        'models':{key:'synthetic' for key in ('classification','orchestration','investigation','verification','compliance')},
        'processing':{'processor':'synthetic','version':'1','options':{}}}
    manifest={'version':1,'sources':{name:{'enabled':True,'selection':{'mode':'explicit','identifiers':[]}}
        for name in ('bdns','sedia')}}
    config_path=tmp_path/'application.yaml';manifest_path=tmp_path/'corpus.yaml'
    config_path.write_text(yaml.safe_dump(config),encoding='utf-8');manifest_path.write_text(yaml.safe_dump(manifest),encoding='utf-8')
    monkeypatch.setenv('PUBLIC_GRANTS_CONFIG_PATH',str(config_path));monkeypatch.setenv('PUBLIC_GRANTS_MANIFEST_PATH',str(manifest_path))
    _service.clear()
    app_path=__import__('pathlib').Path(__file__).parents[1]/'src/public_grants/ui/streamlit_app.py'
    app=AppTest.from_file(str(app_path)).run()
    assert not app.exception
    assert app.title[0].value=='Public Grants'
    for page in ('Convocatorias','Gestión del corpus','Actividad y evaluación','Configuración'):
        app.sidebar.radio[0].set_value(page).run()
        assert not app.exception, (page,app.exception)
    assert (tmp_path/'data/public_grants.sqlite3').is_file()
    assert len(list((tmp_path/'data').rglob('*.sqlite3')))==1
    _service.clear()


def test_streamlit_renders_turn_results_debug_and_retry_without_model_calls(tmp_path,monkeypatch):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    store=ConversationStore(pipe.sessions)
    state=store.create();cid=state['conversation_id'];turn_id='ui-failed-turn'
    state['turns'].append({'turn_id':turn_id,'user_message_id':'pending','status':'failed','attempt':1,
        'retry_of_turn_id':None,'logical_turn_id':turn_id})
    store.save(cid,state)
    user=store.append_message(cid,'user','Busca ayudas');state=store.load(cid)
    state['turns'][0]['user_message_id']=user['message_id'];store.save(cid,state)
    store.append_message(cid,'assistant','Encontré una recomendación.',turn_id=turn_id)
    search=store.save_result(cid,'search',{'query':'energía','candidates':[
        {'source':'bdns','identifier':'B-1','title':'Ayuda energía B-1','position':1,'score':0.8},
        {'source':'sedia','identifier':'S-1','title':'Ayuda energía S-1','position':2,'score':0.6}]},
        '2 candidatas recuperadas',turn_id=turn_id)
    call=store.save_result(cid,'call',{'official':{'source':'sedia','identifier':'S-1','title':'Ayuda energía S-1'}},
        'Ficha oficial',turn_id=turn_id)
    c001=store.call_reference(cid,'bdns','B-1');store.link_call_reference_result(cid,c001,search['result_id'])
    c002=store.call_reference(cid,'sedia','S-1');store.link_call_reference_result(cid,c002,call['result_id'])
    store.append_log(cid,turn_id,1,{'action':'respond','status':'completed','result':{'recommended_refs':[c001]}})
    config_path=tmp_path/'application.yaml';manifest_path=tmp_path/'manifest.yaml'
    config_path.write_text(yaml.safe_dump(pipe.config.model_dump(mode='json')),encoding='utf-8')
    manifest_path.write_text(yaml.safe_dump(pipe.manifest.model_dump(mode='json')),encoding='utf-8')
    monkeypatch.setenv('PUBLIC_GRANTS_CONFIG_PATH',str(config_path));monkeypatch.setenv('PUBLIC_GRANTS_MANIFEST_PATH',str(manifest_path))
    from public_grants.ui.streamlit_app import _service
    _service.clear()
    ui_path=__import__('pathlib').Path(__file__).parents[1]/'src/public_grants/ui/streamlit_app.py'
    ui=AppTest.from_file(str(ui_path));ui.session_state['conversation_id']=cid
    ui.run()
    assert not ui.exception,ui.exception
    next(x for x in ui.button if x.label.startswith('Ver resultados estructurados')).click().run()
    assert not ui.exception,ui.exception
    buttons=[x.label for x in ui.button]
    assert any(label.startswith('Ficha') for label in buttons),{
        'buttons':buttons,'choices':ui.sidebar.selectbox[0].options,'session':dict(ui.session_state)}
    assert any(label=='Usar como contexto' for label in buttons)
    assert any(label=='Investigar' for label in buttons)
    assert any(label=='Evaluar elegibilidad' for label in buttons)
    assert any(x.label=='Reintentar este turno' for x in ui.button)
    ui.sidebar.checkbox[0].check().run()
    assert not ui.exception,ui.exception
    next(x for x in ui.button if x.label=='Cargar detalles de depuración').click().run()
    assert not ui.exception,ui.exception
    ui.sidebar.button[0].click().run()
    assert not ui.exception,ui.exception
    assert ui.session_state['conversation_id']!=cid
    engine.dispose()


def test_evidence_reference_resolves_chunk_and_original_from_single_registry_id(tmp_path):
    from public_grants.investigation.service import InvestigationStore
    from public_grants.persistence.models import Chunk,ChunkOccurrence
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    service=ApplicationService(pipe.config,pipe.manifest,pipe.sessions,pipeline=pipe)
    store=ConversationStore(pipe.sessions);state=store.create();cid=state['conversation_id']
    with pipe.sessions() as session:
        chunk=session.scalar(select(Chunk))
        occurrence=session.scalar(select(ChunkOccurrence).where(ChunkOccurrence.chunk_id==chunk.id))
    evidence_store=InvestigationStore(pipe.sessions,service.knowledge)
    evaluation_id='ui-evidence-evaluation'
    manifest={'call':{'source':'bdns','identifier':'B-1'},'objective':'validación UI','scope':'focused',
        'document_identity':{'fingerprint':'a'*64}}
    evidence_store.create(evaluation_id,manifest,{})
    evidence_store.append_evidence(evaluation_id,{'evidence_id':'evidence-1','chunk_ids':[chunk.id],
        'text':chunk.text,'locator':chunk.locator,'representation_id':None,
        'occurrences':[{'capture_id':occurrence.capture_id,'reference_id':occurrence.reference_id}]})
    result=store.save_result(cid,'investigation',{'evaluation_id':evaluation_id,
        'evidence_ids':['evidence-1'],'findings':[]},'Investigación sintética')
    store.evidence_reference(cid,evaluation_id,'evidence-1',result['result_id'])
    detail=service.reference_detail(cid,'E001')
    evidence=detail['details'][0]['evidence']
    assert evidence['text'] and evidence['document_label']
    assert evidence['locator'] is not None and evidence['original_path']
    direct=service.evidence_detail(evaluation_id,'evidence-1')
    assert direct['original_path'] and direct['document_label']
    engine.dispose()


def test_investigation_evidence_references_are_valid_for_new_and_reused_results(tmp_path):
    from public_grants.investigation.service import InvestigationStore
    from public_grants.persistence.models import Chunk,ChunkOccurrence
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    store=ConversationStore(pipe.sessions);state=store.create();cid=state['conversation_id']
    grant=knowledge.get_grant('bdns','B-1')
    rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    assert rows
    knowledge.search_chunks=lambda query,**filters: rows
    with pipe.sessions() as session:
        chunk=session.get(Chunk,rows[0]['chunk_id'])
        occurrence=session.scalar(select(ChunkOccurrence).where(ChunkOccurrence.chunk_id==chunk.id))
    prior_id='prior-conversation-evidence'
    investigation_store=InvestigationStore(pipe.sessions,knowledge)
    investigation_store.create(prior_id,{'call':{'source':'bdns','identifier':'B-1'},
        'objective':'evidencia previa','scope':'focused','document_identity':{'fingerprint':'a'*64}}, {})
    investigation_store.append_evidence(prior_id,{'evidence_id':'prior-E001','chunk_ids':[chunk.id],
        'text':chunk.text,'locator':chunk.locator,'representation_id':None,
        'occurrences':[{'capture_id':occurrence.capture_id,'reference_id':occurrence.reference_id}]})
    prior=store.save_result(cid,'investigation',{'evaluation_id':prior_id,
        'evidence_ids':['prior-E001'],'findings':[]},'Evidencia anterior')
    assert store.evidence_reference(cid,prior_id,'prior-E001',prior['result_id'])=='E001'

    finding={'statement':'Se solicita una memoria técnica.','kind':'requirement','obligation':'mandatory',
        'evidence_ids':['E001']}
    investigator=ActionSequenceProvider([
        {'action':'search_evidence','arguments':{'query':'requisitos memoria'}},
        {'action':'update_memory','arguments':{'changes':{'findings':[finding]}}},
        {'action':'finish_evaluation','arguments':{'status':'completed',
            'conclusion':'Se solicita una memoria técnica según F001.'}},
    ])
    first=run_turn(knowledge=knowledge,conversation_id=cid,message='Investiga los requisitos de FARM2FORK',
        provider=ChatProvider([
            {'action':'search_calls','arguments':{'query':'energía','top_k':5,'filters':{'source':'bdns'}}},
            {'action':'investigate_call','arguments':{'call_ref':'C001','objective':'Investigar requisitos de la memoria técnica'}},
            {'action':'respond','arguments':{'answer':'Se requiere memoria técnica según E002.',
                'references':['C001','E002'],'pending_questions':[],'recommended_refs':[]}},
        ]),model='synthetic-chat',investigator_provider=investigator,
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
    assert first['status']=='completed',first
    assert any(item.get('conversation_ref')=='E002' for item in first['references'])
    evidence_ref=store.reference(cid,'E002')
    assert evidence_ref['evidence_id']=='E001'
    assert evidence_ref['call_ref']=='C001'
    assert store.reference(cid,'C001')['result_ids'][-1] in evidence_ref['result_ids']
    with pipe.sessions() as session:
        new_action=session.scalar(select(ActionExecution).where(ActionExecution.conversation_id==cid,
            ActionExecution.name=='investigate_call').order_by(ActionExecution.created_at))
        new_findings=new_action.output['findings']
        assert new_findings[0]['evidence_ids']==['E002']
        assert new_findings[0]['references'][0]['evidence_ref']=='E002'
        assert 'source_metadata' not in json.dumps(new_findings)

    reused_provider=ActionSequenceProvider([])
    second=run_turn(knowledge=knowledge,conversation_id=cid,message='Amplía la investigación anterior',
        provider=ChatProvider([
            {'action':'investigate_call','arguments':{'call_ref':'C001','objective':'Investigar requisitos de la memoria técnica'}},
            {'action':'respond','arguments':{'answer':'La evidencia E002 sustenta el requisito.',
                'references':['C001','E002'],'pending_questions':[],'recommended_refs':[]}},
        ]),model='synthetic-chat',investigator_provider=reused_provider,
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=2)
    assert second['status']=='completed',second
    assert reused_provider.calls==0
    with pipe.sessions() as session:
        actions=list(session.scalars(select(ActionExecution).where(ActionExecution.conversation_id==cid,
            ActionExecution.name=='investigate_call').order_by(ActionExecution.created_at)))
        assert actions[-1].output['reused'] is True
    assert len(evidence_ref['result_ids'])==1
    assert len(store.reference(cid,'E002')['result_ids'])==2
    engine.dispose()


def test_contextual_actions_keep_call_identity_in_selected_conversation(tmp_path):
    from public_grants.ui.chat import _contextual_prompt
    pipe,engine=build(tmp_path)
    store=ConversationStore(pipe.sessions);state=store.create();cid=state['conversation_id']
    store.select_call(cid,'bdns','B-1','Ayuda energía')
    store.select_call(cid,'bdns','B-1','Ayuda energía')
    saved=store.load(cid)
    assert saved['selected_calls']==[{'source':'bdns','call_id':'B-1','title':'Ayuda energía'}]
    assert 'bdns/B-1' in _contextual_prompt('bdns','B-1','Investiga documentalmente')
    engine.dispose()


def test_two_turn_discovery_then_investigation_compacts_large_official_metadata(tmp_path):
    from public_grants.persistence.models import Grant
    class RecordingChatProvider(ChatProvider):
        def __init__(self,actions):
            super().__init__(actions);self.requests=[]
        def generate(self,request):
            self.requests.append(request)
            return super().generate(request)

    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    with pipe.sessions.begin() as session:
        grant=session.scalar(select(Grant).where(Grant.source_id=='bdns',Grant.official_id=='B-1'))
        grant.source_metadata={**grant.source_metadata,'api_response':{'debug_payload':'technical-marker '+('x '*18000)},
            'variants':[{'language':'es','description':'spanish-variant '+('detalle '*5000)},
                {'language':'en','description':'english-variant '+('detail '*5000)}]}
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    first=run_turn(knowledge=knowledge,conversation_id=None,message='Busca convocatorias de energía',
        provider=RecordingChatProvider(None),model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
    assert first['status']=='completed',first
    assert first['references'][0]['conversation_ref']=='C001'
    chat=RecordingChatProvider([
        {'action':'get_call','arguments':{'call_ref':'C001'}},
        {'action':'investigate_call','arguments':{'call_ref':'C001','objective':'Investiga requisitos documentales'}},
        {'action':'respond','arguments':{'answer':'La investigación documental está disponible en C001.','references':['C001'],
            'pending_questions':[],'recommended_refs':[]}},
    ])
    second=run_turn(knowledge=knowledge,conversation_id=first['conversation_id'],message='Investiga C001',
        provider=chat,model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=4)
    assert second['status']=='completed',second
    request_context=json.loads(chat.requests[1].messages[1]['content'])
    compact=request_context['recent_tool_result']
    assert compact['kind']=='call' and compact['call_ref']=='C001'
    assert compact['official']['identifier']=='B-1'
    encoded=json.dumps(request_context,ensure_ascii=False)
    assert 'technical-marker' not in encoded and 'spanish-variant' not in encoded and 'english-variant' not in encoded
    assert request_context['context_budget']['estimated_context_tokens']<request_context['context_budget']['window_tokens']
    with pipe.sessions() as session:
        persisted=session.scalar(select(ConversationResult).where(ConversationResult.conversation_id==first['conversation_id'],
            ConversationResult.kind=='call'))
        assert persisted.artifact['official']['source_metadata']['api_response']['debug_payload'].startswith('technical-marker')
    engine.dispose()


def test_chat_orchestrator_receives_terminal_partial_investigation_status(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    grant=knowledge.get_grant('bdns','B-1')
    rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    assert rows
    knowledge.search_chunks=lambda query,**filters: rows
    chat=ChatProvider([
        {'action':'search_calls','arguments':{'query':'energía','top_k':5,'filters':{'source':'bdns'}}},
        {'action':'investigate_call','arguments':{'call_ref':'C001','objective':'Investiga requisitos documentales'}},
        {'action':'respond','arguments':{'answer':'La investigación quedó parcial; consulta C001 para los hallazgos sustentados.',
            'references':['C001'],'pending_questions':[],'recommended_refs':[]}},
    ])
    investigator=ActionSequenceProvider([
        {'action':'search_evidence','arguments':{'query':'requisitos memoria'}},
        {'action':'search_evidence','arguments':{'query':'memoria requisitos ampliados'}},
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Se solicita una memoria técnica.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}]}}},
        {'action':'read_evidence','arguments':{'evidence_ids':['E001']}},
        {'action':'read_evidence','arguments':{'evidence_ids':['E001']}},
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Se solicita una memoria técnica.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}]}}},
        {'action':'finish_evaluation','arguments':{'status':'partial',
            'conclusion':'Se solicita una memoria técnica según F001.'}},
    ])
    result=run_turn(knowledge=knowledge,conversation_id=None,message='Investiga los requisitos de una convocatoria',
        provider=chat,model='synthetic-chat',investigator_provider=investigator,
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
    assert result['status']=='completed',result
    with pipe.sessions() as session:
        investigation=session.scalar(select(ConversationResult).where(
            ConversationResult.conversation_id==result['conversation_id'],ConversationResult.kind=='investigation'))
        assert investigation.artifact['status']=='partial'
        action=session.scalar(select(ActionExecution).where(ActionExecution.conversation_id==result['conversation_id'],
            ActionExecution.name=='investigate_call'))
        assert action.output['status']=='partial'
        assert 'No reinicies' in action.output['instruction']
    engine.dispose()


def _profile_update_actions(field='country',value='España',certainty='explicit'):
    return [
        {'action':'read_profile','arguments':{}},
        {'action':'update_profile','arguments':{'changes':[{'field':field,'value':value,'certainty':certainty,
            'source_message_id':'id-inventado-por-el-modelo'}]}},
        {'action':'read_profile','arguments':{}},
        {'action':'search_calls','arguments':{'query':'ayudas para empresas','top_k':5,'filters':{}}},
        {'action':'respond','arguments':{'answer':'He actualizado el perfil y realizado la búsqueda.','references':[],
            'pending_questions':[],'recommended_refs':[]}},
    ]


def _assert_profile_provenance(store,cid,turn_id,field,expected_certainty):
    from public_grants.persistence.models import ActionExecution
    state=store.load(cid)
    turn=next(item for item in state['turns'] if item['turn_id']==turn_id)
    user=next(item for item in state['messages'] if item['message_id']==turn['user_message_id'] and item['role']=='user')
    fact=state['profile']['facts'][field]
    assert fact['source_message_id']==user['message_id']
    assert user['message_id'] in fact['source_message_ids']
    assert fact['certainty']==expected_certainty
    with store.sessions() as session:
        actions=list(session.scalars(select(ActionExecution).where(ActionExecution.conversation_id==cid,
            ActionExecution.turn_id==turn_id).order_by(ActionExecution.created_at)))
    names=[item.name for item in actions]
    assert names.index('update_profile')<names.index('search_calls')
    reads=[item for item in actions if item.name=='read_profile']
    assert [item.status for item in reads]==['completed','completed']
    update=next(item for item in actions if item.name=='update_profile')
    assert 'source_message_id' not in update.input.get('changes',[{}])[0]
    return user['message_id']


def test_profile_update_uses_active_message_for_new_and_continued_turns(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    providers={'model':'synthetic-chat','investigator_provider':ScriptedProvider(),
        'verifier_provider':StructuredProvider({}),'compliance_provider':StructuredProvider({})}
    first_actions=_profile_update_actions()
    first_actions[1]['arguments']['changes'].extend([
        {'field':'activity','value':'renovable','certainty':'inferred'},
        {'field':'scenario','value':'microempresa','certainty':'hypothetical'},
        {'field':'employee_count','value':None,'certainty':'unknown'},
    ])
    first=run_turn(knowledge=knowledge,conversation_id=None,message='Somos una pyme española; busca ayudas.',
        provider=ChatProvider(first_actions),max_iterations=6,**providers)
    assert first['status']=='completed',first
    store=ConversationStore(pipe.sessions)
    original_message_id=_assert_profile_provenance(store,first['conversation_id'],first['turn_id'],'country','explicit')
    profile=store.load(first['conversation_id'])['profile']['facts']
    assert {name:profile[name]['certainty'] for name in ('activity','scenario','employee_count')}=={
        'activity':'inferred','scenario':'hypothetical','employee_count':'unknown'}
    assert all(profile[name]['source_message_id']==original_message_id for name in
        ('activity','scenario','employee_count'))
    second=run_turn(knowledge=knowledge,conversation_id=first['conversation_id'],
        message='Nuestra actividad es energía renovable.',provider=ChatProvider(
            _profile_update_actions('activity','energía renovable','inferred')),max_iterations=6,**providers)
    assert second['status']=='completed',second
    next_message_id=_assert_profile_provenance(store,first['conversation_id'],second['turn_id'],'activity','inferred')
    assert next_message_id!=original_message_id
    engine.dispose()


def test_profile_update_retry_uses_original_user_message_and_continues(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    providers={'investigator_provider':ScriptedProvider(),'verifier_provider':StructuredProvider({}),
        'compliance_provider':StructuredProvider({})}
    failed=run_turn(knowledge=knowledge,conversation_id=None,message='Somos una pyme española; busca ayudas.',
        provider=FailedOnceProvider(),model='synthetic-chat',**providers)
    assert failed['status']=='failed'
    retried=run_turn(knowledge=knowledge,conversation_id=failed['conversation_id'],retry_turn_id=failed['turn_id'],
        provider=ChatProvider(_profile_update_actions()),model='synthetic-chat',max_iterations=6,**providers)
    assert retried['status']=='completed',retried
    store=ConversationStore(pipe.sessions)
    user_message_id=_assert_profile_provenance(store,failed['conversation_id'],retried['turn_id'],'country','explicit')
    state=store.load(failed['conversation_id'])
    assert sum(item['role']=='user' and item['message_id']==user_message_id for item in state['messages'])==1
    assert state['turns'][-1]['retry_of_turn_id']==failed['turn_id']
    engine.dispose()


def test_exact_horizon_identifier_deduplicates_actions_and_reaches_investigation(tmp_path):
    from public_grants.persistence.models import ActionExecution,Grant
    target='HORIZON-CL6-2027-02-FARM2FORK-03'
    similar='HORIZON-CL6-2027-02-FARM2FORK-02-two-stage'
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    with pipe.sessions.begin() as session:
        grant=session.scalar(select(Grant).where(Grant.source_id=='sedia',Grant.official_id=='S-1'))
        grant.official_id=target;grant.title='FARM2FORK-03 target grant'
        session.add(Grant(id='similar-horizon-call',source_id='sedia',official_id=similar,title='FARM2FORK-02 similar grant',
            description='A deliberately similar but different call.',source_metadata={}))
    chat=ChatProvider([
        {'action':'search_calls','arguments':{'query':f'Investiga {target}','top_k':5,'filters':{}}},
        {'action':'search_calls','arguments':{'query':f'Investiga {target}','top_k':5,'filters':{}}},
        {'action':'get_call','arguments':{'call_ref':'C001'}},
        {'action':'get_call','arguments':{'source':'sedia','call_id':target}},
        {'action':'investigate_call','arguments':{'call_ref':'C001','objective':'Investiga requisitos documentales'}},
        {'action':'respond','arguments':{'answer':f'He investigado {target} y conservado sus referencias.','references':['C001'],
            'pending_questions':[],'recommended_refs':[]}},
    ])
    result=run_turn(knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage),conversation_id=None,
        message=f'Investiga documentalmente la convocatoria {target}',provider=chat,model='synthetic-chat',
        investigator_provider=ScriptedProvider(),verifier_provider=StructuredProvider({}),
        compliance_provider=StructuredProvider({}),max_iterations=8)
    assert result['status']=='completed',result
    assert target in result['answer']
    store=ConversationStore(pipe.sessions)
    search=next(item for item in store.load(result['conversation_id'])['results'] if item['kind']=='search')
    _,artifact=store.result(result['conversation_id'],search['result_id'])
    assert [item['identifier'] for item in artifact['candidates']]==[target]
    with pipe.sessions() as session:
        actions=list(session.scalars(select(ActionExecution).where(
            ActionExecution.conversation_id==result['conversation_id'],ActionExecution.turn_id==result['turn_id'])
            .order_by(ActionExecution.created_at)))
        searches=[item for item in actions if item.name=='search_calls']
        calls=[item for item in actions if item.name=='get_call']
        assert [item.status for item in searches]==['completed','repeated']
        assert [item.status for item in calls]==['completed','repeated']
        assert searches[0].input['arguments']['query']==f'Investiga {target}'
        assert calls[0].input['arguments']=={'call_ref':'C001'}
        assert calls[0].input['effective_arguments']=={'source':'sedia','call_id':target}
        assert calls[1].input['arguments']=={'source':'sedia','call_id':target}
        assert calls[1].input['effective_arguments']==calls[0].input['effective_arguments']
        assert any(item.name=='investigate_call' and item.status=='completed' for item in actions)
    engine.dispose()


def test_bdns_identifier_aliases_resolve_closed_call_with_real_catalog_tools(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    with pipe.sessions.begin() as session:
        grant=session.scalar(select(Grant).where(Grant.source_id=='bdns'))
        grant.official_id='876727';grant.title='Título oficial BDNS';grant.official_status='Cerrada'
        grant.closing_at=datetime(2020,1,1,tzinfo=timezone.utc)
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    aliases=('876727','BDNS 876727','BDNS:876727','BDNS-876727')
    for alias in aliases:
        chat=ChatProvider([
            {'action':'search_calls','arguments':{'query':f'¿Título BDNS {alias}?','top_k':1,
                'filters':{'identifier':alias}}},
            {'action':'respond','arguments':{'answer':'El título es Título oficial BDNS.','references':['C001'],
                'pending_questions':[],'recommended_refs':[]}},
        ])
        result=run_turn(knowledge=knowledge,conversation_id=None,message=f'¿Cuál es el título de {alias}?',
            provider=chat,model='synthetic-chat',investigator_provider=ScriptedProvider(),
            verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=3)
        assert result['status']=='completed',result
        assert result['references']
        actions=ConversationStore(pipe.sessions).action_logs(result['conversation_id'])
        search=next(item for item in actions if item['action']=='search_calls')
        assert search['arguments']['filters']['identifier']==alias
        assert search['effective_arguments']['filters']['identifier']=='876727'
        assert search['effective_arguments']['filters']['source']=='bdns'
        assert search['result']['candidate_count']==1
    engine.dispose()


def test_equivalent_no_progress_search_forces_grounded_final_action(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    search={'action':'search_calls','arguments':{'query':'BDNS 999999','top_k':1,
        'filters':{'identifier':'BDNS:999999'}}}
    final={'action':'respond','arguments':{'answer':'No se recuperó la convocatoria solicitada.',
        'references':[],'pending_questions':[],'recommended_refs':[]}}
    class RecordingChat(ChatProvider):
        def __init__(self,actions):
            super().__init__(actions);self.requests=[]
        def generate(self,request):
            self.requests.append(request)
            return super().generate(request)
    chat=RecordingChat([search,search,search,final])
    result=run_turn(knowledge=knowledge,conversation_id=None,message='¿Título BDNS 999999?',provider=chat,
        model='synthetic-chat',investigator_provider=ScriptedProvider(),verifier_provider=StructuredProvider({}),
        compliance_provider=StructuredProvider({}),max_iterations=7)
    assert result['status']=='completed'
    assert result['answer']=='No se recuperó la convocatoria solicitada.'
    assert result['references']==[]
    assert chat.requests[-1].json_schema['properties']['action']['enum']==['respond']
    engine.dispose()


def test_search_recovers_after_incorrect_identifier_and_keeps_citation(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    chat=ChatProvider([
        {'action':'search_calls','arguments':{'query':'BDNS 999999','top_k':1,
            'filters':{'identifier':'BDNS 999999'}}},
        {'action':'search_calls','arguments':{'query':'BDNS B-1','top_k':1,
            'filters':{'identifier':'B-1','source':'bdns'}}},
        {'action':'respond','arguments':{'answer':'He encontrado la convocatoria BDNS B-1.',
            'references':['C001'],'pending_questions':[],'recommended_refs':[]}},
    ])
    result=run_turn(knowledge=knowledge,conversation_id=None,message='Busca la convocatoria BDNS B-1',
        provider=chat,model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({}),compliance_provider=StructuredProvider({}),max_iterations=5)
    assert result['status']=='completed' and result['references']
    actions=ConversationStore(pipe.sessions).action_logs(result['conversation_id'])
    searches=[item for item in actions if item['action']=='search_calls']
    assert [item['result']['candidate_count'] for item in searches]==[0,1]
    engine.dispose()


def test_investigation_export_keeps_citation_and_document_provenance(tmp_path):
    import csv
    from io import StringIO

    from public_grants.investigation.store import InvestigationStore

    pipeline, engine = build(tmp_path)
    try:
        pipeline.acquire()
        pipeline.sync()
        application = ApplicationService(
            pipeline.config, pipeline.manifest, pipeline.sessions, pipeline=pipeline,
        )
        provider = ActionSequenceProvider([
            {
                "action": "investigate_call",
                "arguments": {
                    "source": "bdns", "call_id": "B-1", "objective": "Investigar la memoria técnica",
                },
            },
            {
                "action": "respond",
                "arguments": {
                    "answer": "La convocatoria exige una memoria técnica.",
                    "references": ["E001"],
                    "pending_questions": [],
                },
            },
        ])
        result = run_turn(
            knowledge=application.knowledge, conversation_id=None, message="¿Qué memoria se exige?",
            provider=provider, max_iterations=3, **_providers(),
        )
        assert result["status"] == "completed", result
        citation, = result["references"]
        assert citation["conversation_ref"] == "E001"

        with zipfile.ZipFile(BytesIO(application.export_conversation(result["conversation_id"]))) as archive:
            exported = [json.loads(line) for line in archive.read("evidence.jsonl").splitlines()]
            snapshot = json.loads(archive.read("corpus_snapshot.json"))["investigations"]
            requirements = list(csv.DictReader(StringIO(archive.read("requirements.csv").decode("utf-8-sig"))))
        persisted = InvestigationStore(application.sessions, application.knowledge).evidences(
            citation["evaluation_id"]
        )
        cited, = [row for row in persisted if row["evidence_id"] in citation["evidence_ids"]]
        evidence, = [row for row in exported if row["evidence_id"] == cited["identity_key"]]
        occurrence, = cited["occurrences"]
        requirement, = requirements
        assert requirement["requirement_id"] == "F001"
        assert json.loads(requirement["evidence_ids"]) == ["E001"]
        assert evidence["investigation_id"] == requirement["investigation_id"]
        assert evidence["chunk_id"] == cited["chunk_ids"][0]
        assert evidence["capture_id"] == occurrence["capture_id"]
        assert evidence["reference_id"] == occurrence["reference_id"]
        assert evidence["representation_id"] == cited["representation_id"]
        assert evidence["original_sha256"]
        assert evidence["chunk_text"] == cited["text"]
        assert snapshot[evidence["investigation_id"]]["fingerprint"]
    finally:
        engine.dispose()
