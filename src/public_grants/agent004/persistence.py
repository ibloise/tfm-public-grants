"""Memoria conversacional atómica con artefactos independientes por resultado."""
from __future__ import annotations
from datetime import datetime,timezone
import json,os,re,tempfile,uuid,fcntl
from contextlib import contextmanager
from pathlib import Path

_ID=re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$')
def now():return datetime.now(timezone.utc).isoformat()
def fingerprint(value):return __import__('hashlib').sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def semantic_profile(value):
    """Datos funcionales del perfil; excluye procedencia y marcas temporales."""
    facts=value.get('facts',{}) if isinstance(value,dict) else {}
    return {key:{'value':item.get('value'),'certainty':item.get('certainty','explicit')}
        for key,item in sorted(facts.items()) if isinstance(item,dict) and item.get('certainty','explicit')=='explicit'}

def profile_fingerprint(value):return fingerprint(semantic_profile(value))

class ConversationStore:
    def __init__(self,root='reports/agent-004'):
        self.root=Path(root).resolve();self.conversations=self.root/'conversations'
    def path(self,conversation_id):
        if not isinstance(conversation_id,str) or not _ID.fullmatch(conversation_id):raise ValueError('conversation_id no válido.')
        return self.conversations/conversation_id
    @contextmanager
    def lock(self,conversation_id):
        folder=self.path(conversation_id);folder.mkdir(parents=True,exist_ok=True)
        with (folder/'.turn.lock').open('a',encoding='utf-8') as stream:
            try:fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:raise RuntimeError('Ya hay un turno ejecutándose en esta conversación.') from exc
            try:yield
            finally:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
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
            'recovered_calls':[],'recommended_calls':[],'selected_calls':[],'evaluated_calls':[],
            'results':[],'turns':[],'pending_questions':[],'turn_status':'idle',
            'reference_registry':{'calls':{},'evidence':{}}}
        self._atomic(folder/'conversation.json',data);return data
    def load(self,conversation_id):
        data=self._read(self.path(conversation_id)/'conversation.json')
        if data is None:raise FileNotFoundError(f'No existe la conversación {conversation_id}.')
        return data
    def save(self,conversation_id,data):data['updated_at']=now();self._atomic(self.path(conversation_id)/'conversation.json',data)
    def append_message(self,conversation_id,role,content):
        data=self.load(conversation_id);msg={'message_id':uuid.uuid4().hex,'role':role,'content':content,'at':now()}
        data['messages'].append(msg);self.save(conversation_id,data);return msg
    def save_result(self,conversation_id,kind,artifact,summary,*,profile_version=None,profile_fingerprint=None,turn_id=None):
        data=self.load(conversation_id);result_id='R'+uuid.uuid4().hex[:12]
        artifact_path=self.path(conversation_id)/'results'/f'{result_id}.json';self._atomic(artifact_path,artifact)
        ref={'result_id':result_id,'kind':kind,'summary':summary,'artifact_file':artifact_path.name,
            'profile_version':profile_version,'profile_fingerprint':profile_fingerprint,'turn_id':turn_id,'created_at':now()}
        data['results'].append(ref);self.save(conversation_id,data);return ref
    def call_reference(self,conversation_id,source,call_id):
        data=self.load(conversation_id);registry=data.setdefault('reference_registry',{'calls':{},'evidence':{}})
        calls=registry.setdefault('calls',{});key=f'{source}\0{call_id}'
        for ref_id,item in calls.items():
            if item.get('key')==key:return ref_id
        ref_id=f'C{len(calls)+1:03d}'
        calls[ref_id]={'key':key,'source':source,'call_id':str(call_id),'result_ids':[]}
        self.save(conversation_id,data);return ref_id
    def evidence_reference(self,conversation_id,evaluation_id,evidence_id,result_id):
        data=self.load(conversation_id);registry=data.setdefault('reference_registry',{'calls':{},'evidence':{}})
        evidence=registry.setdefault('evidence',{});key=f'{evaluation_id}\0{evidence_id}'
        for ref_id,item in evidence.items():
            if item.get('key')==key:
                if result_id not in item.setdefault('result_ids',[]):item['result_ids'].append(result_id)
                self.save(conversation_id,data);return ref_id
        ref_id=f'E{len(evidence)+1:03d}'
        evidence[ref_id]={'key':key,'evaluation_id':evaluation_id,'evidence_id':evidence_id,
            'result_ids':[result_id]}
        self.save(conversation_id,data);return ref_id
    def link_call_reference_result(self,conversation_id,ref_id,result_id):
        data=self.load(conversation_id);item=data.get('reference_registry',{}).get('calls',{}).get(ref_id)
        if not item:raise KeyError(f'Referencia conversacional inexistente: {ref_id}')
        if result_id not in item.setdefault('result_ids',[]):item['result_ids'].append(result_id)
        self.save(conversation_id,data)
    def reference(self,conversation_id,ref_id):
        registry=self.load(conversation_id).get('reference_registry',{})
        for kind in ('calls','evidence'):
            if ref_id in registry.get(kind,{}):return {'kind':kind[:-1],**registry[kind][ref_id]}
        raise KeyError(f'Referencia conversacional inexistente: {ref_id}')
    def result(self,conversation_id,result_id):
        data=self.load(conversation_id);ref=next((x for x in data['results'] if x['result_id']==result_id),None)
        if not ref:raise KeyError(f'El resultado {result_id} no pertenece a esta conversación.')
        return ref,self._read(self.path(conversation_id)/'results'/ref['artifact_file'])
    def append_event(self,conversation_id,event):
        path=self.path(conversation_id)/'events.jsonl';path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps({'at':now(),**event},ensure_ascii=False)+'\n');stream.flush();os.fsync(stream.fileno())
    def append_log(self,conversation_id,turn_id,iteration,value):
        """Conserva cada registro técnico/funcional sin sobrescribir la métrica de inferencia."""
        folder=self.path(conversation_id)/'logs';folder.mkdir(parents=True,exist_ok=True)
        name='actions.jsonl' if 'action' in value else 'inference.jsonl'
        with (folder/name).open('a',encoding='utf-8') as stream:
            stream.write(json.dumps({'turn_id':turn_id,'iteration':iteration,'at':now(),**value},ensure_ascii=False)+'\n')
            stream.flush();os.fsync(stream.fileno())
    def list(self):
        if not self.conversations.is_dir():return []
        return [v for p in self.conversations.iterdir() if p.is_dir() for v in [self._read(p/'conversation.json')] if v]
