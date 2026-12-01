"""Calcula métricas descriptivas del índice RAG de una copia del corpus."""
import json, math, sqlite3, statistics, sys
from collections import Counter, defaultdict
from pathlib import Path

root = Path(sys.argv[1])
db = sqlite3.connect(f"file:{root / 'rag/rag.sqlite3'}?mode=ro", uri=True)
db.row_factory = sqlite3.Row

def rows(sql, args=()): return [dict(r) for r in db.execute(sql, args)]
chunks = rows("SELECT c.*,d.representation_type AS source_representation FROM chunks c JOIN indexed_documents d ON c.indexed_document_id=d.document_id")
rels = rows("SELECT * FROM document_relations")
occ = rows("SELECT * FROM chunk_occurrences")
corpus = sqlite3.connect(f"file:{root / 'index.sqlite3'}?mode=ro", uri=True)
corpus.row_factory = sqlite3.Row
counts = {r['name']: corpus.execute(f"SELECT count(*) FROM {r['name']}").fetchone()[0]
          for r in corpus.execute("SELECT name FROM sqlite_master WHERE type='table'")}

def quant(values):
    values = sorted(values)
    if not values: return {k: None for k in ('min','max','mean','stdev','p5','p25','median','p75','p90','p95','p99')}
    def pct(p):
        pos=(len(values)-1)*p; lo=math.floor(pos); hi=math.ceil(pos)
        return values[lo] + (values[hi]-values[lo])*(pos-lo)
    return {'min':values[0],'max':values[-1],'mean':statistics.mean(values),
            'stdev':statistics.pstdev(values),'p5':pct(.05),'p25':pct(.25),
            'median':statistics.median(values),'p75':pct(.75),'p90':pct(.90),
            'p95':pct(.95),'p99':pct(.99)}

def stratify(key):
    out={}
    for k in sorted({str(r[key]) for r in chunks}):
        group=[r for r in chunks if str(r[key])==k]
        out[k]={'n':len(group),'characters':quant([len(x['text']) for x in group]),
                'estimated_tokens':quant([x['token_estimate'] for x in group]),
                'token_buckets':dict(Counter(bucket(x['token_estimate']) for x in group))}
    return out
def bucket(n):
    for label,lo,hi in [('1-25',1,25),('26-50',26,50),('51-100',51,100),('101-200',101,200),('201-400',201,400),('401-800',401,800),('>800',801,10**12)]:
        if lo<=n<=hi:return label
    return '0'

by_doc=Counter(r['indexed_document_id'] for r in chunks)
occ_by_chunk=Counter(r['chunk_id'] for r in occ)
result={
 'execution':{'corpus_copy':str(root),'sqlite_version':sqlite3.sqlite_version,'default_chunk_config':{'target_tokens':400,'max_tokens':800,'overlap_tokens':50,'estimator':'unicode-word-punctuation-v1'},'note':'El catálogo y chunks fueron generados en copia temporal.'},
 'original_corpus_table_counts':counts,
 'rag':{'indexed_documents':db.execute('select count(*) from indexed_documents').fetchone()[0], 'relations':len(rels),'chunks':len(chunks),'occurrences':len(occ),'catalog_limitations':db.execute('select count(*) from catalog_limitations').fetchone()[0],'chunk_limitations':db.execute('select count(*) from chunk_limitations').fetchone()[0], 'foreign_key_violations':len(rows('pragma foreign_key_check')),'integrity_check':db.execute('pragma integrity_check').fetchone()[0]},
 'calls_by_source':{r['source']:r['n'] for r in rows('select source,count(distinct source_id) n from document_relations group by source')},
 'captures':corpus.execute('select count(*) from captures').fetchone()[0],
 'representations_by_type':{r['representation_type']:r['n'] for r in rows('select representation_type,count(*) n from indexed_documents group by representation_type')},
 'chunks_by_representation':stratify('source_representation'),
 'chunks_by_structural_type':{r['block_type']:r['n'] for r in rows('select block_type,count(*) n from chunks group by block_type')},
 'chunk_size_all':{'characters':quant([len(x['text']) for x in chunks]),'estimated_tokens':quant([x['token_estimate'] for x in chunks]),'token_buckets':dict(Counter(bucket(x['token_estimate']) for x in chunks)),'above_max':sum(x['token_estimate']>800 for x in chunks),'per_document':quant(list(by_doc.values()))},
 'occurrences_per_chunk':quant([occ_by_chunk.get(x['chunk_id'],0) for x in chunks]),
 'chunks_per_source':{r['source']:r['n'] for r in rows('select o.source,count(distinct c.chunk_id) n from chunks c join chunk_occurrences o using(chunk_id) group by o.source')},
 'occurrences_per_source':{r['source']:r['n'] for r in rows('select source,count(*) n from chunk_occurrences group by source')},
 'relation_types':{f"{r['source']}:{r['relation']}":r['n'] for r in rows('select source,relation,count(*) n from document_relations group by source,relation')},
 'language_occurrences':{r['language'] or '(null)':r['n'] for r in rows('select language,count(*) n from chunk_occurrences group by language')},
}
print(json.dumps(result,ensure_ascii=False,indent=2))
