"""Contratos compartidos de verificación documental y cumplimiento."""
from __future__ import annotations

import json
from ..llm import GenerationRequest, generation_preflight

VERIFY_VERSION='agent-003-requirement-verifier-v1'
ASSESS_VERSION='agent-003-compliance-v1'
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

def global_status(result):
    values=[result['grounding'],result['interpretation'],result['applicability']]
    if 'unsupported' in values:return 'unsupported'
    if 'uncertain' in values:return 'indeterminate'
    if 'partial' in values:return 'partially_supported'
    return 'supported'

def generate_json(provider,model,prompt,schema,*,context_window=8192,max_tokens=500,system='',prompt_id='agent-003-v1'):
    request=GenerationRequest(model=model,messages=[{'role':'system','content':system},
        {'role':'user','content':json.dumps(prompt,ensure_ascii=False)}],json_schema=schema,
        parameters={'temperature':0,'seed':42,'think':False},prompt_id=prompt_id,
        context_window=context_window,max_tokens=max_tokens)
    preflight=generation_preflight(request)
    if not preflight['fits']:raise ValueError(f'Contexto excedido: {preflight["message_tokens_estimated"]} tokens estimados.')
    result=provider.generate(request)
    if result.error:raise RuntimeError(f'{result.error.get("type")}: {result.error.get("message")}')
    try:payload=json.loads(result.response)
    except ValueError as exc:raise ValueError('Respuesta del modelo no es JSON válido.') from exc
    return payload,{'input_tokens':result.input_tokens,'output_tokens':result.output_tokens,
        'latency_ms':result.total_ms,'finish_reason':result.finish_reason,
        'effective_model':result.effective_model,'effective_parameters':result.effective_parameters}
