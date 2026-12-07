"""Persistencia incremental ligera de AGENT-003 en archivos JSON."""
from __future__ import annotations
import json, os, tempfile
from pathlib import Path

class Agent003Store:
    def __init__(self, root='reports/agent-003'):
        self.root=Path(root).resolve(); self.root.mkdir(parents=True,exist_ok=True)
    def _atomic(self,path,value):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=path.name+'.',suffix='.tmp')
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                json.dump(value,f,ensure_ascii=False,indent=2,sort_keys=True);f.write('\n');f.flush();os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
    @staticmethod
    def _read(path,default=None):
        try:return json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError,ValueError):return default
    @staticmethod
    def _lines(path):
        try:return [json.loads(x) for x in Path(path).read_text(encoding='utf-8').splitlines() if x.strip()]
        except OSError:return []
    def verification_path(self,evaluation_id):return self.root/'evaluations'/evaluation_id/'verifications.json'
    def assessment_path(self,assessment_id):return self.root/'assessments'/assessment_id
    def verifications(self,evaluation_id):return self._read(self.verification_path(evaluation_id),{'items':[]})['items']
    def save_verifications(self,evaluation_id,items):self._atomic(self.verification_path(evaluation_id),{'items':items})
    def followup_path(self,evaluation_id):return self.root/'evaluations'/evaluation_id/'followup.json'
    def followup(self,evaluation_id):return self._read(self.followup_path(evaluation_id))
    def save_followup(self,evaluation_id,value):self._atomic(self.followup_path(evaluation_id),value)
    def overlay_path(self,evaluation_id):return self.root/'evaluations'/evaluation_id/'inventory-overlay.json'
    def overlay(self,evaluation_id):return self._read(self.overlay_path(evaluation_id),{'findings':[],'contradictions':[]})
    def save_overlay(self,evaluation_id,value):self._atomic(self.overlay_path(evaluation_id),value)
    def list_verifications(self):
        folder=self.root/'evaluations';rows=[]
        if folder.is_dir():
            for path in folder.glob('*/verifications.json'):
                value=self._read(path,{'items':[]});rows.append({'evaluation_id':path.parent.name,**value})
        return rows
    def list_followups(self):
        folder=self.root/'evaluations';rows=[]
        if folder.is_dir():
            for path in folder.glob('*/followup.json'):
                value=self._read(path)
                if value:rows.append(value)
        return rows
    def assessment(self,assessment_id):return self._read(self.assessment_path(assessment_id)/'assessment.json')
    def save_assessment(self,assessment_id,value):self._atomic(self.assessment_path(assessment_id)/'assessment.json',value)
    def list_assessments(self):
        folder=self.root/'assessments'
        return [v for p in folder.iterdir() if p.is_dir() for v in [self._read(p/'assessment.json')] if v] if folder.is_dir() else []
