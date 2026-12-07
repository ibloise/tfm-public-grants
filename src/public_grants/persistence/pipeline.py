"""Pipeline operativo incremental para el corpus unificado DATA-002.

Las dependencias externas (clientes HTTP, Docling, embeddings y LLM) se inyectan;
las pruebas usan dobles y la importación del módulo no activa red ni modelos.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from hashlib import sha256
import json, math, mimetypes, re, uuid
from pathlib import Path

import numpy as np
from sqlalchemy import select, text

from .config import ApplicationConfig, CorpusManifest
from .models import (AcquisitionError, AcquisitionRun, Chunk, ChunkEmbedding,
    ChunkOccurrence, DocumentObject, DocumentReference, DocumentRepresentation,
    EmbeddingProfile, Grant, GrantCapture, GrantClassification, GrantEmbedding,
    GrantLexicalIndex, GrantSearchRepresentation, IndexedDocument, LexicalDocument, ChunkLexicalIndex,
    ModelInference, PipelineRun, PipelineTask, ProcessingTask, SearchResult, SearchRun, Source)
from .readiness import officially_cancelled, preparation_status, temporal_status, resolve_characterization
from .storage import DocumentStorage
from ..rag.chunking import (DocumentBlock, StructuralChunker, ChunkingConfig as StructuralConfig,
                            estimate_tokens)

SOURCES={'bdns':'BDNS / SNPSAP','sedia':'EU Funding & Tenders (SEDIA)'}
CLASSIFIER_FIELDS=('summary','topics','sectors','activities','target_entities','geographic_scope','participation_mode','funding_type')

def _json(value): return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str)
def _hash(value): return sha256(_json(value).encode()).hexdigest()
def _id(*parts): return str(uuid.uuid5(uuid.NAMESPACE_URL,'public-grants:'+':'.join(map(str,parts))))
def _date(value):
    if not value: return None
    if isinstance(value,datetime): return value
    if isinstance(value,date): return datetime.combine(value,datetime.min.time(),tzinfo=timezone.utc)
    if isinstance(value,(int,float)) and not isinstance(value,bool): return datetime.fromtimestamp(value/1000 if value>10**11 else value,timezone.utc)
    if isinstance(value,str):
        value=value.strip()
        try: return datetime.fromisoformat(value.replace('Z','+00:00'))
        except ValueError:
            try: return datetime.combine(date.fromisoformat(value[:10]),datetime.min.time(),tzinfo=timezone.utc)
            except ValueError:return None
    return None
def _safe_num(value):
    try: return float(value) if value is not None else None
    except (TypeError,ValueError):return None
def _mapping(value): return value if isinstance(value,dict) else {}
def _records(value):
    if not isinstance(value,dict):return []
    records=value.get('content') or value.get('results') or []
    return records if isinstance(records,list) else []

def filter_grants_temporally(grants,*,temporal=None,temporal_states=None,opening_from=None,opening_to=None,
        closing_from=None,closing_to=None,overlaps_from=None,overlaps_to=None,include_historical=False,
        reference_date=None,direct_identifier=False):
    """Filtro temporal único compartido por búsqueda y catálogo de aplicación."""
    parsed_reference=_date(reference_date);today=parsed_reference.date() if parsed_reference else date.today()
    if temporal=='any':include_historical=True
    states=set(temporal_states or ([temporal] if temporal in {'open','upcoming','closed','unknown'} else ()))
    allowed={'open','upcoming','closed','unknown'} if (include_historical or direct_identifier) else {'open','upcoming','unknown'}
    if states:allowed=states
    if not allowed.issubset({'open','upcoming','closed','unknown'}):raise ValueError('temporal_states contiene estados no admitidos.')
    output=[]
    for grant in grants:
        state=temporal_status(grant,today)
        if state not in allowed:continue
        if officially_cancelled(grant) and not (include_historical or direct_identifier or 'closed' in allowed):continue
        opening=grant.opening_at.date() if grant.opening_at else None
        closing=grant.closing_at.date() if grant.closing_at else None
        valid=True
        for bound,actual,lower in ((opening_from,opening,True),(opening_to,opening,False),(closing_from,closing,True),(closing_to,closing,False)):
            parsed=_date(bound);expected=parsed.date() if parsed else None
            if expected and (actual is None or (actual<expected if lower else actual>expected)):valid=False;break
        if not valid:continue
        start=_date(overlaps_from);end=_date(overlaps_to);start=start.date() if start else None;end=end.date() if end else None
        if start and closing and closing<start:continue
        if end and opening and opening>end:continue
        output.append(grant)
    return output

def normalize_bdns(raw):
    """Mapea campos oficiales conocidos; fechaRecepcion nunca es un plazo."""
    raw=_mapping(raw)
    return {'official_id':str(raw.get('numeroConvocatoria') or raw.get('id') or ''),
        'title':raw.get('descripcion'),'description':raw.get('descripcion'),
        'program':raw.get('programa'),'awarding_body':raw.get('organo'),
        'opening_at':_date(raw.get('fechaInicioSolicitud')),'closing_at':_date(raw.get('fechaFinSolicitud')),
        'indefinite_deadline':raw.get('abierto') if isinstance(raw.get('abierto'),bool) else None,
        'deadline_original':{'textInicio':raw.get('textInicio'),'textFin':raw.get('textFin'),
          'fechaInicioSolicitud':raw.get('fechaInicioSolicitud'),'fechaFinSolicitud':raw.get('fechaFinSolicitud'),
          'abierto':raw.get('abierto')},
        'official_status':raw.get('estado'),'budget_amount':_safe_num(raw.get('presupuestoTotal')),
        'currency':raw.get('moneda'),'official_url':raw.get('url'), 'source_metadata':raw}

def normalize_sedia(identifier, variants):
    """Normaliza campos disponibles sin descartar documentos, idioma ni variantes."""
    first=_mapping(variants[0]) if variants else {}; metadata=_mapping(first.get('metadata'))
    def pick(*keys):
        for key in keys:
            value=metadata.get(key,first.get(key))
            if isinstance(value,list): value=value[0] if value else None
            if value not in (None,''):return value
        return None
    opening=pick('startDate','openingDate','start_date'); closing=pick('deadlineDate','deadline','deadlineDateText')
    return {'official_id':str(identifier),'title':pick('title','title_en','name'),
        'description':pick('description','description_en','summary'),'program':pick('frameworkProgramme','programme'),
        'awarding_body':pick('author','organisation','callIdentifier'),'opening_at':_date(opening),
        'closing_at':_date(closing),'indefinite_deadline':None,
        'deadline_original':{'startDate':opening,'deadlineDate':closing},
        'official_status':pick('status'),'budget_amount':_safe_num(pick('budget','budgetAmount')),
        'currency':pick('currency'),'official_url':pick('url','link'),
        'source_metadata':{'primary':first,'variants':variants}}

class OperationalPipeline:
    def __init__(self, config:ApplicationConfig, manifest:CorpusManifest, sessions, *,
                 clients=None, processor=None, embedding_provider=None, classifier=None,
                 storage=None):
        self.config=config; self.manifest=manifest; self.sessions=sessions
        self.clients=clients or {}; self.processor=processor; self.embedding_provider=embedding_provider
        self.classifier=classifier; self.storage=storage or DocumentStorage(config.storage)

    def _selection(self, source=None, identifier=None, identifiers=None):
        result={}
        for name,setting in self.manifest.sources.items():
            if not setting.enabled or (source and name!=source):continue
            ids=[str(x) for x in setting.selection['identifiers']]
            if identifier is not None: ids=[x for x in ids if x==str(identifier)]
            if identifiers is not None:
                allowed={str(x) for x in identifiers};ids=[x for x in ids if x in allowed]
            result[name]=ids
        return result

    def acquire(self, *, source=None, identifier=None, identifiers=None, dry_run=False, progress=None):
        selection=self._selection(source,identifier,identifiers)
        if dry_run:return {'selection':selection,'dry_run':True,'count':sum(map(len,selection.values()))}
        result={'selection':selection,'acquired':0,'errors':[]}
        for name,ids in selection.items():
            if not ids:continue
            client=self.clients.get(name)
            with self.sessions.begin() as s:
                s.merge(Source(id=name,name=SOURCES[name],enabled=True,metadata_json={}))
                s.flush()
                pending_runs=list(s.scalars(select(AcquisitionRun).where(AcquisitionRun.source_id==name,
                    AcquisitionRun.status.in_(['running','partial'])).order_by(AcquisitionRun.started_at.desc())))
                prior_run=next((x for x in pending_runs if x.selection_json.get('identifiers')==ids),None)
                if prior_run:
                    run_id=prior_run.id;prior_run.status='running';prior_run.finished_at=None
                else:
                    run_id=str(uuid.uuid4());s.add(AcquisitionRun(id=run_id,source_id=name,status='running',selection_json={'identifiers':ids}))
            source_incomplete=False
            for official_id in ids:
                if progress:progress({'stage':'acquire','status':'started','source':name,'identifier':official_id})
                grant_id=None
                try:
                    if client is None: raise RuntimeError(f'No hay cliente configurado para {name}.')
                    with self.sessions() as s:
                        grant_before=s.scalar(select(Grant).where(Grant.source_id==name,Grant.official_id==str(official_id)))
                        previous_capture=s.scalar(select(GrantCapture).where(GrantCapture.grant_id==grant_before.id).order_by(GrantCapture.version.desc()).limit(1)) if grant_before else None
                        prior_refs=list(s.scalars(select(DocumentReference).where(DocumentReference.capture_id==previous_capture.id))) if previous_capture else []
                        resume_incomplete=bool(previous_capture and any(ref.object_id is None for ref in prior_refs))
                        previous_payload=previous_capture.raw_payload if resume_incomplete else None
                    if resume_incomplete:raw=previous_payload
                    elif name=='bdns': raw=client.get_call(official_id)
                    else: raw=client.search_topic_by_identifier_all_pages(official_id)
                    if name=='bdns':
                        normalized=normalize_bdns(raw); variants=[]
                        refs=self._bdns_references(raw)
                    else:
                        variants=_records(raw); normalized=normalize_sedia(official_id,variants)
                        refs=self._sedia_references(client,variants)
                    if not normalized['official_id']:normalized['official_id']=str(official_id)
                    with self.sessions.begin() as s:
                        grant=s.scalar(select(Grant).where(Grant.source_id==name,Grant.official_id==normalized['official_id']))
                        if grant is None:
                            grant=Grant(id=str(uuid.uuid4()),source_id=name,official_id=normalized['official_id'])
                            s.add(grant)
                        grant_id=grant.id
                        for key,value in normalized.items():
                            if key not in ('official_id','source_metadata'):setattr(grant,key,value)
                        grant.source_metadata=normalized['source_metadata']; grant.updated_at=datetime.now(timezone.utc)
                        prior=s.scalar(select(GrantCapture).where(GrantCapture.grant_id==grant.id).order_by(GrantCapture.version.desc()).limit(1))
                        if prior and _hash(prior.raw_payload)==_hash(raw):
                            capture_id=prior.id
                        else:
                            version=(prior.version+1) if prior else 1
                            capture=GrantCapture(id=str(uuid.uuid4()),grant_id=grant.id,run_id=run_id,
                              version=version,technical_status='acquired',document_coverage='pending',
                              regulatory_coverage='unknown',raw_payload=raw)
                            s.add(capture); capture_id=capture.id
                    self._persist_reference_payload(name,official_id,raw,refs,grant_id,capture_id)
                    with self.sessions.begin() as s:
                        cap=s.get(GrantCapture,capture_id)
                        if cap.document_coverage=='partial':
                            source_incomplete=True
                            s.add(AcquisitionError(id=str(uuid.uuid4()),run_id=run_id,grant_id=grant_id,
                                code='document_coverage_partial',detail='La captura conserva referencias documentales pendientes o fallidas.'))
                    result['acquired']+=1
                    if progress:progress({'stage':'acquire','status':'complete','source':name,'identifier':official_id})
                except Exception as exc:
                    result['errors'].append({'source':name,'identifier':official_id,'error':str(exc)})
                    with self.sessions.begin() as s:
                        s.add(AcquisitionError(id=str(uuid.uuid4()),run_id=run_id,grant_id=grant_id,
                            code=type(exc).__name__,detail=str(exc)))
                    if progress:progress({'stage':'acquire','status':'failed','source':name,'identifier':official_id,'error':str(exc)})
            with self.sessions.begin() as s:
                run=s.get(AcquisitionRun,run_id); run.status='partial' if source_incomplete or any(e['source']==name for e in result['errors']) else 'complete'; run.finished_at=datetime.now(timezone.utc)
        return result

    @staticmethod
    def _bdns_references(raw):
        rows=[]
        def walk(v):
            if isinstance(v,dict):
                if any(k in v for k in ('idDocumento','documentoId','idDocumentoConvocatoria')): rows.append(v)
                for child in v.values():walk(child)
            elif isinstance(v,list):
                for child in v:walk(child)
        walk(raw)
        output=[]
        for row in rows:
            docid=row.get('idDocumento',row.get('documentoId',row.get('idDocumentoConvocatoria')))
            output.append({'key':str(docid),'url':row.get('url'),'label':row.get('nombre') or row.get('descripcion'),
              'role':row.get('tipoDocumento') or 'official_document','metadata':row})
        return output

    @staticmethod
    def _sedia_references(client,variants):
        output=[]
        method=getattr(client,'get_document_references',None)
        for index,variant in enumerate(variants):
            found=method(variant) if method else []
            if isinstance(found,dict):found=found.get('documents',found.get('references',[]))
            for item in (found or []):
                if isinstance(item,str):item={'url':item}
                output.append({'key':str(item.get('url') or item.get('reference') or _hash(item)),
                    'url':item.get('url') or item.get('downloadUrl') or item.get('reference'),
                    'label':item.get('title') or item.get('name'),'role':item.get('type') or 'official_document',
                    'metadata':{'variant_index':index,'variant_identifier':variant.get('identifier'),
                      'callIdentifier':variant.get('callIdentifier'),'language':variant.get('language'),**item}})
        return output

    def _persist_reference_payload(self,source,official_id,raw,refs,grant_id,capture_id):
        candidates=list(refs)
        if source=='bdns':
            description=_mapping(raw).get('descripcion')
            if isinstance(description,str) and description.strip():
                candidates.append({'key':'api-description','bytes':description.encode(),'label':'Descripción oficial (respuesta API)',
                    'role':'api_description','metadata':{'field':'descripcion','format':'html-or-text'}})
        for ref in candidates:
            with self.sessions() as s:
                prior_refs=list(s.scalars(select(DocumentReference).where(DocumentReference.capture_id==capture_id)))
                prior=next((x for x in prior_refs if x.role==ref.get('role') and x.metadata_json.get('reference_key')==ref.get('key')),None)
                if prior is not None and prior.object_id is not None:continue
            content=ref.get('bytes'); error=None
            try:
                if content is None and ref.get('url') and source=='sedia':content=self.clients[source].download_document(ref['url'])
                elif content is None and source=='bdns' and ref.get('key'):
                    content=self.clients[source].download_document(ref['key'])
            except Exception as exc:error=f'{type(exc).__name__}: {exc}'
            object_id=None
            if content is not None:
                if isinstance(content,str):content=content.encode()
                path,digest=self.storage.put(content,suffix=Path(ref.get('url') or '').suffix[:12])
                mime=mimetypes.guess_type(ref.get('url') or '')[0] or ('text/html' if ref.get('role')=='api_description' else None)
                with self.sessions.begin() as s:
                    obj=s.scalar(select(DocumentObject).where(DocumentObject.sha256==digest))
                    if obj is None:
                        obj=DocumentObject(id=str(uuid.uuid4()),sha256=digest,size_bytes=len(content),mime_type=mime,
                          original_path=path.relative_to(self.storage.root).as_posix());s.add(obj)
                    object_id=obj.id
            with self.sessions.begin() as s:
                metadata={**_mapping(ref.get('metadata')),'acquisition_status':'downloaded' if object_id else ('failed' if error else 'pending_external'),
                    'error':error,'reference_key':ref.get('key')}
                if prior is None:s.add(DocumentReference(id=str(uuid.uuid4()),grant_id=grant_id,capture_id=capture_id,
                    object_id=object_id,url=ref.get('url'),label=ref.get('label'),role=ref.get('role'),metadata_json=metadata))
                else:
                    existing=s.get(DocumentReference,prior.id);existing.object_id=object_id;existing.metadata_json=metadata
        with self.sessions.begin() as s:
            cap=s.get(GrantCapture,capture_id)
            document_refs=list(s.scalars(select(DocumentReference).where(DocumentReference.capture_id==capture_id)))
            cap.document_coverage='complete' if document_refs and all(r.object_id for r in document_refs) else ('partial' if document_refs else 'unknown')
            cap.regulatory_coverage='unknown' if not document_refs else ('partial' if any(not r.object_id for r in document_refs) else 'documented')

    def sync(self, *, source=None, identifier=None, stages=None, dry_run=False, progress=None):
        selected=self._db_grants(source,identifier)
        if dry_run:return {'grants':len(selected),'stages':stages or ['process','chunk','lexical','embed','classify','grant-index'],'dry_run':True}
        stages=stages or ['process','chunk','lexical','embed','classify','grant-index']
        if not selected:return {'grants':0,'stages':{name:{'processed':0} for name in stages},'status':[]}
        run_id=str(uuid.uuid4())
        with self.sessions.begin() as s:s.add(PipelineRun(id=run_id,kind='sync',status='running',selection={'source':source,'identifier':identifier,'stages':stages}))
        outcomes={}
        funcs={'process':self.process,'chunk':self.chunk,'lexical':self.index_lexical,'embed':self.embed_documents,
          'classify':self.classify,'grant-index':self.index_grants}
        try:
            for stage in stages:
                if stage not in funcs:raise ValueError(f'Etapa desconocida: {stage}')
                if progress:progress({'stage':stage,'status':'started','grant_count':len(selected)})
                task_id=str(uuid.uuid4())
                with self.sessions.begin() as s:s.add(PipelineTask(id=task_id,run_id=run_id,stage=stage,target_id='selection',status='running',details={'grant_count':len(selected)}))
                try:outcomes[stage]=funcs[stage](grant_ids=selected)
                except Exception as exc:
                    with self.sessions.begin() as s:t=s.get(PipelineTask,task_id);t.status='failed';t.error=str(exc);t.updated_at=datetime.now(timezone.utc)
                    if progress:progress({'stage':stage,'status':'failed','error':str(exc)})
                    raise
                with self.sessions.begin() as s:t=s.get(PipelineTask,task_id);t.status='complete';t.details={**t.details,'result':outcomes[stage]};t.updated_at=datetime.now(timezone.utc)
                if progress:progress({'stage':stage,'status':'complete','result':outcomes[stage]})
            outcomes['status']=[self.status_one(gid) for gid in selected]
            with self.sessions.begin() as s:r=s.get(PipelineRun,run_id);r.status='complete';r.finished_at=datetime.now(timezone.utc);r.selection={**r.selection,'result':outcomes}
        except Exception as exc:
            with self.sessions.begin() as s:
                r=s.get(PipelineRun,run_id);r.status='failed';r.finished_at=datetime.now(timezone.utc);r.error=str(exc)
                for task in s.scalars(select(PipelineTask).where(PipelineTask.run_id==run_id,PipelineTask.status=='running')):
                    task.status='failed';task.error=str(exc);task.updated_at=datetime.now(timezone.utc)
            raise
        return outcomes

    def _db_grants(self,source=None,identifier=None):
        with self.sessions() as s:
            q=select(Grant.id)
            if source:q=q.where(Grant.source_id==source)
            if identifier is not None:q=q.where(Grant.official_id==str(identifier))
            return list(s.scalars(q.order_by(Grant.source_id,Grant.official_id)))

    def _active_processing_hash(self):
        cfg={**self.config.processing.options,'processor':self.config.processing.processor,'version':self.config.processing.version}
        return _hash(cfg)

    def _active_chunking_version(self):
        return StructuralConfig(target_tokens=self.config.chunking.target_tokens,max_tokens=self.config.chunking.max_tokens,
            overlap_tokens=self.config.chunking.overlap_tokens).fingerprint

    def _task(self,run_stage,entity_id,action):
        task_id=str(uuid.uuid4())
        with self.sessions.begin() as s:s.add(PipelineTask(id=task_id,run_id=run_stage,grant_id=entity_id,stage=str(action),target_id=entity_id,status='running'))
        try:
            result=action(entity_id)
            with self.sessions.begin() as s:t=s.get(PipelineTask,task_id);t.status='complete';t.details=result or {};t.updated_at=datetime.now(timezone.utc)
            return result
        except Exception as exc:
            with self.sessions.begin() as s:t=s.get(PipelineTask,task_id);t.status='failed';t.error=str(exc);t.updated_at=datetime.now(timezone.utc)
            raise

    def process(self, *, grant_ids=None):
        created=0
        with self.sessions() as s:
            refs=list(s.execute(select(DocumentObject,DocumentReference).join(DocumentReference,DocumentReference.object_id==DocumentObject.id)
                .where(DocumentReference.grant_id.in_(grant_ids) if grant_ids else True)))
            latest={g:s.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==g).order_by(GrantCapture.version.desc()).limit(1))
                    for g in {ref.grant_id for _,ref in refs}}
            refs=[(obj,ref) for obj,ref in refs if ref.capture_id==latest.get(ref.grant_id)]
            work={obj.id:obj for obj,ref in refs}
            api_description_ids={obj.id for obj,ref in refs if ref.role=='api_description'}
        for obj in work.values():
            cfg={**self.config.processing.options,'processor':self.config.processing.processor,'version':self.config.processing.version}
            config_hash=self._active_processing_hash()
            with self.sessions() as s:existing=s.scalar(select(DocumentRepresentation.id).where(DocumentRepresentation.object_id==obj.id,
              DocumentRepresentation.processor==self.config.processing.processor,DocumentRepresentation.version==self.config.processing.version,DocumentRepresentation.config_hash==config_hash))
            if existing:continue
            source=self.storage.root/obj.original_path
            task_id=str(uuid.uuid4())
            with self.sessions.begin() as s:s.add(ProcessingTask(id=task_id,object_id=obj.id,processor=self.config.processing.processor,
              version=self.config.processing.version,config=cfg,status='running'))
            try:
                if obj.id in api_description_ids:
                    from ..processing import _strip_html
                    original=source.read_text(encoding='utf-8',errors='replace')
                    markdown=_strip_html(original) if re.search(r'</?[A-Za-z][^>]*>',original) else original
                    output={'document_json':{'text':markdown},'markdown':markdown,'language':None,'api_description':True}
                else:
                    if self.processor is None:raise RuntimeError('No hay procesador documental configurado; inyecte Docling o un procesador simulado.')
                    output=self.processor.process(source)
                files=[]
                kinds=[('normalized_json','document_json','.json'),('markdown','markdown','.md')] if output.get('api_description') else [('docling_json','document_json','.json'),('markdown','markdown','.md')]
                for kind,key,suffix in kinds:
                    if key not in output or output[key] is None:continue
                    content=output[key] if isinstance(output[key],bytes) else (_json(output[key]).encode() if kind=='docling_json' else str(output[key]).encode())
                    path,digest=self.storage.put(content,derived=True,suffix=suffix)
                    files.append((kind,path.relative_to(self.storage.root).as_posix(),digest))
                with self.sessions.begin() as s:
                    for kind,path,digest in files:s.add(DocumentRepresentation(id=str(uuid.uuid4()),object_id=obj.id,task_id=task_id,
                      processor=self.config.processing.processor,version=self.config.processing.version,config_hash=config_hash,
                      kind=kind,path=path,content_sha256=digest,language=output.get('language')))
                    task=s.get(ProcessingTask,task_id);task.status='complete';task.finished_at=datetime.now(timezone.utc)
                created+=len(files)
            except Exception as exc:
                with self.sessions.begin() as s:t=s.get(ProcessingTask,task_id);t.status='failed';t.error=str(exc);t.finished_at=datetime.now(timezone.utc)
                raise
        return {'representations_created':created,'objects_seen':len(work)}

    def chunk(self, *, grant_ids=None):
        chunk_count=0; occurrence_count=0
        with self.sessions() as s:
            q=select(DocumentRepresentation,DocumentObject).join(DocumentObject,DocumentObject.id==DocumentRepresentation.object_id)
            if grant_ids:q=q.join(DocumentReference,DocumentReference.object_id==DocumentObject.id).where(DocumentReference.grant_id.in_(grant_ids))
            representations=list(s.execute(q).unique())
            latest={g:s.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==g).order_by(GrantCapture.version.desc()).limit(1))
                    for g in {ref.grant_id for ref in s.scalars(select(DocumentReference))}}
            active_refs=list(s.scalars(select(DocumentReference).where(DocumentReference.object_id.is_not(None),DocumentReference.grant_id.in_(grant_ids) if grant_ids else True)))
            active_object_ids={ref.object_id for ref in active_refs if ref.capture_id==latest.get(ref.grant_id)}
            active_config=self._active_processing_hash()
            representations=[(rep,obj) for rep,obj in representations if obj.id in active_object_ids and rep.config_hash==active_config
                and rep.processor==self.config.processing.processor and rep.version==str(self.config.processing.version)]
            has_structured={rep.object_id for rep,obj in representations if rep.kind in {'docling_json','normalized_json'}}
        config=StructuralConfig(target_tokens=self.config.chunking.target_tokens,max_tokens=self.config.chunking.max_tokens,
          overlap_tokens=self.config.chunking.overlap_tokens)
        chunker=StructuralChunker(config)
        for rep,obj in representations:
            if rep.kind=='markdown' and rep.object_id in has_structured:continue
            indexed_id=_id('indexed',rep.id)
            with self.sessions.begin() as s:
                indexed=s.get(IndexedDocument,indexed_id)
                if indexed is None:s.add(IndexedDocument(id=indexed_id,representation_id=rep.id))
            path=self.storage.root/rep.path
            try:
                data=json.loads(path.read_text(encoding='utf-8')) if rep.kind=='docling_json' else {'text':path.read_text(encoding='utf-8')}
            except Exception:continue
            blocks=self._blocks(data,rep.kind)
            chunk_rows,limits=chunker.chunk(indexed_id,rep.kind,rep.content_sha256,blocks)
            with self.sessions.begin() as s:
                for item in chunk_rows:
                    row=s.get(Chunk,item.chunk_id)
                    locator=dict(item.locator);locator['context_text']=item.context_text
                    if row is None:
                        row=Chunk(id=item.chunk_id,indexed_document_id=indexed_id,content_hash=sha256(item.text.encode()).hexdigest(),
                          text=item.text,position=item.position,locator=locator,page_start=item.page_start,page_end=item.page_end,
                          section_hierarchy=item.section_hierarchy,chunking_version=item.chunking_version)
                        s.add(row);chunk_count+=1
                    current_refs=list(s.execute(select(DocumentReference,GrantCapture).join(GrantCapture,GrantCapture.id==DocumentReference.capture_id)
                       .where(DocumentReference.object_id==obj.id,DocumentReference.grant_id.in_(grant_ids) if grant_ids else True)))
                    for ref,cap in current_refs:
                        latest=s.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==cap.grant_id).order_by(GrantCapture.version.desc()).limit(1))
                        if latest!=cap.id:continue
                        occ_id=_id('occurrence',item.chunk_id,cap.id,ref.id)
                        if s.get(ChunkOccurrence,occ_id) is None:
                            s.add(ChunkOccurrence(id=occ_id,chunk_id=item.chunk_id,capture_id=cap.id,reference_id=ref.id,
                              relation=ref.role,provenance={'grant_id':ref.grant_id,'object_sha256':obj.sha256,'limitations':limits}));occurrence_count+=1
        return {'chunks_created':chunk_count,'occurrences_created':occurrence_count,'representations_seen':len(representations)}

    @staticmethod
    def _blocks(data,kind):
        if kind=='docling_json':
            from ..rag.chunking import StructuredDocumentReader
            reader=StructuredDocumentReader('.')
            return reader._docling_blocks(data)
        text_value=data.get('text') if isinstance(data,dict) else str(data)
        output=[]
        for i,para in enumerate(re.split(r'\n\s*\n',text_value or '')):
            para=para.strip()
            if para:output.append(DocumentBlock(block_type='paragraph',text=para,position=i,source_path=f'text/{i}',group_key='text'))
        return output

    def index_lexical(self, *, grant_ids=None):
        indexed=self._indexed_for(grant_ids);count=0
        chunking_version=self._active_chunking_version()
        with self.sessions.begin() as s:
            for idx in indexed:
                chunks=list(s.scalars(select(Chunk).where(Chunk.indexed_document_id==idx,Chunk.chunking_version==chunking_version).order_by(Chunk.position)))
                if not chunks:continue
                text_body='\n\n'.join(c.text for c in chunks);context='\n'.join(str(c.locator.get('context_text','')) for c in chunks)
                row=s.scalar(select(LexicalDocument).where(LexicalDocument.indexed_document_id==idx))
                if row is None:s.add(LexicalDocument(id=_id('lexical',idx),indexed_document_id=idx,text=text_body,context=context));count+=1
                elif row.text!=text_body or row.context!=context:row.text=text_body;row.context=context;count+=1
                for chunk in chunks:
                    chunk_context=' '.join(str(x) for x in [chunk.locator.get('context_text',''), *chunk.section_hierarchy] if x)
                    chunk_row=s.scalar(select(ChunkLexicalIndex).where(ChunkLexicalIndex.chunk_id==chunk.id))
                    if chunk_row is None:
                        s.add(ChunkLexicalIndex(id=_id('chunk-lexical',chunk.id),chunk_id=chunk.id,text=chunk.text,context=chunk_context));count+=1
                    elif chunk_row.text!=chunk.text or chunk_row.context!=chunk_context:
                        chunk_row.text=chunk.text;chunk_row.context=chunk_context;count+=1
        return {'lexical_documents_and_chunks_updated':count}

    def _indexed_for(self,grant_ids=None):
        with self.sessions() as s:
            q=select(IndexedDocument,DocumentRepresentation,DocumentObject,DocumentReference).join(DocumentRepresentation,IndexedDocument.representation_id==DocumentRepresentation.id).join(DocumentObject,DocumentRepresentation.object_id==DocumentObject.id).join(DocumentReference,DocumentReference.object_id==DocumentObject.id)
            refs=list(s.execute(q))
            grant_ids=grant_ids or None
            latest={g:s.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==g).order_by(GrantCapture.version.desc()).limit(1))
                    for g in {ref.grant_id for idx,rep,obj,ref in refs}}
            active=[]
            for idx,rep,obj,ref in refs:
                if grant_ids and ref.grant_id not in grant_ids:continue
                if ref.capture_id==latest.get(ref.grant_id) and rep.config_hash==self._active_processing_hash() and rep.processor==self.config.processing.processor and rep.version==str(self.config.processing.version):active.append(idx.id)
            return list(dict.fromkeys(active))

    def _profile(self):
        if self.embedding_provider is None:raise RuntimeError('No hay proveedor de embeddings configurado.')
        info=self.embedding_provider.describe()
        expected=self.config.embedding
        if info.dimensions!=expected.dimensions:raise ValueError(f'Dimensiones efectivas {info.dimensions}; configuración {expected.dimensions}.')
        if expected.model!='synthetic' and info.model!=expected.model:raise ValueError(f'Modelo efectivo {info.model} incompatible con perfil {expected.model}.')
        expected_revision=expected.revision
        effective_revision=info.effective_revision or info.requested_revision
        if expected_revision and expected.model!='synthetic' and effective_revision!=expected_revision:raise ValueError('La revisión de embeddings cargada no coincide con la revisión configurada.')
        if expected.model!='synthetic':
            effective_device=getattr(getattr(self.embedding_provider,'model',None),'device',None)
            if str(effective_device)!='cuda':raise RuntimeError(f'El modelo de embeddings no confirma ejecución CUDA efectiva: {effective_device!r}.')
        config={'model':info.model,'revision':info.effective_revision or info.requested_revision,'dimensions':info.dimensions,
          'normalization':expected.normalization,'dtype':expected.dtype,'document_prefix':expected.document_prefix,
          'length_policy':expected.length_policy,'max_sequence_length':expected.max_sequence_length}
        profile_id=_hash(config)
        with self.sessions.begin() as s:
            if s.get(EmbeddingProfile,profile_id) is None:s.add(EmbeddingProfile(id=profile_id,provider=type(self.embedding_provider).__name__,model=info.model,revision=config['revision'],dimensions=info.dimensions,config=config))
        return profile_id,config

    @staticmethod
    def _vector_blob(vector,dimensions,normalized=True):
        arr=np.asarray(vector,dtype=np.float32)
        if arr.shape!=(dimensions,):raise ValueError(f'Embedding inválido: forma {arr.shape}, se esperaba ({dimensions},).')
        if not np.isfinite(arr).all():raise ValueError('Embedding con valores no finitos.')
        norm=float(np.linalg.norm(arr))
        if normalized:
            if not math.isfinite(norm) or norm<=1e-12:raise ValueError('Embedding nulo o no finito; no se puede normalizar.')
            arr=arr/norm
        return arr.tobytes()

    @staticmethod
    def _valid_blob(blob,dimensions,normalized=True):
        if len(blob)!=dimensions*4:return False
        arr=np.frombuffer(blob,dtype=np.float32)
        if not np.isfinite(arr).all():return False
        return not normalized or abs(float(np.linalg.norm(arr))-1)<=1e-4

    def embed_documents(self, *, grant_ids=None):
        profile_id,profile=self._profile();indexed=self._indexed_for(grant_ids);inputs=[];records=[]
        with self.sessions() as s:
            for idx in indexed:
                for chunk in s.scalars(select(Chunk).where(Chunk.indexed_document_id==idx,Chunk.chunking_version==self._active_chunking_version()).order_by(Chunk.position)):
                    input_hash=_hash([profile_id,chunk.text,chunk.locator.get('context_text','')])
                    prior=s.scalar(select(ChunkEmbedding).where(ChunkEmbedding.profile_id==profile_id,ChunkEmbedding.chunk_id==chunk.id))
                    if prior and prior.input_hash==input_hash and prior.representation_hash==chunk.content_hash and self._valid_blob(prior.vector_blob,profile['dimensions'],profile['normalization'].startswith('l2')):continue
                    text_value=chunk.text
                    if profile['document_prefix']:text_value=profile['document_prefix']+text_value
                    inputs.append(text_value);records.append((chunk.id,input_hash,chunk.content_hash))
        vectors=self.embedding_provider.embed_documents(inputs) if inputs else []
        if len(vectors)!=len(records):raise ValueError('El proveedor devolvió un número incorrecto de embeddings.')
        count=0
        with self.sessions.begin() as s:
            for (chunk_id,input_hash,rep_hash),vector in zip(records,vectors):
                blob=self._vector_blob(vector,profile['dimensions'],profile['normalization'].startswith('l2'))
                row=s.scalar(select(ChunkEmbedding).where(ChunkEmbedding.profile_id==profile_id,ChunkEmbedding.chunk_id==chunk_id))
                values=dict(vector_blob=blob,input_hash=input_hash,dimensions=profile['dimensions'],dtype='float32',normalized=profile['normalization'].startswith('l2'),representation_hash=rep_hash)
                if row is None:s.add(ChunkEmbedding(id=str(uuid.uuid4()),profile_id=profile_id,chunk_id=chunk_id,**values))
                else:
                    for k,v in values.items():setattr(row,k,v)
                count+=1
        return {'profile_id':profile_id,'embeddings_created_or_repaired':count}

    def classify(self, *, grant_ids=None):
        if self.classifier is None:return {'classified':0,'pending':len(grant_ids or self._db_grants()),'reason':'provider_not_configured'}
        count=0
        with self.sessions() as s: grants=list(s.scalars(select(Grant).where(Grant.id.in_(grant_ids) if grant_ids else True)))
        for grant in grants:
            context=self._classification_context(grant);fingerprint=_hash(context)
            with self.sessions() as s:
                current=self.current_characterization(s,grant)
            if current:continue
            started=datetime.now(timezone.utc)
            try:
                output=self.classifier.classify(context,model=self.config.models.classification)
                result=output.get('result',output) if isinstance(output,dict) else output
                from ..agent001.classification import validate_characterization
                result=validate_characterization(result)
            except Exception as exc:
                with self.sessions.begin() as s:s.add(ModelInference(id=str(uuid.uuid4()),requested_model=self.config.models.classification,
                    status='failed',error=f'{type(exc).__name__}: {exc}',attempts=[{'prompt_version':'agent-001-v2','started_at':started.isoformat()}]))
                continue
            effective_identity=output.get('effective_model') if isinstance(output,dict) else None
            effective_name=effective_identity.get('name') if isinstance(effective_identity,dict) else None
            effective_digest=effective_identity.get('digest') if isinstance(effective_identity,dict) else None
            model_id=(f'{effective_name}@{str(effective_digest)[:12]}' if effective_name and effective_digest else
                (output.get('model',self.config.models.classification) if isinstance(output,dict) else self.config.models.classification))
            prompt_version=output.get('prompt_version','agent-001-v2') if isinstance(output,dict) else 'agent-001-v2'
            classifier_version=output.get('classifier_version',prompt_version) if isinstance(output,dict) else prompt_version
            limits=self.config.inference.per_role.get('classification',{})
            configuration_fingerprint=_hash({'model':self.config.models.classification,'prompt':'agent-001-v2',
                'context_tokens':limits.get('context_tokens',self.config.inference.context_tokens),
                'max_output_tokens':limits.get('max_output_tokens',self.config.inference.max_output_tokens)})
            inference_id=str(uuid.uuid4());classification=GrantClassification(id=str(uuid.uuid4()),grant_id=grant.id,
              model_id=model_id,
              prompt_version=prompt_version,classifier_version=classifier_version,configuration_fingerprint=configuration_fingerprint,
              status='complete',inference_id=inference_id,result=result,context_fingerprint=fingerprint)
            with self.sessions.begin() as s:
                s.add(ModelInference(id=inference_id,requested_model=self.config.models.classification,
                  effective_model=classification.model_id,tokens_input=output.get('input_tokens') if isinstance(output,dict) else None,
                  tokens_output=output.get('output_tokens') if isinstance(output,dict) else None,latency_ms=output.get('latency_ms') if isinstance(output,dict) else None,
                  status='complete',attempts=[{'prompt_version':classification.prompt_version,'started_at':started.isoformat(),
                    'effective_model_identity':effective_identity,'preflight':output.get('preflight') if isinstance(output,dict) else None}]))
                s.flush()
                s.add(classification)
            count+=1
        return {'classified':count,'pending':0}

    def index_grants(self, *, grant_ids=None):
        profile_id,profile=self._profile();count=0
        with self.sessions() as s:grants=list(s.scalars(select(Grant).where(Grant.id.in_(grant_ids) if grant_ids else True)))
        for grant in grants:
            context=self._classification_context(grant);context_fingerprint=_hash(context)
            with self.sessions() as s:
                cls=self.current_characterization(s,grant)
            official={k:getattr(grant,k) for k in ('source_id','official_id','title','description','program','awarding_body','opening_at','closing_at','indefinite_deadline','deadline_original','official_status','budget_amount','currency','official_url','source_metadata')}
            text_body='\n'.join(f'{k}: {v}' for k,v in official.items() if v not in (None,'',{},[]))
            fingerprint=_hash([official,cls.context_fingerprint if cls else None,cls.result if cls else None]);representation_id=_id('grant-representation',grant.id,fingerprint)
            if cls:text_body+='\n\nCaracterización: '+_json(cls.result)
            with self.sessions.begin() as s:
                rep=s.get(GrantSearchRepresentation,representation_id)
                if rep is None:s.add(GrantSearchRepresentation(id=representation_id,grant_id=grant.id,version='metadata+classification-v1',text=text_body,fingerprint=fingerprint))
                s.flush()
                lex=s.scalar(select(GrantLexicalIndex).where(GrantLexicalIndex.grant_id==grant.id,GrantLexicalIndex.representation_id==representation_id))
                if lex is None:s.add(GrantLexicalIndex(id=_id('grant-lexical',representation_id),grant_id=grant.id,representation_id=representation_id,text=text_body))
            input_text=profile['document_prefix']+text_body if profile['document_prefix'] else text_body
            input_hash=_hash([profile_id,fingerprint]);
            with self.sessions() as s:existing=s.scalar(select(GrantEmbedding).where(GrantEmbedding.profile_id==profile_id,GrantEmbedding.grant_id==grant.id,GrantEmbedding.representation_id==representation_id))
            if existing and existing.representation_hash==fingerprint and self._valid_blob(existing.vector_blob,profile['dimensions'],profile['normalization'].startswith('l2')):continue
            vector=self.embedding_provider.embed_documents([input_text])[0];blob=self._vector_blob(vector,profile['dimensions'],profile['normalization'].startswith('l2'))
            with self.sessions.begin() as s:
                row=s.scalar(select(GrantEmbedding).where(GrantEmbedding.profile_id==profile_id,GrantEmbedding.grant_id==grant.id,GrantEmbedding.representation_id==representation_id))
                vals={'vector_blob':blob,'dimensions':profile['dimensions'],'dtype':'float32','normalized':profile['normalization'].startswith('l2'),'representation_hash':fingerprint}
                if row is None:s.add(GrantEmbedding(id=str(uuid.uuid4()),profile_id=profile_id,grant_id=grant.id,representation_id=representation_id,**vals))
                else:
                    for k,v in vals.items():setattr(row,k,v)
            count+=1
        return {'grant_vectors_created_or_repaired':count}

    @staticmethod
    def _classification_context(grant):
        context={k:getattr(grant,k) for k in ('title','description','program','awarding_body','official_status','budget_amount','official_url')}
        context.update(_mapping(grant.source_metadata))
        return context

    def current_characterization(self, session, grant):
        """Una sola regla para indexación y búsqueda; nunca elige por fecha solamente."""
        return resolve_characterization(session,grant,self.config)

    def search_grants(self, query, *, source=None, identifier=None, temporal=None, temporal_states=None,
                      opening_from=None, opening_to=None, closing_from=None, closing_to=None,
                      overlaps_from=None, overlaps_to=None, include_historical=False,
                      reference_date=None, limit=None):
        profile_id,_=self._profile();limit=limit or self.config.retrieval.final_top_k
        with self.sessions() as s:
            q=select(Grant)
            if source:q=q.where(Grant.source_id==source)
            if identifier is not None:q=q.where(Grant.official_id==str(identifier))
            grants=list(s.scalars(q))
            grants=filter_grants_temporally(grants,temporal=temporal,temporal_states=temporal_states,
                opening_from=opening_from,opening_to=opening_to,closing_from=closing_from,closing_to=closing_to,
                overlaps_from=overlaps_from,overlaps_to=overlaps_to,include_historical=include_historical,
                reference_date=reference_date,direct_identifier=identifier is not None)
            current_reps={};current_ids=set()
            for grant in grants:
                context_fingerprint=_hash(self._classification_context(grant))
                cls=self.current_characterization(s,grant)
                official={k:getattr(grant,k) for k in ('source_id','official_id','title','description','program','awarding_body','opening_at','closing_at','indefinite_deadline','deadline_original','official_status','budget_amount','currency','official_url','source_metadata')}
                fingerprint=_hash([official,cls.context_fingerprint if cls else None,cls.result if cls else None])
                rep_id=_id('grant-representation',grant.id,fingerprint);current_reps[grant.id]=rep_id;current_ids.add(rep_id)
            ids={g.id for g in grants};lex=[];vec=[]
            match_query=' OR '.join('"'+t.replace('"','')+'"' for t in re.findall(r'\w+',query) if t)
            if ids and current_ids and match_query:
                # Aplicar filtros y representaciones actuales en SQL antes del ranking.
                grant_marks=','.join(f':g{i}' for i,_ in enumerate(ids));rep_marks=','.join(f':r{i}' for i,_ in enumerate(current_ids))
                params={'q':match_query,**{f'g{i}':x for i,x in enumerate(ids)},**{f'r{i}':x for i,x in enumerate(current_ids)}}
                rows=s.execute(text(f'SELECT gli.grant_id, gli.representation_id, bm25(grant_fts) score FROM grant_fts JOIN grant_lexical_index gli ON gli.rowid=grant_fts.rowid WHERE grant_fts MATCH :q AND gli.grant_id IN ({grant_marks}) AND gli.representation_id IN ({rep_marks})'),params).all()
                best={}
                for gid,rep_id,score in rows:
                    if current_reps.get(gid)==rep_id and (gid not in best or score<best[gid]):best[gid]=float(score)
                lex=list(best.items())
            if ids:
                qvec=np.asarray(self.embedding_provider.embed_queries([self.config.embedding.query_prefix+query])[0],dtype=np.float32)
                if qvec.shape!=(self.config.embedding.dimensions,) or not np.isfinite(qvec).all():raise ValueError('Embedding de consulta inválido.')
                norm=float(np.linalg.norm(qvec))
                if norm<=1e-12:raise ValueError('Embedding de consulta nulo.')
                qvec=qvec/norm
                for emb in s.scalars(select(GrantEmbedding).where(GrantEmbedding.profile_id==profile_id,GrantEmbedding.grant_id.in_(ids),GrantEmbedding.representation_id.in_(current_ids or {'__none__'}))):
                    if self._valid_blob(emb.vector_blob,emb.dimensions,emb.normalized):vec.append((emb.grant_id,float(np.dot(qvec,np.frombuffer(emb.vector_blob,dtype=np.float32)))))
        results=self._fuse(grants,lex,vec,limit)
        for item in results:item['representation_id']=current_reps[item['grant'].id]
        with self.sessions.begin() as s:
            run=SearchRun(id=str(uuid.uuid4()),kind='grant',query=query,filters={'source':source,'identifier':identifier,
                'temporal':temporal,'temporal_states':sorted(temporal_states or []),'opening_from':opening_from,'opening_to':opening_to,
                'closing_from':closing_from,'closing_to':closing_to,'overlaps_from':overlaps_from,'overlaps_to':overlaps_to,
                'include_historical':include_historical or temporal=='any','reference_date':str(reference_date) if reference_date is not None else None},profile_id=profile_id);s.add(run);s.flush()
            for item in results:s.add(SearchResult(id=str(uuid.uuid4()),run_id=run.id,grant_id=item['grant'].id,representation_id=current_reps[item['grant'].id],
                final_position=item['position'],lexical_position=item['lexical_position'],vector_position=item['vector_position'],
                lexical_score=item.get('lexical_score'),vector_score=item.get('vector_score'),rrf_score=item['score']))
        return results

    def catalog_grants(self,*,source=None,identifier=None,temporal_states=None,opening_from=None,opening_to=None,
            closing_from=None,closing_to=None,overlaps_from=None,overlaps_to=None,include_historical=False,reference_date=None):
        with self.sessions() as session:
            query=select(Grant)
            if source:query=query.where(Grant.source_id==source)
            if identifier is not None:query=query.where(Grant.official_id==str(identifier))
            grants=list(session.scalars(query.order_by(Grant.source_id,Grant.official_id)))
        return filter_grants_temporally(grants,temporal_states=temporal_states,opening_from=opening_from,opening_to=opening_to,
            closing_from=closing_from,closing_to=closing_to,overlaps_from=overlaps_from,overlaps_to=overlaps_to,
            include_historical=include_historical,reference_date=reference_date,direct_identifier=identifier is not None)

    def search_documents(self, query, *, grant_id=None, capture_id=None, representation_ids=None, limit=10):
        profile_id,_=self._profile();limit=limit or self.config.retrieval.final_top_k
        from ..agent001.search import _lexical_terms
        words=_lexical_terms(query);match_query=' OR '.join('"'+x.replace('"','')+'"' for x in words)
        with self.sessions() as s:
            q=select(Chunk,ChunkOccurrence,DocumentRepresentation,GrantCapture).join(ChunkOccurrence,ChunkOccurrence.chunk_id==Chunk.id).join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id).join(IndexedDocument,IndexedDocument.id==Chunk.indexed_document_id).join(DocumentRepresentation,DocumentRepresentation.id==IndexedDocument.representation_id)
            q=q.where(DocumentRepresentation.processor==self.config.processing.processor,
                DocumentRepresentation.version==str(self.config.processing.version),DocumentRepresentation.config_hash==self._active_processing_hash(),
                Chunk.chunking_version==self._active_chunking_version())
            if grant_id:q=q.where(GrantCapture.grant_id==grant_id)
            if capture_id:q=q.where(GrantCapture.id==capture_id)
            if representation_ids is not None:q=q.where(DocumentRepresentation.id.in_(representation_ids or {'__none__'}))
            rows=list(s.execute(q).unique());current=[]
            for chunk,occ,rep,cap in rows:
                latest=s.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==cap.grant_id).order_by(GrantCapture.version.desc()).limit(1))
                if latest==cap.id:current.append((chunk,occ,rep,cap))
            current_by_id={row[0].id:row for row in current}
            origins={}
            for chunk,occ,rep,cap in current:
                origins.setdefault(chunk.id,[]).append({'grant_id':cap.grant_id,'capture_id':cap.id,
                    'reference_id':occ.reference_id,'relation':occ.relation,'provenance':occ.provenance})
            lexical=[];vector=[]
            if match_query and current_by_id:
                marks=','.join(f':c{x}' for x,_ in enumerate(current_by_id));params={'q':match_query,**{f'c{x}':v for x,v in enumerate(current_by_id)}}
                rows=s.execute(text(f'SELECT cli.chunk_id,bm25(chunk_fts) score FROM chunk_fts JOIN chunk_lexical_index cli ON cli.rowid=chunk_fts.rowid WHERE chunk_fts MATCH :q AND cli.chunk_id IN ({marks}) ORDER BY score'),params).all()
                lexical=[(cid,float(score),float(score)) for cid,score in rows]
            qvec=np.asarray(self.embedding_provider.embed_queries([self.config.embedding.query_prefix+query])[0],dtype=np.float32)
            if qvec.shape!=(self.config.embedding.dimensions,) or not np.isfinite(qvec).all():raise ValueError('Embedding de consulta inválido.')
            qnorm=float(np.linalg.norm(qvec))
            if qnorm<=1e-12:raise ValueError('Embedding de consulta nulo.')
            qvec=qvec/qnorm
            if current_by_id:
                for emb in s.scalars(select(ChunkEmbedding).where(ChunkEmbedding.profile_id==profile_id,ChunkEmbedding.chunk_id.in_(current_by_id))):
                    if self._valid_blob(emb.vector_blob,emb.dimensions,emb.normalized):vector.append((emb.chunk_id,float(np.dot(qvec,np.frombuffer(emb.vector_blob,dtype=np.float32)))))
        lex_order=sorted(lexical,key=lambda x:(x[1],x[0]))[:self.config.retrieval.lexical_top_k]
        vec_order=sorted(vector,key=lambda x:(-x[1],x[0]))[:self.config.retrieval.vector_top_k]
        lex_rank={cid:i for i,(cid,_,_) in enumerate(lex_order,1)};vec_rank={cid:i for i,(cid,_) in enumerate(vec_order,1)}
        lex_score={cid:score for cid,_,score in lexical};vec_score=dict(vector);scores={}
        for cid,rank in lex_rank.items():scores[cid]=scores.get(cid,0)+self.config.retrieval.lexical_weight/(self.config.retrieval.rrf_k+rank)
        for cid,rank in vec_rank.items():scores[cid]=scores.get(cid,0)+self.config.retrieval.vector_weight/(self.config.retrieval.rrf_k+rank)
        ordered=sorted(scores,key=lambda cid:(-scores[cid],cid))[:limit]
        results=[]
        for pos,cid in enumerate(ordered,1):
            chunk,occ,rep,cap=current_by_id[cid]
            results.append({'chunk_id':cid,'grant_id':cap.grant_id,'capture_id':cap.id,'reference_id':occ.reference_id,
                'representation_id':rep.id,'text':chunk.text,'locator':chunk.locator,'occurrences':origins.get(cid,[]),'score':scores[cid],
              'position':pos,'lexical_position':lex_rank.get(cid),'vector_position':vec_rank.get(cid),
              'lexical_score':lex_score.get(cid),'vector_score':vec_score.get(cid)})
        with self.sessions.begin() as s:
            run=SearchRun(id=str(uuid.uuid4()),kind='document',query=query,filters={'grant_id':grant_id,'capture_id':capture_id,
                'representation_ids':list(representation_ids) if representation_ids is not None else None},profile_id=profile_id);s.add(run);s.flush()
            for item in results:s.add(SearchResult(id=str(uuid.uuid4()),run_id=run.id,grant_id=item['grant_id'],chunk_id=item['chunk_id'],
                document_representation_id=item['representation_id'],capture_id=item['capture_id'],reference_id=item['reference_id'],
                final_position=item['position'],lexical_position=item['lexical_position'],vector_position=item['vector_position'],
                lexical_score=item['lexical_score'],vector_score=item['vector_score'],rrf_score=item['score']))
        return results

    def _fuse(self,grants,lex,vec,limit):
        maps=[]
        lexical=sorted(lex,key=lambda x:x[1])[:self.config.retrieval.lexical_top_k]
        vector=sorted(vec,key=lambda x:x[1],reverse=True)[:self.config.retrieval.vector_top_k]
        for rows in (lexical,vector):maps.append({row[0]:rank for rank,row in enumerate(rows,1)})
        scores={}
        k=self.config.retrieval.rrf_k
        for weight,m in zip((self.config.retrieval.lexical_weight,self.config.retrieval.vector_weight),maps):
            for gid,rank in m.items():scores[gid]=scores.get(gid,0)+weight/(k+rank)
        positions=[]
        lex_scores={gid:score for gid,score in lexical};vec_scores={gid:score for gid,score in vector}
        for rank,(gid,score) in enumerate(sorted(scores.items(),key=lambda x:(-x[1],x[0])),1):positions.append((gid,score,rank,maps[0].get(gid),maps[1].get(gid)))
        by_id={g.id:g for g in grants}
        return [{'grant':by_id[gid],'score':score,'position':rank,'lexical_position':lr,'vector_position':vr,
                 'lexical_score':lex_scores.get(gid),'vector_score':vec_scores.get(gid),
                 'temporal_state':temporal_status(by_id[gid]),'official_cancellation':officially_cancelled(by_id[gid])} for gid,score,rank,lr,vr in positions[:limit]]

    def status_one(self,grant_id):
        with self.sessions() as s:
            grant=s.get(Grant,grant_id)
            if grant is None:raise KeyError(grant_id)
            return {'grant_id':grant.id,'source_id':grant.source_id,'official_id':grant.official_id,
                'title':grant.title,**preparation_status(s,grant_id,application=self.config,storage=self.storage)}
    def status(self, *, source=None, identifier=None):
        output=[]
        for gid in self._db_grants(source,identifier):output.append(self.status_one(gid))
        return output
    def check(self, *, source=None, identifier=None):
        issues=[]
        scoped_grants=self._db_grants(source,identifier) if source or identifier is not None else None
        with self.sessions() as s:
            fk=s.execute(text('PRAGMA foreign_key_check')).all()
            if fk:issues.append({'code':'foreign_key_check','rows':[tuple(x) for x in fk]})
            integrity=s.execute(text('PRAGMA integrity_check')).scalar()
            if integrity!='ok':issues.append({'code':'sqlite_integrity','detail':integrity})
            object_query=select(DocumentObject)
            representation_query=select(DocumentRepresentation)
            if scoped_grants is not None:
                scoped_objects=set(s.scalars(select(DocumentReference.object_id).where(DocumentReference.grant_id.in_(scoped_grants),DocumentReference.object_id.is_not(None))))
                object_query=object_query.where(DocumentObject.id.in_(scoped_objects or {'__none__'}))
                representation_query=representation_query.where(DocumentRepresentation.object_id.in_(scoped_objects or {'__none__'}))
            objects=list(s.scalars(object_query));representations=list(s.scalars(representation_query))
            profiles={p.id:p for p in s.scalars(select(EmbeddingProfile))}
            rep_ids={r.id for r in representations}
            indexed_ids=set(s.scalars(select(IndexedDocument.id).where(IndexedDocument.representation_id.in_(rep_ids or {'__none__'}))))
            chunk_ids=set(s.scalars(select(Chunk.id).where(Chunk.indexed_document_id.in_(indexed_ids or {'__none__'}))))
            latest_captures={}
            for grant_id in {row[0] for row in s.execute(select(GrantCapture.grant_id,GrantCapture.id).order_by(GrantCapture.version.desc()))}:
                latest_captures[grant_id]=s.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==grant_id).order_by(GrantCapture.version.desc()).limit(1))
            if scoped_grants is not None:latest_captures={gid:cid for gid,cid in latest_captures.items() if gid in scoped_grants}
            eligible_rows=s.execute(select(Chunk.id,Chunk.indexed_document_id,ChunkOccurrence.capture_id,GrantCapture.grant_id,
                DocumentRepresentation.processor,DocumentRepresentation.version,DocumentRepresentation.config_hash,Chunk.chunking_version)
                .join(ChunkOccurrence,ChunkOccurrence.chunk_id==Chunk.id).join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id)
                .join(IndexedDocument,IndexedDocument.id==Chunk.indexed_document_id)
                .join(DocumentRepresentation,DocumentRepresentation.id==IndexedDocument.representation_id)).all()
            expected_chunks={row[0] for row in eligible_rows if latest_captures.get(row[3])==row[2]
                and row[4]==self.config.processing.processor and row[5]==str(self.config.processing.version)
                and row[6]==self._active_processing_hash() and row[7]==self._active_chunking_version()}
            existing_chunk_lex=set(s.scalars(select(ChunkLexicalIndex.chunk_id).where(ChunkLexicalIndex.chunk_id.in_(expected_chunks or {'__none__'}))))
            missing_lexical=expected_chunks-existing_chunk_lex
            embeddings=list(s.scalars(select(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_(chunk_ids or {'__none__'}))))
            grant_query=select(GrantSearchRepresentation)
            if scoped_grants is not None:grant_query=grant_query.where(GrantSearchRepresentation.grant_id.in_(scoped_grants or {'__none__'}))
            grant_reps=list(s.scalars(grant_query));grant_rep_ids={x.id for x in grant_reps}
            grant_embeddings=list(s.scalars(select(GrantEmbedding).where(GrantEmbedding.representation_id.in_(grant_rep_ids or {'__none__'}))))
            expected_grants=set(scoped_grants) if scoped_grants is not None else set(s.scalars(select(Grant.id)))
            grants_with_rep={r.grant_id for r in grant_reps}
            grant_lexical_reps=set(s.scalars(select(GrantLexicalIndex.representation_id).where(GrantLexicalIndex.representation_id.in_(grant_rep_ids or {'__none__'}))))
            chunk_hashes={c.id:c.content_hash for c in s.scalars(select(Chunk).where(Chunk.id.in_(chunk_ids or {'__none__'})))}
            grant_fingerprints={r.id:r.fingerprint for r in grant_reps}
        with self.sessions.begin() as s:
            for table in ('document_fts','chunk_fts','grant_fts'):
                try:s.execute(text(f"INSERT INTO {table}({table},rank) VALUES('integrity-check',1)"))
                except Exception as exc:issues.append({'code':'fts_integrity','table':table,'detail':str(exc)})
        for obj in objects:
            if not self.storage.verify_path(obj.original_path,obj.sha256,obj.size_bytes):issues.append({'code':'object_hash_mismatch','object_id':obj.id})
        for rep in representations:
            try:data=(self.storage.root/rep.path).read_bytes()
            except OSError:data=b''
            if not data or sha256(data).hexdigest()!=rep.content_sha256:issues.append({'code':'representation_hash_mismatch','representation_id':rep.id})
        for emb in embeddings:
            profile=profiles.get(emb.profile_id)
            if profile is None or profile.dimensions!=emb.dimensions or emb.dtype!='float32' or not self._valid_blob(emb.vector_blob,emb.dimensions,emb.normalized) or chunk_hashes.get(emb.chunk_id)!=emb.representation_hash:issues.append({'code':'embedding_invalid','embedding_id':emb.id})
        for emb in grant_embeddings:
            profile=profiles.get(emb.profile_id)
            if profile is None or profile.dimensions!=emb.dimensions or emb.dtype!='float32' or not self._valid_blob(emb.vector_blob,emb.dimensions,emb.normalized) or grant_fingerprints.get(emb.representation_id)!=emb.representation_hash:issues.append({'code':'embedding_invalid','embedding_id':emb.id})
        if missing_lexical:issues.append({'code':'chunk_lexical_coverage_missing','chunk_ids':sorted(missing_lexical)})
        expected_profile={'model':self.config.embedding.model,'revision':self.config.embedding.revision,
            'dimensions':self.config.embedding.dimensions,'normalization':self.config.embedding.normalization,
            'dtype':self.config.embedding.dtype,'document_prefix':self.config.embedding.document_prefix,
            'length_policy':self.config.embedding.length_policy,'max_sequence_length':self.config.embedding.max_sequence_length}
        active_profiles={p.id for p in profiles.values() if all(v is None or p.config.get(k)==v for k,v in expected_profile.items())}
        missing_grant_reps=expected_grants-grants_with_rep
        if missing_grant_reps:issues.append({'code':'grant_representation_coverage_missing','grant_ids':sorted(missing_grant_reps)})
        missing_grant_lexical={r.id for r in grant_reps if r.id not in grant_lexical_reps}
        if missing_grant_lexical:issues.append({'code':'grant_lexical_coverage_missing','representation_ids':sorted(missing_grant_lexical)})
        grant_vector_reps={e.representation_id for e in grant_embeddings if e.profile_id in active_profiles
            and self._valid_blob(e.vector_blob,e.dimensions,e.normalized) and e.representation_hash==grant_fingerprints.get(e.representation_id)}
        missing_grant_vectors={r.id for r in grant_reps}-grant_vector_reps
        if missing_grant_vectors:issues.append({'code':'grant_vector_coverage_missing','representation_ids':sorted(missing_grant_vectors),'profile_ids':sorted(active_profiles)})
        if expected_chunks:
            vector_chunks={e.chunk_id for e in embeddings if e.profile_id in active_profiles and e.chunk_id in expected_chunks
                and self._valid_blob(e.vector_blob,e.dimensions,e.normalized) and e.representation_hash==chunk_hashes.get(e.chunk_id)}
            missing_vectors=expected_chunks-vector_chunks
            if missing_vectors:issues.append({'code':'chunk_vector_coverage_missing','chunk_ids':sorted(missing_vectors),'profile_ids':sorted(active_profiles)})
        return {'ok':not issues,'issues':issues,'objects':len(objects),'representations':len(representations),'embeddings':len(embeddings)+len(grant_embeddings)}
