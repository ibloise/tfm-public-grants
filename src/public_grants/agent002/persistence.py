"""Persistencia incremental de evaluaciones AGENT-002 en archivos locales."""
from __future__ import annotations
import json,os,re,tempfile
from pathlib import Path

_ID=re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$')


class EvaluationStore:
    def __init__(self,root='reports/agent-002'):
        self.root=Path(root).resolve();self.evaluations=self.root/'evaluations'

    def path(self,evaluation_id):
        if not isinstance(evaluation_id,str) or not _ID.fullmatch(evaluation_id) or evaluation_id in {'.','..'}:
            raise ValueError('evaluation_id contiene caracteres no admitidos.')
        return self.evaluations/evaluation_id

    @staticmethod
    def _read(path,default=None):
        try:return json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError,ValueError):return default

    @staticmethod
    def _atomic(path,value):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        fd,temp=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as stream:
                json.dump(value,stream,ensure_ascii=False,sort_keys=True,indent=2,default=str)
                stream.write('\n');stream.flush();os.fsync(stream.fileno())
            os.replace(temp,path)
        finally:
            if os.path.exists(temp):os.unlink(temp)

    @staticmethod
    def append(path,value):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(value,ensure_ascii=False,sort_keys=True,default=str)+'\n')
            stream.flush();os.fsync(stream.fileno())

    @staticmethod
    def read_lines(path):
        path=Path(path)
        if not path.is_file():return []
        rows=[]
        for line in path.read_text(encoding='utf-8').splitlines():
            try:rows.append(json.loads(line))
            except ValueError:continue
        return rows

    def create(self,evaluation_id,manifest,memory):
        path=self.path(evaluation_id)
        if path.exists():raise FileExistsError(f'La evaluación ya existe: {evaluation_id}')
        path.mkdir(parents=True)
        (path/'logs').mkdir()
        self._atomic(path/'evaluation.json',manifest)
        self._atomic(path/'memory.json',memory)
        return path

    def manifest(self,evaluation_id):
        path=self.path(evaluation_id)/'evaluation.json';value=self._read(path)
        if value is None:raise FileNotFoundError(f'No existe la evaluación {evaluation_id}.')
        return value

    def memory(self,evaluation_id):
        path=self.path(evaluation_id)/'memory.json';value=self._read(path)
        if value is None:raise FileNotFoundError(f'No existe la memoria de {evaluation_id}.')
        return value

    def save_manifest(self,evaluation_id,value):self._atomic(self.path(evaluation_id)/'evaluation.json',value)
    def save_memory(self,evaluation_id,value):self._atomic(self.path(evaluation_id)/'memory.json',value)
    def append_action(self,evaluation_id,value):
        path=self.path(evaluation_id)/'actions.jsonl'
        iteration=value.get('iteration')
        if iteration is not None:
            existing=[row for row in self.read_lines(path) if row.get('iteration')==iteration]
            if existing:
                if existing[0]==value:return
                raise ValueError(f'Ya existe una acción diferente para la iteración {iteration}.')
        self.append(path,value)
    def append_evidence(self,evaluation_id,value):self.append(self.path(evaluation_id)/'evidence.jsonl',value)
    def append_log(self,evaluation_id,iteration,value):
        path=self.path(evaluation_id)/'logs'/f'iteration-{iteration:04d}.json'
        if path.exists():
            previous=self._read(path)
            if previous==value:return
            raise FileExistsError(f'El log de iteración {iteration} ya existe y no se sobrescribe.')
        self._atomic(path,value)
    def actions(self,evaluation_id):return self.read_lines(self.path(evaluation_id)/'actions.jsonl')
    def evidences(self,evaluation_id):return self.read_lines(self.path(evaluation_id)/'evidence.jsonl')
    def save_result(self,evaluation_id,value):self._atomic(self.path(evaluation_id)/'result.json',value)
    def result(self,evaluation_id):return self._read(self.path(evaluation_id)/'result.json')

    def list(self):
        if not self.evaluations.is_dir():return []
        rows=[]
        for path in sorted(self.evaluations.iterdir()):
            if not path.is_dir():continue
            manifest=self._read(path/'evaluation.json')
            if manifest:rows.append(manifest)
        return sorted(rows,key=lambda x:x.get('created_at',''),reverse=True)
