"""Servicio de chat reutilizable, desacoplado de la CLI y de Streamlit."""
from __future__ import annotations
import os,sys,uuid,sqlite3
from contextlib import nullcontext
from pathlib import Path

from ..llm import OllamaProvider,CodexCLIProvider
from ..agent001.search import CallSearchIndex
from .controller import ChatController
from .persistence import ConversationStore
from .tools import ConversationTools

ROOT=Path(__file__).resolve().parents[3]
DEFAULT_CORPUS=ROOT/'corpus_exp001';DEFAULT_OUTPUT=ROOT/'reports/agent-004'
DEFAULT_A2=ROOT/'reports/agent-002';DEFAULT_A3=ROOT/'reports/agent-003'
MODELS={'qwen':'qwen3.5:9b','ministral':'ministral-3:8b','luna':'gpt-6-luna'}

def _provider(model,provider=None):
    if provider is not None:return provider,MODELS.get(model,model),None,None
    name=MODELS.get(model,model)
    if name=='gpt-6-luna':return CodexCLIProvider(model=name),name,{'model':name},None
    scripts=ROOT/'scripts'
    if str(scripts) not in sys.path:sys.path.insert(0,str(scripts))
    import exp_002_lite
    p=OllamaProvider()
    def prepare():
        p.unload_other_models(name)
        return exp_002_lite._ensure_local_model_loaded(name,p)
    identity=prepare()
    return p,name,identity,prepare

def available_search_profiles(corpus):
    try:profiles={row['profile'] for row in CallSearchIndex(corpus).profiles() if row.get('profile')}
    except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
        raise RuntimeError(f'No se pudieron leer los perfiles del índice de convocatorias: {exc}') from exc
    if not profiles:raise RuntimeError(f'No hay perfiles de búsqueda disponibles en {Path(corpus)}/call-search.sqlite3.')
    return profiles

def _chat_unlocked(message:str,*,conversation_id:str|None=None,orchestrator_model:str|None=None,
        max_iterations:int=10,corpus=DEFAULT_CORPUS,output=DEFAULT_OUTPUT,
        agent002_output=DEFAULT_A2,agent003_output=DEFAULT_A3,
        evaluator_model='qwen',verifier_model='luna',assessment_model='qwen',
        provider=None,search_function=None,search_profiles=None,default_search_profile=None,
        lock_search_profile=False,fallback_search_profile=None,allow_search_profile_fallback=False,
        on_event=None,context_window=8192,max_tokens=800,lexical_search_weight=1.0,
        semantic_search_weight=1.0,rrf_k=60,retry=False,retry_turn_id=None,
        existing_user_message_id=None,turn_id=None):
    """Procesa un turno conversacional persistente con herramientas limitadas."""
    if not isinstance(message,str) or (not message.strip() and not retry):raise ValueError('message no puede estar vacío.')
    if not isinstance(max_iterations,int) or isinstance(max_iterations,bool) or not 1<=max_iterations<=50:
        raise ValueError('max_iterations debe estar entre 1 y 50.')
    model=orchestrator_model or os.getenv('AGENT004_ORCHESTRATOR_MODEL','qwen')
    profiles=set(search_profiles) if search_profiles is not None else available_search_profiles(corpus)
    requested_profile=default_search_profile or 'baseline'
    effective_profile=requested_profile
    if requested_profile not in profiles:
        if allow_search_profile_fallback and fallback_search_profile in profiles:
            effective_profile=fallback_search_profile
        else:
            raise ValueError(f'Perfil de búsqueda solicitado {requested_profile!r} no disponible; disponibles={sorted(profiles)}. No se inició ningún modelo.')
    store=ConversationStore(output)
    if conversation_id is None:data=store.create()
    else:data=store.load(conversation_id)
    if retry:
        current=store.load(data['conversation_id']);turns=current.get('turns',[])
        if not retry_turn_id:raise ValueError('retry_turn_id es obligatorio para identificar el turno que se reintenta.')
        last=next((x for x in turns if x.get('turn_id')==retry_turn_id),None)
        if not last or last.get('status') not in {'failed','partial','interrupted','running','pending'}:
            raise ValueError('El turno indicado no existe o no está pendiente de reintento.')
        if last.get('status') in {'running','pending'}:
            last.update({'status':'interrupted','finished_at':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
                'error':{'type':'ProcessInterrupted','message':'El proceso anterior no finalizó el turno.'}})
            current['turn_status']='interrupted';store.save(data['conversation_id'],current)
        user=next((x for x in current['messages'] if x.get('message_id')==last.get('user_message_id')),None)
        if not user:raise ValueError('No se encuentra el mensaje de usuario del turno a reintentar.')
        message=user['content']
    else:
        user=next((x for x in data.get('messages',[]) if x.get('message_id')==existing_user_message_id),None) if existing_user_message_id else None
        if existing_user_message_id and (not user or user.get('role')!='user' or user.get('content')!=message.strip()):
            raise ValueError('existing_user_message_id no identifica el mensaje de usuario esperado.')
    # Inicializa el proveedor antes de persistir un mensaje nuevo; una inicialización fallida
    # deja el turno sin mensaje duplicado. El runner puede aportar un mensaje ya asociado.
    p,model_name,identity,prepare=_provider(model,provider)
    if not retry and user is None:user=store.append_message(data['conversation_id'],'user',message.strip())
    turn_id=turn_id or uuid.uuid4().hex[:12]
    current=store.load(data['conversation_id'])
    current['turn_status']='pending'
    current.setdefault('turns',[]).append({'turn_id':turn_id,'user_message_id':user['message_id'],
        'status':'pending','created_at':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat()})
    store.save(data['conversation_id'],current)
    tools=ConversationTools(store=store,conversation_id=data['conversation_id'],corpus=corpus,
        agent002_output=agent002_output,agent003_output=agent003_output,orchestrator_model=model,
        evaluator_model=evaluator_model,verifier_model=verifier_model,assessment_model=assessment_model,
        search_profiles=profiles,default_search_profile=effective_profile,
        requested_search_profile=requested_profile,
        lock_search_profile=lock_search_profile,on_event=on_event,search_function=search_function,
        lexical_search_weight=lexical_search_weight,semantic_search_weight=semantic_search_weight,rrf_k=rrf_k)
    controller=ChatController(store=store,conversation_id=data['conversation_id'],provider=p,model=model_name,
        model_identity=identity,tools=tools,context_window=context_window,max_iterations=max_iterations,
        max_tokens=max_tokens,prepare_model=prepare,turn_id=turn_id)
    try:result=controller.run(user['content'],user['message_id'])
    except Exception as exc:
        _persist_operational_failure(store,data['conversation_id'],turn_id,exc)
        raise
    result['profile']=store.load(data['conversation_id'])['profile']
    result['profile_version']=result['profile'].get('version',0)
    return result

def chat(message:str,*,conversation_id:str|None=None,output=DEFAULT_OUTPUT,**kwargs):
    """Serializa turnos por conversación y evita carreras entre sesiones de interfaz."""
    store=ConversationStore(output)
    guard=store.lock(conversation_id) if conversation_id is not None else nullcontext()
    with guard:
        return _chat_unlocked(message,conversation_id=conversation_id,output=output,**kwargs)

def _persist_operational_failure(store,conversation_id,turn_id,exc):
    data=store.load(conversation_id);turn=next((x for x in data.get('turns',[]) if x.get('turn_id')==turn_id),None)
    if turn and turn.get('status') in {'pending','running'}:
        turn.update({'status':'failed','finished_at':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
            'error':{'type':type(exc).__name__,'message':str(exc)}})
        data['turn_status']='failed';store.save(conversation_id,data)
    store.append_event(conversation_id,{'event':'turn','status':'failed','details':{
        'turn_id':turn_id,'error':{'type':type(exc).__name__,'message':str(exc)}}})

def conversation(conversation_id,*,output=DEFAULT_OUTPUT):return ConversationStore(output).load(conversation_id)
def conversations(*,output=DEFAULT_OUTPUT):return ConversationStore(output).list()
