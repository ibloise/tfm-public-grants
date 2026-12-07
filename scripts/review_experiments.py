"""Visor legible de convocatorias y resultados de AGENT-001."""
from __future__ import annotations
import argparse,os,sys
from datetime import date
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from public_grants.agent001.classification import CallClassificationStore,CallRepository
from public_grants.agent001.search import CallSearchIndex,CallSearchService,_default_embedder
from public_grants.agent001.review import HumanReviewStore
from public_grants.agent002.persistence import EvaluationStore
from public_grants.agent003.persistence import Agent003Store
from public_grants.agent002.persistence import EvaluationStore as Agent002Store

DIMENSIONS=[('summary','Resumen'),('topics','Temáticas'),('sectors','Sectores'),('activities','Actividades financiadas'),
    ('target_entities','Destinatarios potenciales'),('geographic_scope','Ámbito geográfico'),
    ('participation_mode','Modalidad de participación'),('funding_type','Tipo de financiación')]
MODELS=('qwen','ministral')

def _args():
    parser=argparse.ArgumentParser(add_help=False)
    parser.add_argument('--corpus',default=os.getenv('PUBLIC_GRANTS_CORPUS',str(ROOT/'corpus_exp001')))
    parser.add_argument('--output',default=os.getenv('AGENT001_OUTPUT',str(ROOT/'reports'/'agent-001')))
    parser.add_argument('--agent002-output',default=os.getenv('AGENT002_OUTPUT',str(ROOT/'reports'/'agent-002')))
    parser.add_argument('--agent003-output',default=os.getenv('AGENT003_OUTPUT',str(ROOT/'reports'/'agent-003')))
    args,_=parser.parse_known_args();return args

def _display(value):
    if value in (None,'',[],{}):return 'Sin dato disponible'
    if isinstance(value,list):return ', '.join(str(x) for x in value) or 'Sin dato disponible'
    return str(value)

def _field_display(key,value):
    categories={'participation_mode':{'individual':'Individual','consortium':'Consorcio','both':'Ambos','unknown':'Desconocido'},
        'funding_type':{'grant':'Subvención','loan':'Préstamo','mixed':'Instrumento mixto','other':'Otro','unknown':'Desconocido'}}
    if key in categories:return categories[key].get(value,str(value or 'Desconocido'))
    return _display(value)

def _move_comparison(delta,count):
    import streamlit as st
    st.session_state['comparison_case']=(int(st.session_state.get('comparison_case',0))+delta)%count

def _classification_rows(store,pilot_path):
    import json
    pilot_path=Path(pilot_path)
    try:pilot=json.loads(pilot_path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}
    return store.for_pilot(pilot)

def _safe_json(value):
    import json
    try:return json.loads(value) if value else {}
    except (ValueError,TypeError):return {}

def _rating_form(reviews,call,model,key_suffix):
    import streamlit as st
    existing=reviews.get_classification(call['source'],call['identifier'],model) or {}
    with st.container(border=True):
        st.caption(f'Valoración humana · {model.title()}')
        rating=st.selectbox('Valoración',['Pendiente de revisión','Adecuada','Parcialmente adecuada','Inadecuada'],
            index=['Pendiente de revisión','Adecuada','Parcialmente adecuada','Inadecuada'].index(existing.get('rating','Pendiente de revisión')),
            key=f'rating-{key_suffix}-{model}')
        observations=st.text_input('Observaciones opcionales',value=existing.get('observations',''),key=f'obs-{key_suffix}-{model}')
        if st.button('Guardar valoración',key=f'save-{key_suffix}-{model}'):
            reviews.rate_classification(call['source'],call['identifier'],model,rating,observations)
            st.success('Valoración guardada.')

def _render_evidence_details(st,evidence,evidence_id):
    st.markdown(f"**Evidencia {evidence_id} · {evidence.get('locator',{}).get('label') or 'Documento'}**")
    references=evidence.get('document_references') or []
    source_name=next((x.get('title') or x.get('name') or x.get('filename') for x in references
        if isinstance(x,dict) and (x.get('title') or x.get('name') or x.get('filename'))),None)
    if source_name:st.caption(f'Documento de origen: {source_name}')
    st.caption(' / '.join(evidence.get('section_hierarchy') or []) or 'Sección no indicada')
    if evidence.get('page_start'):st.caption(f"Página {evidence['page_start']}"+(f"–{evidence['page_end']}" if evidence.get('page_end') not in (None,evidence.get('page_start')) else ''))
    st.text(evidence.get('text') or '')
    if evidence.get('context_text'):st.caption(evidence['context_text'])
    for reference in references:
        if isinstance(reference,str) and reference.startswith(('http://','https://')):
            st.link_button('Abrir documento original',reference)
        elif isinstance(reference,dict):
            url=reference.get('url') or reference.get('href')
            if url:st.link_button('Abrir documento original',url)

def _render_assistant(st,args):
    import json
    from public_grants.agent004.service import chat,conversations
    from public_grants.agent004.persistence import ConversationStore
    from public_grants.agent001.search import CallSearchIndex
    st.subheader('Asistente de financiación pública')
    st.caption('Consulta convocatorias, requisitos y evaluaciones trazables. La relevancia temática no implica elegibilidad.')
    output=Path(args.output).parent/'agent-004'
    try:rows=conversations(output=output)
    except (OSError,ValueError):rows=[]
    known=[x['conversation_id'] for x in rows]
    current=st.session_state.get('agent005_conversation')
    left,right=st.columns([4,1])
    if right.button('Nueva conversación',use_container_width=True):
        data=ConversationStore(output).create();st.session_state['agent005_conversation']=data['conversation_id'];st.rerun()
    if known:
        labels={x['conversation_id']:f"{x['conversation_id'][:8]} · {len(x.get('messages',[]))} mensajes" for x in rows}
        selected=left.selectbox('Conversaciones anteriores',known,
            index=known.index(current) if current in known else 0,
            format_func=lambda value:labels[value],key='agent005_conversation_select')
        st.session_state['agent005_conversation']=selected
    elif current not in known:
        st.info('Crea una conversación para empezar. No se cargan modelos hasta enviar un mensaje.')
        return
    conversation_id=st.session_state['agent005_conversation']
    conversation=ConversationStore(output).load(conversation_id)
    facts=conversation.get('profile',{}).get('facts',{})
    st.sidebar.caption(f"Estado del último turno: {conversation.get('turn_status','idle')}")
    with st.sidebar:
        st.markdown('### Perfil del solicitante')
        labels={'entity_type':'Tipo de entidad','country':'País','sector':'Sector','activities':'Actividades',
            'project_description':'Proyecto','consortium':'Consorcio'}
        if not facts:st.caption('Aún no hay datos registrados.')
        for key,item in facts.items():
            certainty={'explicit':'Confirmado por el usuario','inferred':'Inferido, pendiente de confirmar','unknown':'Desconocido'}.get(item.get('certainty'),'Desconocido')
            value=item.get('value') or 'Sin dato'
            st.markdown(f"**{labels.get(key,key.replace('_',' ').title())}:** {value}")
            st.caption(certainty)
        st.caption(f"Versión de perfil {conversation.get('profile',{}).get('version',0)}")
        with st.expander('Modelos y ejecución efectivos'):
            log_path=ConversationStore(output).path(conversation_id)/'logs'/'inference.jsonl'
            latest=None
            if log_path.is_file():
                for line in log_path.read_text(encoding='utf-8').splitlines():
                    try:latest=json.loads(line)
                    except ValueError:continue
            if latest:
                actual=latest.get('effective_model') or {}
                st.write(f"Orquestador efectivo: {actual.get('name') or latest.get('model')}")
                identity=' · '.join(str(actual.get(key)) for key in ('family','parameter_size','quantization') if actual.get(key))
                if identity:st.caption(identity)
                gpu=actual.get('gpu_execution') or {}
                if gpu:st.caption(f"Runtime GPU: {gpu.get('processor','estado no indicado')} · contexto cargado {gpu.get('context_length','no indicado')}")
            actual_components=[]
            for ref in conversation.get('results',[]):
                if ref.get('kind') not in {'investigation','assessment'}:continue
                try:_,artifact=ConversationStore(output).result(conversation_id,ref['result_id'])
                except (OSError,ValueError,KeyError):continue
                names=artifact.get('models') or {}
                model=artifact.get('model') or artifact.get('model_name')
                if names:actual_components.append(', '.join(f'{key}: {value}' for key,value in names.items()))
                elif model:actual_components.append(f"Evaluador documental: {model}")
            for value in dict.fromkeys(actual_components):st.caption(value)
        with st.expander('Configuración avanzada de modelos y búsqueda'):
            model_options=['qwen','ministral','luna']
            orchestrator=st.selectbox('Orquestador',model_options,index=0,key='agent005_orchestrator')
            evaluator=st.selectbox('Evaluador documental',['qwen','ministral'],index=0,key='agent005_evaluator')
            verifier=st.selectbox('Verificador',model_options,index=2,key='agent005_verifier')
            assessor=st.selectbox('Evaluador de cumplimiento',model_options,index=0,key='agent005_assessor')
            try:profiles={x['profile'] for x in CallSearchIndex(args.corpus).profiles()}
            except (OSError,ValueError):profiles=set()
            enriched='enriched:qwen:operational-v1'
            qwen_profiles=sorted(x for x in profiles if x.startswith('enriched:qwen:'))
            default_profile=(enriched if enriched in profiles else qwen_profiles[-1] if qwen_profiles
                else 'baseline' if 'baseline' in profiles else sorted(profiles)[0] if profiles else None)
            profile_options=sorted(profiles)
            search_profile=st.selectbox('Perfil de búsqueda',profile_options,
                index=profile_options.index(default_profile) if default_profile else None,
                key='agent005_search_profile',disabled=not profile_options) if profile_options else None
            st.caption(f"Uso efectivo: {orchestrator} · {evaluator} · {verifier} · {assessor} · {search_profile or 'ninguno'}")
            if not profiles:st.error('No hay perfiles de búsqueda disponibles. Comprueba el corpus y sus índices antes de iniciar modelos.')
            elif search_profile=='baseline' and qwen_profiles:st.info('Se usa baseline, según la selección actual; los perfiles enriquecidos siguen disponibles.')
            max_iterations=st.number_input('Límite de iteraciones',min_value=1,max_value=20,value=10,step=1)
            max_output_tokens=st.number_input('Reserva de salida del orquestador',min_value=256,max_value=1536,value=800,step=64)
    for message in conversation.get('messages',[]):
        with st.chat_message('user' if message.get('role')=='user' else 'assistant'):
            st.markdown(message.get('content',''))
            if message.get('references'):
                with st.expander('Referencias consultadas'):
                    st.caption('Se comprueba que las evidencias pertenecen al resultado citado; esa comprobación no valida semánticamente la afirmación de la respuesta.')
                    for ref in message['references']:
                        st.caption(f"{ref.get('kind')} · {ref.get('source') or ''}/{ref.get('call_id') or ''} · {ref.get('evaluation_id') or ref.get('result_id')}")
                        if ref.get('evidence_ids'):
                            st.write('Evidencias: '+', '.join(ref['evidence_ids']))
                            try:
                                _,artifact=ConversationStore(output).result(conversation_id,ref['result_id'])
                                evaluation_id=ref.get('evaluation_id') or artifact.get('evaluation_id')
                                if evaluation_id:
                                    evidence_store=EvaluationStore(args.agent002_output)
                                    evidence={x.get('evidence_id'):x for x in evidence_store.evidences(evaluation_id)}
                                    for evidence_id in ref['evidence_ids']:
                                        row=evidence.get(evidence_id)
                                        if row is None and '::' in evidence_id:
                                            source_evaluation,local_id=evidence_id.split('::',1)
                                            row=next((x for x in evidence_store.evidences(source_evaluation)
                                                if x.get('evidence_id')==local_id),None)
                                        if row:
                                            _render_evidence_details(st,row,evidence_id)
                            except (OSError,ValueError,KeyError):st.caption('La evidencia citada no está disponible en el almacén local.')
    all_recommendations=conversation.get('recommended_calls',[])
    recommendations=[x for x in all_recommendations if x.get('recommendation_source')=='orchestrator']
    legacy_ranked=[x for x in all_recommendations if not x.get('recommendation_source')]
    recovered=conversation.get('recovered_calls',[])
    if recovered or recommendations or legacy_ranked:
        st.caption(f"{len(recovered)} recuperadas · {len(recommendations)} recomendadas explícitamente · {len(conversation.get('selected_calls',[]))} seleccionadas · {len(conversation.get('evaluated_calls',[]))} evaluadas")
    if legacy_ranked:
        st.info(f'{len(legacy_ranked)} registros históricos proceden del top de búsqueda automático; se conservan como histórico y no se consideran recomendaciones explícitas.')
    if recommendations:
        st.markdown('### Convocatorias recomendadas')
        st.caption('Identificadas expresamente por el asistente; no constituyen una evaluación de elegibilidad.')
        if len(recommendations)>10:st.caption(f'Mostrando las 10 más recientes; hay {len(recommendations)-10} recomendaciones anteriores en “Más recomendaciones”.')
        for item in recommendations[-10:]:
            title=item.get('title') or item.get('call_id')
            with st.container(border=True):
                st.markdown(f"**{title}**")
                st.caption(f"{item.get('programme') or 'Programa no indicado'} · Cierre: {item.get('closing_date') or 'No indicado'} · Estado: {item.get('status') or 'No indicado'}")
                st.write(item.get('summary') or 'Resumen no disponible.')
                if item.get('topics'):st.caption('Temáticas: '+', '.join(item['topics']))
                if item.get('summary_truncated') or item.get('topics_truncated'):
                    st.caption('Se muestra un resumen compacto; consulta la ficha para los datos completos.')
                if item.get('url'):st.link_button('Fuente oficial',item['url'])
                a,b,c=st.columns(3)
                if a.button('Consultar ficha',key=f"call-detail-{item['source']}-{item['call_id']}"):
                    st.session_state['agent005_seed']=f"Consulta la ficha de la convocatoria {item['call_id']} de {item['source']}."
                if b.button('Seleccionar',key=f"call-select-{item['source']}-{item['call_id']}"):
                    st.session_state['agent005_seed']=f"Selecciono la convocatoria {item['call_id']} de {item['source']}."
                if c.button('Evaluar elegibilidad',key=f"call-assess-{item['source']}-{item['call_id']}"):
                    st.session_state['agent005_seed']=f"Selecciono {item['call_id']} de {item['source']} y solicito una evaluación global de elegibilidad."
        if len(recommendations)>10:
            with st.expander(f"Más recomendaciones ({len(recommendations)-10})"):
                for item in recommendations[:-10]:
                    st.markdown(f"- **{item.get('title') or item.get('call_id')}** · {item.get('source')}/{item.get('call_id')} · {item.get('programme') or 'Programa no indicado'}")
        recommended_keys={(x.get('source'),str(x.get('call_id'))) for x in recommendations}
        remaining=[x for x in recovered if (x.get('source'),str(x.get('call_id'))) not in recommended_keys]
        if remaining:
            with st.expander(f"Otras convocatorias recuperadas ({len(remaining)})"):
                for item in remaining:
                    st.markdown(f"- **{item.get('title') or item.get('call_id')}** · {item.get('programme') or 'Programa no indicado'} · posición {item.get('position')}")
    assessments=[(ref,ConversationStore(output).result(conversation_id,ref['result_id'])[1])
        for ref in conversation.get('results',[]) if ref.get('kind')=='assessment']
    if assessments:
        st.markdown('### Evaluaciones de elegibilidad')
        for ref,assessment in assessments:
            conclusion=assessment.get('conclusion') or {};status=conclusion.get('status','indeterminate')
            label={'eligible':'Elegible según los requisitos evaluados','not_eligible':'No elegible por impedimentos establecidos',
                'indeterminate':'Elegibilidad indeterminada'}.get(status,'Elegibilidad indeterminada')
            if assessment.get('scope')!='eligibility':label='Evaluación focalizada · no permite concluir elegibilidad global'
            with st.container(border=True):
                st.markdown(f"**{label}**")
                if ref.get('profile_version')!=conversation.get('profile',{}).get('version'):
                    st.warning(f"Esta evaluación corresponde a la versión {ref.get('profile_version')} del perfil; la versión actual es {conversation.get('profile',{}).get('version')}.")
                st.write(conclusion.get('qualification') or 'Conclusión no disponible.')
                rows=[]
                blockers=set(conclusion.get('blocking_requirement_ids',[]))
                for item in assessment.get('requirements',[]):
                    req=item.get('requirement',{});ver=item.get('verification') or {};outcome=item.get('outcome') or {}
                    rows.append({'Requisito':req.get('statement') or req.get('id'),
                        'Verificación documental':ver.get('global_status') or 'Pendiente',
                        'Cumplimiento':outcome.get('status') or 'Indeterminado',
                        'Impedimento obligatorio':'Sí' if req.get('id') in blockers else ''})
                if rows:st.dataframe(rows,use_container_width=True,hide_index=True)
                if assessment.get('call',{}).get('url'):st.link_button('Abrir fuente oficial',assessment['call']['url'])
                evidence_store=EvaluationStore(args.agent002_output)
                try:evidence_by_id={x.get('evidence_id'):x for x in evidence_store.evidences(assessment['evaluation_id'])}
                except (OSError,KeyError,ValueError):evidence_by_id={}
                for item in assessment.get('requirements',[]):
                    req=item.get('requirement') or {};ver=item.get('verification') or {};outcome=item.get('outcome') or {}
                    title=req.get('statement') or req.get('id') or 'Requisito'
                    with st.expander(f"Detalle · {title}"):
                        if req.get('conditions'):st.markdown('**Condiciones:** '+'; '.join(req['conditions']))
                        if req.get('exceptions'):st.markdown('**Alternativas y excepciones:** '+'; '.join(req['exceptions']))
                        st.markdown('**Verificación documental**');st.write(ver.get('explanation') or ver.get('global_status') or 'Pendiente')
                        st.markdown('**Cumplimiento del perfil**');st.write(outcome.get('justification') or 'Indeterminado')
                        ids=req.get('evidence_ids') or []
                        for evidence_id in ids:
                            evidence=evidence_by_id.get(evidence_id)
                            if evidence:
                                _render_evidence_details(st,evidence,evidence_id)
                            else:st.caption(f'Evidencia {evidence_id}: no disponible en el almacén local.')
                pending=[q for item in assessment.get('requirements',[]) for q in (item.get('outcome') or {}).get('additional_information_needed',[])]
                if pending:
                    st.markdown('**Información pendiente**')
                    for question in dict.fromkeys(pending):st.markdown(f'- {question}')
    with st.expander('Exportar conversación'):
        if st.button('Preparar paquete de revisión',key=f'export-{conversation_id}'):
            from public_grants.agent004.exports import export_conversation
            path=export_conversation(conversation_id,output=output,agent002_output=args.agent002_output)
            st.session_state['agent005_export_path']=str(path)
        export_path=st.session_state.get('agent005_export_path')
        if export_path and Path(export_path).is_file():
            st.download_button('Descargar paquete ZIP',Path(export_path).read_bytes(),
                file_name=f'{conversation_id}.zip',mime='application/zip')
    prompt=st.chat_input('Describe tu entidad o pregunta sobre financiación…',disabled=not profiles)
    prompt=prompt or st.session_state.pop('agent005_seed',None)
    if prompt:
        progress=st.status('Iniciando turno…',expanded=True)
        labels={'search_calls':'Buscando convocatorias','get_call':'Consultando ficha de convocatoria',
            'investigate_call':'Investigando documentación','assess_call':'Evaluando cumplimiento',
            'investigating_documentation':'Investigando documentación','identifying_requirements':'Identificando requisitos',
            'verifying_requirements':'Verificando requisitos','evaluating_compliance':'Evaluando cumplimiento',
            'search_evidence':'Buscando evidencias','read_evidence':'Consultando evidencias',
            'expand_evidence':'Ampliando contexto documental','update_memory':'Actualizando hallazgos',
            'update_profile':'Actualizando perfil','respond':'Elaborando respuesta'}
        def on_event(event):
            action=event.get('event','')
            details=event.get('details') or {};label=labels.get(action,action.replace('_',' ').capitalize())
            if details.get('call_id'):label+=f" · {details['call_id']}"
            if details.get('requirement_id'):label+=f" · {details['requirement_id']}"
            if details.get('iteration') is not None:label+=f" · iteración {details['iteration']}"
            if details.get('completed') is not None and details.get('total') is not None:
                label+=f" · {details['completed']}/{details['total']} requisitos"
            if event.get('status')=='cached':label+=' · resultado reutilizado'
            progress.update(label=label,state='running')
        try:
            result=chat(prompt,conversation_id=conversation_id,corpus=args.corpus,output=output,
                agent002_output=args.agent002_output,agent003_output=args.agent003_output,
                orchestrator_model=orchestrator,evaluator_model=evaluator,verifier_model=verifier,
                assessment_model=assessor,search_profiles=profiles,default_search_profile=search_profile,
                lock_search_profile=True,on_event=on_event,max_iterations=int(max_iterations),
                max_tokens=int(max_output_tokens))
            progress.update(label='Turno completado',state='complete')
            st.rerun()
        except Exception as exc:
            progress.update(label='No se pudo completar el turno',state='error')
            st.error(f'{type(exc).__name__}: {exc}')
    retryable=[x for x in conversation.get('turns',[]) if x.get('status') in {'interrupted','partial','failed','running','pending'}]
    if retryable:
        retry_labels=[f"{x.get('turn_id')} · {x.get('status')} · {x.get('user_message_id')}" for x in retryable]
        selected_retry=st.selectbox('Turno que se reintentará',retry_labels,key='agent005_retry_selection')
        st.session_state['agent005_retry_turn']=retryable[retry_labels.index(selected_retry)]['turn_id']
        if st.button('Reintentar turno seleccionado'):
            try:
                result=chat('',conversation_id=conversation_id,corpus=args.corpus,output=output,
                    agent002_output=args.agent002_output,agent003_output=args.agent003_output,
                    orchestrator_model=orchestrator,evaluator_model=evaluator,verifier_model=verifier,
                    assessment_model=assessor,search_profiles=profiles,default_search_profile=search_profile,
                    lock_search_profile=True,max_iterations=int(max_iterations),max_tokens=int(max_output_tokens),
                    retry=True,retry_turn_id=st.session_state.get('agent005_retry_turn'))
                st.rerun()
            except Exception as exc:st.error(f'{type(exc).__name__}: {exc}')

def main():
    import streamlit as st
    args=_args();st.set_page_config(page_title='Asistente de financiación pública',layout='wide')
    try:
        repo=CallRepository(args.corpus);calls=repo.calls()
    except (OSError,ValueError) as exc:
        st.error(f'No se puede leer el corpus configurado: {exc}');return
    classifications=CallClassificationStore(args.corpus);by_call_model=_classification_rows(classifications,Path(args.output)/'pilot.json')
    reviews=HumanReviewStore(args.output)
    screen=st.sidebar.radio('Sección',['Asistente','Explorador de convocatorias','Evaluaciones documentales',
        'Elegibilidad','Experimentos y revisión','Comparación de clasificadores','Evaluación del buscador'],
        index=0,key='agent001_screen')

    if screen=='Asistente':
        _render_assistant(st,args)
    elif screen=='Explorador de convocatorias':
        st.subheader('Explorador de convocatorias')
        search=st.text_input('Buscar por título, identificador o descripción')
        a,b,c=st.columns(3)
        sources=['Todas']+sorted({str(row['source']) for row in calls})
        programs=['Todos']+sorted({str(row.get('programme')) for row in calls if row.get('programme')})
        source=a.selectbox('Fuente',sources);program=b.selectbox('Programa',programs)
        status=c.text_input('Estado (opcional)')
        date_filter=st.checkbox('Filtrar fecha de cierre')
        cutoff=st.date_input('Cierre hasta',value=date.today()) if date_filter else None
        filtered=[]
        for call in calls:
            if source!='Todas' and call['source']!=source:continue
            if program!='Todos' and program not in str(call.get('programme') or ''):continue
            if status and status.casefold() not in str(call.get('status') or '').casefold():continue
            if cutoff and call.get('closing_date'):
                try:
                    if date.fromisoformat(str(call['closing_date'])[:10])>cutoff:continue
                except ValueError:pass
            if search and search.casefold() not in ' '.join((call.get('title',''),call['identifier'],call.get('description',''))).casefold():continue
            cls=next((by_call_model.get((call['source'],str(call['identifier']),model)) for model in MODELS
                      if by_call_model.get((call['source'],str(call['identifier']),model),{}).get('execution_status')=='completed'),None)
            char=(cls or {}).get('characterization',{})
            filtered.append({'Título':call['title'],'Identificador':call['identifier'],'Programa':call.get('programme') or '—',
                'Fuente':call['source'],'Estado':call.get('status') or 'Desconocido','Cierre':call.get('closing_date') or '—',
                'Resumen':char.get('summary') or call.get('description','')[:240],
                'Temáticas':_display(char.get('topics') or call.get('topics'))})
        st.caption(f'{len(filtered)} convocatorias')
        if filtered:st.dataframe(filtered,use_container_width=True,hide_index=True)
        options=[(c['source'],str(c['identifier'])) for c in calls]
        if not options:st.info('El corpus no contiene convocatorias.');return
        current=st.session_state.get('explorer_call',options[0])
        if current not in options:current=options[0]
        chosen=st.selectbox('Abrir ficha',options,index=options.index(current),
            format_func=lambda key:next(f"{x['title']} · {x['identifier']}" for x in calls if (x['source'],str(x['identifier']))==key),key='explorer_call')
        call=next(x for x in calls if (x['source'],str(x['identifier']))==chosen)
        st.divider();st.header(call['title']);st.caption(f"{call['identifier']} · {call.get('programme') or 'Programa no indicado'} · {call['source']}")
        st.markdown('**Información oficial de la convocatoria**')
        st.write(call.get('description') or 'La fuente no proporcionó una descripción textual en la captura disponible.')
        left,right=st.columns(2)
        left.write(f"**Estado:** {call.get('status') or 'Desconocido'}")
        left.write(f"**Apertura:** {call.get('opening_date') or 'No indicada'}")
        left.write(f"**Cierre:** {call.get('closing_date') or 'No indicada'}")
        left.write(f"**Presupuesto original:** {_display(call.get('budget'))}")
        if call.get('url'):right.link_button('Abrir convocatoria oficial',call['url'])
        st.markdown('**Caracterización generada · orientativa**')
        available=[(model,by_call_model.get((call['source'],str(call['identifier']),model))) for model in MODELS]
        available=[(m,r) for m,r in available if r and r.get('execution_status')=='completed']
        if available:
            tabs=st.tabs([m.title() for m,_ in available])
            for tab,(model,row) in zip(tabs,available):
                with tab:
                    char=row['characterization']
                    for field,label in DIMENSIONS:
                        st.markdown(f'**{label}**')
                        st.write(_field_display(field,char.get(field)))
                    _rating_form(reviews,call,model,f"explorer-{call['source']}-{call['identifier']}")
        else:st.info('Aún no hay una caracterización completada para esta convocatoria.')
        st.markdown('**Documentación de la fuente**')
        if call.get('url'):st.link_button('Página oficial y documentación disponible',call['url'])

    elif screen=='Experimentos y revisión':
        st.subheader('Experimentos y revisión')
        st.caption('Las vistas de comparación y búsqueda experimental siguen disponibles en la navegación secundaria.')
        st.markdown('- Comparación de clasificadores: revisión humana de AGENT-001.\n- Evaluación del buscador: comparación de perfiles de búsqueda.')
        if st.button('Abrir comparación de clasificadores'):
            st.session_state['agent001_screen']='Comparación de clasificadores';st.rerun()
        if st.button('Abrir evaluación del buscador'):
            st.session_state['agent001_screen']='Evaluación del buscador';st.rerun()
    elif screen=='Comparación de clasificadores':
        st.subheader('Comparación de Qwen y Ministral')
        pilot=_safe_json((Path(args.output)/'pilot.json').read_text(encoding='utf-8')) if (Path(args.output)/'pilot.json').is_file() else {}
        items=pilot.get('calls',[])
        if not items:st.info('Prepara el piloto desde la CLI: `python scripts/agent_001.py prepare`.');return
        ix=int(st.session_state.get('comparison_case',0))
        if ix>=len(items):ix=0;st.session_state['comparison_case']=0
        prev,navigation,next_=st.columns([1,8,1])
        prev.button('← Anterior',on_click=_move_comparison,args=(-1,len(items)))
        chosen=navigation.selectbox('Convocatoria del piloto',range(len(items)),index=ix,
            format_func=lambda i:f"{items[i]['title']} · {items[i]['identifier']}",key='comparison_case')
        next_.button('Siguiente →',on_click=_move_comparison,args=(1,len(items)))
        item=items[chosen];call=repo.get(item['source'],item['identifier'])
        if not call:st.warning('La convocatoria ya no está disponible en el corpus.');return
        st.markdown(f"### {call['title']}  \n`{call['identifier']}` · {call.get('programme') or 'Programa no indicado'}")
        st.markdown('**Descripción oficial**');st.write(call.get('description') or 'Sin descripción disponible.')
        qwen=by_call_model.get((call['source'],str(call['identifier']),'qwen'))
        ministral=by_call_model.get((call['source'],str(call['identifier']),'ministral'))
        summaries=st.columns(2)
        for column,model,row in zip(summaries,MODELS,[qwen,ministral]):
            with column:
                st.markdown(f'#### {model.title()}')
                if not row:st.info('Pendiente')
                elif row['execution_status']!='completed':st.error(f"Clasificación {row['execution_status']}: {row.get('error') or 'sin detalle'}")
                else:st.write(row['characterization'].get('summary') or 'Sin resumen.')
        table=[]
        for key,label in DIMENSIONS:
            def value(row):
                if not row:return 'Pendiente'
                if row['execution_status']!='completed':return f"Error · {row['execution_status']}"
                return _field_display(key,row['characterization'].get(key))
            table.append({'Dimensión':label,'Qwen':value(qwen),'Ministral':value(ministral)})
        st.dataframe(table,use_container_width=True,hide_index=True)
        a,b=st.columns(2)
        for column,model,row in ((a,'qwen',qwen),(b,'ministral',ministral)):
            if row and row['execution_status']=='completed':
                with column:_rating_form(reviews,call,model,f"compare-{call['source']}-{call['identifier']}")

    elif screen=='Evaluación del buscador':
        st.subheader('Evaluación del buscador')
        query=st.text_area('Describe qué tipo de financiación buscas',height=90,
            placeholder='Somos una PYME industrial interesada en eficiencia energética…',key='search_query')
        left,right=st.columns([1,4]);top_k=left.selectbox('Resultados por índice',[5,10,15],index=1)
        if right.button('Buscar convocatorias',type='primary',disabled=not query.strip()):
            try:
                profile_names=['baseline',*(f'enriched:{model}:agent-001-v1' for model in MODELS)]
                index=CallSearchIndex(args.corpus)
                existing={profile['profile'] for profile in index.profiles()}
                missing=[profile for profile in profile_names if profile not in existing]
                if missing:raise RuntimeError('Faltan índices para la comparación: ejecuta `classify` para ambos modelos y después `index`.')
                embedder=_default_embedder(args.corpus);service=CallSearchService(index,embedder)
                results={profile:service.search_calls(query,top_k=top_k,index_profile=profile) for profile in profile_names}
                st.session_state['search_results']={'query':query,'profiles':results}
            except Exception as exc:st.error(str(exc))
        data=st.session_state.get('search_results')
        if data:
            st.caption(f"Resultados para: {data['query']}")
            labels={'baseline':'Metadatos originales','enriched:qwen:agent-001-v1':'Enriquecido · Qwen',
                    'enriched:ministral:agent-001-v1':'Enriquecido · Ministral'}
            profiles=data['profiles'];keyed={}
            for profile,rows in profiles.items():
                for position,row in enumerate(rows,1):keyed.setdefault((row['source'],str(row['identifier'])),{})[profile]=(position,row)
            table=[]
            for (source,ident),per_profile in keyed.items():
                result=next(iter(per_profile.values()))[1]
                entry={'Convocatoria':result['title'],'Identificador':ident,'Resumen':(result.get('summary') or result.get('description') or '')[:220],
                    'Temáticas':_display(result.get('topics'))}
                for profile,label in labels.items():entry[label]=per_profile.get(profile,('—',{}))[0]
                table.append(entry)
            table.sort(key=lambda row:min((x for x in (row[labels[p]] for p in labels) if isinstance(x,int)),default=999))
            st.dataframe(table,use_container_width=True,hide_index=True)
            st.markdown('**Valoración humana de resultados**')
            for (source,ident),per_profile in keyed.items():
                result=next(iter(per_profile.values()))[1]
                with st.expander(f"{result['title']} · {ident}"):
                    for profile,label in labels.items():
                        position,row=per_profile.get(profile,(None,None))
                        if row:
                            st.markdown(f"**{label} · puesto {position} · {row['score']:.4f}**")
                            st.write(row.get('summary') or row.get('description') or 'Sin resumen disponible.')
                            if row.get('url'):st.link_button('Ficha oficial',row['url'],key=f'url-{profile}-{ident}')
                    current=reviews.get_search(data['query'],source,ident) or {}
                    rating=st.selectbox('Relevancia',['Pendiente','Relevante','No relevante','Dudosa'],
                        index=['Pendiente','Relevante','No relevante','Dudosa'].index(current.get('rating','Pendiente')),
                        key=f'search-rating-{source}-{ident}')
                    if st.button('Guardar relevancia',key=f'search-save-{source}-{ident}'):
                        reviews.rate_search(data['query'],source,ident,rating);st.success('Valoración guardada.')

    elif screen=='Evaluaciones documentales':
        _render_agent002(st,args)
    else:
        _render_agent003(st,args)


def _render_agent003(st,args):
    st.subheader('Evaluación de elegibilidad')
    store=Agent003Store(args.agent003_output);items=store.list_assessments()
    if not items:st.info('Aún no hay evaluaciones de elegibilidad. Ejecútalas mediante `scripts/agent_003.py`.');return
    labels={x['assessment_id']:f"{x.get('call',{}).get('title') or x.get('call',{}).get('identifier')} · {x.get('conclusion',{}).get('status','en curso')}" for x in items}
    previous=st.session_state.get('agent003_assessment');ids=[x['assessment_id'] for x in items]
    chosen=st.selectbox('Evaluación',ids,index=ids.index(previous) if previous in ids else 0,
        format_func=lambda value:labels[value],key='agent003_assessment')
    row=store.assessment(chosen);conclusion=row.get('conclusion') or {}
    st.markdown(f"### {row.get('call',{}).get('title') or row.get('call',{}).get('identifier')}")
    st.caption(f"Resultado: {conclusion.get('status','en curso')} · Perfil: {row.get('profile_fingerprint','')[:10]}")
    st.write(conclusion.get('qualification','Evaluación en curso.'))
    st.markdown('**Perfil evaluado**')
    profile=row.get('applicant_profile',{})
    for key,label in (('entity_type','Tipo de entidad'),('country','País'),('activities','Actividades'),
        ('project_description','Proyecto'),('consortium','Consorcio'),('additional_facts','Otros datos')):
        value=profile.get(key)
        if isinstance(value,dict):value=value.get('value','Desconocido') if value.get('known',True) else 'Desconocido'
        if isinstance(value,list):value=', '.join(str(x.get('value',x) if isinstance(x,dict) else x) for x in value) or 'No indicado'
        st.markdown(f"- **{label}:** {value if value not in (None,'') else 'Desconocido'}")
    records=row.get('requirements',[])
    table=[]
    for item in records:
        req=item.get('requirement',{});ver=item.get('verification') or {};out=item.get('outcome') or {}
        table.append({'Requisito':req.get('statement'),'Obligación':req.get('obligation'),
            'Verificación':ver.get('global_status','Pendiente'),'Cumplimiento':out.get('status','Pendiente')})
    if table:st.dataframe(table,use_container_width=True,hide_index=True)
    if records:
        labels={str(i):f"{x.get('requirement',{}).get('id')} · {x.get('requirement',{}).get('statement')}" for i,x in enumerate(records)}
        selection=st.selectbox('Consultar requisito',list(labels),format_func=lambda x:labels[x],key='agent003_requirement')
        item=records[int(selection)];req=item.get('requirement',{});ver=item.get('verification') or {};out=item.get('outcome') or {}
        for key,label in (('conditions','Condiciones'),('exceptions','Excepciones')):
            values=req.get(key,[])
            if values:st.markdown(f"**{label}:** {'; '.join(values)}")
        st.markdown('**Verificación documental**');st.write(ver.get('explanation') or ver.get('error',{}).get('message','Pendiente'))
        if ver.get('document_followup_question'):
            st.info('Ampliación documental sugerida: '+ver['document_followup_question'])
        st.markdown('**Evaluación del perfil**');st.write(out.get('justification','Pendiente'))
        if out.get('additional_information_needed'):
            st.markdown('**Información necesaria**')
            for question in out['additional_information_needed']:st.markdown(f'- {question}')
        try:evidences={x['evidence_id']:x for x in Agent002Store(args.agent002_output).evidences(row['evaluation_id'])}
        except (OSError,KeyError):evidences={}
        for eid in req.get('evidence_ids',[]):
            evidence=evidences.get(eid)
            if evidence:
                with st.expander(f"Evidencia {eid} · {evidence.get('locator',{}).get('label') or 'Documento'}"):
                    st.text(evidence.get('text',''))
                    if evidence.get('context_text'):st.caption(evidence['context_text'])


def _render_agent002(st,args):
    st.subheader('Evaluaciones documentales')
    store=EvaluationStore(args.agent002_output);items=store.list()
    if not items:st.info('Aún no hay evaluaciones. Ejecútalas desde la CLI con `scripts/agent_002.py evaluate`.');return
    labels={item['evaluation_id']:(f"{item.get('call',{}).get('title') or item.get('call',{}).get('identifier')} · "
        f"{item.get('status','desconocido')} · {item.get('objective','')}") for item in items}
    current=st.session_state.get('agent002_evaluation')
    ids=[item['evaluation_id'] for item in items]
    chosen=st.selectbox('Evaluación',ids,index=ids.index(current) if current in ids else 0,
        format_func=lambda value:labels[value],key='agent002_evaluation')
    manifest=store.manifest(chosen);result=store.result(chosen)
    call=manifest.get('call',{})
    st.markdown(f"### {call.get('title') or call.get('identifier')}")
    st.caption(f"{call.get('identifier')} · {call.get('source')} · {manifest.get('model')} · {manifest.get('status')}")
    st.markdown('**Objetivo**');st.write(manifest.get('objective',''))
    if not result:st.info('La evaluación aún no tiene resultado final; puede reanudarse desde la CLI.');return
    st.markdown('**Conclusión documental**');st.write(result.get('conclusion') or 'Sin conclusión registrada.')
    evidences={row.get('evidence_id'):row for row in store.evidences(chosen)}
    st.markdown('**Requisitos, condiciones y excepciones identificados**')
    findings=result.get('findings',[])
    if not findings:st.info('No se han registrado hallazgos.')
    for finding in findings:
        title=f"{finding.get('id')} · {finding.get('statement')}"
        with st.expander(title):
            st.caption(f"{finding.get('kind','hallazgo')} · {finding.get('obligation','unknown')} · {finding.get('verification_status','unverified')}")
            for key,label in (('conditions','Condiciones'),('exceptions','Excepciones')):
                values=finding.get(key,[])
                if values:st.markdown(f'**{label}:** '+'; '.join(values))
            citation_ids=[eid for eid in finding.get('evidence_ids',[]) if eid in evidences]
            if citation_ids:
                evidence_id=st.selectbox('Consultar evidencia',citation_ids,key=f"agent002-evidence-{chosen}-{finding.get('id')}")
                evidence=evidences[evidence_id]
                st.markdown(f"**{evidence_id} · {' / '.join(evidence.get('section_hierarchy') or []) or 'Sección no indicada'}**")
                page=evidence.get('page_start')
                if page:st.caption(f"Página {page}"+(f"–{evidence.get('page_end')}" if evidence.get('page_end') not in (None,page) else ''))
                st.text(evidence.get('text',''))
                if evidence.get('context_text'):st.caption(evidence['context_text'])
            else:st.info('El hallazgo no tiene evidencias registradas en esta evaluación.')
    for key,label in (('pending_questions','Cuestiones pendientes'),('contradictions','Contradicciones'),
                      ('coverage_limitations','Limitaciones de cobertura')):
        values=result.get(key,[])
        if values:
            st.markdown(f'**{label}**')
            for value in values:st.markdown(f'- {value}')
    with st.expander('Cronología de acciones'):
        actions=store.actions(chosen)
        rows=[{'Iteración':item.get('iteration'),'Acción':item.get('action'),
            'Estado':item.get('status'),'Detalle':_action_label(item)} for item in actions]
        if rows:st.dataframe(rows,use_container_width=True,hide_index=True)
        else:st.caption('No hay acciones registradas.')


def _action_label(item):
    args=item.get('arguments') or {};result=item.get('result') or {}
    if item.get('action')=='search_evidence':return args.get('query','')
    if item.get('action')=='expand_evidence':return args.get('evidence_id','')
    if item.get('action')=='update_memory':return f"{result.get('finding_count',0)} hallazgos en memoria"
    if item.get('action')=='read_evidence':return ', '.join(args.get('evidence_ids',[]))
    error=item.get('error')
    if isinstance(error,dict):return f"{error.get('type','Error')}: {error.get('message','')}"
    return error or ''

if __name__=='__main__':main()
