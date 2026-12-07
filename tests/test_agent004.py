import json

import pytest
from public_grants.agent004.models import ActionValidationError,validate_action
from public_grants.agent004.persistence import ConversationStore
from public_grants.agent004.service import chat,conversation,conversations
from public_grants.llm import GenerationResult

class ActionProvider:
    def __init__(self,actions):self.actions=list(actions);self.requests=[]
    def generate(self,request):
        self.requests.append(request);action=self.actions.pop(0)
        return GenerationResult(json.dumps(action,ensure_ascii=False),provider='fixture',requested_model=request.model,
            effective_model={'name':request.model},input_tokens=10,output_tokens=8,total_ms=2)

def action(name,args):return {'action':name,'arguments':args}

def test_tool_contract_rejects_arbitrary_and_unbounded_actions():
    with pytest.raises(ActionValidationError):validate_action({'action':'run_sql','arguments':{'sql':'DROP TABLE'}})
    with pytest.raises(ActionValidationError):validate_action(action('search_calls',{'query':'x','top_k':999}))
    assert validate_action(action('respond',{'answer':'ok','references':[]}))['action']=='respond'

def test_profile_versions_sources_corrections_and_conversation_isolation(tmp_path):
    store=ConversationStore(tmp_path);one=store.create();two=store.create()
    source=store.append_message(one['conversation_id'],'user','Somos una PYME española.')
    from public_grants.agent004.tools import ConversationTools
    tools=ConversationTools(store=store,conversation_id=one['conversation_id'],corpus=tmp_path,
        search_profiles={'baseline'})
    tools.begin_turn(source['message_id'])
    updated=tools.update_profile(changes=[{'field':'entity_type','value':'PYME','certainty':'explicit',
        'source_message_id':source['message_id']},{'field':'country','value':'España','certainty':'explicit',
        'source_message_id':source['message_id']},{'field':'activity','value':'Desarrollo de software e inteligencia artificial',
        'certainty':'explicit','source_message_id':source['message_id']}])
    assert updated['profile']['version']==1
    correction=store.append_message(one['conversation_id'],'user','No somos una PYME, somos una universidad.')
    tools.begin_turn(correction['message_id'])
    tools.update_profile(changes=[{'field':'entity_type','value':'universidad','certainty':'explicit',
        'source_message_id':correction['message_id']}])
    assert store.load(one['conversation_id'])['profile']['facts']['country']['value']=='España'
    hypothetical=store.append_message(one['conversation_id'],'user','Hipotéticamente, si fuéramos un consorcio...')
    tools.begin_turn(hypothetical['message_id'])
    tools.update_profile(changes=[{'field':'participation_scenario','value':'consorcio','certainty':'hypothetical',
        'source_message_id':hypothetical['message_id']}])
    from public_grants.agent004.persistence import semantic_profile
    saved_profile=store.load(one['conversation_id'])['profile']
    assert saved_profile['facts']['participation_scenario']['certainty']=='hypothetical'
    assert 'participation_scenario' not in semantic_profile(saved_profile)
    assert store.load(two['conversation_id'])['profile']['facts']=={}
    assert [x['version'] for x in store.load(one['conversation_id'])['profile_history']]==[0,1]

def test_reference_must_belong_to_result_and_conversation(tmp_path):
    store=ConversationStore(tmp_path);one=store.create();two=store.create()
    ref=store.save_result(one['conversation_id'],'search',{'candidates':[]},'No results.')
    from public_grants.agent004.tools import ConversationTools
    tools=ConversationTools(store=store,conversation_id=one['conversation_id'],corpus=tmp_path)
    assert tools.validate_references([{'result_id':ref['result_id']}])[0]['kind']=='search'
    other=store.save_result(two['conversation_id'],'search',{},'Other.')
    with pytest.raises(KeyError):tools.validate_references([{'result_id':other['result_id']}])


def test_conversational_call_refs_are_stable_and_keep_search_provenance(tmp_path):
    store=ConversationStore(tmp_path);conversation=store.create()
    from public_grants.agent004.tools import ConversationTools
    tools=ConversationTools(store=store,conversation_id=conversation['conversation_id'],corpus=tmp_path,
        search_profiles={'baseline'},search_function=lambda *args:[{'source':'sedia','identifier':'A-1',
            'title':'Call A','description':'Energy grant.'}])
    tools.begin_turn('msg-1','turn-1')
    first=tools.search_calls('energy')
    second=tools.search_calls('clean energy')
    ref1=first['candidates'][0]['call_ref'];ref2=second['candidates'][0]['call_ref']
    assert ref1==ref2=='C001'
    record=store.reference(conversation['conversation_id'],ref1)
    assert len(record['result_ids'])==2
    assert tools.validate_references([ref1])[0]['result_id']==second['result_id']


def test_evidence_refs_do_not_collide_between_evaluations(tmp_path):
    store=ConversationStore(tmp_path);conversation=store.create()
    from public_grants.agent004.tools import ConversationTools
    tools=ConversationTools(store=store,conversation_id=conversation['conversation_id'],corpus=tmp_path)
    refs=[]
    for evaluation_id in ('EV-1','EV-2'):
        artifact={'evaluation_id':evaluation_id,'findings':[{'id':'F1','evidence_ids':['E1']}],
            'call':{'source':'sedia','identifier':'A-1'}}
        result=store.save_result(conversation['conversation_id'],'investigation',artifact,'Investigation')
        mapping=tools._register_evidence(artifact,result['result_id'],evaluation_id)
        refs.append(mapping['E1'])
    assert refs==['E001','E002']
    assert tools.validate_references([refs[0]])[0]['evaluation_id']=='EV-1'
    assert tools.validate_references([refs[1]])[0]['evaluation_id']=='EV-2'


def test_large_search_context_preserves_candidates_and_reports_omissions():
    from public_grants.agent004.controller import _context_tool_result
    result={'kind':'search','result_id':'R-private','query':'AI funding','candidate_count':12,
        'candidates':[{'call_ref':f'C{i:03d}','source':'bdns','call_id':f'ID-{i}',
            'title':f'Title {i} '+('T'*700),'summary':'S'*800,'topics':['AI']*20,'position':i}
            for i in range(1,13)]}
    compact=_context_tool_result(result)
    assert compact['candidate_count']==12 and compact['omitted_candidates']>0
    assert len(compact['candidates'])+compact['omitted_candidates']==12
    assert all({'call_ref','source','call_id','title'}<=set(x) for x in compact['candidates'])
    assert 'result_id' not in compact and 'summary' not in compact


def test_invalid_reference_is_repaired_without_losing_valid_citation(tmp_path):
    from public_grants.agent004.tools import ConversationTools
    provider=ActionProvider([
        action('search_calls',{'query':'IA'}),
        action('respond',{'answer':'He encontrado una convocatoria.','references':['C999','C001']}),
        action('respond',{'answer':'La convocatoria C001 es pertinente.','references':['C001'],
            'recommended_refs':['C001']}),
    ])
    common={'provider':provider,'corpus':tmp_path,'output':tmp_path/'agent004',
        'agent002_output':tmp_path/'agent002','agent003_output':tmp_path/'agent003',
        'search_profiles':{'baseline'},'search_function':lambda *args:[{'source':'sedia','identifier':'A-1',
            'title':'Call A','description':'IA aplicada.'}]}
    result=chat('Busco IA aplicada.',**common)
    assert result['status']=='completed'
    assert result['references'][0]['conversation_ref']=='C001'
    saved=conversation(result['conversation_id'],output=common['output'])
    assert saved['recommended_calls'][0]['recommendation_source']=='orchestrator'
    action_rows=(ConversationStore(common['output']).path(result['conversation_id'])/'logs'/'actions.jsonl').read_text()
    assert 'invalid_reference' in action_rows and 'C999' in action_rows
    from public_grants.agent004.exports import export_conversation
    import zipfile
    archive_path=export_conversation(result['conversation_id'],output=common['output'],
        agent002_output=common['agent002_output'])
    with zipfile.ZipFile(archive_path) as archive:
        assert 'actions.jsonl' in archive.namelist()
        exported_actions=archive.read('actions.jsonl').decode()
        metrics=json.loads(archive.read('metrics.json'))
    assert 'invalid_reference' in exported_actions
    assert metrics['errors']>=1 and metrics['recovered_errors']>=1
    assert metrics['per_turn'][0]['errors']>=1

def test_end_to_end_discovery_profile_update_and_reused_research(tmp_path,monkeypatch):
    import public_grants.agent003.service as a3
    assessments=[]
    def fake_assess(call_id,profile,**kwargs):
        assessments.append((call_id,profile['version']))
        known=profile['facts'].get('consortium',{}).get('certainty')=='explicit'
        return {'assessment_id':f'assessment-{profile["version"]}','evaluation_id':'elig-eval-1',
            'profile_fingerprint':str(profile['version']),'call':{'source':'sedia','identifier':call_id,'title':'AI for health'},
            'conclusion':{'status':'eligible' if known else 'indeterminate',
                'qualification':'Cumple con el perfil actualizado.' if known else 'Falta conocer el consorcio.'},
            'requirements':[]}
    monkeypatch.setattr(a3,'assess_eligibility',fake_assess)

    def current_user_id(request):
        ctx=json.loads(request.messages[1]['content'])
        return next(x['message_id'] for x in reversed(ctx['iteration_history']) if x['role']=='user')
    provider=ActionProvider([
        action('update_profile',{'changes':[{'field':'entity_type','value':'PYME','certainty':'explicit'}]}),
        action('search_calls',{'query':'PYME española IA salud','top_k':5,'index_profile':'baseline'}),
        # Filled dynamically in Fake generation via a sentinel.
        {'action':'__respond_discovery__'},
        action('select_call',{'source':'sedia','call_id':'CALL-1'}),
        action('assess_call',{'source':'sedia','call_id':'CALL-1'}),
        {'action':'__respond_first_assessment__'},
        action('update_profile',{'changes':[{'field':'consortium','value':'Universidad francesa participante','certainty':'explicit'}]}),
        action('assess_call',{'source':'sedia','call_id':'CALL-1'}),
        {'action':'__respond_second_assessment__'},
    ])
    original=provider.generate
    def generate(request):
        ctx=json.loads(request.messages[1]['content']);next_action=provider.actions[0]
        if next_action['action']=='update_profile':
            next_action['arguments']['changes'][0]['source_message_id']=current_user_id(request)
        if next_action['action'].startswith('__respond'):
            tool=ctx['recent_tool_result']
            ref=tool['candidates'][0]['call_ref'] if tool['kind']=='search' else tool['call_ref']
            if next_action['action']=='__respond_discovery__':answer='Encontré una convocatoria relevante para IA sanitaria; esto no determina elegibilidad.'
            elif next_action['action']=='__respond_first_assessment__':answer='La elegibilidad es indeterminada hasta conocer la composición del consorcio.'
            else:answer='Con la universidad francesa declarada, la evaluación actualizada es favorable según los requisitos verificados.'
            provider.actions[0]=action('respond',{'answer':answer,'references':[ref],
                'pending_questions':['¿Con qué universidad participaría?'] if 'indeterminada' in answer else []})
        return original(request)
    provider.generate=generate
    responses=[]
    def fake_search(query,filters,top_k,index_profile):
        return [{'source':'sedia','identifier':'CALL-1','title':'AI for health','summary':'AI sanitaria',
            'topics':['IA','salud'],'score':0.8,'url':'https://example.invalid/call'}]
    common={'orchestrator_model':'qwen','provider':provider,'search_function':fake_search,
        'search_profiles':{'baseline'},'corpus':tmp_path,'output':tmp_path/'agent004',
        'agent002_output':tmp_path/'agent002','agent003_output':tmp_path/'agent003'}
    first=chat('Somos una PYME española y buscamos financiación para IA sanitaria.',**common)
    second=chat('¿Podemos participar en CALL-1?',conversation_id=first['conversation_id'],**common)
    third=chat('Participaríamos con una universidad francesa.',conversation_id=first['conversation_id'],**common)
    assert first['status']==second['status']==third['status']=='completed'
    assert 'relevante' in first['answer']
    assert 'indeterminada' in second['answer']
    assert 'actualizada' in third['answer']
    assert assessments==[('CALL-1',1),('CALL-1',2)]
    saved=conversation(first['conversation_id'],output=common['output'])
    assert saved['profile']['version']==2
    assert len(saved['results'])==3
    assert saved['selected_calls']==[{'source':'sedia','call_id':'CALL-1'}]
    assert len(conversations(output=common['output']))==1
