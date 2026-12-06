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

def main():
    import streamlit as st
    args=_args();st.set_page_config(page_title='Convocatorias · AGENT-001',layout='wide')
    try:
        repo=CallRepository(args.corpus);calls=repo.calls()
    except (OSError,ValueError) as exc:
        st.error(f'No se puede leer el corpus configurado: {exc}');return
    classifications=CallClassificationStore(args.corpus);by_call_model=_classification_rows(classifications,Path(args.output)/'pilot.json')
    reviews=HumanReviewStore(args.output)
    st.title('Convocatorias de financiación')
    st.caption('Exploración y evaluación del piloto de caracterización. La información inferida orienta la búsqueda; no determina elegibilidad.')
    screen=st.sidebar.radio('Sección',['Explorador de convocatorias','Comparación de clasificadores',
        'Evaluación del buscador','Evaluaciones documentales','Elegibilidad'],key='agent001_screen')

    if screen=='Explorador de convocatorias':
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
