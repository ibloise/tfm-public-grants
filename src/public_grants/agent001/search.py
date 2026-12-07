"""Índice y recuperación híbrida por convocatoria, aislados del índice de chunks."""
from __future__ import annotations
import hashlib,json,re,sqlite3,time
from datetime import datetime
from pathlib import Path
from typing import Any
import numpy as np

from .classification import CallClassificationStore,CallRepository,_json_or

def _encode(vec): return np.asarray(vec,dtype=np.float32).reshape(-1).tobytes()
def _decode(blob,dimensions): return np.frombuffer(blob,dtype=np.float32,count=dimensions)
def _hash(text): return hashlib.sha256(text.encode()).hexdigest()

class CallSearchIndex:
    def __init__(self,corpus):
        self.root=Path(corpus).resolve(); self.path=self.root/'call-search.sqlite3'
    def ensure_schema(self):
        self.root.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(self.path)
        try:
            db.executescript('''CREATE TABLE IF NOT EXISTS call_search_documents(
              profile TEXT NOT NULL,source TEXT NOT NULL,source_id TEXT NOT NULL,title TEXT NOT NULL,
              official_description TEXT NOT NULL,summary TEXT NOT NULL,topics_json TEXT NOT NULL,
              sectors_json TEXT NOT NULL,activities_json TEXT NOT NULL,target_entities_json TEXT NOT NULL,
              geographic_scope_json TEXT NOT NULL,participation_mode TEXT NOT NULL,funding_type TEXT NOT NULL,
              programme TEXT,status TEXT,closing_date TEXT,url TEXT,representation TEXT NOT NULL,
              representation_fingerprint TEXT NOT NULL,classification_id TEXT,
              classification_context_fingerprint TEXT,vector BLOB,dimensions INTEGER,
              representation_kind TEXT NOT NULL DEFAULT 'original',
              PRIMARY KEY(profile,source,source_id));
              CREATE VIRTUAL TABLE IF NOT EXISTS call_search_fts USING fts5(
                profile UNINDEXED,source UNINDEXED,source_id UNINDEXED,title,content,
                tokenize='unicode61 remove_diacritics 2');
              CREATE TABLE IF NOT EXISTS call_search_profiles(
                profile TEXT PRIMARY KEY,kind TEXT NOT NULL,model TEXT,version TEXT,embedding_model TEXT,
                dimensions INTEGER,created_at TEXT NOT NULL,document_count INTEGER NOT NULL);''')
            columns={r[1] for r in db.execute('PRAGMA table_info(call_search_documents)')}
            if 'representation_kind' not in columns:
                db.execute("ALTER TABLE call_search_documents ADD COLUMN representation_kind TEXT NOT NULL DEFAULT 'original'")
            db.commit()
        finally:db.close()
    def profiles(self):
        if not self.path.is_file():return []
        with sqlite3.connect(f'{self.path.resolve().as_uri()}?mode=ro',uri=True) as db:
            cursor=db.execute('SELECT * FROM call_search_profiles ORDER BY profile')
            columns=[c[0] for c in cursor.description]
            return [dict(zip(columns,row)) for row in cursor.fetchall()]
    def contains(self,profile,source,source_id):
        if not self.path.is_file():return False
        with sqlite3.connect(f'{self.path.resolve().as_uri()}?mode=ro',uri=True) as db:
            return db.execute('SELECT 1 FROM call_search_documents WHERE profile=? AND source=? AND source_id=?',
                (profile,source,str(source_id))).fetchone() is not None
    def build(self,calls,embedder,*,classifications=None,model='baseline',version='agent-001-v1',profile_name=None,progress=None):
        self.ensure_schema(); info=embedder.describe()
        profile=profile_name or ('baseline' if model=='baseline' else f'enriched:{model}:{version}')
        records=[]
        for call in calls:
            classification=(classifications or {}).get((call['source'],str(call['identifier']))) or {}
            if classification.get('execution_status') not in (None, 'completed'):
                classification={}
            characterization=classification.get('characterization') or {}
            classified=bool(model!='baseline' and classification and characterization)
            summary=characterization.get('summary','')
            topics=characterization.get('topics',[]) if classified else call.get('topics',[])
            indexed_topics=topics
            sectors=characterization.get('sectors',[]) if classified else []
            activities=characterization.get('activities',[]) if classified else []
            if not classified: summary=''
            rep='\n'.join(x for x in [call.get('title',''),call.get('description',''),summary,
                ' '.join(indexed_topics),' '.join(sectors),' '.join(activities)] if x)
            records.append({'call':call,'cls':characterization if classified else {},
                'classification_id':classification.get('classification_id') if classified else None,
                'context_fingerprint':classification.get('context_fingerprint') if classified else None,
                'representation_kind':'classification' if classified else 'original',
                'summary':summary,'topics':topics,
                'indexed_topics':indexed_topics,'sectors':sectors,'activities':activities,'representation':rep,'fp':_hash(rep)})
        db=sqlite3.connect(self.path); db.row_factory=sqlite3.Row
        try:
            old={(r['source'],r['source_id']):dict(r) for r in db.execute(
                'SELECT * FROM call_search_documents WHERE profile=?',(profile,))}
        finally: db.close()
        pending=[]
        for row in records:
            previous=old.get((row['call']['source'],str(row['call']['identifier'])))
            if previous and previous['representation_fingerprint']==row['fp'] and previous.get('vector'):
                row['vector']=previous['vector']; row['dimensions']=previous['dimensions']
            else: pending.append(row)
        _ensure_runtime(embedder)
        vectors=embedder.embed_documents([r['representation'] for r in pending]) if pending else np.empty((0,info.dimensions),np.float32)
        if len(vectors)!=len(pending) or (pending and vectors.shape[1]!=info.dimensions):
            raise ValueError(f'El proveedor de embeddings devolvió una forma incompatible: {vectors.shape}')
        for row,vector in zip(pending,vectors): row['vector']=_encode(vector); row['dimensions']=int(info.dimensions)
        _ensure_runtime(embedder)
        db=sqlite3.connect(self.path); db.row_factory=sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            for row in records:
                call=row['call']; cls=row['cls']; rep=row['representation']
                values=(profile,call['source'],str(call['identifier']),call.get('title',''),call.get('description',''),
                    row['summary'],json.dumps(row['topics'],ensure_ascii=False),json.dumps(row['sectors'],ensure_ascii=False),
                    json.dumps(row['activities'],ensure_ascii=False),json.dumps(cls.get('target_entities',[]),ensure_ascii=False),
                    json.dumps(cls.get('geographic_scope',[]),ensure_ascii=False),cls.get('participation_mode','unknown'),
                    cls.get('funding_type','unknown'),call.get('programme'),call.get('status'),call.get('closing_date'),
                call.get('url'),rep,row['fp'],row['classification_id'],row['context_fingerprint'],
                    row['vector'],int(row['dimensions']),row['representation_kind'])
                db.execute('''INSERT OR REPLACE INTO call_search_documents(
                    profile,source,source_id,title,official_description,summary,topics_json,sectors_json,
                    activities_json,target_entities_json,geographic_scope_json,participation_mode,funding_type,
                    programme,status,closing_date,url,representation,representation_fingerprint,classification_id,
                    classification_context_fingerprint,vector,dimensions,representation_kind) VALUES('''+','.join('?'*24)+')',values)
                db.execute('DELETE FROM call_search_fts WHERE profile=? AND source=? AND source_id=?',
                    (profile,call['source'],str(call['identifier'])))
                fts_content=' '.join((call.get('description') or '',row['summary'],' '.join(row['indexed_topics']),
                    ' '.join(row['sectors']),' '.join(row['activities'])))
                db.execute('INSERT INTO call_search_fts(profile,source,source_id,title,content) VALUES(?,?,?,?,?)',
                    (profile,call['source'],str(call['identifier']),call.get('title',''),fts_content))
            document_count=db.execute('SELECT COUNT(*) FROM call_search_documents WHERE profile=?',(profile,)).fetchone()[0]
            db.execute('''INSERT OR REPLACE INTO call_search_profiles VALUES(?,?,?,?,?,?,?,?)''',
                (profile,'baseline' if model=='baseline' else 'enriched',None if model=='baseline' else model,
                 version,info.model,info.dimensions,datetime.now().astimezone().isoformat(),document_count))
            db.commit()
        except Exception:db.rollback();raise
        finally:db.close()
        stats=getattr(embedder,'last_document_stats',None) or []
        embedding_stats=None
        if stats:
            embedding_stats={'inputs':len(stats),'inputs_over_limit':sum(x.get('token_count',0)>info.max_sequence_length for x in stats),
                'windows':sum(x.get('window_count',0) for x in stats),
                'truncated_inputs':sum(bool(x.get('truncated',0)) for x in stats),
                'max_input_tokens':max(x.get('token_count',0) for x in stats)}
        return {'profile':profile,'documents':document_count,'updated':len(records),'embedded':len(pending),'embedding_model':info.model,
            'dimensions':info.dimensions,'embedding_stats':embedding_stats}

class CallSearchService:
    def __init__(self,index:CallSearchIndex,embedder):self.index=index;self.embedder=embedder
    def search_calls(self,query:str,filters:dict|None=None,top_k:int=10,index_profile:str='baseline'):
        if not isinstance(query,str) or not query.strip():raise ValueError('query no puede estar vacía')
        if top_k<1:raise ValueError('top_k debe ser positivo')
        path=self.index.path
        if not path.is_file():raise FileNotFoundError(f'No existe índice de convocatorias: {path}')
        _ensure_runtime(self.embedder)
        qvec=np.asarray(self.embedder.embed_queries([query])[0],dtype=np.float32)
        _ensure_runtime(self.embedder)
        tokens=re.findall(r'[\w]{2,}',query.casefold(),flags=re.UNICODE)
        match=' OR '.join('"'+t.replace('"','""')+'"' for t in dict.fromkeys(tokens))
        with sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro',uri=True) as db:
            db.row_factory=sqlite3.Row
            profile=db.execute('SELECT * FROM call_search_profiles WHERE profile=?',(index_profile,)).fetchone()
            if not profile:raise KeyError(f'Perfil de índice no disponible: {index_profile}')
            rows=[dict(r) for r in db.execute('SELECT * FROM call_search_documents WHERE profile=?',(index_profile,))]
            lexical={}
            if match:
                try:
                    for rank,row in enumerate(db.execute('''SELECT source,source_id,bm25(call_search_fts,0,0,0,2.0,1.0) score
                        FROM call_search_fts WHERE call_search_fts MATCH ? AND profile=? ORDER BY score LIMIT 500''',(match,index_profile)),1):
                        lexical[(row['source'],row['source_id'])]=rank
                except sqlite3.OperationalError:pass
        filtered=[]
        filters=filters or {}
        for row in rows:
            if filters.get('source') and row['source']!=filters['source']:continue
            if filters.get('programme') and filters['programme'].casefold() not in str(row.get('programme') or '').casefold():continue
            if filters.get('status') and filters['status'].casefold() not in str(row.get('status') or '').casefold():continue
            close=row.get('closing_date')
            cutoff=filters.get('closing_before')
            if cutoff and close and str(close)[:10]>str(cutoff)[:10]:continue
            # Las clasificaciones LLM nunca son filtros excluyentes.
            vector=_decode(row['vector'],row['dimensions'])
            score=float(np.dot(qvec,vector)/(np.linalg.norm(qvec)*np.linalg.norm(vector))) if np.linalg.norm(qvec) and np.linalg.norm(vector) else 0.0
            filtered.append((row,score,lexical.get((row['source'],row['source_id']))))
        sem_order={(r['source'],r['source_id']):i for i,(r,_,_) in enumerate(sorted(filtered,key=lambda x:(-x[1],x[0]['source_id'])),1)}
        output=[]
        for row,semantic,lex_rank in filtered:
            sem_rank=sem_order[(row['source'],row['source_id'])]
            score=1/(60+sem_rank)+(1/(60+lex_rank) if lex_rank else 0)
            output.append((score,semantic,lex_rank,row))
        output.sort(key=lambda x:(-x[0],x[3]['source_id']))
        return [{'source':r['source'],'identifier':r['source_id'],'title':r['title'],
            'description':r['official_description'],'summary':r['summary'],'topics':_json_or(r['topics_json'],[]),
            'sectors':_json_or(r['sectors_json'],[]),'activities':_json_or(r['activities_json'],[]),
            'target_entities':_json_or(r['target_entities_json'],[]),'closing_date':r['closing_date'],
            'programme':r['programme'],'url':r['url'],'score':round(score,6)}
            for score,sem,lex,r in output[:top_k]]

def _default_embedder(corpus):
    from ..rag.embeddings import SentenceTransformerProvider
    path=Path(corpus)/'rag'/'embeddings.sqlite3'
    if not path.is_file():raise FileNotFoundError(f'No hay perfil de embeddings configurado: {path}')
    with sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro',uri=True) as db:
        row=db.execute('SELECT * FROM embedding_profiles ORDER BY created_at DESC LIMIT 1').fetchone()
    if not row:raise RuntimeError('No hay perfil de embeddings disponible.')
    with sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro',uri=True) as db:
        info=db.execute('SELECT model,effective_revision,operational_config_json FROM embedding_profiles ORDER BY created_at DESC LIMIT 1').fetchone()
    model,revision,operational=info; operational=_json_or(operational,{})
    embedder=SentenceTransformerProvider(operational.get('model_location') or model,
        revision=revision,device='cuda',allow_download=False,
        batch_size=int(operational.get('batch_size') or 32))
    if getattr(getattr(embedder.model,'device',None),'type',None)!='cuda':
        raise RuntimeError('El modelo de embeddings no está cargado en CUDA.')
    return embedder

def _ensure_runtime(embedder):
    model=getattr(embedder,'model',None)
    if model is not None and getattr(getattr(model,'device',None),'type',None)!='cuda':
        raise RuntimeError('El runtime de embeddings no confirma CUDA; se detiene antes de inferir.')

def search_calls(query:str,filters:dict|None=None,top_k:int=10,index_profile:str='baseline',*,
                 corpus='corpus_exp001',embedder=None):
    """Servicio de recuperación invocable por Python; no evalúa elegibilidad."""
    provider=embedder or _default_embedder(corpus)
    return CallSearchService(CallSearchIndex(corpus),provider).search_calls(query,filters,top_k,index_profile)
