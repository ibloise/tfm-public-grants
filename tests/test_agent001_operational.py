import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from public_grants.agent001.classification import (
    CallClassificationStore, CallRepository, build_call_context, validate_characterization,
)
from public_grants.llm import SyntheticProvider
from public_grants.rag.embeddings import SentenceTransformerProvider

ROOT=Path(__file__).resolve().parents[1]


def load_script(name,path):
    spec=importlib.util.spec_from_file_location(name,ROOT/'scripts'/path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def make_corpus(path,count=1):
    path.mkdir();db=sqlite3.connect(path/'index.sqlite3')
    db.executescript('''CREATE TABLE calls(source TEXT,source_id TEXT,acquisition_status TEXT,PRIMARY KEY(source,source_id));
      CREATE TABLE captures(id TEXT PRIMARY KEY,source TEXT,source_id TEXT,captured_at TEXT,raw_json TEXT,status TEXT,manifest_json TEXT);''')
    for i in range(count):
        ident=f'C-{i+1}';title=f'Call {i+1}'
        raw={'results':[{'identifier':ident,'title':title,'summary':'Funding for clean energy projects.',
            'metadata':{'identifier':[ident],'title':[title],'summary':['Funding for clean energy projects.']}}]}
        db.execute('INSERT INTO calls VALUES(?,?,?)',('sedia',ident,'acquired'))
        db.execute('INSERT INTO captures VALUES(?,?,?,?,?,?,?)',(f'cap-{i}','sedia',ident,'2026-01-01',json.dumps(raw),'completed','{}'))
    db.commit();db.close();return path


def make_pilot(agent,corpus,output,count):
    repo=CallRepository(corpus);calls=repo.calls()[:count];items=[]
    for call in calls:
        full=repo.get(call['source'],call['identifier']);prepared=build_call_context(full,repo)
        filename=f"{call['identifier']}.json";agent._write(output/'contexts'/filename,{
            'context':prepared['context'],'fingerprint':prepared['fingerprint'],'references':prepared['references']})
        items.append({'source':call['source'],'identifier':call['identifier'],'title':call['title'],
            'context_fingerprint':prepared['fingerprint'],'context_path':f'contexts/{filename}'})
    agent._write(agent._pilot_path(output),{'classifier_version':agent.CLASSIFIER_VERSION,'calls':items,'sample_count':len(items)})


def args(corpus,output,*,limit=20,retry=False,dry_run=False):
    return SimpleNamespace(corpus=str(corpus),output=str(output),model='qwen',limit=limit,
        retry_errors=retry,dry_run=dry_run)


def test_existing_experiment_initializer_reloads_incompatible_context(monkeypatch):
    sys.path.insert(0,str(ROOT/'scripts'))
    exp2=__import__('exp_002_lite')
    class Provider:
        loaded={'name':'qwen3.5:9b','processor':'100% GPU','context_length':4096,'digest':'digest-1'}
        def _loaded_model_status(self,model):return dict(self.loaded)
        def _model_identity(self,model):return {'digest':'digest-1'}
    provider=Provider();calls=[]
    monkeypatch.setitem(sys.modules,'run_lite',SimpleNamespace(warm_local_model=lambda model:(
        calls.append(model),provider.loaded.update(context_length=8192))))
    identity=exp2._ensure_local_model_loaded('qwen3.5:9b',provider)
    assert calls==['qwen3.5:9b']
    assert identity['context_length']==8192 and identity['digest']=='digest-1'


def test_classifier_does_not_initialize_when_nothing_is_pending(tmp_path,monkeypatch,capsys):
    agent=load_script('agent001_no_pending','agent_001.py');corpus=make_corpus(tmp_path/'corpus')
    output=tmp_path/'out';make_pilot(agent,corpus,output,1)
    repo=CallRepository(corpus);call=repo.get('sedia','C-1');store=CallClassificationStore(corpus);store.ensure_schema()
    item=json.loads((output/'pilot.json').read_text())['calls'][0]
    prepared=agent._prepared_for(output,item)
    store.save(call=call,model='qwen',context_fp=prepared['fingerprint'],status='completed',
        characterization={'summary':'completed'})
    monkeypatch.setattr(agent,'_initialize_local_model',lambda *_:pytest.fail('No debe inicializar'))
    assert agent.classify(args(corpus,output))==0
    assert 'no hay casos pendientes' in capsys.readouterr().out


def test_global_initialization_error_returns_nonzero_before_any_request(tmp_path,monkeypatch,capsys):
    agent=load_script('agent001_init_failure','agent_001.py');corpus=make_corpus(tmp_path/'corpus')
    output=tmp_path/'out';make_pilot(agent,corpus,output,1)
    provider=SyntheticProvider();monkeypatch.setattr(agent,'OllamaProvider',lambda:provider)
    monkeypatch.setattr(agent,'_initialize_local_model',lambda *_:(_ for _ in ()).throw(RuntimeError('GPU/context unavailable')))
    assert agent.classify(args(corpus,output,retry=True))==1
    assert provider.requests==[]
    assert 'GPU/context unavailable' in capsys.readouterr().err


def test_retry_errors_preserves_old_attempt_and_initializes_once(tmp_path,monkeypatch,capsys):
    agent=load_script('agent001_retry','agent_001.py');corpus=make_corpus(tmp_path/'corpus')
    output=tmp_path/'out';make_pilot(agent,corpus,output,1)
    repo=CallRepository(corpus);call=repo.get('sedia','C-1');store=CallClassificationStore(corpus);store.ensure_schema()
    item=json.loads((output/'pilot.json').read_text())['calls'][0];prepared=agent._prepared_for(output,item)
    store.save(call=call,model='qwen',context_fp=prepared['fingerprint'],status='failed',error='{"type":"old","message":"old failure"}')
    provider=SyntheticProvider(validate_characterization({'summary':'Energy','topics':[],'sectors':[],
        'activities':[],'target_entities':[],'geographic_scope':[],'participation_mode':'unknown','funding_type':'unknown'}))
    monkeypatch.setattr(agent,'OllamaProvider',lambda:provider);initialized=[]
    monkeypatch.setattr(agent,'_initialize_local_model',lambda model,p:(initialized.append((model,p)) or {
        'model':model,'digest':'fixture','processor':'100% GPU','context_length':8192}))
    assert agent.classify(args(corpus,output,retry=True))==0
    assert len(initialized)==1 and len(provider.requests)==1
    assert len(store.rows('sedia','C-1'))==2
    assert 'Clasificación completada' in capsys.readouterr().out


def test_runner_stops_after_three_operational_errors_and_returns_failure(tmp_path,monkeypatch,capsys):
    agent=load_script('agent001_three_errors','agent_001.py');corpus=make_corpus(tmp_path/'corpus',count=4)
    output=tmp_path/'out';make_pilot(agent,corpus,output,4)
    provider=SyntheticProvider(error={'type':'connection_error','message':'synthetic outage'})
    monkeypatch.setattr(agent,'OllamaProvider',lambda:provider);initialized=[]
    monkeypatch.setattr(agent,'_initialize_local_model',lambda model,p:(initialized.append(model) or {
        'model':model,'digest':'fixture','processor':'100% GPU','context_length':8192}))
    result=agent.classify(args(corpus,output,retry=True))
    output_text=capsys.readouterr()
    assert result==1 and len(initialized)==1 and len(provider.requests)==3
    assert output_text.err.count('tres errores operativos')==1
    assert output_text.out.count('connection_error · synthetic outage')==3
    assert len(CallClassificationStore(corpus).rows())==3


def test_index_includes_enriched_profile_with_original_fallback(tmp_path,monkeypatch,capsys):
    agent=load_script('agent001_partial_index','agent_001.py');corpus=make_corpus(tmp_path/'corpus',count=2)
    output=tmp_path/'out';make_pilot(agent,corpus,output,2)
    repo=CallRepository(corpus);store=CallClassificationStore(corpus);store.ensure_schema()
    item=json.loads((output/'pilot.json').read_text())['calls'][0]
    call=repo.get(item['source'],item['identifier']);prepared=agent._prepared_for(output,item)
    store.save(call=call,model='qwen',context_fp=prepared['fingerprint'],status='completed',
        characterization=validate_characterization({'summary':'Energy','topics':[],'sectors':[],
        'activities':[],'target_entities':[],'geographic_scope':[],'participation_mode':'unknown','funding_type':'unknown'}))
    from public_grants.rag.embeddings import DeterministicEmbeddingProvider
    monkeypatch.setattr(agent,'_embedding_provider',lambda _:DeterministicEmbeddingProvider(dimensions=8))
    assert agent.build_index(SimpleNamespace(corpus=str(corpus),output=str(output),dry_run=False)) is None
    profiles={row['profile'] for row in agent.CallSearchIndex(corpus).profiles()}
    assert profiles=={'baseline:operational-v1','enriched:qwen:operational-v1'}
    with sqlite3.connect(corpus/'call-search.sqlite3') as db:
        kinds=dict(db.execute('SELECT source_id,representation_kind FROM call_search_documents WHERE profile=?',
            ('enriched:qwen:operational-v1',)).fetchall())
    assert set(kinds.values())=={'original','classification'}


def test_window_mean_chunks_long_text_without_truncating():
    class Tokenizer:
        def encode(self,text,add_special_tokens=True):
            values=[ord(char) for char in text]
            return ([1]+values+[2]) if add_special_tokens else values
        def decode(self,ids,skip_special_tokens=True,clean_up_tokenization_spaces=False):return ''.join(chr(x) for x in ids if x not in (1,2))
        def num_special_tokens_to_add(self,pair=False):return 2
    class Model:
        def __init__(self,tok):self.tokenizer=tok;self.max_seq_length=512;self.lengths=[]
        def encode(self,texts,**kwargs):
            self.lengths=[len(tokenizer.encode(text)) for text in texts]
            return [[1.,0.,0.] for _ in texts]
    tokenizer=Tokenizer();provider=SentenceTransformerProvider.__new__(SentenceTransformerProvider)
    provider.tokenizer=tokenizer;provider.model=Model(tokenizer);provider.dimensions=3
    provider.max_sequence_length=512;provider.length_policy='window_mean';provider.document_prefix='passage: '
    provider.query_prefix='query: ';provider.batch_size=32;provider.last_document_stats=[];provider.last_query_stats=[]
    vectors=provider.embed_documents(['x'*1800])
    assert vectors.shape==(1,3)
    assert len(provider.model.lengths)>1 and max(provider.model.lengths)<=512
    stats=provider.last_document_stats[0]
    assert stats['token_count']>512 and stats['window_count']>1 and stats['truncated']==0
