"""Evaluación descriptiva vectorial y comparación exploratoria sobre una copia RAG."""
import json, statistics, sys, time
from pathlib import Path
import numpy as np
from public_grants.rag import (EmbeddingStore, LexicalRetriever, RetrievalQuery,
    RetrievalScope, SentenceTransformerProvider, VectorRetriever)

root=Path(sys.argv[1]).resolve(); profile_id=sys.argv[2]
store=EmbeddingStore(root); profile=store.profile(profile_id)
if not profile: raise SystemExit(f'Perfil inexistente: {profile_id}')
sem=json.loads(profile['semantic_config_json'])
provider=SentenceTransformerProvider(profile['model'],revision=profile['effective_revision'],
    device='cpu',batch_size=32,allow_download=False,
    max_sequence_length=sem['max_sequence_length'],length_policy=sem['length_policy'],
    document_prefix=sem['document_prefix'],query_prefix=sem['query_prefix'],
    input_policy=sem['input_policy'])
if provider.describe().profile_id!=profile_id: raise SystemExit('La identidad del perfil no coincide con entorno/modelo')
vector=VectorRetriever(root,profile_id,provider); lexical=LexicalRetriever(root)
base=json.loads(Path('reports/rag-003/search-examples.json').read_text(encoding='utf-8'))['queries']
cases=[]
for item in base:
    scope_data=item['scope']
    scope=RetrievalScope(
        sources=tuple(scope_data.get('sources',())),
        calls=tuple(tuple(x) for x in scope_data.get('calls',())),
        capture_ids=tuple(scope_data.get('capture_ids',())),
        document_ids=tuple(scope_data.get('document_ids',())),
        corpus_document_ids=tuple(scope_data.get('corpus_document_ids',())),
        representation_types=tuple(scope_data.get('representation_types',())),
        block_types=tuple(scope_data.get('block_types',())),
        document_languages=tuple(scope_data.get('document_languages',())),
        variant_languages=tuple(scope_data.get('variant_languages',())))
    cases.append((item['name'],item['original_query'],scope,'inherited_rag003'))
extra=[
 ('paraphrase-bdns-es','quién puede pedir esta subvención',('bdns','945390'),'paráfrasis española'),
 ('paraphrase-bdns-en','who is allowed to apply for the grant',('bdns','945390'),'cross-language query sobre documentación española'),
 ('beneficiary-cross-en','which organizations are eligible beneficiaries',('bdns','945403'),'paráfrasis inglesa sobre BDNS'),
 ('amount-cross-es','cuál es la cuantía máxima que puede concederse',('bdns','945390'),'consulta numérica española'),
 ('e5-eligibility','who can participate in this funding opportunity',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'elegibilidad'),
 ('e5-amount','what is the maximum EU contribution per project',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'importe y financiación'),
 ('e5-country','which countries and regions are eligible for participation',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'países y regiones'),
 ('e5-duration','how long may a project run and when must it finish',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'duración y plazo'),
 ('e5-consortium','does the proposal require a consortium from multiple countries',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'consorcio'),
 ('e5-conditions','exceptions and conditions on the funding rate',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'excepciones de financiación'),
 ('e5-legal','regulation article and legal basis for this call',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'referencia normativa'),
 ('e5-timing','submission deadline and time limit for applications',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),'plazo de solicitud'),
]
for name,text,call,note in extra:
    cases.append((name,text,RetrievalScope(calls=(call,)),note))
examples=[]; comparisons=[]
for name,text,scope,note in cases:
    query=RetrievalQuery(text,scope,top_k=5,max_occurrences_per_hit=2)
    lv=lexical.retrieve(query); vv=vector.retrieve(query)
    lexical_ids=[h.chunk_id for h in lv.hits]; vector_ids=[h.chunk_id for h in vv.hits]
    union=set(lexical_ids)|set(vector_ids)
    comparisons.append({'name':name,'scope':{'calls':scope.calls,'sources':scope.sources},
       'lexical_top5':lexical_ids,'vector_top5':vector_ids,
       'intersection':[x for x in vector_ids if x in set(lexical_ids)],
       'jaccard':len(set(lexical_ids)&set(vector_ids))/len(union) if union else 1.0,
       'interpretation':'solapamiento descriptivo; no mide relevancia'})
    examples.append({'name':name,'query':text,'scope':{'calls':scope.calls,'sources':scope.sources},
       'selection_note':note,
       'lexical':{'elapsed_ms':lv.elapsed_ms,'score_order':'lower_is_better','hits':[
           {'rank':h.rank,'chunk_id':h.chunk_id,'score':h.score,'text':h.text[:700],
            'context':h.context_text,'representation_type':h.representation_type,
            'representation_sha256':h.representation_sha256,'locator':h.locator,
            'document_page_start':h.document_page_start,'document_page_end':h.document_page_end,
            'occurrences':list(h.occurrences)} for h in lv.hits]},
       'vector':{'elapsed_ms':vv.elapsed_ms,'score_order':'higher_is_better',
           'configuration':vv.configuration,'hits':[
           {'rank':h.rank,'chunk_id':h.chunk_id,'cosine_score':h.score,'text':h.text[:700],
            'context':h.context_text,'representation_type':h.representation_type,
            'representation_sha256':h.representation_sha256,'locator':h.locator,
            'document_page_start':h.document_page_start,'document_page_end':h.document_page_end,
            'occurrences':list(h.occurrences)} for h in vv.hits]}})

# Warm-up and repeated retrieval timing; first call is retained separately.
bench=[]
for name,text,scope in [
 ('global','funding eligibility amount',RetrievalScope()),
 ('bdns-call','beneficiarios importe máximo subvención',RetrievalScope(calls=(('bdns','945390'),))),
 ('sedia-call','eligible applicants funding conditions',RetrievalScope(calls=(('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),))),
 ('sedia-many-relations','funding rate conditions',RetrievalScope(calls=(('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),))),
]:
    q=RetrievalQuery(text,scope,top_k=10)
    first_v=vector.retrieve(q); first_l=lexical.retrieve(q)
    v=[vector.retrieve(q).elapsed_ms for _ in range(7)]
    l=[lexical.retrieve(q).elapsed_ms for _ in range(7)]
    bench.append({'name':name,'scope_calls':scope.calls,'repetitions_after_warmup':7,
        'lexical':{'warmup_ms':first_l.elapsed_ms,'median_ms':statistics.median(l),
                   'p95_empirical_ms':max(l)},
        'vector':{'warmup_ms':first_v.elapsed_ms,'median_ms':statistics.median(v),
                  'p95_empirical_ms':max(v),
                  'last_stage_timings_ms':first_v.configuration['timings_ms']}})

metrics=store.status(profile_id,vector.rag)
with store.connect() as db:
    rows=db.execute('SELECT vector_blob,dimensions,dtype,normalized,window_count,token_count,truncated FROM chunk_embeddings WHERE profile_id=?',(profile_id,))
    norms=[]; invalid=0
    for blob,dims,dtype,normalized,windows,tokens,truncated in rows:
        if dtype!='float32' or len(blob)!=dims*4: invalid+=1; continue
        v=np.frombuffer(blob,dtype='<f4'); n=float(np.linalg.norm(v))
        if not normalized or not np.isfinite(v).all() or n==0: invalid+=1
        else: norms.append(n)

    history=[dict(r) for r in db.execute('SELECT * FROM embedding_runs WHERE profile_id=? ORDER BY started_at',(profile_id,))]
metrics['vector_validation']={'invalid_rows':invalid,'norm_count':len(norms),
    'norm_min':float(min(norms)) if norms else None,'norm_median':float(np.median(norms)) if norms else None,
    'norm_max':float(max(norms)) if norms else None}
metrics['runs']=[{**r,'details_json':json.loads(r['details_json'])} for r in history]
metrics['query_benchmarks']=bench
metrics['evaluation_method']={'queries':len(cases),'semantic_gold_standard':False,
    'reported_metrics':'ranking overlap/Jaccard is descriptive only; no precision/recall/MRR/nDCG claims',
    'device':'cpu','top_k':5,'occurrence_cap':2}
Path('reports/rag-004/metrics.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2),encoding='utf-8')
Path('reports/rag-004/search-examples.json').write_text(json.dumps({'profile_id':profile_id,'queries':examples},ensure_ascii=False,indent=2),encoding='utf-8')
Path('reports/rag-004/lexical-vector-comparison.json').write_text(json.dumps({'profile_id':profile_id,'queries':comparisons},ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'profile_id':profile_id,'status':metrics['status'],'queries':len(cases),
    'vector_rows':metrics.get('stored_rows'),'vector_bytes':metrics.get('vector_bytes'),
    'database_bytes':metrics.get('database_bytes'),'benchmarks':bench},ensure_ascii=False,indent=2))
