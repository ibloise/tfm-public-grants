import json

from public_grants.agent002.persistence import EvaluationStore
from public_grants.agent003.eligibility import consolidate
from public_grants.agent003.service import verify_evaluation,assess_eligibility,investigate_followup
from public_grants.agent003.exports import export_assessment
from public_grants.agent003.persistence import Agent003Store
from public_grants.llm import GenerationResult

class FakeProvider:
    def __init__(self,payload):self.payload=payload;self.calls=0
    def generate(self,request):
        self.calls+=1
        return GenerationResult(json.dumps(self.payload),provider='fixture',requested_model=request.model,
            effective_model={'name':request.model},input_tokens=5,output_tokens=4,total_ms=2)

def evaluation(root):
    store=EvaluationStore(root/'agent002')
    manifest={'evaluation_id':'ev-1','call':{'source':'sedia','identifier':'CALL-1','title':'Example'},
        'call_context':{'source':'sedia','identifier':'CALL-1','title':'Example'},
        'model_identity':{'digest':'fixture'},'document_identity':{'fingerprint':'docs-v1'},'status':'completed'}
    store.create('ev-1',manifest,{'findings':[]})
    store.append_evidence('ev-1',{'evidence_id':'E001','identity_key':'e1','text':'Applicants must be established in Spain.',
        'context_text':'Eligibility','locator':{'section':'Eligibility'}})
    store.save_result('ev-1',{'status':'completed','call':manifest['call'],'findings':[{'id':'F001',
        'statement':'The applicant must be established in Spain.','kind':'requirement','obligation':'mandatory',
        'conditions':[],'exceptions':[],'evidence_ids':['E001']}], 'pending_questions':[],'coverage_limitations':[]})
    return store

def test_verification_derives_global_policy_and_never_takes_profile(tmp_path,monkeypatch):
    import public_grants.agent003.service as service
    monkeypatch.setattr(service,'_document_identity',lambda *args:{'fingerprint':'docs-v1'})
    a2=evaluation(tmp_path);provider=FakeProvider({'grounding':'supported','interpretation':'partial',
        'applicability':'supported','explanation':'La cita respalda la obligación, pero el alcance es parcial.'})
    result=verify_evaluation('ev-1',model='luna',provider=provider,agent002_output=a2.root,output=tmp_path/'agent003')
    assert result['items'][0]['global_status']=='partially_supported'
    assert result['items'][0]['policy_accepted'] is False
    assert 'applicant_profile' not in json.dumps(provider.calls)

def test_verification_keeps_technical_failure_separate(tmp_path,monkeypatch):
    import public_grants.agent003.service as service
    monkeypatch.setattr(service,'_document_identity',lambda *args:{'fingerprint':'docs-v1'})
    a2=evaluation(tmp_path)
    class Broken:
        def generate(self,request):return GenerationResult('',provider='fixture',requested_model=request.model,
            error={'type':'transport','message':'offline'},total_ms=1)
    result=verify_evaluation('ev-1',provider=Broken(),agent002_output=a2.root,output=tmp_path/'agent003')
    assert result['items'][0]['technical_status']=='error'
    assert 'global_status' not in result['items'][0]

def test_verified_requirement_is_reused_for_distinct_profiles(tmp_path,monkeypatch):
    import public_grants.agent003.service as service
    monkeypatch.setattr(service,'_document_identity',lambda *args:{'fingerprint':'docs-v1'})
    a2=evaluation(tmp_path);out=tmp_path/'agent003'
    verifier=FakeProvider({'grounding':'supported','interpretation':'supported','applicability':'supported','explanation':'La convocatoria lo exige.'})
    verify_evaluation('ev-1',model='luna',provider=verifier,agent002_output=a2.root,output=out)
    assert verifier.calls==1
    good=FakeProvider({'status':'met','justification':'El perfil indica establecimiento en España.',
        'profile_facts_used':['country=Spain'],'additional_information_needed':[],
        'condition_unresolved':False,'unresolved_alternatives':False})
    bad=FakeProvider({'status':'not_met','justification':'El perfil indica otro país.',
        'profile_facts_used':['country=France'],'additional_information_needed':[],
        'condition_unresolved':False,'unresolved_alternatives':False})
    unused=FakeProvider({})
    providers=iter([unused,good,unused,bad])
    factory=lambda model:next(providers)
    a=assess_eligibility('CALL-1',{'country':'Spain'},evaluation_id='ev-1',assessment_model='qwen',
        verifier_model='luna',provider_factory=factory,agent002_output=a2.root,output=out)
    b=assess_eligibility('CALL-1',{'country':'France'},evaluation_id='ev-1',assessment_model='qwen',
        verifier_model='luna',provider_factory=factory,agent002_output=a2.root,output=out)
    assert a['conclusion']['status']=='eligible'
    assert b['conclusion']['status']=='not_eligible'
    assert verifier.calls==1

def test_consolidation_is_conservative_for_unknowns_and_optional_requirements():
    assert consolidate([{'requirement':{'id':'F1','obligation':'mandatory'},'outcome':{'status':'unknown'}}])['status']=='indeterminate'
    assert consolidate([{'requirement':{'id':'F1','obligation':'optional'},'outcome':{'status':'not_met'}}])['status']=='eligible'
    assert consolidate([],coverage_open=True)['status']=='indeterminate'

def test_document_identity_change_blocks_historical_verification_reuse(tmp_path,monkeypatch):
    import pytest
    import public_grants.agent003.service as service
    import public_grants.agent002.service as agent002_service
    a2=evaluation(tmp_path)
    monkeypatch.setattr(service,'_document_identity',lambda *args:{'fingerprint':'docs-v2'})
    with pytest.raises(ValueError,match='identidad documental'):
        verify_evaluation('ev-1',provider=FakeProvider({}),agent002_output=a2.root,output=tmp_path/'agent003')

def test_assessment_export_is_compact_and_contains_review_files(tmp_path):
    a2=evaluation(tmp_path);out=tmp_path/'agent003';store=Agent003Store(out)
    store.save_assessment('assessment-x',{'assessment_id':'assessment-x','evaluation_id':'ev-1',
        'call':{'identifier':'CALL-1','title':'Example'},'applicant_profile':{'entity_type':'PYME'},
        'conclusion':{'status':'indeterminate','qualification':'Falta información.'},
        'requirements':[{'requirement':{'id':'F001','statement':'Establecimiento en España','obligation':'mandatory',
            'conditions':[],'exceptions':[],'evidence_ids':['E001']},'verification':{'global_status':'supported'},
            'outcome':{'status':'unknown','justification':'No consta el domicilio.'}}]})
    path=export_assessment('assessment-x',output=out,agent002_output=a2.root)
    import zipfile
    with zipfile.ZipFile(path) as archive:
        assert set(archive.namelist())=={'REPORT.md','requirements.csv','verification.csv','eligibility.csv',
            'applicant.json','evidence.jsonl','metrics.json'}
        assert 'Falta información.' in archive.read('REPORT.md').decode()

def test_only_one_targeted_followup_round_is_persisted(tmp_path,monkeypatch):
    import pytest
    import public_grants.agent003.service as service
    import public_grants.agent002.service as agent002_service
    a2=evaluation(tmp_path);out=tmp_path/'agent003';calls=[]
    monkeypatch.setattr(service,'_document_identity',lambda *args:{'fingerprint':'docs-v1'})
    monkeypatch.setattr(agent002_service,'evaluate_call',lambda *args,**kwargs:(calls.append(kwargs) or
        {'evaluation_id':kwargs['evaluation_id'],'status':'completed','findings':[]}))
    one=investigate_followup('ev-1','Aclarar si aplica la excepción',agent002_output=a2.root,output=out)
    again=investigate_followup('ev-1','Aclarar si aplica la excepción',agent002_output=a2.root,output=out)
    assert one['evaluation_id']==again['evaluation_id'] and len(calls)==1
    with pytest.raises(ValueError,match='única ronda'):
        investigate_followup('ev-1','Otra pregunta',agent002_output=a2.root,output=out)
