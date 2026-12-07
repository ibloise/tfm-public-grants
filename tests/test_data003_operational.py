"""Pruebas sintéticas de interfaces operativas DATA-003; no cargan modelos."""
import json

from sqlalchemy import func, select

from test_data002_pipeline import build
from public_grants.agent002.operational import investigate
from public_grants.agent003.operational import OperationalEligibilityService
from public_grants.agent004.operational import run_turn
from public_grants.llm import GenerationResult
from public_grants.persistence.knowledge import KnowledgeService
from public_grants.persistence.model_runtime import OperationalModelService
from public_grants.persistence.models import (ActionExecution, EligibilityEvaluation, Evidence, Finding,
    Investigation, ModelInference, Verification)
from public_grants.llm import GenerationRequest


class ScriptedProvider:
    model_identity={'model':'synthetic-agent'}
    def __init__(self):self.actions=iter([
        {'action':'search_evidence','arguments':{'query':'memoria técnica requisitos'}},
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Presentar memoria técnica y presupuesto.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}],'coverage_status':'sufficient'}}},
        {'action':'finish_evaluation','arguments':{'conclusion':'El requisito F001 está documentado.'}},
    ])
    def generate(self,request):
        return GenerationResult(response=json.dumps(next(self.actions)),provider='fixture',requested_model=request.model,
            effective_model={'name':'synthetic-agent'},input_tokens=20,output_tokens=10,total_ms=2,finish_reason='stop')


class StructuredProvider:
    model_identity={'model':'synthetic-reviewer'}
    def __init__(self,response):self.response=response
    def generate(self,request):
        return GenerationResult(response=json.dumps(self.response),provider='fixture',requested_model=request.model,
            effective_model={'name':'synthetic-reviewer'},input_tokens=22,output_tokens=12,total_ms=3,finish_reason='stop')


def test_model_runtime_selects_configured_role_and_persists_effective_configuration(tmp_path):
    pipe,engine=build(tmp_path)
    fake=StructuredProvider({'ok':True})
    runtime=OperationalModelService(pipe.config,pipe.sessions,ollama_factory=lambda:fake)
    output=runtime.generate('investigation',GenerationRequest(model='synthetic',messages=[{'role':'user','content':'fixture'}],max_tokens=10))
    assert output.response=='{"ok": true}'
    with pipe.sessions() as session:
        rows=list(session.scalars(select(ModelInference)))
        assert len(rows)==1 and rows[0].configuration_id
        assert rows[0].requested_model=='synthetic'
    engine.dispose()


class ChatProvider:
    model_identity={'model':'synthetic-chat'}
    def __init__(self,actions=None):self.actions=iter(actions or [
        {'action':'search_calls','arguments':{'query':'ayuda energía','top_k':5,'filters':{}}},
        {'action':'select_call','arguments':{'call_ref':'C001'}},
        {'action':'respond','arguments':{'answer':'He encontrado y seleccionado la convocatoria C001.','references':['C001'],
            'pending_questions':[],'recommended_refs':[]}},
    ])
    def generate(self,request):
        return GenerationResult(response=json.dumps(next(self.actions)),provider='fixture',requested_model=request.model,
            effective_model={'name':'synthetic-chat'},input_tokens=30,output_tokens=14,total_ms=2,finish_reason='stop')


def test_agent002_reuses_controller_and_persists_research_in_sqlite(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(pipeline=pipe)
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Inventariar requisitos',
        provider=ScriptedProvider(),model='synthetic-agent',scope='eligibility',max_iterations=4)
    assert result['status']=='completed',result
    assert result['findings'][0]['references'][0]['evidence_id']=='E001'
    assessed=OperationalEligibilityService(knowledge,verifier_provider=StructuredProvider({
        'grounding':'supported','interpretation':'supported','applicability':'supported','explanation':'Texto oficial.'}),
        compliance_provider=StructuredProvider({'status':'unknown','applicability':'applicable','condition_status':'unresolved',
            'justification':'Faltan datos del perfil.','profile_facts_used':[],'additional_information_needed':['Presupuesto'],
            'condition_unresolved':True,'unresolved_alternatives':False,'exceptions_unresolved':False})).assess(
        result['evaluation_id'],{'version':1,'facts':{'tipo':{'value':'pyme','certainty':'explicit'},
            'inferencia':{'value':'x','certainty':'inferred'}}})
    assert assessed['status']=='completed'
    assert assessed['profile']['facts']=={'tipo':{'value':'pyme','certainty':'explicit'}}
    assert assessed['requirements'][0]['verification']['policy_accepted'] is True
    # Una segunda solicitud con el mismo inventario, perfil y configuración reutiliza el resultado.
    # Se asocia al mismo diálogo para verificar la identidad del perfil persistido.
    chat_provider=ChatProvider()
    turn=run_turn(knowledge=knowledge,conversation_id=None,message='Busca y selecciona ayudas de energía',provider=chat_provider,
        model='synthetic-chat',investigator_provider=ScriptedProvider(),verifier_provider=StructuredProvider({}),
        compliance_provider=StructuredProvider({}),max_iterations=3)
    assert turn['status']=='completed',turn
    assert turn['references'][0]['conversation_ref']=='C001'
    next_turn=run_turn(knowledge=knowledge,conversation_id=turn['conversation_id'],message='Evalúa mi elegibilidad',
        provider=ChatProvider([{'action':'assess_call','arguments':{'call_ref':'C001'}},
            {'action':'respond','arguments':{'answer':'La evaluación requiere más información; consulta la convocatoria C001.',
                'references':['C001'],'pending_questions':[],'recommended_refs':[]}}]),
        model='synthetic-chat',investigator_provider=ScriptedProvider(),
        verifier_provider=StructuredProvider({'grounding':'supported','interpretation':'supported','applicability':'supported','explanation':'Fuente oficial.'}),
        compliance_provider=StructuredProvider({'status':'unknown','applicability':'unknown','condition_status':'unresolved',
            'justification':'No hay hechos explícitos suficientes.','profile_facts_used':[],'additional_information_needed':['Datos de entidad'],
            'condition_unresolved':True,'unresolved_alternatives':True,'exceptions_unresolved':True}),max_iterations=3)
    assert next_turn['status']=='completed',next_turn
    assert next_turn['result_ids']
    with pipe.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Investigation))==2
        assert session.scalar(select(func.count()).select_from(Evidence))>=2
        assert session.scalar(select(func.count()).select_from(Finding))==2
        assert session.scalar(select(func.count()).select_from(ActionExecution).where(ActionExecution.name.like('agent002:%')))>=3
        assert session.scalar(select(func.count()).select_from(ModelInference))>=3
        assert session.scalar(select(func.count()).select_from(Verification))==2
        assert session.scalar(select(func.count()).select_from(EligibilityEvaluation))==2
        from public_grants.persistence.models import Conversation, Message, ConversationGrant
        assert session.scalar(select(func.count()).select_from(Conversation))==2
        assert session.scalar(select(func.count()).select_from(Message))>=4
        assert session.scalar(select(func.count()).select_from(ConversationGrant))>=1
        from public_grants.persistence.models import ConversationResult
        assert session.scalar(select(func.count()).select_from(ConversationResult))>=2
    engine.dispose()
