import hashlib, json, zlib
from pathlib import Path
import pytest
from public_grants import EUDocumentDownloader, EUDocumentResult
from public_grants.eu_documents import DocumentReferenceError
from public_grants.http import DownloadTooLarge, HTTPError, NetworkError

PDF=b'%PDF-1.7\nexample'
class Client:
    max_download_bytes=1000
    def __init__(self, refs, data=PDF, error=None): self.refs=refs; self.data=data; self.error=error; self.calls=[]
    def get_document_references(self,topic):
        if isinstance(self.refs,Exception): raise self.refs
        return self.refs
    def download_document(self,url,**kw):
        self.calls.append((url,kw))
        if self.error: raise self.error
        return self.data

def ref(url,**kw): return {'url':url,'source':'fixture','relation':'topic',**kw}

def test_download_and_reuse_preserves_refs_and_topic(tmp_path):
    refs=[ref('https://ec.europa.eu/a.pdf',size=str(len(PDF))),ref('https://ec.europa.eu/a.pdf',title='segunda')]
    client=Client(refs); before=json.loads(json.dumps(refs)); d=EUDocumentDownloader(client,directory=tmp_path)
    r=d.download_pdfs({}); assert r[0].status=='downloaded' and len(r[0].references)==2 and refs==before
    assert r[0].sha256==hashlib.sha256(PDF).hexdigest() and r[0].path.read_bytes()==PDF
    client2=Client(refs); assert EUDocumentDownloader(client2,directory=tmp_path).download_pdfs({})[0].status=='reused'; assert not client2.calls

def test_identical_objects_two_urls_and_skips(tmp_path):
    c=Client([ref('https://ec.europa.eu/a.pdf'),ref('https://ec.europa.eu/b.pdf'),ref('https://ec.europa.eu/page'),ref('../x.pdf'),ref('http://ec.europa.eu/C.PDF?q=1'),ref('https://ec.europa.eu/noext',format=' APPLICATION/PDF; x=y')])
    got=EUDocumentDownloader(c,directory=tmp_path).download_pdfs({})
    assert [x.status for x in got]==['downloaded','downloaded','skipped','skipped','downloaded','downloaded']
    assert got[2].reason=='not_pdf' and got[3].reason=='relative_url'
    assert len(list((tmp_path/'objects').rglob('*.pdf')))==1
    assert c.calls[2][0].startswith('http://')

@pytest.mark.parametrize('error,reason',[(DownloadTooLarge('x'),'too_large'),(HTTPError(type('R',(),{'status_code':500,'request':type('Q',(),{'url':type('U',(),{'path':'/'})()})()})()),'http_error'),(NetworkError('x'),'network_error'),(ValueError('x'),'invalid_document')])
def test_error_mapping(error,reason,tmp_path):
    out=EUDocumentDownloader(Client([ref('https://ec.europa.eu/x.pdf')],error=error),directory=tmp_path).download_pdfs({})
    assert out[0].reason==reason and out[0].status=='failed'

def test_invalid_metadata_precedes_cache_and_signature_and_continues(tmp_path):
    c=Client([ref('https://ec.europa.eu/a.pdf',size=True),ref('https://ec.europa.eu/b.pdf')],data=b'bad')
    out=EUDocumentDownloader(c,directory=tmp_path).download_pdfs({})
    assert out[0].reason=='invalid_metadata' and out[1].reason=='invalid_pdf'
    c=Client([ref('https://ec.europa.eu/a.pdf',crc32=str(zlib.crc32(PDF))),ref('https://ec.europa.eu/a.pdf',crc32=zlib.crc32(PDF))])
    assert EUDocumentDownloader(c,directory=tmp_path).download_pdfs({})[0].status=='downloaded'

def test_empty_and_extractor_error(tmp_path):
    assert EUDocumentDownloader(Client([]),directory=tmp_path).download_pdfs({})==[]
    e=DocumentReferenceError('metadata.links[0]',7)
    with pytest.raises(DocumentReferenceError) as caught: EUDocumentDownloader(Client(e),directory=tmp_path).download_pdfs({})
    assert caught.value is e

def test_package_exports():
    from public_grants import EUDocumentDownloader as D, EUDocumentResult as R
    assert D is EUDocumentDownloader and R is EUDocumentResult
