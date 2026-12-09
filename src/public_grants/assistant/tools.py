"""Herramientas conversacionales que operan sobre la persistencia compartida."""
from __future__ import annotations
from datetime import datetime,timezone
import hashlib,json

class ConversationToolSupport:
    def __init__(self,*,store,conversation_id):
        self.store=store;self.conversation_id=conversation_id;self.deep_evaluations=0;self.investigations=0;self.max_investigations_per_turn=3;self.current_user_message_id=None;self.turn_id=None;self.on_event=None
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
                source_id=self.current_user_message_id
                if not isinstance(field,str) or not field.strip():raise ValueError('Cada dato requiere field.')
                if operation not in {'set','remove'}:raise ValueError('operation debe ser set o remove.')
                if certainty not in {'explicit','inferred','unknown','hypothetical'}:raise ValueError('certainty no admitida.')
                if source_id not in user_messages:raise ValueError('El dato debe referenciar un mensaje de usuario existente.')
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
                        call_ref=obj.get('call_ref');call=None
                        if call_ref:
                            try:call=self.store.reference(self.conversation_id,call_ref)
                            except KeyError:continue
                            if call.get('kind')!='call':continue
                        resolved={'result_id':result_id,'kind':record['kind'],
                            'source':call.get('source') if call else None,
                            'call_id':call.get('call_id') if call else None,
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


def profile_fingerprint(value):
    import hashlib,json
    facts=value.get('facts',{}) if isinstance(value,dict) else {}
    semantic={key:{'value':item.get('value'),'certainty':item.get('certainty','explicit')}
        for key,item in sorted(facts.items()) if isinstance(item,dict) and item.get('certainty','explicit')=='explicit'}
    return hashlib.sha256(json.dumps(semantic,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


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
