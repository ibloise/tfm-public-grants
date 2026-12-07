"""Registro de herramientas conversacionales acotadas a servicios de dominio."""
from __future__ import annotations
from ..agent001.classification import CallClassificationStore,CallRepository
from ..agent001.search import CallSearchIndex,CallSearchService,_default_embedder
from ..agent002.persistence import EvaluationStore
from ..agent002.service import evaluate_call,_document_identity,DEFAULT_CORPUS as AG2_CORPUS,DEFAULT_OUTPUT as AG2_OUTPUT
from ..agent003.service import assess_eligibility,DEFAULT_OUTPUT as AG3_OUTPUT
from ..llm import OllamaProvider
from .persistence import fingerprint

class ConversationTools:
    def __init__(self,*,store,conversation_id,corpus,agent002_output=AG2_OUTPUT,agent003_output=AG3_OUTPUT,
        orchestrator_model='qwen',evaluator_model='qwen',verifier_model='luna',assessment_model='qwen',
        search_profiles=None,max_deep_evaluations=3,on_event=None,search_function=None):
        self.store=store;self.conversation_id=conversation_id;self.corpus=corpus
        self.agent002_output=agent002_output;self.agent003_output=agent003_output
        self.orchestrator_model=orchestrator_model;self.evaluator_model=evaluator_model
        self.verifier_model=verifier_model;self.assessment_model=assessment_model
        self.search_profiles=search_profiles;self.max_deep_evaluations=max_deep_evaluations
        self.on_event=on_event;self.search_function=search_function
        self.deep_evaluations=0;self.investigations=0;self.max_investigations_per_turn=3;self.current_user_message_id=None

    def begin_turn(self,message_id):self.current_user_message_id=message_id;self.deep_evaluations=0;self.investigations=0
    def read_profile(self):return self.store.load(self.conversation_id)['profile']

    def update_profile(self,changes):
        if not isinstance(changes,list) or not changes:raise ValueError('changes debe ser una lista no vacía.')
        data=self.store.load(self.conversation_id);profile=data['profile'];facts=dict(profile.get('facts',{}));validated=[]
        user_messages={m['message_id'] for m in data['messages'] if m.get('role')=='user'}
        for item in changes:
            if not isinstance(item,dict):raise ValueError('Cada cambio de perfil debe ser un objeto.')
            field=item.get('field');operation=item.get('operation','set');certainty=item.get('certainty','explicit')
            source_id=item.get('source_message_id') or self.current_user_message_id
            if not isinstance(field,str) or not field.strip():raise ValueError('Cada dato requiere field.')
            if operation not in {'set','remove'}:raise ValueError('operation debe ser set o remove.')
            if certainty not in {'explicit','inferred','unknown'}:raise ValueError('certainty no admitida.')
            if certainty!='unknown' and source_id not in user_messages:raise ValueError('El dato debe referenciar un mensaje de usuario existente.')
            value=item.get('value')
            if operation=='set' and certainty!='unknown' and value in (None,'',[],{}):raise ValueError('Un dato establecido requiere value.')
            if certainty=='unknown' or operation=='remove':value=None;certainty='unknown'
            validated.append({'field':field.strip(),'operation':operation,'certainty':certainty,
                'source_message_id':source_id,'value':value})
        before=fingerprint(facts)
        for item in validated:
            facts[item['field']]={'value':item['value'],'certainty':item['certainty'],
                'source_message_id':item['source_message_id'],'updated_at':__import__('datetime').datetime.now().astimezone().isoformat()}
        if fingerprint(facts)!=before:
            snapshot={'version':profile.get('version',0)+1,'facts':facts}
            data['profile_history'].append({'version':profile.get('version',0),
                'profile_fingerprint':fingerprint(profile.get('facts',{})),'facts':profile.get('facts',{})})
            data['profile']=snapshot;self.store.save(self.conversation_id,data)
        return {'profile':self.read_profile(),'profile_fingerprint':fingerprint(facts)}

    def search_calls(self,query,filters=None,top_k=10,index_profile='baseline'):
        if self.search_profiles is not None and index_profile not in self.search_profiles:
            raise ValueError(f'Perfil de búsqueda no configurado: {index_profile}')
        if self.search_function:
            rows=self.search_function(query,filters or {},top_k,index_profile)
        else:
            if self.orchestrator_model!='luna':OllamaProvider().unload_other_models('__embedding_runtime__')
            embedder=_default_embedder(self.corpus)
            rows=CallSearchService(CallSearchIndex(self.corpus),embedder).search_calls(query,filters,top_k,index_profile)
        artifact={'kind':'search','query':query,'index_profile':index_profile,'candidates':rows}
        summary=f"{len(rows)} convocatorias recuperadas con perfil {index_profile}."
        ref=self.store.save_result(self.conversation_id,'search',artifact,summary)
        data=self.store.load(self.conversation_id)
        for row in rows:
            selected={'source':row['source'],'call_id':str(row['identifier']),'title':row.get('title')}
            if selected not in data['selected_calls']:data['selected_calls'].append(selected)
        self.store.save(self.conversation_id,data)
        return {'result_id':ref['result_id'],'index_profile':index_profile,'candidates':rows,
            'note':'Relevancia temática no implica elegibilidad.'}

    def get_call(self,source,call_id):
        call=CallRepository(self.corpus).get(source,call_id)
        if not call:raise KeyError(f'No existe la convocatoria {source}/{call_id}.')
        official={key:call.get(key) for key in ('source','identifier','title','description','programme','status',
            'opening_date','closing_date','budget','url','topics','call_context')}
        classes=[]
        try:
            for model in ('qwen','ministral'):
                item=CallClassificationStore(self.corpus).latest(source,call_id,model)
                if item and item.get('execution_status')=='completed':
                    classes.append({'model':model,'classifier_version':item.get('classifier_version'),
                        'characterization':item.get('characterization') or {}})
        except (FileNotFoundError,OSError):pass
        artifact={'kind':'call','official':official,'characterizations':classes}
        ref=self.store.save_result(self.conversation_id,'call',artifact,
            f"Ficha oficial de {official.get('title')}.")
        return {'result_id':ref['result_id'],'official':official,'characterizations':classes}

    def investigate_call(self,source,call_id,objective):
        if self.investigations>=self.max_investigations_per_turn:
            return {'status':'budget_exhausted','message':'Límite de 3 investigaciones documentales por turno.'}
        self.investigations+=1
        prior=EvaluationStore(self.agent002_output)
        evaluation_id=None
        for manifest in prior.list():
            if manifest.get('call',{}).get('source')!=source or str(manifest.get('call',{}).get('identifier'))!=str(call_id):continue
            if manifest.get('scope','focused')!='focused' or manifest.get('objective')!=objective or manifest.get('model')!=self.evaluator_model:continue
            if manifest.get('status')!='completed':continue
            try:current=_document_identity(self.corpus,source,call_id).get('fingerprint')
            except Exception:continue
            if current==manifest.get('document_identity',{}).get('fingerprint'):
                evaluation_id=manifest['evaluation_id'];break
        if evaluation_id:result=prior.result(evaluation_id)
        else:result=evaluate_call(call_id,objective,source=source,model=self.evaluator_model,
            corpus=self.corpus,output=self.agent002_output,scope='focused')
        summary={'evaluation_id':result.get('evaluation_id'),'scope':result.get('scope','focused'),
            'status':result.get('status'),'conclusion':result.get('conclusion'),
            'findings':[{'id':x.get('id'),'statement':x.get('statement'),'obligation':x.get('obligation'),
                'evidence_ids':x.get('evidence_ids',[])} for x in result.get('findings',[])[:12]],
            'pending_questions':result.get('pending_questions',[]),'coverage_limitations':result.get('coverage_limitations',[])}
        ref=self.store.save_result(self.conversation_id,'investigation',result,
            f"Investigación {result.get('status')} · {len(result.get('findings',[]))} hallazgos.")
        summary['result_id']=ref['result_id'];summary['call']={'source':source,'call_id':str(call_id)}
        return summary

    def assess_call(self,source,call_id):
        if self.deep_evaluations>=self.max_deep_evaluations:
            return {'status':'budget_exhausted','message':f'Límite de {self.max_deep_evaluations} evaluaciones profundas por turno.'}
        self.deep_evaluations+=1
        profile=self.read_profile();from ..agent003.service import assess_eligibility
        result=assess_eligibility(call_id,profile,source=source,evaluator_model=self.evaluator_model,
            verifier_model=self.verifier_model,assessment_model=self.assessment_model,
            agent002_output=self.agent002_output,output=self.agent003_output,corpus=self.corpus,
            allow_research=True,objective='Investigar requisitos de elegibilidad')
        summary={'assessment_id':result.get('assessment_id'),'evaluation_id':result.get('evaluation_id'),
            'status':result.get('conclusion',{}).get('status'),'conclusion':result.get('conclusion',{}).get('qualification'),
            'requirements':[{'id':x.get('requirement',{}).get('id'),'statement':x.get('requirement',{}).get('statement'),
                'obligation':x.get('requirement',{}).get('obligation'),'verification':(x.get('verification') or {}).get('global_status'),
                'compliance':(x.get('outcome') or {}).get('status'),'justification':(x.get('outcome') or {}).get('justification'),
                'evidence_ids':x.get('requirement',{}).get('evidence_ids',[])} for x in result.get('requirements',[])[:20]],
            'profile_version':profile.get('version'),'profile_fingerprint':result.get('profile_fingerprint'),
            'questions':[q for x in result.get('requirements',[]) for q in (x.get('outcome') or {}).get('additional_information_needed',[])][:12]}
        ref=self.store.save_result(self.conversation_id,'assessment',result,
            f"Elegibilidad {summary['status']} para {call_id}.",profile_version=profile.get('version'),
            profile_fingerprint=result.get('profile_fingerprint'))
        summary['result_id']=ref['result_id']
        return summary

    def read_previous_result(self,result_id):
        ref,artifact=self.store.result(self.conversation_id,result_id)
        return {'result_id':result_id,'kind':ref['kind'],'summary':ref['summary'],
            'profile_version':ref.get('profile_version'),
            'profile_compatible':ref.get('profile_fingerprint') in (None,fingerprint(self.read_profile())),
            'artifact':_compact(ref['kind'],artifact)}

    def validate_references(self,references):
        validated=[]
        for ref in references:
            result_id=ref.get('result_id');evidence_ids=ref.get('evidence_ids',[])
            if not isinstance(result_id,str):raise ValueError('Cada referencia requiere result_id.')
            ref_record,artifact=self.store.result(self.conversation_id,result_id)
            if not isinstance(evidence_ids,list) or any(not isinstance(x,str) for x in evidence_ids):raise ValueError('evidence_ids debe ser una lista de texto.')
            available=_artifact_evidence_ids(ref_record['kind'],artifact)
            if any(eid not in available for eid in evidence_ids):raise ValueError(f'La referencia contiene evidencias ajenas al resultado {result_id}.')
            if available and not evidence_ids:
                raise ValueError(f'La referencia {result_id} contiene evidencias documentales; indica los IDs citados.')
            call=artifact.get('call') or artifact.get('official') or {}
            source=call.get('source');call_id=call.get('identifier') or call.get('call_id')
            if ref_record['kind']=='search':
                candidates=artifact.get('candidates',[])
                source=ref.get('source');call_id=ref.get('call_id')
                if candidates and not (source and call_id):
                    raise ValueError('Una referencia de búsqueda debe identificar source y call_id.')
                if candidates and not any(x.get('source')==source and str(x.get('identifier'))==str(call_id) for x in candidates):
                    raise ValueError('La convocatoria citada no pertenece a los resultados de esa búsqueda.')
            validated.append({'result_id':result_id,'kind':ref_record['kind'],'source':source,
                'call_id':str(call_id) if call_id is not None else None,
                'evaluation_id':artifact.get('evaluation_id') or artifact.get('assessment_id'),
                'evidence_ids':evidence_ids})
        return validated

    def _emit(self,event,status,details=None):
        value={'event':event,'status':status,'details':details or {}}
        self.store.append_event(self.conversation_id,value)
        if self.on_event:self.on_event(value)

def _artifact_evidence_ids(kind,artifact):
    if kind=='investigation':return set(artifact.get('evidence_ids',[]))|{eid for f in artifact.get('findings',[]) for eid in f.get('evidence_ids',[])}
    if kind=='assessment':return {eid for row in artifact.get('requirements',[]) for eid in row.get('requirement',{}).get('evidence_ids',[])}
    return set()

def _compact(kind,artifact):
    if kind=='search':return {'query':artifact.get('query'),'candidates':artifact.get('candidates',[])[:10]}
    if kind=='investigation':return {'call':artifact.get('call'),'scope':artifact.get('scope','focused'),
        'status':artifact.get('status'),'conclusion':artifact.get('conclusion'),
        'findings':artifact.get('findings',[])[:12],'pending_questions':artifact.get('pending_questions',[]),
        'coverage_limitations':artifact.get('coverage_limitations',[])}
    if kind=='assessment':return {'call':artifact.get('call'),'scope':artifact.get('scope'),
        'conclusion':artifact.get('conclusion'),'requirements':artifact.get('requirements',[])[:20]}
    return artifact
