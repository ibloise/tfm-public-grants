import io
import zipfile
from pathlib import Path
from sqlalchemy import select

from public_grants.persistence.models import DocumentObject, DocumentReference, DocumentRepresentation, Grant, GrantCapture
from public_grants.documents.storage import DocumentStorage
from test_corpus_pipeline import SEDIA, build


def _docx_bytes():
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as archive:
        archive.writestr('[Content_Types].xml','<Types/>')
        archive.writestr('word/document.xml','<document/>')
    return stream.getvalue()


class OneConversionFails:
    def process(self,path):
        if Path(path).suffix=='.pdf':raise ValueError('PDF sintético inválido')
        return {'document_json':{'text':'documento DOCX'},'markdown':'documento DOCX','language':'es'}


def test_reclassify_is_local_and_processing_continues_after_one_bad_object(tmp_path,monkeypatch):
    pipe,engine=build(tmp_path);pipe.acquire()
    with pipe.sessions() as session:
        grants=list(session.scalars(select(Grant)))
        captures={grant.id:session.scalar(select(GrantCapture).where(GrantCapture.grant_id==grant.id).order_by(GrantCapture.version.desc()).limit(1)) for grant in grants}
    records={}
    fixtures={'pdf':b'%PDF-1.7\nminimal fixture','docx':_docx_bytes(),
        'html':'<!doctype html><html><body>Portal genérico</body></html>'.encode(),'zip':b'PK\x03\x04not a docx'}
    for kind,content in fixtures.items():
        path,digest=pipe.storage.put(content)
        with pipe.sessions.begin() as session:
            obj=DocumentObject(id=f'fixture-{kind}',sha256=digest,size_bytes=len(content),mime_type=None,
                original_path=path.relative_to(pipe.storage.root).as_posix())
            session.add(obj)
            # La página se comparte entre convocatorias para comprobar que se procesa una sola vez.
            for grant in (grants if kind=='html' else grants[:1]):
                session.add(DocumentReference(id=f'ref-{kind}-{grant.id}',grant_id=grant.id,
                    capture_id=captures[grant.id].id,object_id=obj.id,url=f'https://ec.europa.eu/{kind}',
                    role='official_document',metadata_json={}))
        records[kind]=(digest,path)
    before={}
    with pipe.sessions() as session:
        before={x.id:(x.sha256,x.original_path) for x in session.scalars(select(DocumentObject))}
    monkeypatch.setattr(pipe.clients['sedia'],'download_document',lambda *_: (_ for _ in ()).throw(AssertionError('No debe haber red')))
    reclassified=pipe.reclassify_objects(progress=lambda event:None)
    assert reclassified['pdf']==1 and reclassified['docx']==1 and reclassified['html']==1 and reclassified['zip']==1
    with pipe.sessions() as session:
        after={x.id:(x.sha256,x.original_path) for x in session.scalars(select(DocumentObject))}
        assert before==after
        assert session.get(DocumentObject,'fixture-docx').format_detection_source=='container_structure'
    pipe.processor=OneConversionFails();events=[]
    result=pipe.process(progress=events.append)
    assert result['status']=='partial' and result['failed']==1 and result['excluded']==2
    assert any(e['status']=='object_failed' and e.get('format')=='pdf' for e in events)
    with pipe.sessions() as session:
        docx=session.get(DocumentObject,'fixture-docx')
        assert docx.processing_status=='processed'
        assert session.scalar(select(DocumentRepresentation.id).where(DocumentRepresentation.object_id==docx.id))
        html=session.get(DocumentObject,'fixture-html')
        assert html.processing_status=='excluded' and html.processing_detail=='web_page_reference_not_indexed'
    statuses=pipe.status()
    assert all(row['excluded_web_pages']==1 for row in statuses)
    assert all(row['processable_documents']>=row['processed_documents'] for row in statuses)
    engine.dispose()


def test_sedia_link_outside_existing_allowlist_is_policy_exclusion(tmp_path):
    class PortalReference(SEDIA):
        def get_document_references(self,variant):
            return [{'url':'https://funding-tenders.ec.europa.eu/page','title':'Página del portal'}]
        def download_document(self,url):raise AssertionError('No debe intentarse una descarga excluida')
    pipe,engine=build(tmp_path);pipe.clients['sedia']=PortalReference()
    result=pipe.acquire(source='sedia')
    assert result['status']=='partial' and not result['errors'] and result['partial']==1
    with pipe.sessions() as session:
        ref=session.scalar(select(DocumentReference).where(DocumentReference.url=='https://funding-tenders.ec.europa.eu/page'))
        assert ref.object_id is None
        assert ref.metadata_json['acquisition_status']=='excluded_by_policy'
        assert ref.metadata_json['reference_classification']=='excluded_by_policy'
        assert ref.metadata_json['error'] is None
    engine.dispose()


def test_relative_storage_root_reclassifies_and_reuses_representations(tmp_path,monkeypatch):
    pipe,engine=build(tmp_path);pipe.acquire(source='bdns')
    pipe.process()
    with pipe.sessions() as session:
        objects=list(session.scalars(select(DocumentObject)))
        representation_ids=set(session.scalars(select(DocumentRepresentation.id)))
        original_state={obj.id:(obj.sha256,obj.original_path,obj.size_bytes) for obj in objects}
        for obj in objects:
            row=session.get(DocumentObject,obj.id)
            row.processing_status='failed';row.processing_detail='format_detection: original_ausente_o_hash_invalido'
        session.commit()
    previous_storage=pipe.storage
    monkeypatch.chdir(tmp_path)
    relative_storage=DocumentStorage('data/storage');relative_storage.initialize()
    assert previous_storage.root.resolve()==relative_storage.root.resolve()
    pipe.storage=relative_storage

    for object_id,(digest,stored_path,size) in original_state.items():
        assert relative_storage.verify_path(stored_path,digest,size)
        assert relative_storage.verify_path(relative_storage.resolve_path(stored_path),digest,size)
        assert DocumentStorage(tmp_path/'data/storage').verify_path(stored_path,digest,size)
    result=pipe.reclassify_objects()
    assert result['errors']==[]
    processed=pipe.process()
    assert processed['failed']==0 and processed['reused']==len(objects)
    with pipe.sessions() as session:
        after_objects={obj.id:(obj.sha256,obj.original_path,obj.size_bytes) for obj in session.scalars(select(DocumentObject))}
        after_representations=set(session.scalars(select(DocumentRepresentation.id)))
        assert after_objects==original_state
        assert after_representations==representation_ids
        assert all(obj.processing_status=='processed' for obj in session.scalars(select(DocumentObject)))
    status=pipe.status(source='bdns')[0]
    assert status['processed_documents']==len(objects)
    assert status['processing']=='ready'
    assert not any('original_ausente' in error for error in status['errors'])
    engine.dispose()
