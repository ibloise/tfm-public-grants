"""Integración sintética DATA-002: sin APIs, Docling ni proveedores reales."""
import json

import numpy as np
from sqlalchemy import func, select

from public_grants.persistence.config import ApplicationConfig, CorpusManifest
from public_grants.persistence.database import initialize_application, make_engine, session_factory
from public_grants.persistence.models import (Chunk, ChunkOccurrence, DocumentObject,
    DocumentReference, DocumentRepresentation, IndexedDocument, ChunkEmbedding, Grant, GrantCapture, GrantEmbedding, GrantLexicalIndex, ChunkLexicalIndex,
    GrantSearchRepresentation, PipelineRun)
from public_grants.persistence.models import PipelineTask
from public_grants.corpus.pipeline import CorpusPipeline
from public_grants.retrieval.embeddings import DeterministicEmbeddingProvider, EmbeddingModelInfo


class BDNS:
    description_suffix=''
    def get_call(self, identifier):
        return {'numeroConvocatoria':identifier,'descripcion':f'<p>Ayuda para energía {identifier}{self.description_suffix}</p>',
            'organo':'Ministerio sintético','presupuestoTotal':1000,'fechaInicioSolicitud':'2026-01-01',
            'fechaFinSolicitud':'2027-01-01','abierto':False,'documentos':[{'idDocumento':'shared'}]}
    def download_document(self, identifier): return b'Contenido normativo compartido con requisitos verificables.'


class SEDIA:
    def search_topic_by_identifier_all_pages(self,identifier):
        return {'results':[{'identifier':identifier,'callIdentifier':identifier,'language':'es','metadata':{
            'title':f'Ayuda energía {identifier}','description':'Descripción SEDIA','frameworkProgramme':'HORIZON',
            'status':'open','startDate':'2026-01-01','deadlineDate':'2027-01-01'}}]}
    def get_document_references(self,variant):return [{'url':'https://ec.europa.eu/shared.pdf','title':'Bases comunes','language':'es'}]
    def download_document(self,url):return b'Contenido normativo compartido con requisitos verificables.'


class Processor:
    def process(self,path):
        return {'markdown':'## Requisitos\n\nContenido normativo compartido. Presentar memoria técnica y presupuesto.',
                'language':'es'}


class Embeddings:
    device='cuda'  # Dobles: sin runtime/inferencia GPU.
    def __init__(self,dimensions=8):self.delegate=DeterministicEmbeddingProvider(dimensions)
    def describe(self):return EmbeddingModelInfo('synthetic','synthetic','fixture','fixture',self.delegate.dimensions,512,{'normalization':'l2-float32'},{'device':'cuda'})
    def embed_documents(self,texts):return self.delegate.embed_documents(texts)
    def embed_queries(self,texts):return self.delegate.embed_queries(texts)


class Classifier:
    def classify(self,context,model):return {'result':{'summary':'Ayuda energía','topics':['energía'],
        'sectors':['público'],'activities':['inversión'],'target_entities':['entidades'],
        'geographic_scope':['España'],'participation_mode':'individual','funding_type':'grant'},
        'model':model,'prompt_version':'fixture-v1','input_tokens':12,'output_tokens':9,'latency_ms':1.2}


def build(tmp_path,dimensions=8):
    config=ApplicationConfig.model_validate({'version':1,'database':str(tmp_path/'data/public_grants.sqlite3'),
      'storage':str(tmp_path/'data/storage'),'embedding':{'model':'synthetic','dimensions':dimensions,'device':'cuda'},
      'models':{k:'synthetic' for k in ('classification','orchestration','investigation','verification','compliance')},
      'processing':{'processor':'synthetic','version':'1','options':{'format':'markdown'}},
      'chunking':{'target_tokens':40,'max_tokens':80,'overlap_tokens':5}})
    manifest=CorpusManifest.model_validate({'version':1,'sources':{
      'bdns':{'enabled':True,'selection':{'mode':'explicit','identifiers':['B-1']}},
      'sedia':{'enabled':True,'selection':{'mode':'explicit','identifiers':['S-1']}}}})
    initialize_application(config.database,config.storage)
    engine=make_engine(config.database)
    pipe=CorpusPipeline(config,manifest,session_factory(engine),clients={'bdns':BDNS(),'sedia':SEDIA()},
      processor=Processor(),embedding_provider=Embeddings(dimensions),classifier=Classifier())
    return pipe,engine


def seed_search_scale(pipe,*,chunks=31705,occurrences=367957):
    """Añade filas sintéticas realistas para medir la recuperación sin inferencia externa."""
    import hashlib,uuid
    from public_grants.persistence.models import ChunkEmbedding
    with pipe.sessions() as session:
        exemplar=session.execute(select(Chunk.id,Chunk.indexed_document_id).limit(1)).one()
        initial_ids=list(session.scalars(select(Chunk.id)))
        capture_id=session.scalar(select(GrantCapture.id).order_by(GrantCapture.captured_at).limit(1))
        reference_id=session.scalar(select(DocumentReference.id).where(DocumentReference.capture_id==capture_id).limit(1))
        profile_id,_=pipe._profile()
        existing=session.scalar(select(func.count()).select_from(Chunk))
    vector=np.zeros(pipe.config.embedding.dimensions,dtype=np.float32);vector[0]=1
    blob=vector.tobytes();batch=1000
    chunk_ids=initial_ids
    for offset in range(max(0,chunks-existing)):
        chunk_ids.append(str(uuid.uuid4()))
    with pipe.sessions() as session:
        for start in range(existing,len(chunk_ids),batch):
            rows=[]
            for position,cid in enumerate(chunk_ids[start:start+batch],start):
                rows.append({'id':cid,'indexed_document_id':exemplar.indexed_document_id,'content_hash':hashlib.sha256(cid.encode()).hexdigest(),
                    'text':'requisitos presupuesto investigación convocatoria','position':position,'locator':{},'section_hierarchy':[],
                    'chunking_version':pipe._active_chunking_version()})
            session.execute(Chunk.__table__.insert(),rows)
            session.execute(ChunkLexicalIndex.__table__.insert(),[
                {'id':str(uuid.uuid4()),'chunk_id':row['id'],'text':'requisitos presupuesto investigación convocatoria','context':''} for row in rows])
            session.execute(ChunkEmbedding.__table__.insert(),[
                {'id':str(uuid.uuid4()),'profile_id':profile_id,'chunk_id':row['id'],'vector_blob':blob,
                 'input_hash':hashlib.sha256(row['id'].encode()).hexdigest(),'dimensions':pipe.config.embedding.dimensions,
                 'dtype':'float32','normalized':True,'representation_hash':''} for row in rows])
        session.commit()
    per_chunk,remainder=divmod(occurrences,len(chunk_ids))
    occurrence_rows=[]
    with pipe.sessions() as session:
        for idx,cid in enumerate(chunk_ids):
            count=per_chunk+(1 if idx<remainder else 0)
            for _ in range(count):
                occurrence_rows.append({'id':str(uuid.uuid4()),'chunk_id':cid,'capture_id':capture_id,'reference_id':reference_id,
                    'relation':'official_document','provenance':{'source':'synthetic','page':1}})
                if len(occurrence_rows)>=batch:
                    session.execute(ChunkOccurrence.__table__.insert(),occurrence_rows);occurrence_rows.clear()
        if occurrence_rows:session.execute(ChunkOccurrence.__table__.insert(),occurrence_rows)
        session.commit()


def test_synthetic_multisource_build_is_incremental_and_searchable(tmp_path):
    pipe,engine=build(tmp_path)
    assert pipe.acquire(dry_run=True)['count']==2
    acquired=pipe.acquire()
    assert acquired['acquired']==2 and not acquired['errors']
    with pipe.sessions() as s:
        assert s.scalar(select(func.count()).select_from(Grant))==2
        assert s.scalar(select(func.count()).select_from(DocumentObject))==2
        assert s.scalar(select(func.count()).select_from(GrantCapture))==2
        shared=list(s.scalars(select(DocumentReference).where(DocumentReference.role=='official_document')))
        assert len(shared)==2 and shared[0].object_id==shared[1].object_id
    outcome=pipe.sync()
    assert outcome['process']['representations_created']>=2
    assert outcome['chunk']['chunks_created']>=2
    assert outcome['embed']['embeddings_created_or_repaired']>=2
    assert outcome['classify']['classified']==2
    assert outcome['grant-index']['grant_vectors_created_or_repaired']==2
    with pipe.sessions() as s:
        assert s.scalar(select(func.count()).select_from(ChunkOccurrence))>=3
        assert s.scalar(select(func.count()).select_from(ChunkLexicalIndex))==s.scalar(select(func.count()).select_from(Chunk))
        assert s.scalar(select(func.count()).select_from(GrantLexicalIndex))==2
        assert s.scalar(select(func.count()).select_from(GrantSearchRepresentation))==2
        assert s.scalar(select(func.count()).select_from(GrantEmbedding))==2
    # Las etapas repetidas reutilizan representaciones, chunks y vectores válidos.
    before=pipe.embedding_provider.delegate.document_calls
    again=pipe.sync()
    assert again['process']['representations_created']==0
    assert again['embed']['embeddings_created_or_repaired']==0
    assert pipe.embedding_provider.delegate.document_calls==before
    assert len(pipe.search_grants('energía'))==2


def test_classification_context_is_compact_and_bounded_for_large_source_metadata(tmp_path):
    from public_grants.classification.context import bounded_classification_context
    from types import SimpleNamespace
    grant=SimpleNamespace(title='Convocatoria de innovación', description='Descripción oficial. '*12000,
        program='Horizon', awarding_body='Comisión Europea', source_metadata={
            'api_response':{'payload':'irrelevante '*100000}, 'variants':[{'language':'en','description':'duplicate '*50000}],
            'primary':{'metadata':{'objectives':'Desarrollar soluciones sostenibles.'*300}}})
    context=bounded_classification_context(grant,context_window=8192,max_tokens=1200)
    assert set(context).issubset({'title','description','program','awarding_body','objectives','topic','scope'})
    assert 'api_response' not in json.dumps(context)
    assert 'irrelevante' not in json.dumps(context) and 'duplicate' not in json.dumps(context)
    from public_grants.classification.service import classification_prompt, OUTPUT_SCHEMA
    from public_grants.llm import GenerationRequest, generation_preflight
    system,user=classification_prompt(context)
    check=generation_preflight(GenerationRequest(model='',messages=[{'role':'system','content':system},
        {'role':'user','content':user}],json_schema=OUTPUT_SCHEMA,context_window=8192,max_tokens=1200))
    assert check['fits']
    assert '[recortado]' in context['description']


def test_document_search_scales_to_operational_occurrence_count_without_loading_orm_graph(tmp_path):
    from sqlalchemy import event
    from public_grants.observability import rss_snapshot
    pipe,engine=build(tmp_path,dimensions=384);pipe.acquire();pipe.sync()
    seed_search_scale(pipe)
    with pipe.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Chunk))==31705
        assert session.scalar(select(func.count()).select_from(ChunkOccurrence))>=367957
    statements=[]
    def count_query(connection,cursor,statement,parameters,context,executemany):
        statements.append(statement)
    event.listen(engine,'before_cursor_execute',count_query)
    before=rss_snapshot()['vmrss_bytes']
    first=pipe.search_documents('requisitos presupuesto',limit=10)
    after_first=rss_snapshot()['vmrss_bytes']
    count_first=len(statements);statements.clear()
    second=pipe.search_documents('requisitos presupuesto',limit=10)
    after_second=rss_snapshot()['vmrss_bytes']
    event.remove(engine,'before_cursor_execute',count_query)
    assert [x['chunk_id'] for x in first]==[x['chunk_id'] for x in second]
    assert all(x['occurrences'] and x['reference_id'] and x['capture_id'] for x in first)
    assert count_first<=20 and len(statements)<=20
    assert after_first-before<256*1024*1024
    assert after_second-after_first<64*1024*1024
    engine.dispose()


def test_document_search_preserves_legacy_rrf_ranking(tmp_path):
    from sqlalchemy import text
    from public_grants.retrieval.query import lexical_terms
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    query='requisitos presupuesto'
    profile_id,_=pipe._profile()
    with pipe.sessions() as session:
        rows=list(session.execute(select(Chunk,ChunkOccurrence,DocumentRepresentation,GrantCapture)
            .join(ChunkOccurrence,ChunkOccurrence.chunk_id==Chunk.id)
            .join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id)
            .join(IndexedDocument,IndexedDocument.id==Chunk.indexed_document_id)
            .join(DocumentRepresentation,DocumentRepresentation.id==IndexedDocument.representation_id)
            .where(DocumentRepresentation.processor==pipe.config.processing.processor,
                DocumentRepresentation.version==str(pipe.config.processing.version),
                DocumentRepresentation.config_hash==pipe._active_processing_hash(),
                Chunk.chunking_version==pipe._active_chunking_version())).unique())
        current={}
        for chunk,occ,rep,cap in rows:
            if session.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==cap.grant_id)
                .order_by(GrantCapture.version.desc()).limit(1))==cap.id:current.setdefault(chunk.id,(chunk,occ,rep,cap))
        terms=lexical_terms(query);match=' OR '.join('"'+term.replace('"','')+'"' for term in terms)
        marks=','.join(f':c{i}' for i in range(len(current)))
        params={'q':match,**{f'c{i}':cid for i,cid in enumerate(current)}}
        lexical=[]
        if marks:
            lexical=[(cid,float(score),float(score)) for cid,score in session.execute(text(
                f'SELECT cli.chunk_id,bm25(chunk_fts) score FROM chunk_fts JOIN chunk_lexical_index cli '
                f'ON cli.rowid=chunk_fts.rowid WHERE chunk_fts MATCH :q AND cli.chunk_id IN ({marks}) ORDER BY score'),params)]
        qvec=np.asarray(pipe.embedding_provider.embed_queries([pipe.config.embedding.query_prefix+query])[0],dtype=np.float32)
        qvec=qvec/np.linalg.norm(qvec);vector=[]
        for emb in session.scalars(select(ChunkEmbedding).where(ChunkEmbedding.profile_id==profile_id,
            ChunkEmbedding.chunk_id.in_(current or {'__none__'}))):
            if pipe._valid_blob(emb.vector_blob,emb.dimensions,emb.normalized):
                vector.append((emb.chunk_id,float(np.dot(qvec,np.frombuffer(emb.vector_blob,dtype=np.float32)))))
    lex_order=sorted(lexical,key=lambda row:(row[1],row[0]))[:pipe.config.retrieval.lexical_top_k]
    vec_order=sorted(vector,key=lambda row:(-row[1],row[0]))[:pipe.config.retrieval.vector_top_k]
    scores={}
    for rows,weight in ((lex_order,pipe.config.retrieval.lexical_weight),(vec_order,pipe.config.retrieval.vector_weight)):
        for rank,row in enumerate(rows,1):scores[row[0]]=scores.get(row[0],0)+weight/(pipe.config.retrieval.rrf_k+rank)
    expected=sorted(scores,key=lambda cid:(-scores[cid],cid))[:pipe.config.retrieval.final_top_k]
    actual=pipe.search_documents(query)
    assert [row['chunk_id'] for row in actual]==expected
    assert [row['score'] for row in actual]==[scores[cid] for cid in expected]
    engine.dispose()


def test_document_search_and_expansion_filter_shared_document_applicability(tmp_path):
    import hashlib
    import uuid
    from public_grants.persistence.models import SearchRun
    from public_grants.knowledge import KnowledgeService

    pipe, engine = build(tmp_path)
    pipe.acquire()
    pipe.sync()
    target_identifier = 'HORIZON-CL6-2027-02-FARM2FORK-03'
    scopes = [
        ('target', ['HORIZON-CL6-2027-02-FARM2FORK-03', 'Topic conditions'], {}, 'Requisitos convocatoria sharedmarker'),
        ('farm02', ['HORIZON-CL6-2027-02-FARM2FORK-02-two-stage', 'Topic conditions'], {}, 'Requisitos convocatoria sharedmarker'),
        ('governance', ['HORIZON-CL6-2027-02-GOVERNANCE-01', 'Topic conditions'], {}, 'Requisitos convocatoria sharedmarker'),
        ('general', ['General conditions', 'Eligibility conditions applicable to all calls'], {}, 'Requisitos convocatoria sharedmarker'),
        ('table_other', ['Tables'], {'context_text': 'Table 7 — HORIZON-CL6-2027-02-FARM2FORK-02-two-stage specific eligibility'}, 'Requisitos convocatoria sharedmarker'),
        ('table_general', ['General conditions', 'Tables'], {'context_text': 'Common requirements applicable to all calls'}, 'Requisitos convocatoria sharedmarker'),
        ('unknown', [], {'context_text': 'Heading unavailable'}, 'Requisitos convocatoria sharedmarker'),
    ]
    with pipe.sessions() as session:
        target = session.scalar(select(Grant).where(Grant.source_id == 'sedia'))
        target.official_id = target_identifier
        target_capture = session.scalar(select(GrantCapture).where(GrantCapture.grant_id == target.id))
        target_ref = session.scalar(select(DocumentReference).where(DocumentReference.grant_id == target.id))
        other_capture = session.scalar(select(GrantCapture).where(GrantCapture.grant_id != target.id))
        other_ref = session.scalar(select(DocumentReference).where(DocumentReference.grant_id != target.id))
        # Ambas convocatorias apuntan al mismo objeto y, por tanto, a la misma representación.
        object_id = target_ref.object_id
        indexed_id = session.scalar(select(IndexedDocument.id).join(DocumentRepresentation,
            DocumentRepresentation.id == IndexedDocument.representation_id).where(DocumentRepresentation.object_id == object_id))
        profile_id, _ = pipe._profile()
        position = session.scalar(select(func.max(Chunk.position)).where(Chunk.indexed_document_id == indexed_id)) + 1
        created = []
        for offset, (name, hierarchy, locator, text_value) in enumerate(scopes):
            chunk_id = str(uuid.uuid4())
            created.append((name, chunk_id))
            session.add(Chunk(id=chunk_id, indexed_document_id=indexed_id,
                content_hash=hashlib.sha256(chunk_id.encode()).hexdigest(), text=text_value,
                position=position + offset, locator=locator, section_hierarchy=hierarchy,
                chunking_version=pipe._active_chunking_version()))
            session.flush()
            session.add(ChunkLexicalIndex(id=str(uuid.uuid4()), chunk_id=chunk_id, text=text_value, context=''))
            vector = np.asarray(pipe.embedding_provider.embed_documents([text_value])[0], dtype=np.float32)
            session.add(ChunkEmbedding(id=str(uuid.uuid4()), profile_id=profile_id, chunk_id=chunk_id,
                vector_blob=vector.tobytes(), input_hash=hashlib.sha256(text_value.encode()).hexdigest(),
                dimensions=pipe.config.embedding.dimensions, dtype='float32', normalized=True, representation_hash=''))
            for capture, reference in ((target_capture, target_ref), (other_capture, other_ref)):
                session.add(ChunkOccurrence(id=str(uuid.uuid4()), chunk_id=chunk_id, capture_id=capture.id,
                    reference_id=reference.id, relation='official_document', provenance={'page': position + offset}))
        session.commit()

    by_name = dict(created)
    results = pipe.search_documents('requisitos convocatoria sharedmarker', grant_id=target.id, limit=20)
    result_ids = {row['chunk_id'] for row in results}
    assert by_name['target'] in result_ids
    assert by_name['general'] in result_ids and by_name['table_general'] in result_ids
    assert by_name['unknown'] in result_ids
    assert by_name['farm02'] not in result_ids
    assert by_name['governance'] not in result_ids
    assert by_name['table_other'] not in result_ids
    assert next(row for row in results if row['chunk_id'] == by_name['target'])['applicability']['classification'] == 'target_call'
    with pipe.sessions() as session:
        run = session.scalar(select(SearchRun).where(SearchRun.kind == 'document').order_by(SearchRun.created_at.desc()))
        applicability = run.filters['applicability']
        assert applicability['candidate_count'] >= len(scopes)
        assert applicability['excluded_other_call_count'] >= 3
        assert applicability['unknown_count'] >= 1

    knowledge = KnowledgeService(pipeline=pipe)
    expanded = knowledge.expand_chunk(by_name['target'], grant_id=target.id, radius=10)
    expanded_ids = {item['chunk_id'] for item in expanded}
    assert by_name['general'] in expanded_ids and by_name['table_general'] in expanded_ids
    assert by_name['farm02'] not in expanded_ids and by_name['governance'] not in expanded_ids
    assert knowledge.expand_chunk(by_name['farm02'], grant_id=target.id, radius=2) == []
    engine.dispose()


def test_all_classification_inferences_failed_marks_pipeline_task_failed(tmp_path):
    pipe,engine=build(tmp_path)
    pipe.acquire()
    class Broken:
        def classify(self,context,model): raise RuntimeError('fallo simulado')
    pipe.classifier=Broken()
    result=pipe.sync(stages=['classify'])
    assert result['status_summary']['final_status']=='partial'
    with pipe.sessions() as session:
        task=session.scalar(select(PipelineTask).where(PipelineTask.stage=='classify'))
        assert task.status=='failed'
    # Prepara el índice documental con dobles para comprobar su independencia.
    pipe.sync(stages=['process','chunk','lexical','embed','grant-index'])
    assert len(pipe.search_grants('energía',temporal='open'))==2
    assert pipe.search_documents('requisitos')
    # BM25 se calcula por fragmento en FTS5; la procedencia procede de las ocurrencias vigentes.
    result=pipe.search_documents('presupuesto técnico',grant_id=None)
    assert all(item['capture_id'] and item['reference_id'] and item['representation_id'] for item in result)
    assert pipe.search_grants('energía',temporal_states={'closed'},include_historical=True,reference_date='2028-01-01')
    assert pipe.check()['ok']
    statuses=pipe.status()
    assert len(statuses)==2 and all(x['discovery']=='ready' for x in statuses)
    engine.dispose()


def test_metadata_recovery_without_classification_and_selective_change(tmp_path):
    pipe,engine=build(tmp_path)
    pipe.acquire()
    pipe.sync(stages=['process','chunk','lexical','embed','grant-index'])
    assert len(pipe.search_grants('energía'))==2
    with pipe.sessions() as s:
        original={g.official_id:g.id for g in s.scalars(select(Grant))}
        versions={g.official_id:s.scalar(select(func.max(GrantCapture.version)).where(GrantCapture.grant_id==g.id)) for g in s.scalars(select(Grant))}
        original_chunks={g:s.scalar(select(func.count()).select_from(ChunkOccurrence).join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id).where(GrantCapture.grant_id==gid)) for g,gid in original.items()}
    assert versions=={'B-1':1,'S-1':1}
    # Una nueva captura documental de B-1 no invalida captura, chunks ni cobertura de S-1.
    pipe.clients['bdns'].description_suffix=' edición publicada'
    pipe.acquire(source='bdns',identifier='B-1')
    pipe.sync(source='bdns',identifier='B-1')
    with pipe.sessions() as s:
        captures={g.official_id:s.scalar(select(func.max(GrantCapture.version)).where(GrantCapture.grant_id==g.id)) for g in s.scalars(select(Grant))}
        new_sedia=s.scalar(select(func.count()).select_from(ChunkOccurrence).join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id).where(GrantCapture.grant_id==original['S-1']))
    assert captures=={'B-1':2,'S-1':1}
    assert new_sedia==original_chunks['S-1']
    state=pipe.status(source='sedia')[0]
    assert state['documentary_investigation']=='ready', state
    engine.dispose()


def test_manifest_is_acquisition_scope_not_catalog_filter(tmp_path):
    pipe,engine=build(tmp_path)
    pipe.acquire(source='bdns')
    assert len(pipe.status())==1
    assert pipe.acquire(source='bdns',identifier='not-selected')['acquired']==0
    engine.dispose()


def test_pipeline_progress_is_incremental_and_precedes_expensive_calls(tmp_path):
    pipe,engine=build(tmp_path); events=[]
    pipe.acquire(source='bdns',progress=events.append)
    statuses=[(event['stage'],event['status']) for event in events]
    assert statuses.index(('acquire','api_started')) < statuses.index(('acquire','metadata_retrieved'))
    assert ('acquire','document_download_started') in statuses
    assert ('acquire','document_downloaded') in statuses
    assert ('acquire','progress') in statuses
    events.clear();pipe.sync(source='bdns',stages=['process','chunk','embed'],progress=events.append)
    statuses=[(event['stage'],event['status']) for event in events]
    assert statuses.index(('process','object_started')) < statuses.index(('process','object_complete'))
    assert statuses.index(('embed','model_loading')) < statuses.index(('embed','vectorization_started'))
    assert ('embed','batch_complete') in statuses
    engine.dispose()


def test_sync_marks_interruption_without_leaving_running_pipeline(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire(source='bdns')
    def interrupt(event):
        if event['stage']=='process' and event['status']=='object_started':raise KeyboardInterrupt
    try:pipe.sync(source='bdns',stages=['process'],progress=interrupt)
    except KeyboardInterrupt:pass
    else:raise AssertionError('Se esperaba interrupción')
    with pipe.sessions() as session:
        assert session.scalar(select(PipelineRun.status).order_by(PipelineRun.started_at.desc()))=='interrupted'
    engine.dispose()


def test_incomplete_acquisition_resumes_capture_without_refetching_metadata(tmp_path):
    class FlakyBDNS(BDNS):
        def __init__(self):self.details=0;self.document_attempts=0
        def get_call(self,identifier):self.details+=1;return super().get_call(identifier)
        def download_document(self,identifier):
            self.document_attempts+=1
            if self.document_attempts==1:raise OSError('fallo sintético temporal')
            return super().download_document(identifier)
    pipe,engine=build(tmp_path);client=FlakyBDNS();pipe.clients['bdns']=client
    first=pipe.acquire(source='bdns')
    assert first['acquired']==1 and client.details==1
    second=pipe.acquire(source='bdns')
    assert second['acquired']==1 and client.details==1 and client.document_attempts==2
    with pipe.sessions() as s:
        assert s.scalar(select(func.count()).select_from(GrantCapture))==1
        assert s.scalar(select(func.count()).select_from(DocumentReference).where(DocumentReference.object_id.is_(None)))==0
        assert s.scalar(select(func.count()).select_from(GrantCapture).where(GrantCapture.technical_status=='acquired'))==1
    engine.dispose()
