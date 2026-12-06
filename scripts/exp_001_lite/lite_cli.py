"""Interfaz operativa de EXP-001-LITE; reutiliza las funciones de run_lite."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
import csv
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time
import traceback

import httpx
sys.path.insert(0,str(Path(__file__).resolve().parent))
import run_lite as rl

MODELS = tuple(rl.MODELS)
RETRIEVERS = ('bm25', 'e5', 'rrf')
VERIFY_CONFIGS = (('qwen','ministral'),('qwen','luna'),('ministral','qwen'),
                  ('ministral','luna'),('luna','qwen'))


def _read(path):
    path=Path(path)
    if not path.exists(): return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def _write_atomic(path, value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n',encoding='utf-8')
    os.replace(temp,path)


def _append_jsonl(path, value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a',encoding='utf-8') as stream:
        stream.write(json.dumps(value,ensure_ascii=False,sort_keys=True)+'\n')
        stream.flush(); os.fsync(stream.fileno())


def _digest(value):
    return hashlib.sha256(rl.canonical(value).encode()).hexdigest()


@contextmanager
def _runner_lock(output):
    path=Path(output)/'.lite-runner.lock'
    Path(output).mkdir(parents=True,exist_ok=True)
    stream=path.open('a+')
    try:
        try: fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as exc: raise RuntimeError('Ya hay otra instancia de EXP-001-LITE escribiendo resultados.') from exc
        stream.seek(0);stream.truncate();stream.write(f'pid={os.getpid()}\n');stream.flush()
        yield
    finally:
        try: fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
        finally: stream.close()


def _defaults(parser):
    parser.add_argument('--config',type=Path,default=rl.ROOT/'reports/exp-001-lite/experiment_config.json')
    parser.add_argument('--sample',type=Path,default=rl.ROOT/'reports/exp-001-lite/sample.jsonl')
    parser.add_argument('--sample-id',action='append',help='Limita la operación a este sample_id; se puede repetir.')
    parser.add_argument('--output',type=Path,default=rl.ROOT/'reports/exp-001-lite')
    parser.add_argument('--corpus',type=Path,default=rl.ROOT/'corpus_exp001')
    parser.add_argument('--limit',type=int)
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--retry-errors',action='store_true')
    parser.add_argument('--retry-schema-rejections',action='store_true',
        help='Reintenta solo rechazos invalid_json_schema de los tres campos afectados, con máximo dos intentos nuevos.')
    parser.add_argument('--verbose',action='store_true')
    return parser


def make_parser():
    parser=argparse.ArgumentParser(description='Ejecución reanudable de EXP-001-LITE.')
    commands=parser.add_subparsers(dest='command',required=True)
    for name in ('status','check','selection','compare','report'):
        sub=commands.add_parser(name);_defaults(sub)
    check=commands.choices['check']
    check.add_argument('--gpu',action='store_true');check.add_argument('--ollama',action='store_true')
    check.add_argument('--codex',action='store_true');check.add_argument('--indexes',action='store_true')
    check.add_argument('--smoke',action='store_true',help='Ejecuta una inferencia mínima de prueba.')
    retrieval=_defaults(commands.add_parser('retrieval'))
    retrieval.add_argument('--retriever',choices=(*RETRIEVERS,'all'),required=True)
    extraction=_defaults(commands.add_parser('extraction'))
    extraction.add_argument('--model',choices=MODELS,required=True)
    oracle=_defaults(commands.add_parser('oracle'));oracle.add_argument('--model',choices=MODELS,required=True)
    verify=_defaults(commands.add_parser('verification'))
    verify.add_argument('--extractor',choices=MODELS);verify.add_argument('--verifier',choices=MODELS)
    verify.add_argument('--all',action='store_true')
    run=_defaults(commands.add_parser('run'))
    run.add_argument('--models',default=','.join(MODELS),help='Lista separada por comas.')
    run.add_argument('--retrievers',default='all')
    run.add_argument('--stages',default='retrieval,selection,extraction,oracle,verification,compare,report')
    return parser


def _selected_rows(args, subsample=None):
    rows=[r for r in _read(args.sample) if r.get('sample_role')=='primary']
    if subsample: rows=[r for r in rows if r.get('subsamples',{}).get(subsample)]
    sample_ids=getattr(args,'sample_id',None)
    if sample_ids: rows=[r for r in rows if r.get('sample_id') in set(sample_ids)]
    return rows


def _model_definition(args,key):
    config=json.loads(args.config.read_text(encoding='utf-8'))
    definition=config.get('models',{}).get(key)
    if not definition: raise ValueError(f'No existe la configuración del modelo {key!r}.')
    return definition


def _retrieval_records(args):
    return _read(args.output/'retrieval_results.jsonl')


def _resolved_model_run(args, sample_id, model_key, context, field_id=None):
    paths=list((args.output/'runs/extract'/sample_id).glob(f'{context}-{model_key}-*.json'))
    expected={'sample_id':sample_id}
    if field_id: expected['field_id']=field_id
    resolution=rl.resolve_experiment_result(paths,context=context,expected=expected)
    if resolution.status=='identity_conflict':
        return None, {'status':'identity_conflict','identity_incident':resolution.incident,
            'candidate_artifacts':list(resolution.candidates)}
    return (Path(resolution.artifact),resolution.record) if resolution.record else (None,None)


def _latest_successful_retrieval(args, retriever):
    latest={}
    for row in _retrieval_records(args):
        if row.get('retriever')==retriever and row.get('status')=='completed':
            latest[row['sample_id']]=row
    return latest


def _error_category(exc):
    message=str(exc).lower()
    if any(x in message for x in ('cuda','gpu','driver','nvidia')): return 'gpu_unavailable'
    if any(x in message for x in ('connect','timeout','network','routing','quota','429')): return 'error_recoverable'
    if any(x in message for x in ('ollama','codex','model not found','not found')): return 'dependency_unavailable'
    return 'error_definitive'


def _gpu_check():
    result={'nvidia_smi':False,'driver_communication':False,'cuda_available':False,'gpu_name':None,
            'memory_total_mib':None,'memory_free_mib':None,'error':None}
    command=shutil.which('nvidia-smi')
    if command:
        result['nvidia_smi']=True
        try:
            run=subprocess.run([command,'--query-gpu=name,memory.total,memory.free','--format=csv,noheader,nounits'],
                capture_output=True,text=True,timeout=10,check=True)
            parts=[x.strip() for x in run.stdout.splitlines()[0].split(',')]
            result.update(driver_communication=True,gpu_name=parts[0],memory_total_mib=int(parts[1]),memory_free_mib=int(parts[2]))
        except (subprocess.SubprocessError,OSError,ValueError,IndexError) as exc: result['error']=str(exc)
    else: result['error']='nvidia-smi no está instalado.'
    try:
        import torch
        result['cuda_available']=bool(torch.cuda.is_available())
        if result['cuda_available']:
            result['torch_gpu_name']=torch.cuda.get_device_name(0)
            result['torch_memory_free_mib']=int(torch.cuda.mem_get_info(0)[0]//(1024*1024))
    except Exception as exc: result['torch_error']=str(exc)
    return result


def _check_ollama(args, smoke=False):
    result={'service':False,'models':{},'error':None}
    try:
        response=httpx.get('http://127.0.0.1:11434/api/tags',timeout=5);response.raise_for_status()
        result['service']=True;available={x.get('name'):x for x in response.json().get('models',[])}
        for key in ('qwen','ministral'):
            definition=_model_definition(args,key);name=definition['name'];item=available.get(name)
            result['models'][key]={'name':name,'available':item is not None,
                'digest_matches':bool(item and (not definition.get('digest') or item.get('digest')==definition.get('digest'))),
                'digest':item.get('digest') if item else None}
            if smoke and item:
                gpu=_gpu_check()
                if not gpu.get('cuda_available') or not gpu.get('driver_communication'):
                    result['models'][key]['smoke_inference']='blocked_gpu_not_confirmed'
                    continue
                try:
                    response=httpx.post('http://127.0.0.1:11434/api/generate',json={'model':name,'prompt':'Responde solo: 1',
                        'stream':False,'options':{'num_ctx':8192,'num_predict':1,'num_gpu':99,'temperature':0,'seed':42}},timeout=180)
                    response.raise_for_status()
                    ps=httpx.get('http://127.0.0.1:11434/api/ps',timeout=5);ps.raise_for_status()
                    loaded=next((x for x in ps.json().get('models',[]) if x.get('name')==name or x.get('model')==name),None)
                    result['models'][key]['smoke_inference']=bool(loaded and loaded.get('size_vram')==loaded.get('size') and loaded.get('context_length')==8192)
                    result['models'][key]['gpu_runtime_confirmed']=result['models'][key]['smoke_inference']
                except Exception as exc: result['models'][key]['smoke_error']=f'{type(exc).__name__}: {exc}'
    except Exception as exc: result['error']=f'{type(exc).__name__}: {exc}'
    return result


def _check_codex(args):
    command=shutil.which('codex');home=Path(os.environ.get('CODEX_HOME',Path.home()/'.codex')).expanduser()
    luna=_model_definition(args,'luna')
    parameters=luna.get('effective_parameters',{})
    result={'available':bool(command),'path':command,'version':None,'authenticated':bool((home/'auth.json').is_file() or os.environ.get('OPENAI_API_KEY')),
            'model':luna.get('name'),'reasoning_effort':luna.get('reasoning_effort'),'error':None,
            'expected_cli':luna.get('cli'),'version_matches':None,
            'isolation_configured':parameters.get('sandbox')=='read-only' and parameters.get('approval_policy')=='never'
                and parameters.get('ephemeral') is True and parameters.get('shell_tool') is False
                and parameters.get('ignore_user_config') is True and parameters.get('ignore_rules') is True
                and parameters.get('apps_mcp') is False and parameters.get('web_search')=='disabled'
                and parameters.get('session_policy')=='independent, no resume'}
    if command:
        try:
            version=subprocess.run([command,'--version'],capture_output=True,text=True,timeout=10,check=True)
            result['version']=(version.stdout or version.stderr).strip()
            result['version_matches']=not result['expected_cli'] or result['expected_cli'] in result['version']
        except Exception as exc: result['error']=f'{type(exc).__name__}: {exc}'
    return result


def _check_indexes(args):
    corpus=args.corpus; db=corpus/'rag/rag.sqlite3'; emb=corpus/'rag/embeddings.sqlite3'
    result={'corpus_exists':corpus.is_dir(),'rag_index_exists':db.is_file(),'embedding_index_exists':emb.is_file(),
            'chunk_count':None,'profile_id':rl.PROFILE,'embedding_rows':None,'synchronized':False,'error':None}
    try:
        import sqlite3
        if db.is_file():
            con=sqlite3.connect(f'file:{db.resolve()}?mode=ro',uri=True)
            result['chunk_count']=con.execute('select count(*) from chunks').fetchone()[0];con.close()
        if emb.is_file():
            con=sqlite3.connect(f'file:{emb.resolve()}?mode=ro',uri=True)
            result['embedding_rows']=con.execute('select count(*) from chunk_embeddings where profile_id=?',(rl.PROFILE,)).fetchone()[0]
            result['synchronized']=result['embedding_rows']==result['chunk_count'];con.close()
    except Exception as exc: result['error']=f'{type(exc).__name__}: {exc}'
    return result


def check_environment(args):
    results={}
    try:
        config=json.loads(args.config.read_text(encoding='utf-8'))
        rows=_selected_rows(args)
        results['general']={'config_exists':True,'config_id':config.get('experiment_id'),
            'sample_exists':args.sample.is_file(),'primary_pairs':len(rows),'expected_pairs':config.get('primary_pair_count',200),
            'manifest_exists':(args.output/'experiment_manifest.json').is_file(),
            'results_directory_exists':args.output.is_dir(),'results_writable':os.access(args.output if args.output.exists() else args.output.parent,os.W_OK),
            'corpus_exists':args.corpus.is_dir(),'dependencies':{module:importlib.util.find_spec(module) is not None
                for module in ('httpx','numpy','torch','sentence_transformers','pydantic')}}
    except Exception as exc: results['general']={'ok':False,'error':f'{type(exc).__name__}: {exc}'}
    selected=[getattr(args,'gpu',False),getattr(args,'ollama',False),getattr(args,'codex',False),getattr(args,'indexes',False)]
    if not any(selected):
        results['gpu']=_gpu_check();results['ollama']=_check_ollama(args,getattr(args,'smoke',False));results['codex']=_check_codex(args);results['indexes']=_check_indexes(args)
    else:
        if args.gpu: results['gpu']=_gpu_check()
        if args.ollama: results['ollama']=_check_ollama(args,args.smoke)
        if args.codex: results['codex']=_check_codex(args)
        if args.indexes: results['indexes']=_check_indexes(args)
    return results


def status_report(args):
    primary=_selected_rows(args);retrieval=_retrieval_records(args)
    operational=_read(args.output/'runs/operational_errors.jsonl')
    prior_summary={}
    try:prior_summary=json.loads((args.output/'execution_summary.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):pass
    stage={}
    for retriever in RETRIEVERS:
        rows=[r for r in retrieval if r.get('retriever')==retriever]
        complete={r['sample_id']:r for r in rows if r.get('status')=='completed'}
        errors=[r for r in rows if r.get('status','').startswith('error')]
        blockers=[r for r in operational if r.get('stage')=='retrieval' and r.get('retriever')==retriever]
        prior_blocked=any(('GPU' in str(item) or 'driver' in str(item).lower()) for item in prior_summary.get('blockers',[])) and retriever in {'e5','rrf'}
        stage[f'retrieval:{retriever}']={'expected':len(primary),'completed':len(complete),
            'pending':max(0,len(primary)-len(complete)-sum(r.get('status') in {'error_recoverable','gpu_unavailable','dependency_unavailable'} for r in errors)),
            'blocked':len(primary) if (blockers or prior_blocked) and not complete else 0,'valid':len(complete),'invalid':0,
            'recoverable_errors':sum(r.get('status')=='error_recoverable' for r in errors),
            'definitive_errors':sum(r.get('status')=='error_definitive' for r in errors),
            'not_evaluable':0,'elapsed_ms':sum((r.get('latency_ms') or r.get('wall_ms') or 0) for r in complete.values())}
    selection_rows=_read(args.output/'selection_results.jsonl');selected={}
    for row in selection_rows:
        if row.get('status')=='completed': selected[row['sample_id']]=row
    stage['selection']={'expected':len(primary),'completed':len(selected),'pending':len(primary)-len(selected),
        'blocked':sum(r.get('status')=='not_evaluable_rrf_unavailable' for r in selection_rows),
        'valid':len(selected),'invalid':0,'recoverable_errors':0,'definitive_errors':0,
        'not_evaluable':0,'elapsed_ms':0}
    oracle_plan={r['sample_id']:r for r in _read(args.output/'oracle_context_plan.jsonl')}
    oracle_not_eval=sum(oracle_plan.get(r['sample_id'],{}).get('status')=='no_evaluable' for r in _selected_rows(args,'oracle_context'))
    for context,expected in [('rag',len(primary)),('oracle',sum(bool(r.get('subsamples',{}).get('oracle_context')) for r in primary))]:
        for model in MODELS:
            matching={};counts=Counter()
            for sample_row in primary:
                is_oracle=bool(sample_row.get('subsamples',{}).get('oracle_context'))
                if context=='oracle' and (not is_oracle or oracle_plan.get(sample_row['sample_id'],{}).get('status')!='ready'):
                    continue
                _,run=_resolved_model_run(args,sample_row['sample_id'],model,context,sample_row['field_id'])
                if run is None: continue
                if run.get('status')=='identity_conflict':
                    counts['identity_conflict']+=1
                    continue
                matching[sample_row['sample_id']]=run
                counts[_execution_status(run)]+=1
            non_eval=oracle_not_eval if context=='oracle' else counts['not_evaluable']
            completed=counts['valid']+counts['invalid']+non_eval
            operational_errors=counts['recoverable']+counts['definitive']
            bundle_blocked=(sum(not (args.output/'bundles'/f"{r['sample_id']}.json").is_file() for r in primary)
                if context=='rag' else 0)
            stage[f'{context}:{model}']={'expected':expected,'completed':completed,
                'pending':max(0,expected-completed-operational_errors),
                'blocked':bundle_blocked if context=='rag' and not matching else 0,
                'valid':counts['valid'],'invalid':counts['invalid'],'recoverable_errors':counts['recoverable'],
                'definitive_errors':counts['definitive'],'not_evaluable':non_eval,
                'identity_conflicts':counts['identity_conflict'],
                'elapsed_ms':sum(_run_elapsed(r) for r in matching.values())}
    verification_files=list((args.output/'runs/verify').glob('*/*.json'))
    for extractor,verifier in VERIFY_CONFIGS:
        candidates=[]
        for path in verification_files:
            if not path.name.startswith(f'{extractor}-by-{verifier}-'): continue
            try: item=json.loads(path.read_text(encoding='utf-8'))
            except (OSError,ValueError): continue
            if item.get('reason')=='extractor_result_missing' or 'missing-extraction' in path.name: continue
            candidates.append(item)
        candidates=_unique_verification_records(candidates)
        states=Counter(item.get('status') for item in candidates.values())
        verification_expected=sum(bool(r.get('subsamples',{}).get('verification')) for r in primary)
        stage[f'verification:{extractor}->{verifier}']={'expected':verification_expected,
            'completed':sum(states[k] for k in ('completed','no_evaluable')),
            'pending':max(0,verification_expected-sum(states[k] for k in ('completed','no_evaluable',
                'error_recoverable','error_definitive','identity_conflict'))),
            'valid':states['completed'],'invalid':states['failed'],'recoverable_errors':states['error_recoverable'],
            'definitive_errors':states['error_definitive'],'not_evaluable':states['no_evaluable'],
            'identity_conflicts':states['identity_conflict'],'elapsed_ms':sum(
                (item.get('result',{}).get('provider') or {}).get('total_ms',0) for item in candidates.values())}
    return {'experiment_id':'EXP-001-LITE','primary_calls':len({r['call_id'] for r in primary}),
        'primary_pairs':len(primary),'stages':stage}


def _execution_status(run):
    if run.get('status')=='identity_conflict': return 'identity_conflict'
    if run.get('status')=='failed':
        candidate=rl.resolve_experiment_result([run])
        if candidate.has_response:
            outputs=run.get('outputs') or []
            return 'valid' if outputs and all(bool((o.get('validation') or {}).get('valid')) for o in outputs) else 'invalid'
        message=json.dumps(run.get('outputs',[]),ensure_ascii=False).lower()
        return 'recoverable' if any(x in message for x in ('timeout','connect','routing','quota','codex_cli_failed','provider_error')) else 'definitive'
    if run.get('status')=='not_evaluable': return 'not_evaluable'
    outputs=run.get('outputs') or []
    valid=bool(outputs) and all(bool((o.get('validation') or {}).get('valid')) for o in outputs)
    return 'valid' if valid else 'invalid'


def _run_elapsed(run):
    return sum(((o.get('provider') or {}).get('total_ms') or (o.get('provider') or {}).get('latency_ms') or 0)
        for o in run.get('outputs',[]))


def print_status(args):
    report=status_report(args)
    print('EXP-001-LITE | estado persistido')
    for name,value in report['stages'].items():
        pending=value['pending'];expected=value['expected']
        print(f"{name:28} {value['completed']:>3}/{expected:<3} pendientes={pending:<3} válidas={value['valid']:<3} "
              f"inválidas={value['invalid']:<3} errores_recuperables={value['recoverable_errors']:<3} "
              f"errores_definitivos={value['definitive_errors']:<3} bloqueados={value.get('blocked',0):<3} no_evaluable={value['not_evaluable']:<3} "
              f"tiempo={value['elapsed_ms']/1000:.1f}s")
    return 0


def _serialize_hit(hit, *, include_text=True):
    result={'rank':hit.rank,'chunk_id':hit.chunk_id,'document_id':hit.document_id,'score':hit.score,
        'score_order':hit.score_order,'retriever':hit.retriever,'page_start':hit.document_page_start,
        'page_end':hit.document_page_end,'occurrence_count':hit.occurrence_count,
        'occurrences_truncated':hit.occurrences_truncated,'occurrences':list(hit.occurrences),
        'locator':hit.locator,'representation_type':hit.representation_type,
        'representation_sha256':hit.representation_sha256,'document_language':hit.document_language,
        'retrieval_details':hit.retrieval_details}
    if include_text: result.update(text=hit.text,context_text=hit.context_text,block_type=hit.block_type)
    return result


def _reference_sets(args,row,mapping):
    related=[mapping[eid] for eid in row.get('evidence_ids',[]) if eid in mapping]
    def convert(item,level):
        return {'evidence_id':item['evidence_id'],'chunk_ids':item.get('chunk_ids',[]),
            'mode':'complementary' if item.get('match_type')=='partial_chunk_match' else 'alternative',
            'match_type':item.get('match_type')}
    strict=[m for m in related if m.get('document_available_by_hash') and m.get('match_type') in
        {'exact_chunk_match','normalized_chunk_match','multiple_chunk_match'}]
    extended=[m for m in related if m.get('document_available_by_hash') and m.get('chunk_ids')]
    return {'strict':[convert(m,'strict') for m in strict],
        'extended':[convert(m,'extended') for m in extended]}


def _retriever_objects(args,names):
    from public_grants.rag.retrieval import LexicalRetriever
    from public_grants.rag.embeddings import SentenceTransformerProvider
    from public_grants.rag.vector import VectorRetriever
    from public_grants.rag.hybrid import HybridRetriever,HybridConfig
    lexical=None;vector=None;retrievers={}
    if 'bm25' in names or 'rrf' in names: lexical=LexicalRetriever(args.corpus)
    if 'e5' in names or 'rrf' in names:
        config=json.loads(args.config.read_text(encoding='utf-8'))
        manifest=json.loads((args.output/'experiment_manifest.json').read_text(encoding='utf-8'))
        embedding=manifest.get('embedding',{})
        device=embedding.get('device','cuda')
        if device=='cuda':
            gpu=_gpu_check()
            if not gpu.get('cuda_available') or not gpu.get('driver_communication'):
                raise RuntimeError('GPU no confirmada: operación E5 configurada con device=cuda; no se usará CPU.')
            if 'RTX 3060' not in str(gpu.get('gpu_name') or gpu.get('torch_gpu_name')):
                raise RuntimeError(f"GPU distinta de la registrada en PREP: {gpu.get('gpu_name') or gpu.get('torch_gpu_name')}")
        embed=SentenceTransformerProvider('intfloat/multilingual-e5-small',
            revision='d2648e288f5fe1641aeab663a7fa6d1f0d1daff2',device=device,allow_download=False,
            max_sequence_length=512,length_policy='window_mean')
        vector=VectorRetriever(args.corpus,rl.PROFILE,embed)
    if 'bm25' in names: retrievers['bm25']=lexical
    if 'e5' in names: retrievers['e5']=vector
    if 'rrf' in names:
        cfg=json.loads(args.config.read_text(encoding='utf-8')).get('retrieval',{})
        retrievers['rrf']=HybridRetriever(lexical,vector,config=HybridConfig(
            top_k=30,lexical_top_k=30,vector_top_k=30,rrf_k=cfg.get('rrf_k',60),
            lexical_weight=cfg.get('rrf_weights',{}).get('bm25',1),
            vector_weight=cfg.get('rrf_weights',{}).get('e5',1)))
    return retrievers


def run_retrieval(args,retriever_names):
    rows=_selected_rows(args);records=_retrieval_records(args)
    mapping={r['evidence_id']:r for r in _read(args.output/'evidence_mapping.jsonl')}
    completed={name:{r['sample_id'] for r in records if r.get('retriever')==name and r.get('status')=='completed'} for name in retriever_names}
    error_records={(name,sid):[r for r in records if r.get('retriever')==name and r.get('sample_id')==sid and r.get('status')!='completed']
        for name in retriever_names for sid in {r.get('sample_id') for r in records if r.get('retriever')==name}}
    pending={name:[r for r in rows if r['sample_id'] not in completed[name] and
        (not error_records.get((name,r['sample_id'])) or
         (args.retry_errors and len(error_records[(name,r['sample_id'])])<2 and
          all(x.get('status') in {'error_recoverable','gpu_unavailable','dependency_unavailable'} for x in error_records[(name,r['sample_id'])])))]
        for name in retriever_names}
    retryable={name:sum(bool(error_records.get((name,r['sample_id']))) for r in rows if r['sample_id'] in {x['sample_id'] for x in pending[name]}) for name in retriever_names}
    if args.dry_run:
        print(json.dumps({'stage':'retrieval','pending':{k:len(v) for k,v in pending.items()},'retryable_errors':retryable,
            'config':args.config.as_posix(),'device':'CUDA required for E5/RRF under frozen embedding config'},indent=2));return 0
    if not any(pending.values()): print('Recuperación: todo lo seleccionado ya está completado.');return 0
    active=[name for name in retriever_names if pending[name]]
    try: retrievers=_retriever_objects(args,active)
    except Exception as exc:
        for name in active:
            state=_error_category(exc)
            _append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':'retrieval','retriever':name,
                'status':state,'error_type':type(exc).__name__,'error':str(exc)})
        raise
    catalog=rl.load_field_catalog()
    for name in retriever_names:
        queue=pending[name]
        if args.limit is not None: queue=queue[:max(0,args.limit)]
        errors_in_a_row=0;started=time.monotonic()
        for index,row in enumerate(queue,1):
            query_text=' '.join(catalog[row['field_id']].queries)
            scope=rl.RetrievalScope(calls=(('sedia',row['call_id']),))
            try:
                call_context=rl.resolve_call_context(args.corpus,'sedia',row['call_id'],title=row.get('title'))
                result=retrievers[name].retrieve(rl.RetrievalQuery(query_text,scope,top_k=30,
                    call_context=call_context))
                full_hits=[_serialize_hit(h) for h in result.hits]
                # Los rankings antiguos BM25 se mantienen; los nuevos registran su recuperador propio.
                record={'schema_version':'lite-retrieval-result-v1','experiment_id':'EXP-001-LITE',
                    'status':'completed','sample_id':row['sample_id'],'call_id':row['call_id'],
                    'field_id':row['field_id'],'retriever':name,'query':query_text,
                    'effective_query':result.executed_query,'scope':result.scope.__dict__,'top_k':30,
                    'configuration':result.configuration,'latency_ms':result.elapsed_ms,
                    'hits':full_hits,'references':_reference_sets(args,row,mapping),'incidents':[]}
                record['execution_fingerprint']=_digest({'sample_id':row['sample_id'],'retriever':name,
                    'query':query_text,'scope':record['scope'],'config_sha256':rl.sha256_file(args.config)})
                _append_jsonl(args.output/'retrieval_results.jsonl',record)
                errors_in_a_row=0;state='completed'
            except KeyboardInterrupt: raise
            except Exception as exc:
                state=_error_category(exc);errors_in_a_row+=1
                _append_jsonl(args.output/'retrieval_results.jsonl',{'schema_version':'lite-retrieval-result-v1',
                    'status':state,'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
                    'retriever':name,'error_type':type(exc).__name__,'error':str(exc),'incidents':[str(exc)]})
            elapsed=time.monotonic()-started
            average=elapsed/index if index else 0;eta=max(0,len(queue)-index)*average
            print(f"EXP-001-LITE | Retrieval {name.upper()} | {index}/{len(queue)} | {row['call_id']} | {row['field_id']} | {state} | ETA~{eta:.0f}s")
            if errors_in_a_row>=3:
                print(f'{name}: bloqueado tras tres errores consecutivos; se conserva el progreso.',file=sys.stderr);break
    _refresh_retrieval_metrics(args)
    return 0


def _reference_hits(references,chunk_ids):
    chunk_ids=set(chunk_ids);present=[];partial=[]
    for level in ('strict','extended'):
        for ref in references.get(level,[]):
            candidates=set(ref.get('chunk_ids',[]));hit=candidates & chunk_ids
            if not hit: continue
            if ref.get('mode')=='complementary' and candidates-hit:
                partial.append(ref['evidence_id'])
            else: present.append(ref['evidence_id'])
    return sorted(set(present)),sorted(set(partial))


def _reference_hits_by_level(references,chunk_ids):
    chunk_ids=set(chunk_ids);output={}
    for level in ('strict','extended'):
        present=[];partial=[]
        for ref in references.get(level,[]):
            candidates=set(ref.get('chunk_ids',[]));found=candidates&chunk_ids
            if not found: continue
            if ref.get('mode')=='complementary' and candidates-found: partial.append(ref['evidence_id'])
            else: present.append(ref['evidence_id'])
        output[level]={'present':sorted(set(present)),'partial':sorted(set(partial))}
    return output


def _hydrate_saved_hits(args,record):
    """Rellena texto y procedencia desde SQLite sin volver a ejecutar la consulta."""
    hits=record.get('hits',[])
    if not hits or all('text' in h and 'occurrences' in h for h in hits): return hits
    import sqlite3
    db_path=args.corpus/'rag/rag.sqlite3'
    db=sqlite3.connect(f'file:{db_path.resolve()}?mode=ro',uri=True);db.row_factory=sqlite3.Row
    hydrated=[]
    for hit in hits:
        if 'text' in hit and 'occurrences' in hit: hydrated.append(hit);continue
        chunk=db.execute('''SELECT c.*,d.language AS document_language FROM chunks c
            JOIN indexed_documents d ON d.document_id=c.indexed_document_id WHERE c.chunk_id=?''',(hit['chunk_id'],)).fetchone()
        if not chunk: continue
        occurrence_ids=hit.get('occurrence_ids',[])
        occurrences=[]
        if occurrence_ids:
            marks=','.join('?' for _ in occurrence_ids)
            for item in db.execute(f'''SELECT occurrence_id,source,source_id,capture_id,corpus_document_id,
                document_occurrence_key,relation,provenance_json FROM chunk_occurrences
                WHERE occurrence_id IN ({marks}) ORDER BY occurrence_id''',occurrence_ids):
                value=dict(item)
                try:value['provenance']=json.loads(value.pop('provenance_json') or '{}')
                except ValueError:value['provenance']={}
                occurrences.append(value)
        hydrated.append({**hit,'document_id':chunk['indexed_document_id'],'text':chunk['text'],
            'context_text':chunk['context_text'],'block_type':chunk['block_type'],'locator':json.loads(chunk['locator_json']),
            'page_start':chunk['page_start'],'page_end':chunk['page_end'],'representation_type':chunk['representation_type'],
            'representation_sha256':chunk['representation_sha256'],'document_language':chunk['document_language'],
            'occurrences':occurrences,'occurrence_count':max(len(occurrences),hit.get('occurrence_count',0)),
            'occurrences_truncated':False,'retrieval_details':hit.get('retrieval_details',{})})
    db.close();return hydrated


def run_selection(args):
    rows=_selected_rows(args);all_records=_retrieval_records(args);rankings={name:_latest_successful_retrieval(args,name) for name in RETRIEVERS}
    previous={}
    for result in _read(args.output/'selection_results.jsonl'):
        if result.get('status')=='completed':previous[(result.get('sample_id'),result.get('retriever','rrf'))]=result
    queue=[(row,name) for name in RETRIEVERS for row in rows if row['sample_id'] in rankings[name]
        and (row['sample_id'],name) not in previous]
    for (sample_id,name),prior in previous.items():
        path=args.output/'bundles'/f'{sample_id}.json' if name=='rrf' else args.output/'selection_bundles'/name/f'{sample_id}.json'
        try:
            bundle=rl.EvidenceBundle.load(path)
            valid=bundle.data['identity']['content_fingerprint']==prior.get('bundle_fingerprint')
        except Exception: valid=False
        if not valid:
            row=next((x for x in rows if x['sample_id']==sample_id),None)
            if row and sample_id in rankings[name]:queue.append((row,name))
    missing={name:sum(r['sample_id'] not in rankings[name] for r in rows) for name in RETRIEVERS}
    if args.dry_run:
        print(json.dumps({'stage':'selection','ready_rankings':{k:len(v) for k,v in rankings.items()},
            'pending_selection':len(queue),'missing_rankings':missing,'bundles_directory':str(args.output/'bundles')},indent=2));return 0
    # Se aplica el mismo selector a cada ranking disponible; RRF conserva el bundle consumido por los modelos.
    if args.limit is not None: queue=queue[:max(0,args.limit)]
    mapping={r['evidence_id']:r for r in _read(args.output/'evidence_mapping.jsonl')}
    for i,(row,retriever_name) in enumerate(queue,1):
        record=rankings[retriever_name][row['sample_id']]
        record_hits=_hydrate_saved_hits(args,record)
        hits=[]
        for item in record_hits:
            hits.append(rl.RetrievalHit(item['chunk_id'],item['document_id'],item.get('text',''),item.get('context_text',''),
                item.get('block_type','paragraph'),item['rank'],float(item['score']),item.get('score_order','higher_is_better'),
                item.get('retriever','rrf'),item.get('locator') or {},item.get('page_start'),item.get('page_end'),
                item.get('representation_type','docling_text'),item.get('representation_sha256','unknown'),
                item.get('document_language'),item.get('occurrence_count',len(item.get('occurrences',[]))),
                item.get('occurrences_truncated',False),tuple(item.get('occurrences',[])),item.get('retrieval_details',{})))
        if not hits: raise RuntimeError(f"El ranking RRF de {row['sample_id']} no contiene candidatos serializables.")
        scope=rl.RetrievalScope(**{k:tuple(tuple(v) if k=='calls' else v) if isinstance(v,list) else v
            for k,v in record['scope'].items()})
        result=rl.RetrievalResult(record['query'],record.get('effective_query',record['query']),scope,'rrf',
            record.get('configuration',{}),tuple(hits),record.get('latency_ms',0),())
        path=(args.output/'bundles'/f"{row['sample_id']}.json" if retriever_name=='rrf' else
            args.output/'selection_bundles'/retriever_name/f"{row['sample_id']}.json")
        if path.is_file():
            try:
                current=rl.EvidenceBundle.load(path)
                if current.data['query']['text']==record['query'] and current.data['query']['scope']==record['scope']:
                    bundle=current
                else: bundle=None
            except Exception: bundle=None
        else: bundle=None
        if bundle is None:
            bundle=rl.EvidenceSelector().select(result,purpose=f"field:{row['field_id']}",
                snapshots=tuple(scope.capture_ids))
            if path.exists():
                archive=args.output/'bundles'/'archive'/f"{row['sample_id']}-{int(time.time())}.json"
                archive.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,archive)
            bundle.save(path)
        fingerprint=bundle.data['identity']['content_fingerprint']
        if not path.is_file() or rl.EvidenceBundle.load(path).data['identity']['content_fingerprint']!=fingerprint:
            raise RuntimeError(f'Fingerprint de EvidenceBundle no válido para {row["sample_id"]}.')
        refs=record.get('references',{});before=_reference_hits_by_level(refs,[h.chunk_id for h in hits])
        after=_reference_hits_by_level(refs,[c for item in bundle.data.get('evidence',[]) for c in item.get('chunk_ids',[])])
        evidence_ids={e for values in refs.values() for e in [x['evidence_id'] for x in values]}
        selector=bundle.data.get('selection',{});decisions=selector.get('decisions',[])
        decision_counts=dict(Counter(d.get('decision','unknown') for d in decisions))
        payload={'schema_version':'lite-selection-result-v1','status':'completed','sample_id':row['sample_id'],
            'call_id':row['call_id'],'field_id':row['field_id'],'retriever':retriever_name,'candidate_count':len(hits),
            'candidate_chunk_ids':[h.chunk_id for h in hits],'selected_evidence_count':len(bundle.data.get('evidence',[])),
            'bundle_fingerprint':fingerprint,'estimated_tokens':bundle.data.get('context',{}).get('estimated_tokens'),
            'represented_documents':sorted({x.get('document_id') for x in bundle.data.get('evidence',[])}),
            'reference_evidence_before':sorted({e for x in before.values() for e in x['present']}),
            'reference_evidence_after':sorted({e for x in after.values() for e in x['present']}),
            'reference_by_level':{'before':before,'after':after},
            'reference_totals_by_level':{level:len(refs.get(level,[])) for level in ('strict','extended')},
            'selector_token_budget':selector.get('token_budget'),'selector_estimated_tokens':selector.get('estimated_tokens'),
            'selector_decision_counts':decision_counts,
            'reference_count':len(evidence_ids),'bundle_path':str(path.relative_to(args.output))}
        _append_jsonl(args.output/'selection_results.jsonl',payload)
        print(f"EXP-001-LITE | Selection {retriever_name.upper()} | {i}/{len(queue)} | {row['call_id']} | {row['field_id']} | selected={payload['selected_evidence_count']} | fingerprint={fingerprint[:12]}")
    _refresh_selection_metrics(args)
    if missing['rrf']:
        print(f"Selección RRF pendiente: faltan {missing['rrf']} rankings; los flujos disponibles quedaron procesados.",file=sys.stderr)
        return 2
    return 0


def _model_run(args,row,model,context):
    return _resolved_model_run(args,row['sample_id'],model,context,row.get('field_id'))


def _pending_extractions(args,model,context):
    rows=_selected_rows(args,'oracle_context' if context=='oracle' else None)
    if context=='oracle':
        plan={r['sample_id']:r for r in _read(args.output/'oracle_context_plan.jsonl')}
        rows=[r for r in rows if plan.get(r['sample_id'],{}).get('status')=='ready']
    pending=[]
    for row in rows:
        _,run=_model_run(args,row,model,context)
        if run and run.get('status')=='identity_conflict':continue
        if run is None or run.get('status') not in {'completed','completed_with_issues','invalid_response','not_evaluable'}:
            if run is None or run.get('status')!='failed' or args.retry_errors: pending.append(row)
    return rows,pending


def run_extraction(args,model,context='rag'):
    model_def=_model_definition(args,model);name=model_def['name'];provider=model_def['provider']
    rows,pending=_pending_extractions(args,model,context)
    if args.dry_run:
        will_run=pending[:args.limit] if args.limit else pending
        print(json.dumps({'stage':'extraction' if context=='rag' else 'oracle','model':model,'provider':provider,
            'model_name':name,'expected':len(rows),'pending':len(pending),'this_invocation':len(will_run),'retry_errors':args.retry_errors,
            'target':'RRF EvidenceBundles' if context=='rag' else '8 frozen oracle bundles'},indent=2));return 0
    if context=='rag':
        no_bundle=[r for r in pending if not (args.output/'bundles'/f"{r['sample_id']}.json").is_file()]
        if no_bundle: raise RuntimeError(f'Faltan {len(no_bundle)} EvidenceBundles RRF; ejecute selección primero.')
    else:
        no_bundle=[r for r in pending if not (args.output/'oracle_bundles'/f"{r['sample_id']}.json").is_file()]
        if no_bundle: raise RuntimeError(f'Faltan {len(no_bundle)} bundles oráculo congelados.')
    if args.limit is not None: pending=pending[:max(0,args.limit)]
    if not pending: print(f'{context}/{model}: no hay casos pendientes.');return 0
    if provider=='ollama': rl.warm_local_model(name)
    started=time.monotonic();durations=[];successes=invalid=operational=0;consecutive_errors=0
    for index,row in enumerate(pending,1):
        try: state=rl.extract_row(row,args,model,context)
        except KeyboardInterrupt: raise
        except Exception as exc:
            state=_error_category(exc)
            _append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':context,'sample_id':row['sample_id'],
                'model':model,'status':state,'error_type':type(exc).__name__,'error':str(exc),
                'created_at':time.strftime('%Y-%m-%dT%H:%M:%S%z')})
        _,run=_model_run(args,row,model,context)
        if state in {'completed','completed_with_issues','skipped'}:
            valid=_execution_status(run or {})=='valid'
            successes+=int(valid);invalid+=int(not valid and state!='skipped');consecutive_errors=0
        elif state in {'failed','error_recoverable','gpu_unavailable','dependency_unavailable','error_definitive'}:
            operational+=1;consecutive_errors+=1
        else: consecutive_errors=0
        index_record={'schema_version':'lite-extraction-index-v1',
            'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],'model':model,
            'provider':provider,'context':context,'status':state,'execution_fingerprint':(run or {}).get('execution_fingerprint'),
            'run_id':(run or {}).get('run_id'),'bundle_fingerprint':(run or {}).get('bundle_fingerprint'),
            'response_valid':_execution_status(run or {})=='valid' if run else None,
            'elapsed_ms':_run_elapsed(run or {})}
        _append_jsonl(args.output/'extraction_results.jsonl',index_record)
        if context=='oracle':_append_jsonl(args.output/'oracle_results.jsonl',index_record)
        elapsed=time.monotonic()-started;durations.append(elapsed/index)
        eta=(len(pending)-index)*statistics.mean(durations) if durations else 0
        print(f"EXP-001-LITE | {context.title()} | {model} | {index}/{len(pending)} | {row['call_id']} | {row['field_id']} | {state} | valid={successes} invalid={invalid} errors={operational} elapsed={elapsed:.0f}s ETA~{eta:.0f}s")
        if consecutive_errors>=3:
            print(f'{model}: bloqueado tras tres errores operativos consecutivos; continúe con otro modelo.',file=sys.stderr);break
    print(f'{context}/{model}: procesados={min(len(pending),index)} válidos={successes} inválidos={invalid} errores_operativos={operational} tiempo={time.monotonic()-started:.1f}s')
    return 0 if operational==0 else 2


def run_oracle_build(args):
    # Solo completa entradas ausentes en el plan ya congelado; nunca cambia la submuestra.
    plan_path=args.output/'oracle_context_plan.jsonl'
    plan={r['sample_id']:r for r in _read(plan_path)}
    rows=_selected_rows(args,'oracle_context')
    ready=sum(plan.get(r['sample_id'],{}).get('status')=='ready' and (args.output/'oracle_bundles'/f"{r['sample_id']}.json").is_file() for r in rows)
    if ready==8: print('Oráculo: se reutilizan los 8 bundles congelados y se mantienen los 22 casos no evaluables.');return 0
    raise RuntimeError(f'Plan oráculo incompleto: bundles listos {ready}/8; no se sustituirán ni reconstruirán casos desde CLI.')


def _metric_rows(records,level):
    fields=sorted({r.get('field_id') for r in records})
    result=[]
    for field in [None,*fields]:
        observations=[];ref_count=0
        for row in records:
            if field and row.get('field_id')!=field: continue
            refs=(row.get('references') or {}).get(level,[]);hits=row.get('hits',[])
            if not refs: continue
            ref_count+=len(refs);rank_map={h['chunk_id']:h['rank'] for h in hits};ranks=[];observation={}
            evidence_ranks=[]
            for ref in refs:
                chunks=ref.get('chunk_ids',[]);found=[rank_map[c] for c in chunks if c in rank_map]
                evidence_ranks.append((ref,found,len(chunks)))
                if found:ranks.append(min(found))
            for k in (5,10,30):
                matched=[x for x in evidence_ranks if any(rank<=k for rank in x[1])]
                complete=[x for x in evidence_ranks if (x[0].get('mode')!='complementary' and any(rank<=k for rank in x[1]))
                    or (x[0].get('mode')=='complementary' and x[2]>0 and len([rank for rank in x[1] if rank<=k])==x[2])]
                observation[f'recall{k}']=len(matched)/len(refs)
                observation[f'complete_recall{k}']=len(complete)/len(refs)
                observation[f'hit{k}']=int(bool(matched))
            observation.update({'rr':1/min(ranks) if ranks else 0,
                'latency':row.get('latency_ms') if row.get('latency_ms') is not None else row.get('wall_ms',row.get('elapsed_ms'))})
            observations.append(observation)
        entry={'reference_level':level,'field_id':field or '__GLOBAL__','queries_evaluable':len(observations),
            'references_evaluable':ref_count}
        metrics=[f'{kind}{k}' for k in (5,10,30) for kind in ('recall','complete_recall','hit')]+['rr','latency']
        for metric in metrics:
            values=[o[metric] for o in observations if o[metric] is not None]
            entry[metric+'_mean']=statistics.mean(values) if values else None
            if metric=='latency':
                entry['latency_median']=statistics.median(values) if values else None
                entry['latency_p95']=sorted(values)[max(0,int(.95*(len(values)-1)))] if values else None
        result.append(entry)
    return result


def _refresh_retrieval_metrics(args):
    all_records=_retrieval_records(args);latest={}
    for row in all_records:
        if row.get('status')=='completed': latest[(row.get('retriever'),row.get('sample_id'))]=row
    output=[]
    for name in RETRIEVERS:
        records=[r for (retriever,_),r in latest.items() if retriever==name]
        for level in ('strict','extended'):
            for item in _metric_rows(records,level): output.append({'retriever':name,**item})
    fields=['retriever','reference_level','field_id','queries_evaluable','references_evaluable',
        'recall5_mean','recall10_mean','recall30_mean','complete_recall5_mean','complete_recall10_mean',
        'complete_recall30_mean','hit5_mean','hit10_mean','hit30_mean','rr_mean','latency_mean','latency_median','latency_p95']
    target=args.output/'retrieval_metrics.csv';target.parent.mkdir(parents=True,exist_ok=True)
    with target.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
        for row in output:
            writer.writerow({'retriever':row['retriever'],'reference_level':row['reference_level'],'field_id':row['field_id'],
                'queries_evaluable':row['queries_evaluable'],'references_evaluable':row['references_evaluable'],
                'recall5_mean':row['recall5_mean'],'recall10_mean':row['recall10_mean'],'recall30_mean':row['recall30_mean'],
                'complete_recall5_mean':row['complete_recall5_mean'],'complete_recall10_mean':row['complete_recall10_mean'],
                'complete_recall30_mean':row['complete_recall30_mean'],'rr_mean':row['rr_mean'],
                'hit5_mean':row['hit5_mean'],'hit10_mean':row['hit10_mean'],'hit30_mean':row['hit30_mean'],
                'latency_mean':row['latency_mean'],'latency_median':row['latency_median'],'latency_p95':row['latency_p95']})


def _refresh_selection_metrics(args):
    latest={}
    for row in _read(args.output/'selection_results.jsonl'):
        if row.get('status')=='completed':latest[row['sample_id']]=row
    fields=sorted({r.get('field_id') for r in _selected_rows(args)})
    target=args.output/'selection_metrics.csv'
    columns=['retriever','field_id','queries_evaluable','bundle_recall_strict','bundle_recall_extended',
        'candidate_reference_count','selected_reference_count','retention_ratio_mean','candidates_mean',
        'selected_evidence_mean','context_tokens_mean','token_budget_mean','deduplicated_decisions','budget_dropped']
    with target.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for retriever in RETRIEVERS:
            for field in [*fields,'__GLOBAL__']:
                rows=[r for r in latest.values() if r.get('retriever')==retriever and (field=='__GLOBAL__' or r.get('field_id')==field)]
                retention=[]; recalls={'strict':[],'extended':[]}
                for r in rows:
                    before=r.get('reference_by_level',{}).get('before',{});after=r.get('reference_by_level',{}).get('after',{})
                    for level in recalls:
                        denom=r.get('reference_totals_by_level',{}).get(level,0)
                        num=len(after.get(level,{}).get('present',[]))
                        if denom:recalls[level].append(num/denom)
                    denom=max(1,sum(len(x.get('present',[]))+len(x.get('partial',[])) for x in before.values()))
                    after_observed=sum(len(x.get('present',[]))+len(x.get('partial',[])) for x in after.values())
                    retention.append(after_observed/denom)
                decision_totals=Counter()
                for r in rows:decision_totals.update(r.get('selector_decision_counts',{}))
                writer.writerow({'retriever':retriever,'field_id':field,'queries_evaluable':len(rows),
                    'bundle_recall_strict':statistics.mean(recalls['strict']) if recalls['strict'] else None,
                    'bundle_recall_extended':statistics.mean(recalls['extended']) if recalls['extended'] else None,
                    'candidate_reference_count':sum(len(r.get('reference_evidence_before',[])) for r in rows),
                    'selected_reference_count':sum(len(r.get('reference_evidence_after',[])) for r in rows),
                    'retention_ratio_mean':statistics.mean(retention) if retention else None,
                    'candidates_mean':statistics.mean(r.get('candidate_count',0) for r in rows) if rows else None,
                    'selected_evidence_mean':statistics.mean(r.get('selected_evidence_count',0) for r in rows) if rows else None,
                    'context_tokens_mean':statistics.mean(r.get('selector_estimated_tokens') or r.get('estimated_tokens') or 0 for r in rows) if rows else None,
                    'token_budget_mean':statistics.mean(r.get('selector_token_budget') or 0 for r in rows) if rows else None,
                    'deduplicated_decisions':decision_totals['duplicate_chunk']+decision_totals['duplicate_text'],
                    'budget_dropped':decision_totals['budget_exceeded']})


def _refresh_extraction_csv(args):
    latest={}
    for row in _read(args.output/'extraction_results.jsonl'):
        latest[(row.get('context','rag'),row.get('model'),row.get('sample_id'))]=row
    columns=['sample_id','call_id','field_id','model','provider','context','status','response_valid',
        'run_id','execution_fingerprint','bundle_fingerprint','elapsed_ms']
    with (args.output/'extraction_results.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        writer.writerows({k:r.get(k) for k in columns} for r in latest.values())


def _refresh_verification_csv(args):
    latest=_unique_verification_records(_read(args.output/'verification_results.jsonl'))
    columns=['sample_id','call_id','field_id','extractor','verifier','status','deterministic_eligibility',
        'verification_status','consolidation_status','elapsed_ms','source_run_id','bundle_fingerprint',
        'candidate_fingerprint','source_result_fingerprint','reason']
    with (args.output/'verification_results.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        writer.writerows({k:r.get(k) for k in columns} for r in latest.values())


def _unique_verification_records(records):
    """Reduce append-only verification history to logical candidate outcomes."""
    grouped={}
    for row in records:
        fingerprint=row.get('candidate_fingerprint') or row.get('source_result_fingerprint')
        if row.get('status')=='no_evaluable' and not fingerprint:
            continue
        key=(row.get('sample_id'),row.get('extractor'),row.get('verifier'),fingerprint)
        grouped.setdefault(key,[]).append(row)
    result={}
    terminal={'completed','no_evaluable'}
    for key,items in grouped.items():
        finished=[item for item in items if item.get('status') in terminal]
        if finished:
            signatures={json.dumps({k:item.get(k) for k in (
                'status','verification_status','consolidation_status','deterministic_eligibility','reason')},
                sort_keys=True,ensure_ascii=False) for item in finished}
            if len(signatures)>1:
                result[key]={**finished[-1],'status':'identity_conflict',
                    'reason':'multiple_incompatible_terminal_verifications_for_candidate'}
            else:
                result[key]=finished[-1]
        else:
            result[key]=items[-1]
    return result


def run_verification(args,configurations):
    sample=_selected_rows(args,'verification');jobs=[]
    for extractor,verifier in configurations:
        for row in sample:
            path,run=_model_run(args,row,extractor,'rag')
            source_fp=hashlib.sha256(path.read_bytes()).hexdigest() if path else None
            result_dir=args.output/'runs/verify'/row['sample_id']
            existing=list(result_dir.glob(f'{extractor}-by-{verifier}-*.json'))
            effective=[]
            for candidate_path in existing:
                try:record=json.loads(candidate_path.read_text(encoding='utf-8'))
                except (OSError,ValueError):continue
                if record.get('reason')=='extractor_result_missing' or 'missing-extraction' in candidate_path.name:continue
                if source_fp and (record.get('source_result_fingerprint')==source_fp or
                    (not record.get('source_result_fingerprint') and record.get('source_run_id')==run.get('run_id'))):
                    effective.append(record)
            terminal=[item for item in effective if item.get('status')=='completed' or
                (item.get('status')=='no_evaluable' and (item.get('candidate_fingerprint') or
                    item.get('source_result_fingerprint')))]
            if terminal:continue
            if effective and not args.retry_errors and all(item.get('status') in
                {'error_recoverable','error_definitive','failed_retry_limit'} for item in effective):continue
            jobs.append((row,extractor,verifier))
    if args.dry_run:
        print(json.dumps({'stage':'verification','configurations':[f'{a}->{b}' for a,b in configurations],
            'selected_pairs':len(sample),'pending_cases':len(jobs),'expected_per_configuration':len(sample)},indent=2));return 0
    if args.limit is not None:
        # Each configuration gets the requested number of frozen rows.
        jobs=[job for pair in configurations for job in [j for j in jobs if j[1:]==pair][:args.limit]]
    completed=errors=0
    for extractor,verifier in configurations:
        group=[j for j in jobs if j[1:]==(extractor,verifier)];consecutive=0
        if not group: continue
        verifier_def=_model_definition(args,verifier)
        if verifier_def.get('provider')=='ollama':
            try: rl.warm_local_model(verifier_def['name'])
            except Exception as exc:
                errors+=1;_append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':'verification',
                    'extractor':extractor,'verifier':verifier,'status':_error_category(exc),
                    'error_type':type(exc).__name__,'error':str(exc)})
                print(f'Verificación {extractor}->{verifier} suspendida: {exc}',file=sys.stderr);continue
        for index,(row,_,_) in enumerate(group,1):
            try: state=rl.verify_row(row,args,extractor,verifier)
            except KeyboardInterrupt: raise
            except Exception as exc:
                state=_error_category(exc);errors+=1;consecutive+=1
                _append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':'verification',
                    'sample_id':row['sample_id'],'extractor':extractor,'verifier':verifier,
                    'status':state,'error_type':type(exc).__name__,'error':str(exc)})
            else:
                if state in {'error_recoverable','error_definitive','failed_retry_limit','gpu_unavailable','dependency_unavailable'}:
                    errors+=1;consecutive+=1
                else:
                    consecutive=0;completed+=state in {'completed','no_evaluable','skipped'}
                source_path,source_run=_model_run(args,row,extractor,'rag')
                source_fp=hashlib.sha256(source_path.read_bytes()).hexdigest() if source_path else None
                result_files=list((args.output/'runs/verify'/row['sample_id']).glob(f'{extractor}-by-{verifier}-*.json'))
                result=next((json.loads(p.read_text(encoding='utf-8')) for p in result_files
                    if source_fp and json.loads(p.read_text(encoding='utf-8')).get('source_result_fingerprint')==source_fp),None)
                if result:
                    verification=(result.get('result',{}).get('verification') or {})
                    _append_jsonl(args.output/'verification_results.jsonl',{'schema_version':'lite-verification-row-v1',
                        'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
                        'extractor':extractor,'verifier':verifier,'status':result.get('status',state),
                        'deterministic_eligibility':(result.get('deterministic',{}).get('fields') or [{}])[0].get('candidate_eligibility'),
                        'verification_status':verification.get('verification_status'),
                        'consolidation_status':(result.get('consolidation',{}).get('fields') or [{}])[0].get('consolidation_status'),
                        'elapsed_ms':(result.get('result',{}).get('provider') or {}).get('total_ms'),
                        'source_run_id':result.get('source_run_id'),'bundle_fingerprint':result.get('bundle_fingerprint'),
                        'candidate_fingerprint':result.get('candidate_fingerprint') or
                            (result.get('result',{}).get('candidate_fingerprint')),
                        'source_result_fingerprint':result.get('source_result_fingerprint'),
                        'reason':result.get('reason')})
            print(f'EXP-001-LITE | Verification {extractor}->{verifier} | {index}/{len(group)} | {row["call_id"]} | {row["field_id"]} | {state}')
            if consecutive>=3: print(f'{verifier}: proveedor suspendido tras tres errores consecutivos.',file=sys.stderr);break
    _refresh_verification_csv(args)
    print(f'Verificación: resultados guardados={completed}; errores operativos={errors}.')
    return 0 if errors==0 else 2


def _comparison_args(model,context,args):
    return ['--model',model,'--context',context,'--sample',str(args.sample),'--silver',
        str(args.output/'silver_standard.jsonl'),'--normalized-reference',str(args.output/'normalized_reference.jsonl'),
        '--runs',str(args.output/'runs/extract'),'--output',str(args.output/'comparisons')]


def run_compare(args):
    if args.dry_run:
        print('Dry-run: regenerará comparaciones deterministas y la cola semántica; no ejecutará modelos.');return 0
    import compare_lite
    for model in MODELS:
        for context in ('rag','oracle'):
            compare_lite.main(_comparison_args(model,context,args))
    sample={r['sample_id']:r for r in _read(args.sample)}
    refs={(r['call_id'],r['field_id']):r for r in _read(args.output/'normalized_reference.jsonl')}
    silver={(r['call_id'],r['current_field_id']):r for r in _read(args.output/'silver_standard.jsonl')}
    mappings={r['evidence_id']:r for r in _read(args.output/'evidence_mapping.jsonl')}
    semantic_statuses={'semantic_review_pending','positive_value_vs_not_stated_review',
        'abstention_vs_not_stated_review','negative_behavior_review','partial_agreement'}
    queue=[];comparison_rows=[]
    from public_grants.extraction import load_field_catalog
    catalog=load_field_catalog()
    for model in MODELS:
        for context in ('rag','oracle'):
            for result in _read(args.output/'comparisons'/f'{context}-{model}.jsonl'):
                comparison_rows.append(result)
                if (result.get('comparison_status') not in semantic_statuses and
                    result.get('reference_comparability') not in {'partially_comparable','semantic_adjudication_required','negative_reference_uncertain'}): continue
                row=sample.get(result['sample_id']);ref=refs.get((result['call_id'],result['field_id']))
                annotation=silver.get((result['call_id'],result['field_id']))
                model_run,run=_resolved_model_run(args,result['sample_id'],model,context,result['field_id'])
                run=run or {}
                extraction=(run.get('outputs') or [{}])[0];parsed=(extraction.get('validation') or {}).get('parsed') or {}
                predicted=next((x for x in parsed.get('fields',[]) if x.get('field')==result['field_id']),{})
                evidence_ids=annotation.get('original_evidence_ids',[]) if annotation else []
                ref_evidence=[{k:mappings[e].get(k) for k in ('evidence_id','original_text','localized_text','original_locator','match_type','document_sha256')}
                    for e in evidence_ids if e in mappings]
                bundle_dir='bundles' if context=='rag' else 'oracle_bundles'
                bundle_path=args.output/bundle_dir/f"{result['sample_id']}.json"
                cited=[]
                if bundle_path.is_file():
                    bundle=rl.EvidenceBundle.load(bundle_path)
                    cited=[bundle.resolve_citation(eid) for eid in predicted.get('evidence_ids',[]) if any(x['evidence_id']==eid for x in bundle.data.get('evidence',[]))]
                case={'case_id':hashlib.sha256(f"{result['sample_id']}|{model}|{context}|{result.get('execution_fingerprint')}".encode()).hexdigest(),
                    'sample_id':result['sample_id'],'call_id':result['call_id'],'field_id':result['field_id'],
                    'context':context,'model':model,'field_definition':catalog[result['field_id']].model_dump(mode='json'),
                    'astra_original':{'value':annotation.get('original_value') if annotation else None,
                        'structured_value':annotation.get('original_structured_value') if annotation else None,
                        'state':annotation.get('original_annotation_status') if annotation else None,
                        'evidence_ids':evidence_ids,'evidence':ref_evidence},
                    'extraction':{'status':predicted.get('status'),'value':predicted.get('value'),
                        'original_value':predicted.get('original_value'),'evidence_ids':predicted.get('evidence_ids',[]),
                        'cited_evidence':cited,'run_status':run.get('status'),
                        'execution_fingerprint':run.get('execution_fingerprint'),'bundle_fingerprint':run.get('bundle_fingerprint')},
                    'comparison_status':result.get('comparison_status'),'reason':result.get('reasons',[]),
                    'reference_comparability':ref.get('comparability') if ref else 'not_evaluable'}
                queue.append(case)
    queue_path=args.output/'semantic_adjudication_queue.jsonl'
    queue_path.write_text(''.join(json.dumps(x,ensure_ascii=False,sort_keys=True)+'\n' for x in queue),encoding='utf-8')
    columns=['sample_id','call_id','field_id','model','context','comparison_status','reference_comparability',
        'reference_state_original','reference_candidate_state','predicted_state','predicted_value','predicted_evidence_ids',
        'bundle_fingerprint','execution_fingerprint','set_metrics','reasons']
    with (args.output/'comparison_results.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for row in comparison_rows: writer.writerow({**row,'set_metrics':json.dumps(row.get('set_metrics'),ensure_ascii=False),
            'reasons':json.dumps(row.get('reasons'),ensure_ascii=False)})
    print(f'Comparación: {len(comparison_rows)} filas; {len(queue)} casos en {queue_path.name}.')
    return 0


def build_report(args):
    _refresh_retrieval_metrics(args);_refresh_selection_metrics(args)
    _refresh_extraction_csv(args);_refresh_verification_csv(args)
    state=status_report(args);stages=state['stages'];retrieval_rows=_retrieval_records(args)
    latest={}
    for row in retrieval_rows:
        if row.get('status')=='completed':latest[(row.get('retriever'),row.get('sample_id'))]=row
    oracle_plan=_read(args.output/'oracle_context_plan.jsonl')
    oracle_runs=[]
    for row in _read(args.output/'oracle_results.jsonl'):
        oracle_runs.append(row)
    comparisons=_read(args.output/'comparison_results.jsonl') if (args.output/'comparison_results.jsonl').exists() else []
    normalized_reference=_read(args.output/'normalized_reference.jsonl')
    reference_counts=Counter(r.get('comparability') for r in normalized_reference)
    reference_by_field={field:dict(Counter(r.get('comparability') for r in normalized_reference if r.get('field_id')==field))
        for field in sorted({r.get('field_id') for r in normalized_reference})}
    comparison_csv=args.output/'comparison_results.csv'
    if comparison_csv.exists():
        with comparison_csv.open(encoding='utf-8',newline='') as stream: comparison_rows=list(csv.DictReader(stream))
        comparison_count=len(comparison_rows)
    else: comparison_count=len(comparisons)
    if not comparison_csv.exists():comparison_rows=comparisons
    metrics=[]
    for retriever in RETRIEVERS:
        rows=[r for (name,_),r in latest.items() if name==retriever]
        metrics.append({'retriever':retriever,'completed':len(rows),'expected':len(_selected_rows(args)),
            'strict_queries':sum(bool(r.get('references',{}).get('strict')) for r in rows),
            'extended_queries':sum(bool(r.get('references',{}).get('extended')) for r in rows),
            'mean_latency_ms':statistics.mean((r.get('latency_ms') or r.get('wall_ms') or r.get('elapsed_ms'))
                for r in rows if (r.get('latency_ms') or r.get('wall_ms') or r.get('elapsed_ms')) is not None)
                if any((r.get('latency_ms') or r.get('wall_ms') or r.get('elapsed_ms')) is not None for r in rows) else None})
    extraction_summary={key:{'completed':value['completed'],'expected':value['expected'],'pending':value['pending'],
        'valid':value['valid'],'invalid':value['invalid'],'recoverable_errors':value['recoverable_errors'],
        'definitive_errors':value['definitive_errors'],'not_evaluable':value['not_evaluable'],'elapsed_ms':value['elapsed_ms']}
        for key,value in stages.items() if key.startswith(('rag:','oracle:'))}
    comparison_counts=Counter()
    if comparison_csv.exists():
        with comparison_csv.open(encoding='utf-8',newline='') as stream:
            comparison_counts=Counter(r.get('comparison_status') for r in csv.DictReader(stream))
    selection_counts=Counter(r.get('status') for r in _read(args.output/'selection_results.jsonl'))
    selection_metrics=list(csv.DictReader((args.output/'selection_metrics.csv').open(encoding='utf-8'))) if (args.output/'selection_metrics.csv').exists() else []
    selection_global={r.get('retriever'):r for r in selection_metrics if r.get('field_id')=='__GLOBAL__'}
    verification_rows=list(csv.DictReader((args.output/'verification_results.csv').open(encoding='utf-8'))) \
        if (args.output/'verification_results.csv').exists() else []
    corpus_total={}
    corpus_csv=args.output/'corpus_metrics.csv'
    if corpus_csv.exists():
        with corpus_csv.open(encoding='utf-8',newline='') as stream:
            corpus_total=next((r for r in csv.DictReader(stream) if r.get('call_id')=='__TOTAL__'),{})
    tokens={'input':0,'output':0,'reasoning':0,'cached_input':0};llm_time=0.0
    for path in (args.output/'runs/artifacts/extract').glob('*/*/*/raw-response-01.json'):
        try: raw=json.loads(path.read_text(encoding='utf-8'))
        except (OSError,ValueError):continue
        for source,target in [('input_tokens','input'),('output_tokens','output'),('reasoning_tokens','reasoning'),('cached_input_tokens','cached_input')]:
            if isinstance(raw.get(source),int):tokens[target]+=raw[source]
        llm_time+=raw.get('total_ms') or 0
    summary={'schema_version':'exp-001-lite-run-summary-v2','experiment_id':'EXP-001-LITE',
        'status':{'stages':stages,'retrieval':metrics,'selection_statuses':dict(selection_counts),
            'comparison_statuses':dict(comparison_counts),'verification_rows':len(verification_rows),
            'reference_comparability':dict(reference_counts),'reference_comparability_by_field':reference_by_field,
            'selection_metrics_global':selection_global,
            'comparison_statuses_by_model':{model:dict(Counter(r.get('comparison_status') for r in comparison_rows
                if r.get('model')==model)) for model in MODELS},
            'oracle_plan_statuses':dict(Counter(r.get('status') for r in oracle_plan)),
            'oracle_result_statuses':dict(Counter(r.get('status') for r in oracle_runs))},
        'corpus_metrics':corpus_total,'usage':{'provider_tokens':tokens,'provider_time_ms':llm_time},
        'pending':[f'{key}: {value["pending"]}/{value["expected"]}' for key,value in stages.items() if value['pending']],
        'generated_at':time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    _write_atomic(args.output/'execution_summary.json',summary)
    report_lines=['# EXP-001-LITE-RUN — Informe preliminar','',
        '## Cobertura experimental','',
        f"- {state['primary_calls']} convocatorias y {state['primary_pairs']} pares convocatoria-campo.",
        f"- Referencias Astra: {dict(reference_counts)}.",
        f"- BM25 completadas: {stages['retrieval:bm25']['completed']}/200; E5: {stages['retrieval:e5']['completed']}/200; RRF: {stages['retrieval:rrf']['completed']}/200.",
        f"- Extracciones RAG: Qwen {stages['rag:qwen']['completed']}/200; Ministral {stages['rag:ministral']['completed']}/200; Luna {stages['rag:luna']['completed']}/200.",
        f"- Contexto oráculo: {sum(r.get('status')=='ready' for r in oracle_plan)} listos; 22 no evaluables congelados.",
        f"- Comparaciones disponibles: {comparison_count}; verificaciones persistidas: {len(verification_rows)}.",'',
        '## Recuperación','',
        '| Recuperador | Consultas completadas | Evaluables estrictas | Evaluables ampliadas | Latencia media ms |',
        '|---|---:|---:|---:|---:|']
    for row in metrics:report_lines.append(f"| {row['retriever']} | {row['completed']}/{row['expected']} | {row['strict_queries']} | {row['extended_queries']} | {row['mean_latency_ms'] if row['mean_latency_ms'] is not None else 'n/d'} |")
    retrieval_csv=list(csv.DictReader((args.output/'retrieval_metrics.csv').open(encoding='utf-8'))) if (args.output/'retrieval_metrics.csv').exists() else []
    global_retrieval={(r.get('retriever'),r.get('reference_level')):r for r in retrieval_csv if r.get('field_id')=='__GLOBAL__'}
    for level in ('strict','extended'):
        report_lines += ['',f'### Referencia {level}','',
            '| Recuperador | Consultas evaluables | Evidencias evaluables | Recall@5 | Recall@10 | Recall@30 | Hit@30 | MRR |',
            '|---|---:|---:|---:|---:|---:|---:|---:|']
        for retriever in RETRIEVERS:
            row=global_retrieval.get((retriever,level),{})
            report_lines.append(f"| {retriever} | {row.get('queries_evaluable','0')} | {row.get('references_evaluable','0')} | {row.get('recall5_mean','n/d')} | {row.get('recall10_mean','n/d')} | {row.get('recall30_mean','n/d')} | {row.get('hit30_mean','n/d')} | {row.get('rr_mean','n/d')} |")
    report_lines += ['', '## Selección, extracción y comparación','',
        f"- Resultados de selección archivados: {dict(selection_counts)}.",
        f"- Recall de bundles global por recuperador: {selection_global}.",
        f"- Estados de concordancia con Astra: {dict(comparison_counts)}.",
        f"- Concordancia por modelo: {summary['status']['comparison_statuses_by_model']}.",
        '| Modelo | Completados | Válidos | Inválidos | Errores recuperables | Errores definitivos | Pendientes |',
        '|---|---:|---:|---:|---:|---:|---:|']
    for model in MODELS:
        row=stages[f'rag:{model}'];report_lines.append(f"| {model} | {row['completed']}/{row['expected']} | {row['valid']} | {row['invalid']} | {row['recoverable_errors']} | {row['definitive_errors']} | {row['pending']} |")
    report_lines += [
        '- La concordancia se interpreta frente al silver de Astra, no frente a un gold standard validado.',
        f"- Índice corpus PREP: {corpus_total.get('unique_indexed_documents','n/d')} documentos únicos, {corpus_total.get('chunks','n/d')} chunks; procesamiento/indexación reutilizados.",'',
        '## Eficiencia y errores','',
        f"- Tiempo acumulado reportado en artefactos generativos: {llm_time/1000:.1f} s; tokens registrados: {tokens}.",
        '- La latencia y tokens ausentes se mantienen como no disponibles; no se imputan.',
        f"- Casos pendientes: {len(summary['pending'])} categorías de etapa.",'',
        '## Reanudación','',
        '`python scripts/exp_001_lite/run_lite.py status` muestra el estado persistido.',
        '`python scripts/exp_001_lite/run_lite.py report` regenera este resumen sin inferencias.']
    (args.output/'RUN_REPORT.md').write_text('\n'.join(report_lines)+'\n',encoding='utf-8')
    manifest_path=args.output/'experiment_manifest.json'
    if manifest_path.exists():
        manifest=json.loads(manifest_path.read_text(encoding='utf-8'));manifest['cli_run_summary_sha256']=rl.sha256_file(args.output/'execution_summary.json')
        _write_atomic(manifest_path,manifest)
    print(f"Informe actualizado: {args.output/'RUN_REPORT.md'}")
    return 0


def _checkpoint(args,stage,status,detail=None):
    _append_jsonl(args.output/'execution_checkpoints.jsonl',{'experiment_id':'EXP-001-LITE',
        'stage':stage,'status':status,'pid':os.getpid(),'timestamp':time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'detail':detail or {}})


def orchestrate(args):
    selected_models=[x.strip() for x in args.models.split(',') if x.strip()]
    selected_retrievers=[x.strip() for x in args.retrievers.split(',') if x.strip()]
    selected_stages=[x.strip() for x in args.stages.split(',') if x.strip()]
    unknown=set(selected_models)-set(MODELS)
    if unknown: raise ValueError(f'Modelos no reconocidos: {sorted(unknown)}')
    if selected_retrievers==['all']:selected_retrievers=list(RETRIEVERS)
    if set(selected_retrievers)-set(RETRIEVERS):raise ValueError('Recuperadores permitidos: bm25,e5,rrf,all.')
    valid_stages={'retrieval','selection','extraction','oracle','verification','compare','report'}
    if set(selected_stages)-valid_stages:raise ValueError(f'Etapas no reconocidas: {sorted(set(selected_stages)-valid_stages)}')
    if args.dry_run:
        print(json.dumps({'command':'run','models':selected_models,'retrievers':selected_retrievers,
            'stages':selected_stages,'limit':args.limit,'retry_errors':args.retry_errors,
            'expected_order':['check',*selected_stages]},indent=2));return 0
    checks=check_environment(args);print('Comprobación inicial: '+json.dumps(checks,ensure_ascii=False,sort_keys=True))
    results=[]
    for stage in selected_stages:
        try:
            if stage=='retrieval':
                for retriever in selected_retrievers:
                    _checkpoint(args,f'retrieval:{retriever}','started')
                    try: code=run_retrieval(args,[retriever])
                    except Exception as exc:
                        code=2;print(f'Recuperación {retriever}: {type(exc).__name__}: {exc}',file=sys.stderr)
                    results.append(code)
                    _checkpoint(args,f'retrieval:{retriever}','completed' if code==0 else 'partial')
            elif stage=='selection':
                _checkpoint(args,stage,'started');code=run_selection(args);results.append(code)
                _checkpoint(args,stage,'completed' if code==0 else 'partial')
            elif stage=='extraction':
                for model in ('qwen','ministral','luna'):
                    if model not in selected_models: continue
                    _checkpoint(args,f'extraction:{model}','started')
                    try: code=run_extraction(args,model,'rag')
                    except Exception as exc:
                        code=2;print(f'{model}: {type(exc).__name__}: {exc}',file=sys.stderr)
                        _append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':'extraction','model':model,
                            'status':_error_category(exc),'error_type':type(exc).__name__,'error':str(exc)})
                    results.append(code);_checkpoint(args,f'extraction:{model}','completed' if code==0 else 'partial')
            elif stage=='oracle':
                try: run_oracle_build(args)
                except Exception as exc: print(f'Oráculo: {type(exc).__name__}: {exc}',file=sys.stderr);results.append(2)
                for model in ('qwen','ministral','luna'):
                    if model not in selected_models:continue
                    try: results.append(run_extraction(args,model,'oracle'))
                    except Exception as exc: print(f'Oráculo {model}: {type(exc).__name__}: {exc}',file=sys.stderr);results.append(2)
            elif stage=='verification':
                configs=[(a,b) for a,b in VERIFY_CONFIGS if a in selected_models and b in selected_models]
                if configs:results.append(run_verification(args,configs))
            elif stage=='compare':results.append(run_compare(args))
            elif stage=='report':results.append(build_report(args))
        except KeyboardInterrupt:
            _checkpoint(args,stage,'interrupted');raise
        except Exception as exc:
            results.append(2);print(f'{stage}: {type(exc).__name__}: {exc}',file=sys.stderr)
            _checkpoint(args,stage,'blocked',{'type':type(exc).__name__,'message':str(exc)})
    if 'report' not in selected_stages: _checkpoint(args,'run','completed_with_partial_stages',{'return_codes':results})
    return 2 if any(code!=0 for code in results) else 0


def _check_exit_code(results):
    general=results.get('general',{})
    if (not general.get('config_exists') or not general.get('sample_exists') or not general.get('results_writable')
        or not general.get('manifest_exists') or not general.get('corpus_exists')
        or any(not v for v in general.get('dependencies',{}).values())):
        return 1
    checks=[v for k,v in results.items() if k!='general']
    def ok(item):
        if 'error' in item and item['error']:return False
        for key in ('driver_communication','cuda_available','service','available','corpus_exists',
                    'rag_index_exists','embedding_index_exists','synchronized','authenticated'):
            if key in item and item[key] is False:return False
        if 'models' in item and any(not x.get('available') or not x.get('digest_matches') for x in item['models'].values()):return False
        if 'models' in item and any(x.get('smoke_error') for x in item['models'].values()):return False
        if 'isolation_configured' in item and item['isolation_configured'] is False:return False
        if 'version_matches' in item and item['version_matches'] is False:return False
        if 'models' in item and any('smoke_inference' in x and x.get('smoke_inference') is not True for x in item['models'].values()):return False
        return True
    return 0 if all(ok(x) for x in checks) else 2


def _print_checks(results,verbose=False):
    print('EXP-001-LITE | comprobación de entorno')
    for section,value in results.items():
        if section=='ollama':
            print(f"Ollama: servicio={'disponible' if value.get('service') else 'no disponible'}")
            for model,item in value.get('models',{}).items():
                print(f"  {model} ({item['name']}): disponible={item.get('available')} digest_ok={item.get('digest_matches')}"
                    + (f" GPU_confirmada={item.get('gpu_runtime_confirmed')}" if 'gpu_runtime_confirmed' in item else ''))
        elif section=='codex':
            print(f"Codex CLI: disponible={value.get('available')} versión={value.get('version')} autenticación_configurada={value.get('authenticated')} modelo={value.get('model')} effort={value.get('reasoning_effort')}")
        elif section=='gpu':
            print(f"GPU: nvidia-smi={value.get('nvidia_smi')} driver={value.get('driver_communication')} CUDA={value.get('cuda_available')} dispositivo={value.get('gpu_name') or value.get('torch_gpu_name')} memoria_libre_MiB={value.get('memory_free_mib') or value.get('torch_memory_free_mib')}")
        elif section=='indexes':
            print(f"Índices: corpus={value.get('corpus_exists')} RAG={value.get('rag_index_exists')} embeddings={value.get('embedding_index_exists')} sincronizado={value.get('synchronized')} chunks={value.get('chunk_count')} perfil={value.get('profile_id')}")
        else: print(f"General: {json.dumps(value,ensure_ascii=False,sort_keys=True)}")
        if verbose and value.get('error'):print(f"  detalle: {value['error']}")
    return _check_exit_code(results)


def cli_main(argv=None):
    parser=make_parser()
    args=parser.parse_args(argv)
    if args.limit is not None and args.limit<1: parser.error('--limit debe ser mayor que cero.')
    if args.command=='run':
        if args.dry_run:return orchestrate(args)
        try:
            with _runner_lock(args.output):return orchestrate(args)
        except KeyboardInterrupt:
            try:_checkpoint(args,'run','interrupted')
            except Exception:pass
            print('Ejecución interrumpida; resultados completados y checkpoints conservados.',file=sys.stderr)
            return 130
        except Exception as exc:
            print(f'Error bloqueante: {type(exc).__name__}: {exc}',file=sys.stderr)
            _append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':'run','status':_error_category(exc),
                'error_type':type(exc).__name__,'error':str(exc)})
            return 1
    if args.command=='status':return print_status(args)
    if args.command=='check':
        results=check_environment(args);return _print_checks(results,args.verbose)
    if args.dry_run:
        if args.command=='retrieval':return run_retrieval(args,[args.retriever] if args.retriever!='all' else list(RETRIEVERS))
        if args.command=='selection':return run_selection(args)
        if args.command=='extraction':return run_extraction(args,args.model,'rag')
        if args.command=='oracle':return run_extraction(args,args.model,'oracle')
        if args.command=='verification':
            if args.all:configs=list(VERIFY_CONFIGS)
            elif args.extractor and args.verifier:configs=[(args.extractor,args.verifier)]
            else:parser.error('Indique --extractor y --verifier, o --all.')
            return run_verification(args,configs)
        if args.command=='compare':return run_compare(args)
        if args.command=='report':print('Dry-run: leerá resultados persistidos y actualizará CSV/RUN_REPORT.md.');return 0
    try:
        with _runner_lock(args.output):
            if args.command=='retrieval':
                names=list(RETRIEVERS) if args.retriever=='all' else [args.retriever]
                results=[]
                for name in names:
                    try:results.append(run_retrieval(args,[name]))
                    except Exception as exc:
                        print(f'{name}: {type(exc).__name__}: {exc}',file=sys.stderr);results.append(2)
                return 2 if any(x!=0 for x in results) else 0
            if args.command=='selection':return run_selection(args)
            if args.command=='extraction':return run_extraction(args,args.model,'rag')
            if args.command=='oracle':
                run_oracle_build(args);return run_extraction(args,args.model,'oracle')
            if args.command=='verification':
                if args.all:configs=list(VERIFY_CONFIGS)
                elif args.extractor and args.verifier:configs=[(args.extractor,args.verifier)]
                else:parser.error('Indique --extractor y --verifier, o --all.')
                return run_verification(args,configs)
            if args.command=='compare':return run_compare(args)
            if args.command=='report':return build_report(args)
    except KeyboardInterrupt:
        try:_checkpoint(args,args.command,'interrupted')
        except Exception:pass
        print('Ejecución interrumpida; resultados completados y checkpoints conservados.',file=sys.stderr)
        return 130
    except (ValueError,FileNotFoundError) as exc:
        print(f'Configuración o dependencia no disponible: {type(exc).__name__}: {exc}',file=sys.stderr)
        _append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':args.command,'status':_error_category(exc),
            'error_type':type(exc).__name__,'error':str(exc)})
        return 1
    except Exception as exc:
        print(f'Error de ejecución: {type(exc).__name__}: {exc}',file=sys.stderr)
        _append_jsonl(args.output/'runs/operational_errors.jsonl',{'stage':args.command,'status':_error_category(exc),
            'error_type':type(exc).__name__,'error':str(exc)})
        if args.verbose:traceback.print_exc()
        return 2
    return 0
