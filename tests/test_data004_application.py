"""Validación sintética DATA-004: interfaz, reanudación, lectura y exportación."""
import json, zipfile
from io import BytesIO

import yaml
from sqlalchemy import func,select
from streamlit.testing.v1 import AppTest

from test_data002_pipeline import build
from test_data003_operational import ChatProvider,ScriptedProvider,StructuredProvider
from public_grants.agent002.operational import investigation_fingerprint
from public_grants.agent004.operational import run_turn
from public_grants.llm import GenerationResult
from public_grants.persistence.application import ApplicationService
from public_grants.persistence.knowledge import KnowledgeService
from public_grants.persistence.models import (Conversation,ConversationResult,Message,Turn,SearchRun)


class FailedOnceProvider:
    model_identity={'model':'synthetic-chat'}
    def generate(self,request):
        return GenerationResult(response='',provider='fixture',requested_model=request.model,
            effective_model={'name':'synthetic-chat'},error={'type':'fixture','message':'interrupción simulada'},total_ms=1)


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
    knowledge=KnowledgeService(pipeline=pipe)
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
    from public_grants.streamlit_app import _service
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
    app_path=__import__('pathlib').Path(__file__).parents[1]/'src/public_grants/streamlit_app.py'
    app=AppTest.from_file(str(app_path)).run()
    assert not app.exception
    assert app.title[0].value=='Public Grants'
    for page in ('Convocatorias','Gestión del corpus','Actividad y evaluación','Configuración'):
        app.sidebar.radio[0].set_value(page).run()
        assert not app.exception, (page,app.exception)
    assert (tmp_path/'data/public_grants.sqlite3').is_file()
    assert len(list((tmp_path/'data').rglob('*.sqlite3')))==1
    _service.clear()
