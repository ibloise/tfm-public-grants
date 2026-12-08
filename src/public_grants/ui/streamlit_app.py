"""Interfaz operativa única de Public Grants."""
from __future__ import annotations

from pathlib import Path
from datetime import date
import json, os

import streamlit as st

from public_grants.application import ApplicationService
from public_grants.llm.runtime import ModelRuntime
from public_grants.assistant.service import ConversationStore,run_turn


@st.cache_resource(show_spinner=False)
def _service():
    # La inicialización crea únicamente el esquema y los directorios vacíos.
    return ApplicationService.open(os.environ.get('PUBLIC_GRANTS_CONFIG_PATH','config/application.yaml'),
        os.environ.get('PUBLIC_GRANTS_MANIFEST_PATH','config/corpus.yaml'),initialize=True)


def _money(value,currency):
    if value is None:return 'No informado'
    return f'{value:,.2f} {currency or ""}'.strip()


def _preparation_text(status):
    prep=status.get('preparation') or {}
    return (f"Adquisición: {prep.get('acquisition','?')} · Documentación: {prep.get('document_coverage','?')} · "
        f"Procesamiento: {prep.get('processing','?')} · Fragmentos: {prep.get('chunks',0)} "
        f"(léxicos {prep.get('lexical_chunks',0)}, vectoriales {prep.get('vector_chunks',0)}) · "
        f"Descubrimiento: {prep.get('discovery','?')} · Investigación: {prep.get('documentary_investigation','?')}")


def _catalog_page(app):
    st.header('Convocatorias')
    filters=app.catalog_filters();sources=['Todas',*filters['sources']];programs=['Todos',*filters['programs']]
    with st.form('grant-search'):
        text=st.text_input('Búsqueda textual o híbrida')
        a,b,c=st.columns(3);source=a.selectbox('Fuente',sources);program=b.selectbox('Programa',programs)
        temporal=c.selectbox('Vigencia',['open, upcoming y unknown','Cualquier estado','open','upcoming','closed','unknown'])
        identifier=st.text_input('Identificador oficial (acceso directo, también histórico)')
        d,e,f=st.columns(3);opening_from=d.date_input('Apertura desde',value=None);opening_to=e.date_input('Apertura hasta',value=None)
        closing_from=d.date_input('Cierre desde',value=None);closing_to=e.date_input('Cierre hasta',value=None)
        include_history=st.checkbox('Incluir convocatorias históricas')
        page_size=f.selectbox('Resultados por página',[20,50,100],index=1)
        page=st.number_input('Página',min_value=1,value=1,step=1)
        query=st.form_submit_button('Buscar / listar')
    grants=[]
    if query:
        mapped={}
        states={'open, upcoming y unknown':{'open','upcoming','unknown'},'Cualquier estado':None,
            'open':{'open'},'upcoming':{'upcoming'},'closed':{'closed'},'unknown':{'unknown'}}[temporal]
        if states and not (temporal=='open, upcoming y unknown' and (identifier.strip() or include_history)):
            mapped['temporal_states']=states
        if include_history or temporal=='Cualquier estado':mapped['include_historical']=True
        for key,value in (('opening_from',opening_from),('opening_to',opening_to),('closing_from',closing_from),('closing_to',closing_to)):
            if value:mapped[key]=value.isoformat()
        try:
            if text.strip():grants=app.catalog(source=None if source=='Todas' else source,identifier=identifier or None,
                program=None if program=='Todos' else program,
                query=text,filters=mapped,limit=page_size,offset=(page-1)*page_size)
            else:
                grants=app.catalog(source=None if source=='Todas' else source,identifier=identifier or None,
                    program=None if program=='Todos' else program,
                    filters={**mapped,'include_historical':include_history or temporal=='Cualquier estado' or bool(identifier.strip())},
                    limit=page_size,offset=(page-1)*page_size)
        except Exception as exc:st.error(f'No se pudo consultar el catálogo: {exc}')
    st.caption('El catálogo enumera todas las convocatorias operativas. La búsqueda utiliza el recuperador híbrido común.')
    for grant in grants:
        with st.expander(f"{grant.get('title') or 'Sin título'} · {grant['source_id']}/{grant['official_id']}"):
            st.write(f"Programa: {grant.get('program') or '—'} · Organismo: {grant.get('awarding_body') or '—'}")
            st.write(f"Apertura: {grant.get('opening_at') or '—'} · Cierre: {grant.get('closing_at') or '—'} · Presupuesto: {_money(grant.get('budget_amount'),grant.get('currency'))}")
            characterization=grant.get('characterization')
            st.write(f"Vigencia: {grant.get('preparation',{}).get('temporal_state','unknown')} · Preparación: {_preparation_text(grant)}")
            if characterization:st.caption(characterization['result'].get('summary') or 'Caracterizada, sin resumen.')
            else:st.caption('Sin caracterización LLM compatible; disponible por metadatos oficiales.')
            if grant.get('description'):st.write(grant['description'])
            x,y=st.columns(2)
            if x.button('Abrir ficha',key=f"grant:{grant['source_id']}:{grant['official_id']}"):
                st.session_state['grant_open']=(grant['source_id'],grant['official_id'])
            if y.button('Usar en el asistente',key=f"select-grant:{grant['id']}"):
                cid=st.session_state.get('conversation_id')
                if not cid:st.error('Crea o selecciona una conversación en la sección Asistente.')
                else:
                    store=ConversationStore(app.sessions);state=store.load(cid)
                    selection={'source':grant['source_id'],'call_id':grant['official_id'],'title':grant.get('title')}
                    if selection not in state['selected_calls']:state['selected_calls'].append(selection)
                    store.save(cid,state);st.success('Convocatoria seleccionada para la conversación.')
    opened=st.session_state.get('grant_open')
    if opened:
        st.divider();_grant_detail(app,*opened)


def _grant_detail(app,source,identifier):
    try:detail=app.grant_detail(source,identifier)
    except Exception as exc:st.error(str(exc));return
    st.subheader(f"Ficha: {detail.get('title') or identifier}")
    st.json({k:detail.get(k) for k in ('source_id','official_id','program','awarding_body','opening_at','closing_at',
        'indefinite_deadline','deadline_original','official_status','budget_amount','currency','official_url','source_metadata')})
    characterization=detail.get('characterization')
    if characterization:st.markdown('**Caracterización vigente**');st.json(characterization['result'])
    else:st.info('Sin caracterización compatible; la convocatoria permanece disponible por sus metadatos oficiales.')
    st.markdown('**Preparación**');st.write(_preparation_text(detail))
    if detail.get('preparation',{}).get('limitations'):
        st.warning('Limitaciones: '+'; '.join(detail['preparation']['limitations']))
    st.markdown('**Capturas y documentos**')
    for capture in detail['captures']:
        st.markdown(f"Captura v{capture['version']} · {capture['captured_at']} · {capture['technical_status']} · cobertura documental {capture['document_coverage']} / normativa {capture['regulatory_coverage']}")
        for doc in capture['documents']:
            with st.expander(f"{doc.get('label') or doc.get('role') or 'Documento'} · {doc.get('sha256') or 'pendiente'}"):
                st.write({'referencia':doc['reference_id'],'url':doc['url'],'metadata':doc['metadata'],'representations':[
                    {k:r.get(k) for k in ('id','kind','processor','version','sha256','chunks')} for r in doc['representations']]})
                if doc.get('original_path'):
                    try:
                        payload=app.open_original(doc['original_path'])
                        st.download_button('Descargar original local',payload,file_name=Path(doc['original_path']).name,
                            key=f"original:{doc['reference_id']}")
                    except (OSError,ValueError) as exc:st.error(f'Original no disponible: {exc}')
                for rep in doc['representations']:
                    if rep['kind'] in {'markdown','normalized_json'}:
                        with st.expander(f"Ver representación {rep['kind']}"):
                            try:st.code((app.storage.root/rep['path']).read_text(encoding='utf-8'),language='markdown')
                            except OSError:st.error('Representación derivada no disponible en disco.')
                    for chunk in rep['chunks']:
                        st.caption(f"Chunk {chunk['position']} · páginas {chunk['page_start']}–{chunk['page_end']} · {chunk['section_hierarchy']}")
                        st.text(chunk['text'])
    with st.form(f'docsearch:{detail["id"]}'):
        query=st.text_input('Buscar en los documentos de esta convocatoria')
        limit=st.slider('Fragmentos',1,20,5);submitted=st.form_submit_button('Buscar fragmentos')
    if submitted and query.strip():
        try:
            rows=app.search_chunks(query,grant_id=detail['id'],limit=limit)
            if not rows:st.info('No se recuperaron fragmentos; consulta arriba la cobertura documental e indexación.')
            for row in rows:
                chunk=app.knowledge.get_chunk(row['chunk_id'],grant_id=detail['id'])
                st.markdown(f"**Posición {row.get('position')} · score {row.get('score')}**")
                st.write(chunk['text']);st.caption(f"{chunk['provenance']} · {chunk['locator']} · páginas {chunk['page_start']}–{chunk['page_end']}")
        except Exception as exc:st.error(f'Error en recuperación documental: {exc}')
    if detail['investigations']:
        st.markdown('**Investigaciones existentes**')
        for item in detail['investigations']:
            st.write({'id':item['id'],'status':item['status'],'objective':item['objective'],'scope':item['scope'],
                'fingerprint':item['document_fingerprint']})


def _assistant_page(app):
    st.header('Asistente')
    conversations=app.list_conversations();choices=['Nueva conversación',*[x['id'] for x in conversations]]
    current=st.session_state.get('conversation_id')
    selected=st.selectbox('Conversación',choices,index=(choices.index(current) if current in choices else 0))
    if selected=='Nueva conversación':
        if st.button('Crear conversación'):
            state=ConversationStore(app.sessions).create();st.session_state['conversation_id']=state['conversation_id'];st.rerun()
        return
    cid=selected;st.session_state['conversation_id']=cid
    data=app.conversation_data(cid);state=data['state']
    for msg in state.get('messages',[]):
        with st.chat_message('assistant' if msg['role']=='assistant' else 'user'):
            st.markdown(msg.get('content',''))
            if msg.get('references'):st.caption('Referencias: '+', '.join(str(x.get('conversation_ref',x)) for x in msg['references']))
    st.subheader('Perfil del solicitante')
    profile=state.get('profile') or {'version':0,'facts':{}}
    st.caption(f"Versión {profile.get('version',0)}")
    st.dataframe([{'hecho':k,'valor':v.get('value'),'certeza':v.get('certainty','unknown')} for k,v in profile.get('facts',{}).items()],
        use_container_width=True,hide_index=True)
    with st.expander('Actualizar perfil explícitamente'):
        with st.form('profile-edit'):
            field=st.text_input('Hecho');value=st.text_input('Valor');certainty=st.selectbox('Certeza',['explicit','inferred','unknown','hypothetical'])
            save=st.form_submit_button('Guardar nueva versión')
        if save and field.strip():
            store=ConversationStore(app.sessions);fresh=store.load(cid);old=fresh.get('profile',{'version':0,'facts':{}})
            fresh.setdefault('profile_history',[]).append({'version':old.get('version',0),'facts':old.get('facts',{})})
            facts=dict(old.get('facts',{}));facts[field]={'value':value,'certainty':certainty}
            fresh['profile']={'version':old.get('version',0)+1,'facts':facts};store.save(cid,fresh);st.rerun()
    st.subheader('Progreso')
    if data['turns']:
        turn=data['turns'][-1];st.write(f"Último intento: {turn.status} · #{turn.sequence} · intento {turn.attempt} · límites {turn.inference_limits if 'inference_limits' in turn.__dict__ else next((x.get('inference_limits') for x in state['turns'] if x.get('turn_id')==turn.id),{})}")
        timeline=[{'operación':x.name,'estado':x.status,'latencia_ms':x.latency_ms,'error':x.error} for x in data['actions'] if x.turn_id==turn.id]
        st.dataframe(timeline,use_container_width=True,hide_index=True)
    if state.get('recommended_calls'):
        st.subheader('Recomendaciones formuladas')
        st.dataframe([{'fuente':x.get('source'),'identificador':x.get('call_id'),'título':x.get('title'),
            'referencia':x.get('call_ref')} for x in state['recommended_calls'] if x.get('recommendation_source')=='orchestrator'],
            use_container_width=True,hide_index=True)
    events=[x for x in data.get('events',[]) if x.turn_id==(data['turns'][-1].id if data['turns'] else None)]
    if events:
        st.caption('Etapas: '+ ' → '.join(f"{x.name.removeprefix('event:')} ({x.status})" for x in events))
    for turn in reversed(state.get('turns',[])):
        if turn.get('status') in {'failed','interrupted','partial','running'}:
            if st.button(f"Reintentar intento {turn.get('attempt',1)} · {turn.get('status')}",key=f"retry:{turn['turn_id']}"):
                _run_assistant_turn(app,cid,None,retry_turn_id=turn['turn_id'])
    for ref_kind in ('calls','evidence'):
        registry=state.get('reference_registry',{}).get(ref_kind,{})
        for label in registry:
            with st.expander(f"Referencia {label}"):
                try:
                    detail=app.reference_detail(cid,label)
                    if detail.get('kind')=='call':
                        for artifact in detail.get('results',[]):
                            st.write({'Título':artifact.get('official',{}).get('title'),'Identificador':artifact.get('official',{}).get('official_id'),
                                'Programa':artifact.get('official',{}).get('program'),'Organismo':artifact.get('official',{}).get('awarding_body'),
                                'Preparación':artifact.get('preparation')})
                    for item in detail.get('details',[]):
                        ev=item.get('evidence') if isinstance(item,dict) else None
                        if ev:
                            st.write(ev.get('text'));st.caption(f"{ev.get('document_label') or 'Documento'} · {ev.get('locator')} · páginas {ev.get('page_start')}–{ev.get('page_end')} · {ev.get('section_hierarchy')} · captura v{ev.get('capture_version')}")
                            if ev.get('original_path'):
                                st.download_button('Original local',app.open_original(ev['original_path']),
                                    file_name=Path(ev['original_path']).name,key=f"evfile:{label}:{ev['evidence_id']}")
                except Exception as exc:st.error(f'No se pudo resolver {label}: {exc}')
    for result in data['results']:
        with st.expander(f"{result.kind}: {result.summary}"):
            artifact=result.artifact or {}
            if result.kind=='search':
                st.dataframe([{'posición':x.get('position'),'fuente':x.get('source'),'identificador':x.get('identifier'),
                    'título':x.get('title'),'score':x.get('score')} for x in artifact.get('candidates',[])],use_container_width=True,hide_index=True)
            else:st.json(artifact)
    prompt=st.chat_input('Pregunta sobre convocatorias, requisitos o elegibilidad')
    if prompt:_run_assistant_turn(app,cid,prompt)
    if st.button('Exportar revisión ZIP',key=f'export:{cid}'):
        try:
            payload=app.export_conversation(cid);st.download_button('Descargar paquete ZIP',payload,
                file_name=f'conversation-{cid}.zip',mime='application/zip')
        except Exception as exc:st.error(f'No se pudo exportar la conversación: {exc}')


def _run_assistant_turn(app,cid,message,*,retry_turn_id=None):
    progress=st.status('Ejecutando turno…',expanded=True)
    def event(value):
        progress.write(f"{value.get('event')} · {value.get('status')} · {value.get('details',{})}")
    try:
        runtime=ModelRuntime(app.config,app.sessions)
        result=run_turn(knowledge=app.knowledge,conversation_id=cid,message=message,model_service=runtime,
            retry_turn_id=retry_turn_id,on_event=event)
        progress.update(label=f"Turno {result['status']}",state='complete' if result['status']=='completed' else 'error')
        st.rerun()
    except Exception as exc:
        progress.update(label=f'Error: {exc}',state='error');st.exception(exc)


def _corpus_page(app):
    st.header('Gestión del corpus')
    overview=app.corpus_overview();a,b,c,d=st.columns(4)
    a.metric('Convocatorias',overview['grant_count']);b.metric('Recuperables',overview['recoverable'])
    c.metric('Pendientes de preparación',overview['pending']);d.metric('Objetos originales',overview['counts']['objects'])
    st.caption(f"SQLite: {overview['database']} · Almacén: {overview['storage']} · Embeddings: {app.config.embedding.model} ({app.config.embedding.revision})")
    st.json({'fragmentos':overview['counts']['chunks'],'representaciones':overview['counts']['representations'],
        'caracterizaciones':overview['counts']['characterizations'],'referencias':overview['counts']['references'],
        'investigaciones':overview['counts']['investigations'],'errores registrados':len(overview['errors'])})
    st.json({key:overview['coverage'].get(key,0) for key in ('processable_documents','processed_documents','pending_documents',
        'failed_conversions','unsupported_documents','excluded_web_pages','excluded_policy_references')})
    st.dataframe([{'fuente':source,**values} for source,values in overview['by_source'].items()],use_container_width=True,hide_index=True)
    st.json(overview['coverage'])
    st.subheader('Preparación por convocatoria')
    st.dataframe([{'fuente':x.get('source_id'),'identificador':x.get('official_id'),'adquisición':x.get('acquisition'),
        'documentos':x.get('document_coverage'),'investigación':x.get('documentary_investigation'),
        'descubrimiento':x.get('discovery'),'limitaciones':'; '.join(x.get('limitations',[]))} for x in overview['statuses']],
        use_container_width=True,hide_index=True)
    st.subheader('Manifiesto de adquisición (solo alcance del pipeline)')
    st.code(json.dumps(app.manifest_preview(),ensure_ascii=False,indent=2),language='json')
    st.write(f"Convocatorias seleccionadas: {sum(len(x['identifiers']) for x in app.manifest_preview().values() if x['enabled'])}")
    with st.expander('Adquirir manifiesto: consulta y descarga fuentes externas tras confirmación'):
        dry=app.pipeline.acquire(dry_run=True)
        st.write(dry)
        confirm=st.checkbox('Confirmo adquirir los identificadores explícitos del manifiesto')
        if st.button('Adquirir ahora',disabled=not confirm):
            with st.spinner('Adquiriendo convocatorias seleccionadas…'):
                try:
                    status=st.status('Adquisición en curso…',expanded=True)
                    result=app.acquire(progress=lambda event:_show_pipeline_progress(status,event))
                    final_state='complete' if result.get('status')=='complete' else 'error'
                    status.update(label=f"Adquisición {result.get('status','finalizada')}",state=final_state);st.json(result)
                except KeyboardInterrupt:
                    status.update(label='Adquisición interrumpida',state='error');st.warning('Adquisición interrumpida. El estado registrado se puede consultar con check.')
                except Exception as exc:st.error(str(exc))
            st.rerun()
    with st.expander('Sincronizar etapas locales; no consulta APIs'):
        stages=st.multiselect('Etapas',['process','chunk','lexical','embed','classify','grant-index'],
            default=['process','chunk','lexical','embed','classify','grant-index'])
        source=st.selectbox('Limitar fuente',['Todas',*app.catalog_filters()['sources']],key='sync-source')
        identifier=st.text_input('Limitar identificador (opcional)',key='sync-identifier')
        dry=app.pipeline.sync(source=None if source=='Todas' else source,identifier=identifier or None,dry_run=True,stages=stages);st.write(dry)
        confirm=st.checkbox('Confirmo ejecutar las etapas locales seleccionadas')
        if st.button('Sincronizar corpus local',disabled=not confirm):
            try:
                status=st.status('Sincronización local en curso…',expanded=True)
                result=app.sync(source=None if source=='Todas' else source,identifier=identifier or None,stages=stages,
                    progress=lambda event:_show_pipeline_progress(status,event))
                final_state=result.get('status_summary',{}).get('final_status','complete')
                status.update(label=f'Sincronización {final_state}',state='complete' if final_state=='complete' else 'error');st.json(result)
            except KeyboardInterrupt:
                status.update(label='Sincronización interrumpida',state='error');st.warning('Sincronización interrumpida. El último progreso conocido quedó registrado.')
            except Exception as exc:st.error(f'La sincronización terminó con error: {exc}')
            st.rerun()
    if st.button('Comprobar integridad y cobertura'):
        try:st.json(app.check())
        except Exception as exc:st.error(str(exc))
    if overview['errors']:
        st.subheader('Errores y tareas pendientes');st.dataframe(overview['errors'],use_container_width=True,hide_index=True)


def _show_pipeline_progress(status,event):
    """Presenta el contrato común de eventos del pipeline en Streamlit."""
    label=f"{event.get('stage','')} · {event.get('status','')}"
    focus=event.get('identifier') or event.get('object_id') or event.get('indexed_document_id')
    if focus:label+=f" · {focus}"
    counts=' · '.join(f"{key}: {event[key]}" for key in ('processed','total','reused','pending','failed') if key in event)
    status.write(f"{label}{' · '+counts if counts else ''}")
    total=event.get('total');processed=event.get('processed')
    if isinstance(total,int) and total>0 and isinstance(processed,int):
        status.progress(min(1.0,processed/total),text=f"{processed}/{total}")


def _activity_page(app):
    st.header('Actividad y evaluación')
    conversations=app.list_conversations()
    options={x['id']:x for x in conversations}
    if not options:st.info('Todavía no hay conversaciones.');return
    cid=st.selectbox('Conversación para revisar',list(options))
    data=app.conversation_data(cid)
    st.json(data['conversation_metrics'])
    st.subheader('Turnos')
    st.dataframe([{'turno':x.id,'secuencia':x.sequence,'intento':x.attempt,'reintenta':x.retry_of_turn_id,
        'estado':x.status,'inicio':x.started_at,'fin':x.finished_at} for x in data['turns']],use_container_width=True,hide_index=True)
    st.dataframe(data['turn_metrics'],use_container_width=True,hide_index=True)
    st.subheader('Acciones')
    st.dataframe([{'turno':x.turn_id,'acción':x.name,'estado':x.status,'argumentos':x.input,
        'resultado':x.output,'error':x.error,'latencia_ms':x.latency_ms} for x in data['actions']],use_container_width=True,hide_index=True)
    st.subheader('Inferencias')
    st.dataframe([{'turno':x.turn_id,'modelo_solicitado':x.requested_model,'modelo_efectivo':x.effective_model,
        'estado':x.status,'tokens_entrada':x.tokens_input,'tokens_salida':x.tokens_output,'latencia_ms':x.latency_ms,
        'error':x.error,'intentos':x.attempts} for x in data['inferences']],use_container_width=True,hide_index=True)
    st.subheader('Métricas por investigación')
    st.dataframe(data['investigation_metrics'],use_container_width=True,hide_index=True)
    for result in data['results']:
        st.write(f"{result.kind} · {result.summary} · perfil v{result.profile_version}")


def _settings_page(app):
    st.header('Configuración operativa')
    st.write({'configuración':'config/application.yaml','manifiesto':'config/corpus.yaml',
        'base de datos':str(Path(app.config.database).resolve()),'almacén':str(Path(app.config.storage).resolve()),
        'modelo embeddings':{'model':app.config.embedding.model,'revision':app.config.embedding.revision,'device':app.config.embedding.device}})
    with st.form('model-settings'):
        models={name:st.text_input(name,value=getattr(app.config.models,name)) for name in
            ('classification','orchestration','investigation','verification','compliance')}
        st.json(app.config.inference.model_dump())
        save=st.form_submit_button('Guardar modelos en application.yaml')
    if save:
        try:app.update_models(models);st.success('Configuración operativa actualizada; la selección queda registrada al inicializar cada rol.')
        except Exception as exc:st.error(str(exc))


def main():
    st.set_page_config(page_title='Public Grants',page_icon='📑',layout='wide')
    st.title('Public Grants')
    try:app=_service()
    except Exception as exc:
        st.error(f'No se pudo abrir la aplicación operativa: {exc}');st.stop()
    page=st.sidebar.radio('Sección',['Asistente','Convocatorias','Gestión del corpus','Actividad y evaluación','Configuración'])
    if page=='Asistente':_assistant_page(app)
    elif page=='Convocatorias':_catalog_page(app)
    elif page=='Gestión del corpus':_corpus_page(app)
    elif page=='Actividad y evaluación':_activity_page(app)
    else:_settings_page(app)


if __name__=='__main__':main()
