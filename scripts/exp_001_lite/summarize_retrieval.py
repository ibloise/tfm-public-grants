#!/usr/bin/env python3
"""Métricas de ranking sobre las referencias congeladas estrictas y ampliadas."""
import csv, json, statistics
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]; OUT=ROOT/'reports/exp-001-lite'
def read(path): return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines() if x]
def summarize(records, level, field=None):
    per=[]
    for r in records:
        if field and r['field_id']!=field: continue
        refs=r.get('references',{}).get(level,[]); hits=r.get('hits',[])
        if not refs: continue
        rank_by={h['chunk_id']:h['rank'] for h in hits}; found=0; complete=0; ranks=[]
        for ref in refs:
            ranks_for=[rank_by[c] for c in ref.get('chunk_ids',[]) if c in rank_by]
            mode=ref.get('mode')
            if ranks_for:
                found+=1; ranks.append(min(ranks_for))
                if mode!='complementary' or len(ranks_for)==len(ref.get('chunk_ids',[])): complete+=1
        denom=len(refs); result={'recall':found/denom,'complete_recall':complete/denom,
            'rr':1/min(ranks) if ranks else 0,'latency_ms':r.get('wall_ms')}
        for k in (5,10,30): result[f'hit{k}']=int(any(x<=k for x in ranks));
        result['query_hit']=int(bool(ranks)); per.append(result)
    if not per:return None
    output={'queries_evaluable':len(per),'references_evaluable':sum(len(r.get('references',{}).get(level,[])) for r in records if not field or r['field_id']==field)}
    for k in ('recall','complete_recall','rr','hit5','hit10','hit30','latency_ms'):
        vals=[x[k] for x in per if x[k] is not None]
        output[k+'_mean']=statistics.mean(vals) if vals else None
        if k=='latency_ms':
            output[k+'_median']=statistics.median(vals) if vals else None
            output[k+'_p95']=sorted(vals)[min(len(vals)-1,int(.95*(len(vals)-1)))] if vals else None
    return output

def main():
    records=read(OUT/'retrieval_results.jsonl'); fields=sorted({x['field_id'] for x in records}); rows=[]
    for level in ('strict','extended'):
        for field in [None,*fields]:
            value=summarize(records,level,field)
            rows.append({'retriever':'bm25','reference_level':level,'field_id':field or '__GLOBAL__',**(value or {})})
    keys=['retriever','reference_level','field_id','queries_evaluable','references_evaluable','recall_mean','complete_recall_mean','rr_mean','hit5_mean','hit10_mean','hit30_mean','latency_ms_mean','latency_ms_median','latency_ms_p95']
    with (OUT/'retrieval_metrics.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=keys);w.writeheader();w.writerows(rows)
    print(json.dumps([r for r in rows if r['field_id']=='__GLOBAL__'],indent=2))
if __name__=='__main__':main()
