import json
import importlib.util
import sqlite3
import zipfile
from pathlib import Path
import pytest

from public_grants.review.adjudication import AdjudicationStore
from public_grants.review.document_access import DocumentAccess
from public_grants.review.experimental_artifacts import ExperimentalArtifacts
from public_grants.review.repositories import ReviewRepository


def make_databases(tmp_path):
    root=tmp_path/'corpus'; (root/'rag').mkdir(parents=True)
    db=sqlite3.connect(root/'index.sqlite3')
    db.executescript('''CREATE TABLE calls(source,source_id,acquisition_status);
      INSERT INTO calls VALUES('bdns','42','downloaded');
      CREATE TABLE captures(id,source,source_id,captured_at,raw_json,status,manifest_json);
      INSERT INTO captures VALUES('cap','bdns','42','2025-01-01','{"title":"Call"}','completed','{}');
      CREATE TABLE documents(id,source,reference,metadata_json,is_external);
      INSERT INTO documents VALUES(1,'bdns','notice.pdf','{}',0);
      CREATE TABLE document_observations(id,document_id,capture_id,status,sha256,observed_sha256,size_bytes,path,error,metadata_json);
      INSERT INTO document_observations VALUES(1,1,'cap','downloaded','abc','abc',3,'objects/a','', '{}');
      CREATE TABLE contents(sha256,size_bytes,path,verified);
      INSERT INTO contents VALUES('abc',3,'objects/a',1);
      CREATE TABLE relations(id,source,source_id,document_id,relation,capture_id);
      INSERT INTO relations VALUES(1,'bdns','42',1,'call_document','cap');
      CREATE VIEW v_corpus_call_summary AS SELECT source,source_id,acquisition_status,
        'cap' latest_capture_id,'2025-01-01' latest_captured_at,1 capture_count,1 document_count,
        1 downloaded_observation_count,0 pending_observation_count,0 failed_observation_count FROM calls;
      CREATE VIEW v_corpus_document_trace AS SELECT 'bdns' source,'42' source_id,'downloaded' document_status,
        1 document_id,'notice.pdf' reference,'abc' sha256,'objects/a' path,3 size_bytes,
        '{}' document_metadata_json,'{}' observation_metadata_json,'cap' capture_id,'2025-01-01' captured_at,
        'completed' capture_status,0 is_external,1 content_verified,NULL observed_sha256,NULL error;
    '''); db.commit(); db.close()
    db=sqlite3.connect(root/'rag'/'rag.sqlite3')
    db.executescript('''CREATE TABLE indexed_documents(document_id,source_content_id,source_content_sha256,
      representation_id,representation_sha256,representation_type,path,language,processing_fingerprint,
      metadata_json,alternate_representations_json,config_version);
      CREATE TABLE document_relations(indexed_document_id,source,source_id,capture_id,corpus_document_id,
      document_occurrence_key,relation,provenance_json);
      CREATE TABLE chunks(chunk_id,indexed_document_id,text,position,block_type,section_hierarchy_json,
      locator_json,page_start,page_end,chunking_version,representation_type,representation_sha256,token_estimate,context_text);
      CREATE TABLE chunk_occurrences(occurrence_id,chunk_id,source,source_id,capture_id,corpus_document_id,
      document_occurrence_key,relation,language,provenance_json);
      CREATE TABLE lexical_entries(chunk_id);
      INSERT INTO indexed_documents VALUES('doc','content','abc','rep','hash','markdown','rep.md','es','fp','{}','[]','v1');
      INSERT INTO chunks VALUES('chunk','doc','sample',0,'paragraph','[]','{}',1,1,'v1','markdown','hash',1,'context');
      INSERT INTO chunk_occurrences VALUES('occ','chunk','bdns','42','cap',1,NULL,'call_document','es','{}');'''); db.commit(); db.close()
    return root


def test_repository_reads_calls_chunks_and_does_not_write(tmp_path):
    root=make_databases(tmp_path)
    repo=ReviewRepository(root)
    assert repo.calls()[0]['source_id']=='42'
    assert repo.call('bdns','42')['raw']['title']=='Call'
    assert repo.chunks(source='bdns',source_id='42')[0]['chunk_id']=='chunk'
    assert repo.occurrences('chunk')[0]['occurrence_id']=='occ'
    with repo._connect(root/'index.sqlite3') as db, pytest.raises(sqlite3.OperationalError):
        db.execute("INSERT INTO calls VALUES('test','write','downloaded')")
    with sqlite3.connect(root/'index.sqlite3') as db:
        assert db.execute('select count(*) from calls').fetchone()[0]==1
        assert not db.execute("select name from sqlite_master where type='table' and name like 'review_%'").fetchall()


def test_artifacts_missing_and_path_resolution(tmp_path):
    root=tmp_path/'reports'; root.mkdir()
    reader=ExperimentalArtifacts(root)
    assert not any(reader.available().values())
    exp=root/'exp-005-lite'; exp.mkdir()
    (exp/'manifest.json').write_text(json.dumps({'candidates':[{'candidate_id':'x'}]}))
    assert reader.candidates()[0][0]['candidate_id']=='x'
    diag=exp/'EXP-005-LITE-diagnostics.zip'
    with zipfile.ZipFile(diag,'w') as archive:
        archive.writestr('runs/luna/candidate/attempt-001.json',json.dumps({'candidate_id':'candidate','verifier':'luna','attempt':1,'status':'completed'}))
    assert reader.verifications({'candidate_id':'candidate'})[0]['verifier']=='luna'
    allowed=tmp_path/'allowed'; allowed.mkdir(); (allowed/'a.txt').write_text('ok')
    assert DocumentAccess([allowed]).read_text('a.txt')=='ok'
    assert DocumentAccess([allowed]).resolve('../reports/exp-005-lite/manifest.json') is None


def test_adjudication_atomic_roundtrip_and_history(tmp_path):
    store=AdjudicationStore(tmp_path/'human.jsonl')
    one=store.save('c','fp','sample',{'global_correctness':True},'evidence')
    assert store.load()['c']['adjudication']['global_correctness'] is True
    store.save('c','fp2','sample',{'global_correctness':False},'documents')
    loaded=store.load()['c']
    assert loaded['adjudication']['global_correctness'] is False
    assert len(loaded['history'])==1


def test_exp005_runner_reads_separate_human_file(tmp_path,monkeypatch):
    script=Path(__file__).resolve().parents[1]/'scripts'/'exp_005_lite.py'
    spec=importlib.util.spec_from_file_location('exp005_review_test',script)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    out=tmp_path/'exp-005'; out.mkdir()
    (out/'adjudication_queue.jsonl').write_text(json.dumps({'candidate_id':'candidate','adjudication':{'global_correctness':None}})+'\n')
    external=tmp_path/'human.jsonl'
    external.write_text(json.dumps({'candidate_id':'candidate','adjudication':{'global_correctness':True}})+'\n')
    monkeypatch.setattr(module,'OUT',out)
    monkeypatch.setenv('EXP005_HUMAN_ADJUDICATIONS',str(external))
    assert module._adjudications()['candidate']['global_correctness'] is True
