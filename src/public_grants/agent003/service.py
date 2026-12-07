"""Servicios independientes para verificar hallazgos y contrastarlos con perfiles."""
from __future__ import annotations
from datetime import datetime,timezone
import hashlib,json,sys,uuid
from pathlib import Path

from ..agent002.persistence import EvaluationStore
from ..agent002.service import _document_identity
from ..llm import GenerationRequest,OllamaProvider,CodexCLIProvider,generation_preflight
from .eligibility import consolidate
from .persistence import Agent003Store

ROOT=Path(__file__).resolve().parents[3]
DEFAULT_AGENT002=ROOT/'reports/agent-002';DEFAULT_OUTPUT=ROOT/'reports/agent-003'
DEFAULT_CORPUS=ROOT/'corpus_exp001'
MODELS={'qwen':'qwen3.5:9b','ministral':'ministral-3:8b','luna':'gpt-6-luna'}
VERIFY_VERSION='agent-003-requirement-verifier-v1';ASSESS_VERSION='agent-003-compliance-v1'
RATING={'supported','partial','unsupported','uncertain'}
VERIFY_SCHEMA={'type':'object','additionalProperties':False,'properties':{
    'grounding':{'type':'string','enum':sorted(RATING)},'interpretation':{'type':'string','enum':sorted(RATING)},
    'applicability':{'type':'string','enum':sorted(RATING)},'explanation':{'type':'string'}},
    'required':['grounding','interpretation','applicability','explanation']}
ASSESS_SCHEMA={'type':'object','additionalProperties':False,'properties':{
    'status':{'type':'string','enum':['met','not_met','unknown','not_applicable']},
    'applicability':{'type':'string','enum':['applicable','not_applicable','unknown']},
    'condition_status':{'type':'string','enum':['satisfied','not_satisfied','unresolved','not_applicable']},
    'justification':{'type':'string'},'profile_facts_used':{'type':'array','items':{'type':'string'}},
    'additional_information_needed':{'type':'array','items':{'type':'string'}},
    'condition_unresolved':{'type':'boolean'},'unresolved_alternatives':{'type':'boolean'},
    'exceptions_unresolved':{'type':'boolean'}},
    'required':['status','applicability','condition_status','justification','profile_facts_used',
        'additional_information_needed','condition_unresolved','unresolved_alternatives','exceptions_unresolved']}

def _now():return datetime.now(timezone.utc).isoformat()
def _fingerprint(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def _semantic_profile(value):
    facts=value.get('facts',{}) if isinstance(value,dict) else {}
    return {key:{'value':item.get('value'),'certainty':item.get('certainty','explicit')}
        for key,item in sorted(facts.items()) if isinstance(item,dict) and item.get('certainty','explicit')=='explicit'}
def _identity(manifest):return (manifest.get('document_identity') or {}).get('fingerprint')
def _model_signature(value):
    if not isinstance(value,dict):return None
    name=value.get('model') or value.get('name')
    digest=value.get('digest')
    if not name and not digest:return None
    return {'model':name,'digest':digest}
def _selected_model_identity(model,provided=None):
    if provided is not None:
        value=getattr(provided,'model_identity',None)
        return value if isinstance(value,dict) else None
    name=MODELS.get(model,model)
    if model=='luna':return {'model':name}
    value=OllamaProvider()._model_identity(name)
    return {'model':name,'digest':value.get('digest')} if value.get('digest') else None
def _check_identity(corpus,manifest):
    current=_document_identity(corpus,manifest['call']['source'],manifest['call']['identifier'])
    if current.get('fingerprint')!=_identity(manifest):
        raise ValueError('La identidad documental actual no coincide con AGENT-002. Se conservan los resultados históricos; investigue y verifique la versión nueva por separado.')
def _files(evaluation_id,agent002_output,agent003_output=DEFAULT_OUTPUT,*,include_overlay=True):
    store=EvaluationStore(agent002_output);manifest=store.manifest(evaluation_id);result=store.result(evaluation_id)
    if not result:raise ValueError('La investigación documental aún no tiene resultado final.')
    evidence={x['evidence_id']:x for x in store.evidences(evaluation_id)}
    result=dict(result);result['findings']=list(result.get('findings',[]))
    if include_overlay:
        overlay=Agent003Store(agent003_output).overlay(evaluation_id)
        for item in overlay.get('findings',[]):
            source_id=item.get('source_evaluation_id')
            if not source_id:continue
            source_store=EvaluationStore(agent002_output)
            for original_id in item.get('original_evidence_ids',[]):
                alias=f"{source_id}::{original_id}"
                match=next((x for x in source_store.evidences(source_id) if x.get('evidence_id')==original_id),None)
                if match:evidence[alias]={**match,'source_evaluation_id':source_id,'local_evidence_id':original_id}
            finding={k:v for k,v in item.items() if k not in {'original_evidence_ids'}}
            result['findings'].append(finding)
        result['contradictions']=list(dict.fromkeys((result.get('contradictions') or [])+overlay.get('contradictions',[])))
        if overlay.get('status') not in (None,'completed'):
            result['coverage_limitations']=list(dict.fromkeys((result.get('coverage_limitations') or [])+
                ['La investigación focalizada adicional quedó incompleta.']))
        result['followup_evaluation_id']=overlay.get('followup_evaluation_id')
        result['inventory_sufficient']=bool(result.get('scope')=='eligibility' and
            result.get('coverage_status')=='sufficient' and result.get('status')=='completed' and
            not result.get('pending_questions') and not result.get('coverage_limitations') and
            not result.get('contradictions'))
    return store,manifest,result,evidence
def _provider(model,provider=None):
    if provider is not None:return provider,MODELS.get(model,model),None
    name=MODELS.get(model,model)
    if name=='gpt-6-luna':return CodexCLIProvider(model=name),name,None
    return OllamaProvider(),name,_initialize(name)
def _initialize(model):
    scripts=ROOT/'scripts'
    if str(scripts) not in sys.path:sys.path.insert(0,str(scripts))
    import exp_002_lite
    provider=OllamaProvider();provider.unload_other_models(model)
    return exp_002_lite._ensure_local_model_loaded(model,provider)
def _generate(provider,model,prompt,schema,*,context_window=8192,max_tokens=500,system=''):
    req=GenerationRequest(model=model,messages=[{'role':'system','content':system},
        {'role':'user','content':json.dumps(prompt,ensure_ascii=False)}],json_schema=schema,
        parameters={'temperature':0,'seed':42,'think':False},prompt_id='agent-003-v1',
        context_window=context_window,max_tokens=max_tokens)
    preflight=generation_preflight(req)
    if not preflight['fits']:raise ValueError(f'Contexto excedido: {preflight["message_tokens_estimated"]} tokens estimados.')
    result=provider.generate(req)
    if result.error:raise RuntimeError(f'{result.error.get("type")}: {result.error.get("message")}')
    try:payload=json.loads(result.response)
    except ValueError as exc:raise ValueError('Respuesta del modelo no es JSON válido.') from exc
    return payload,{'input_tokens':result.input_tokens,'output_tokens':result.output_tokens,
        'latency_ms':result.total_ms,'finish_reason':result.finish_reason,
        'effective_model':result.effective_model,'effective_parameters':result.effective_parameters}

def _global(r):
    values=[r['grounding'],r['interpretation'],r['applicability']]
    if 'unsupported' in values:return 'unsupported'
    if 'uncertain' in values:return 'indeterminate'
    if 'partial' in values:return 'partially_supported'
    return 'supported'

def verify_evaluation(evaluation_id,*,model='luna',source=None,provider=None,
        agent002_output=DEFAULT_AGENT002,output=DEFAULT_OUTPUT,corpus=DEFAULT_CORPUS,on_event=None):
    """Verifica hallazgos AGENT-002. Nunca recibe datos del solicitante."""
    a2,manifest,result,evidence=_files(evaluation_id,agent002_output,output)
    _check_identity(corpus,manifest)
    store=Agent003Store(output);items=store.verifications(evaluation_id);identity=_identity(manifest)
    model_name=MODELS.get(model,model)
    requirements=[x for x in result.get('findings',[]) if x.get('kind') in {'requirement','condition','exception'} and x.get('evidence_ids')]
    model_identity=_selected_model_identity(model,provider)
    def matching(req,signature):
        fingerprint=_fingerprint({k:req.get(k) for k in ('statement','kind','obligation','conditions','exceptions','evidence_ids')})
        return next((x for x in reversed(items) if x.get('requirement_fingerprint')==fingerprint and
            x.get('document_identity')==identity and x.get('model')==model and
            x.get('contract_version')==VERIFY_VERSION and x.get('technical_status')=='completed' and
            _model_signature(x.get('model_identity'))==signature),None)
    needs_call=any(matching(req,_model_signature(model_identity)) is None for req in requirements)
    if needs_call:
        provider,model_name,initialized_identity=_provider(model,provider)
        model_identity=initialized_identity or model_identity
    signature=_model_signature(model_identity)
    active=[]
    total=len(requirements)
    for requirement in result.get('findings',[]):
        ids=requirement.get('evidence_ids') or []
        if requirement.get('kind') not in {'requirement','condition','exception'} or not ids:continue
        if any(eid not in evidence for eid in ids):continue
        fingerprint=_fingerprint({k:requirement.get(k) for k in ('statement','kind','obligation','conditions','exceptions','evidence_ids')})
        prior=matching(requirement,signature)
        if prior:
            active.append(prior)
            if on_event:on_event({'event':'verifying_requirements','status':'cached','details':{
                'evaluation_id':evaluation_id,'requirement_id':requirement.get('id'),
                'completed':len(active),'total':total}})
            continue
        if on_event:on_event({'event':'verifying_requirements','status':'running','details':{
            'evaluation_id':evaluation_id,'requirement_id':requirement.get('id'),'completed':len(active),'total':total}})
        payload={'call_context':manifest.get('call_context'),'requirement':{k:requirement.get(k) for k in
            ('id','statement','kind','obligation','conditions','exceptions')},
            'evidence':[{'evidence_id':eid,'text':evidence[eid].get('text'),
                'context_text':evidence[eid].get('context_text'),'section_hierarchy':evidence[eid].get('section_hierarchy'),
                'locator':evidence[eid].get('locator'),'page_start':evidence[eid].get('page_start'),
                'applicability':evidence[eid].get('applicability')} for eid in ids]}
        try:
            answer,technical=_generate(provider,model_name,payload,VERIFY_SCHEMA,max_tokens=384,
                system='Verifica solo si el requisito y su interpretación están respaldados por las evidencias suministradas. No uses conocimiento externo, no inventes ni corrijas el requisito. Distingue applicability, grounding e interpretation. Explicación breve.')
            if any(answer.get(k) not in RATING for k in ('grounding','interpretation','applicability')):raise ValueError('Categoría semántica inválida.')
            row={'requirement_id':requirement['id'],'requirement_fingerprint':fingerprint,'document_identity':identity,
                'evidence_ids':ids,'model':model,'model_name':model_name,'model_identity':model_identity,
                'contract_version':VERIFY_VERSION,'technical_status':'completed',**answer,'global_status':_global(answer),
                'policy_accepted':_global(answer)=='supported','technical':technical,'created_at':_now()}
            if row['global_status'] in {'partially_supported','indeterminate','unsupported'}:
                row['document_followup_question']=(f"Revisar el requisito {requirement.get('id')} y ampliar evidencia/contexto para resolver "
                    f"grounding={answer['grounding']}, interpretation={answer['interpretation']}, applicability={answer['applicability']}.")
        except Exception as exc:
            row={'requirement_id':requirement['id'],'requirement_fingerprint':fingerprint,'document_identity':identity,
                'evidence_ids':ids,'model':model,'model_name':model_name,'model_identity':model_identity,
                'contract_version':VERIFY_VERSION,'technical_status':'error','error':{'type':type(exc).__name__,'message':str(exc)},'created_at':_now()}
        items.append(row);active.append(row);store.save_verifications(evaluation_id,items)
        if on_event:on_event({'event':'verifying_requirements','status':'completed' if row.get('technical_status')=='completed' else 'error',
            'details':{'evaluation_id':evaluation_id,'requirement_id':requirement.get('id'),'completed':len(active),'total':total}})
        print(f"Verificación {requirement['id']} · {row['technical_status']} · {row.get('global_status',row.get('error'))}")
    return {'evaluation_id':evaluation_id,'document_identity':identity,'items':active,
        'status':'completed' if all(x.get('technical_status')=='completed' for x in active) else 'partial'}

def assess_eligibility(call_id,applicant_profile,*,source=None,evaluation_id=None,
        evaluator_model='qwen',verifier_model='luna',assessment_model='qwen',
        agent002_output=DEFAULT_AGENT002,output=DEFAULT_OUTPUT,provider_factory=None,corpus=DEFAULT_CORPUS,
        objective='Investigar requisitos de elegibilidad',allow_research=False,max_iterations=12,on_event=None):
    """Contrasta perfil y requisitos; investigación y verificación se ejecutan por separado."""
    if not isinstance(applicant_profile,dict):raise ValueError('applicant_profile debe ser un objeto JSON.')
    if 'facts' not in applicant_profile:
        applicant_profile={'version':0,'facts':{key:{'value':value,'certainty':'explicit'}
            for key,value in applicant_profile.items()}}
    applicant_profile={**applicant_profile,'facts':{key:item for key,item in (applicant_profile.get('facts') or {}).items()
        if isinstance(item,dict) and item.get('certainty','explicit')=='explicit'}}
    a2_store=EvaluationStore(agent002_output)
    if not evaluation_id:
        candidates=[]
        for item in a2_store.list():
            call=item.get('call',{})
            if str(call.get('identifier'))==str(call_id) and (not source or call.get('source')==source) and item.get('objective')==objective and item.get('scope')=='eligibility' and item.get('model')==evaluator_model:
                candidates.append(item)
        if candidates:evaluation_id=candidates[0]['evaluation_id']
        elif allow_research:
            from ..agent002.service import evaluate_call
            if on_event:on_event({'event':'investigating_documentation','status':'started','details':{'source':source,'call_id':str(call_id)}})
            research=evaluate_call(call_id,objective,source=source,model=evaluator_model,max_iterations=max_iterations,
                corpus=corpus,output=agent002_output,scope='eligibility',on_event=on_event)
            if research.get('status')!='completed':raise RuntimeError(f"La investigación documental finalizó como {research.get('status')}.")
            evaluation_id=research['evaluation_id']
        else:raise ValueError('No existe una investigación AGENT-002 compatible; proporcione evaluation_id o allow_research=True.')
    _,manifest,result,evidence=_files(evaluation_id,agent002_output,output)
    _check_identity(corpus,manifest)
    if str(manifest.get('call',{}).get('identifier'))!=str(call_id):raise ValueError('La evaluación documental corresponde a otra convocatoria.')
    if manifest.get('scope','focused')!='eligibility':
        raise ValueError('La evaluación documental es focalizada; no permite consolidar elegibilidad global.')
    if on_event:on_event({'event':'identifying_requirements','status':'completed','details':{
        'evaluation_id':evaluation_id,'requirement_count':len(result.get('findings',[]))}})
    store=Agent003Store(output)
    if on_event:on_event({'event':'verifying_requirements','status':'started','details':{
        'evaluation_id':evaluation_id,'requirement_count':sum(x.get('kind') in {'requirement','condition'} for x in result.get('findings',[]))}})
    verify_provider=provider_factory(verifier_model) if provider_factory else None
    verification=verify_evaluation(evaluation_id,model=verifier_model,provider=verify_provider,
        agent002_output=agent002_output,output=output,corpus=corpus,on_event=on_event)
    verifier_identity=_selected_model_identity(verifier_model,verify_provider) if provider_factory else _selected_model_identity(verifier_model)
    verified_by_fingerprint={x.get('requirement_fingerprint'):x for x in verification['items']
        if x.get('document_identity')==_identity(manifest) and x.get('model')==verifier_model and
        x.get('contract_version')==VERIFY_VERSION}
    requirements=[req for req in result.get('findings',[]) if req.get('kind') in {'requirement','condition'}]
    requirement_fingerprints={req['id']:_fingerprint({k:req.get(k) for k in
        ('statement','kind','obligation','conditions','exceptions','evidence_ids')}) for req in requirements}
    selected_verifications={req_id:verified_by_fingerprint.get(fp) for req_id,fp in requirement_fingerprints.items()}
    profile_hash=_fingerprint(_semantic_profile(applicant_profile))
    assessment_identity=None if provider_factory else _selected_model_identity(assessment_model)
    config={'evaluation_id':evaluation_id,'document_identity':_identity(manifest),'profile_fingerprint':profile_hash,
        'evaluator_model':manifest.get('model'),'evaluator_version':manifest.get('evaluator_version'),
        'verifier_model':verifier_model,'verifier_model_identity':_model_signature(verifier_identity),'verifier_contract':VERIFY_VERSION,
        'assessment_model':assessment_model,'assessment_model_identity':_model_signature(assessment_identity),'assessment_contract':ASSESS_VERSION,
        'scope':manifest.get('scope'),'requirements':sorted(requirement_fingerprints.values()),
        'verification_fingerprints':sorted(x.get('requirement_fingerprint') for x in selected_verifications.values() if x)}
    config_fingerprint=_fingerprint(config)
    assessment_id='assessment-'+config_fingerprint[:24]
    previous=store.assessment(assessment_id)
    if previous and previous.get('status')=='completed':return {**previous,'reused':True}
    initial=previous or {'assessment_id':assessment_id,'config_fingerprint':config_fingerprint,
        'evaluation_id':evaluation_id,'call':manifest['call'],'scope':manifest.get('scope'),
        'document_identity':_identity(manifest),'applicant_profile':applicant_profile,'profile_fingerprint':profile_hash,
        'models':{'evaluator':manifest.get('model'),'verifier':verifier_model,'assessment':assessment_model},
        'status':'running','requirements':[],'created_at':_now()}
    saved_by_fp={x.get('requirement_fingerprint'):x for x in initial.get('requirements',[])}
    pending=[]
    for req in requirements:
        fp=requirement_fingerprints[req['id']];vr=selected_verifications.get(req['id'])
        saved=saved_by_fp.get(fp)
        if saved and saved.get('outcome',{}).get('technical_status')=='completed' and saved.get('verification_fingerprint')==(vr or {}).get('requirement_fingerprint'):
            continue
        pending.append((req,fp,vr))
    compliance_provider=provider_factory(assessment_model) if provider_factory and pending else None
    model_identity=None
    compliance_model_name=MODELS.get(assessment_model,assessment_model)
    if pending and compliance_provider is None:
        compliance_provider,compliance_model_name,model_identity=_provider(assessment_model)
        if assessment_identity and _model_signature(model_identity)!=_model_signature(assessment_identity):
            raise RuntimeError('La identidad efectiva del modelo de cumplimiento cambió antes de la inferencia.')
    elif compliance_provider is not None:
        model_identity=getattr(compliance_provider,'model_identity',None)
    for index,(req,fp,vr) in enumerate(pending,1):
        if on_event:on_event({'event':'evaluating_compliance','status':'running','details':{
            'call_id':str(call_id),'requirement_id':req.get('id'),'completed':index-1,'total':len(pending)}})
        if req.get('kind') not in {'requirement','condition'}:continue
        row={'requirement':req,'requirement_fingerprint':fp,'verification':vr,
            'verification_fingerprint':(vr or {}).get('requirement_fingerprint'),'outcome':None}
        if not vr or vr.get('technical_status')!='completed' or not vr.get('policy_accepted'):
            row['outcome']={'status':'unknown','justification':'El requisito no cuenta con verificación documental supported.','profile_facts_used':[],'additional_information_needed':['Revisar o verificar el requisito documental.']}
        else:
            refs=[{'evidence_id':eid,'text':evidence[eid].get('text'),'context_text':evidence[eid].get('context_text')} for eid in req.get('evidence_ids',[]) if eid in evidence]
            payload={'applicant_profile':applicant_profile,'requirement':{k:req.get(k) for k in ('statement','obligation','conditions','exceptions')},'evidence':refs}
            try:
                answer,technical=_generate(compliance_provider,compliance_model_name,payload,ASSESS_SCHEMA,max_tokens=384,
                    system='Contrasta únicamente este requisito verificado con los hechos explícitos del perfil. No infieras datos ausentes ni hagas búsquedas. Respeta condiciones, alternativas y excepciones. Devuelve unknown si falta información.')
                if answer.get('status') not in {'met','not_met','unknown','not_applicable'}:
                    raise ValueError('Estado de cumplimiento no admitido.')
                if answer.get('applicability') not in {'applicable','not_applicable','unknown'}:
                    raise ValueError('Aplicabilidad no admitida.')
                if answer.get('condition_status') not in {'satisfied','not_satisfied','unresolved','not_applicable'}:
                    raise ValueError('Estado de condición no admitido.')
                if any(not isinstance(answer.get(k),list) or any(not isinstance(v,str) for v in answer[k])
                    for k in ('profile_facts_used','additional_information_needed')):
                    raise ValueError('facts_used e additional_information_needed deben ser listas de textos.')
                model_identity=model_identity or technical.get('effective_model')
                row['outcome']={**answer,'technical_status':'completed','technical':technical,
                    'model_identity':model_identity,'model_name':compliance_model_name,'contract_version':ASSESS_VERSION}
            except Exception as exc:
                row['outcome']={'status':'unknown','justification':f'Error técnico de evaluación: {type(exc).__name__}: {exc}',
                    'profile_facts_used':[],'additional_information_needed':[],'technical_status':'error'}
        initial['requirements']=[x for x in initial.get('requirements',[]) if x.get('requirement_fingerprint')!=fp]
        initial['requirements'].append(row);store.save_assessment(assessment_id,initial)
        if on_event:on_event({'event':'evaluating_compliance','status':'completed' if row.get('outcome',{}).get('technical_status')!='error' else 'error',
            'details':{'call_id':str(call_id),'requirement_id':req.get('id'),'completed':index,'total':len(pending)}})
    open_coverage=(result.get('status')!='completed' or bool(result.get('pending_questions') or result.get('coverage_limitations')) or
        result.get('coverage_status')!='sufficient')
    initial['conclusion']=consolidate(initial['requirements'],coverage_open=open_coverage,
        scope=manifest.get('scope','focused'),inventory_sufficient=result.get('inventory_sufficient',False),
        contradictions=result.get('contradictions',[]))
    has_errors=any(x.get('outcome',{}).get('technical_status')=='error' for x in initial['requirements'])
    initial['status']='partial' if has_errors else 'completed';initial['updated_at']=_now();store.save_assessment(assessment_id,initial)
    initial['reused']=False
    return initial

def investigate_followup(evaluation_id,question,*,model='qwen',max_iterations=12,
        agent002_output=DEFAULT_AGENT002,output=DEFAULT_OUTPUT,corpus=DEFAULT_CORPUS):
    """Ejecuta como máximo una ronda documental focalizada vinculada a una evaluación AGENT-002."""
    if not isinstance(question,str) or not question.strip():raise ValueError('question no puede estar vacía.')
    if not 1<=max_iterations<=100:raise ValueError('max_iterations debe estar entre 1 y 100.')
    parent,manifest,_,_=_files(evaluation_id,agent002_output,output);_check_identity(corpus,manifest)
    store=Agent003Store(output);current=store.followup(evaluation_id)
    question=question.strip();fingerprint=_fingerprint({'question':question,'parent':evaluation_id})
    if current and current.get('fingerprint')!=fingerprint:
        raise ValueError('Esta evaluación ya consumió su única ronda adicional con otra cuestión.')
    followup_id=current.get('evaluation_id') if current else 'followup-'+fingerprint[:24]
    record=current or {'parent_evaluation_id':evaluation_id,'evaluation_id':followup_id,
        'question':question,'fingerprint':fingerprint,'status':'running','created_at':_now()}
    store.save_followup(evaluation_id,record)
    from ..agent002.service import evaluate_call
    result=(current.get('result') if current and current.get('result',{}).get('status')=='completed' else
        evaluate_call(manifest['call']['identifier'],question,source=manifest['call']['source'],
            model=model,max_iterations=max_iterations,evaluation_id=followup_id,corpus=corpus,output=agent002_output))
    follow_manifest=EvaluationStore(agent002_output).manifest(followup_id)
    if _identity(follow_manifest)!=_identity(manifest):
        record.update(status='identity_mismatch',result=result,updated_at=_now());store.save_followup(evaluation_id,record)
        raise ValueError('La investigación adicional utilizó otra identidad documental; no se integraron sus hallazgos.')
    overlay={'parent_evaluation_id':evaluation_id,'followup_evaluation_id':followup_id,
        'document_identity':_identity(manifest),'status':result.get('status'),'findings':[],
        'contradictions':result.get('contradictions',[]),'created_at':_now()}
    if result.get('status')=='completed':
        for finding in result.get('findings',[]):
            mapped={**finding,'source_evaluation_id':followup_id,
                'original_evidence_ids':list(finding.get('evidence_ids',[])),
                'evidence_ids':[f'{followup_id}::{eid}' for eid in finding.get('evidence_ids',[])],
                'id':f"FUP-{fingerprint[:8]}-{finding.get('id')}"}
            overlay['findings'].append(mapped)
    store.save_overlay(evaluation_id,overlay)
    record.update(status=result.get('status'),result=result,updated_at=_now());store.save_followup(evaluation_id,record)
    return result
