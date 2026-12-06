"""Valoraciones humanas simples, independientes de clasificaciones y rankings."""
from __future__ import annotations
import json,os,tempfile,hashlib
from datetime import datetime,timezone
from pathlib import Path

def _read(path):
    result={}
    if path.is_file():
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                row=json.loads(line); result[row['key']]=row
            except (ValueError,TypeError,KeyError):continue
    return result

def _write(path,rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as stream:
            for key in sorted(rows):stream.write(json.dumps(rows[key],ensure_ascii=False,sort_keys=True)+'\n')
            stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

class HumanReviewStore:
    def __init__(self,root):
        root=Path(root);self.classifications=root/'classification-reviews.jsonl';self.search=root/'search-relevance.jsonl'
    def get_classification(self,source,identifier,model):
        key='|'.join((source,str(identifier),model));return _read(self.classifications).get(key)
    def rate_classification(self,source,identifier,model,rating,observations=''):
        if rating not in {'Adecuada','Parcialmente adecuada','Inadecuada','Pendiente de revisión'}:raise ValueError(rating)
        key='|'.join((source,str(identifier),model));rows=_read(self.classifications)
        rows[key]={'key':key,'source':source,'identifier':str(identifier),'model':model,'rating':rating,
            'observations':observations,'updated_at':datetime.now(timezone.utc).isoformat()}
        _write(self.classifications,rows);return rows[key]
    def get_search(self,query,source,identifier):
        qf=hashlib.sha256(query.strip().casefold().encode()).hexdigest()
        return _read(self.search).get('|'.join((qf,source,str(identifier))))
    def rate_search(self,query,source,identifier,rating):
        if rating not in {'Relevante','No relevante','Dudosa','Pendiente'}:raise ValueError(rating)
        qf=hashlib.sha256(query.strip().casefold().encode()).hexdigest();key='|'.join((qf,source,str(identifier)))
        rows=_read(self.search);rows[key]={'key':key,'query':query,'query_fingerprint':qf,
            'source':source,'identifier':str(identifier),'rating':rating,
            'updated_at':datetime.now(timezone.utc).isoformat()};_write(self.search,rows);return rows[key]
