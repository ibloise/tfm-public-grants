"""Pruebas sintéticas de interfaces operativas DATA-003; no cargan modelos."""
import json

from sqlalchemy import func, select

from corpus_fixture import build
from public_grants.investigation.service import InvestigationStore, _same_objective, investigate
from public_grants.investigation.contracts import ACTION_NAMES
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
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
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


def test_investigator_restricts_repeated_reads_and_identical_memory_updates(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    grant=knowledge.get_grant('bdns','B-1')
    rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    assert rows
    # El segundo término de búsqueda conserva el mismo conjunto de evidencias.
    knowledge.search_chunks=lambda query,**filters: rows
    finding={'statement':'Se solicita una memoria técnica.','kind':'requirement','obligation':'mandatory',
        'evidence_ids':['E001']}
    provider=ActionSequenceProvider([
        _search_action('requisitos memoria'),_search_action('memoria requisitos actualizados'),
        {'action':'update_memory','arguments':{'changes':{'findings':[finding]}}},
        {'action':'read_evidence','arguments':{'evidence_ids':['E001']}},
        {'action':'read_evidence','arguments':{'evidence_ids':['E001']}},
        {'action':'update_memory','arguments':{'changes':{'findings':[finding]}}},
        {'action':'finish_evaluation','arguments':{'status':'partial','conclusion':'Se solicita memoria técnica según F001.'}},
    ])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',
        objective='Investigar requisitos de la memoria técnica',provider=provider,
        model='synthetic-agent',max_iterations=12)
    assert result['status']=='partial'
    actions=InvestigationStore(knowledge.sessions,knowledge).actions(result['evaluation_id'])
    assert actions[0]['result']['evidence_ids']==actions[1]['result']['evidence_ids']
    assert actions[1]['status']=='repeated'
    assert actions[4]['status']=='repeated'
    assert actions[5]['status']=='repeated'
    assert actions[5]['result']['material_change'] is False
    schemas=[request.json_schema['properties']['action']['enum'] for request in provider.requests]
    assert schemas[2]==list(ACTION_NAMES)
    assert schemas[5]==list(ACTION_NAMES)
    assert schemas[6]==list(ACTION_NAMES)
    assert result['termination_reason']=='finish_evaluation'
    engine.dispose()


def test_investigator_completes_multiple_productive_research_cycles(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    grant=knowledge.get_grant('bdns','B-1');rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    knowledge.search_chunks=lambda query,**filters: rows
    findings=[{'statement':'Se solicita una memoria técnica.','kind':'requirement','obligation':'mandatory',
        'evidence_ids':['E001']},{'statement':'Debe presentarse un presupuesto detallado.','kind':'requirement',
        'obligation':'mandatory','evidence_ids':['E002']},{'statement':'La solicitud incluye documentación técnica.','kind':'requirement',
        'obligation':'mandatory','evidence_ids':['E001','E002']}]
    provider=ActionSequenceProvider([
        _search_action('requisitos memoria'),{'action':'update_memory','arguments':{'changes':{'findings':[findings[0]]}}},
        _search_action('presupuesto y memoria'),{'action':'update_memory','arguments':{'changes':{'findings':[findings[1]]}}},
        _search_action('documentación técnica'),{'action':'update_memory','arguments':{'changes':{'findings':[findings[2]]}}},
        {'action':'finish_evaluation','arguments':{'status':'completed','conclusion':
            'La memoria técnica se solicita según F001. El presupuesto debe detallarse según F002. La solicitud requiere documentación técnica según F003.'}},
    ])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=provider,model='synthetic-agent',max_iterations=12)
    assert result['status']=='completed'
    actions=InvestigationStore(knowledge.sessions,knowledge).actions(result['evaluation_id'])
    assert [row['action'] for row in actions] == [
        'search_evidence','update_memory','search_evidence','update_memory','search_evidence','update_memory','finish_evaluation']
    assert provider.calls==7
    contexts=[json.loads(request.messages[1]['content']) for request in provider.requests]
    assert not contexts[2]['research_progress']['finish_required_after_memory_update']
    assert not contexts[4]['research_progress']['finish_required_after_memory_update']
    engine.dispose()


def test_investigation_iteration_budget_is_shared_by_the_conversational_turn(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    with knowledge.sessions.begin() as s:
        conversation=Conversation(id='budget-conversation',state={});s.add(conversation);s.flush()
        s.add_all([Turn(id='budget-turn',conversation_id=conversation.id,sequence=1,status='running',
                logical_turn_id='budget-logical-turn'),
            Turn(id='budget-retry-turn',conversation_id=conversation.id,sequence=2,status='running',
                retry_of_turn_id='budget-turn',logical_turn_id='budget-logical-turn')])
    grant=knowledge.get_grant('bdns','B-1');rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    knowledge.search_chunks=lambda query,**filters: rows
    findings=[{'statement':statement,'kind':'requirement','obligation':'mandatory','evidence_ids':evidence_ids}
        for statement,evidence_ids in [('Se solicita memoria técnica.',['E001']),
            ('Se requiere presupuesto detallado.',['E002']),('Se exige documentación técnica.',['E001','E002'])]]
    first_provider=ActionSequenceProvider([
        _search_action('memoria técnica'),{'action':'update_memory','arguments':{'changes':{'findings':[findings[0]]}}},
        _search_action('presupuesto'),{'action':'update_memory','arguments':{'changes':{'findings':[findings[1]]}}},
        _search_action('documentación'),{'action':'update_memory','arguments':{'changes':{'findings':[findings[2]]}}},
        {'action':'finish_evaluation','arguments':{'status':'completed','conclusion':
            'La memoria se solicita según F001. El presupuesto se requiere según F002. La documentación se exige según F003.'}},
    ])
    first=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Auditar requisitos de participación',
        provider=first_provider,model='synthetic-agent',max_iterations=12,
        conversation_id='budget-conversation',turn_id='budget-turn')
    assert first['status']=='completed' and first_provider.calls==7

    second_provider=ActionSequenceProvider([_search_action('costes energéticos'),
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Se justifican los costes energéticos.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}]}}},
        *[{'action':'read_evidence','arguments':{'evidence_ids':['E001']}} for _ in range(3)]])
    second=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Revisar costes energéticos',
        provider=second_provider,model='synthetic-agent',max_iterations=12,
        conversation_id='budget-conversation',turn_id='budget-retry-turn')
    assert second_provider.calls==5
    assert second['metrics']['iterations']==5
    assert second_provider.requests[2].json_schema['properties']['action']['enum']==list(ACTION_NAMES)
    assert second_provider.requests[-1].json_schema['properties']['action']['enum']==['finish_evaluation']

    exhausted_provider=ActionSequenceProvider([])
    exhausted=investigate(knowledge=knowledge,source='bdns',identifier='B-1',
        objective='Investigar alternativas de transición energética',provider=exhausted_provider,
        model='synthetic-agent',max_iterations=12,conversation_id='budget-conversation',turn_id='budget-retry-turn')
    assert exhausted_provider.calls==0
    assert exhausted['termination_reason']=='turn_iteration_budget_exhausted'
    engine.dispose()


def test_interrupted_investigation_can_resume_from_a_later_conversation(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    with knowledge.sessions.begin() as s:
        first_conversation=Conversation(id='conversation-before-retry',state={})
        second_conversation=Conversation(id='conversation-after-retry',state={})
        s.add_all([first_conversation,second_conversation]);s.flush()
        s.add_all([Turn(id='turn-before-retry',conversation_id=first_conversation.id,sequence=1,status='running'),
            Turn(id='turn-after-retry',conversation_id=second_conversation.id,sequence=1,status='running')])
    failed=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=ActionSequenceProvider([{'action':'unknown','arguments':{}} for _ in range(3)]),
        model='synthetic-agent',max_iterations=5,conversation_id='conversation-before-retry',turn_id='turn-before-retry')
    assert failed['status']=='interrupted'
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


def test_investigator_preserves_unverified_conclusion_and_marks_grounding_issue(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    grant=knowledge.get_grant('bdns','B-1');rows=knowledge.search_chunks('requisitos memoria',grant_id=grant['id'],limit=3)
    knowledge.search_chunks=lambda query,**filters: rows
    provider=ActionSequenceProvider([
        _search_action('requisitos memoria'),
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Se solicita una memoria técnica.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}],
            'pending_questions':['¿Qué formato debe tener?'],'coverage_status':'insufficient'}}},
        {'action':'finish_evaluation','arguments':{'status':'partial',
            'conclusion':'La documentación solicita una memoria técnica según F001.\n\nEl plazo no consta en el fragmento consultado (F999).'}}])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Investigar memoria técnica',
        provider=provider,model='synthetic-agent',max_iterations=5)
    assert result['status']=='partial'
    assert result['findings'][0]['references'][0]['evidence_id']=='E001'
    assert result['pending_questions']==['¿Qué formato debe tener?']
    assert 'F001' in result['conclusion']
    assert 'El plazo no consta' in result['conclusion']
    assert 'F999' in result['conclusion']
    assert result['grounding_issues']

    unsupported=ActionSequenceProvider([
        _search_action('requisitos memoria'),
        {'action':'update_memory','arguments':{'changes':{'findings':[{'statement':'Se solicita una memoria técnica.',
            'kind':'requirement','obligation':'mandatory','evidence_ids':['E001']}],
            'coverage_status':'sufficient'}}},
        {'action':'finish_evaluation','arguments':{'conclusion':'La convocatoria prohíbe entidades extranjeras.'}}])
    rejected=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='¿Se prohíben entidades extranjeras?',
        provider=unsupported,model='synthetic-agent',max_iterations=5)
    assert rejected['status']=='partial'
    assert 'prohíbe entidades extranjeras' in rejected['conclusion']
    assert 'quedan sin verificar' in rejected['conclusion']
    assert rejected['grounding_issues']
    assert rejected['findings']
    engine.dispose()


def test_investigator_final_iteration_schema_only_allows_finishing(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync();knowledge=KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    provider=ActionSequenceProvider([{'action':'read_memory','arguments':{'offset':i}} for i in range(12)])
    result=investigate(knowledge=knowledge,source='bdns',identifier='B-1',objective='Resolver condiciones',
        provider=provider,model='synthetic-agent',max_iterations=12)
    assert provider.calls==12 and result['metrics']['iterations']==12
    assert result['status']=='partial' and not result['findings']
    assert provider.requests[-1].json_schema['properties']['action']['enum']==['finish_evaluation']
    assert provider.requests[-3].json_schema['properties']['action']['enum']==list(ACTION_NAMES)
    engine.dispose()
