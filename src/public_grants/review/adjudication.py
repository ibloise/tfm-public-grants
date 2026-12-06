"""Persistencia atómica de adjudicaciones humanas en JSONL independiente."""
from __future__ import annotations
import json, os, tempfile
from datetime import datetime, timezone
from pathlib import Path

class AdjudicationStore:
    def __init__(self,path): self.path=Path(path)
    def load(self):
        rows={}
        if self.path.is_file():
            for line in self.path.read_text(encoding='utf-8').splitlines():
                if not line.strip(): continue
                try:
                    row=json.loads(line); rows[row['candidate_id']]=row
                except (ValueError,KeyError,TypeError): continue
        return rows
    def save(self, candidate_id, fingerprint, case_id, adjudication, scope, *, consulted_astra=False, consulted_extra=False):
        rows=self.load(); now=datetime.now(timezone.utc).isoformat()
        history=rows.get(candidate_id,{}).get('history',[])
        if candidate_id in rows: history=[*history, {k:v for k,v in rows[candidate_id].items() if k!='history'}]
        rows[candidate_id]={'candidate_id':candidate_id,'fingerprint':fingerprint,'case_id':case_id,
            'adjudication':adjudication,'documentary_scope':scope,'consulted_astra':consulted_astra,
            'consulted_additional_documents':consulted_extra,'updated_at':now,'history':history}
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix=self.path.name+'.',suffix='.tmp',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                for key in sorted(rows): f.write(json.dumps(rows[key],ensure_ascii=False,sort_keys=True)+'\n')
                f.flush(); os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        return rows[candidate_id]
