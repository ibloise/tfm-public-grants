"""Paquetes autocontenidos y compactos para revisar conversaciones."""
from __future__ import annotations

import csv
from datetime import datetime
import json
import zipfile
from collections import Counter
from pathlib import Path

from ..agent002.persistence import EvaluationStore
from .persistence import ConversationStore


def export_conversation(conversation_id, *, output='reports/agent-004', agent002_output='reports/agent-002', destination=None):
    store=ConversationStore(output);data=store.load(conversation_id);folder=store.path(conversation_id)/'exports'
    folder.mkdir(parents=True,exist_ok=True)
    artifacts=[]
    for ref in data.get('results',[]):
        try:artifacts.append((ref,store.result(conversation_id,ref['result_id'])[1]))
        except (OSError,KeyError,ValueError):continue
    messages=data.get('messages',[])
    _jsonl(folder/'messages.jsonl',messages)
    (folder/'profile.json').write_text(json.dumps({'current':data.get('profile',{}),
        'history':data.get('profile_history',[]),'assessment_versions':[
            {'result_id':r.get('result_id'),'profile_version':r.get('profile_version'),
             'profile_fingerprint':r.get('profile_fingerprint')} for r in data.get('results',[]) if r.get('kind')=='assessment']},
        ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    selected_ids={(x.get('source'),str(x.get('call_id'))) for x in data.get('selected_calls',[])}
    recommended_ids={(x.get('source'),str(x.get('call_id'))) for x in data.get('recommended_calls',[])
        if x.get('recommendation_source')=='orchestrator'}
    legacy_ranked_ids={(x.get('source'),str(x.get('call_id'))) for x in data.get('recommended_calls',[])
        if not x.get('recommendation_source')}
    evaluated_ids={(x.get('source'),str(x.get('call_id'))) for x in data.get('evaluated_calls',[])}
    searches=[];requirements=[];verification=[];eligibility=[];cited={};result_summaries=[]
    for ref,artifact in artifacts:
        kind=ref.get('kind');result_summaries.append((ref,artifact))
        if kind=='search':
            for position,row in enumerate(artifact.get('candidates',[]),1):
                searches.append({'result_id':ref['result_id'],'position':position,'source':row.get('source'),
                    'call_id':row.get('identifier'),'title':row.get('title'),'programme':row.get('programme'),
                    'summary':row.get('summary') or row.get('description'),'topics':' | '.join(row.get('topics') or []),
                    'closing_date':row.get('closing_date'),'status':row.get('status'),'url':row.get('url'),
                    'recommended':(row.get('source'),str(row.get('identifier'))) in recommended_ids,
                    'legacy_top_ranked':(row.get('source'),str(row.get('identifier'))) in legacy_ranked_ids,
                    'selected':(row.get('source'),str(row.get('identifier'))) in selected_ids,
                    'evaluated':(row.get('source'),str(row.get('identifier'))) in evaluated_ids})
        if kind=='investigation':
            evaluation_id=artifact.get('evaluation_id')
            for item in artifact.get('findings',[]):
                requirements.append({'result_id':ref['result_id'],'evaluation_id':evaluation_id,
                    'requirement_id':item.get('id'),'statement':item.get('statement'),'kind':item.get('kind'),
                    'obligation':item.get('obligation'),'conditions':' | '.join(item.get('conditions') or []),
                    'exceptions':' | '.join(item.get('exceptions') or []),'evidence_ids':' | '.join(item.get('evidence_ids') or [])})
        if kind=='assessment':
            for item in artifact.get('requirements',[]):
                req=item.get('requirement') or {};ver=item.get('verification') or {};out=item.get('outcome') or {}
                common={'result_id':ref['result_id'],'evaluation_id':artifact.get('evaluation_id'),
                    'requirement_id':req.get('id'),'statement':req.get('statement'),
                    'obligation':req.get('obligation'),'evidence_ids':' | '.join(req.get('evidence_ids') or [])}
                requirements.append({**common,'kind':req.get('kind'),'conditions':' | '.join(req.get('conditions') or []),
                    'exceptions':' | '.join(req.get('exceptions') or [])})
                verification.append({**common,'status':ver.get('global_status'),'explanation':ver.get('explanation')})
                eligibility.append({**common,'status':out.get('status'),'justification':out.get('justification'),
                    'additional_information_needed':' | '.join(out.get('additional_information_needed') or [])})
    citations=[]
    for message in messages:
        citations.extend(message.get('references') or [])
    # Las evidencias asociadas a hallazgos y requisitos son evidencia usada por
    # los componentes aunque la respuesta final no las cite todas textualmente.
    for ref,artifact in artifacts:
        used_ids=_evidence_ids(artifact)
        if used_ids:
            citations.extend({'result_id':ref['result_id'],'evaluation_id':artifact.get('evaluation_id'),
                'evidence_ids':[eid]} for eid in used_ids)
    a2=EvaluationStore(agent002_output)
    for ref in citations:
        try:_,artifact=store.result(conversation_id,ref['result_id'])
        except (OSError,KeyError,ValueError):continue
        evaluation_id=ref.get('evaluation_id') or artifact.get('evaluation_id') or artifact.get('followup_evaluation_id')
        if not evaluation_id:continue
        for eid in ref.get('evidence_ids',[]):
            evidence_evaluation,evidence_id=evaluation_id,eid
            if '::' in eid:
                prefix,local=eid.split('::',1)
                if prefix in {evaluation_id,artifact.get('followup_evaluation_id')}:
                    evidence_evaluation,evidence_id=prefix,local
            key=(evidence_evaluation,eid)
            if key in cited:continue
            try:record=next((x for x in a2.evidences(evidence_evaluation) if x.get('evidence_id')==evidence_id),None)
            except (OSError,KeyError,ValueError):record=None
            if record:cited[key]={'conversation_result_id':ref['result_id'],'evaluation_id':evidence_evaluation,
                **{k:record.get(k) for k in ('text','context_text','section_hierarchy','locator',
                    'page_start','page_end','document_references')}}
            if record:cited[key]['evidence_id']=eid
    _csv(folder/'search_results.csv',searches,['result_id','position','source','call_id','title','programme','summary','topics','closing_date','status','url','recommended','legacy_top_ranked','selected','evaluated'])
    _csv(folder/'requirements.csv',requirements,['result_id','evaluation_id','requirement_id','statement','kind','obligation','conditions','exceptions','evidence_ids'])
    _csv(folder/'verification.csv',verification,['result_id','evaluation_id','requirement_id','statement','obligation','evidence_ids','status','explanation'])
    _csv(folder/'eligibility.csv',eligibility,['result_id','evaluation_id','requirement_id','statement','obligation','evidence_ids','status','justification','additional_information_needed'])
    _jsonl(folder/'evidence.jsonl',list(cited.values()))
    technical,actions=_read_logs(store.path(conversation_id)/'logs')
    # Log compacto autónomo: suficiente para reconstruir acciones sin copiar inferencias ni artefactos íntegros.
    compact_actions=[{key:row.get(key) for key in ('turn_id','iteration','at','action','arguments','status',
        'elapsed_ms','error','result')} for row in actions]
    _jsonl(folder/'actions.jsonl',compact_actions)
    counts=Counter(x.get('action','unknown') for x in actions if x.get('status')=='completed')
    def metric(calls=0,input_tokens=0,output_tokens=0,latency_ms=0,failures=0,reuses=0):
        return {'calls':calls,'input_tokens':input_tokens,'output_tokens':output_tokens,
            'latency_ms':round(latency_ms,2),'failures':failures,'reuses':reuses}
    component_metrics={'orchestrator':metric(len(technical),
        sum(x.get('input_tokens') or 0 for x in technical),sum(x.get('output_tokens') or 0 for x in technical),
        sum(x.get('latency_ms') or 0 for x in technical),sum(bool(x.get('error')) for x in technical)),
        'document_evaluator':metric(),'requirement_verifier':metric(),'compliance_evaluator':metric(),
        'search_retrieval':metric()}
    historical_cost={name:metric() for name in ('document_evaluator','requirement_verifier','compliance_evaluator')};historical_incomplete=False
    for ref,artifact in artifacts:
        kind=ref.get('kind')
        if kind=='investigation':
            if artifact.get('reused'):
                historical=artifact.get('metrics') or {}
                old=historical_cost['document_evaluator']
                old['calls']+=int(historical.get('iterations') or 0);old['input_tokens']+=int(historical.get('input_tokens') or 0)
                old['output_tokens']+=int(historical.get('output_tokens') or 0);old['latency_ms']+=float(historical.get('latency_ms') or 0)
                old['reuses']+=1
            elif artifact.get('metrics'):
                m=artifact['metrics'];v=component_metrics['document_evaluator']
                v['calls']+=int(m.get('iterations') or 0);v['input_tokens']+=int(m.get('input_tokens') or 0)
                v['output_tokens']+=int(m.get('output_tokens') or 0);v['latency_ms']+=float(m.get('latency_ms') or 0)
                v['failures']+=int(artifact.get('status')!='completed')
            else:historical_incomplete=True
        if kind=='assessment':
            current=artifact.get('_conversation_metrics')
            if current:
                for name in ('document_evaluator','requirement_verifier','compliance_evaluator'):
                    m=current.get(name) or {};v=component_metrics[name]
                    for key in ('calls','input_tokens','output_tokens','latency_ms','failures','reuses'):
                        v[key]+=m.get(key) or 0
                if current.get('reused_assessment'):historical_cost.setdefault('assessment',metric())['reuses']+=1
                for name,m in (current.get('historical_reuse_cost') or {}).items():
                    old=historical_cost.setdefault(name,metric())
                    for key in ('calls','input_tokens','output_tokens','latency_ms','failures','reuses'):
                        old[key]+=m.get(key) or 0
            else:historical_incomplete=True
    search_actions=[x for x in actions if x.get('action')=='search_calls']
    component_metrics['search_retrieval']=metric(
        calls=sum(x.get('status')=='completed' for x in search_actions),
        latency_ms=sum(x.get('elapsed_ms') or 0 for x in search_actions),
        failures=sum(x.get('status') not in {'completed','reused'} for x in search_actions),
        reuses=sum(x.get('status')=='reused' for x in search_actions))
    component_metrics['document_evaluator']['latency_ms']=round(component_metrics['document_evaluator']['latency_ms'],2)
    historical_cost['document_evaluator']['latency_ms']=round(historical_cost['document_evaluator']['latency_ms'],2)
    per_turn_components={x.get('turn_id'):{name:metric() for name in
        ('document_evaluator','requirement_verifier','compliance_evaluator')} for x in data.get('turns',[])}
    for ref,artifact in artifacts:
        target=per_turn_components.get(ref.get('turn_id'))
        if not target:continue
        if ref.get('kind')=='investigation' and not artifact.get('reused') and artifact.get('metrics'):
            m=artifact['metrics'];target['document_evaluator']=metric(int(m.get('iterations') or 0),
                int(m.get('input_tokens') or 0),int(m.get('output_tokens') or 0),float(m.get('latency_ms') or 0),
                int(artifact.get('status')!='completed'))
        if ref.get('kind')=='assessment':
            for name,m in (artifact.get('_conversation_metrics') or {}).items():
                if name in target:target[name]=m
    turn_metrics=[]
    for turn in data.get('turns',[]):
        turn_id=turn.get('turn_id');turn_inference=[x for x in technical if x.get('turn_id')==turn_id]
        turn_actions=[x for x in actions if x.get('turn_id')==turn_id]
        turn_components=per_turn_components.get(turn_id,{})
        other_calls=sum((turn_components.get(k) or {}).get('calls',0) for k in ('document_evaluator','requirement_verifier','compliance_evaluator'))
        other_input=sum((turn_components.get(k) or {}).get('input_tokens',0) for k in ('document_evaluator','requirement_verifier','compliance_evaluator'))
        other_output=sum((turn_components.get(k) or {}).get('output_tokens',0) for k in ('document_evaluator','requirement_verifier','compliance_evaluator'))
        other_latency=sum((turn_components.get(k) or {}).get('latency_ms',0) for k in ('document_evaluator','requirement_verifier','compliance_evaluator'))
        try:elapsed=round((datetime.fromisoformat(turn['finished_at'])-datetime.fromisoformat(turn['started_at'])).total_seconds()*1000,2)
        except (KeyError,TypeError,ValueError):elapsed=None
        turn_metrics.append({'turn_id':turn_id,'status':turn.get('status'),'response_time_ms':elapsed,
            'inference_calls':len(turn_inference)+other_calls,
            'input_tokens':sum(x.get('input_tokens') or 0 for x in turn_inference)+other_input,
            'output_tokens':sum(x.get('output_tokens') or 0 for x in turn_inference)+other_output,
            'inference_latency_ms':round(sum(x.get('latency_ms') or 0 for x in turn_inference)+other_latency,2),
            'searches':sum(x.get('action')=='search_calls' and x.get('status')=='completed' for x in turn_actions),
            'investigations':sum(x.get('action')=='investigate_call' and x.get('status')=='completed' for x in turn_actions),
            'assessments':sum(x.get('action')=='assess_call' and x.get('status')=='completed' for x in turn_actions),
            'errors':sum(bool(x.get('error')) for x in turn_inference+turn_actions),
            'recovered_errors':sum(x.get('status') in {'invalid_reference','invalid_recommendation','recoverable_error'} for x in turn_actions
                if any(y.get('turn_id')==x.get('turn_id') and y.get('iteration',0)>x.get('iteration',0)
                    and y.get('status') in {'completed','reused'} for y in turn_actions)),
            'terminal_errors':sum(bool(x.get('error')) for x in turn_inference+turn_actions),
            'components':turn_components})
    identified={(row.get('evaluation_id'),row.get('requirement_id')) for row in requirements
        if row.get('evaluation_id') and row.get('requirement_id')}
    verified={(row.get('evaluation_id'),row.get('requirement_id')) for row in verification
        if row.get('status')=='supported' and row.get('evaluation_id') and row.get('requirement_id')}
    infer_components=[component_metrics[x] for x in ('orchestrator','document_evaluator','requirement_verifier','compliance_evaluator')]
    total_calls=sum(x['calls'] for x in infer_components)
    metrics={'conversation_id':conversation_id,'turns':len(data.get('turns',[])),
        'completed_turns':sum(x.get('status')=='completed' for x in data.get('turns',[])),
        'partial_turns':sum(x.get('status')=='partial' for x in data.get('turns',[])),
        'failed_turns':sum(x.get('status')=='failed' for x in data.get('turns',[])),
        'interrupted_turns':sum(x.get('status')=='interrupted' for x in data.get('turns',[])),
        'finish_reasons':dict(Counter(x.get('finish_reason') or x.get('status') or 'unknown' for x in data.get('turns',[]))),
        'total_response_time_ms':sum(x.get('response_time_ms') or 0 for x in turn_metrics),
        'elapsed_wall_ms':_elapsed_wall_ms(data.get('turns',[])),
        'total_inference_latency_ms':round(sum(x['latency_ms'] for x in infer_components),2),
        'inference_calls':total_calls,'input_tokens':sum(x['input_tokens'] for x in infer_components),
        'output_tokens':sum(x['output_tokens'] for x in infer_components),'orchestrator':component_metrics['orchestrator'],
        'actions':dict(counts),
        'searches':counts.get('search_calls',0),'investigations':counts.get('investigate_call',0),
        'assessments':counts.get('assess_call',0),'errors':sum(bool(x.get('error')) for x in technical+actions)+
            sum(x.get('status') in {'partial','failed','interrupted'} for x in data.get('turns',[])),
        'recovered_errors':sum(x.get('status') in {'invalid_reference','invalid_recommendation','recoverable_error'} for x in actions
            if any(y.get('turn_id')==x.get('turn_id') and y.get('iteration',0)>x.get('iteration',0)
                and y.get('status') in {'completed','reused'} for y in actions)),
        'terminal_errors':sum(bool(x.get('error')) for x in technical+actions),
        'omitted_candidates':sum((json.loads(row.get('prompt',[{},{}])[1].get('content','{}')).get('context_budget') or {}).get('omitted_candidates',0)
            for row in technical if len(row.get('prompt') or [])>1 and isinstance(row['prompt'][1].get('content'),str)
            and _is_json_object(row['prompt'][1]['content'])),
        'recoveries':sum(x.get('status')=='completed' and any(y.get('turn_id')==x.get('turn_id') and y.get('status') in {'error','recoverable_error','invalid_reference'}
            for y in actions if y.get('iteration',0)<x.get('iteration',0)) for x in actions),
        'requirements_identified':len(identified),'requirements_verified':len(verified),
        'budget_exhaustions':sum(isinstance(x.get('result'),dict) and x['result'].get('status')=='budget_exhausted' for x in actions),
        'cached_evaluations':sum(bool(x.get('result',{}).get('reused')) for x in actions if isinstance(x.get('result'),dict)),
        'components':component_metrics,'historical_reuse_cost':historical_cost,
        'historical_metrics_incomplete':historical_incomplete,
        'historical_metrics_note':'Los costes históricos reutilizados se separan de las llamadas actuales. Conversaciones antiguas sin métricas estructuradas pueden tener costes incompletos.',
        'per_turn':turn_metrics}
    (folder/'metrics.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    configs=[]
    for row in technical:
        config=row.get('configuration') or {}
        configs.append({'model':row.get('model'),'model_identity':row.get('model_identity'),**config})
    component_models=[]
    for ref,artifact in artifacts:
        if ref.get('kind') not in {'investigation','assessment'}:continue
        item={'kind':ref.get('kind'),'evaluation_id':artifact.get('evaluation_id'),
            'models':artifact.get('models'),'model':artifact.get('model'),'model_name':artifact.get('model_name')}
        if artifact.get('evaluation_id'):
            try:
                manifest=EvaluationStore(agent002_output).manifest(artifact['evaluation_id'])
                item['model_identity']=manifest.get('model_identity')
            except (OSError,KeyError,ValueError):pass
        if ref.get('kind')=='assessment':
            verifier_map={json.dumps(identity,sort_keys=True):identity for x in artifact.get('requirements',[])
                for identity in [(x.get('verification') or {}).get('model_identity')] if identity}
            item['verifier_identities']=list(verifier_map.values())
            compliance_map={json.dumps(identity,sort_keys=True):identity for x in artifact.get('requirements',[])
                for identity in [(x.get('outcome') or {}).get('model_identity')] if identity}
            item['compliance_identities']=list(compliance_map.values())
        component_models.append(item)
    effective={'conversation_id':conversation_id,'effective':configs[-1] if configs else None,
        'search_profiles_used':list(dict.fromkeys(artifact.get('index_profile') for ref,artifact in artifacts
            if ref.get('kind')=='search' and artifact.get('index_profile'))),
        'search_profiles_requested':list(dict.fromkeys(artifact.get('requested_search_profile') for ref,artifact in artifacts
            if ref.get('kind')=='search' and artifact.get('requested_search_profile'))),
        'search_profiles_overridden_by_model':list(dict.fromkeys(artifact.get('requested_index_profile') for ref,artifact in artifacts
            if ref.get('kind')=='search')),
        'component_models':component_models,
        'results':[{'result_id':x.get('result_id'),
        'kind':x.get('kind'),'turn_id':x.get('turn_id')} for x in data.get('results',[])]}
    (folder/'configuration.json').write_text(json.dumps(effective,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    _report(folder/'REPORT.md',conversation_id,data,result_summaries)
    dest=Path(destination) if destination else Path(output)/'exports'/f'{conversation_id}.zip'
    dest.parent.mkdir(parents=True,exist_ok=True);tmp=dest.with_suffix(dest.suffix+'.tmp')
    names=['REPORT.md','messages.jsonl','profile.json','search_results.csv','requirements.csv','verification.csv',
        'eligibility.csv','evidence.jsonl','metrics.json','configuration.json','actions.jsonl']
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as archive:
            for name in names:archive.write(folder/name,name)
        tmp.replace(dest)
    finally:
        if tmp.exists():tmp.unlink()
    return dest


def _read_logs(folder):
    values={'inference':[],'actions':[]}
    for kind in values:
        path=folder/f'{kind}.jsonl'
        if path.is_file():
            for line in path.read_text(encoding='utf-8').splitlines():
                try:values[kind].append(json.loads(line))
                except ValueError:continue
    return values['inference'],values['actions']

def _elapsed_wall_ms(turns):
    starts=[];ends=[]
    for row in turns:
        try:
            if row.get('started_at'):starts.append(datetime.fromisoformat(row['started_at']))
            if row.get('finished_at'):ends.append(datetime.fromisoformat(row['finished_at']))
        except (TypeError,ValueError):continue
    return round((max(ends)-min(starts)).total_seconds()*1000,2) if starts and ends else None

def _csv(path,rows,columns):
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns,extrasaction='ignore');writer.writeheader();writer.writerows(rows)

def _jsonl(path,rows):
    path.write_text(''.join(json.dumps(row,ensure_ascii=False,sort_keys=True)+'\n' for row in rows),encoding='utf-8')

def _is_json_object(value):
    try:return isinstance(json.loads(value),dict)
    except (TypeError,ValueError):return False

def _evidence_ids(value):
    found=set()
    if isinstance(value,dict):
        for key,item in value.items():
            if key=='evidence_ids' and isinstance(item,list):found.update(x for x in item if isinstance(x,str))
            else:found.update(_evidence_ids(item))
    elif isinstance(value,list):
        for item in value:found.update(_evidence_ids(item))
    return found

def _report(path,conversation_id,data,results):
    lines=['# Informe de conversación','',f'ID: `{conversation_id}`',
        f"Estado: **{data.get('turn_status','desconocido')}**",'', '## Conversación','']
    for message in data.get('messages',[]):
        speaker='Solicitante' if message.get('role')=='user' else 'Asistente'
        lines += [f"### {speaker}", '', message.get('content',''), '']
        for ref in message.get('references') or []:
            lines.append(f"Referencia: {ref.get('kind')} · {ref.get('source') or ''}/{ref.get('call_id') or ''} · evaluación {ref.get('evaluation_id') or 'no indicada'} · evidencias {', '.join(ref.get('evidence_ids') or [])}")
        lines.append('')
    lines += ['## Resultados asociados','']
    for ref,artifact in results:
        kind=ref.get('kind');title={'search':'Convocatorias recuperadas','call':'Ficha de convocatoria',
            'investigation':'Investigación documental','assessment':'Evaluación de elegibilidad'}.get(kind,'Resultado')
        call=artifact.get('call') or artifact.get('official') or {}
        lines += [f"### {title} · {call.get('title') or call.get('identifier') or ''}", '',ref.get('summary') or '']
        if kind=='search':
            for position,row in enumerate(artifact.get('candidates',[]),1):
                lines.append(f"{position}. **{row.get('title') or row.get('identifier')}** · {row.get('programme') or 'Programa no indicado'} · {row.get('source')}/{row.get('identifier')}")
                lines.append(f"   - {row.get('summary') or row.get('description') or 'Sin resumen'}")
        elif kind=='investigation':
            lines += [f"Conclusión documental: {artifact.get('conclusion') or artifact.get('status') or 'sin conclusión'}",'']
            for finding in artifact.get('findings',[]):
                lines.append(f"- **{finding.get('statement') or finding.get('id')}** · {finding.get('obligation','unknown')} · evidencias: {', '.join(finding.get('evidence_ids') or [])}")
        elif kind=='assessment':
            conclusion=artifact.get('conclusion') or {};lines += [f"Conclusión: {conclusion.get('qualification') or conclusion.get('status') or 'indeterminada'}",'']
            for item in artifact.get('requirements',[]):
                req=item.get('requirement') or {};ver=item.get('verification') or {};out=item.get('outcome') or {}
                lines.append(f"- **{req.get('statement') or req.get('id')}** · verificación {ver.get('global_status','pendiente')} · cumplimiento {out.get('status','indeterminado')}")
                if out.get('justification'):lines.append(f"  - {out['justification']}")
                if req.get('conditions'):lines.append(f"  - Condiciones: {'; '.join(req['conditions'])}")
                if req.get('exceptions'):lines.append(f"  - Alternativas o excepciones: {'; '.join(req['exceptions'])}")
        lines.append('')
    lines += ['## Perfil actual','']
    for key,item in (data.get('profile',{}).get('facts') or {}).items():
        lines.append(f"- **{key}:** {item.get('value') or 'Desconocido'} ({item.get('certainty','unknown')})")
    path.write_text('\n'.join(lines)+'\n',encoding='utf-8')
