"""Servicio de chat reutilizable, desacoplado de la CLI y de Streamlit."""
from __future__ import annotations
import os,sys,uuid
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

def _chat_unlocked(message:str,*,conversation_id:str|None=None,orchestrator_model:str|None=None,
        max_iterations:int=10,corpus=DEFAULT_CORPUS,output=DEFAULT_OUTPUT,
        agent002_output=DEFAULT_A2,agent003_output=DEFAULT_A3,
        evaluator_model='qwen',verifier_model='luna',assessment_model='qwen',
        provider=None,search_function=None,search_profiles=None,on_event=None,context_window=8192,retry=False):
    """Procesa un turno conversacional persistente con herramientas limitadas."""
    if not isinstance(message,str) or (not message.strip() and not retry):raise ValueError('message no puede estar vacío.')
    if not isinstance(max_iterations,int) or isinstance(max_iterations,bool) or not 1<=max_iterations<=50:
        raise ValueError('max_iterations debe estar entre 1 y 50.')
    model=orchestrator_model or os.getenv('AGENT004_ORCHESTRATOR_MODEL','qwen')
    store=ConversationStore(output)
    if conversation_id is None:data=store.create()
    else:data=store.load(conversation_id)
    # Inicializa el proveedor antes de persistir el envío: un fallo al resolver proveedor
    # no deja un turno huérfano ni obliga a duplicar el mensaje al reintentar.
    p,model_name,identity,prepare=_provider(model,provider)
    if retry:
        current=store.load(data['conversation_id']);turns=current.get('turns',[])
        last=next((x for x in reversed(turns) if x.get('status') in {'failed','partial','interrupted'}),None)
        if not last:raise ValueError('No hay un turno fallido o interrumpido que reintentar.')
        user=next((x for x in current['messages'] if x.get('message_id')==last.get('user_message_id')),None)
        if not user:raise ValueError('No se encuentra el mensaje de usuario del turno a reintentar.')
        message=user['content']
    else:
        user=store.append_message(data['conversation_id'],'user',message.strip())
    turn_id=uuid.uuid4().hex[:12]
    current=store.load(data['conversation_id'])
    current['turn_status']='pending'
    current.setdefault('turns',[]).append({'turn_id':turn_id,'user_message_id':user['message_id'],
        'status':'pending','created_at':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat()})
    store.save(data['conversation_id'],current)
    profiles=None
    profiles=set(search_profiles) if search_profiles is not None else None
    if profiles is None:
        try:profiles={row['profile'] for row in CallSearchIndex(corpus).profiles()}
        except (OSError,ValueError):profiles=set()
    tools=ConversationTools(store=store,conversation_id=data['conversation_id'],corpus=corpus,
        agent002_output=agent002_output,agent003_output=agent003_output,orchestrator_model=model,
        evaluator_model=evaluator_model,verifier_model=verifier_model,assessment_model=assessment_model,
        search_profiles=profiles,on_event=on_event,search_function=search_function)
    controller=ChatController(store=store,conversation_id=data['conversation_id'],provider=p,model=model_name,
        model_identity=identity,tools=tools,context_window=context_window,max_iterations=max_iterations,
        prepare_model=prepare,turn_id=turn_id)
    result=controller.run(user['content'],user['message_id'])
    result['profile']=store.load(data['conversation_id'])['profile']
    result['profile_version']=result['profile'].get('version',0)
    return result

def chat(message:str,*,conversation_id:str|None=None,output=DEFAULT_OUTPUT,**kwargs):
    """Serializa turnos por conversación y evita carreras entre sesiones de interfaz."""
    store=ConversationStore(output)
    guard=store.lock(conversation_id) if conversation_id is not None else nullcontext()
    with guard:
        return _chat_unlocked(message,conversation_id=conversation_id,output=output,**kwargs)

def conversation(conversation_id,*,output=DEFAULT_OUTPUT):return ConversationStore(output).load(conversation_id)
def conversations(*,output=DEFAULT_OUTPUT):return ConversationStore(output).list()
