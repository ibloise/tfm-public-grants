#!/usr/bin/env python3
"""CLI de preparación, clasificación y recuperación piloto AGENT-001."""
from __future__ import annotations
import argparse,csv,hashlib,json,sys,time,zipfile
from collections import defaultdict
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from public_grants.agent001.classification import (CLASSIFIER_VERSION,CallClassificationStore,
    CallClassifier,CallRepository,build_call_context,FIELDS)
from public_grants.agent001.search import CallSearchIndex,CallSearchService
from public_grants.agent001.review import HumanReviewStore
from public_grants.rag.embeddings import SentenceTransformerProvider
from public_grants.rag.retrieval import LexicalRetriever
from public_grants.llm import OllamaProvider

DEFAULT_CORPUS=ROOT/'corpus_exp001'
OUT=ROOT/'reports'/'agent-001'
MODELS={'qwen':'qwen3.5:9b','ministral':'ministral-3:8b'}
SEED=1701
QUERIES=ROOT/'src'/'public_grants'/'agent001'/'data'/'evaluation-queries-v1.json'

def _read(path,default=None):
    try:return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError,ValueError):return default

def _write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2,default=str)+'\n',encoding='utf-8');temp.replace(path)

def _append(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a',encoding='utf-8') as stream:stream.write(json.dumps(value,ensure_ascii=False,sort_keys=True,default=str)+'\n')

def _pilot_path(output):return Path(output)/'pilot.json'

def _select_pilot(calls,limit=20,seed=SEED):
    groups=defaultdict(list)
    for call in calls:
        group=str(call.get('programme') or call.get('source') or 'unknown')
        groups[group].append(call)
    for group,items in groups.items():
        items.sort(key=lambda c:hashlib.sha256(f"{seed}|{c['source']}|{c['identifier']}".encode()).hexdigest())
    selected=[];keys=sorted(groups)
    while len(selected)<min(limit,len(calls)):
        changed=False
        for key in keys:
            if groups[key]:selected.append(groups[key].pop(0));changed=True
            if len(selected)>=min(limit,len(calls)):break
        if not changed:break
    return selected

def _contexts(corpus,limit):
    repo=CallRepository(corpus);calls=_select_pilot(repo.calls(),limit)
    rag_path=Path(corpus)/'rag'/'rag.sqlite3'
    retriever=LexicalRetriever(corpus,read_only=True) if rag_path.is_file() else None
    rows=[]
    for call in calls:
        full=repo.get(call['source'],call['identifier']) or call
        prepared=build_call_context(full,repo,retriever=retriever)
        rows.append((full,prepared))
    return rows

def _operational_retriever(corpus):
    rag_path=Path(corpus)/'rag'/'rag.sqlite3'
    return LexicalRetriever(corpus,read_only=True) if rag_path.is_file() else None

def prepare(args):
    corpus=Path(args.corpus).resolve();rows=_contexts(corpus,args.limit)
    if not rows:raise RuntimeError(f'No hay convocatorias en {corpus}')
    if args.dry_run:
        for call,prepared in rows:print(f"{call['source']} · {call['identifier']} · {call['title']} · context={prepared['fingerprint'][:12]}")
        print(f'Dry-run: {len(rows)} convocatorias; no se guardó ningún archivo.')
        return
    output=Path(args.output);items=[]
    for call,prepared in rows:
        filename=f"{call['source']}-{hashlib.sha256(str(call['identifier']).encode()).hexdigest()[:12]}-{prepared['fingerprint'][:16]}.json"
        context_path=output/'contexts'/filename;context_path.parent.mkdir(parents=True,exist_ok=True)
        _write(context_path,{'context':prepared['context'],'fingerprint':prepared['fingerprint'],'references':prepared['references']})
        items.append({'source':call['source'],'identifier':call['identifier'],'title':call['title'],
            'programme':call.get('programme'),'context_fingerprint':prepared['fingerprint'],
            'context_path':str(context_path.relative_to(output)),'closing_date':call.get('closing_date')})
    manifest={'experiment':'AGENT-001','version':'agent-001-pilot-v1','seed':SEED,'requested_limit':args.limit,
        'sample_count':len(items),'corpus':str(corpus),'classifier_version':CLASSIFIER_VERSION,
        'created_at':datetime.now(timezone.utc).isoformat(),'calls':items}
    _write(_pilot_path(output),manifest);print(f"Preparadas {len(items)} convocatorias en {_pilot_path(output)}")

def _prepared_for(output,item):
    path=Path(output)/item['context_path'];data=_read(path)
    if not data:raise FileNotFoundError(f'Falta contexto congelado {path}; ejecute prepare.')
    serialized=json.dumps(data['context'],ensure_ascii=False,sort_keys=True,separators=(',',':'))
    fingerprint=hashlib.sha256(serialized.encode()).hexdigest()
    if fingerprint!=item['context_fingerprint']:raise RuntimeError(f'Fingerprint de contexto no coincide: {item["identifier"]}')
    return {'context':data['context'],'serialized':serialized,'fingerprint':fingerprint,'references':data.get('references',[])}

def status(args):
    corpus=Path(args.corpus).resolve();output=Path(args.output);pilot=_read(_pilot_path(output),{}) or {}
    print(f"Corpus: {corpus}\nPiloto: {len(pilot.get('calls',[]))}/{pilot.get('requested_limit','—')}")
    if pilot.get('calls'):
        store=CallClassificationStore(corpus)
        for model in MODELS:
            rows=[r for r in store.rows() if r['model']==model]
            counts=defaultdict(int)
            for row in rows:counts[row['execution_status']]+=1
            print(f'{model}: {dict(counts)}; registrado={len(rows)}')
        index=CallSearchIndex(corpus)
        print('Perfiles de índice:',[x['profile'] for x in index.profiles()])

def classify(args):
    corpus=Path(args.corpus).resolve();output=Path(args.output)
    pilot=_read(_pilot_path(output),{})
    if not pilot:raise RuntimeError('No existe piloto; ejecute prepare primero.')
    if args.model not in MODELS:raise ValueError(f'Modelo no soportado: {args.model}')
    limit=min(args.limit,len(pilot['calls'])) if args.limit else len(pilot['calls'])
    store=CallClassificationStore(corpus)
    existing=store.for_pilot(pilot,model=args.model)
    selected=pilot['calls'][:limit]
    pending=[]
    for item in selected:
        key=(item['source'],str(item['identifier']),args.model)
        prior=existing.get(key)
        if prior and prior['execution_status']=='completed':continue
        if prior and not args.retry_errors:continue
        pending.append(item)
    if args.dry_run:
        for item in selected:
            prepared=_prepared_for(output,item);print(f"{args.model} · {item['identifier']} · {len(prepared['serialized'])} caracteres · {prepared['fingerprint'][:12]}")
        print(f'Dry-run: {len(pending)} casos pendientes, sin inicializar proveedor ni inferir.')
        return 0
    if not pending:
        print(f'{args.model}: no hay casos pendientes; no se inicializa Ollama.')
        for item in selected:
            key=(item['source'],str(item['identifier']),args.model);prior=existing.get(key)
            if prior and prior['execution_status']!='completed':
                error=_read_json(prior.get('error'))
                print(f"{item['identifier']} · Error anterior conservado · {error.get('type','Error')} · {error.get('message','Sin detalle')}")
        return 1 if any((existing.get((x['source'],str(x['identifier']),args.model)) or {}).get('execution_status')!='completed' for x in selected) else 0
    provider=OllamaProvider()
    try:
        identity=_initialize_local_model(MODELS[args.model],provider)
    except Exception as exc:
        print(f"Error operativo de inicialización · {type(exc).__name__} · {exc}",file=sys.stderr)
        return 1
    print(f"Modelo confirmado · {identity['model']} · digest={identity['digest']} · GPU={identity['processor']} · contexto={identity['context_length']}")
    store.ensure_schema();repo=CallRepository(corpus)
    classifier=CallClassifier(provider,model=MODELS[args.model],model_key=args.model,store=store,output_root=output)
    failures=0;operational_streak=0
    for i,item in enumerate(selected,1):
        key=(item['source'],str(item['identifier']),args.model)
        prior=existing.get(key)
        if prior and prior['execution_status']=='completed':
            print(f"[{i}/{len(selected)}] {args.model} {item['identifier']} · Clasificación previamente completada")
            continue
        if prior and not args.retry_errors:
            error=_read_json(prior.get('error'))
            print(f"[{i}/{len(selected)}] {args.model} {item['identifier']} · Error anterior conservado · {error.get('type','Error')} · {error.get('message','Sin detalle')}")
            failures+=1;operational_streak=0;continue
        call=repo.get(item['source'],item['identifier'])
        prepared=_prepared_for(output,item);started=time.perf_counter()
        result=classifier.classify(call,prepared,retry_errors=args.retry_errors)
        elapsed=(time.perf_counter()-started)*1000
        status=result.get('status')
        if status=='skipped_completed':
            print(f"[{i}/{len(selected)}] {args.model} {item['identifier']} · Clasificación previamente completada · {elapsed:.0f} ms")
            operational_streak=0;continue
        if status=='skipped_error':
            latest=store.for_pilot(pilot,model=args.model).get(key,{})
            error=_read_json(latest.get('error'))
            print(f"[{i}/{len(selected)}] {args.model} {item['identifier']} · Error anterior conservado · {error.get('type','Error')} · {error.get('message','Sin detalle')}")
            failures+=1;operational_streak=0;continue
        if status=='completed':
            print(f"[{i}/{len(selected)}] {args.model} {item['identifier']} · Clasificación completada · {elapsed:.0f} ms")
            operational_streak=0;continue
        error=result.get('error') or {};error_type=error.get('type','Error');message=error.get('message','Sin detalle')
        failures+=1
        if error_type=='invalid_classification':
            print(f"[{i}/{len(selected)}] {args.model} {item['identifier']} · Respuesta inválida · {error_type} · {message} · {elapsed:.0f} ms")
            operational_streak=0
        else:
            print(f"[{i}/{len(selected)}] {args.model} {item['identifier']} · Error nuevo de inferencia · {error_type} · {message} · {elapsed:.0f} ms")
            operational_streak+=1
            if operational_streak>=3:
                print('Bloque interrumpido tras tres errores operativos consecutivos.',file=sys.stderr)
                return 1
    print(f'Bloque {args.model}: {len(selected)} convocatorias, fallos/no completados={failures}.')
    return 1 if failures else 0

def _initialize_local_model(model,provider):
    scripts_dir=ROOT/'scripts'
    if str(scripts_dir) not in sys.path:sys.path.insert(0,str(scripts_dir))
    import exp_002_lite
    return exp_002_lite._ensure_local_model_loaded(model,provider)

def _embedding_provider(corpus):
    import sqlite3
    path=Path(corpus)/'rag'/'embeddings.sqlite3'
    if not path.is_file():raise FileNotFoundError(f'No existe el perfil de embeddings {path}')
    with sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro',uri=True) as db:
        row=db.execute('SELECT model,effective_revision,operational_config_json FROM embedding_profiles ORDER BY created_at DESC LIMIT 1').fetchone()
    if not row:raise RuntimeError('No se encontró un modelo de embeddings configurado.')
    model,revision,config=row;config=_read_json(config)
    embedder=SentenceTransformerProvider(config.get('model_location') or model,revision=revision,
        device='cuda',allow_download=False,batch_size=int(config.get('batch_size') or 32))
    if getattr(getattr(embedder.model,'device',None),'type',None)!='cuda':
        raise RuntimeError('CUDA no está confirmada para embeddings; no se ejecutará en CPU.')
    return embedder

def _read_json(value):
    try:return json.loads(value) if value else {}
    except ValueError:return {}

def build_index(args):
    corpus=Path(args.corpus).resolve();output=Path(args.output)
    repo=CallRepository(corpus);calls=repo.calls()
    if getattr(args,'source',None):calls=[c for c in calls if c['source']==args.source]
    if getattr(args,'identifier',None):calls=[c for c in calls if str(c['identifier']) in set(args.identifier)]
    if getattr(args,'limit',None):calls=calls[:args.limit]
    store=CallClassificationStore(corpus);store.ensure_schema()
    index=CallSearchIndex(corpus)
    operational_version='operational-v1'
    compatible={}
    for call in calls:
        prepared=build_call_context(repo.get(call['source'],call['identifier']) or call,repo,
            retriever=_operational_retriever(corpus))
        row=store.completed(call['source'],call['identifier'],'qwen',prepared['fingerprint'],CLASSIFIER_VERSION)
        if row:
            row['characterization']=_read_json(row.get('characterization_json'))
            compatible[(call['source'],str(call['identifier']))]=row
    if args.dry_run:
        print(f"Dry-run corpus: baseline y enriched:qwen:{operational_version} para {len(calls)} convocatorias. Clasificaciones compatibles: {len(compatible)}; fallback original: {len(calls)-len(compatible)}.")
        return 0
    embedder=_embedding_provider(corpus)
    output.mkdir(parents=True,exist_ok=True)
    def build_and_record(model,classifications=None):
        result=index.build(calls,embedder,model=model,classifications=classifications)
        print(result)
        _append(output/'logs'/'index-builds.jsonl',{'created_at':datetime.now(timezone.utc).isoformat(),**result})
    print('Actualizando perfil baseline:operational-v1…')
    result=index.build(calls,embedder,model='baseline',version=operational_version,profile_name='baseline:operational-v1')
    print(result);_append(output/'logs'/'index-builds.jsonl',{'created_at':datetime.now(timezone.utc).isoformat(),**result})
    print(f'Actualizando perfil enriched:qwen:{operational_version} con fallback original…')
    result=index.build(calls,embedder,model='qwen',version=operational_version,profile_name=f'enriched:qwen:{operational_version}',classifications=compatible)
    print(result)
    _append(output/'logs'/'index-builds.jsonl',{'created_at':datetime.now(timezone.utc).isoformat(),**result})

def corpus_status(args):
    corpus=Path(args.corpus).resolve();repo=CallRepository(corpus);calls=repo.calls()
    store=CallClassificationStore(corpus);index=CallSearchIndex(corpus)
    rows=store.rows(); profiles=index.profiles();retriever=_operational_retriever(corpus)
    pending_classification=[]
    for call in calls:
        prepared=build_call_context(repo.get(call['source'],call['identifier']) or call,repo,retriever=retriever)
        if not store.completed(call['source'],call['identifier'],'qwen',prepared['fingerprint'],CLASSIFIER_VERSION):
            pending_classification.append({'source':call['source'],'identifier':call['identifier']})
    profile_names=sorted({p['profile'] for p in profiles}|{'baseline:operational-v1','enriched:qwen:operational-v1'})
    print(json.dumps({'corpus_calls':len(calls),'classifications':len(rows),
        'indexes':{p['profile']:p['document_count'] for p in profiles},
        'not_classified':pending_classification,
        'not_indexed':{profile:[{'source':c['source'],'identifier':c['identifier']} for c in calls
          if not index.contains(profile,c['source'],c['identifier'])] for profile in profile_names},
        'profiles':profile_names},ensure_ascii=False,indent=2))

def classify_corpus(args):
    corpus=Path(args.corpus).resolve();repo=CallRepository(corpus);store=CallClassificationStore(corpus)
    retriever=_operational_retriever(corpus)
    calls=repo.calls()
    if args.source:calls=[c for c in calls if c['source']==args.source]
    if args.identifier:calls=[c for c in calls if str(c['identifier']) in set(args.identifier)]
    pending=[]
    for call in calls:
        full=repo.get(call['source'],call['identifier']) or call
        prepared=build_call_context(full,repo,retriever=retriever)
        if not store.completed(call['source'],call['identifier'],args.model,prepared['fingerprint'],CLASSIFIER_VERSION):
            pending.append((full,prepared))
    if args.limit:pending=pending[:args.limit]
    if args.dry_run:
        for call,prepared in pending:print(f"Pendiente {call['source']}:{call['identifier']} · {prepared['fingerprint'][:12]}")
        print(f'Dry-run: {len(pending)} clasificaciones pendientes; no se inicializa proveedor.')
        return 0
    if not pending:
        print('No hay clasificaciones pendientes compatibles.');return 0
    provider=OllamaProvider()
    try:identity=_initialize_local_model(MODELS[args.model],provider)
    except Exception as exc:
        print(f'Error operativo de inicialización · {type(exc).__name__} · {exc}',file=sys.stderr);return 1
    print(f"Modelo confirmado · {identity['model']} · GPU={identity['processor']}")
    store.ensure_schema();classifier=CallClassifier(provider,model=MODELS[args.model],model_key=args.model,
        store=store,output_root=Path(args.output),classifier_version=CLASSIFIER_VERSION)
    failures=0
    for i,(call,prepared) in enumerate(pending,1):
        result=classifier.classify(call,prepared,retry_errors=args.retry_errors)
        print(f"[{i}/{len(pending)}] {call['source']}:{call['identifier']} · {result.get('status')}")
        if result.get('status') not in ('completed','skipped_completed'):failures+=1
    return 1 if failures else 0

def evaluate_search(args):
    corpus=Path(args.corpus).resolve();output=Path(args.output);queries=_read(QUERIES,[])
    embedder=_embedding_provider(corpus);index=CallSearchIndex(corpus);service=CallSearchService(index,embedder)
    profiles=['baseline',*(f'enriched:{m}:{CLASSIFIER_VERSION}' for m in MODELS)]
    missing=[p for p in profiles if p not in {x['profile'] for x in index.profiles()}]
    if missing:raise RuntimeError(f'Faltan perfiles: {missing}; ejecute index tras completar las clasificaciones.')
    count=0
    for query in queries:
        for profile in profiles:
            started=time.perf_counter();results=service.search_calls(query['profile'],top_k=args.top_k,index_profile=profile)
            _append(output/'search_runs.jsonl',{'query_id':query['query_id'],'query':query['profile'],
                'profile':profile,'elapsed_ms':(time.perf_counter()-started)*1000,'results':results})
            count+=1;print(f"[{count}/{len(queries)*len(profiles)}] {query['query_id']} · {profile} · {len(results)} resultados")

def _exports(args):
    corpus=Path(args.corpus).resolve();output=Path(args.output);output.mkdir(parents=True,exist_ok=True)
    store=CallClassificationStore(corpus);repo=CallRepository(corpus)
    calls={(c['source'],str(c['identifier'])):c for c in repo.calls()};by_key={}
    selected=_read(_pilot_path(output),{}) or {}
    by_key=store.for_pilot(selected)
    functional=[]
    for (source,ident,model),row in sorted(by_key.items()):
        official=calls.get((source,ident),{});chars=_read_json(row.get('characterization_json'))
        functional.append({'source':source,'identifier':ident,'model':model,'classifier_version':row['classifier_version'],
            'execution_status':row['execution_status'],'error':row.get('error'),
            'created_at':row['created_at'],'title':official.get('title'),'description':official.get('description'),
            'programme':official.get('programme'),'status':official.get('status'),'opening_date':official.get('opening_date'),
            'closing_date':official.get('closing_date'),'budget':official.get('budget'),'url':official.get('url'),
            'latency_ms':row.get('latency_ms'),'input_tokens':row.get('input_tokens'),'output_tokens':row.get('output_tokens'),**chars})
    included={(r['source'],r['identifier'],r['model']) for r in functional}
    for item in selected.get('calls',[]):
        source,ident=item['source'],str(item['identifier']);official=calls.get((source,ident),{})
        for model in MODELS:
            if (source,ident,model) in included:continue
            functional.append({'source':source,'identifier':ident,'model':model,'classifier_version':CLASSIFIER_VERSION,
                'execution_status':'pending','error':None,'created_at':None,'title':official.get('title'),
                'description':official.get('description'),'programme':official.get('programme'),
                'status':official.get('status'),'opening_date':official.get('opening_date'),
                'closing_date':official.get('closing_date'),'budget':official.get('budget'),'url':official.get('url'),
                'latency_ms':None,'input_tokens':None,'output_tokens':None,**{field:None for field in FIELDS}})
    fields=['source','identifier','model','classifier_version','execution_status','error','created_at','title','description','programme','status','opening_date','closing_date','budget','url','latency_ms','input_tokens','output_tokens',*FIELDS]
    with (output/'classifications.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(functional)
    _write_jsonl(output/'classifications.jsonl',functional)
    runs=[]
    path=output/'search_runs.jsonl'
    if path.is_file():
        for line in path.read_text(encoding='utf-8').splitlines():
            try:runs.append(json.loads(line))
            except ValueError:continue
    reviews=HumanReviewStore(output);search_rows=[]
    for run in runs:
        for position,result in enumerate(run.get('results',[]),1):
            feedback=reviews.get_search(run.get('query',''),result['source'],result['identifier'])
            search_rows.append({'query_id':run.get('query_id'),'query':run.get('query'),'profile':run.get('profile'),
                'position':position,'source':result['source'],'identifier':result['identifier'],'title':result['title'],
                'score':result['score'],'human_rating':feedback.get('rating') if feedback else None})
    with (output/'search_results.csv').open('w',encoding='utf-8-sig',newline='') as f:
        fields=['query_id','query','profile','position','source','identifier','title','score','human_rating']
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(search_rows)
    report=_report(functional,runs,reviews)
    (output/'REPORT.md').write_text(report,encoding='utf-8')
    config={'experiment':'AGENT-001','classifier_version':CLASSIFIER_VERSION,'models':MODELS,'seed':SEED,
        'sample_count':len(_read(_pilot_path(output),{}).get('calls',[])),'query_file':'evaluation-queries-v1.json'}
    _write(output/'configuration.json',config)
    archive=output/'AGENT-001-review.zip'
    selected=[output/n for n in ('classifications.csv','classifications.jsonl','search_results.csv','REPORT.md','configuration.json')]
    qcopy=output/'evaluation-queries.json';_write(qcopy,_read(QUERIES,[]));selected.append(qcopy)
    pilot=_read(_pilot_path(output),{}) or {}
    for item in pilot.get('calls',[]):
        context=output/item['context_path']
        if context.is_file():selected.append(context)
    with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED) as zf:
        for file in selected:
            if file.is_file():zf.write(file,file.relative_to(output))
    print(f'Exportación generada: {output}')

def _read_json(value):
    try:return json.loads(value) if value else {}
    except (ValueError,TypeError):return {}

def _write_jsonl(path,rows):
    with Path(path).open('w',encoding='utf-8') as f:
        for row in rows:f.write(json.dumps(row,ensure_ascii=False,sort_keys=True)+'\n')

def _report(classifications,runs,reviews):
    by_case=defaultdict(dict)
    for row in classifications:by_case[(row['source'],row['identifier'])][row['model']]=row
    lines=['# AGENT-001 — Informe del piloto','',f'Convocatorias clasificadas: {len(by_case)} · resultados de modelo: {len(classifications)}.','',
        '## Clasificaciones','']
    for (source,ident),models in sorted(by_case.items()):
        example=next(iter(models.values()))
        lines += [f"### {example.get('title') or ident}",f"`{ident}` · {source} · {example.get('programme') or 'Programa no indicado'}"]
        for model in ('qwen','ministral'):
            row=models.get(model)
            if not row:lines.append(f'- **{model.title()}**: pendiente.')
            elif row.get('execution_status')!='completed':lines.append(f"- **{model.title()}**: {row['execution_status']} · {row.get('error') or 'sin detalle'}")
            else:lines.append(f"- **{model.title()}** ({row.get('latency_ms') or 0:.0f} ms; {row.get('input_tokens') or '—'} tokens de entrada / {row.get('output_tokens') or '—'} de salida): {row.get('summary') or 'sin resumen'}")
        if models.get('qwen') and models.get('ministral'):
            for key,label in (('topics','Temáticas'),('sectors','Sectores'),('activities','Actividades'),
                ('target_entities','Destinatarios'),('geographic_scope','Ámbito geográfico'),
                ('participation_mode','Modalidad'),('funding_type','Financiación')):
                lines.append(f"- {label}: Qwen: {_human_list(models['qwen'].get(key) or [])} · Ministral: {_human_list(models['ministral'].get(key) or [])}")
        lines.append('')
    lines += ['## Consultas y rankings','']
    grouped=defaultdict(dict)
    for run in runs:grouped[run.get('query_id')][run.get('profile')]=run
    for query_id,profiles in grouped.items():
        first=next(iter(profiles.values()),{});lines += [f"### {query_id}: {first.get('query','')}",'']
        for profile,run in profiles.items():
            ranking=', '.join(f"{i}. {r['title']} (`{r['identifier']}`)" for i,r in enumerate(run.get('results',[])[:5],1)) or 'Sin resultados.'
            lines.append(f'- **{profile}**: {ranking} ({run.get("elapsed_ms",0):.0f} ms)')
        rankings={p:[r['identifier'] for r in run.get('results',[])] for p,run in profiles.items()}
        if len(rankings)>1:
            sets=[set(x) for x in rankings.values()]
            lines.append(f"- Coincidencia top 10: {len(set.intersection(*sets))}/{len(set.union(*sets))}.")
            tops={p:(ids[0] if ids else None) for p,ids in rankings.items()}
            lines.append(f"- Primer puesto: {', '.join(f'{p} → {ident or 'sin resultados'}' for p,ident in tops.items())}.")
        lines.append('')
    lines += ['## Valoraciones humanas','']
    class_reviews=_read(reviews.classifications,{}) or {};search_reviews=_read(reviews.search,{}) or {}
    lines.append(f"Clasificaciones valoradas: {len(class_reviews)}; resultados de búsqueda valorados: {len(search_reviews)}.")
    for review in class_reviews.values():lines.append(f"- {review.get('identifier')} · {review.get('model')}: {review.get('rating')} {('— '+review['observations']) if review.get('observations') else ''}")
    for review in search_reviews.values():lines.append(f"- Consulta ‘{review.get('query')}’ · {review.get('identifier')}: {review.get('rating')}")
    lines += ['', 'No se calculan precisión ni recall: no hay una referencia de relevancia adjudicada integrada.']
    return '\n'.join(lines)+'\n'

def _human_list(values):return ', '.join(str(x) for x in values) if values else 'Sin dato'

def parser():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    for name in ('prepare','classify','classify-corpus','evaluate-search','export'):
        sp=sub.add_parser(name);sp.add_argument('--corpus',default=str(DEFAULT_CORPUS));sp.add_argument('--output',default=str(OUT))
    sp=sub.add_parser('status',aliases=['coverage']);sp.add_argument('--corpus',default=str(DEFAULT_CORPUS));sp.add_argument('--output',default=str(OUT))
    sp=sub.add_parser('index',aliases=['sync']);sp.add_argument('--corpus',default=str(DEFAULT_CORPUS));sp.add_argument('--output',default=str(OUT))
    for name in ('prepare','classify'):
        sp=sub.choices[name];sp.add_argument('--limit',type=int,default=20);sp.add_argument('--dry-run',action='store_true')
    sub.choices['classify'].add_argument('--model',choices=tuple(MODELS),required=True)
    sub.choices['classify'].add_argument('--retry-errors',action='store_true')
    corpus_cls=sub.choices['classify-corpus'];corpus_cls.add_argument('--model',choices=tuple(MODELS),default='qwen')
    corpus_cls.add_argument('--source',choices=('bdns','sedia'));corpus_cls.add_argument('--id',dest='identifier',action='append')
    corpus_cls.add_argument('--limit',type=int);corpus_cls.add_argument('--retry-errors',action='store_true')
    corpus_cls.add_argument('--dry-run',action='store_true')
    sub.choices['index'].add_argument('--dry-run',action='store_true')
    sub.choices['index'].add_argument('--source',choices=('bdns','sedia'))
    sub.choices['index'].add_argument('--id',dest='identifier',action='append')
    sub.choices['index'].add_argument('--limit',type=int)
    sub.choices['status'].add_argument('--coverage',action='store_true')
    sub.choices['evaluate-search'].add_argument('--top-k',type=int,default=10)
    return p

def main(argv=None):
    args=parser().parse_args(argv)
    result={'prepare':prepare,'status':corpus_status,'coverage':corpus_status,'classify':classify,'classify-corpus':classify_corpus,'index':build_index,'sync':build_index,
     'evaluate-search':evaluate_search,'export':_exports}[args.command](args)
    return result if isinstance(result,int) else 0

if __name__=='__main__':raise SystemExit(main())
