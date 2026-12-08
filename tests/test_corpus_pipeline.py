"""Integración sintética DATA-002: sin APIs, Docling ni proveedores reales."""
import json

import numpy as np
from sqlalchemy import func, select

from public_grants.persistence.config import ApplicationConfig, CorpusManifest
from public_grants.persistence.database import initialize_application, make_engine, session_factory
from public_grants.persistence.models import (Chunk, ChunkOccurrence, DocumentObject,
    DocumentReference, Grant, GrantCapture, GrantEmbedding, GrantLexicalIndex, ChunkLexicalIndex,
    GrantSearchRepresentation, PipelineRun)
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
    def __init__(self):self.delegate=DeterministicEmbeddingProvider(8)
    def describe(self):return EmbeddingModelInfo('synthetic','synthetic','fixture','fixture',8,512,{'normalization':'l2-float32'},{'device':'cuda'})
    def embed_documents(self,texts):return self.delegate.embed_documents(texts)
    def embed_queries(self,texts):return self.delegate.embed_queries(texts)


class Classifier:
    def classify(self,context,model):return {'result':{'summary':'Ayuda energía','topics':['energía'],
        'sectors':['público'],'activities':['inversión'],'target_entities':['entidades'],
        'geographic_scope':['España'],'participation_mode':'individual','funding_type':'grant'},
        'model':model,'prompt_version':'fixture-v1','input_tokens':12,'output_tokens':9,'latency_ms':1.2}


def build(tmp_path):
    config=ApplicationConfig.model_validate({'version':1,'database':str(tmp_path/'data/public_grants.sqlite3'),
      'storage':str(tmp_path/'data/storage'),'embedding':{'model':'synthetic','dimensions':8,'device':'cuda'},
      'models':{k:'synthetic' for k in ('classification','orchestration','investigation','verification','compliance')},
      'processing':{'processor':'synthetic','version':'1','options':{'format':'markdown'}},
      'chunking':{'target_tokens':40,'max_tokens':80,'overlap_tokens':5}})
    manifest=CorpusManifest.model_validate({'version':1,'sources':{
      'bdns':{'enabled':True,'selection':{'mode':'explicit','identifiers':['B-1']}},
      'sedia':{'enabled':True,'selection':{'mode':'explicit','identifiers':['S-1']}}}})
    initialize_application(config.database,config.storage)
    engine=make_engine(config.database)
    pipe=CorpusPipeline(config,manifest,session_factory(engine),clients={'bdns':BDNS(),'sedia':SEDIA()},
      processor=Processor(),embedding_provider=Embeddings(),classifier=Classifier())
    return pipe,engine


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
