"""Integridad sintética del esquema operativo DATA-001."""
import sqlite3
import uuid
from contextlib import closing
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from public_grants.persistence.config import ApplicationConfig, CorpusManifest
from public_grants.persistence.database import initialize_application, make_engine
from public_grants.persistence.models import (AcquisitionRun, ApplicantProfile, Base, Chunk,
    ChunkEmbedding, ChunkOccurrence, Conversation, DocumentObject, DocumentReference,
    DocumentRepresentation, EligibilityEvaluation, EmbeddingProfile, Evidence, Finding,
    FindingEvidence, Grant, GrantCapture, GrantSearchRepresentation, IndexedDocument,
    Investigation, LexicalDocument, Message, ProfileFact, RequirementAssessment, Source,
    Turn, Verification)
from public_grants.documents.storage import DocumentStorage
from public_grants.documents.readiness import preparation_status
from public_grants.catalog.temporal import temporal_status

def uid(): return str(uuid.uuid4())

def seeded_session(engine):
    s=Session(engine)
    source=Source(id='bdns',name='BDNS'); s.add(source); s.flush()
    grant=Grant(id=uid(),source_id='bdns',official_id='123'); s.add(grant); s.flush()
    run=AcquisitionRun(id=uid(),source_id='bdns',status='completed'); s.add(run); s.flush()
    cap=GrantCapture(id=uid(),grant_id=grant.id,run_id=run.id,version=1,technical_status='completed',raw_payload={}); s.add(cap)
    obj=DocumentObject(id=uid(),sha256='a'*64,size_bytes=3,original_path='originals/aa/a'); s.add(obj); s.flush()
    ref=DocumentReference(id=uid(),grant_id=grant.id,capture_id=cap.id,object_id=obj.id);s.add(ref)
    rep=DocumentRepresentation(id=uid(),object_id=obj.id,processor='docling',version='1',config_hash='b'*64,kind='text',path='derived/a',content_sha256='c'*64);s.add(rep);s.flush()
    idx=IndexedDocument(id=uid(),representation_id=rep.id);s.add(idx);s.flush()
    chunk=Chunk(id=uid(),indexed_document_id=idx.id,content_hash='d'*64,text='Requisito documental',position=0);s.add(chunk);s.flush()
    occurrence=ChunkOccurrence(id=uid(),chunk_id=chunk.id,capture_id=cap.id,reference_id=ref.id);s.add(occurrence)
    profile=EmbeddingProfile(id=uid(),provider='test',model='synthetic',dimensions=2,config={});s.add(profile);s.flush()
    emb=ChunkEmbedding(id=uid(),profile_id=profile.id,chunk_id=chunk.id,vector_blob=b'\0\0',input_hash='e'*64);s.add(emb)
    lex=LexicalDocument(id=uid(),indexed_document_id=idx.id,text='Requisito documental');s.add(lex)
    inv=Investigation(id=uid(),grant_id=grant.id,document_fingerprint='f'*64,status='complete');s.add(inv);s.flush()
    ev=Evidence(id=uid(),investigation_id=inv.id,representation_id=rep.id,chunk_id=chunk.id,quote='Requisito');s.add(ev);s.flush()
    finding=Finding(id=uid(),investigation_id=inv.id,kind='requirement',text='Requisito',status='verified');s.add(finding);s.flush()
    s.add(FindingEvidence(finding_id=finding.id,evidence_id=ev.id,relation='supports'))
    s.add(Verification(id=uid(),investigation_id=inv.id,finding_id=finding.id,verifier_model='synthetic',status='verified',result={}))
    conversation=Conversation(id=uid(),state={});s.add(conversation);s.flush()
    turn=Turn(id=uid(),conversation_id=conversation.id,sequence=1,status='complete');s.add(turn);s.flush()
    s.add(Message(id=uid(),conversation_id=conversation.id,turn_id=turn.id,role='user',content='texto'))
    ap=ApplicantProfile(id=uid(),conversation_id=conversation.id,version=1);s.add(ap);s.flush()
    s.add(ProfileFact(id=uid(),profile_id=ap.id,name='territory',value={'value':'ES'},certainty='explicit'))
    evaluation=EligibilityEvaluation(id=uid(),conversation_id=conversation.id,grant_id=grant.id,profile_id=ap.id,status='pending',result={});s.add(evaluation);s.flush()
    s.add(RequirementAssessment(id=uid(),evaluation_id=evaluation.id,finding_id=finding.id,status='unknown',detail={}))
    return s,grant,obj,chunk,rep,ev

def test_init_is_empty_idempotent_and_creates_only_selected_database(tmp_path):
    database=tmp_path/'data/public_grants.sqlite3'; storage=tmp_path/'data/storage'
    initialize_application(database,storage); before=database.stat().st_size
    initialize_application(database,storage)
    assert database.stat().st_size==before
    assert (storage/'originals').is_dir() and (storage/'derived').is_dir()
    with closing(sqlite3.connect(database)) as db:
        names={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        assert 'grants' in names and 'document_fts' in names and 'grant_fts' in names
        assert 'corpus/index.sqlite3' not in names
        assert db.execute('pragma foreign_key_check').fetchall()==[]
        assert db.execute('select version_num from alembic_version').fetchone()[0]=='0009_document_format_classification'
    assert list((tmp_path/'data').rglob('*.sqlite3'))==[database]

def test_identity_dedup_shared_objects_processing_chunks_and_evidence_provenance(tmp_path):
    engine=make_engine(tmp_path/'db.sqlite3');Base.metadata.create_all(engine)
    s,grant,obj,chunk,rep,ev=seeded_session(engine)
    other=Grant(id=uid(),source_id='bdns',official_id='456');s.add(other);s.flush()
    cap2=GrantCapture(id=uid(),grant_id=other.id,version=1,technical_status='completed',raw_payload={});s.add(cap2);s.flush()
    s.add(DocumentReference(id=uid(),grant_id=other.id,capture_id=cap2.id,object_id=obj.id))
    s.commit()
    assert s.scalar(select(Chunk).where(Chunk.id==chunk.id)) is not None
    assert s.scalar(select(Evidence).where(Evidence.id==ev.id)).representation_id==rep.id
    assert s.query(DocumentReference).filter_by(object_id=obj.id).count()==2
    duplicate_rep=DocumentRepresentation(id=uid(),object_id=obj.id,processor='docling',version='1',config_hash='b'*64,kind='text',path='derived/duplicate',content_sha256='c'*64)
    s.add(duplicate_rep)
    with pytest.raises(IntegrityError):s.commit()
    s.rollback()
    duplicate=Grant(id=uid(),source_id='bdns',official_id='123');s.add(duplicate)
    with pytest.raises(IntegrityError):s.commit()
    s.rollback()
    duplicate_obj=DocumentObject(id=uid(),sha256='a'*64,size_bytes=3,original_path='dup');s.add(duplicate_obj)
    with pytest.raises(IntegrityError):s.commit()
    s.close();engine.dispose()

def test_foreign_keys_conversation_evaluation_and_embedding_blob(tmp_path):
    engine=make_engine(tmp_path/'db.sqlite3');Base.metadata.create_all(engine)
    s,*_=seeded_session(engine);s.commit()
    assert s.query(Conversation).count()==1 and s.query(EligibilityEvaluation).count()==1
    assert s.query(ChunkEmbedding).one().vector_blob==b'\0\0'
    s.add(DocumentReference(id=uid(),grant_id='missing',capture_id='missing'))
    with pytest.raises(IntegrityError):s.commit()
    s.close();engine.dispose()

def test_temporal_status_and_relationship_based_readiness(tmp_path):
    engine=make_engine(tmp_path/'db.sqlite3');Base.metadata.create_all(engine)
    s,grant,*_=seeded_session(engine);s.commit()
    grant.opening_at=datetime(2026,1,1,tzinfo=timezone.utc);grant.closing_at=datetime(2026,12,31,tzinfo=timezone.utc)
    assert temporal_status(grant,date(2026,6,1))=='open'
    grant.indefinite_deadline=True;assert temporal_status(grant,date(2026,6,1))=='open'
    states=preparation_status(s,grant.id)
    assert states['acquisition']=='ready' and states['processing']=='missing'
    assert states['fragmentation']=='unknown' and states['lexical_index']=='unknown'
    assert states['vector_index']=='unknown' and states['documentary_investigation']=='partial'
    assert states['discovery']=='partial' and states['characterization']=='missing'
    s.close();engine.dispose()

def test_init_cli_and_fts5_updates(tmp_path):
    import yaml
    from public_grants.cli import main
    app={'version':1,'database':str(tmp_path/'db/app.sqlite3'),'storage':str(tmp_path/'storage'),'embedding':{'model':'synthetic'},'models':dict.fromkeys(['classification','orchestration','investigation','verification','compliance'],'synthetic'),'processing':{'processor':'synthetic','version':'1'}}
    config=tmp_path/'application.yaml';config.write_text(yaml.safe_dump(app),encoding='utf-8')
    manifest=tmp_path/'corpus.yaml';manifest.write_text(yaml.safe_dump({'version':1,'sources':{n:{'enabled':True,'selection':{'mode':'explicit','identifiers':[]}} for n in ('bdns','sedia')}}),encoding='utf-8')
    assert main(['init','--config',str(config),'--corpus-manifest',str(manifest)])==0
    engine=make_engine(app['database']);s=Session(engine)
    s.add(Source(id='bdns',name='BDNS'));s.flush()
    grant=Grant(id=uid(),source_id='bdns',official_id='x',title='Convocatoria de prueba');s.add(grant);s.flush()
    rep=GrantSearchRepresentation(id=uid(),grant_id=grant.id,version='1',text='subvención digital');s.add(rep);s.flush()
    from public_grants.persistence.models import GrantLexicalIndex
    lexical=GrantLexicalIndex(id=uid(),grant_id=grant.id,representation_id=rep.id,text='subvención digital');s.add(lexical);s.commit()
    assert s.connection().exec_driver_sql("SELECT count(*) FROM grant_fts WHERE grant_fts MATCH 'digital'").scalar_one()==1
    lexical.text='subvención agrícola';s.commit()
    assert s.connection().exec_driver_sql("SELECT count(*) FROM grant_fts WHERE grant_fts MATCH 'agrícola'").scalar_one()==1
    s.delete(lexical);s.commit()
    assert s.connection().exec_driver_sql("SELECT count(*) FROM grant_fts WHERE grant_fts MATCH 'agrícola'").scalar_one()==0
    s.close();engine.dispose()

def test_storage_hash_dedup_and_yaml_validation(tmp_path):
    storage=DocumentStorage(tmp_path/'store');p1,h1=storage.put(b'original');p2,h2=storage.put(b'original')
    assert p1==p2 and h1==h2 and p1.read_bytes()==b'original'
    assert ApplicationConfig.model_validate({'version':1,'embedding':{'model':'x'},'models':dict.fromkeys(['classification','orchestration','investigation','verification','compliance'],'x'),'processing':{'processor':'docling','version':'1'}})
    valid={'version':1,'sources':{name:{'enabled':True,'selection':{'mode':'explicit','identifiers':[]}} for name in ('bdns','sedia')}}
    assert CorpusManifest.model_validate(valid)
    invalid={**valid,'sources':{**valid['sources'],'bdns':{'enabled':True,'selection':{'mode':'mass','identifiers':[]}}}}
    with pytest.raises(ValueError):CorpusManifest.model_validate(invalid)

def test_data002_migration_upgrades_data001_uniqueness_without_data_migration(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect
    database=tmp_path/'existing.sqlite3';engine=create_engine(f'sqlite:///{database}')
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('0001_operational_schema')")
        conn.exec_driver_sql("CREATE TABLE document_representations (id VARCHAR(36) PRIMARY KEY, object_id VARCHAR(36) NOT NULL, task_id VARCHAR(36), processor VARCHAR(120) NOT NULL, version VARCHAR(120) NOT NULL, config_hash VARCHAR(64) NOT NULL, kind VARCHAR(40) NOT NULL, path TEXT NOT NULL, content_sha256 VARCHAR(64) NOT NULL, language VARCHAR(24), created_at DATETIME NOT NULL, CONSTRAINT uq_representation_processing UNIQUE (object_id, processor, version, config_hash))")
        conn.exec_driver_sql("CREATE TABLE investigations (id VARCHAR(36) PRIMARY KEY, grant_id VARCHAR(36) NOT NULL, document_fingerprint VARCHAR(64) NOT NULL, status VARCHAR(32) NOT NULL, memory TEXT NOT NULL, created_at DATETIME NOT NULL, CONSTRAINT uq_investigation_docs UNIQUE (grant_id, document_fingerprint))")
    root=Path(__file__).parents[1]
    cfg=Config(str(root/'alembic.ini'));cfg.set_main_option('script_location',str(root/'alembic'));cfg.set_main_option('sqlalchemy.url',f'sqlite:///{database}')
    command.upgrade(cfg,'head')
    inspector=inspect(engine)
    rep_unique=next(x for x in inspector.get_unique_constraints('document_representations') if x['name']=='uq_representation_processing_kind')
    investigation_unique=next(x for x in inspector.get_unique_constraints('investigations') if x['name']=='uq_investigation_identity')
    assert rep_unique['column_names']==['object_id','processor','version','config_hash','kind']
    assert investigation_unique['column_names']==['grant_id','document_fingerprint','objective','configuration_fingerprint']
    engine.dispose()
