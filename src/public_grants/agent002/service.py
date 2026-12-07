"""Construcción segura del runtime e interfaz reutilizable de AGENT-002."""
from __future__ import annotations
from datetime import datetime,timezone
import hashlib,json,sys,uuid
from pathlib import Path

from ..agent001.classification import CallRepository
from ..call_context import CallContext
from ..llm import OllamaProvider
from ..rag.hybrid import HybridRetriever
from ..rag.index import RAGIndex
from ..rag.retrieval import LexicalRetriever
from ..rag.vector import VectorRetriever
from .evaluator import EvaluationController
from .persistence import EvaluationStore
from .tools import EvaluationTools

ROOT=Path(__file__).resolve().parents[3]
DEFAULT_CORPUS=ROOT/'corpus_exp001'
DEFAULT_OUTPUT=ROOT/'reports/agent-002'
MODELS={'qwen':'qwen3.5:9b','ministral':'ministral-3:8b'}
EVALUATOR_VERSION='agent-002-v1'


def _now():return datetime.now(timezone.utc).isoformat()


def _resolve_call(corpus,call_id,source=None):
    repository=CallRepository(corpus)
    if source:
        call=repository.get(source,str(call_id))
        if not call:raise KeyError(f'No existe la convocatoria {source}/{call_id}.')
        return call
    found=[call for call in repository.calls() if str(call.get('identifier'))==str(call_id)]
    if not found:raise KeyError(f'No existe la convocatoria {call_id}.')
    if len(found)>1:raise ValueError(f'call_id {call_id} es ambiguo; indique source.')
    call=repository.get(found[0]['source'],str(call_id))
    if not call:raise KeyError(f'No se pudo recuperar la convocatoria {call_id}.')
    return call


def _document_identity(corpus,source,call_id):
    rag=RAGIndex(corpus,read_only=True)
    with rag.connect() as db:
        generations={row['key']:row['value'] for row in db.execute(
            "SELECT key,value FROM rag_meta WHERE key IN ('chunk_generation','catalog_generation')")}
        documents=[dict(row) for row in db.execute('''SELECT DISTINCT d.document_id,d.representation_type,
            d.representation_sha256,r.capture_id,r.relation,r.provenance_json
            FROM indexed_documents d JOIN document_relations r ON r.indexed_document_id=d.document_id
            WHERE r.source=? AND r.source_id=? ORDER BY d.document_id,r.capture_id''',(source,str(call_id)))]
    identity={'chunk_generation':generations.get('chunk_generation'),
        'catalog_generation':generations.get('catalog_generation'),
        'documents':[{'document_id':x['document_id'],'representation_type':x['representation_type'],
            'representation_sha256':x['representation_sha256'],'capture_id':x['capture_id'],
            'relation':x['relation']} for x in documents]}
    identity['fingerprint']=hashlib.sha256(json.dumps(identity,sort_keys=True,
        ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return identity


def _make_retriever(corpus):
    from ..agent001.search import _default_embedder
    embedder=_default_embedder(corpus)
    profile_id=embedder.describe().profile_id
    lexical=LexicalRetriever(corpus,read_only=True)
    vector=VectorRetriever(corpus,profile_id,embedder,read_only=True)
    return HybridRetriever(lexical,vector)


def _initialize_model(model,provider):
    provider.unload_other_models(model)
    scripts=ROOT/'scripts'
    if str(scripts) not in sys.path:sys.path.insert(0,str(scripts))
    import exp_002_lite
    return exp_002_lite._ensure_local_model_loaded(model,provider)


def _new_id(call_id):
    safe=''.join(char if char.isalnum() or char in '-_' else '-' for char in str(call_id))[:48].strip('-_') or 'call'
    return f'{safe}-{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")}-{uuid.uuid4().hex[:8]}'


def evaluate_call(call_id:str,objective:str,*,source:str|None=None,model:str|None=None,
                  max_iterations:int=12,evaluation_id:str|None=None,corpus=DEFAULT_CORPUS,
                  output=DEFAULT_OUTPUT,scope='focused',on_event=None):
    """Investiga una convocatoria con evidencia RAG; no determina elegibilidad final."""
    if not isinstance(objective,str) or not objective.strip():raise ValueError('objective no puede estar vacío.')
    if scope not in {'focused','eligibility'}:raise ValueError('scope debe ser focused o eligibility.')
    if not isinstance(max_iterations,int) or isinstance(max_iterations,bool) or not 1<=max_iterations<=100:raise ValueError('max_iterations debe estar entre 1 y 100.')
    corpus=Path(corpus).resolve();store=EvaluationStore(output)
    existing=None
    if evaluation_id and store.path(evaluation_id).exists():
        existing=store.manifest(evaluation_id)
        if existing.get('objective')!=objective.strip() or str(existing.get('call',{}).get('identifier'))!=str(call_id):
            raise ValueError('evaluation_id ya pertenece a otro objetivo o convocatoria.')
        if existing.get('scope','focused')!=scope:raise ValueError('evaluation_id tiene otro alcance documental.')
        if source and existing.get('call',{}).get('source')!=source:raise ValueError('La fuente no coincide con la evaluación existente.')
        if existing.get('status') in {'completed','failed'}:
            return store.result(evaluation_id)
        call=_resolve_call(corpus,call_id,existing.get('call',{}).get('source'))
        model_key=model or existing.get('model','qwen')
    else:
        call=_resolve_call(corpus,call_id,source)
        model_key=model or 'qwen'
    if not isinstance(model_key,str) or not model_key.strip():raise ValueError('model no puede estar vacío.')
    model_name=MODELS.get(model_key,model_key)
    context=CallContext.from_mapping(call.get('call_context')) or CallContext(call['source'],str(call_id),title=call.get('title'))
    if existing is None:
        evaluation_id=evaluation_id or _new_id(call_id)
        doc_identity=_document_identity(corpus,call['source'],call_id)
        manifest={'schema_version':'agent-002-evaluation-v1','evaluator_version':EVALUATOR_VERSION,
            'evaluation_id':evaluation_id,
            'call':{'source':call['source'],'identifier':str(call_id),'title':call.get('title')},
            'call_context':context.to_dict(),'objective':objective.strip(),'scope':scope,'model':model_key,
            'status':'initializing','max_iterations':max_iterations,'iterations':0,
            'document_identity':doc_identity,'created_at':_now(),'updated_at':_now()}
        memory={'evaluation_id':evaluation_id,'call_id':str(call_id),'objective':objective.strip(),
            'findings':[],'pending_questions':[],'contradictions':[],'coverage_limitations':[],'coverage_status':'unknown',
            'updated_at':_now()}
        store.create(evaluation_id,manifest,memory)
    else:
        manifest=existing;memory=store.memory(evaluation_id)
        if _document_identity(corpus,call['source'],call_id)['fingerprint'] != existing.get('document_identity',{}).get('fingerprint'):
            raise ValueError('Cambió la identidad documental. La evaluación histórica se conserva; inicie una nueva evaluación o realice una revisión explícita.')
    prior_actions=store.actions(evaluation_id)
    limit=max(max_iterations,manifest.get('max_iterations',max_iterations))
    if len(prior_actions)>=limit:
        prior_result=store.result(evaluation_id)
        if prior_result:return prior_result
        manifest.update(status='partial',iterations=len(prior_actions),updated_at=_now())
        result={'evaluation_id':evaluation_id,'call':manifest['call'],'objective':manifest['objective'],
            'scope':manifest.get('scope','focused'),'model':manifest['model'],'status':'partial','conclusion':f'Se alcanzó el límite de {limit} iteraciones.',
            'coverage_status':memory.get('coverage_status','unknown'),
            'findings':memory.get('findings',[]),'pending_questions':memory.get('pending_questions',[]),
            'contradictions':memory.get('contradictions',[]),'coverage_limitations':memory.get('coverage_limitations',[]),
            'evidence_ids':[x.get('evidence_id') for x in store.evidences(evaluation_id)],
            'metrics':{'iterations':len(prior_actions)},'updated_at':_now()}
        store.save_result(evaluation_id,result);store.save_manifest(evaluation_id,manifest);return result
    provider=OllamaProvider()
    try:
        identity=_initialize_model(model_name,provider)
        expected=manifest.get('model_identity') if existing is not None else None
        if expected and expected!=identity:
            raise ValueError('La identidad del modelo cambió desde la ejecución anterior; inicie una evaluación nueva para conservar trazabilidad.')
        retriever=_make_retriever(corpus)
    except Exception as exc:
        manifest.update(status='interrupted',updated_at=_now(),operational_error={'type':type(exc).__name__,'message':str(exc)})
        result={'evaluation_id':evaluation_id,'call':manifest['call'],'objective':manifest['objective'],
            'scope':manifest.get('scope','focused'),'model':model_key,'status':'interrupted','conclusion':f'No se pudo inicializar el evaluador: {type(exc).__name__}: {exc}',
            'coverage_status':memory.get('coverage_status','unknown'),
            'findings':memory.get('findings',[]),'pending_questions':memory.get('pending_questions',[]),
            'contradictions':memory.get('contradictions',[]),'coverage_limitations':memory.get('coverage_limitations',[]),
            'evidence_ids':[x.get('evidence_id') for x in store.evidences(evaluation_id)],
            'metrics':{'iterations':len(prior_actions)},'updated_at':_now()}
        store.save_result(evaluation_id,result);store.save_manifest(evaluation_id,manifest);return result
    manifest['status']='running';manifest['model_identity']=identity;manifest['max_iterations']=limit
    store.save_manifest(evaluation_id,manifest)
    tools=EvaluationTools(corpus=corpus,store=store,evaluation_id=evaluation_id,
        source=call['source'],call_id=call_id,call_context=context,retriever=retriever,memory=memory,
        objective=objective.strip(),context_window=8192,max_generation_tokens=1200)
    controller=EvaluationController(store=store,evaluation_id=evaluation_id,manifest=manifest,
        memory=memory,tools=tools,provider=provider,model=model_name,model_identity=identity,on_event=on_event)
    return controller.run(limit)


def resume_evaluation(evaluation_id,*,max_iterations=None,corpus=DEFAULT_CORPUS,output=DEFAULT_OUTPUT):
    store=EvaluationStore(output);manifest=store.manifest(evaluation_id)
    if manifest.get('status')=='completed':return store.result(evaluation_id)
    return evaluate_call(manifest['call']['identifier'],manifest['objective'],
        source=manifest['call']['source'],model=manifest.get('model'),
        max_iterations=max_iterations or manifest.get('max_iterations',12),
        evaluation_id=evaluation_id,corpus=corpus,output=output,scope=manifest.get('scope','focused'))
