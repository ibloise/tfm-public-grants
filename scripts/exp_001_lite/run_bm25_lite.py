#!/usr/bin/env python3
"""Ejecución aislada de BM25 para LITE cuando E5 no está disponible."""
from __future__ import annotations

import json
import time
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'src'))
from public_grants.extraction import load_field_catalog
from public_grants.rag.retrieval import LexicalRetriever, RetrievalQuery, RetrievalScope

OUT=ROOT/'reports/exp-001-lite'

def read(path): return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines() if x]
def main():
    sample=[x for x in read(OUT/'sample.jsonl') if x.get('sample_role')=='primary']
    refs=read(OUT/'evidence_mapping.jsonl')
    by_evidence={x['evidence_id']:x for x in refs}
    retriever=LexicalRetriever(ROOT/'corpus_exp001')
    catalog=load_field_catalog(); target=OUT/'retrieval_results.jsonl'
    done={x['sample_id'] for x in read(target)} if target.exists() else set()
    rows=[]
    with target.open('a',encoding='utf-8') as stream:
        for row in sample:
            if row['sample_id'] in done: continue
            query=' '.join(catalog[row['field_id']].queries)
            scope=RetrievalScope(calls=(('sedia',row['call_id']),))
            started=time.perf_counter(); result=retriever.retrieve(RetrievalQuery(query,scope,top_k=30))
            hits=[{'rank':h.rank,'chunk_id':h.chunk_id,'document_id':h.document_id,'score':h.score,
                'occurrence_ids':[x.get('occurrence_id') for x in h.occurrences]} for h in result.hits]
            mapped=[by_evidence[e] for e in row.get('evidence_ids',[]) if e in by_evidence]
            strict=[m for m in mapped if m.get('document_available_by_hash') and m.get('match_type') in {'exact_chunk_match','normalized_chunk_match','multiple_chunk_match'}]
            extended=[m for m in mapped if m.get('document_available_by_hash') and m.get('chunk_ids')]
            record={'schema_version':'lite-retrieval-result-v1','status':'completed','sample_id':row['sample_id'],
                'call_id':row['call_id'],'field_id':row['field_id'],'retriever':'bm25','query':query,
                'scope':scope.__dict__,'top_k':30,'elapsed_ms':result.elapsed_ms,
                'wall_ms':(time.perf_counter()-started)*1000,'hits':hits,
                'references':{'strict':[{'evidence_id':m['evidence_id'],'chunk_ids':m.get('chunk_ids',[]),'mode':'alternative'} for m in strict],
                    'extended':[{'evidence_id':m['evidence_id'],'chunk_ids':m.get('chunk_ids',[]),
                        'mode':'complementary' if m.get('match_type')=='partial_chunk_match' else ('ambiguous' if m.get('match_type')=='ambiguous_match' else 'alternative'),
                        'match_type':m.get('match_type')} for m in extended]},'incidents':[]}
            stream.write(json.dumps(record,ensure_ascii=False,sort_keys=True)+'\n');stream.flush()
            rows.append(record)
    allrows=read(target)
    print(json.dumps({'completed_this_run':len(rows),'total_completed':len(allrows),'expected':len(sample)},indent=2))
if __name__=='__main__':main()
