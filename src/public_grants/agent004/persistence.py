"""Memoria conversacional atómica con artefactos independientes por resultado."""
from __future__ import annotations
from datetime import datetime,timezone
import json,os,re,tempfile,uuid
from pathlib import Path

_ID=re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$')
def now():return datetime.now(timezone.utc).isoformat()
def fingerprint(value):return __import__('hashlib').sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

class ConversationStore:
    def __init__(self,root='reports/agent-004'):
        self.root=Path(root).resolve();self.conversations=self.root/'conversations'
    def path(self,conversation_id):
        if not isinstance(conversation_id,str) or not _ID.fullmatch(conversation_id):raise ValueError('conversation_id no válido.')
        return self.conversations/conversation_id
    @staticmethod
    def _atomic(path,value):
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
    def create(self,conversation_id=None):
        conversation_id=conversation_id or uuid.uuid4().hex
        folder=self.path(conversation_id)
        if folder.exists():raise FileExistsError(conversation_id)
        folder.mkdir(parents=True);(folder/'results').mkdir();(folder/'logs').mkdir()
        data={'conversation_id':conversation_id,'created_at':now(),'updated_at':now(),
            'messages':[],'profile':{'version':0,'facts':{}},'profile_history':[],
            'selected_calls':[],'results':[],'pending_questions':[],'turn_status':'idle'}
        self._atomic(folder/'conversation.json',data);return data
    def load(self,conversation_id):
        data=self._read(self.path(conversation_id)/'conversation.json')
        if data is None:raise FileNotFoundError(f'No existe la conversación {conversation_id}.')
        return data
    def save(self,conversation_id,data):data['updated_at']=now();self._atomic(self.path(conversation_id)/'conversation.json',data)
    def append_message(self,conversation_id,role,content):
        data=self.load(conversation_id);msg={'message_id':uuid.uuid4().hex,'role':role,'content':content,'at':now()}
        data['messages'].append(msg);self.save(conversation_id,data);return msg
    def save_result(self,conversation_id,kind,artifact,summary,*,profile_version=None,profile_fingerprint=None):
        data=self.load(conversation_id);result_id='R'+uuid.uuid4().hex[:12]
        artifact_path=self.path(conversation_id)/'results'/f'{result_id}.json';self._atomic(artifact_path,artifact)
        ref={'result_id':result_id,'kind':kind,'summary':summary,'artifact_file':artifact_path.name,
            'profile_version':profile_version,'profile_fingerprint':profile_fingerprint,'created_at':now()}
        data['results'].append(ref);self.save(conversation_id,data);return ref
    def result(self,conversation_id,result_id):
        data=self.load(conversation_id);ref=next((x for x in data['results'] if x['result_id']==result_id),None)
        if not ref:raise KeyError(f'El resultado {result_id} no pertenece a esta conversación.')
        return ref,self._read(self.path(conversation_id)/'results'/ref['artifact_file'])
    def append_event(self,conversation_id,event):
        path=self.path(conversation_id)/'events.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps({'at':now(),**event},ensure_ascii=False)+'\n');stream.flush();os.fsync(stream.fileno())
    def append_log(self,conversation_id,turn_id,iteration,value):
        self._atomic(self.path(conversation_id)/'logs'/f'{turn_id}-{iteration:03d}.json',value)
    def list(self):
        if not self.conversations.is_dir():return []
        return [v for p in self.conversations.iterdir() if p.is_dir() for v in [self._read(p/'conversation.json')] if v]
