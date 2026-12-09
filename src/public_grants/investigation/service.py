"""Investigación documental persistida sobre el corpus común."""
from __future__ import annotations

from datetime import datetime, timezone
from difflib import SequenceMatcher
import json, uuid
import re, unicodedata

from sqlalchemy import func,or_,select

from ..knowledge import KnowledgeService
from ..persistence.models import (ActionExecution, Chunk, DocumentRepresentation, Evidence, Finding,
    FindingEvidence, Grant, GrantCapture, DocumentReference, DocumentObject, Investigation,
    ModelInference, PendingQuestion, IndexedDocument, Turn)
from ..documents.tokens import TokenEstimator
from .controller import InvestigationController
from .tools import InvestigationToolSupport, _overlap


def _now(): return datetime.now(timezone.utc).isoformat()


class InvestigationStore:
    """Persistencia de investigaciones sin almacenes de archivos auxiliares."""
    def __init__(self,sessions,knowledge,*,conversation_id=None,turn_id=None,model_service_traced=False):
        self.sessions=sessions;self.knowledge=knowledge;self.conversation_id=conversation_id;self.turn_id=turn_id
        self.model_service_traced=model_service_traced
    def create(self, evaluation_id, manifest, memory):
        with self.sessions.begin() as s:
            grant=s.scalar(select(Grant).where(Grant.source_id==manifest['call']['source'],Grant.official_id==str(manifest['call']['identifier'])))
            if grant is None: raise KeyError('Convocatoria inexistente en el catálogo operativo.')
            row=Investigation(id=evaluation_id,grant_id=grant.id,document_fingerprint=manifest['document_identity']['fingerprint'],
                status='pending',memory=memory,objective=manifest['objective'],scope={'scope':manifest['scope'],'manifest':manifest},
                configuration_fingerprint=manifest.get('configuration_fingerprint',''))
            s.add(row)
    def _row(self,s,eid):
        row=s.get(Investigation,eid)
        if row is None: raise KeyError(f'No existe la investigación {eid}.')
        return row
    def manifest(self,eid):
        with self.sessions() as s:
            row=self._row(s,eid); value=dict((row.scope or {}).get('manifest',{})); value['status']=row.status
            value['document_identity']={'fingerprint':row.document_fingerprint}
            return value
    def memory(self,eid):
        with self.sessions() as s:return dict(self._row(s,eid).memory or {})
    def save_manifest(self,eid,value):
        with self.sessions.begin() as s:
            row=self._row(s,eid);row.status=value.get('status',row.status);scope=dict(row.scope or {});scope['manifest']=value;row.scope=scope
    def save_memory(self,eid,value):
        with self.sessions.begin() as s:
            row=self._row(s,eid);row.memory=value
            existing={f.attributes.get('external_id'):f for f in s.scalars(select(Finding).where(Finding.investigation_id==eid))}
            for item in value.get('findings',[]):
                ext=item['id'];finding=existing.get(ext)
                if finding is None:
                    finding=Finding(id=str(uuid.uuid4()),investigation_id=eid,kind=item.get('kind','requirement'),text=item['statement'],status='active',attributes={**item,'external_id':ext});s.add(finding);s.flush()
                else:
                    finding.kind=item.get('kind','requirement');finding.text=item['statement'];finding.attributes={**item,'external_id':ext}
                s.execute(FindingEvidence.__table__.delete().where(FindingEvidence.finding_id==finding.id))
                for external_eid in item.get('evidence_ids',[]):
                    evidence=self._evidence_by_external(s,eid,external_eid)
                    if evidence:s.add(FindingEvidence(finding_id=finding.id,evidence_id=evidence.id,relation='supports'))
            active={item['id'] for item in value.get('findings',[])}
            for ext,finding in existing.items():
                if ext not in active:finding.status='retired'
            current={q.text:q for q in s.scalars(select(PendingQuestion).where(PendingQuestion.investigation_id==eid))}
            for item in value.get('pending_questions',[]):
                if item not in current:s.add(PendingQuestion(id=str(uuid.uuid4()),investigation_id=eid,text=item,status='open'))
            for text,q in current.items():
                if text not in value.get('pending_questions',[]):q.status='resolved'
    def append_action(self,eid,value):
        with self.sessions.begin() as s:
            self._row(s,eid)
            iteration=value.get('iteration'); name=value.get('action','unknown')
            found=next((x for x in s.scalars(select(ActionExecution).where(ActionExecution.name.like('investigation:%')))
                if (x.input or {}).get('investigation_id')==eid and (x.input or {}).get('iteration')==iteration),None)
            if found:return
            s.add(ActionExecution(id=str(uuid.uuid4()),conversation_id=self.conversation_id,turn_id=self.turn_id,
                name='investigation:'+name,input={'investigation_id':eid,'iteration':iteration,'arguments':value.get('arguments',{})},
                output=value.get('result'),status=value.get('status','completed'),error=json.dumps(value.get('error'),ensure_ascii=False) if value.get('error') else None,
                attempts=[value]))
    def actions(self,eid):
        with self.sessions() as s:
            rows=list(s.scalars(select(ActionExecution).where(ActionExecution.name.like('investigation:%')).order_by(ActionExecution.created_at)))
            return sorted([dict((x.attempts or [{}])[0]) for x in rows if (x.input or {}).get('investigation_id')==eid],key=lambda x:x.get('iteration',0))
    def append_evidence(self,eid,item):
        if not item.get('chunk_ids'):return
        provenance=(item.get('occurrences') or [{}])[0]
        with self.sessions.begin() as s:
            if self._evidence_by_external(s,eid,item['evidence_id']):return
            rep_id=(item.get('representation_id') or provenance.get('representation_id'))
            if rep_id is None:
                chunk=s.get(Chunk,item['chunk_ids'][0]);rep_id=s.scalar(select(DocumentRepresentation.id).join(
                    IndexedDocument,DocumentRepresentation.id==IndexedDocument.representation_id).where(
                    IndexedDocument.id==chunk.indexed_document_id)) if chunk else None
            if not rep_id:return
            evidence=Evidence(id=str(uuid.uuid4()),investigation_id=eid,representation_id=rep_id,chunk_id=item['chunk_ids'][0],
                capture_id=provenance.get('capture_id'),reference_id=provenance.get('reference_id'),quote=(item.get('text') or '')[:2000],locator=item.get('locator') or {})
            s.add(evidence);row=self._row(s,eid);extra=dict(row.scope or {});external=dict(extra.get('evidence_ids',{}));external[item['evidence_id']]=evidence.id;extra['evidence_ids']=external;row.scope=extra
    def _evidence_by_external(self,s,eid,external):
        row=self._row(s,eid);identity=(row.scope or {}).get('evidence_ids',{}).get(external)
        if identity is None:return None
        return next((e for e in s.scalars(select(Evidence).where(Evidence.investigation_id==eid)) if e.id==identity),None)
    def evidences(self,eid):
        with self.sessions() as s:
            row=self._row(s,eid);keys=(row.scope or {}).get('evidence_ids',{});out=[]
            for external,identity in keys.items():
                evidence=s.get(Evidence,identity)
                if not evidence:continue
                chunk=s.get(Chunk,evidence.chunk_id);rep=s.get(DocumentRepresentation,evidence.representation_id)
                provenance=self.knowledge.get_chunk(evidence.chunk_id)
                out.append({'evidence_id':external,'identity_key':identity,'chunk_ids':[evidence.chunk_id],
                    'representation_id':evidence.representation_id,'representation_sha256':rep.content_sha256 if rep else '',
                    'text':chunk.text if chunk else evidence.quote,'text_fingerprint':chunk.content_hash if chunk else '',
                    'locator':evidence.locator,'page_start':chunk.page_start if chunk else None,'page_end':chunk.page_end if chunk else None,
                    'section_hierarchy':chunk.section_hierarchy if chunk else [],'occurrences':[{'capture_id':evidence.capture_id,'reference_id':evidence.reference_id}],
                    'document_references':[{'source':p['grant_id'],'capture_id':p['capture_id'],'provenance':p.get('provenance',{})} for p in provenance.get('provenance',[])],
                    'origin':'restored'})
            return out
    def append_log(self,eid,iteration,value):
        if self.model_service_traced:return
        with self.sessions.begin() as s:
            prior=list(s.scalars(select(ModelInference)))
            if any(x.attempts and x.attempts[0].get('investigation_id')==eid and x.attempts[0].get('iteration')==iteration for x in prior):return
            effective=value.get('effective_model')
            if isinstance(effective,dict):effective=effective.get('name') or effective.get('model')
            s.add(ModelInference(id=str(uuid.uuid4()),conversation_id=self.conversation_id,turn_id=self.turn_id,
                requested_model=value.get('model','unknown'),effective_model=effective,
                tokens_input=value.get('input_tokens'),tokens_output=value.get('output_tokens'),latency_ms=value.get('latency_ms'),
                status='failed' if value.get('error') else 'complete',error=json.dumps(value.get('error'),ensure_ascii=False) if value.get('error') else None,
                attempts=[{'investigation_id':eid,'iteration':iteration,'prompt_version':'investigation-action-v1','record':value}]))
    def logs(self,eid):
        with self.sessions() as s:
            rows=s.scalars(select(ModelInference).order_by(ModelInference.created_at))
            found=[x.attempts[0]['record'] for x in rows if x.attempts and x.attempts[0].get('investigation_id')==eid]
            if self.model_service_traced and self.conversation_id:
                for row in s.scalars(select(ModelInference).where(ModelInference.conversation_id==self.conversation_id).order_by(ModelInference.created_at)):
                    trace=(row.attempts or [{}])[0].get('trace_context') or {}
                    if trace.get('agent')=='investigation' and trace.get('investigation_id')==eid:
                        found.append({'model':row.requested_model,'effective_model':row.effective_model,
                            'input_tokens':row.tokens_input,'output_tokens':row.tokens_output,'latency_ms':row.latency_ms,
                            'error':row.error,'preflight':row.attempts[0].get('preflight'),
                            'iteration':trace.get('iteration'),
                            'request':{'system_prompt':(row.attempts[0].get('effective_prompt') or [{}])[0].get('content'),
                                'user_prompt':(row.attempts[0].get('effective_prompt') or [{},{}])[-1].get('content')}})
            return found
    def path(self,eid):return None
    @staticmethod
    def _read(path,default=None):return default
    def save_result(self,eid,value):
        with self.sessions.begin() as s:
            row=self._row(s,eid);scope=dict(row.scope or {});scope['result']=value;row.scope=scope;row.status=value.get('status',row.status)
    def result(self,eid):
        with self.sessions() as s:return (self._row(s,eid).scope or {}).get('result')


class InvestigationTools(InvestigationToolSupport):
    """Conecta memoria de investigación con el recuperador documental común."""
    def __init__(self,*,knowledge,store,evaluation_id,source,call_id,call_context,memory,objective='',context_window=8192,max_generation_tokens=1200):
        self.knowledge=knowledge;self.store=store;self.evaluation_id=evaluation_id;self.source=source;self.call_id=str(call_id)
        self.call_context=call_context;self.memory=memory;self.objective=objective;self.context_window=context_window
        self.max_generation_tokens=max_generation_tokens;self.token_estimator=TokenEstimator();self.evidence_read_budget=3000
        self.evidence_by_id={x['evidence_id']:x for x in store.evidences(evaluation_id)}
        self.evidence_keys={x.get('identity_key'):x['evidence_id'] for x in self.evidence_by_id.values() if x.get('identity_key')}
        self.searches={};self.search_history=[];self.seen_search_evidence=set(self.evidence_by_id)
        self.searched_evidence_since_update=set();self.research_actions_since_update=0;self.read_evidence_sets=[]
    def search_evidence(self,query,top_k=5):
        key=self._query_key(query)
        if key in self.searches:
            ids=self.searches[key];self._record_research_action(ids)
            self.search_history.append({'query':query,'evidence_ids':ids,'new_evidence_count':0,
                'overlap_ratio':1.0 if ids else 0.0})
            return {'repeated':True,'evidence_ids':ids,'new_evidence_ids':[],
                'overlap_ratio':1.0 if ids else 0.0,
                'instruction':'La búsqueda ya se ejecutó; interpreta y registra evidencia antes de continuar.'}
        status=self.knowledge.preparation(self._grant_id())
        limits=list(status.get('limitations',[]))
        if status.get('documentary_investigation')!='ready':
            self.memory['coverage_limitations']=list(dict.fromkeys(self.memory.get('coverage_limitations',[])+limits+['La cobertura documental no está preparada; los resultados vacíos no descartan requisitos.']))
        budget=max(0,self._available_evidence_budget(query))
        if budget<128:
            self._record_research_action()
            return {'query':query,'evidence':[],'evidence_ids':[],'limitations':limits,'empty_reason':'context_budget_exhausted'}
        found=self.knowledge.search_chunks(query,grant_id=self._grant_id(),limit=top_k);items=[]
        unknown_scope=sum((item.get('applicability') or {}).get('classification')=='unknown' for item in found)
        if unknown_scope:
            limitation=f'No se pudo determinar el ámbito de aplicación de {unknown_scope} fragmento(s) recuperado(s); se mantienen como ámbito desconocido.'
            limits.append(limitation)
            self.memory['coverage_limitations']=list(dict.fromkeys(self.memory.get('coverage_limitations',[])+[limitation]))
        for result in found:
            full=self.knowledge.get_chunk(result['chunk_id'],grant_id=self._grant_id());p=(full.get('provenance') or [{}])[0]
            item={'chunk_ids':[result['chunk_id']],'representation_id':result['representation_id'],
                'text':result['text'],'context_text':result['locator'].get('context_text',''),'locator':result['locator'],
                'section_hierarchy':full['section_hierarchy'],'page_start':full['page_start'],'page_end':full['page_end'],
                'applicability':result.get('applicability'),
                'representation_sha256':p.get('representation_sha256'),'text_fingerprint':__import__('hashlib').sha256(result['text'].encode()).hexdigest(),
                'occurrences':result.get('occurrences',[]),'document_references':[{'capture_id':p.get('capture_id'),'reference_id':p.get('reference_id'),'provenance':p.get('provenance',{})}]}
            registered=self._register(item,origin='search');items.append(self._for_model(registered))
        ids=[x['evidence_id'] for x in items];new_ids=sorted(set(ids)-self.seen_search_evidence)
        overlap=_overlap(ids,self.seen_search_evidence)
        repeated=bool(ids) and (not new_ids or overlap>=0.8)
        self.searches[key]=ids;self._record_research_action(ids);self.seen_search_evidence.update(ids)
        self.search_history.append({'query':query,'evidence_ids':ids,'new_evidence_count':len(new_ids),'overlap_ratio':overlap})
        return {'query':query,'evidence':items,'evidence_ids':ids,'new_evidence_ids':new_ids,
            'overlap_ratio':overlap,'repeated':repeated,'candidate_count':len(found),'limitations':limits,
            'empty_reason':None if found else ('incomplete_index' if status.get('documentary_investigation')!='ready' else 'no_matches')}
    def expand_evidence(self,evidence_id):
        if evidence_id not in self.evidence_by_id:raise KeyError(f'Evidencia desconocida: {evidence_id}')
        self._record_research_action()
        center=self.evidence_by_id[evidence_id]['chunk_ids'][0];rows=self.knowledge.expand_chunk(center,grant_id=self._grant_id())
        expanded=[];unknown_scope=sum((row.get('applicability') or {}).get('classification')=='unknown' for row in rows)
        limitations=[]
        if unknown_scope:
            limitation=f'No se pudo determinar el ámbito de aplicación de {unknown_scope} fragmento(s) ampliado(s); se mantienen como ámbito desconocido.'
            limitations.append(limitation)
            self.memory['coverage_limitations']=list(dict.fromkeys(self.memory.get('coverage_limitations',[])+[limitation]))
        for row in rows:
            if row['chunk_id']==center:continue
            p=(row.get('provenance') or [{}])[0];chunk=self.knowledge.get_chunk(row['chunk_id'],grant_id=self._grant_id())
            item={'chunk_ids':[row['chunk_id']],'representation_id':p.get('representation_id'),'text':row['text'],
                'context_text':row['locator'].get('context_text',''),'locator':row['locator'],'section_hierarchy':row['section_hierarchy'],
                'applicability':row.get('applicability'),
                'page_start':row['page_start'],'page_end':row['page_end'],'representation_sha256':p.get('representation_sha256'),
                'text_fingerprint':__import__('hashlib').sha256(row['text'].encode()).hexdigest(),
                'occurrences':chunk.get('provenance',[]),'document_references':[{'capture_id':p.get('capture_id'),'reference_id':p.get('reference_id'),'provenance':p.get('provenance',{})}]}
            expanded.append(self._for_model(self._register(item,origin='expand',expanded_from=evidence_id)))
        return {'evidence_id':evidence_id,'expanded_evidence':expanded,'omitted_evidence_ids':[],'message':None,
            'limitations':limitations}
    def _grant_id(self):
        with self.store.sessions() as s:
            grant=s.scalar(select(Grant).where(Grant.source_id==self.source,Grant.official_id==self.call_id))
            if grant is None:raise KeyError(f'No existe {self.source}/{self.call_id}.')
            return grant.id


def investigation_fingerprint(knowledge,grant_id):
    """Fingerprint semántico y local; no depende de índices ni marcas temporales."""
    from hashlib import sha256
    from ..persistence.models import Chunk, ChunkOccurrence
    volatile={'capturedat','createdat','updatedat','fetchedat','downloadedat','retrievedat','lastcheckedat',
        'fecharecepcion','datecreated','datechanged','lastupdate','lastupdated','lastmodified','modificationdate'}
    def stable(value):
        if isinstance(value,dict):
            return {k:stable(v) for k,v in sorted(value.items()) if ''.join(c.lower() for c in k if c.isalnum()) not in volatile}
        if isinstance(value,list):return [stable(x) for x in value]
        return value
    with knowledge.sessions() as s:
        row=s.get(Grant,grant_id)
        if row is None:raise KeyError(f'No existe la convocatoria {grant_id}.')
        capture=knowledge._current_capture(s,grant_id) if hasattr(knowledge,'_current_capture') else s.scalar(
            select(GrantCapture).where(GrantCapture.grant_id==grant_id).order_by(GrantCapture.version.desc()).limit(1))
        refs=[]
        if capture:
            for ref in s.scalars(select(DocumentReference).where(DocumentReference.grant_id==grant_id,DocumentReference.capture_id==capture.id)):
                obj=s.get(DocumentObject,ref.object_id) if ref.object_id else None
                refs.append({'sha256':obj.sha256 if obj else None,'url':ref.url,'label':ref.label,'role':ref.role,
                    'metadata':stable(ref.metadata_json or {}),'resolved':bool(obj)})
        object_hashes={x['sha256'] for x in refs if x['sha256']}
        representations=[]
        if object_hashes:
            for rep in s.scalars(select(DocumentRepresentation).join(IndexedDocument,IndexedDocument.representation_id==DocumentRepresentation.id)
                    .join(Chunk,Chunk.indexed_document_id==IndexedDocument.id)
                    .join(ChunkOccurrence,ChunkOccurrence.chunk_id==Chunk.id)
                    .where(ChunkOccurrence.capture_id==capture.id)):
                obj=s.get(DocumentObject,rep.object_id)
                if obj and obj.sha256 in object_hashes and rep.processor==knowledge.pipeline.config.processing.processor \
                        and rep.version==str(knowledge.pipeline.config.processing.version) \
                        and rep.config_hash==knowledge.pipeline._active_processing_hash() \
                        and rep.kind in {'markdown','docling_json'}:
                    representations.append({'object_sha256':obj.sha256,'processor':rep.processor,'version':rep.version,
                        'config_hash':rep.config_hash,'kind':rep.kind,'content_sha256':rep.content_sha256})
        official={k:getattr(row,k) for k in ('source_id','official_id','title','description','program','awarding_body',
            'opening_at','closing_at','indefinite_deadline','deadline_original','official_status','budget_amount','currency','official_url')}
        snapshot={'grant':official,'capture_payload':stable(capture.raw_payload) if capture else {},
            'capture_coverage':{'document':capture.document_coverage,'regulatory':capture.regulatory_coverage} if capture else None,
            'references':sorted(refs,key=lambda x:json.dumps(x,sort_keys=True,default=str)),
            'representations':sorted(representations,key=lambda x:json.dumps(x,sort_keys=True)),
            'processing':knowledge.pipeline._active_processing_hash(),'chunking':knowledge.pipeline._active_chunking_version()}
    return sha256(json.dumps(snapshot,sort_keys=True,separators=(',',':'),ensure_ascii=False,default=str).encode()).hexdigest()


def investigation_configuration_fingerprint(knowledge,*,model,scope,provider=None):
    from hashlib import sha256
    from ..retrieval.applicability import POLICY_VERSION
    identity=getattr(provider,'model_identity',None) or {'model':model}
    config_data=knowledge.pipeline.config.model_dump(mode='json')
    payload={'application':config_data,'model':model,'effective_model_identity':identity,'scope':scope,
        'prompt':'investigation-action-v1','contract':'investigation-action-v1',
        'document_applicability_policy':POLICY_VERSION}
    return sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),default=str).encode()).hexdigest(),identity


def investigate(*,knowledge,source,identifier,objective,provider,model=None,max_iterations=12,evaluation_id=None,
                scope='focused',on_event=None,context_window=8192,max_tokens=1200,conversation_id=None,turn_id=None):
    """Ejecuta investigación documental sobre el corpus local."""
    if scope not in {'focused','eligibility'}:raise ValueError('scope debe ser focused o eligibility.')
    grant=knowledge.get_grant(source,identifier);grant_id=grant['id'];preparation=knowledge.preparation(grant_id)
    fingerprint=investigation_fingerprint(knowledge,grant_id)
    context={'source':source,'identifier':str(identifier),'title':grant.get('title')}
    from hashlib import sha256
    effective_model=model or knowledge.pipeline.config.models.investigation
    config_fingerprint,model_identity=investigation_configuration_fingerprint(knowledge,model=effective_model,scope=scope,provider=provider)
    manifest={'schema_version':'investigation-v1','controller_version':'investigation-controller-v1','evaluation_id':evaluation_id or str(uuid.uuid4()),
        'call':context,'objective':objective.strip(),'scope':scope,'model':model or knowledge.pipeline.config.models.investigation,
        'call_context':context,'status':'initializing','max_iterations':max_iterations,'iterations':0,
        'document_identity':{'fingerprint':fingerprint},'created_at':_now(),'updated_at':_now(),
        'configuration_fingerprint':config_fingerprint,'model_identity':model_identity,'contract_version':'investigation-action-v1'}
    memory={'evaluation_id':manifest['evaluation_id'],'call_id':str(identifier),'objective':objective.strip(),'findings':[],
        'pending_questions':[],'contradictions':[],'coverage_limitations':preparation.get('limitations',[]),
        'coverage_status':'unknown','updated_at':_now()}
    traced=bool(getattr(provider,'model_service_traced',False))
    store=InvestigationStore(knowledge.sessions,knowledge,conversation_id=conversation_id,turn_id=turn_id,model_service_traced=traced)
    if evaluation_id is None:
        with knowledge.sessions() as s:
            candidates=list(s.scalars(select(Investigation).where(Investigation.grant_id==grant_id,
                Investigation.document_fingerprint==fingerprint,
                Investigation.configuration_fingerprint==config_fingerprint).order_by(Investigation.created_at.desc())))
        prior=next((item for item in candidates if _same_objective(item.objective,objective)),None)
        if prior and prior.status=='completed':
            cached=store.result(prior.id)
            if cached:return {**cached,'reused':True,'reused_for_objective':objective.strip()}
        if prior and prior.status in {'partial','failed','interrupted'} and conversation_id and turn_id:
            with knowledge.sessions() as s:
                same_turn=any((row.input or {}).get('investigation_id')==prior.id for row in s.scalars(
                    select(ActionExecution).where(ActionExecution.name.like('investigation:%'),
                        ActionExecution.conversation_id==conversation_id,ActionExecution.turn_id==turn_id)))
            if same_turn:
                cached=store.result(prior.id)
                if cached:return {**cached,'reused':True,'reused_for_objective':objective.strip()}
        if prior:
            evaluation_id=prior.id
            manifest=store.manifest(evaluation_id);memory=store.memory(evaluation_id)
        else:store.create(manifest['evaluation_id'],manifest,memory)
    else:
        existing=store.manifest(evaluation_id)
        if (existing.get('call') or {}).get('source')!=source or str((existing.get('call') or {}).get('identifier'))!=str(identifier):
            raise ValueError('La investigación pertenece a otra convocatoria.')
        if existing.get('objective')!=objective.strip() or existing.get('scope')!=scope:raise ValueError('Identidad de investigación incompatible.')
        if existing.get('document_identity',{}).get('fingerprint')!=fingerprint:raise ValueError('Cambió la identidad documental; cree una investigación nueva.')
        if existing.get('configuration_fingerprint')!=config_fingerprint or existing.get('model')!=(model or knowledge.pipeline.config.models.investigation):
            raise ValueError('La configuración o identidad de modelo de la investigación no es compatible.')
        manifest=existing;memory=store.memory(evaluation_id)
    tools=InvestigationTools(knowledge=knowledge,store=store,evaluation_id=manifest['evaluation_id'],source=source,
        call_id=identifier,call_context=context,memory=memory,objective=objective,context_window=context_window,max_generation_tokens=max_tokens)
    controller=InvestigationController(store=store,evaluation_id=manifest['evaluation_id'],manifest=manifest,memory=memory,
        tools=tools,provider=provider,model=manifest['model'],model_identity=getattr(provider,'model_identity',{'model':manifest['model']}),
        context_window=context_window,max_tokens=max_tokens,on_event=on_event,turn_iteration_budget=max_iterations,
        turn_iterations_used=_turn_investigation_iterations(knowledge,conversation_id,turn_id))
    from ..observability import log_rss
    log_rss('investigation_started',grant_id=grant_id,scope=scope,evaluation_id=manifest['evaluation_id'])
    try:
        remaining=max(0,max_iterations-controller.turn_iterations_used)
        if remaining:
            result=controller.run(remaining)
        else:
            result=controller._record_terminal('partial',
                f'Se agotó el presupuesto de {max_iterations} iteraciones de investigación de este turno.',
                'turn_iteration_budget_exhausted')
    except Exception:
        log_rss('investigation_failed',grant_id=grant_id,evaluation_id=manifest['evaluation_id'])
        raise
    log_rss('investigation_finished',grant_id=grant_id,evaluation_id=manifest['evaluation_id'],
        status=result.get('status') if isinstance(result,dict) else 'unknown',
        findings=len(result.get('findings',[])) if isinstance(result,dict) else 0)
    return result


def _turn_investigation_iterations(knowledge,conversation_id,turn_id):
    if not conversation_id or not turn_id:return 0
    with knowledge.sessions() as s:
        turn=s.get(Turn,turn_id);logical_id=(turn.logical_turn_id or turn.id) if turn else turn_id
        turns=select(Turn.id).where(Turn.conversation_id==conversation_id,
            or_(Turn.logical_turn_id==logical_id,Turn.id==turn_id))
        return s.scalar(select(func.count()).select_from(ActionExecution).where(
            ActionExecution.conversation_id==conversation_id,ActionExecution.turn_id.in_(turns),
            ActionExecution.name.like('investigation:%'))) or 0


def _same_objective(left,right):
    def tokens(value):
        normalized=unicodedata.normalize('NFKD',str(value or '').casefold())
        normalized=''.join(char for char in normalized if not unicodedata.combining(char))
        ignored={'de','del','la','el','los','las','un','una','y','o','sobre','para','por','en','a','the','of','and','for','to',
            'investiga','investigar','investigue','revisar','analiza','analizar','consulta','consultar'}
        suffixes=('aciones','acion','encias','encia','imientos','imiento','ales','ario','aria','arios','arias',
            'icos','icas','ico','ica','es','s')
        result=set()
        for word in re.findall(r'[a-z0-9]+',normalized):
            if word in ignored:continue
            for suffix in suffixes:
                if word.endswith(suffix) and len(word)-len(suffix)>=4:
                    word=word[:-len(suffix)];break
            result.add(word)
        return result
    first,second=tokens(left),tokens(right)
    if not first or not second:return False
    shared=len(first&second);overlap=shared/len(first|second)
    similarity=SequenceMatcher(None,' '.join(sorted(first)),' '.join(sorted(second))).ratio()
    containment=shared/min(len(first),len(second))
    return overlap>=0.8 or (shared>=3 and containment>=0.75) or (min(len(first),len(second))>=2 and similarity>=0.86)
