#!/usr/bin/env python3
"""Comparación acotada BM25/vector/RRF sobre una copia aislada de RAG."""
from __future__ import annotations
import argparse, hashlib, json, platform, statistics, subprocess, sys, time, uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'src'))
from public_grants.rag import (EmbeddingStore, EvidenceSelectionConfig, EvidenceSelector,
    HybridConfig, HybridRetriever, LexicalConfig, LexicalRetriever, RetrievalQuery,
    RetrievalScope, RAGIndex, SentenceTransformerProvider, VectorRetriever)


def sha(path):
    digest=hashlib.sha256()
    with open(path,'rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): digest.update(block)
    return digest.hexdigest()

def p95(values):
    return sorted(values)[max(0, int(0.95*len(values)+0.999999)-1)]

def code_identity():
    project=Path(__file__).resolve().parents[3]
    paths=list((project/'src'/'public_grants'/'rag').glob('*.py'))+[project/'src'/'public_grants'/'cli.py']
    paths+=list((project/'tests').glob('test_rag*.py'))
    entries=[(path.relative_to(project).as_posix(),sha(path)) for path in sorted(paths)]
    digest=hashlib.sha256(json.dumps(entries,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return {'relevant_content_fingerprint':digest,'relevant_files':entries}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--directory',required=True,help='Copia aislada con rag/*.sqlite3')
    parser.add_argument('--queries',default=str(Path(__file__).resolve().parents[1]/'evaluation'/'queries.json'))
    parser.add_argument('--profile',required=True)
    parser.add_argument('--device',choices=['cpu','cuda'],default='cpu')
    parser.add_argument('--repetitions',type=int,default=3)
    parser.add_argument('--output-dir',required=True,help='Directorio de ejecución nuevo, no vacío se rechaza')
    args=parser.parse_args()
    root=Path(args.directory).resolve(); out=Path(args.output_dir).resolve()
    if out.exists() and any(out.iterdir()): raise SystemExit(f'No se sobrescribe el directorio {out}')
    out.mkdir(parents=True,exist_ok=True)
    if args.repetitions<1: raise SystemExit('--repetitions debe ser positivo')
    if args.device=='cuda':
        import torch
        if not torch.cuda.is_available(): raise SystemExit('CUDA no está disponible en este proceso')
    query_doc=json.loads(Path(args.queries).read_text(encoding='utf-8')); queries=query_doc['queries']
    code_snapshot=code_identity()
    load_start=time.perf_counter()
    store=EmbeddingStore(root); profile=store.profile(args.profile)
    if not profile: raise SystemExit(f'Perfil inexistente: {args.profile}')
    sem=json.loads(profile['semantic_config_json'])
    provider=SentenceTransformerProvider(profile['model'],revision=profile['effective_revision'],
        device=args.device,batch_size=128,max_sequence_length=sem['max_sequence_length'],
        length_policy=sem['length_policy'],document_prefix=sem['document_prefix'],
        query_prefix=sem['query_prefix'],input_policy=sem['input_policy'])
    if provider.describe().profile_id!=args.profile: raise SystemExit('Proveedor no compatible con el perfil')
    model_load_ms=(time.perf_counter()-load_start)*1000
    lexical=LexicalRetriever(root,config=LexicalConfig())
    vector=VectorRetriever(root,args.profile,provider)
    hybrid=HybridRetriever(lexical,vector,config=HybridConfig(lexical_top_k=50,vector_top_k=50,top_k=50))
    methods={'lexical':lexical,'vector':vector,'hybrid':hybrid}
    rankings={}; candidates=[]; comparisons=[]; selection={}; latency_rows=[]
    for query_item in queries:
        qid=query_item['query_id']; scope_values=query_item['scope']
        scope=RetrievalScope(**{k:(tuple(tuple(x) for x in v) if k=='calls' else tuple(v))
            for k,v in scope_values.items() if k in RetrievalScope.__dataclass_fields__})
        request=RetrievalQuery(query_item['query'],scope,top_k=50)
        rankings[qid]={'query':query_item['query'],'scope':scope_values,
                       'target_field':query_item.get('target_field'),
                       'annotation_status':query_item.get('annotation_status'),'methods':{}}
        for name,retriever in methods.items():
            retriever.retrieve(request) # warm-up excluded from hot timing
            measured=[]; result=None
            for _ in range(args.repetitions):
                started=time.perf_counter(); result=retriever.retrieve(request)
                measured.append((time.perf_counter()-started)*1000)
            hits=list(result.hits)
            row={'median_ms':statistics.median(measured),'p95_ms':p95(measured),
                 'repetitions':len(measured),'candidate_count':len(hits),
                 'rankings':{str(k):[{'chunk_id':h.chunk_id,'rank':h.rank,'score':h.score,
                     'score_order':h.score_order,'document_id':h.document_id,
                     'representation_sha256':h.representation_sha256,'page_start':h.document_page_start,
                     'page_end':h.document_page_end,'locator':h.locator,
                     'retrieval_details':h.retrieval_details} for h in hits[:k]] for k in (5,10,20)}}
            rankings[qid]['methods'][name]=row
            latency_rows.append({'query_id':qid,'method':name,'median_ms':row['median_ms'],
                                 'p95_ms':row['p95_ms'],'candidate_count':len(hits)})
            selector_metrics={}
            for budget in (2000,4000,8000):
                bundle=EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=12,
                    token_budget=budget)).select(result)
                selector_metrics[str(budget)]={'selected':len(bundle.data['evidence']),
                    'estimated_tokens':bundle.data['selection']['estimated_tokens'],
                    'budget_exclusions':sum(d['decision']=='budget_exceeded' for d in bundle.data['selection']['decisions']),
                    'documents':len({e['document_id'] for e in bundle.data['evidence']}),
                    'text_deduplications':sum(d['decision']=='duplicate_text' for d in bundle.data['selection']['decisions'])}
            selection[qid+':'+name]=selector_metrics
            candidates.append({'query_id':qid,'query':query_item['query'],'method':name,
                'candidates':[{'rank':h.rank,'chunk_id':h.chunk_id,'document_id':h.document_id,
                    'representation_sha256':h.representation_sha256,'locator':h.locator,
                    'page_start':h.document_page_start,'page_end':h.document_page_end,
                    'text':h.text,'context_text':h.context_text,'score':h.score,
                    'retrieval_details':h.retrieval_details,'occurrences':list(h.occurrences),
                    'occurrence_count':h.occurrence_count,
                    'occurrences_truncated':h.occurrences_truncated} for h in hits[:10]]})
        for k in (5,10,20):
            sets={name:{h['chunk_id'] for h in rankings[qid]['methods'][name]['rankings'][str(k)]}
                  for name in methods}
            pairs={}
            for left,right in (('lexical','vector'),('lexical','hybrid'),('vector','hybrid')):
                union=sets[left]|sets[right]
                pairs[f'{left}_vs_{right}']=len(sets[left]&sets[right])/len(union) if union else 1.0
            comparisons.append({'query_id':qid,'k':k,'jaccard':pairs})
        print(f"Consulta {len(rankings)}/{len(queries)} completada: {qid}",flush=True)
    status=store.quick_status(args.profile,RAGIndex(root))
    git_root=Path(__file__).resolve().parents[3]
    try:
        commit=subprocess.run(['git','-C',str(git_root),'rev-parse','HEAD'],check=True,capture_output=True,text=True).stdout.strip()
        dirty=subprocess.run(['git','-C',str(git_root),'status','--porcelain'],check=True,capture_output=True,text=True).stdout.splitlines()
    except (OSError,subprocess.CalledProcessError): commit,dirty=None,[]
    run_id=uuid.uuid4().hex
    environment={'python':sys.version,'platform':platform.platform(),'device':args.device,
        'dependencies':provider.describe().semantic_configuration.get('dependency_versions'),
        'cuda_available':False,'gpu_name':None,'vram_free_start_bytes':None,'vram_peak_allocated_bytes':None}
    if args.device=='cuda':
        import torch
        environment.update(cuda_available=True,gpu_name=torch.cuda.get_device_name(0),
            vram_free_start_bytes=int(torch.cuda.mem_get_info()[0]))
        torch.cuda.reset_peak_memory_stats(); torch.cuda.synchronize()
    method_summary={}
    for name in methods:
        rows=[r for r in latency_rows if r['method']==name]
        method_summary[name]={'queries':len(rows),'median_query_ms':statistics.median(r['median_ms'] for r in rows),
            'p95_query_ms':p95([r['p95_ms'] for r in rows]),
            'median_candidates':statistics.median(r['candidate_count'] for r in rows)}
    overlap_summary={str(k):{pair:statistics.mean(row['jaccard'][pair] for row in comparisons if row['k']==k)
        for pair in ('lexical_vs_vector','lexical_vs_hybrid','vector_vs_hybrid')} for k in (5,10,20)}
    selection_summary={}
    for name in methods:
        for budget in (2000,4000,8000):
            rows=[v[str(budget)] for key,v in selection.items() if key.endswith(':'+name)]
            selection_summary[f'{name}:{budget}']={'mean_selected':statistics.mean(r['selected'] for r in rows),
                'mean_estimated_tokens':statistics.mean(r['estimated_tokens'] for r in rows),
                'mean_documents':statistics.mean(r['documents'] for r in rows),
                'budget_exclusions':sum(r['budget_exclusions'] for r in rows),
                'text_deduplications':sum(r['text_deduplications'] for r in rows)}
    if args.device=='cuda':
        import torch
        torch.cuda.synchronize(); environment['vram_peak_allocated_bytes']=int(torch.cuda.max_memory_allocated())
    manifest={'manifest_version':'rag005-experiment-v1','run_id':run_id,'status':'complete',
        'created_at':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
        'git':{'commit':commit,'working_tree_dirty':bool(dirty),'status_lines':dirty,
            'script_sha256':sha(Path(__file__)),**code_snapshot},
        'inputs':{'directory':str(root),'rag_sqlite_sha256':sha(root/'rag'/'rag.sqlite3'),
            'embeddings_sqlite_sha256':sha(root/'rag'/'embeddings.sqlite3'),
            'query_file_sha256':sha(args.queries),'query_count':len(queries),
            'profile_id':args.profile,'profile_complete':status['synchronized']},
        'environment':environment,'configuration':{'k':[5,10,20],'candidate_depth':50,'rrf_k':60,
            'weights':[1.0,1.0],'repetitions':args.repetitions,'selection_budgets':[2000,4000,8000]},
        'performance':{'model_load_ms':model_load_ms,'hot_query_timings':True,'model_load_in_query_latency':False}}
    (out/'experiment-manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (out/'retrieval-comparison.json').write_text(json.dumps({'run_id':run_id,'queries':rankings,
        'overlap_per_query':comparisons,'interpretation':'Jaccard describe solapamiento, no relevancia.'},
        ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (out/'metrics.json').write_text(json.dumps({'run_id':run_id,'retrieval_latency':method_summary,
        'ranking_overlap_mean_jaccard':overlap_summary,'evidence_selection_descriptive':selection_summary,
        'selection_per_query_method_budget':selection,'gold_standard_validated':False,
        'formal_quality_metrics':None,'note':'No hay gold humano validado; no se atribuye calidad.'},
        ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (out/'candidate-review.json').write_text(json.dumps({'status':'proposed','annotation_status':'pending',
        'candidates':candidates},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    example_dir=out/'evidence-examples'; example_dir.mkdir(exist_ok=True)
    for qid in ('bdns-beneficiarios','bdns-plazo','sedia-budget','sedia-eligibility','sedia-exceptions','multi-evidence-sedia'):
        row=rankings.get(qid)
        if not row: continue
        # Reconstruct a result via the last retriever output for the selected query.
        q=next(x for x in queries if x['query_id']==qid)
        scope=RetrievalScope(**{k:(tuple(tuple(x) for x in v) if k=='calls' else tuple(v))
            for k,v in q['scope'].items() if k in RetrievalScope.__dataclass_fields__})
        result=hybrid.retrieve(RetrievalQuery(q['query'],scope,top_k=50))
        bundle=EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=12,token_budget=4000)).select(
            result,purpose='revisión RAG-005',chunk_generation=result.configuration.get('chunk_generation'),
            snapshots=scope.capture_ids)
        bundle.save(example_dir/f'{qid}.json')
        from public_grants.rag import EvidenceRenderer
        (example_dir/f'{qid}.txt').write_text(EvidenceRenderer().render(bundle),encoding='utf-8')
    print(json.dumps({'run_id':run_id,'queries':len(queries),'output_dir':str(out),
        'profile_synchronized':status['synchronized'],'latency':method_summary,
        'overlap':overlap_summary,'selection':selection_summary},ensure_ascii=False,indent=2))

if __name__=='__main__': main()
