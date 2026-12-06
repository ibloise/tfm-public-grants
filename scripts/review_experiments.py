"""Visor local y de solo lectura del corpus y de los experimentos."""
from __future__ import annotations
import argparse, json, os, sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from public_grants.review.repositories import ReviewRepository
from public_grants.review.experimental_artifacts import ExperimentalArtifacts
from public_grants.review.document_access import DocumentAccess
from public_grants.review.adjudication import AdjudicationStore

def parse_args():
    p=argparse.ArgumentParser(add_help=False)
    p.add_argument('--corpus',default=os.getenv('PUBLIC_GRANTS_CORPUS',str(ROOT/'corpus')))
    p.add_argument('--experiments',default=os.getenv('PUBLIC_GRANTS_REPORTS',str(ROOT/'reports')))
    p.add_argument('--adjudications',default=os.getenv('PUBLIC_GRANTS_ADJUDICATIONS',str(ROOT/'reports/exp-005-lite/adjudications-human.jsonl')))
    p.add_argument('--rag-index',default=os.getenv('PUBLIC_GRANTS_RAG_INDEX'))
    args,_=p.parse_known_args(); return args

def _go_results():
    import streamlit as st
    st.session_state['section']='Resultados experimentales'

def _move_case(delta,count):
    import streamlit as st
    st.session_state['exp_case']=(int(st.session_state.get('exp_case',0))+delta)%count

def main():
    import streamlit as st
    args=parse_args()
    st.set_page_config(page_title='Revisión experimental',layout='wide')
    repo=ReviewRepository(args.corpus,args.rag_index)
    artifacts=ExperimentalArtifacts(args.experiments)
    documents=DocumentAccess([args.corpus,args.experiments])
    adjudications=AdjudicationStore(args.adjudications)
    st.title('Explorador documental y experimental')
    st.caption(f'Corpus: `{args.corpus}` · Artefactos: `{args.experiments}` · SQLite en solo lectura')
    if st.sidebar.button('Actualizar datos'): st.cache_data.clear()
    section=st.sidebar.radio('Sección',['Resumen del sistema','Convocatorias','Documentos','Chunks e indexación','Resultados experimentales','Adjudicación manual'],key='section')
    @st.cache_data(ttl=60)
    def cached_stats(corpus,rag): return ReviewRepository(corpus,rag).stats()
    @st.cache_data(ttl=60)
    def cached_calls(corpus): return ReviewRepository(corpus).calls(limit=5000)
    @st.cache_data(ttl=30)
    def cached_candidates(root): return ExperimentalArtifacts(root).candidates()
    stats=cached_stats(args.corpus,args.rag_index)
    calls=cached_calls(args.corpus) if stats.get('corpus') else []
    exp_candidates, exp_cases=cached_candidates(args.experiments)
    call_keys={(str((c.get('case') or {}).get('call_context',{}).get('source','')),str((c.get('case') or {}).get('call_id',''))) for c in exp_candidates}
    selected=st.session_state.get('call_key')
    def select_call(options):
        labels=[f"{r['source']} · {r['source_id']} · {r.get('title') or 'sin título'}" for r in options]
        if not labels: st.info('No hay convocatorias en la fuente disponible.'); return None
        idx=next((i for i,r in enumerate(options) if (r['source'],str(r['source_id']))==selected),0)
        chosen=st.selectbox('Convocatoria',range(len(options)),format_func=lambda i:labels[i],index=idx)
        row=options[chosen]; st.session_state['call_key']=(row['source'],str(row['source_id'])); return row
    if section=='Resumen del sistema':
        if stats['corpus'] is None: st.warning('Base de corpus no disponible; no se creará al abrir el visor.')
        else:
            a,b=st.columns(2); a.metric('Convocatorias',stats['corpus']['calls']); b.metric('Documentos',stats['corpus']['documents'])
            obs=stats.get('statuses',{}); st.write('Estados de descarga',obs)
        if stats['rag']:
            a,b,c,d=st.columns(4); a.metric('IndexedDocuments',stats['rag']['indexed_documents']); b.metric('Chunks',stats['rag']['chunks']); c.metric('ChunkOccurrences',stats['rag']['chunk_occurrences']); d.metric('Entradas léxicas',stats['rag']['lexical_entries'])
            embeds=stats.get('embeddings')
            st.write('Cobertura léxica',f"{stats['rag']['lexical_entries']}/{stats['rag']['chunks']}" if stats['rag']['chunks'] else 'desconocida')
            st.write('Perfiles y cobertura de embeddings',embeds if embeds is not None else 'desconocida: almacén no disponible')
        else: st.info('Índice RAG no disponible.')
        st.subheader('Experimentos disponibles')
        st.json(artifacts.available())
        human_count=len(adjudications.load())
        extraction_manifest=artifacts._json(artifacts._path(5,'manifest-derived-v2.json')) or artifacts._json(artifacts._path(5,'manifest.json')) or {}
        planned=sum(int(x.get('planned',0)) for x in extraction_manifest.get('planned_evaluations_by_pair',[]))
        a,b,c,d=st.columns(4); a.metric('Casos EXP-005',len(exp_cases)); b.metric('Candidatos únicos',len(exp_candidates)); c.metric('Evaluaciones planificadas',planned); d.metric('Adjudicados',f'{human_count}/{len(exp_candidates)}')
        summaries=artifacts.summary()
        for number,summary in summaries.items():
            if summary.get('metrics'):
                with st.expander(f"Métricas EXP-{number:03d}"):
                    st.dataframe(summary['metrics'],use_container_width=True,hide_index=True)
    elif section=='Convocatorias':
        src=st.selectbox('Fuente',['Todas']+sorted({r['source'] for r in calls}))
        query=st.text_input('Buscar identificador o título')
        rows=[r for r in calls if (src=='Todas' or r['source']==src) and (not query or query.lower() in r['source_id'].lower() or query.lower() in str(r.get('title') or '').lower())]
        row=select_call(rows)
        if row:
            record=repo.call(row['source'],row['source_id']) or {}
            raw=record.get('raw',{}); st.subheader(str(row['source_id']))
            st.write(row.get('title') or raw.get('summary') or 'Título no localizado en la captura')
            st.json(raw)
            linked=repo.documents_for_call(row['source'],row['source_id']); st.subheader(f'Documentos asociados ({len(linked)})')
            st.dataframe(linked,use_container_width=True,hide_index=True)
            case_rows=[c for c in exp_candidates if str((c.get('case') or {}).get('call_id'))==str(row['source_id'])]
            st.write(f'Pares convocatoria-campo EXP-005: {len(case_rows)}')
            if case_rows and st.button('Abrir resultados experimentales',on_click=_go_results): pass
    elif section=='Documentos':
        row=select_call(calls)
        if row:
            linked=repo.documents_for_call(row['source'],row['source_id'])
            if linked:
                ix=st.selectbox('Documento',range(len(linked)),format_func=lambda i:f"{linked[i]['document_id']} · {linked[i]['reference']} · {linked[i]['document_status']}")
                doc=linked[ix]; st.json(doc)
                original=documents.resolve(doc.get('path') or '')
                if original:
                    import mimetypes
                    mime=mimetypes.guess_type(original.name)[0] or 'application/octet-stream'
                    st.download_button('Descargar original local',original.read_bytes(),file_name=original.name,mime=mime)
                idx_docs=repo.indexed_documents_for_call(row['source'],row['source_id'])
                matches=[d for d in idx_docs if d.get('source_content_sha256')==doc.get('sha256') or d.get('path')==doc.get('path')]
                for d in matches:
                    path=documents.resolve(d['path']); st.caption(f"Representación {d['representation_type']} · {d['representation_sha256']}")
                    st.write(f"Procesamiento: {d.get('processing_status') or 'no indexado'} · chunks: {d.get('chunk_count')}")
                    if d.get('processing_error'): st.error(d['processing_error'])
                    if path:
                        if path.suffix.lower()=='.pdf': st.download_button('Descargar original / PDF',path.read_bytes(),file_name=path.name,mime='application/pdf')
                        elif st.button(f"Leer {path.name}",key=d['document_id']): st.text_area('Representación',documents.read_text(path),height=450)
            else: st.info('No hay documentos asociados.')
    elif section=='Chunks e indexación':
        row=select_call(calls); term=st.text_input('Texto o identificador (búsqueda explícita)')
        if row and st.button('Buscar chunks'):
            chunks=repo.chunks(source=row['source'],source_id=row['source_id'],search=term or None,limit=250)
            st.write(f'{len(chunks)} chunks')
            for c in chunks:
                with st.expander(f"{c['chunk_id'][:14]} · {c['block_type']} · páginas {c['page_start']}–{c['page_end']}"):
                    st.write(c['context_text']); st.text(c['text']); st.json({'sections':c['section_hierarchy_json'],'locator':c['locator_json'],'document':c['document_path'],'representation':c['document_representation'],'token_estimate':c['token_estimate']})
                    st.dataframe(repo.occurrences(c['chunk_id']),use_container_width=True,hide_index=True)
    elif section in ('Resultados experimentales','Adjudicación manual'):
        if not exp_candidates: st.warning('No se encontró el manifiesto EXP-005 de candidatos.'); return
        saved=adjudications.load()
        candidates=exp_candidates
        if section=='Adjudicación manual':
            include_reviewed=st.checkbox('Incluir adjudicaciones previas')
            if not include_reviewed: candidates=[c for c in candidates if c['candidate_id'] not in saved]
        filters=st.columns(2); search=filters[0].text_input('Convocatoria o campo'); expfilter=filters[1].selectbox('Contrato',['Todos','EXP-005'])
        if search: candidates=[c for c in candidates if search.lower() in str(c.get('case',{})).lower()]
        st.caption(f'{len(candidates)} resultados')
        if not candidates: return
        if int(st.session_state.get('exp_case',0))>=len(candidates): st.session_state['exp_case']=0
        labels=[f"{c['case'].get('call_id')} · {c['case'].get('field_id')} · {c['candidate_id'][:10]}" for c in candidates]
        left,center,right=st.columns([1,8,1])
        left.button('← Anterior',on_click=_move_case,args=(-1,len(candidates)))
        ix=center.selectbox('Caso convocatoria-campo',range(len(candidates)),format_func=lambda i:labels[i],key='exp_case')
        right.button('Siguiente →',on_click=_move_case,args=(1,len(candidates)))
        c=candidates[ix]; case=c.get('case',{}); st.subheader(f"{case.get('call_id')} · {case.get('field_id')}")
        st.caption(f"{case.get('call_title','')} · sample_id={case.get('sample_id')}")
        if section=='Resultados experimentales':
            tabs=st.tabs(['Extracciones','EvidenceBundle','Verificaciones y logs','Evolución'])
            with tabs[0]:
                cols=st.columns(3)
                for col,model in zip(cols,['qwen','ministral','luna']):
                    with col:
                        st.markdown(f'**{model}**')
                        executions=artifacts.extractions(c,model)
                        if executions:
                            for item in executions:
                                run=item['artifact'] or {}
                                st.write(f"Estado: {run.get('status','desconocido')} · fin: {run.get('finish_reason','—')}")
                                st.write('Candidatos', (run.get('candidate_validation') or {}).get('candidates',[]))
                                st.write('Incidencia',run.get('incidence') or run.get('candidate_validation_error'))
                                with st.expander('Log de extracción'):
                                    st.json(run)
                        else: st.info('Sin ejecución de extracción disponible')
                        provenance=artifacts.attempt(c,model)
                        if provenance: st.caption('Este candidato deduplicado conserva procedencia de este extractor.')
                st.write('Valor',c.get('value_original')); st.write('Normalizado',c.get('normalized_value')); st.write('Evidencias citadas',c.get('evidence_ids')); st.write('Validación estructural',c.get('structural_validation'))
            with tabs[1]:
                bundle=artifacts.load_case_bundle(c)
                if bundle is None: st.warning('EvidenceBundle histórico no disponible')
                else:
                    st.caption(f"Fuente histórica: {case.get('bundle_path')} · hash={case.get('bundle_hash')}")
                    cited=set(c.get('evidence_ids') or [])
                    mode=st.radio('Contenido',['Bundle completo','Evidencias citadas'],horizontal=True)
                    evidence=bundle.get('evidence',bundle.get('evidences',[]))
                    for ev in evidence:
                        eid=ev.get('evidence_id',ev.get('id'))
                        if mode=='Evidencias citadas' and eid not in cited: continue
                        with st.expander(f"{eid} · {ev.get('block_type')} · páginas {ev.get('page_start')}–{ev.get('page_end')}"):
                            st.write(ev.get('context_text')); st.text(ev.get('text','')); st.json({k:v for k,v in ev.items() if k not in ('text','context_text')})
                            for chunk_id in ev.get('chunk_ids',[]):
                                if st.button(f'Buscar chunk actual {chunk_id[:12]}',key=chunk_id): st.session_state['chunk_lookup']={'id':chunk_id,'sha':ev.get('representation_sha256')}
                    lookup=st.session_state.get('chunk_lookup')
                    if lookup:
                        current=repo.chunks(search=lookup['id'],limit=5); st.write('Comparación con chunk actual'); st.json(current)
                        exact=next((x for x in current if x['chunk_id']==lookup['id']),None)
                        if exact and lookup.get('sha') and exact.get('representation_sha256')!=lookup['sha']:
                            st.warning('La representación actual difiere del hash congelado en la evidencia histórica.')
            with tabs[2]:
                st.write('Asignaciones de verificador',c.get('assignments')); st.write('Relaciones deduplicadas',c.get('occurrences'))
                verifications=artifacts.verifications(c)
                if verifications:
                    import pandas as pd
                    table=[]
                    for v in verifications:
                        judgment=v.get('judgment') or {}
                        table.append({'Dimensión':v.get('verifier'),'Grounding':judgment.get('grounding'),
                            'Concept':judgment.get('concept'),'Applicability':judgment.get('applicability'),
                            'Global':v.get('global_status'),'Aceptación':v.get('acceptance'),
                            'Estado':v.get('status')})
                    st.dataframe(pd.DataFrame(table),use_container_width=True,hide_index=True)
                    for v in verifications:
                        with st.expander(f"{v.get('verifier')} · intento {v.get('attempt')} · {v.get('status')}"):
                            st.write((v.get('judgment') or {}).get('explanation'))
                            for key in ('system_prompt','user_prompt','messages','original_schema','transport_schema','raw_response','restored_response','validation','model_identity','requested_configuration','effective_configuration','input_tokens','output_tokens','reasoning_tokens','latency_ms','finish_reason','context_effective','gpu_confirmed','error','execution_fingerprint'):
                                if v.get(key) is not None: st.write(key); st.json(v.get(key))
                            st.download_button('Descargar JSON de ejecución',json.dumps(v,ensure_ascii=False,indent=2),file_name=f"{v.get('candidate_id')}-{v.get('verifier')}-attempt-{v.get('attempt')}.json",mime='application/json',key=f"download-{v.get('execution_fingerprint')}")
                else: st.info('No se encontraron intentos de verificación para este candidato.')
            with tabs[3]:
                for n in range(1,6):
                    f=ROOT/'reports'/f'exp-{n:03d}-lite'
                    if f.exists(): st.write(f'EXP-{n:03d}',list(f.glob('*.csv'))[:4])
        else:
            st.info('Modo ciego: se muestra el candidato y sus evidencias; se ocultan identidades y verificaciones.')
            st.write('Candidato textual',c.get('value_original')); st.write('Valor normalizado',c.get('normalized_value'))
            cited=set(c.get('evidence_ids') or [])
            for ev in c.get('evidence',[]):
                if ev.get('evidence_id') in cited:
                    st.markdown(f"**{ev.get('evidence_id')}** · {ev.get('context_text','')}"); st.text(ev.get('text',''))
            show_astra=st.checkbox('Consultar referencia Astra auxiliar (se registrará)')
            if show_astra: st.json(c.get('reference_astra_auxiliary'))
            scope=st.radio('Alcance de corrección',['evidencias suministradas','documentación complementaria'],horizontal=True)
            review_extra=st.checkbox('Consultar contexto documental complementario (se registrará)')
            if review_extra:
                context=case.get('call_context') or {}; source=context.get('source') or 'sedia'
                linked=repo.documents_for_call(source,case.get('call_id'))
                st.dataframe(linked,use_container_width=True,hide_index=True)
                if st.button('Cargar hasta 100 chunks de la convocatoria'):
                    st.session_state['extra_chunks']=repo.chunks(source=source,source_id=case.get('call_id'),limit=100)
                if st.session_state.get('extra_chunks'):
                    for chunk in st.session_state['extra_chunks']:
                        with st.expander(f"{chunk['chunk_id'][:12]} · {chunk['block_type']} · {chunk['page_start']}"):
                            st.write(chunk['context_text']); st.text(chunk['text'])
            else: st.session_state.pop('extra_chunks',None)
            if scope=='documentación complementaria': st.caption('La evaluación respecto a las evidencias suministradas se conserva diferenciada del diagnóstico documental.')
            prior=saved.get(c['candidate_id'],{}).get('adjudication',{})
            dims=['supported','partial','unsupported','uncertain']
            x,y,z=st.columns(3)
            grounding=x.selectbox('Fundamentación',dims,index=dims.index(prior['grounding']) if prior.get('grounding') in dims else 3)
            concept=y.selectbox('Concepto',dims,index=dims.index(prior['concept']) if prior.get('concept') in dims else 3)
            applicability=z.selectbox('Aplicabilidad',dims,index=dims.index(prior['applicability']) if prior.get('applicability') in dims else 3)
            global_v=st.selectbox('Corrección global',['Indeterminado','Correcto','Incorrecto'],index={'Correcto':1,'Incorrecto':2}.get(prior.get('global_correctness'),0))
            norm=st.selectbox('Normalización',['No evaluada','Correcta','Incorrecta','No aplicable'])
            notes=st.text_area('Observaciones',prior.get('observations',''))
            if st.button('Guardar adjudicación'):
                value={'grounding':grounding,'concept':concept,'applicability':applicability,'global_correctness':{'Correcto':True,'Incorrecto':False,'Indeterminado':None}[global_v], 'normalization_correct':{'Correcta':True,'Incorrecta':False,'No aplicable':None,'No evaluada':None}[norm],'observations':notes}
                adjudications.save(c['candidate_id'],c.get('candidate_fingerprint'),case.get('sample_id'),value,scope,consulted_astra=show_astra,consulted_extra=review_extra)
                st.success('Adjudicación guardada con historial.'); st.rerun()
            allow_models=c['candidate_id'] in saved or st.checkbox('Abandonar modo ciego sin guardar')
            if allow_models:
                st.json(c.get('verifications',{}))

if __name__=='__main__': main()
