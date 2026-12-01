"""Métricas de corpus, FTS5, límites y tiempos de recuperación."""
import json, os, platform, sqlite3, statistics, sys, time
from pathlib import Path
from public_grants.rag import LexicalIndex, LexicalRetriever, RAGChunkService, RetrievalQuery, RetrievalScope

root=Path(sys.argv[1]).resolve(); rag_path=root/'rag/rag.sqlite3'
db=sqlite3.connect(f'file:{rag_path}?mode=ro',uri=True); db.row_factory=sqlite3.Row
corpus=sqlite3.connect(f'file:{root / "index.sqlite3"}?mode=ro',uri=True); corpus.row_factory=sqlite3.Row
def count(c,table): return c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
def grouped(c,sql,key='key'):
 return {str(r[key] if r[key] is not None else '(null)'):r['n'] for r in c.execute(sql)}
chunks=count(db,'chunks'); fts=count(db,'lexical_fts'); entries=count(db,'lexical_entries')
limits=grouped(db,"SELECT code AS key,COUNT(*) n FROM chunk_limitations GROUP BY code")
sizes=db.execute('SELECT MIN(token_estimate),MAX(token_estimate),AVG(token_estimate),AVG(LENGTH(text)) FROM chunks').fetchone()
chunk_repeat_start=time.perf_counter(); chunk_repeat=RAGChunkService(root).build()
chunk_repeat_ms=(time.perf_counter()-chunk_repeat_start)*1000
lexical=LexicalIndex(root)
lexical_rebuild_start=time.perf_counter(); lexical_rebuild=lexical.sync(rebuild=True)
lexical_rebuild_ms=(time.perf_counter()-lexical_rebuild_start)*1000
lexical_sync_start=time.perf_counter(); lexical_repeat=lexical.sync()
lexical_repeat_ms=(time.perf_counter()-lexical_sync_start)*1000
retriever=LexicalRetriever(root)
benchmarks=[]
for name,text,scope in [
 ('global','funding eligibility amount',RetrievalScope()),
 ('bdns-call','beneficiarios importe máximo subvención',RetrievalScope(calls=(('bdns','945390'),))),
 ('sedia-call','eligible applicants funding conditions',RetrievalScope(calls=(('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),))),
 ('sedia-high-occurrence','funding rate conditions',RetrievalScope(calls=(('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),))),
]:
 q=RetrievalQuery(text,scope,top_k=10)
 first=retriever.retrieve(q)
 samples=[retriever.retrieve(q).elapsed_ms for _ in range(7)]
 benchmarks.append({'name':name,'query':text,'scope':{'calls':scope.calls},
   'hits':len(first.hits),'first_ms':first.elapsed_ms,'median_ms':statistics.median(samples),
   'p95_ms':max(samples),'min_ms':min(samples),'repetitions_after_first':len(samples)})
with retriever.index.connect() as con:
 plan1=[tuple(r) for r in con.execute("EXPLAIN QUERY PLAN SELECT 1 FROM chunk_occurrences o WHERE o.chunk_id=? AND o.source=? AND o.source_id=? AND o.capture_id=?",('x','sedia','TOPIC','capture'))]
 plan2=[tuple(r) for r in con.execute('''EXPLAIN QUERY PLAN SELECT c.chunk_id FROM lexical_fts
   JOIN lexical_entries e ON e.fts_rowid=lexical_fts.rowid JOIN chunks c ON c.chunk_id=e.chunk_id
   WHERE lexical_fts MATCH ? AND EXISTS (SELECT 1 FROM chunk_occurrences o
   WHERE o.chunk_id=c.chunk_id AND o.source=? AND o.source_id=?)
   ORDER BY bm25(lexical_fts,1.0,0.5),c.chunk_id LIMIT ?''',('"funding"','sedia','TOPIC',10))]
status=retriever.lexical.status()
result={
 'environment':{'python':platform.python_version(),'sqlite':sqlite3.sqlite_version,
   'platform':platform.platform(),'machine':platform.machine(),'cpu_count':os.cpu_count()},
 'corpus':{'calls':count(corpus,'calls'),'captures':count(corpus,'captures'),
   'documents':count(corpus,'documents'),'contents':count(corpus,'contents'),
   'document_occurrences':count(corpus,'document_occurrences'),
   'table_counts':{r['name']:count(corpus,r['name']) for r in corpus.execute("SELECT name FROM sqlite_master WHERE type='table'")}},
 'rag':{'indexed_documents':count(db,'indexed_documents'),'relations':count(db,'document_relations'),
   'chunks':chunks,'chunk_occurrences':count(db,'chunk_occurrences'),
   'chunk_limitations':count(db,'chunk_limitations'),'limitations_by_code':limits,
   'min_tokens':sizes[0],'max_tokens':sizes[1],'mean_tokens':sizes[2],
   'mean_characters':sizes[3], 'chunks_over_800':db.execute('SELECT COUNT(*) FROM chunks WHERE token_estimate>800').fetchone()[0],
   'chunks_by_representation':grouped(db,"SELECT representation_type key,COUNT(*) n FROM chunks GROUP BY representation_type"),
   'chunks_by_type':grouped(db,"SELECT block_type key,COUNT(*) n FROM chunks GROUP BY block_type"),
   'relations_by_source':grouped(db,"SELECT source key,COUNT(*) n FROM document_relations GROUP BY source"),
   'occurrences_by_source':grouped(db,"SELECT source key,COUNT(*) n FROM chunk_occurrences GROUP BY source"),
   'foreign_key_violations':len(list(db.execute('PRAGMA foreign_key_check'))),
   'integrity_check':db.execute('PRAGMA integrity_check').fetchone()[0]},
 'lexical':{**status,'unique_fts_entries_per_chunk':fts==entries==chunks,
   'rebuild_ms':lexical_rebuild_ms,'rebuild_changed_entries':lexical_rebuild['changed_entries'],
   'repeat_sync_ms':lexical_repeat_ms,'repeat_sync_changed_entries':lexical_repeat['changed_entries'],
   'rag_database_bytes':rag_path.stat().st_size,
   'rag_database_pages':db.execute('PRAGMA page_count').fetchone()[0],
   'rag_database_page_size':db.execute('PRAGMA page_size').fetchone()[0]},
 'performance':{'method':'Una primera consulta y 7 repeticiones posteriores por caso; mediana y máximo como p95 empírico con n=7.',
   'repeat_chunking_ms':chunk_repeat_ms,
   'repeat_chunking_generated_documents':chunk_repeat['generated_documents'],
   'repeat_chunking_reused_documents':chunk_repeat['reused_documents'],
   'benchmarks':benchmarks,'occurrence_scope_plan':plan1,'retrieval_plan':plan2},
 'audit_baseline':{'commit':'4e432883d969e8cb13d3ccf6fc1ec0d06711d1d2',
   'chunks':10684,'occurrences':462128,'chunk_limitations':0,
   'explanation':'RAG-003 conserva filas sin header y notas al pie, registra incertidumbre tabular y sobredimensionamiento; recuentos esperables distintos.'}
}
print(json.dumps(result,ensure_ascii=False,indent=2))
