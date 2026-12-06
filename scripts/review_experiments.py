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

DIMENSIONS=[('summary','Resumen'),('topics','Temáticas'),('sectors','Sectores'),('activities','Actividades financiadas'),
    ('target_entities','Destinatarios potenciales'),('geographic_scope','Ámbito geográfico'),
    ('participation_mode','Modalidad de participación'),('funding_type','Tipo de financiación')]
MODELS=('qwen','ministral')

def _args():
    parser=argparse.ArgumentParser(add_help=False)
    parser.add_argument('--corpus',default=os.getenv('PUBLIC_GRANTS_CORPUS',str(ROOT/'corpus_exp001')))
    parser.add_argument('--output',default=os.getenv('AGENT001_OUTPUT',str(ROOT/'reports'/'agent-001')))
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

def _classification_rows(store):
    grouped={}
    for row in store.rows():
        key=(row['source'],str(row['source_id']),row['model'])
        if key in grouped:continue
        row['characterization']=_safe_json(row.get('characterization_json'))
        grouped[key]=row
    return grouped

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
    classifications=CallClassificationStore(args.corpus);by_call_model=_classification_rows(classifications)
    reviews=HumanReviewStore(args.output)
    st.title('Convocatorias de financiación')
    st.caption('Exploración y evaluación del piloto de caracterización. La información inferida orienta la búsqueda; no determina elegibilidad.')
    screen=st.sidebar.radio('Sección',['Explorador de convocatorias','Comparación de clasificadores','Evaluación del buscador'],key='agent001_screen')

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

    else:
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

if __name__=='__main__':main()
