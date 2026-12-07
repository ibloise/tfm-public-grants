"""Registro de herramientas conversacionales acotadas a servicios de dominio."""
from __future__ import annotations
from datetime import date
AG2_OUTPUT=None;AG3_OUTPUT=None
def profile_fingerprint(value):
    import hashlib,json
    facts=value.get('facts',{}) if isinstance(value,dict) else {}
    semantic={key:{'value':item.get('value'),'certainty':item.get('certainty','explicit')}
        for key,item in sorted(facts.items()) if isinstance(item,dict) and item.get('certainty','explicit')=='explicit'}
    return hashlib.sha256(json.dumps(semantic,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

class ConversationTools:
    def __init__(self,*,store,conversation_id,corpus,agent002_output=None,agent003_output=None,
        orchestrator_model='qwen',evaluator_model='qwen',verifier_model='luna',assessment_model='qwen',
        search_profiles=None,default_search_profile='baseline',requested_search_profile=None,lock_search_profile=False,
        max_deep_evaluations=3,on_event=None,search_function=None,lexical_search_weight=1.0,
        semantic_search_weight=1.0,rrf_k=60):
        self.store=store;self.conversation_id=conversation_id;self.corpus=corpus
        self.agent002_output=agent002_output;self.agent003_output=agent003_output
        self.orchestrator_model=orchestrator_model;self.evaluator_model=evaluator_model
        self.verifier_model=verifier_model;self.assessment_model=assessment_model
        self.search_profiles=set(search_profiles or []);self.default_search_profile=default_search_profile
        self.requested_search_profile=requested_search_profile or default_search_profile
        self.lock_search_profile=lock_search_profile;self.max_deep_evaluations=max_deep_evaluations
        self.on_event=on_event;self.search_function=search_function
        self.lexical_search_weight=lexical_search_weight;self.semantic_search_weight=semantic_search_weight;self.rrf_k=rrf_k
        self.deep_evaluations=0;self.investigations=0;self.max_investigations_per_turn=3;self.current_user_message_id=None;self.turn_id=None

    def begin_turn(self,message_id,turn_id=None):self.current_user_message_id=message_id;self.turn_id=turn_id;self.deep_evaluations=0;self.investigations=0
    def read_profile(self):return self.store.load(self.conversation_id)['profile']

    def resolve_call_ref(self,call_ref):
        item=self.store.reference(self.conversation_id,call_ref)
        if item['kind']!='call':raise ValueError(f'{call_ref} no es una referencia de convocatoria.')
        return {'source':item['source'],'call_id':item['call_id']}

    def available_references(self):
        registry=self.store.load(self.conversation_id).get('reference_registry',{})
        return ({key:'convocatoria recuperada' for key in registry.get('calls',{})} |
            {key:'evidencia documental validada' for key in registry.get('evidence',{})})

    def _register_evidence(self,artifact,result_id,default_evaluation_id=None):
        records={}
        for raw in _artifact_evidence_ids('investigation',artifact):
            evaluation_id=default_evaluation_id
            evidence_id=raw
            if '::' in raw:
                prefix,evidence_id=raw.split('::',1)
                if prefix in _artifact_evaluation_ids(artifact):evaluation_id=prefix
            if not evaluation_id:continue
            ref_id=self.store.evidence_reference(self.conversation_id,evaluation_id,evidence_id,result_id)
            records[raw]=ref_id
        return records

    def record_recommendations(self,call_refs):
        data=self.store.load(self.conversation_id);added=[]
        for call_ref in call_refs:
            call=self.resolve_call_ref(call_ref)
            ref_obj=self.store.reference(self.conversation_id,call_ref)
            if not ref_obj.get('result_ids'):
                raise ValueError(f'{call_ref} no se ha recuperado en esta conversación.')
            if not any(x.get('source')==call['source'] and str(x.get('call_id'))==call['call_id']
                for x in data.get('recommended_calls',[])):
                data.setdefault('recommended_calls',[]).append({**call,'call_ref':call_ref,
                    'recommendation_source':'orchestrator'});added.append(call_ref)
        self.store.save(self.conversation_id,data)
        return added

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
            if certainty not in {'explicit','inferred','unknown','hypothetical'}:raise ValueError('certainty no admitida.')
            if certainty!='unknown' and source_id not in user_messages:raise ValueError('El dato debe referenciar un mensaje de usuario existente.')
            value=item.get('value')
            if operation=='set' and certainty!='unknown' and value in (None,'',[],{}):raise ValueError('Un dato establecido requiere value.')
            if certainty=='unknown' or operation=='remove':value=None;certainty='unknown'
            validated.append({'field':field.strip(),'operation':operation,'certainty':certainty,
                'source_message_id':source_id,'value':value})
        before=profile_fingerprint(profile)
        for item in validated:
            previous=facts.get(item['field'],{})
            source_ids=list(dict.fromkeys((previous.get('source_message_ids') or
                ([previous['source_message_id']] if previous.get('source_message_id') else []))+[item['source_message_id']]))
            facts[item['field']]={'value':item['value'],'certainty':item['certainty'],
                'source_message_id':item['source_message_id'],'source_message_ids':source_ids,
                'updated_at':__import__('datetime').datetime.now().astimezone().isoformat()}
        semantic_changed=profile_fingerprint({'facts':facts})!=before
        if facts!=profile.get('facts',{}):
            snapshot={'version':profile.get('version',0)+(1 if semantic_changed else 0),'facts':facts}
            if semantic_changed:
                data['profile_history'].append({'version':profile.get('version',0),
                    'profile_fingerprint':profile_fingerprint(profile),'facts':profile.get('facts',{})})
            data['profile']=snapshot;self.store.save(self.conversation_id,data)
        result={'profile':self.read_profile(),'profile_fingerprint':profile_fingerprint({'facts':facts}),
            'updated_fields':[x['field'] for x in validated]}
        self.store.append_event(self.conversation_id,{'event':'profile_update','status':'completed',
            'details':{'fields':result['updated_fields'],'certainty':{x['field']:x['certainty'] for x in validated},
                'source_message_id':self.current_user_message_id}})
        return result

    def search_calls(self,query,filters=None,top_k=10,index_profile=None):
        effective_filters=dict(filters or {})
        effective_filters.setdefault('temporal','active')
        effective_filters.setdefault('reference_date',date.today().isoformat())
        requested_profile=index_profile
        effective_profile=index_profile or self.default_search_profile
        if self.lock_search_profile and index_profile and index_profile!=self.default_search_profile:
            raise ValueError(f'Perfil experimental fijo {self.default_search_profile}; el orquestador solicitó {index_profile}.')
        if not self.search_profiles:
            raise RuntimeError('No hay perfiles de búsqueda comprobados para este corpus.')
        if effective_profile not in self.search_profiles:
            raise ValueError(f'Perfil de búsqueda no disponible: solicitado={effective_profile}; disponibles={sorted(self.search_profiles)}')
        if self.search_function:
            rows=self.search_function(query,effective_filters,top_k,effective_profile)
        else:
            from ..agent001.search import CallSearchIndex,CallSearchService,_default_embedder
            from ..llm import OllamaProvider
            if self.orchestrator_model!='luna':OllamaProvider().unload_other_models('__embedding_runtime__')
            embedder=_default_embedder(self.corpus)
            rows=CallSearchService(CallSearchIndex(self.corpus),embedder,lexical_weight=self.lexical_search_weight,
                semantic_weight=self.semantic_search_weight,rrf_k=self.rrf_k).search_calls(
                    query,effective_filters,top_k,effective_profile,reference_date=effective_filters['reference_date'])
        artifact={'kind':'search','query':query,'lexical_query':query,'semantic_query':query,
            'requested_filters':filters or {},'effective_filters':effective_filters,
            'rrf_weights':{'lexical':self.lexical_search_weight,'semantic':self.semantic_search_weight,'k':self.rrf_k},
            'requested_search_profile':self.requested_search_profile,
            'requested_index_profile':requested_profile,
            'index_profile':effective_profile,'candidates':rows,'recommended_call_ids':[]}
        summary=f"{len(rows)} convocatorias recuperadas con perfil {effective_profile}."
        ref=self.store.save_result(self.conversation_id,'search',artifact,summary,turn_id=self.turn_id)
        compact=[{'source':x.get('source'),'call_id':str(x.get('identifier')),'title':x.get('title'),
            'programme':x.get('programme'),'summary':(x.get('summary') or x.get('description') or '')[:500],
            'summary_truncated':len(x.get('summary') or x.get('description') or '')>500,
            'topics':(x.get('topics') or [])[:8],'topics_truncated':len(x.get('topics') or [])>8,
            'full_result_available':True,'closing_date':x.get('closing_date'),'status':x.get('status'),
            'url':x.get('url'),'position':i+1,'score':x.get('score'),
            'temporal_state':x.get('temporal_state'),'call_ref':self.store.call_reference(
                self.conversation_id,x.get('source'),str(x.get('identifier')))} for i,x in enumerate(rows)]
        data=self.store.load(self.conversation_id)
        for row in compact:self.store.link_call_reference_result(self.conversation_id,row['call_ref'],ref['result_id'])
        # Backfill the conversational IDs into the persisted search artifact without changing raw candidates.
        _,saved=self.store.result(self.conversation_id,ref['result_id'])
        for original in saved.get('candidates',[]):
            original['call_ref']=self.store.call_reference(self.conversation_id,original.get('source'),str(original.get('identifier')))
        self.store._atomic(self.store.path(self.conversation_id)/'results'/ref['artifact_file'],saved)
        data=self.store.load(self.conversation_id)
        for row in compact:
            if not any(x.get('source')==row['source'] and str(x.get('call_id'))==row['call_id'] for x in data['recovered_calls']):
                data['recovered_calls'].append(row)
        self.store.save(self.conversation_id,data)
        return {'kind':'search','result_id':ref['result_id'],'query':query,'candidate_count':len(compact),
            'requested_filters':filters or {},'effective_filters':effective_filters,
            'requested_search_profile':self.requested_search_profile,
            'requested_index_profile':requested_profile,
            'index_profile':effective_profile,'candidates':compact,
            'recommendations':[],'recommendation_count':0,
            'note':'Relevancia temática no implica elegibilidad.'}

    def select_call(self,source,call_id):
        data=self.store.load(self.conversation_id);found=False
        for result in data.get('results',[]):
            _,artifact=self.store.result(self.conversation_id,result['result_id'])
            if result.get('kind')=='search' and any(row.get('source')==source and str(row.get('identifier'))==str(call_id)
                   for row in artifact.get('candidates',[])):found=True;break
            official=artifact.get('official') or {}
            if result.get('kind')=='call' and official.get('source')==source and str(official.get('identifier'))==str(call_id):found=True;break
        if not found:raise ValueError('La convocatoria debe haberse recuperado en una búsqueda o ficha de esta conversación antes de seleccionarla.')
        item={'source':source,'call_id':str(call_id)}
        if not any(x.get('source')==source and str(x.get('call_id'))==str(call_id) for x in data['selected_calls']):
            data['selected_calls'].append(item);self.store.save(self.conversation_id,data)
        return {'selected':item}

    def get_call(self,source,call_id):
        from ..agent001.classification import CallClassificationStore,CallRepository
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
            f"Ficha oficial de {official.get('title')}.",turn_id=self.turn_id)
        call_ref=self.store.call_reference(self.conversation_id,source,str(call_id))
        self.store.link_call_reference_result(self.conversation_id,call_ref,ref['result_id'])
        compact=dict(official);description=compact.get('description') or ''
        compact['description']=description[:1000];compact['description_truncated']=len(description)>1000
        compact['topics']=(compact.get('topics') or [])[:12]
        compact['topics_truncated']=len(official.get('topics') or [])>12
        return {'kind':'call','result_id':ref['result_id'],'call_ref':call_ref,'official':compact,'characterizations':classes,
            'full_result_available':True}

    def investigate_call(self,source,call_id,objective):
        from ..agent002.persistence import EvaluationStore
        from ..agent002.service import evaluate_call,_document_identity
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
        reused=bool(evaluation_id)
        if evaluation_id:
            result=prior.result(evaluation_id)
            self._emit('investigating_documentation','cached',{'evaluation_id':evaluation_id})
        else:result=evaluate_call(call_id,objective,source=source,model=self.evaluator_model,
            corpus=self.corpus,output=self.agent002_output,scope='focused',
            on_event=lambda event:self._emit(event['event'],event['status'],event.get('details')))
        summary={'evaluation_id':result.get('evaluation_id'),'scope':result.get('scope','focused'),
            'status':result.get('status'),'conclusion':result.get('conclusion'),
            'finding_count':len(result.get('findings',[])),
            'additional_findings_in_saved_result':max(0,len(result.get('findings',[]))-12),
            'findings':[{'id':x.get('id'),'statement':(x.get('statement') or '')[:400],
                'statement_truncated':len(x.get('statement') or '')>400,'obligation':x.get('obligation'),
                'evidence_ids':x.get('evidence_ids',[])} for x in result.get('findings',[])[:12]],
            'pending_questions':result.get('pending_questions',[]),'coverage_limitations':result.get('coverage_limitations',[])}
        result['reused']=reused
        ref=self.store.save_result(self.conversation_id,'investigation',result,
            f"Investigación {result.get('status')} · {len(result.get('findings',[]))} hallazgos.",turn_id=self.turn_id)
        evidence_refs=self._register_evidence(result,ref['result_id'],result.get('evaluation_id'))
        for finding in summary['findings']:
            finding['evidence_refs']=[evidence_refs[x] for x in finding.get('evidence_ids',[]) if x in evidence_refs]
            finding.pop('evidence_ids',None)
        summary['evidence_references']=list(dict.fromkeys(evidence_refs.values()))
        summary['call_ref']=self.store.call_reference(self.conversation_id,source,str(call_id))
        summary['reused']=reused
        summary['historical_metrics']=result.get('metrics') if reused else None
        return {'kind':'investigation',**summary}

    def assess_call(self,source,call_id):
        from ..agent002.persistence import EvaluationStore
        from ..agent003.persistence import Agent003Store
        from ..agent003.service import assess_eligibility
        if self.deep_evaluations>=self.max_deep_evaluations:
            return {'status':'budget_exhausted','message':f'Límite de {self.max_deep_evaluations} evaluaciones profundas por turno.'}
        self.deep_evaluations+=1
        profile=self.read_profile()
        a2_before={x.get('evaluation_id') for x in EvaluationStore(self.agent002_output).list()}
        a3_store=Agent003Store(self.agent003_output)
        prior_verifications=[{'evaluation_id':group.get('evaluation_id'),**x}
            for group in a3_store.list_verifications() for x in group.get('items',[])]
        verify_before={(x.get('evaluation_id'),x.get('requirement_fingerprint'),x.get('model'),x.get('created_at'))
            for x in prior_verifications}
        assessments_before={x.get('assessment_id'):x for x in a3_store.list_assessments()}
        selected=any(x.get('source')==source and str(x.get('call_id'))==str(call_id)
            for x in self.store.load(self.conversation_id).get('selected_calls',[]))
        if not selected:raise ValueError('Selecciona explícitamente la convocatoria antes de evaluar elegibilidad.')
        confirmed={'version':profile.get('version',0),'facts':{k:v for k,v in profile.get('facts',{}).items()
            if v.get('certainty')=='explicit'}}
        result=assess_eligibility(call_id,confirmed,source=source,evaluator_model=self.evaluator_model,
            verifier_model=self.verifier_model,assessment_model=self.assessment_model,
            agent002_output=self.agent002_output,output=self.agent003_output,corpus=self.corpus,
            allow_research=True,objective='Investigar requisitos de elegibilidad',
            on_event=lambda event:self._emit(event['event'],event['status'],event.get('details')))
        # Métricas locales de esta operación: solo diferencia de registros nuevos.
        a2_after=EvaluationStore(self.agent002_output).list()
        new_evaluations=[x for x in a2_after if x.get('evaluation_id') not in a2_before]
        verify_after=a3_store.verifications(result.get('evaluation_id')) if result.get('evaluation_id') else []
        new_verifications=[x for x in verify_after if (result.get('evaluation_id'),x.get('requirement_fingerprint'),
            x.get('model'),x.get('created_at')) not in verify_before]
        reused_verifications=[x for x in prior_verifications if x.get('evaluation_id')==result.get('evaluation_id')
            and x.get('technical_status')=='completed']
        previous_assessment=assessments_before.get(result.get('assessment_id'),{})
        prior_rows={x.get('requirement_fingerprint'):x for x in previous_assessment.get('requirements',[])}
        new_compliance=[]
        for item in result.get('requirements',[]):
            outcome=item.get('outcome') or {};old=prior_rows.get(item.get('requirement_fingerprint'),{}).get('outcome') or {}
            if outcome.get('technical') and outcome.get('technical')!=old.get('technical'):
                new_compliance.append(outcome['technical'])
        old_eval=next((x for x in a2_after if x.get('evaluation_id')==result.get('evaluation_id')),None)
        old_eval_metrics=(EvaluationStore(self.agent002_output).result(result.get('evaluation_id')).get('metrics') or {}) if old_eval and result.get('evaluation_id') in a2_before else {}
        prior_compliance=[(x.get('outcome') or {}).get('technical') for x in previous_assessment.get('requirements',[])
            if (x.get('outcome') or {}).get('technical')]
        result['_conversation_metrics']={
            'document_evaluator':_operation_metrics(new_evaluations,lambda x:x.get('metrics') or {},'evaluation_id'),
            'requirement_verifier':_technical_metrics(new_verifications),
            'compliance_evaluator':_technical_metrics(new_compliance),
            'reused_assessment':bool(result.get('reused')),
            'historical_reuse_cost':{
                'document_evaluator':_operation_metrics([{'metrics':old_eval_metrics,'evaluation_id':result.get('evaluation_id')}]
                    if old_eval_metrics else [],lambda x:x.get('metrics') or {},'evaluation_id'),
                'requirement_verifier':_technical_metrics(reused_verifications),
                'compliance_evaluator':_technical_metrics(prior_compliance)}}
        summary={'assessment_id':result.get('assessment_id'),'evaluation_id':result.get('evaluation_id'),
            'reused':bool(result.get('reused')),'conversation_metrics':result.get('_conversation_metrics'),
            'status':result.get('conclusion',{}).get('status'),'conclusion':result.get('conclusion',{}).get('qualification'),
            'requirement_count':len(result.get('requirements',[])),
            'additional_requirements_in_saved_result':max(0,len(result.get('requirements',[]))-20),
            'requirements':[{'id':x.get('requirement',{}).get('id'),
                'statement':(x.get('requirement',{}).get('statement') or '')[:400],
                'statement_truncated':len(x.get('requirement',{}).get('statement') or '')>400,
                'obligation':x.get('requirement',{}).get('obligation'),'verification':(x.get('verification') or {}).get('global_status'),
                'compliance':(x.get('outcome') or {}).get('status'),
                'justification':((x.get('outcome') or {}).get('justification') or '')[:300],
                'justification_truncated':len((x.get('outcome') or {}).get('justification') or '')>300,
                'evidence_ids':x.get('requirement',{}).get('evidence_ids',[])} for x in result.get('requirements',[])[:20]],
            'profile_version':profile.get('version'),'profile_fingerprint':result.get('profile_fingerprint'),
            'questions':[q for x in result.get('requirements',[]) for q in (x.get('outcome') or {}).get('additional_information_needed',[])][:12]}
        ref=self.store.save_result(self.conversation_id,'assessment',result,
            f"Elegibilidad {summary['status']} para {call_id}.",profile_version=profile.get('version'),
            profile_fingerprint=result.get('profile_fingerprint'),turn_id=self.turn_id)
        evidence_refs=self._register_evidence(result,ref['result_id'],result.get('evaluation_id'))
        for requirement in summary['requirements']:
            requirement['evidence_refs']=[evidence_refs[x] for x in requirement.pop('evidence_ids',[]) if x in evidence_refs]
        summary['evidence_references']=list(dict.fromkeys(evidence_refs.values()))
        summary['call_ref']=self.store.call_reference(self.conversation_id,source,str(call_id))
        data=self.store.load(self.conversation_id)
        evaluated={'source':source,'call_id':str(call_id),'assessment_id':result.get('assessment_id'),
            'result_id':ref['result_id'],'profile_version':profile.get('version'),'status':summary['status']}
        data.setdefault('evaluated_calls',[]).append(evaluated);self.store.save(self.conversation_id,data)
        return {'kind':'assessment',**summary}

    def read_previous_result(self,result_id,requirement_id=None,evidence_id=None,evaluation_id=None):
        from ..agent002.persistence import EvaluationStore
        ref,artifact=self.store.result(self.conversation_id,result_id)
        value={'result_id':result_id,'kind':ref['kind'],'summary':ref['summary'],
            'profile_version':ref.get('profile_version'),
            'profile_compatible':ref.get('profile_fingerprint') in (None,profile_fingerprint(self.read_profile())),
            'artifact':_compact(ref['kind'],artifact)}
        value.pop('result_id',None)
        compact=value['artifact'];registry=self.store.load(self.conversation_id).get('reference_registry',{})
        if ref['kind']=='search':
            for candidate in compact.get('candidates',[]):
                candidate['call_ref']=self.store.call_reference(self.conversation_id,candidate.get('source'),
                    str(candidate.get('call_id') or candidate.get('identifier')))
        if ref['kind'] in {'investigation','assessment'}:
            call=artifact.get('call') or {};source=call.get('source');call_id=call.get('identifier') or call.get('call_id')
            if source and call_id:compact['call_ref']=self.store.call_reference(self.conversation_id,source,str(call_id))
            eval_ids=_artifact_evaluation_ids(artifact)
            def evidence_refs(ids):
                output=[]
                for raw in ids or []:
                    ev=artifact.get('evaluation_id');local=raw
                    if '::' in raw:
                        prefix,local=raw.split('::',1)
                        if prefix in eval_ids:ev=prefix
                    found=next((key for key,item in registry.get('evidence',{}).items()
                        if item.get('evaluation_id')==ev and item.get('evidence_id')==local),None)
                    if found:output.append(found)
                return output
            for finding in compact.get('findings',[]):
                finding['evidence_refs']=evidence_refs(finding.pop('evidence_ids',[]))
            for requirement in compact.get('requirements',[]):
                requirement['evidence_refs']=evidence_refs(requirement.pop('evidence_ids',[]))
        if requirement_id:
            rows=artifact.get('requirements',[]) if ref['kind']=='assessment' else artifact.get('findings',[])
            row=next((x for x in rows if (x.get('requirement') or x).get('id')==requirement_id),None)
            if row is None:raise KeyError(f'No existe el requisito {requirement_id} en {result_id}.')
            value['requirement']=_bounded_value(row)
        if evidence_id:
            evaluation_ids=_artifact_evaluation_ids(artifact)
            if evaluation_id and evaluation_id not in evaluation_ids:
                raise ValueError('La evaluación solicitada no pertenece al resultado.')
            selected=evaluation_id
            local_id=evidence_id
            if '::' in evidence_id:
                prefix,local_id=evidence_id.split('::',1)
                if prefix not in evaluation_ids:raise ValueError('La evidencia referencia una evaluación ajena al resultado.')
                if selected and selected!=prefix:raise ValueError('evaluation_id no coincide con el origen de la evidencia.')
                selected=prefix
            selected=selected or artifact.get('evaluation_id')
            if not selected:raise ValueError('No se puede determinar la evaluación de origen de la evidencia.')
            available=_artifact_evidence_ids(ref['kind'],artifact)
            if evidence_id not in available and f'{selected}::{evidence_id}' not in available:
                raise ValueError(f'La evidencia {evidence_id} no pertenece al resultado {result_id}.')
            rows=EvaluationStore(self.agent002_output).evidences(selected)
            evidence=next((x for x in rows if x.get('evidence_id')==local_id),None)
            if not evidence:raise KeyError(f'No se encuentra la evidencia {evidence_id} en la evaluación {selected}.')
            value['evidence']={'evaluation_id':selected,'evidence_id':evidence_id,
                **{k:evidence.get(k) for k in ('text','context_text','section_hierarchy','locator','page_start',
                    'page_end','document_id','document_references')}}
            value['evidence']=_bounded_value(value['evidence'])
        return value

    def validate_references(self,references):
        validated=[]
        for ref in references:
            if isinstance(ref,str):
                obj=self.store.reference(self.conversation_id,ref)
                if obj['kind']=='call':
                    result_ids=list(reversed(obj.get('result_ids',[])))
                    resolved=None
                    for result_id in result_ids:
                        try:record,artifact=self.store.result(self.conversation_id,result_id)
                        except (OSError,KeyError,ValueError):continue
                        if record.get('kind')=='search' and any(x.get('source')==obj['source'] and
                            str(x.get('identifier'))==obj['call_id'] for x in artifact.get('candidates',[])):
                            resolved={'result_id':result_id,'kind':'search','source':obj['source'],
                                'call_id':obj['call_id'],'evaluation_id':None,'evidence_ids':[],
                                'conversation_ref':ref};break
                        official=artifact.get('official') or {}
                        if record.get('kind')=='call' and official.get('source')==obj['source'] and str(official.get('identifier'))==obj['call_id']:
                            resolved={'result_id':result_id,'kind':'call','source':obj['source'],
                                'call_id':obj['call_id'],'evaluation_id':None,'evidence_ids':[],
                                'conversation_ref':ref};break
                    if not resolved:raise ValueError(f'{ref} no tiene una búsqueda de origen válida.')
                    validated.append(resolved);continue
                result_ids=list(reversed(obj.get('result_ids',[])));resolved=None
                for result_id in result_ids:
                    try:record,artifact=self.store.result(self.conversation_id,result_id)
                    except (OSError,KeyError,ValueError):continue
                    if record.get('kind') not in {'investigation','assessment'}:continue
                    available=_artifact_evidence_ids(record['kind'],artifact)
                    if obj['evidence_id'] not in available and f"{obj['evaluation_id']}::{obj['evidence_id']}" not in available:continue
                    if obj['evaluation_id'] not in _artifact_evaluation_ids(artifact):continue
                    resolved={'result_id':result_id,'kind':record['kind'],'source':None,'call_id':None,
                        'evaluation_id':obj['evaluation_id'],'evidence_ids':[obj['evidence_id']],
                        'conversation_ref':ref};break
                if not resolved:raise ValueError(f'{ref} no está vinculado a una evidencia persistida válida.')
                validated.append(resolved);continue
            if not isinstance(ref,dict):raise ValueError('La referencia debe ser un ID conversacional.')
            result_id=ref.get('result_id');evidence_ids=ref.get('evidence_ids',[])
            if not isinstance(result_id,str):raise ValueError('Cada referencia requiere result_id.')
            ref_record,artifact=self.store.result(self.conversation_id,result_id)
            if not isinstance(evidence_ids,list) or any(not isinstance(x,str) for x in evidence_ids):raise ValueError('evidence_ids debe ser una lista de texto.')
            available=_artifact_evidence_ids(ref_record['kind'],artifact)
            if any(eid not in available for eid in evidence_ids):raise ValueError(f'La referencia contiene evidencias ajenas al resultado {result_id}.')
            if available and not evidence_ids:
                raise ValueError(f'La referencia {result_id} contiene evidencias documentales; indica los IDs citados.')
            evaluation_ids=_artifact_evaluation_ids(artifact)
            cited_evaluation=ref.get('evaluation_id')
            if cited_evaluation and cited_evaluation not in evaluation_ids:
                raise ValueError('La evaluación citada no pertenece al resultado referenciado.')
            if evidence_ids and ref_record['kind'] in {'investigation','assessment'}:
                if not cited_evaluation:raise ValueError('Una referencia documental requiere evaluation_id de origen.')
                if cited_evaluation not in evaluation_ids:raise ValueError('La evaluación citada no pertenece al resultado referenciado.')
            call=artifact.get('call') or artifact.get('official') or {}
            source=call.get('source');call_id=call.get('identifier') or call.get('call_id')
            if ref_record['kind']=='search':
                candidates=artifact.get('candidates',[])
                source=ref.get('source');call_id=ref.get('call_id')
                if candidates and not (source and call_id):
                    raise ValueError('Una referencia de búsqueda debe identificar source y call_id.')
                if candidates and not any(x.get('source')==source and str(x.get('identifier'))==str(call_id) for x in candidates):
                    raise ValueError('La convocatoria citada no pertenece a los resultados de esa búsqueda.')
            elif ref.get('source') is not None and ref.get('source')!=source:
                raise ValueError('La fuente citada no coincide con el resultado referenciado.')
            if ref_record['kind']!='search' and ref.get('call_id') is not None and str(ref.get('call_id'))!=str(call_id):
                raise ValueError('El identificador de convocatoria no coincide con el resultado referenciado.')
            validated.append({'result_id':result_id,'kind':ref_record['kind'],'source':source,
                'call_id':str(call_id) if call_id is not None else None,
                'evaluation_id':cited_evaluation or artifact.get('evaluation_id') or artifact.get('assessment_id'),
                'evidence_ids':evidence_ids})
        return validated

    def _emit(self,event,status,details=None):
        value={'event':event,'status':status,'details':details or {}}
        self.store.append_event(self.conversation_id,value)
        if self.on_event:self.on_event(value)

def _artifact_evidence_ids(kind,artifact):
    def collect(value):
        found=set()
        if isinstance(value,dict):
            for key,item in value.items():
                if key=='evidence_ids' and isinstance(item,list):found.update(x for x in item if isinstance(x,str))
                else:found.update(collect(item))
        elif isinstance(value,list):
            for item in value:found.update(collect(item))
        return found
    if kind in {'investigation','assessment'}:return collect(artifact)
    return set()

def _artifact_evaluation_ids(artifact):
    found={x for x in (artifact.get('evaluation_id'),artifact.get('followup_evaluation_id')) if isinstance(x,str)}
    def walk(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key in {'evaluation_id','source_evaluation_id'} and isinstance(item,str):found.add(item)
                else:walk(item)
        elif isinstance(value,list):
            for item in value:walk(item)
    walk(artifact);return found

def _bounded_value(value,limit=4000):
    """Limita texto devuelto al orquestador e indica cada campo que requiere consulta focalizada."""
    if isinstance(value,dict):return {key:_bounded_value(item,limit) for key,item in value.items()}
    if isinstance(value,list):
        rows=[_bounded_value(item,limit) for item in value[:20]]
        if len(value)>20:rows.append({'additional_items_available':len(value)-20,'note':'Consulta por identificador para recuperar los elementos omitidos.'})
        return rows
    if isinstance(value,str) and len(value)>limit:
        return {'text':value[:limit],'text_truncated':True,'additional_text_available':True}
    return value

def _operation_metrics(rows,metrics_of,key):
    metrics=[metrics_of(row) for row in rows]
    return {'calls':sum(int(x.get('iterations') or x.get('inference_calls') or 0) for x in metrics),
        'input_tokens':sum(int(x.get('input_tokens') or 0) for x in metrics),
        'output_tokens':sum(int(x.get('output_tokens') or 0) for x in metrics),
        'latency_ms':round(sum(float(x.get('latency_ms') or 0) for x in metrics),2),
        'failures':sum(x.get('status') not in (None,'completed') for x in rows),'reuses':0,
        'operation_ids':[x.get(key) for x in rows if x.get(key)]}

def _technical_metrics(rows):
    values=[x.get('technical') if isinstance(x,dict) and isinstance(x.get('technical'),dict) else x
        for x in rows]
    return {'calls':len(values),'input_tokens':sum(int(x.get('input_tokens') or 0) for x in values),
        'output_tokens':sum(int(x.get('output_tokens') or 0) for x in values),
        'latency_ms':round(sum(float(x.get('latency_ms') or 0) for x in values),2),
        'failures':sum(bool(x.get('error')) for x in values),'reuses':0}

def _compact(kind,artifact):
    if kind=='search':
        rows=artifact.get('candidates',[])
        candidates=[]
        for i,row in enumerate(rows[:10],1):
            description=row.get('summary') or row.get('description') or ''
            candidates.append({'position':i,'source':row.get('source'),'call_id':str(row.get('identifier')),
                'title':row.get('title'),'programme':row.get('programme'),'summary':description[:500],
                'summary_truncated':len(description)>500,'topics':(row.get('topics') or [])[:8],
                'topics_truncated':len(row.get('topics') or [])>8,'status':row.get('status'),
                'closing_date':row.get('closing_date'),'url':row.get('url')})
        recommendations=artifact.get('recommended_call_ids',[])[:5]
        return {'query':artifact.get('query'),'candidate_count':len(rows),'candidates':candidates,
            'recommended_call_ids':recommendations,'recommendation_count':len(recommendations),
            'full_result_available':True,'note':'Consulta get_call para una ficha completa.'}
    if kind=='investigation':return {'call':artifact.get('call'),'scope':artifact.get('scope','focused'),
        'status':artifact.get('status'),'conclusion':artifact.get('conclusion'),
        'finding_count':len(artifact.get('findings',[])),'findings':artifact.get('findings',[])[:12],
        'additional_findings_available':max(0,len(artifact.get('findings',[]))-12),
        'pending_questions':artifact.get('pending_questions',[]),
        'coverage_limitations':artifact.get('coverage_limitations',[])}
    if kind=='assessment':return {'call':artifact.get('call'),'scope':artifact.get('scope'),
        'conclusion':artifact.get('conclusion'),'requirement_count':len(artifact.get('requirements',[])),
        'requirements':artifact.get('requirements',[])[:20],
        'additional_requirements_available':max(0,len(artifact.get('requirements',[]))-20)}
    if kind=='call':
        official=dict(artifact.get('official') or {});description=official.get('description') or ''
        official['description']=description[:1000];official['description_truncated']=len(description)>1000
        return {'official':official,'characterizations':artifact.get('characterizations',[]),
            'note':'Consulta get_call para una ficha completa.'}
    return artifact
