"""Corpus sintético compartido por pruebas y benchmark."""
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
        return {'id':int(identifier.removeprefix('B-')),'codigoBDNS':identifier,
            'descripcion':f'<p>Ayuda para energía {identifier}{self.description_suffix}</p>',
            'organo':{'nivel1':'Estado','nivel2':'Ministerio sintético','nivel3':None},
            'presupuestoTotal':1000,'fechaInicioSolicitud':'2026-01-01',
            'fechaFinSolicitud':'2027-01-01','abierto':False,
            'documentos':[{'id':1,'nombreFic':'convocatoria.txt','descripcion':'Texto convocatoria',
                'long':59,'datMod':'2026-01-01','datPublicacion':'2026-01-01'}]}
    def download_document(self, identifier):
        assert type(identifier) is int
        return b'Contenido normativo compartido con requisitos verificables.'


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
