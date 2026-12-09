"""Pruebas sintéticas de interfaces operativas DATA-003; no cargan modelos."""
import json

from sqlalchemy import func, select

from test_corpus_pipeline import build
from public_grants.investigation.service import InvestigationStore, _same_objective, investigate
from public_grants.eligibility.service import EligibilityService
from public_grants.assistant.service import run_turn
from public_grants.llm import GenerationResult
from public_grants.knowledge import KnowledgeService
from public_grants.llm.runtime import ModelRuntime
from public_grants.persistence.models import (ActionExecution, Conversation, EligibilityEvaluation, Evidence, Finding,
    Investigation, ModelInference, Turn, Verification)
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


class ActionSequenceProvider:
    model_identity={'model':'synthetic-agent'}
    def __init__(self,actions):self.actions=iter(actions);self.calls=0;self.requests=[]
    def generate(self,request):
        self.calls+=1;self.requests.append(request)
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
    runtime=ModelRuntime(pipe.config,pipe.sessions,ollama_factory=lambda:fake)
    output=runtime.generate('investigation',GenerationRequest(model='synthetic',messages=[{'role':'user','content':'fixture'}],max_tokens=10))
    assert output.response=='{"ok": true}'
    with pipe.sessions() as session:
        rows=list(session.scalars(select(ModelInference)))
        assert len(rows)==1 and rows[0].configuration_id
        assert rows[0].requested_model=='synthetic'
    engine.dispose()


def test_equivalent_investigation_objectives_are_reused_but_distinct_questions_are_not():
    assert _same_objective('Investigar los requisitos documentales de los beneficiarios',
        'Investiga requisitos de documentación para beneficiarios')
    assert not _same_objective('Requisitos documentales para beneficiarios',
        'Excepciones y límites de presupuesto')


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


def test_investigation_reuses_controller_and_persists_research(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(pipeline=pipe)
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Inventariar requisitos',
        provider=ScriptedProvider(),model='synthetic-agent',scope='eligibility',max_iterations=4)
    assert result['status']=='completed',result
    assert result['findings'][0]['references'][0]['evidence_id']=='E001'
    assessed=EligibilityService(knowledge,verifier_provider=StructuredProvider({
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
        assert session.scalar(select(func.count()).select_from(ActionExecution).where(ActionExecution.name.like('investigation:%')))>=3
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


def _search_action(query):
    return {'action':'search_evidence','arguments':{'query':query,'top_k':5}}


def test_investigator_stops_overlapping_search_loops_and_retries_partial_outside_turn(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(pipeline=pipe)
    grant=knowledge.get_grant('bdns','B-1')
    rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    assert rows
    # El segundo término de búsqueda conserva el mismo conjunto de evidencias.
    knowledge.search_chunks=lambda query,**filters: rows
    provider=ActionSequenceProvider([
        _search_action('requisitos memoria'),_search_action('memoria requisitos actualizados'),
        {'action':'read_evidence','arguments':{'evidence_ids':['E001']}},
        {'action':'read_evidence','arguments':{'evidence_ids':['E001']}},
        *[_search_action(f'requisitos documentación {index}') for index in range(8)]])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',
        objective='Investigar requisitos de la memoria técnica',provider=provider,
        model='synthetic-agent',max_iterations=12)
    assert result['status']=='partial'
    assert provider.calls==4
    actions=InvestigationStore(knowledge.sessions,knowledge).actions(result['evaluation_id'])
    assert actions[0]['result']['evidence_ids']==actions[1]['result']['evidence_ids']
    assert actions[1]['status']=='repeated'
    assert actions[2]['status']=='deferred' and actions[3]['status']=='deferred'
    assert 'ciclo' in provider.requests[0].messages[0]['content'].casefold()
    progress=json.loads(provider.requests[2].messages[1]['content'])['research_progress']
    assert progress['consolidation_required'] and 'E001' in progress['available_evidence_ids']
    assert progress['recent_searches'][-1]['overlap_ratio']==1.0
    retried=investigate(knowledge=knowledge,source='bdns',identifier='B-1',
        objective='investigar requisitos memoria técnica',provider=provider,
        model='synthetic-agent',max_iterations=12)
    assert retried['status']=='partial' and retried.get('reused') is not True
    assert provider.calls==5
    engine.dispose()


def test_investigator_allows_search_consolidation_cycles_before_finishing(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(pipeline=pipe)
    grant=knowledge.get_grant('bdns','B-1');rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    knowledge.search_chunks=lambda query,**filters: rows
    finding={'statement':'Se solicita una memoria técnica.','kind':'requirement','obligation':'mandatory',
        'evidence_ids':['E001']}
    provider=ActionSequenceProvider([
        _search_action('requisitos memoria'),{'action':'update_memory','arguments':{'changes':{'findings':[finding]} }},
        _search_action('presupuesto y memoria'),{'action':'update_memory','arguments':{'changes':{'findings':[finding]} }},
        _search_action('documentación técnica'),{'action':'update_memory','arguments':{'changes':{'findings':[finding]} }},
        {'action':'finish_evaluation','arguments':{'status':'partial','conclusion':'Se solicita memoria técnica según F001.'}},
    ])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=provider,model='synthetic-agent',max_iterations=12)
    assert result['status']=='partial'
    actions=InvestigationStore(knowledge.sessions,knowledge).actions(result['evaluation_id'])
    assert [row['action'] for row in actions] == [
        'search_evidence','update_memory','search_evidence','update_memory','search_evidence','update_memory','finish_evaluation']
    assert provider.calls==7
    contexts=[json.loads(request.messages[1]['content']) for request in provider.requests]
    assert not contexts[2]['research_progress']['finish_required_after_memory_update']
    assert not contexts[4]['research_progress']['finish_required_after_memory_update']
    engine.dispose()


def test_failed_investigation_can_resume_from_a_later_conversation(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(pipeline=pipe)
    with knowledge.sessions.begin() as s:
        first_conversation=Conversation(id='conversation-before-retry',state={})
        second_conversation=Conversation(id='conversation-after-retry',state={})
        s.add_all([first_conversation,second_conversation]);s.flush()
        s.add_all([Turn(id='turn-before-retry',conversation_id=first_conversation.id,sequence=1,status='running'),
            Turn(id='turn-after-retry',conversation_id=second_conversation.id,sequence=1,status='running')])
    failed=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=ActionSequenceProvider([{'action':'unknown','arguments':{}} for _ in range(3)]),
        model='synthetic-agent',max_iterations=5,conversation_id='conversation-before-retry',turn_id='turn-before-retry')
    assert failed['status']=='failed'
    same_turn_provider=ActionSequenceProvider([])
    same_turn=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=same_turn_provider,model='synthetic-agent',max_iterations=5,
        conversation_id='conversation-before-retry',turn_id='turn-before-retry')
    assert same_turn.get('reused') is True and same_turn_provider.calls==0
    finding={'statement':'Se solicita una memoria técnica.','kind':'requirement','obligation':'mandatory',
        'evidence_ids':['E001']}
    provider=ActionSequenceProvider([_search_action('requisitos memoria'),
        {'action':'update_memory','arguments':{'changes':{'findings':[finding]}}},
        {'action':'finish_evaluation','arguments':{'status':'partial','conclusion':'Se solicita memoria técnica según F001.'}}])
    retried=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=provider,model='synthetic-agent',max_iterations=5,
        conversation_id='conversation-after-retry',turn_id='turn-after-retry')
    assert retried['status']=='partial' and retried.get('reused') is not True
    assert provider.calls==3
    assert retried['evaluation_id']==failed['evaluation_id']
    engine.dispose()


def test_investigator_records_supported_partial_findings_and_rejects_unsupported_conclusion(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(pipeline=pipe)
    grant=knowledge.get_grant('bdns','B-1');rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    knowledge.search_chunks=lambda query,**filters: rows
    provider=ActionSequenceProvider([
        _search_action('requisitos memoria'),
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Se solicita una memoria técnica.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}],
            'pending_questions':['¿Qué formato debe tener?'],'coverage_status':'insufficient'}}},
        {'action':'finish_evaluation','arguments':{'status':'partial',
            'conclusion':'La documentación solicita una memoria técnica según F001.'}}])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=provider,model='synthetic-agent',max_iterations=5)
    assert result['status']=='partial'
    assert result['findings'][0]['references'][0]['evidence_id']=='E001'
    assert result['pending_questions']==['¿Qué formato debe tener?']
    assert 'F001' in result['conclusion']

    unsupported=ActionSequenceProvider([
        _search_action('requisitos memoria'),
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Se solicita una memoria técnica.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}],
            'coverage_status':'sufficient'}}},
        {'action':'finish_evaluation','arguments':{'conclusion':'La convocatoria prohíbe entidades extranjeras.'}}])
    rejected=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='¿Se prohíben entidades extranjeras?',
        provider=unsupported,model='synthetic-agent',max_iterations=5)
    assert rejected['status']=='partial'
    assert 'prohíbe entidades extranjeras' not in rejected['conclusion']
    assert rejected['findings']
    engine.dispose()


def test_investigator_iteration_exhaustion_finishes_partial_not_complete(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(pipeline=pipe)
    provider=ActionSequenceProvider([{'action':'read_memory','arguments':{}} for _ in range(12)])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Resolver condiciones',
        provider=provider,model='synthetic-agent',max_iterations=12)
    assert provider.calls==12 and result['metrics']['iterations']==12
    assert result['status']=='partial' and not result['findings']
    assert 'sustentada' in result['conclusion']
    engine.dispose()
