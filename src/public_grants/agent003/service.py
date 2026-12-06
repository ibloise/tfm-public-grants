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
    'justification':{'type':'string'},'profile_facts_used':{'type':'array','items':{'type':'string'}},
    'additional_information_needed':{'type':'array','items':{'type':'string'}},
    'condition_unresolved':{'type':'boolean'},'unresolved_alternatives':{'type':'boolean'}},
    'required':['status','justification','profile_facts_used','additional_information_needed','condition_unresolved','unresolved_alternatives']}

def _now():return datetime.now(timezone.utc).isoformat()
def _fingerprint(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def _identity(manifest):return (manifest.get('document_identity') or {}).get('fingerprint')
def _check_identity(corpus,manifest):
    current=_document_identity(corpus,manifest['call']['source'],manifest['call']['identifier'])
    if current.get('fingerprint')!=_identity(manifest):
        raise ValueError('La identidad documental actual no coincide con AGENT-002. Se conservan los resultados históricos; investigue y verifique la versión nueva por separado.')
def _files(evaluation_id,agent002_output):
    store=EvaluationStore(agent002_output);manifest=store.manifest(evaluation_id);result=store.result(evaluation_id)
    if not result:raise ValueError('La investigación documental aún no tiene resultado final.')
    evidence={x['evidence_id']:x for x in store.evidences(evaluation_id)}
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
    return exp_002_lite._ensure_local_model_loaded(model,OllamaProvider())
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
        agent002_output=DEFAULT_AGENT002,output=DEFAULT_OUTPUT,corpus=DEFAULT_CORPUS):
    """Verifica hallazgos AGENT-002. Nunca recibe datos del solicitante."""
    a2,manifest,result,evidence=_files(evaluation_id,agent002_output)
    _check_identity(corpus,manifest)
    store=Agent003Store(output);items=store.verifications(evaluation_id);identity=_identity(manifest)
    existing={(x.get('requirement_fingerprint'),x.get('document_identity'),x.get('model'),x.get('contract_version')):x for x in items}
    model_name=MODELS.get(model,model)
    requirements=[x for x in result.get('findings',[]) if x.get('kind') in {'requirement','condition','exception'} and x.get('evidence_ids')]
    needs_call=any(not any(x.get('requirement_fingerprint')==_fingerprint({k:req.get(k) for k in
        ('statement','kind','obligation','conditions','exceptions','evidence_ids')}) and
        x.get('document_identity')==identity and x.get('model')==model and x.get('contract_version')==VERIFY_VERSION and
        x.get('technical_status')=='completed' for x in items) for req in requirements)
    provider,model_name,model_identity=_provider(model,provider) if needs_call else (provider,model_name,None)
    for requirement in result.get('findings',[]):
        ids=requirement.get('evidence_ids') or []
        if requirement.get('kind') not in {'requirement','condition','exception'} or not ids:continue
        if any(eid not in evidence for eid in ids):continue
        fingerprint=_fingerprint({k:requirement.get(k) for k in ('statement','kind','obligation','conditions','exceptions','evidence_ids')})
        key=(fingerprint,identity,model,VERIFY_VERSION)
        if key in existing and existing[key].get('technical_status')=='completed':continue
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
        items.append(row);store.save_verifications(evaluation_id,items)
        print(f"Verificación {requirement['id']} · {row['technical_status']} · {row.get('global_status',row.get('error'))}")
    return {'evaluation_id':evaluation_id,'document_identity':identity,'items':items,
        'status':'completed' if all(x.get('technical_status')=='completed' for x in items) else 'partial'}

def assess_eligibility(call_id,applicant_profile,*,source=None,evaluation_id=None,
        evaluator_model='qwen',verifier_model='luna',assessment_model='qwen',
        agent002_output=DEFAULT_AGENT002,output=DEFAULT_OUTPUT,provider_factory=None,corpus=DEFAULT_CORPUS,
        objective='Investigar requisitos de elegibilidad',allow_research=False,max_iterations=12):
    """Contrasta perfil y requisitos; investigación y verificación se ejecutan por separado."""
    if not isinstance(applicant_profile,dict):raise ValueError('applicant_profile debe ser un objeto JSON.')
    a2_store=EvaluationStore(agent002_output)
    if not evaluation_id:
        candidates=[]
        for item in a2_store.list():
            call=item.get('call',{})
            if str(call.get('identifier'))==str(call_id) and (not source or call.get('source')==source) and item.get('objective')==objective:
                candidates.append(item)
        if candidates:evaluation_id=candidates[0]['evaluation_id']
        elif allow_research:
            from ..agent002.service import evaluate_call
            research=evaluate_call(call_id,objective,source=source,model=evaluator_model,max_iterations=max_iterations,
                corpus=corpus,output=agent002_output)
            if research.get('status')!='completed':raise RuntimeError(f"La investigación documental finalizó como {research.get('status')}.")
            evaluation_id=research['evaluation_id']
        else:raise ValueError('No existe una investigación AGENT-002 compatible; proporcione evaluation_id o allow_research=True.')
    _,manifest,result,evidence=_files(evaluation_id,agent002_output)
    _check_identity(corpus,manifest)
    if str(manifest.get('call',{}).get('identifier'))!=str(call_id):raise ValueError('La evaluación documental corresponde a otra convocatoria.')
    store=Agent003Store(output);assessment_id='assessment-'+_fingerprint({'evaluation_id':evaluation_id,'profile':applicant_profile,'model':assessment_model})[:20]
    previous=store.assessment(assessment_id)
    if previous:return previous
    verify_provider=provider_factory(verifier_model) if provider_factory else None
    verification=verify_evaluation(evaluation_id,model=verifier_model,provider=verify_provider,
        agent002_output=agent002_output,output=output,corpus=corpus)
    verification_items=[x for x in verification['items'] if x.get('document_identity')==_identity(manifest)]
    by_id={x.get('requirement_id'):x for x in verification_items}
    profile_hash=_fingerprint(applicant_profile)
    initial={'assessment_id':assessment_id,'evaluation_id':evaluation_id,'call':manifest['call'],
        'document_identity':_identity(manifest),'applicant_profile':applicant_profile,'profile_fingerprint':profile_hash,
        'model':assessment_model,'status':'running','requirements':[],'created_at':_now()}
    store.save_assessment(assessment_id,initial)
    compliance_provider=provider_factory(assessment_model) if provider_factory else None
    for req in result.get('findings',[]):
        if req.get('kind') not in {'requirement','condition'}:continue
        vr=by_id.get(req.get('id'))
        row={'requirement':req,'verification':vr,'outcome':None}
        if not vr or vr.get('technical_status')!='completed' or not vr.get('policy_accepted'):
            row['outcome']={'status':'unknown','justification':'El requisito no cuenta con verificación documental supported.','profile_facts_used':[],'additional_information_needed':['Revisar o verificar el requisito documental.']}
        else:
            refs=[{'evidence_id':eid,'text':evidence[eid].get('text'),'context_text':evidence[eid].get('context_text')} for eid in req.get('evidence_ids',[]) if eid in evidence]
            payload={'applicant_profile':applicant_profile,'requirement':{k:req.get(k) for k in ('statement','obligation','conditions','exceptions')},'evidence':refs}
            try:
                p,m,identity=_provider(assessment_model,compliance_provider)
                answer,technical=_generate(p,m,payload,ASSESS_SCHEMA,max_tokens=384,
                    system='Contrasta únicamente este requisito verificado con los hechos explícitos del perfil. No infieras datos ausentes ni hagas búsquedas. Respeta condiciones, alternativas y excepciones. Devuelve unknown si falta información.')
                if answer.get('status') not in {'met','not_met','unknown','not_applicable'}:
                    raise ValueError('Estado de cumplimiento no admitido.')
                if any(not isinstance(answer.get(k),list) or any(not isinstance(v,str) for v in answer[k])
                    for k in ('profile_facts_used','additional_information_needed')):
                    raise ValueError('facts_used e additional_information_needed deben ser listas de textos.')
                row['outcome']={**answer,'technical_status':'completed','technical':technical}
            except Exception as exc:
                row['outcome']={'status':'unknown','justification':f'Error técnico de evaluación: {type(exc).__name__}: {exc}',
                    'profile_facts_used':[],'additional_information_needed':[],'technical_status':'error'}
        initial['requirements'].append(row);store.save_assessment(assessment_id,initial)
    open_coverage=result.get('status')!='completed' or bool(result.get('pending_questions') or result.get('coverage_limitations'))
    initial['conclusion']=consolidate(initial['requirements'],coverage_open=open_coverage)
    initial['status']='completed';initial['updated_at']=_now();store.save_assessment(assessment_id,initial)
    return initial

def investigate_followup(evaluation_id,question,*,model='qwen',max_iterations=12,
        agent002_output=DEFAULT_AGENT002,output=DEFAULT_OUTPUT,corpus=DEFAULT_CORPUS):
    """Ejecuta como máximo una ronda documental focalizada vinculada a una evaluación AGENT-002."""
    if not isinstance(question,str) or not question.strip():raise ValueError('question no puede estar vacía.')
    if not 1<=max_iterations<=100:raise ValueError('max_iterations debe estar entre 1 y 100.')
    parent,manifest,_,_=_files(evaluation_id,agent002_output);_check_identity(corpus,manifest)
    store=Agent003Store(output);current=store.followup(evaluation_id)
    question=question.strip();fingerprint=_fingerprint({'question':question,'parent':evaluation_id})
    if current and current.get('fingerprint')!=fingerprint:
        raise ValueError('Esta evaluación ya consumió su única ronda adicional con otra cuestión.')
    if current and current.get('result',{}).get('status')=='completed':return current['result']
    followup_id=current.get('evaluation_id') if current else 'followup-'+fingerprint[:24]
    record=current or {'parent_evaluation_id':evaluation_id,'evaluation_id':followup_id,
        'question':question,'fingerprint':fingerprint,'status':'running','created_at':_now()}
    store.save_followup(evaluation_id,record)
    from ..agent002.service import evaluate_call
    result=evaluate_call(manifest['call']['identifier'],question,source=manifest['call']['source'],
        model=model,max_iterations=max_iterations,evaluation_id=followup_id,corpus=corpus,output=agent002_output)
    record.update(status=result.get('status'),result=result,updated_at=_now());store.save_followup(evaluation_id,record)
    return result
