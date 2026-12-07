"""Contexto compacto y clasificación abierta de convocatorias."""
from __future__ import annotations
from datetime import datetime, timezone
from contextlib import contextmanager
from html.parser import HTMLParser
import hashlib, json, re, sqlite3, time
from pathlib import Path
from typing import Any

from ..call_context import CallContext, resolve_call_context
from ..llm import GenerationRequest, generation_preflight

CLASSIFIER_VERSION='agent-001-v2'
FIELDS=('summary','topics','sectors','activities','target_entities','geographic_scope','participation_mode','funding_type')
CATEGORIES={
    'participation_mode':('individual','consortium','both','unknown'),
    'funding_type':('grant','loan','mixed','other','unknown'),
}
OUTPUT_SCHEMA={'type':'object','additionalProperties':False,'properties':{
    'summary':{'type':'string'},
    **{key:{'type':'array','items':{'type':'string'}} for key in FIELDS[1:6]},
    'participation_mode':{'type':'string','enum':list(CATEGORIES['participation_mode'])},
    'funding_type':{'type':'string','enum':list(CATEGORIES['funding_type'])},
},'required':list(FIELDS)}

class ClassificationSchemaError(ValueError): pass

class _Text(HTMLParser):
    def __init__(self): super().__init__(); self.parts=[]
    def handle_data(self,data):
        value=' '.join(data.split())
        if value: self.parts.append(value)

def _plain(value):
    if not isinstance(value,str): return ''
    parser=_Text()
    try: parser.feed(value); return re.sub(r'\s+',' ',' '.join(parser.parts)).strip()
    except Exception: return re.sub(r'<[^>]+>',' ',value).strip()

def _source_value(value):
    """Desenvuelve serializaciones habituales SEDIA sin inferir su significado."""
    if isinstance(value,list): return _source_value(value[0]) if value else None
    if isinstance(value,str):
        text=value.strip()
        if text.startswith(('[','{','"')):
            try: return _source_value(json.loads(text))
            except ValueError: pass
        return text or None
    return value

def _all_values(value):
    if isinstance(value,str):
        text=value.strip()
        if text.startswith('['):
            try:return _all_values(json.loads(text))
            except ValueError:pass
        return [value]
    if isinstance(value,list):return [item for child in value for item in _all_values(child)]
    return [] if value is None else [value]

def _find_target(value, identifier):
    if isinstance(value,dict):
        meta=value.get('metadata') if isinstance(value.get('metadata'),dict) else {}
        identifiers=[]
        for key in ('identifier','id','source_id','sourceId'):
            identifiers.extend(_all_values(value.get(key,meta.get(key))))
        if str(identifier) in {str(x) for x in identifiers if x is not None}: return value
        for child in value.values():
            found=_find_target(child,identifier)
            if found is not None: return found
    elif isinstance(value,list):
        for child in value:
            found=_find_target(child,identifier)
            if found is not None: return found
    return None

class CallRepository:
    """Lee capturas y fragmentos vinculados sin modificar las bases originales."""
    def __init__(self, corpus):
        self.root=Path(corpus).resolve(); self.path=self.root/'index.sqlite3'; self.rag=self.root/'rag'/'rag.sqlite3'
        if not self.path.is_file(): raise FileNotFoundError(self.path)
    @staticmethod
    def _open(path,readonly=True):
        if not path.is_file(): raise FileNotFoundError(path)
        uri=f'{path.as_uri()}?mode=ro' if readonly else str(path)
        db=sqlite3.connect(uri,uri=readonly); db.row_factory=sqlite3.Row
        if readonly: db.execute('PRAGMA query_only=ON')
        return db
    @staticmethod
    @contextmanager
    def _connect(path,readonly=True):
        db=CallRepository._open(path,readonly)
        try:yield db
        finally:db.close()
    def calls(self):
        with self._connect(self.path) as db:
            rows=db.execute('''SELECT c.source,c.source_id,c.acquisition_status,
              cap.id capture_id,cap.captured_at,cap.raw_json FROM calls c
              LEFT JOIN captures cap ON cap.id=(SELECT id FROM captures x WHERE x.source=c.source
                AND x.source_id=c.source_id ORDER BY x.captured_at DESC,x.id DESC LIMIT 1)
              ORDER BY c.source,c.source_id''').fetchall()
        result=[]
        for row in rows:
            raw=_json_or(row['raw_json'],{})
            record=_find_target(raw,row['source_id']) or raw
            data=self._official(row['source'],row['source_id'],row['acquisition_status'],record,raw)
            data['captured_at']=row['captured_at']; data['capture_id']=row['capture_id']; result.append(data)
        return result
    def get(self,source,source_id):
        with self._connect(self.path) as db:
            row=db.execute('''SELECT * FROM captures WHERE source=? AND source_id=?
              ORDER BY captured_at DESC,id DESC LIMIT 1''',(source,str(source_id))).fetchone()
        if not row: return None
        raw=_json_or(row['raw_json'],{}); record=_find_target(raw,source_id) or raw
        result=self._official(source,str(source_id),None,record,raw)
        result.update(capture_id=row['id'],captured_at=row['captured_at'],raw=raw)
        try: result['call_context']=resolve_call_context(self.root,source,str(source_id),title=result.get('title')).to_dict()
        except (OSError,ValueError,TypeError): result['call_context']=CallContext(source,str(source_id),title=result.get('title')).to_dict()
        return result
    @staticmethod
    def _official(source,source_id,status,record,raw):
        meta=record.get('metadata') if isinstance(record,dict) and isinstance(record.get('metadata'),dict) else {}
        def val(*keys):
            for key in keys:
                value=_source_value(meta.get(key,record.get(key) if isinstance(record,dict) else None))
                if value not in (None,'',[],{}): return value
            return None
        title=val('title','callTitle','topicTitle') or (record.get('content') if isinstance(record,dict) else None)
        description=val('description','descriptionByte','summary')
        if not description and isinstance(record,dict): description=record.get('summary') or record.get('content')
        description=_plain(description) if isinstance(description,str) else ''
        # Algunos formatos guardan la descripción HTML como una lista serializada.
        if not description and isinstance(meta.get('descriptionByte'),list): description=_plain(str(meta['descriptionByte'][0]))
        status_value=val('status','sortStatus')
        if isinstance(record,dict) and isinstance(record.get('metadata'),dict):
            actions=_source_value(meta.get('actions'))
            if isinstance(actions,dict):
                action=actions
                status_value=((action.get('status') or {}).get('abbreviation') if isinstance(action.get('status'),dict) else None) or status_value
            elif isinstance(actions,list) and actions:
                action=actions[0] if isinstance(actions[0],dict) else {}
                status_value=((action.get('status') or {}).get('abbreviation') if isinstance(action.get('status'),dict) else None) or status_value
        official={'identifier':str(source_id),'title':str(title or source_id),'description':description,
            'source':source,'programme':_scalar(val('programme','program','callTitle','frameworkProgramme')),
            'status':_scalar(status_value),'opening_date':_scalar(val('startDate','openingDate','start_date')),
            'closing_date':_scalar(val('deadlineDate','closingDate','deadline','endDate')),
            'budget':val('budgetOverview','budget','totalBudget'),
            'url':(record.get('url') if isinstance(record,dict) else None) or val('url','topicUrl','callUrl'),
            'state_acquisition':status}
        official['topics']=_strings(val('keywords','tags'))
        official['metadata_raw']={k:v for k,v in meta.items() if k in {
            'frameworkProgramme','programme','program','status','sortStatus','startDate','deadlineDate',
            'budgetOverview','budget','totalBudget','url','callIdentifier','typeOfMGAs','typesOfAction'}}
        if not official['url'] and isinstance(record,dict): official['url']=record.get('url')
        context=CallContext(source,str(source_id),topic_id=str(source_id),
            parent_call_id=str(val('callIdentifier')) if val('callIdentifier') else None,
            title=official['title'],programme=str(official['programme']) if official['programme'] else None)
        official['call_context']=context.to_dict()
        return official
    def descriptive_chunks(self,source,source_id,limit=5):
        if not self.rag.is_file(): return []
        with self._connect(self.rag) as db:
            rows=db.execute('''SELECT DISTINCT c.chunk_id,c.text,c.context_text,c.section_hierarchy_json,
              c.page_start,c.page_end,o.relation FROM chunks c JOIN chunk_occurrences o USING(chunk_id)
              WHERE o.source=? AND o.source_id=? AND o.relation NOT LIKE '%regulatory%'
              ORDER BY c.position LIMIT 250''',(source,str(source_id))).fetchall()
        terms=('objective','scope','expected impact','expected outcome','deliverable','project result','aim','activities','will support','will fund')
        scored=[]
        for row in rows:
            text=row['text'] or ''; lower=text.casefold()
            score=sum(1 for term in terms if term in lower)
            if score: scored.append((score,dict(row)))
        scored.sort(key=lambda pair:(-pair[0],pair[1]['chunk_id']))
        return [r for _,r in scored[:limit]]

def _json_or(value,default):
    try: return json.loads(value) if value else default
    except (ValueError,TypeError): return default

def _strings(value):
    if value is None:return []
    if isinstance(value,list): return [str(x).strip() for x in value if str(x).strip()]
    return [str(value)]

def _scalar(value):
    if value is None:return None
    if isinstance(value,(str,int,float,bool)):return value
    return json.dumps(value,ensure_ascii=False,sort_keys=True)

def build_call_context(call:dict[str,Any], repository:CallRepository|None=None, *, retriever=None, max_chars=9000):
    """Devuelve la entrada exacta y compacta compartida por los modelos."""
    context={k:call.get(k) for k in ('source','identifier','title','description','programme','status','opening_date','closing_date','budget','url','topics','call_context')}
    context['official_source']='metadatos originales de la convocatoria'
    supplementary=[]
    if len(context.get('description') or '')<500 and repository:
        if retriever:
            try:
                from ..rag.retrieval import RetrievalQuery,RetrievalScope
                query=RetrievalQuery(text='objectives scope expected impact expected outcomes funded activities',
                    scope=RetrievalScope(calls=((call['source'],str(call['identifier'])),)),top_k=5)
                result=retriever.retrieve(query)
                supplementary=[{'chunk_id':hit.chunk_id,'text':hit.text,'context_text':hit.context_text,
                    'section_hierarchy_json':json.dumps(hit.locator.get('section_hierarchy',[]),ensure_ascii=False),
                    'page_start':hit.document_page_start,'page_end':hit.document_page_end} for hit in result.hits]
            except Exception:supplementary=[]
        if not supplementary:supplementary=repository.descriptive_chunks(call['source'],call['identifier'],limit=5)
        context['supplementary_fragments']=[{'chunk_id':x['chunk_id'],'text':x['text'],
            'section_hierarchy':_json_or(x.get('section_hierarchy_json'),[]),'pages':[x.get('page_start'),x.get('page_end')]}
            for x in supplementary]
    serialized=json.dumps(context,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    if len(serialized)>max_chars:
        # Preserva la descripción oficial y acota listas y fragmentos auxiliares.
        context['topics']=(context.get('topics') or [])[:25]
        remaining=max(0,max_chars-2500)
        context['description']=(context.get('description') or '')[:remaining]
        context['supplementary_fragments']=[{**x,'text':x['text'][:600]} for x in context.get('supplementary_fragments',[])[:3]]
        serialized=json.dumps(context,ensure_ascii=False,sort_keys=True,separators=(',',':'))
        while len(serialized)>max_chars and context.get('description'):
            excess=len(serialized)-max_chars+8
            context['description']=context['description'][:max(0,len(context['description'])-excess)]
            serialized=json.dumps(context,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    fingerprint=hashlib.sha256(serialized.encode()).hexdigest()
    return {'context':context,'serialized':serialized,'fingerprint':fingerprint,
            'references':[{'chunk_id':x['chunk_id']} for x in supplementary]}

def classification_prompt(context):
    system=('Caracteriza la convocatoria para ayudar a encontrar oportunidades relevantes. '
        'Usa únicamente la información recibida. Mantén temas, sectores, actividades y entidades en etiquetas abiertas y breves. '
        'Los tipos de entidad son orientativos y no determinan elegibilidad jurídica. '
        'Si no hay información suficiente, usa listas vacías o unknown. Responde solo con el objeto JSON solicitado.')
    user=('Caracteriza esta convocatoria en una sola respuesta agrupada. No evalúes elegibilidad ni enumeres requisitos. '
        'summary: resumen corto; topics: temas; sectors: sectores; activities: proyectos/actividades que financia; '
        'target_entities: organizaciones potenciales; geographic_scope: ámbitos indicados; '
        'participation_mode: individual solo si la documentación establece la participación individual como única modalidad; '
        'consortium si exige participar mediante consorcio; both solo si permite explícitamente ambas modalidades; '
        'unknown si la información disponible no permite determinarlo. Mencionar colaboraciones o consorcios no implica obligatoriedad; '
        'la ausencia de una prohibición expresa no demuestra que ambas modalidades estén admitidas. No completes información ausente '
        'con conocimiento externo. funding_type: grant, loan, mixed, other o unknown.\n\n'
        'CONTEXTO:\n'+json.dumps(context,ensure_ascii=False,indent=2))
    return system,user

def validate_characterization(value):
    if not isinstance(value,dict): raise ClassificationSchemaError('La respuesta debe ser un objeto JSON.')
    if set(value)!=set(FIELDS): raise ClassificationSchemaError(f'Campos recibidos {sorted(value)}; esperados {sorted(FIELDS)}.')
    result={}
    if not isinstance(value['summary'],str): raise ClassificationSchemaError('summary debe ser texto.')
    result['summary']=value['summary'].strip()
    for key in FIELDS[1:6]:
        items=value[key]
        if not isinstance(items,list) or any(not isinstance(x,str) for x in items):
            raise ClassificationSchemaError(f'{key} debe ser una lista de textos.')
        result[key]=list(dict.fromkeys(x.strip() for x in items if x.strip()))
    for key in CATEGORIES:
        if value[key] not in CATEGORIES[key]: raise ClassificationSchemaError(f'{key} fuera de categorías permitidas.')
        result[key]=value[key]
    return result

def classify_context(context,model,provider,*,classifier_version=CLASSIFIER_VERSION,max_tokens=1200,context_window=8192):
    system,user=classification_prompt(context)
    request=GenerationRequest(model=model,messages=[{'role':'system','content':system},
        {'role':'user','content':user}],json_schema=OUTPUT_SCHEMA,
        parameters={'temperature':0,'think':False},prompt_id=f'{classifier_version}-grouped',
        timeout_seconds=300,context_window=context_window,seed=42,max_tokens=max_tokens)
    preflight=generation_preflight(request)
    if not preflight['fits']: raise ValueError(f'Contexto excede la ventana configurada: {preflight}')
    started=time.perf_counter(); result=provider.generate(request); elapsed=(time.perf_counter()-started)*1000
    outcome={'status':'failed','characterization':None,'error':result.error,'raw_response':result.response,
        'latency_ms':result.total_ms or elapsed,'input_tokens':result.input_tokens,
        'output_tokens':result.output_tokens,'reasoning_tokens':result.reasoning_tokens,
        'provider':result.provider,'requested_model':result.requested_model,
        'effective_model':result.effective_model,'effective_parameters':result.effective_parameters,
        'effective_schema':result.effective_schema,'finish_reason':result.finish_reason,
        'preflight':preflight,'system_prompt':system,'user_prompt':user}
    if result.error: return outcome
    try:
        parsed=json.loads(result.response)
        outcome['characterization']=validate_characterization(parsed)
        outcome['status']='completed'
    except (ValueError,TypeError,ClassificationSchemaError) as exc:
        outcome['error']={'type':'invalid_classification','message':str(exc)}
    return outcome

class CallClassifier:
    def __init__(self,provider,*,model,store,output_root,model_key=None,classifier_version=CLASSIFIER_VERSION):
        self.provider=provider; self.model=model; self.model_key=model_key or model; self.store=store; self.output=Path(output_root)
        self.classifier_version=classifier_version
    def classify(self,call,prepared,*,dry_run=False,retry_errors=False):
        if self.store.completed(call['source'],call['identifier'],self.model_key,prepared['fingerprint'],self.classifier_version):
            return {'status':'skipped_completed','classification':None}
        prior=[x for x in self.store.rows(call['source'],call['identifier'])
               if x.get('model')==self.model_key and x.get('classifier_version')==self.classifier_version
               and x.get('context_fingerprint')==prepared['fingerprint']]
        if prior and not retry_errors:
            return {'status':'skipped_error','classification':None}
        system,user=classification_prompt(prepared['context'])
        context_name=f"{call['source']}-{hashlib.sha256(str(call['identifier']).encode()).hexdigest()[:12]}-{prepared['fingerprint'][:16]}.json"
        context_path=self.output/'contexts'/context_name
        if dry_run:return {'status':'dry_run','context':prepared['context'],'system_prompt':system,'user_prompt':user}
        self.output.mkdir(parents=True,exist_ok=True)
        context_path.parent.mkdir(parents=True,exist_ok=True)
        context_path.write_text(json.dumps({'context':prepared['context'],'fingerprint':prepared['fingerprint'],
            'references':prepared['references']},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        try: outcome=classify_context(prepared['context'],self.model,self.provider,classifier_version=self.classifier_version)
        except Exception as exc:
            outcome={'status':'failed','characterization':None,'error':{'type':type(exc).__name__,'message':str(exc)},
                'raw_response':None,'latency_ms':None,'input_tokens':None,'output_tokens':None}
        class_id=hashlib.sha256(f"{call['source']}|{call['identifier']}|{self.model_key}|{self.classifier_version}|{prepared['fingerprint']}|{time.time_ns()}".encode()).hexdigest()
        log_path=self.output/'logs'/f'{class_id}.json';log_path.parent.mkdir(parents=True,exist_ok=True)
        log={**outcome,'call':{'source':call['source'],'identifier':call['identifier']},
             'model':self.model_key,'requested_model':self.model,'classifier_version':self.classifier_version,'context_fingerprint':prepared['fingerprint'],
             'context_path':str(context_path)}
        log_path.write_text(json.dumps(log,ensure_ascii=False,indent=2,default=str)+'\n',encoding='utf-8')
        saved=self.store.save(call=call,model=self.model_key,context_fp=prepared['fingerprint'],classification_id=class_id,
            classifier_version=self.classifier_version,
            status=outcome['status'],characterization=outcome.get('characterization'),
            context_path=str(context_path.relative_to(self.output)),log_path=str(log_path.relative_to(self.output)),
            latency_ms=outcome.get('latency_ms'),input_tokens=outcome.get('input_tokens'),
            output_tokens=outcome.get('output_tokens'),error=json.dumps(outcome.get('error'),ensure_ascii=False) if outcome.get('error') else None)
        return {**outcome,'classification_id':saved,'log_path':str(log_path)}

class CallClassificationStore:
    """Resultados funcionales y logs separados dentro del índice del corpus."""
    def __init__(self,corpus):
        self.root=Path(corpus).resolve(); self.path=self.root/'index.sqlite3'
        if not self.path.is_file(): raise FileNotFoundError(self.path)
    def ensure_schema(self):
        db=CallRepository._open(self.path,readonly=False)
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.executescript('''CREATE TABLE IF NOT EXISTS agent001_classifications(
              classification_id TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,
              model TEXT NOT NULL,classifier_version TEXT NOT NULL,context_fingerprint TEXT NOT NULL,
              characterization_json TEXT,execution_status TEXT NOT NULL,created_at TEXT NOT NULL,
              context_path TEXT,log_path TEXT,latency_ms REAL,input_tokens INTEGER,output_tokens INTEGER,
              error TEXT,FOREIGN KEY(source,source_id) REFERENCES calls(source,source_id));
              CREATE INDEX IF NOT EXISTS idx_agent001_call ON agent001_classifications(source,source_id,model,created_at);
              CREATE TABLE IF NOT EXISTS agent001_search_feedback(
              feedback_id TEXT PRIMARY KEY,query_fingerprint TEXT NOT NULL,query_text TEXT NOT NULL,
              source TEXT NOT NULL,source_id TEXT NOT NULL,relevance TEXT NOT NULL,updated_at TEXT NOT NULL);''')
            db.commit()
        finally: db.close()
    def rows(self,source=None,source_id=None):
        with CallRepository._connect(self.path) as db:
            try:
                sql='SELECT * FROM agent001_classifications'; params=[]; where=[]
                if source: where.append('source=?');params.append(source)
                if source_id is not None: where.append('source_id=?');params.append(str(source_id))
                if where: sql+=' WHERE '+' AND '.join(where)
                sql+=' ORDER BY created_at DESC'
                return [dict(r) for r in db.execute(sql,params)]
            except sqlite3.OperationalError:return []
    def for_pilot(self,pilot,*,model=None):
        """Último intento por caso/modelo, limitado a versión y contexto congelado."""
        version=pilot.get('classifier_version') or CLASSIFIER_VERSION
        rows=self.rows(); selected={}
        for item in pilot.get('calls',[]):
            key=(item['source'],str(item['identifier']))
            fingerprint=item.get('context_fingerprint')
            if not fingerprint:continue
            for row in rows:
                if (row['source'],str(row['source_id']))!=key:continue
                if model is not None and row['model']!=model:continue
                if row.get('classifier_version')!=version or row.get('context_fingerprint')!=fingerprint:continue
                result_key=(*key,row['model'])
                if result_key not in selected:
                    result=dict(row)
                    result['characterization']=_json_or(result.get('characterization_json'),{})
                    selected[result_key]=result
        return selected
    def completed(self,source,source_id,model,context_fp,version=CLASSIFIER_VERSION):
        with CallRepository._connect(self.path) as db:
            try: row=db.execute('''SELECT * FROM agent001_classifications WHERE source=? AND source_id=?
                AND model=? AND classifier_version=? AND context_fingerprint=? AND execution_status='completed'
                ORDER BY created_at DESC LIMIT 1''',(source,str(source_id),model,version,context_fp)).fetchone()
            except sqlite3.OperationalError:return None
        return dict(row) if row else None
    def save(self,*,call,model,context_fp,status,characterization=None,context_path=None,log_path=None,classification_id=None,
             classifier_version=CLASSIFIER_VERSION,
             latency_ms=None,input_tokens=None,output_tokens=None,error=None):
        classification_id=classification_id or hashlib.sha256(f"{call['source']}|{call['identifier']}|{model}|{classifier_version}|{context_fp}|{time.time_ns()}".encode()).hexdigest()
        db=CallRepository._open(self.path,readonly=False)
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('''INSERT INTO agent001_classifications VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
              (classification_id,call['source'],str(call['identifier']),model,classifier_version,context_fp,
               json.dumps(characterization,ensure_ascii=False,sort_keys=True) if characterization is not None else None,
               status,datetime.now(timezone.utc).isoformat(),context_path,log_path,latency_ms,input_tokens,output_tokens,error))
            db.commit()
        finally: db.close()
        return classification_id
    def latest(self,source,source_id,model=None):
        rows=self.rows(source,str(source_id)); found=next((x for x in rows if model is None or x['model']==model),None)
        if found and found.get('characterization_json'):
            found['characterization']=_json_or(found['characterization_json'],{})
        return found
