"""Conversaciones persistentes sobre la base unificada."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, timezone
import json, threading, uuid
import re

from sqlalchemy import select

from ..persistence.models import (ActionExecution, ApplicantProfile, Conversation,
    ConversationGrant, ConversationReference, ConversationResult, EligibilityEvaluation, Evidence, Grant, Investigation,
    Message, ModelInference, ProfileFact, ToolExecution, Turn)
from ..knowledge import KnowledgeService
from ..investigation.service import investigate
from ..eligibility.service import EligibilityService
from ..retrieval.query import lexical_terms
from ..catalog.temporal import temporal_status
from .controller import ChatController
from .tools import (ConversationToolSupport, _artifact_evaluation_ids, _artifact_evidence_ids,
    _bounded_value, _compact, profile_fingerprint)

def _now():return datetime.now(timezone.utc).isoformat()
def _jsonable(value):
    if isinstance(value,(date,datetime)):return value.isoformat()
    if isinstance(value,dict):return {str(k):_jsonable(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [_jsonable(v) for v in value]
    return value


def _official_identifier(query):
    text=str(query or '')
    match=re.search(r'(?<![A-Z0-9])HORIZON-[A-Z0-9]+(?:-[A-Z0-9]+)+(?![A-Z0-9])',text,re.IGNORECASE)
    if match:return match.group(0)
    match=re.search(r'(?<!\d)\d{5,}(?!\d)',text)
    return match.group(0) if match else None


class ConversationStore:
    """Interfaz compatible con ChatController; el estado no sale de SQLite."""
    _locks={};_guard=threading.Lock()
    def __init__(self,sessions,*,model_service_traced=False):self.sessions=sessions;self.model_service_traced=model_service_traced
    def lock(self,conversation_id):
        if conversation_id is None:return nullcontext()
        with self._guard:return self._locks.setdefault(conversation_id,threading.RLock())
    def path(self,conversation_id):return None
    def create(self,conversation_id=None):
        conversation_id=conversation_id or str(uuid.uuid4())
        state={'conversation_id':conversation_id,'created_at':_now(),'updated_at':_now(),'messages':[],
            'profile':{'version':0,'facts':{}},'profile_history':[],'recovered_calls':[],'recommended_calls':[],
            'selected_calls':[],'evaluated_calls':[],'results':[],'turns':[],'pending_questions':[],
            'turn_status':'idle','reference_registry':{'calls':{},'evidence':{}}}
        with self.sessions.begin() as s:s.add(Conversation(id=conversation_id,state=state))
        return state
    def load(self,conversation_id):
        with self.sessions() as s:
            row=s.get(Conversation,conversation_id)
            if row is None:raise FileNotFoundError(f'No existe la conversación {conversation_id}.')
            return dict(row.state or {})
    def save(self,conversation_id,data):
        data['updated_at']=_now()
        data=_jsonable(data)
        with self.sessions.begin() as s:
            row=s.get(Conversation,conversation_id)
            if row is None:raise FileNotFoundError(conversation_id)
            row.state=data;row.updated_at=datetime.now(timezone.utc)
            self._sync_turns(s,conversation_id,data);self._sync_messages(s,conversation_id,data)
            self._sync_profile(s,conversation_id,data);self._sync_grants(s,conversation_id,data)
    def _sync_messages(self,s,cid,data):
        for item in data.get('messages',[]):
            if s.get(Message,item['message_id']) is None:
                s.add(Message(id=item['message_id'],conversation_id=cid,turn_id=item.get('turn_id'),role=item['role'],content=item['content']))
    def _sync_turns(self,s,cid,data):
        for seq,item in enumerate(data.get('turns',[]),1):
            row=s.get(Turn,item['turn_id'])
            if row is None:s.add(Turn(id=item['turn_id'],conversation_id=cid,sequence=seq,status=item.get('status','pending'),
                attempt=item.get('attempt',1),retry_of_turn_id=item.get('retry_of_turn_id'),logical_turn_id=item.get('logical_turn_id') or item['turn_id']))
            else:row.status=item.get('status','pending');row.finished_at=datetime.now(timezone.utc) if row.status not in {'running','pending'} else None
            if row is not None:
                row.attempt=item.get('attempt',1);row.retry_of_turn_id=item.get('retry_of_turn_id');row.logical_turn_id=item.get('logical_turn_id') or item['turn_id']
    def _sync_profile(self,s,cid,data):
        profile=data.get('profile') or {'version':0,'facts':{}};version=profile.get('version',0)
        row=s.scalar(select(ApplicantProfile).where(ApplicantProfile.conversation_id==cid,ApplicantProfile.version==version))
        if row is None:row=ApplicantProfile(id=str(uuid.uuid4()),conversation_id=cid,version=version);s.add(row);s.flush()
        s.execute(ProfileFact.__table__.delete().where(ProfileFact.profile_id==row.id))
        for name,fact in (profile.get('facts') or {}).items():
            s.add(ProfileFact(id=str(uuid.uuid4()),profile_id=row.id,name=name,value={'value':fact.get('value')},certainty=fact.get('certainty','unknown')))
        for old in data.get('profile_history',[]):
            oldrow=s.scalar(select(ApplicantProfile).where(ApplicantProfile.conversation_id==cid,ApplicantProfile.version==old.get('version')))
            if oldrow is None:
                oldrow=ApplicantProfile(id=str(uuid.uuid4()),conversation_id=cid,version=old.get('version',0));s.add(oldrow);s.flush()
                for name,fact in old.get('facts',{}).items():s.add(ProfileFact(id=str(uuid.uuid4()),profile_id=oldrow.id,name=name,value={'value':fact.get('value')},certainty=fact.get('certainty','unknown')))
    def _sync_grants(self,s,cid,data):
        states=(('recovered_calls','recovered'),('recommended_calls','recommended'),('selected_calls','selected'),('evaluated_calls','evaluated'))
        current={(x.grant_id,x.state):x for x in s.scalars(select(ConversationGrant).where(ConversationGrant.conversation_id==cid))}
        for key,state in states:
            for item in data.get(key,[]):
                grant=s.scalar(select(Grant).where(Grant.source_id==item.get('source'),Grant.official_id==str(item.get('call_id',item.get('identifier')))))
                if grant and (grant.id,state) not in current:s.add(ConversationGrant(id=str(uuid.uuid4()),conversation_id=cid,grant_id=grant.id,state=state))
    def append_message(self,cid,role,content,*,turn_id=None):
        item={'message_id':str(uuid.uuid4()),'role':role,'content':content,'at':_now(),
            'turn_id':turn_id or getattr(self,'active_turn_id',None)}
        data=self.load(cid);data.setdefault('messages',[]).append(item);self.save(cid,data);return item
    def save_result(self,cid,kind,artifact,summary,*,profile_version=None,profile_fingerprint=None,turn_id=None):
        ref={'result_id':'R'+uuid.uuid4().hex[:12],'kind':kind,'summary':summary,'artifact_file':'db://conversation-results',
            'profile_version':profile_version,'profile_fingerprint':profile_fingerprint,'turn_id':turn_id,'created_at':_now()}
        with self.sessions.begin() as s:
            s.add(ConversationResult(id=ref['result_id'],conversation_id=cid,kind=kind,summary=summary,
                artifact=_jsonable(artifact),profile_version=profile_version,profile_fingerprint=profile_fingerprint,turn_id=turn_id))
        data=self.load(cid);data.setdefault('results',[]).append(ref);self.save(cid,data);return ref
    def result(self,cid,result_id):
        data=self.load(cid);ref=next((x for x in data.get('results',[]) if x['result_id']==result_id),None)
        if not ref:raise KeyError(result_id)
        with self.sessions() as s:
            result=s.get(ConversationResult,result_id)
            if result is None or result.conversation_id!=cid:raise KeyError(result_id)
            return ref,result.artifact
    def call_reference(self,cid,source,call_id):
        data=self.load(cid);calls=data.setdefault('reference_registry',{'calls':{},'evidence':{}}).setdefault('calls',{});key=f'{source}\0{call_id}'
        for ref,item in calls.items():
            if item.get('key')==key:return ref
        ref=f'C{len(calls)+1:03d}';calls[ref]={'key':key,'source':source,'call_id':str(call_id),'result_ids':[]}
        self.save(cid,data)
        with self.sessions.begin() as s:
            grant=s.scalar(select(Grant).where(Grant.source_id==source,Grant.official_id==str(call_id)))
            s.add(ConversationReference(id=str(uuid.uuid4()),conversation_id=cid,grant_id=grant.id if grant else None,label=ref))
        return ref
    def evidence_reference(self,cid,evaluation_id,evidence_id,result_id,*,call_ref=None):
        record,artifact=self.result(cid,result_id)
        if record.get('kind') not in {'investigation','assessment'} \
                or evaluation_id not in _artifact_evaluation_ids(artifact) \
                or evidence_id not in _artifact_evidence_ids(record['kind'],artifact):
            raise ValueError('La evidencia no pertenece al resultado conversacional indicado.')
        if call_ref:
            call=self.reference(cid,call_ref);origin=artifact.get('call') or artifact.get('official') or {}
            if call.get('kind')!='call' or call.get('source')!=origin.get('source') \
                    or str(call.get('call_id'))!=str(origin.get('identifier') or origin.get('call_id')):
                raise ValueError('La convocatoria no coincide con la investigación de la evidencia.')
        data=self.load(cid);refs=data.setdefault('reference_registry',{'calls':{},'evidence':{}}).setdefault('evidence',{});key=f'{evaluation_id}\0{evidence_id}'
        for ref,item in refs.items():
            if item.get('key')==key:
                if result_id not in item['result_ids']:item['result_ids'].append(result_id);self.save(cid,data)
                if call_ref:item['call_ref']=call_ref;self.save(cid,data)
                return ref
        ref=f'E{len(refs)+1:03d}';refs[ref]={'key':key,'evaluation_id':evaluation_id,'evidence_id':evidence_id,'result_ids':[result_id]}
        if call_ref:refs[ref]['call_ref']=call_ref
        self.save(cid,data)
        with self.sessions.begin() as s:
            from ..persistence.models import Investigation
            investigation=s.get(Investigation,evaluation_id)
            dbid=(investigation.scope or {}).get('evidence_ids',{}).get(evidence_id) if investigation else None
            evidence=s.get(Evidence,dbid) if dbid else None
            if evidence is None:raise ValueError('La evidencia no está persistida en la investigación de origen.')
            s.add(ConversationReference(id=str(uuid.uuid4()),conversation_id=cid,evidence_id=evidence.id,label=ref))
        return ref
    def link_call_reference_result(self,cid,ref_id,result_id):
        data=self.load(cid);item=data.get('reference_registry',{}).get('calls',{}).get(ref_id)
        if item is None:raise KeyError(ref_id)
        if result_id not in item.setdefault('result_ids',[]):item['result_ids'].append(result_id);self.save(cid,data)
    def reference(self,cid,ref):
        registry=self.load(cid).get('reference_registry',{})
        for kind in ('calls','evidence'):
            if ref in registry.get(kind,{}):return {'kind':kind[:-1],**registry[kind][ref]}
        raise KeyError(ref)
    def append_event(self,cid,event):
        with self.sessions.begin() as s:s.add(ToolExecution(id=str(uuid.uuid4()),conversation_id=cid,turn_id=getattr(self,'active_turn_id',None),name='event:'+event.get('event','unknown'),
            input=event.get('details',{}),output=event,status=event.get('status','completed')))
    def append_log(self,cid,turn_id,iteration,value):
        action=value.get('action')
        with self.sessions.begin() as s:
            if action:
                action_input=value.get('arguments',{})
                if value.get('effective_arguments') is not None:
                    action_input={'arguments':action_input,'effective_arguments':value['effective_arguments']}
                s.add(ActionExecution(
                    id=str(uuid.uuid4()),conversation_id=cid,turn_id=turn_id,name=action,
                    input=action_input,output=value.get('result'),status=value.get('status','completed'),
                    error=json.dumps(value.get('error'),ensure_ascii=False) if value.get('error') else None,
                    latency_ms=value.get('elapsed_ms'),attempts=[{'iteration':iteration,**value}]))
            elif not self.model_service_traced:s.add(ModelInference(id=str(uuid.uuid4()),conversation_id=cid,turn_id=turn_id,
                requested_model=value.get('model','unknown'),effective_model=(value.get('effective_model') or {}).get('name') if isinstance(value.get('effective_model'),dict) else (str(value.get('effective_model') or '') or None),
                tokens_input=value.get('input_tokens'),tokens_output=value.get('output_tokens'),latency_ms=value.get('latency_ms'),
                status='failed' if value.get('error') else 'complete',error=json.dumps(value.get('error'),ensure_ascii=False) if value.get('error') else None,
                attempts=[{'iteration':iteration,**value}]))
    def action_logs(self,cid):
        with self.sessions() as s:
            rows=s.scalars(select(ActionExecution).where(ActionExecution.conversation_id==cid).order_by(ActionExecution.created_at))
            return [x.attempts[0] for x in rows if x.attempts]
    def list(self):
        with self.sessions() as s:return [dict(c.state or {}) for c in s.scalars(select(Conversation).order_by(Conversation.created_at.desc()))]


class ConversationTools(ConversationToolSupport):
    """Implementa las herramientas conversacionales sobre servicios comunes."""
    def __init__(self,*,knowledge,store,conversation_id,orchestrator_provider,investigator_provider,
                 verifier_provider,compliance_provider,on_event=None):
        self.knowledge=knowledge;self.investigator_provider=investigator_provider
        self.verifier_provider=verifier_provider;self.compliance_provider=compliance_provider
        super().__init__(store=store,conversation_id=conversation_id)
        self.on_event=on_event;self.corpus='unified-corpus'
        self.evaluator_model=knowledge.pipeline.config.models.investigation
        self.verifier_model=knowledge.pipeline.config.models.verification
        self.assessment_model=knowledge.pipeline.config.models.compliance
        self.search_profiles={'catalog-search-v1'};self.default_search_profile='catalog-search-v1'
        self.requested_search_profile='catalog-search-v1';self.lock_search_profile=True
    def _search(self,query,filters,limit,profile):
        mapped={}
        if filters.get('source'):mapped['source']=filters['source']
        if filters.get('identifier') is not None:mapped['identifier']=filters['identifier']
        for key in ('temporal_states','opening_from','opening_to','closing_from','closing_to','overlaps_from','overlaps_to','include_historical','reference_date'):
            if key in filters:mapped[key]=filters[key]
        for source_key,target in (('application_period_start','overlaps_from'),('application_period_end','overlaps_to')):
            if source_key in filters:mapped[target]=filters[source_key]
        temporal=filters.get('temporal')
        explicit=any(key in filters for key in ('temporal_states','opening_from','opening_to','closing_from','closing_to',
            'overlaps_from','overlaps_to','application_period_start','application_period_end','include_historical'))
        if temporal=='any':mapped['include_historical']=True
        elif temporal in {'active','open'} and not explicit:mapped['temporal_states']={'open','upcoming','unknown'}
        elif temporal in {'closed','upcoming','unknown'}:mapped['temporal_states']={temporal}
        elif not explicit:mapped['temporal_states']={'open','upcoming','unknown'}
        found=self.knowledge.search_grants(query,limit=limit,**mapped);out=[]
        for row in found:
            g=row['grant'];tags=row.get('characterization') or {}
            out.append({'source':g.source_id,'identifier':g.official_id,'title':g.title,'description':g.description,
                'programme':g.program,'status':g.official_status,'opening_date':g.opening_at,'closing_date':g.closing_at,
                'budget':g.budget_amount,'url':g.official_url,'score':row['score'],'position':row['position'],
                'representation_id':row.get('representation_id'),
                'temporal_state':row['temporal_state'],'characterization':tags,'summary':tags.get('summary'),
                'topics':tags.get('topics',[]),'sectors':tags.get('sectors',[]),'activities':tags.get('activities',[]),
                'target_entities':tags.get('target_entities',[]),'geographic_scope':tags.get('geographic_scope',[]),
                'participation_mode':tags.get('participation_mode'),'funding_type':tags.get('funding_type')})
        return out
    def search_calls(self,query,filters=None,top_k=10,index_profile=None):
        filters=dict(filters or {});filters.setdefault('reference_date',datetime.now(timezone.utc).date().isoformat())
        identifier=filters.get('identifier') or _official_identifier(query)
        if identifier is not None:filters['identifier']=str(identifier)
        explicit=any(key in filters for key in ('temporal_states','opening_from','opening_to','closing_from','closing_to',
            'overlaps_from','overlaps_to','application_period_start','application_period_end','include_historical'))
        if not identifier and not explicit and 'temporal' not in filters:filters['temporal']='active'
        rows=self._catalog_search_exact(identifier,filters,top_k) if identifier else self._search(query,filters,top_k,'catalog-search-v1')
        artifact={'kind':'search','query':query,'requested_filters':dict(filters),'effective_filters':self._effective_filters(filters),
            'index_profile':'catalog-search-v1','candidates':rows,'recommended_call_ids':[]}
        ref=self.store.save_result(self.conversation_id,'search',artifact,f'{len(rows)} convocatorias recuperadas.',turn_id=self.turn_id)
        compact=[]
        for idx,row in enumerate(rows,1):
            call_ref=self.store.call_reference(self.conversation_id,row['source'],row['identifier']);self.store.link_call_reference_result(self.conversation_id,call_ref,ref['result_id'])
            compact.append({'source':row['source'],'call_id':row['identifier'],'title':row['title'],'summary':(row.get('summary') or row['description'] or '')[:500],
                'full_result_available':True,'closing_date':_jsonable(row['closing_date']),'status':row['status'],'url':row['url'],
                'position':idx,'score':row['score'],'temporal_state':row['temporal_state'],'call_ref':call_ref})
        data=self.store.load(self.conversation_id)
        for row in compact:
            if not any(x.get('call_ref')==row['call_ref'] for x in data['recovered_calls']):data['recovered_calls'].append(row)
        self.store.save(self.conversation_id,data)
        return {'kind':'search','result_id':ref['result_id'],'candidate_count':len(compact),'candidates':compact,'recommendations':[],'recommendation_count':0}

    def _catalog_search_exact(self,identifier,filters,limit):
        """Resuelve IDs oficiales en el catálogo, sin ranking híbrido ni sustitutos similares."""
        temporal_states=filters.get('temporal_states')
        temporal=filters.get('temporal')
        if not temporal_states and temporal in {'open','upcoming','closed','unknown'}:
            temporal_states=[temporal]
        elif not temporal_states and temporal in {'active','open'}:
            temporal_states=['open','upcoming','unknown']
        options={key:filters[key] for key in ('opening_from','opening_to','closing_from','closing_to',
            'overlaps_from','overlaps_to','reference_date') if filters.get(key) is not None}
        if filters.get('application_period_start') is not None:
            options['overlaps_from']=filters['application_period_start']
        if filters.get('application_period_end') is not None:
            options['overlaps_to']=filters['application_period_end']
        if temporal_states:options['temporal_states']=temporal_states
        options['include_historical']=bool(filters.get('include_historical',temporal not in {'active','open','closed','upcoming','unknown'}))
        grants=self.knowledge.catalog_grants(source=filters.get('source'),identifier=identifier,**options)
        rows=[]
        for position,grant in enumerate(grants[:limit],1):
            with self.knowledge.sessions() as session:
                characterization=self.knowledge.pipeline.current_characterization(session,grant)
            tags=(characterization.result if characterization else {}) or {}
            rows.append({'source':grant.source_id,'identifier':grant.official_id,'title':grant.title,
                'description':grant.description,'programme':grant.program,'status':grant.official_status,
                'opening_date':grant.opening_at,'closing_date':grant.closing_at,'budget':grant.budget_amount,
                'url':grant.official_url,'score':1.0,'position':position,'representation_id':None,
                'temporal_state':temporal_status(grant),'summary':tags.get('summary'),'topics':tags.get('topics',[]),
                'sectors':tags.get('sectors',[]),'activities':tags.get('activities',[]),
                'target_entities':tags.get('target_entities',[]),'geographic_scope':tags.get('geographic_scope',[]),
                'participation_mode':tags.get('participation_mode'),'funding_type':tags.get('funding_type')})
        return rows
    @staticmethod
    def _effective_filters(filters):
        mapped={k:v for k,v in filters.items() if k!='temporal'}
        if 'application_period_start' in mapped:mapped['overlaps_from']=mapped.pop('application_period_start')
        if 'application_period_end' in mapped:mapped['overlaps_to']=mapped.pop('application_period_end')
        if filters.get('temporal')=='any':mapped['include_historical']=True
        elif filters.get('temporal') in {'active','open'}:mapped['temporal_states']=['open','upcoming','unknown']
        elif filters.get('temporal') in {'closed','upcoming','unknown'}:mapped['temporal_states']=[filters['temporal']]
        elif filters.get('identifier') is not None and not any(k in mapped for k in ('temporal_states','opening_from','opening_to','closing_from','closing_to','overlaps_from','overlaps_to','include_historical')):
            mapped['include_historical']=True
        elif not any(k in mapped for k in ('temporal_states','opening_from','opening_to','closing_from','closing_to','overlaps_from','overlaps_to','include_historical')):
            mapped['temporal_states']=['open','upcoming','unknown']
        return mapped
    def get_call(self,source,call_id):
        grant=_jsonable(self.knowledge.get_grant(source,call_id));grant.update(source=source,identifier=str(call_id))
        artifact={'kind':'call','official':grant,
            'characterization':(grant.get('characterization') or {}).get('result'),
            'preparation':self.knowledge.preparation(grant['id']),'documents':self.knowledge.references(grant['id'])}
        ref=self.store.save_result(self.conversation_id,'call',artifact,f"Ficha oficial de {grant.get('title')}.",turn_id=self.turn_id)
        call_ref=self.store.call_reference(self.conversation_id,source,str(call_id));self.store.link_call_reference_result(self.conversation_id,call_ref,ref['result_id'])
        return {'kind':'call','result_id':ref['result_id'],'call_ref':call_ref,'official':grant,'preparation':artifact['preparation']}
    def investigate_call(self,source,call_id,objective):
        limits=self.knowledge.pipeline.config.inference.per_role.get('investigation',{})
        result=investigate(knowledge=self.knowledge,source=source,identifier=call_id,objective=objective,
            provider=self.investigator_provider,model=self.evaluator_model,scope='focused',on_event=lambda x:self._emit(x['event'],x['status'],x.get('details')),
            context_window=limits.get('context_tokens',self.knowledge.pipeline.config.inference.context_tokens),
            max_tokens=limits.get('max_output_tokens',self.knowledge.pipeline.config.inference.max_output_tokens),
            conversation_id=self.conversation_id,turn_id=self.turn_id)
        ref=self.store.save_result(self.conversation_id,'investigation',result,f"Investigación {result['status']}.",turn_id=self.turn_id)
        call_ref=self.store.call_reference(self.conversation_id,source,str(call_id))
        self.store.link_call_reference_result(self.conversation_id,call_ref,ref['result_id'])
        evidence_refs={evidence_id:self.store.evidence_reference(self.conversation_id,result['evaluation_id'],
            evidence_id,ref['result_id'],call_ref=call_ref) for evidence_id in result.get('evidence_ids',[])}
        findings=[]
        for item in result.get('findings',[])[:12]:
            local_ids=item.get('evidence_ids',[])
            references=[]
            for source_ref in item.get('references',[]):
                evidence_id=source_ref.get('evidence_id')
                conversation_ref=evidence_refs.get(evidence_id)
                if not conversation_ref:continue
                locator=source_ref.get('locator') or {}
                references.append({'evidence_ref':conversation_ref,
                    **{key:source_ref[key] for key in ('page_start','page_end') if source_ref.get(key) is not None},
                    'locator':{key:locator[key] for key in ('label','section') if locator.get(key) is not None}})
            findings.append({'id':item.get('id'),'statement':str(item.get('statement') or '')[:1000],
                'kind':item.get('kind'),'obligation':item.get('obligation'),
                'conditions':(item.get('conditions') or [])[:8],'exceptions':(item.get('exceptions') or [])[:8],
                'evidence_ids':list(dict.fromkeys(evidence_refs[eid] for eid in local_ids if eid in evidence_refs)),
                'references':references})
        return {'kind':'investigation','result_id':ref['result_id'],'evaluation_id':result['evaluation_id'],
            'status':result['status'],'conclusion':result['conclusion'],'findings':findings,
            'evidence_ids':list(evidence_refs.values()),'evidence_references':list(evidence_refs.values()),
            'additional_findings_available':max(0,len(result.get('findings',[]))-len(findings)),
            'coverage_limitations':result['coverage_limitations'],'reused':bool(result.get('reused')),
            'instruction':'Resultado terminal. No reinicies un objetivo equivalente; usa estos hallazgos sustentados y comunica las limitaciones.',
            'call_ref':call_ref}
    def assess_call(self,source,call_id):
        profile=self.read_profile();state=self.store.load(self.conversation_id)
        if not any(x.get('source')==source and str(x.get('call_id'))==str(call_id) for x in state.get('selected_calls',[])):
            raise ValueError('Selecciona explícitamente la convocatoria antes de evaluar elegibilidad.')
        objective='Investigar requisitos de elegibilidad';fingerprint=None
        from ..investigation.service import investigation_fingerprint,investigation_configuration_fingerprint
        gid=self.knowledge.get_grant(source,call_id)['id'];fingerprint=investigation_fingerprint(self.knowledge,gid)
        inventory_model=getattr(self.investigator_provider,'model',None) or self.knowledge.pipeline.config.models.investigation
        inventory_config,inventory_identity=investigation_configuration_fingerprint(self.knowledge,model=inventory_model,
            scope='eligibility',provider=self.investigator_provider)
        with self.knowledge.sessions() as s:
            rows=list(s.scalars(select(Investigation).where(Investigation.grant_id==gid,
                Investigation.document_fingerprint==fingerprint,Investigation.objective==objective,
                Investigation.configuration_fingerprint==inventory_config)))
        inventory=next((x for x in rows if (x.scope or {}).get('manifest',{}).get('scope')=='eligibility'
            and (x.scope or {}).get('manifest',{}).get('model_identity')==inventory_identity
            and (x.scope or {}).get('manifest',{}).get('contract_version')=='investigation-action-v1'
            and x.status=='completed' and (x.memory or {}).get('coverage_status')=='sufficient'),None)
        if inventory is None:
            limits=self.knowledge.pipeline.config.inference.per_role.get('investigation',{})
            inventory_result=investigate(knowledge=self.knowledge,source=source,identifier=call_id,
                objective=objective,provider=self.investigator_provider,model=self.evaluator_model,
                scope='eligibility',on_event=lambda x:self._emit(x['event'],x['status'],x.get('details')),
                context_window=limits.get('context_tokens',self.knowledge.pipeline.config.inference.context_tokens),
                max_tokens=limits.get('max_output_tokens',self.knowledge.pipeline.config.inference.max_output_tokens),
                conversation_id=self.conversation_id,turn_id=self.turn_id)
            if inventory_result.get('status')!='completed':
                return {'status':'unknown','inventory_status':inventory_result.get('status'),
                    'coverage_limitations':inventory_result.get('coverage_limitations',[]),
                    'message':'El inventario documental no pudo completarse; no se concluye elegibilidad.'}
            with self.knowledge.sessions() as s:inventory=s.get(Investigation,inventory_result['evaluation_id'])
            if inventory is None:raise RuntimeError('No se pudo persistir el inventario documental.')
        result=EligibilityService(self.knowledge,verifier_provider=self.verifier_provider,
            compliance_provider=self.compliance_provider).assess(inventory.id,profile,conversation_id=self.conversation_id,
                turn_id=self.turn_id)
        ref=self.store.save_result(self.conversation_id,'assessment',result,f"Evaluación {result['status']}.",
            profile_version=profile.get('version'),turn_id=self.turn_id)
        return {'kind':'assessment','result_id':ref['result_id'],'status':result['status'],'conclusion':result['conclusion']}

    def read_previous_result(self,result_id,requirement_id=None,evidence_id=None,evaluation_id=None):
        record,artifact=self.store.result(self.conversation_id,result_id)
        value={'kind':record['kind'],'summary':record['summary'],'artifact':_compact(record['kind'],artifact)}
        if requirement_id:
            rows=artifact.get('requirements',[]) if record['kind']=='assessment' else artifact.get('findings',[])
            item=next((x for x in rows if (x.get('requirement') or x).get('id')==requirement_id),None)
            if item is None:raise KeyError(requirement_id)
            value['requirement']=_bounded_value(item)
        if evidence_id:
            inv_id=evaluation_id or artifact.get('evaluation_id') or artifact.get('investigation_id')
            if not inv_id:raise ValueError('El resultado no identifica la investigación de origen.')
            available=_artifact_evidence_ids(record['kind'],artifact)
            if evidence_id not in available:raise ValueError('La evidencia no pertenece al resultado solicitado.')
            from ..investigation.service import InvestigationStore
            rows=InvestigationStore(self.knowledge.sessions,self.knowledge).evidences(inv_id)
            item=next((x for x in rows if x['evidence_id']==evidence_id),None)
            if item is None:raise KeyError(evidence_id)
            value['evidence']=_bounded_value(item)
        return value


def run_turn(*,knowledge,conversation_id,message=None,provider=None,model=None,investigator_provider=None,verifier_provider=None,
             compliance_provider=None,model_service=None,max_iterations=10,context_window=None,max_tokens=None,
             retry_turn_id=None,on_event=None):
    """Inicia un turno o reintenta un intento incompleto conservando su mensaje."""
    store=ConversationStore(knowledge.sessions,model_service_traced=model_service is not None)
    if conversation_id is None:
        if retry_turn_id:raise ValueError('retry_turn_id requiere conversation_id.')
        state=store.create();conversation_id=state['conversation_id']
    with store.lock(conversation_id):
        data=store.load(conversation_id)
        turn_id=str(uuid.uuid4());store.active_turn_id=turn_id
        if model_service is not None:
            provider,selected=model_service.role_provider('orchestration',conversation_id=conversation_id,turn_id=turn_id);model=selected['model']
            investigator_provider,_=model_service.role_provider('investigation',conversation_id=conversation_id,turn_id=turn_id)
            verifier_provider,_=model_service.role_provider('verification',conversation_id=conversation_id,turn_id=turn_id)
            compliance_provider,_=model_service.role_provider('compliance',conversation_id=conversation_id,turn_id=turn_id)
        if any(value is None for value in (provider,model,investigator_provider,verifier_provider,compliance_provider)):
            raise ValueError('Proporcione los proveedores requeridos o model_service centralizado.')
        if retry_turn_id:
            prior=next((x for x in data.get('turns',[]) if x.get('turn_id')==retry_turn_id),None)
            if prior is None:raise KeyError(f'No existe el turno {retry_turn_id}.')
            if prior.get('status') not in {'failed','interrupted','partial','running'}:
                raise ValueError(f'El turno {retry_turn_id} no está en un estado reintentable: {prior.get("status")}.' )
            prior_root=prior.get('logical_turn_id') or prior.get('retry_of_turn_id') or prior['turn_id']
            if any((x.get('logical_turn_id') or x.get('retry_of_turn_id') or x['turn_id'])==prior_root and x.get('status')=='completed'
                    for x in data.get('turns',[])):
                raise ValueError('Este turno ya tiene un intento completado y no debe duplicarse.')
            message_id=prior['user_message_id']
            original=next((x for x in data.get('messages',[]) if x.get('message_id')==message_id and x.get('role')=='user'),None)
            if original is None:raise RuntimeError('No se encuentra el mensaje original del turno.')
            if message is not None and message!=original.get('content'):raise ValueError('El reintento debe usar el mensaje original.')
            message=original['content'];root=prior_root
            attempts=[x.get('attempt',1) for x in data.get('turns',[]) if x.get('logical_turn_id')==root]
            data['turns'].append({'turn_id':turn_id,'user_message_id':message_id,'status':'pending','attempt':max(attempts,default=1)+1,
                'retry_of_turn_id':retry_turn_id,'logical_turn_id':root,'reused_operations':[]})
        else:
            if not isinstance(message,str) or not message.strip():raise ValueError('message no puede estar vacío.')
            message_id=None
            data['turns'].append({'turn_id':turn_id,'user_message_id':'pending','status':'pending','attempt':1,
                'retry_of_turn_id':None,'logical_turn_id':turn_id,'reused_operations':[]})
            store.save(conversation_id,data)
            user=store.append_message(conversation_id,'user',message,turn_id=turn_id);message_id=user['message_id']
            data=store.load(conversation_id);data['turns'][-1]['user_message_id']=message_id;store.save(conversation_id,data)
        store.save(conversation_id,data)
        app=knowledge.pipeline.config;role_limits=app.inference.per_role.get('orchestration',{})
        effective_context=context_window or role_limits.get('context_tokens',app.inference.context_tokens)
        effective_output=max_tokens or role_limits.get('max_output_tokens',app.inference.max_output_tokens)
        if effective_output>=effective_context:raise ValueError('La reserva de salida debe ser inferior al contexto operativo.')
        data=store.load(conversation_id);data['turns'][-1]['inference_limits']={'context_tokens':effective_context,
            'max_output_tokens':effective_output,'source':'explicit_override' if context_window or max_tokens else 'application.yaml'};store.save(conversation_id,data)
        tools=ConversationTools(knowledge=knowledge,store=store,conversation_id=conversation_id,
            orchestrator_provider=provider,investigator_provider=investigator_provider,
            verifier_provider=verifier_provider,compliance_provider=compliance_provider,on_event=on_event)
        controller=ChatController(store=store,conversation_id=conversation_id,provider=provider,model=model,
            model_identity=getattr(provider,'model_identity',{'model':model}),tools=tools,context_window=effective_context,
            max_tokens=effective_output,max_iterations=max_iterations,turn_id=turn_id)
        return controller.run(message,message_id)
