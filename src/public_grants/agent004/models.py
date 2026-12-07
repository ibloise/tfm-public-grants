"""Contrato limitado de acciones del agente conversacional."""
from __future__ import annotations

ACTION_NAMES=('search_calls','get_call','select_call','investigate_call','assess_call','read_profile',
              'update_profile','read_previous_result','respond')
ACTION_SCHEMA={'type':'object','additionalProperties':False,'properties':{
    'action':{'type':'string','enum':list(ACTION_NAMES)},'arguments':{'type':'object'}},
    'required':['action','arguments']}

class ActionValidationError(ValueError):pass

def validate_action(value):
    if not isinstance(value,dict) or value.get('action') not in ACTION_NAMES:
        raise ActionValidationError('La respuesta debe seleccionar una herramienta admitida.')
    action=value['action'];args=value.get('arguments',{})
    if not isinstance(args,dict):raise ActionValidationError('arguments debe ser un objeto JSON.')
    if action=='search_calls':
        query=args.get('query');top=args.get('top_k',5);filters=args.get('filters') or {}
        profile=args.get('index_profile')
        if not isinstance(query,str) or not query.strip():raise ActionValidationError('search_calls requiere query.')
        if not isinstance(top,int) or isinstance(top,bool) or not 1<=top<=10:raise ActionValidationError('top_k debe estar entre 1 y 10.')
        if not isinstance(filters,dict):raise ActionValidationError('filters debe ser un objeto.')
        if profile is not None and (not isinstance(profile,str) or not profile.strip()):raise ActionValidationError('index_profile debe ser texto.')
        args={'query':query.strip(),'top_k':top,'filters':filters}
        if profile is not None:args['index_profile']=profile.strip()
    elif action in {'get_call','select_call','assess_call'}:
        source=args.get('source');call_id=args.get('call_id')
        if not isinstance(source,str) or not source or not isinstance(call_id,str) or not call_id:
            raise ActionValidationError(f'{action} requiere source y call_id.')
        args={'source':source,'call_id':call_id}
    elif action=='investigate_call':
        source=args.get('source');call_id=args.get('call_id');objective=args.get('objective')
        if not all(isinstance(x,str) and x.strip() for x in (source,call_id,objective)):
            raise ActionValidationError('investigate_call requiere source, call_id y objective.')
        args={'source':source,'call_id':call_id,'objective':objective.strip()}
    elif action=='update_profile':
        changes=args.get('changes')
        if not isinstance(changes,list) or not changes:raise ActionValidationError('update_profile requiere changes como lista no vacía.')
        args={'changes':changes}
    elif action=='read_previous_result':
        result_id=args.get('result_id')
        if not isinstance(result_id,str) or not result_id:raise ActionValidationError('read_previous_result requiere result_id.')
        args={'result_id':result_id}
        for key in ('requirement_id','evidence_id','evaluation_id'):
            value=args.get(key)
            if value is not None:
                if not isinstance(value,str) or not value:raise ActionValidationError(f'{key} debe ser texto no vacío.')
                args[key]=value
    elif action=='respond':
        answer=args.get('answer');refs=args.get('references',[])
        questions=args.get('pending_questions',[])
        if not isinstance(answer,str) or not answer.strip():raise ActionValidationError('respond requiere answer.')
        if not isinstance(refs,list) or any(not isinstance(x,dict) for x in refs):raise ActionValidationError('references debe ser una lista de objetos.')
        if not isinstance(questions,list) or any(not isinstance(x,str) for x in questions):raise ActionValidationError('pending_questions debe ser una lista de textos.')
        args={'answer':answer.strip(),'references':refs,'pending_questions':questions}
    else:
        if args:raise ActionValidationError(f'{action} no acepta argumentos.')
        args={}
    return {'action':action,'arguments':args}
