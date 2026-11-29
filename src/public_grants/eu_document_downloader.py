"""Descarga documental de topics UE con caché local por URL y contenido."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import zlib
from urllib.parse import urlsplit

from .eu_documents import DocumentReferenceError
from .http import DownloadTooLarge, HTTPError, NetworkError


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


class EUDocumentDownloader:
    def __init__(self, client, *, directory: str | Path):
        self.client, self.directory = client, Path(directory)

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

    def _cache(self, idx, url, size, crc, limit):
        try:
            item=json.loads(idx.read_text())
        except FileNotFoundError: return None
        except json.JSONDecodeError: return None
        except OSError: raise
        if not isinstance(item, dict): return None
        d=item.get('sha256'); n=item.get('size_bytes')
        if item.get('version')!=1 or item.get('url')!=url or not isinstance(d,str) or not re.fullmatch('[0-9a-f]{64}',d) or type(n)!=int or n<0: return None
        if n>limit: return None
        path=self.directory/'objects'/d[:2]/(d+'.pdf')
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
        if total!=n or h.hexdigest()!=d or not prefix.startswith(b'%PDF-') or (size is not None and total!=size) or (crc is not None and c!=crc): return None
        return d,n,path.resolve()

    def download_pdfs(self, topic: dict) -> list[EUDocumentResult]:
        """Procesa un registro ya seleccionado; el consumidor debe comprobar unicidad."""
        refs = self.client.get_document_references(topic)
        groups = {}
        for ref in refs:
            groups.setdefault(ref['url'], []).append(ref)
        out=[]
        for url, rs in groups.items():
            try:
                p=urlsplit(url)
                pdf=p.path.lower().endswith('.pdf') or any(str(r.get('format','')).split(';')[0].strip().lower()=='application/pdf' for r in rs)
                if not pdf: out.append(EUDocumentResult(url,rs,'skipped',reason='not_pdf')); continue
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
            cached=self._cache(idx,url,size,crc,limit)
            if cached:
                digest,n,path=cached; out.append(EUDocumentResult(url,rs,'reused',path,digest,n)); continue
            try:
                data=self.client.download_document(url,expected_content_type='application/pdf',expected_size=size,expected_crc32=crc)
            except DownloadTooLarge as e: out.append(EUDocumentResult(url,rs,'failed',reason='too_large',detail=str(e))); continue
            except HTTPError as e: out.append(EUDocumentResult(url,rs,'failed',reason='http_error',detail=str(e))); continue
            except NetworkError as e: out.append(EUDocumentResult(url,rs,'failed',reason='network_error',detail=str(e))); continue
            except ValueError as e: out.append(EUDocumentResult(url,rs,'failed',reason='invalid_document',detail=str(e))); continue
            if not data.startswith(b'%PDF-'): out.append(EUDocumentResult(url,rs,'failed',reason='invalid_pdf')); continue
            digest=hashlib.sha256(data).hexdigest(); path=self.directory/'objects'/digest[:2]/(digest+'.pdf')
            self._publish(path,data)
            self._publish(idx,json.dumps({'version':1,'url':url,'sha256':digest,'size_bytes':len(data)}).encode())
            out.append(EUDocumentResult(url,rs,'downloaded',path.resolve(),digest,len(data)))
        return out
