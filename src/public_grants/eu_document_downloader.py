"""Descarga documental de topics UE con caché local por URL y contenido."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import zlib
import zipfile
from urllib.parse import urlsplit

from .eu_documents import DocumentReferenceError
from .http import DownloadTooLarge, HTTPError, NetworkError
from .corpus import ObjectStore

FORMATS = {
    'application/pdf': ('.pdf', b'%PDF-', 'application/pdf'),
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
        ('.docx', None, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
}


@dataclass
class EUDocumentResult:
    url: str
    references: list[dict]
    status: str
    path: Path | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    reason: str | None = None
    detail: str | None = None
    corpus_path: str | None = None


class EUDocumentDownloader:
    def __init__(self, client, *, directory: str | Path, object_store=None):
        self.client, self.directory = client, Path(directory)
        self.object_store = object_store

    @staticmethod
    def _expect(refs, name, maximum):
        vals=[]
        for r in refs:
            v=r.get(name)
            if v is None: continue
            if isinstance(v,bool): raise ValueError(f'{name} inválido')
            if isinstance(v,int): n=v
            elif isinstance(v,str) and v.strip().isascii() and v.strip().isdecimal(): n=int(v.strip())
            else: raise ValueError(f'{name} inválido')
            if n<0 or (maximum is not None and n>maximum): raise ValueError(f'{name} fuera de rango')
            vals.append(n)
        if vals and any(x!=vals[0] for x in vals): raise ValueError(f'{name} contradictorio')
        return vals[0] if vals else None

    @staticmethod
    def _publish(path, data):
        path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd,'wb') as f: f.write(data)
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)

    def _cache(self, idx, url, size, crc, limit, extension):
        try:
            item=json.loads(idx.read_text())
        except FileNotFoundError: return None
        except json.JSONDecodeError: return None
        except OSError: raise
        if not isinstance(item, dict): return None
        d=item.get('sha256'); n=item.get('size_bytes')
        if item.get('version') not in (1, 2) or item.get('url')!=url or not isinstance(d,str) or not re.fullmatch('[0-9a-f]{64}',d) or type(n)!=int or n<0: return None
        if item.get('extension', '.pdf') != extension: return None
        if n>limit: return None
        path=(self.object_store.path_for(d) if self.object_store else
              self.directory/'objects'/d[:2]/(d+extension))
        try:
            h=hashlib.sha256(); c=0; total=0; prefix=b''
            with path.open('rb') as f:
                while True:
                    block=f.read(65536)
                    if not block: break
                    total += len(block)
                    if total > limit: return None
                    if len(prefix)<5: prefix += block[:5-len(prefix)]
                    h.update(block); c=zlib.crc32(block,c)
        except FileNotFoundError: return None
        signature_ok = prefix.startswith(b'%PDF-') if extension == '.pdf' else self._valid_docx(path)
        if total!=n or h.hexdigest()!=d or not signature_ok or (size is not None and total!=size) or (crc is not None and c!=crc): return None
        relative = (self.object_store.path_for(d).relative_to(self.object_store.root).as_posix()
                    if self.object_store else path.relative_to(self.directory).as_posix())
        return d,n,path.resolve(),relative

    def download_pdfs(self, topic: dict) -> list[EUDocumentResult]:
        """Compatibilidad: descarga solo PDF de un registro ya seleccionado."""
        return self._download(topic, allowed={'.pdf'})

    def download_documents(self, topic: dict) -> list[EUDocumentResult]:
        """Descarga PDF y DOCX directos, sujeto a la allow-list del EUClient."""
        return self._download(topic, allowed={'.pdf', '.docx'})

    @staticmethod
    def _valid_docx(path):
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
                return '[Content_Types].xml' in names and 'word/document.xml' in names
        except (OSError, zipfile.BadZipFile):
            return False

    def _download(self, topic, *, allowed):
        refs = self.client.get_document_references(topic)
        groups = {}
        for ref in refs:
            groups.setdefault(ref['url'], []).append(ref)
        out=[]
        for url, rs in groups.items():
            try:
                p=urlsplit(url)
                declared = {str(r.get('format', '')).split(';')[0].strip().lower() for r in rs}
                declared_names = {Path(str(r.get('name', '')).split('?', 1)[0]).suffix.lower()
                                  for r in rs if r.get('name')}
                extension = next((ext for mime, (ext, _, _) in FORMATS.items()
                                  if ext in allowed and (p.path.lower().endswith(ext) or ext in declared_names
                                                         or mime in declared)), None)
                if not extension:
                    reason = 'not_pdf' if allowed == {'.pdf'} else 'unsupported_format'
                    out.append(EUDocumentResult(url,rs,'skipped',reason=reason)); continue
                if not p.scheme or not p.netloc: out.append(EUDocumentResult(url,rs,'skipped',reason='relative_url')); continue
            except ValueError as e:
                out.append(EUDocumentResult(url,rs,'failed',reason='invalid_document',detail=str(e))); continue
            try:
                size=self._expect(rs,'size',None); crc=self._expect(rs,'crc32',0xffffffff)
            except ValueError as e:
                out.append(EUDocumentResult(url,rs,'failed',reason='invalid_metadata',detail=str(e))); continue
            limit=self.client.max_download_bytes
            if size is not None and size>limit:
                out.append(EUDocumentResult(url,rs,'failed',reason='too_large')); continue
            key=hashlib.sha256(url.encode()).hexdigest(); idx=self.directory/'urls'/key[:2]/(key+'.json')
            cached=self._cache(idx,url,size,crc,limit,extension)
            if cached:
                digest,n,path,relative=cached; out.append(EUDocumentResult(url,rs,'reused',path,digest,n,corpus_path=relative)); continue
            try:
                mime = next(k for k, v in FORMATS.items() if v[0] == extension)
                data=self.client.download_document(url,expected_content_type=mime,expected_size=size,expected_crc32=crc)
            except DownloadTooLarge as e: out.append(EUDocumentResult(url,rs,'failed',reason='too_large',detail=str(e))); continue
            except HTTPError as e: out.append(EUDocumentResult(url,rs,'failed',reason='http_error',detail=str(e))); continue
            except NetworkError as e: out.append(EUDocumentResult(url,rs,'failed',reason='network_error',detail=str(e))); continue
            except ValueError as e: out.append(EUDocumentResult(url,rs,'failed',reason='invalid_document',detail=str(e))); continue
            except Exception as e:
                out.append(EUDocumentResult(url,rs,'failed',reason='download_error',detail=f'{type(e).__name__}: {e}')); continue
            if ((extension == '.pdf' and not data.startswith(b'%PDF-')) or
                    (extension == '.docx' and not self._valid_docx_bytes(data))):
                out.append(EUDocumentResult(url,rs,'failed',reason='invalid_pdf' if extension == '.pdf' else 'invalid_docx')); continue
            digest=hashlib.sha256(data).hexdigest()
            try:
                if self.object_store:
                    stored = self.object_store.put([data])
                    relative = stored['path']
                    path = self.object_store.root / relative
                else:
                    path=self.directory/'objects'/digest[:2]/(digest+extension)
                    self._publish(path,data)
                    relative = path.relative_to(self.directory).as_posix()
                self._publish(idx,json.dumps({'version':2,'url':url,'sha256':digest,'size_bytes':len(data),
                                              'extension':extension}).encode())
            except Exception as e:
                out.append(EUDocumentResult(url,rs,'failed',reason='storage_error',detail=f'{type(e).__name__}: {e}')); continue
            out.append(EUDocumentResult(url,rs,'downloaded',path.resolve(),digest,len(data),corpus_path=relative))
        return out

    @staticmethod
    def _valid_docx_bytes(data):
        import io
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
                return '[Content_Types].xml' in names and 'word/document.xml' in names
        except (OSError, zipfile.BadZipFile):
            return False
