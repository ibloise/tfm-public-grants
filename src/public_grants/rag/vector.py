"""Persistencia de perfiles, construcción incremental y recuperación vectorial exacta."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import os
import json
import resource
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid
from typing import Any

import numpy as np

from .embeddings import (EmbeddingModelInfo, EmbeddingProvider,
                         dependency_versions, document_input_fingerprint,
                         prepare_document_input)
from .index import RAGIndex
from .retrieval import (RetrievalQuery, RetrievalResult, RetrievalServices,
                        build_match_query)


def _now(): return datetime.now(timezone.utc).isoformat()


def _json(value): return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class EmbeddingStore:
    SCHEMA_VERSION = 2

    def __init__(self, directory, *, path=None, read_only=False):
        root = Path(directory).resolve()
        self.path = Path(path) if path is not None else root / 'rag' / 'embeddings.sqlite3'
        self.read_only = read_only
        if read_only:
            if not self.path.is_file(): raise FileNotFoundError(self.path)
            with self.connect() as db:
                db.execute('PRAGMA query_only=ON')
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embedding_profiles'").fetchone():
                    raise RuntimeError(f'No existe el esquema de embeddings en {self.path}')
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS embedding_profiles(
                profile_id TEXT PRIMARY KEY,provider TEXT NOT NULL,model TEXT NOT NULL,
                requested_revision TEXT,effective_revision TEXT,dimensions INTEGER NOT NULL,
                dtype TEXT NOT NULL,normalization TEXT NOT NULL,semantic_config_json TEXT NOT NULL,
                operational_config_json TEXT NOT NULL,profile_fingerprint TEXT NOT NULL,
                created_at TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS chunk_embeddings(
                profile_id TEXT NOT NULL,chunk_id TEXT NOT NULL,input_fingerprint TEXT NOT NULL,
                vector_blob BLOB NOT NULL,dimensions INTEGER NOT NULL,dtype TEXT NOT NULL,
                normalized INTEGER NOT NULL,window_count INTEGER NOT NULL,token_count INTEGER NOT NULL,
                truncated INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,PRIMARY KEY(profile_id,chunk_id))''')
            db.execute('CREATE INDEX IF NOT EXISTS idx_chunk_embeddings_chunk ON chunk_embeddings(chunk_id)')
            db.execute('''CREATE TABLE IF NOT EXISTS embedding_builds(
                profile_id TEXT PRIMARY KEY,status TEXT NOT NULL,chunk_generation INTEGER NOT NULL DEFAULT -1,
                target_chunks INTEGER NOT NULL DEFAULT 0,embedded_chunks INTEGER NOT NULL DEFAULT 0,
                pending_chunks INTEGER NOT NULL DEFAULT 0,error_count INTEGER NOT NULL DEFAULT 0,
                run_id TEXT,started_at TEXT,finished_at TEXT,details_json TEXT NOT NULL DEFAULT '{}')''')
            db.execute('''CREATE TABLE IF NOT EXISTS embedding_runs(
                run_id TEXT PRIMARY KEY,profile_id TEXT NOT NULL,status TEXT NOT NULL,
                started_at TEXT NOT NULL,finished_at TEXT,manifest_path TEXT,details_json TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS embedding_errors(
                profile_id TEXT NOT NULL,chunk_id TEXT NOT NULL,input_fingerprint TEXT NOT NULL,
                error TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(profile_id,chunk_id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS embedding_meta(
                key TEXT PRIMARY KEY,value TEXT NOT NULL)''')
            db.execute("INSERT OR IGNORE INTO embedding_meta(key,value) VALUES ('embedding_generation','0')")
            for operation in ('INSERT', 'UPDATE', 'DELETE'):
                db.execute(f'''CREATE TRIGGER IF NOT EXISTS chunk_embeddings_{operation.lower()}_generation
                    AFTER {operation} ON chunk_embeddings BEGIN
                    UPDATE embedding_meta SET value=CAST(value AS INTEGER)+1
                    WHERE key='embedding_generation'; END''')
            columns={r['name'] for r in db.execute('PRAGMA table_info(chunk_embeddings)')}
            if 'truncated' not in columns:
                db.execute('ALTER TABLE chunk_embeddings ADD COLUMN truncated INTEGER NOT NULL DEFAULT 0')
            db.execute(f'PRAGMA user_version={self.SCHEMA_VERSION}')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(f'{self.path.resolve().as_uri()}?mode=ro', uri=True) if self.read_only else sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        if self.read_only: db.execute('PRAGMA query_only=ON')
        try:
            yield db; db.commit()
        except Exception:
            db.rollback(); raise
        finally:
            db.close()

    @staticmethod
    def ensure_profile(db, info: EmbeddingModelInfo):
        profile_id = info.profile_id
        semantic = _json(info.semantic_configuration)
        operational = _json(info.operational_configuration)
        row = db.execute('SELECT * FROM embedding_profiles WHERE profile_id=?', (profile_id,)).fetchone()
        if row and (row['profile_fingerprint'] != info.semantic_fingerprint
                    or row['dimensions'] != info.dimensions):
            raise ValueError('Colisión o configuración incompatible en el perfil de embeddings')
        db.execute('''INSERT INTO embedding_profiles(profile_id,provider,model,requested_revision,
            effective_revision,dimensions,dtype,normalization,semantic_config_json,
            operational_config_json,profile_fingerprint,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(profile_id) DO UPDATE SET
            operational_config_json=excluded.operational_config_json''',
            (profile_id, info.provider, info.model, info.requested_revision, info.effective_revision,
             info.dimensions, info.semantic_configuration.get('dtype','float32'),
             info.semantic_configuration.get('normalization','l2'), semantic, operational,
             info.semantic_fingerprint, _now()))
        return profile_id

    def profile(self, profile_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM embedding_profiles WHERE profile_id=?', (profile_id,)).fetchone()
            return dict(row) if row else None

    def profiles(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM embedding_profiles ORDER BY profile_id')]

    def quick_status(self, profile_id, rag_index: RAGIndex):
        with rag_index.connect() as rag:
            pipeline = rag_index.pipeline_status(db=rag)
            generation_row = rag.execute("SELECT value FROM rag_meta WHERE key='chunk_generation'").fetchone()
            generation = int(generation_row['value']) if generation_row else 0
        with self.connect() as db:
            profile = db.execute('SELECT * FROM embedding_profiles WHERE profile_id=?', (profile_id,)).fetchone()
            build = db.execute('SELECT * FROM embedding_builds WHERE profile_id=?', (profile_id,)).fetchone()
            valid_rows = 0
            orphan_rows = 0
            stored_rows = 0
            if profile:
                db.execute('ATTACH DATABASE ? AS ragcheck', (str(rag_index.path),))
                dimensions = int(profile['dimensions'])
                valid_rows = db.execute('''SELECT COUNT(*) FROM chunk_embeddings e
                    JOIN ragcheck.chunks c ON c.chunk_id=e.chunk_id
                    WHERE e.profile_id=? AND e.dimensions=? AND e.dtype='float32'
                      AND e.normalized=1 AND length(e.vector_blob)=?''',
                    (profile_id, dimensions, dimensions * 4)).fetchone()[0]
                orphan_rows = db.execute('''SELECT COUNT(*) FROM chunk_embeddings e
                    WHERE e.profile_id=? AND NOT EXISTS
                      (SELECT 1 FROM ragcheck.chunks c WHERE c.chunk_id=e.chunk_id)''',
                    (profile_id,)).fetchone()[0]
                stored_rows = db.execute('SELECT COUNT(*) FROM chunk_embeddings WHERE profile_id=?',
                                         (profile_id,)).fetchone()[0]
                eligible = db.execute('''SELECT COUNT(*) FROM ragcheck.chunks''').fetchone()[0]
            else:
                eligible = 0
        synchronized = bool(profile and build and build['status']=='complete'
            and build['chunk_generation']==generation and build['target_chunks']==build['embedded_chunks']
            and build['error_count']==0 and pipeline['occurrences_current']
            and valid_rows == eligible and orphan_rows == 0)
        counters_consistent = bool(build and build['target_chunks'] == eligible
            and build['embedded_chunks'] == stored_rows - orphan_rows
            and build['pending_chunks'] == max(0, build['target_chunks'] - build['embedded_chunks']))
        return {'profile_exists':bool(profile),'status':build['status'] if build else 'not_built',
            'synchronized':synchronized,'chunk_generation':generation,
            'indexed_generation':build['chunk_generation'] if build else None,
            'target_chunks':build['target_chunks'] if build else 0,
            'embedded_chunks':build['embedded_chunks'] if build else 0,
            'pending_chunks':build['pending_chunks'] if build else 0,
            'error_count':build['error_count'] if build else 0,
            'pipeline':pipeline,'profile':dict(profile) if profile else None,
            'valid_embedding_rows':valid_rows,'eligible_chunks':eligible,
            'orphan_embeddings':orphan_rows,
            'stored_embedding_rows':stored_rows,
            'persisted_counters_consistent':counters_consistent,
            'coverage_complete':bool(profile and valid_rows == eligible and orphan_rows == 0)}

    def status(self, profile_id, rag_index: RAGIndex):
        result = self.quick_status(profile_id, rag_index)
        if not result['profile_exists']:
            return result
        with self.connect() as db:
            count = db.execute('SELECT COUNT(*) FROM chunk_embeddings WHERE profile_id=?',
                               (profile_id,)).fetchone()[0]
            errors = db.execute('SELECT COUNT(*) FROM embedding_errors WHERE profile_id=?',
                                (profile_id,)).fetchone()[0]
            profile = db.execute('SELECT dimensions FROM embedding_profiles WHERE profile_id=?',
                                 (profile_id,)).fetchone()
            bytes_used = db.execute('''SELECT COALESCE(SUM(length(vector_blob)),0)
                FROM chunk_embeddings WHERE profile_id=?''',(profile_id,)).fetchone()[0]
        with rag_index.connect() as rag:
            target = rag.execute('SELECT COUNT(*) FROM chunks').fetchone()[0]
            orphan = db_count_orphans(self, profile_id, rag_index.path)
            profile_row=self.profile(profile_id)
            policy=json.loads(profile_row['semantic_config_json']).get('input_policy','chunk-context-v1')
        invalid=stale_inputs=0
        with self.connect() as db:
            db.execute('ATTACH DATABASE ? AS ragcheck',(str(rag_index.path),))
            for row in db.execute('''SELECT e.input_fingerprint,e.vector_blob,e.dimensions,e.dtype,e.normalized,
                e.chunk_id,e.window_count,e.token_count,e.truncated,c.text,c.context_text
                FROM chunk_embeddings e LEFT JOIN ragcheck.chunks c ON c.chunk_id=e.chunk_id
                WHERE e.profile_id=?''',(profile_id,)):
                try:
                    vector=_decode_vector(row['vector_blob'],row['dimensions'],row['dtype'])
                    if not row['normalized'] or abs(float(np.linalg.norm(vector))-1)>1e-4:
                        invalid+=1
                except ValueError: invalid+=1
                if row['text'] is not None and row['input_fingerprint']!=document_input_fingerprint(
                        profile_id,policy,row['text'],row['context_text']):
                    stale_inputs+=1
        result.update({'stored_rows':count,'target_current_chunks':target,
                       'orphan_embeddings':orphan,'error_rows':errors,
                       'dimensions':profile['dimensions'],'vector_bytes':bytes_used,
                       'database_bytes':self.path.stat().st_size,
                       'invalid_vectors':invalid,'stale_input_fingerprints':stale_inputs,
                       'pending_current_chunks':max(0,target-count+orphan+stale_inputs+invalid)})
        if (invalid or stale_inputs or orphan or count - orphan != target
                or not result.get('persisted_counters_consistent', False)):
            result['synchronized'] = False
            result['diagnostic_inconsistency'] = True
            result['counter_inconsistency'] = not result.get('persisted_counters_consistent', False)
        else:
            result['diagnostic_inconsistency'] = False
            result['counter_inconsistency'] = False
        return result


def db_count_orphans(store, profile_id, rag_path):
    with store.connect() as db:
        db.execute('ATTACH DATABASE ? AS ragcheck', (str(rag_path),))
        return db.execute('''SELECT COUNT(*) FROM chunk_embeddings e WHERE e.profile_id=?
            AND NOT EXISTS (SELECT 1 FROM ragcheck.chunks c WHERE c.chunk_id=e.chunk_id)''',
            (profile_id,)).fetchone()[0]


class EmbeddingBuildService:
    def __init__(self, directory, provider: EmbeddingProvider, *, rag_index=None, store=None):
        self.root = Path(directory).resolve()
        self.rag = rag_index or RAGIndex(directory)
        self.store = store or EmbeddingStore(directory)
        self.provider = provider
        self.info = provider.describe()
        self.profile_id = self.info.profile_id
        self.input_policy = self.info.semantic_configuration.get('input_policy', 'chunk-context-v1')
        if self.input_policy != 'chunk-context-v1':
            raise ValueError(f'El proveedor declara una política de input no soportada: {self.input_policy}')

    def build(self, *, rebuild=False, batch_size=32, limit=None, manifest_path=None,
              model_load_ms=None):
        if batch_size < 1: raise ValueError('batch_size debe ser mayor que cero')
        if limit is not None and limit < 1: raise ValueError('limit debe ser mayor que cero')
        pipeline = self.rag.pipeline_status()
        if not pipeline['catalog_built'] or not pipeline['occurrences_current']:
            raise RuntimeError('Catálogo/chunking/ocurrencias obsoletos; ejecute rag build y rag chunk antes de generar embeddings')
        with self.rag.connect() as db:
            before_generation = int(db.execute("SELECT value FROM rag_meta WHERE key='chunk_generation'").fetchone()[0])
            target = db.execute('SELECT COUNT(*) FROM chunks').fetchone()[0]
        run_id = uuid.uuid4().hex
        started = _now()
        build_clock=time.perf_counter()
        input_prep_ms=inference_ms=persistence_ms=0.0
        if manifest_path is None:
            manifest_path = self.root / 'rag' / 'embedding-manifests' / f'{run_id}.json'
        manifest_path = Path(manifest_path)
        if manifest_path.exists():
            raise FileExistsError(f'El manifiesto ya existe y es inmutable: {manifest_path}')
        with self.store.connect() as db:
            EmbeddingStore.ensure_profile(db, self.info)
            interrupted=db.execute("SELECT run_id,manifest_path FROM embedding_runs WHERE profile_id=? AND status='running'",
                                   (self.profile_id,)).fetchall()
            for prior in interrupted:
                db.execute("UPDATE embedding_runs SET status='interrupted',finished_at=?,details_json=? WHERE run_id=?",
                    (_now(),_json({'reason':'una ejecución posterior reanudó el perfil'}),prior['run_id']))
            if interrupted:
                prior_manifest=interrupted[-1]['manifest_path']
                if prior_manifest and Path(prior_manifest).exists():
                    try:
                        previous=json.loads(Path(prior_manifest).read_text(encoding='utf-8'))
                        previous['status']='interrupted'; previous['finished_at']=_now()
                        previous['interruption_reason']='Una ejecución posterior reanudó el perfil.'
                        Path(prior_manifest).write_text(json.dumps(previous,ensure_ascii=False,indent=2),encoding='utf-8')
                    except (OSError,ValueError): pass
            if rebuild:
                db.execute('DELETE FROM chunk_embeddings WHERE profile_id=?', (self.profile_id,))
                db.execute('DELETE FROM embedding_errors WHERE profile_id=?', (self.profile_id,))
            db.execute('''INSERT OR REPLACE INTO embedding_builds(profile_id,status,chunk_generation,
                target_chunks,embedded_chunks,pending_chunks,error_count,run_id,started_at,finished_at,details_json)
                VALUES (?, 'building', ?, ?, 0, ?, 0, ?, ?, NULL, '{}')''',
                (self.profile_id, before_generation, target, target, run_id, started))
            db.execute('''INSERT INTO embedding_runs(run_id,profile_id,status,started_at,manifest_path,details_json)
                VALUES (?,?, 'running', ?, ?, '{}')''',
                (run_id,self.profile_id,started,str(manifest_path)))
        empty_timing={'model_load_ms':model_load_ms,'input_preparation_ms':0.0,
            'provider_inference_ms':0.0,'persistence_ms':0.0,'generation_total_ms':0.0}
        initial_manifest=self._manifest(run_id,started,started,'building',target,0,0,0,0,
            before_generation,before_generation,[],[],0,batch_size,limit,empty_timing)
        self._write_manifest(manifest_path,initial_manifest)
        embedded = errors = reused = generated = 0
        generated_input_tokens = reused_input_tokens = effective_model_tokens = 0
        generated_windows = 0
        length_tokens=[]; window_counts=[]; truncated_inputs=0
        last_id = ''
        remaining_limit = limit
        while True:
            sql = 'SELECT chunk_id,text,context_text FROM chunks WHERE chunk_id>? ORDER BY chunk_id LIMIT ?'
            size = min(batch_size, remaining_limit) if remaining_limit is not None else batch_size
            if size <= 0: break
            with self.rag.connect() as db:
                batch = [dict(r) for r in db.execute(sql,(last_id,size))]
            if not batch: break
            last_id = batch[-1]['chunk_id']
            inputs = []
            prep_start=time.perf_counter()
            for row in batch:
                prepared = prepare_document_input(
                    row['text'], row['context_text'], self.provider, input_policy=self.input_policy)
                text, fp, tokens = prepared.text, prepared.input_fingerprint, prepared.token_count
                inputs.append((row,text,fp,tokens))
            input_prep_ms+=(time.perf_counter()-prep_start)*1000
            todo=[]
            with self.store.connect() as db:
                for row,text,fp,tokens in inputs:
                    stored=db.execute('''SELECT input_fingerprint,vector_blob,dimensions,dtype,normalized,
                        window_count,token_count,truncated
                        FROM chunk_embeddings WHERE profile_id=? AND chunk_id=?''',
                        (self.profile_id,row['chunk_id'])).fetchone()
                    valid=False
                    if stored and stored['input_fingerprint']==fp and stored['dimensions']==self.info.dimensions:
                        try:
                            vector=_decode_vector(stored['vector_blob'],stored['dimensions'],stored['dtype'])
                            valid=stored['normalized'] and np.isfinite(vector).all() and abs(float(np.linalg.norm(vector))-1)<1e-4
                        except ValueError: valid=False
                    if valid:
                        reused+=1; embedded+=1
                        length_tokens.append(int(stored['token_count']))
                        window_counts.append(int(stored['window_count']))
                        reused_input_tokens += int(stored['token_count'])
                        truncated_inputs+=int(stored['truncated'])
                    else: todo.append((row,text,fp,tokens))
            if todo:
                try:
                    inference_start=time.perf_counter()
                    vectors=np.asarray(self.provider.embed_documents([item[1] for item in todo]),dtype=np.float32)
                    inference_ms+=(time.perf_counter()-inference_start)*1000
                    if vectors.shape != (len(todo),self.info.dimensions):
                        raise ValueError(f'El proveedor devolvió forma {vectors.shape}; esperada {(len(todo),self.info.dimensions)}')
                    norms=np.linalg.norm(vectors,axis=1)
                    if not np.isfinite(vectors).all() or not np.isfinite(norms).all() or np.any(norms==0):
                        raise ValueError('El proveedor devolvió NaN, infinito o vector de norma cero')
                    vectors=(vectors/norms[:,None]).astype('<f4',copy=False)
                    stats=getattr(self.provider,'last_document_stats',[])
                    persistence_start=time.perf_counter()
                    with self.store.connect() as db:
                        for pos,(row,text,fp,tokens) in enumerate(todo):
                            stat=stats[pos] if pos<len(stats) else {}
                            db.execute('''INSERT OR REPLACE INTO chunk_embeddings(profile_id,chunk_id,
                                input_fingerprint,vector_blob,dimensions,dtype,normalized,window_count,token_count,
                                truncated,created_at) VALUES (?,?,?,?,?,'float32',1,?,?,?,?)''',
                                (self.profile_id,row['chunk_id'],fp,vectors[pos].tobytes(),self.info.dimensions,
                                 int(stat.get('window_count',1)),int(stat.get('token_count',tokens)),
                                 int(stat.get('truncated',0)),_now()))
                            length_tokens.append(int(stat.get('token_count',tokens)))
                            window_counts.append(int(stat.get('window_count',1)))
                            generated_input_tokens += int(stat.get('token_count',tokens))
                            effective_model_tokens += int(stat.get('effective_token_count', stat.get('token_count',tokens)))
                            generated_windows += int(stat.get('window_count',1))
                            truncated_inputs+=int(stat.get('truncated',0))
                            db.execute('DELETE FROM embedding_errors WHERE profile_id=? AND chunk_id=?',
                                       (self.profile_id,row['chunk_id']))
                    persistence_ms+=(time.perf_counter()-persistence_start)*1000
                    generated+=len(todo); embedded+=len(todo)
                except Exception as exc:
                    with self.store.connect() as db:
                        for row,text,fp,tokens in todo:
                            db.execute('''INSERT OR REPLACE INTO embedding_errors(profile_id,chunk_id,
                                input_fingerprint,error,updated_at) VALUES (?,?,?,?,?)''',
                                (self.profile_id,row['chunk_id'],fp,f'{type(exc).__name__}: {exc}',_now()))
                    errors+=len(todo)
            with self.store.connect() as db:
                db.execute('UPDATE embedding_builds SET embedded_chunks=?,pending_chunks=?,error_count=? WHERE profile_id=?',
                    (embedded,max(0,target-(embedded+errors)),errors,self.profile_id))
            if remaining_limit is not None: remaining_limit-=len(batch)
        with self.rag.connect() as db:
            after_generation=int(db.execute("SELECT value FROM rag_meta WHERE key='chunk_generation'").fetchone()[0])
        current_pipeline=self.rag.pipeline_status()
        stable=(after_generation==before_generation and current_pipeline['occurrences_current'])
        complete=stable and errors==0 and embedded==target and limit is None
        status='complete' if complete else ('stale' if not stable else
            ('partial' if embedded or limit is not None else 'failed'))
        finished=_now()
        total_generation_ms=(time.perf_counter()-build_clock)*1000
        timing={'model_load_ms':model_load_ms,'input_preparation_ms':input_prep_ms,
                'provider_inference_ms':inference_ms,'persistence_ms':persistence_ms,
                'generation_total_ms':total_generation_ms}
        details={'generated':generated,'reused':reused,'errors':errors,
                 'generation_before':before_generation,'generation_after':after_generation,
                 'input_policy':self.input_policy,'model_info':asdict(self.info),'timing_ms':timing,
                 'generated_input_tokens':generated_input_tokens,
                 'reused_input_tokens':reused_input_tokens,
                 'effective_tokens_sent_to_model':effective_model_tokens,
                 'windows_processed':generated_windows}
        manifest=self._manifest(run_id,started,finished,status,target,embedded,generated,reused,errors,
                                before_generation,after_generation,length_tokens,window_counts,
                                truncated_inputs,batch_size,limit,timing,
                                generated_input_tokens=generated_input_tokens,
                                reused_input_tokens=reused_input_tokens,
                                effective_model_tokens=effective_model_tokens,
                                generated_windows=generated_windows)
        manifest['manifest_path']=str(manifest_path)
        self._write_manifest(manifest_path,manifest)
        details['manifest_path']=str(manifest_path)
        with self.store.connect() as db:
            db.execute('''UPDATE embedding_builds SET status=?,chunk_generation=?,target_chunks=?,
                embedded_chunks=?,pending_chunks=?,error_count=?,finished_at=?,details_json=? WHERE profile_id=?''',
                (status,after_generation,target,embedded,max(0,target-embedded),errors,finished,_json(details),self.profile_id))
            db.execute("UPDATE embedding_runs SET status=?,finished_at=?,details_json=? WHERE run_id=?",
                       (status,finished,_json(details),run_id))
        return {'profile_id':self.profile_id,'run_id':run_id,'status':status,
                'target_chunks':target,'embedded_chunks':embedded,'generated_embeddings':generated,
                'reused_embeddings':reused,'errors':errors,'chunk_generation_before':before_generation,
                'chunk_generation_after':after_generation,'manifest_path':str(manifest_path),
                'timing_ms':timing,
                'store_status':self.store.quick_status(self.profile_id,self.rag)}

    @staticmethod
    def _write_manifest(path,manifest):
        path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
        temporary=path.with_suffix(path.suffix+'.tmp')
        temporary.write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(temporary,path)

    def _manifest(self,run_id,started,finished,status,target,embedded,generated,reused,errors,
                  generation_before,generation_after,length_tokens,window_counts,truncated,batch_size,limit,timing,
                  *, generated_input_tokens=0, reused_input_tokens=0,
                  effective_model_tokens=0, generated_windows=0):
        with self.rag.connect() as db:
            documents=[dict(r) for r in db.execute('''SELECT document_id,representation_type,
                representation_sha256,processing_fingerprint FROM indexed_documents ORDER BY document_id''')]
            captures=[dict(r) for r in db.execute('''SELECT DISTINCT source,source_id,capture_id
                FROM document_relations ORDER BY source,source_id,capture_id''')]
            digest=hashlib.sha256()
            for row in db.execute('SELECT chunk_id,text,context_text,representation_sha256 FROM chunks ORDER BY chunk_id'):
                digest.update(_json(tuple(row)).encode()); digest.update(b'\n')
            chunk_count=db.execute('SELECT COUNT(*) FROM chunks').fetchone()[0]
        commit=None; dirty=None; changed_files=[]
        project_root=Path(__file__).resolve().parents[3]
        try:
            commit=subprocess.run(['git','-C',str(project_root),'rev-parse','HEAD'],check=True,
                capture_output=True,text=True).stdout.strip()
            changed_files=subprocess.run(['git','-C',str(project_root),'status','--porcelain','--untracked-files=no'],
                check=True,capture_output=True,text=True).stdout.splitlines()
            dirty=bool(changed_files)
        except (OSError,subprocess.CalledProcessError): pass
        relevant = []
        for base in (project_root / 'src' / 'public_grants' / 'rag',
                     project_root / 'tests'):
            if not base.exists():
                continue
            for path in sorted(base.rglob('*.py')):
                if '__pycache__' in path.parts or (base.name == 'tests' and not path.name.startswith('test_rag')):
                    continue
                relative = path.relative_to(project_root).as_posix()
                relevant.append((relative, hashlib.sha256(path.read_bytes()).hexdigest()))
        cli_path = project_root / 'src' / 'public_grants' / 'cli.py'
        if cli_path.exists():
            relevant.append(('src/public_grants/cli.py', hashlib.sha256(cli_path.read_bytes()).hexdigest()))
        relevant.sort()
        code_fingerprint = hashlib.sha256(_json(relevant).encode()).hexdigest()
        hardware={'platform':sys.platform,'machine':os.uname().machine if hasattr(os,'uname') else None,
                  'cpu_count':os.cpu_count(),'max_rss':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                  'max_rss_unit':'KiB on Linux','cuda_available':False,'gpu_name':None,
                  'gpu_memory_peak_bytes':None}
        try:
            import torch
            hardware['cuda_available']=torch.cuda.is_available()
            if hardware['cuda_available']: hardware['gpu_name']=torch.cuda.get_device_name(0)
        except ImportError: pass
        def distribution(values):
            if not values:return {'count':0}
            array=np.asarray(values,dtype=np.float64)
            return {'count':len(values),'min':float(array.min()),'median':float(np.median(array)),
                'mean':float(array.mean()),'p95':float(np.percentile(array,95)),'max':float(array.max())}
        return {'manifest_version':'rag-embedding-manifest-v1','run_id':run_id,
            'created_at':started,'finished_at':finished,'status':status,
            'git':{'commit':commit,'working_tree_dirty':dirty,'changed_tracked_files':changed_files,
                   'relevant_content_fingerprint':code_fingerprint,
                   'relevant_files': [item[0] for item in relevant]},
            'corpus':{'catalog_version':'rag-catalog-v2','chunker_code_version':'structural-v2',
                'chunk_count':chunk_count,'target_chunks':target,'chunk_generation_before':generation_before,
                'chunk_generation_after':generation_after,'chunk_set_fingerprint':digest.hexdigest(),
                'selected_captures':captures,'representations':documents},
            'embedding':{'profile_id':self.profile_id,'profile_fingerprint':self.info.semantic_fingerprint,
                'model_info':asdict(self.info),'input_policy':self.input_policy,'batch_size':batch_size,
                'limit':limit,'generated':generated,'reused':reused,'embedded':embedded,'errors':errors,
                'generated_input_tokens':generated_input_tokens,
                'reused_input_tokens':reused_input_tokens,
                'effective_tokens_sent_to_model':effective_model_tokens,
                'windows_processed':generated_windows,
                'input_token_distribution':distribution(length_tokens),
                'window_count_distribution':distribution(window_counts),'truncated_inputs':truncated},
            'performance':{**timing,'generated_chunks_per_second_total_time':(generated/(timing['generation_total_ms']/1000)
                         if timing['generation_total_ms'] else None),
                         'generated_chunks_per_second_inference':(generated/(timing['provider_inference_ms']/1000)
                         if timing['provider_inference_ms'] else None),
                         'effective_model_tokens_per_second':(effective_model_tokens/(timing['provider_inference_ms']/1000)
                         if timing['provider_inference_ms'] else None)},
            'environment':{'python':sys.version,'sqlite':sqlite3.sqlite_version,
                'dependencies':dependency_versions(),'hardware':hardware}}


def _decode_vector(blob, dimensions, dtype='float32'):
    if dtype!='float32' or len(blob)!=dimensions*4:
        raise ValueError('BLOB vectorial con tipo o longitud incompatible')
    vector=np.frombuffer(blob,dtype='<f4')
    if vector.shape!=(dimensions,) or not np.isfinite(vector).all():
        raise ValueError('Vector BLOB corrupto')
    return vector


class VectorRetriever:
    def __init__(self, directory, profile_id: str, provider: EmbeddingProvider, *,
                 index_path=None, store=None, allow_partial=False, read_only=False):
        self.root=Path(directory).resolve()
        self.rag=RAGIndex(directory,path=index_path,read_only=read_only)
        self.store=store or EmbeddingStore(directory,read_only=read_only)
        self.profile_id=profile_id
        self.provider=provider
        self.allow_partial=allow_partial

    def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        if query.raw_match:
            raise ValueError('raw_match es exclusivo del recuperador léxico')
        if not query.text.strip(): raise ValueError('La consulta no puede estar vacía')
        if query.top_k<1: raise ValueError('top_k debe ser mayor que cero')
        started=time.perf_counter()
        status=self.store.quick_status(self.profile_id,self.rag)
        partial_usable = (self.allow_partial and status['status'] in {'partial','failed'}
                          and status.get('persisted_counters_consistent', False)
                          and status.get('pipeline', {}).get('occurrences_current', False))
        if not status['synchronized'] and not partial_usable:
            if status.get('profile_exists') and not status.get('coverage_complete', False):
                raise RuntimeError(
                    'Perfil incompleto o Vector inválido; Cobertura vectorial inconsistente: '
                    f"{status.get('valid_embedding_rows', 0)}/{status.get('eligible_chunks', 0)} "
                    f"embeddings válidos y {status.get('orphan_embeddings', 0)} huérfanos "
                    f"para perfil {self.profile_id}; ejecute `public-grants rag embedding-status "
                    f"--profile {self.profile_id}` y sincronice con `public-grants rag embed --profile {self.profile_id}`")
            raise RuntimeError('Perfil vectorial incompleto u obsoleto; ejecute `public-grants rag embed --profile ...`')
        RetrievalServices.validate_capture_scope(self.rag,self.root,query.scope)
        info=self.provider.describe()
        if info.profile_id!=self.profile_id:
            raise ValueError('El proveedor no coincide con el perfil seleccionado')
        profile=self.store.profile(self.profile_id)
        input_policy=json.loads(profile['semantic_config_json']).get('input_policy','chunk-context-v1')
        query_start=time.perf_counter()
        query_vector=np.asarray(self.provider.embed_queries([query.text]),dtype=np.float32)
        query_ms=(time.perf_counter()-query_start)*1000
        if query_vector.shape!=(1,info.dimensions) or not np.isfinite(query_vector).all():
            raise ValueError('El proveedor devolvió embedding de consulta inválido')
        q=query_vector[0]; norm=float(np.linalg.norm(q))
        if norm==0 or not np.isfinite(norm): raise ValueError('Embedding de consulta con norma cero')
        q=q/norm
        clauses,params=RetrievalServices.filter_sql(query.scope)
        rel=' AND '.join(clauses)
        sql=f'''SELECT e.chunk_id,e.input_fingerprint,e.vector_blob,e.dimensions,e.dtype,e.normalized,
                   c.text,c.context_text
            FROM emb.chunk_embeddings e JOIN chunks c ON c.chunk_id=e.chunk_id
            JOIN indexed_documents d ON d.document_id=c.indexed_document_id
            WHERE e.profile_id=? AND EXISTS (SELECT 1 FROM chunk_occurrences o
              WHERE o.chunk_id=c.chunk_id{(' AND '+rel) if rel else ''})'''
        load_start=time.perf_counter()
        with self.rag.connect() as db:
            db.execute('ATTACH DATABASE ? AS emb',(str(self.store.path),))
            eligible_count=db.execute(f'''SELECT COUNT(*) FROM chunks c
                JOIN indexed_documents d ON d.document_id=c.indexed_document_id
                WHERE EXISTS (SELECT 1 FROM chunk_occurrences o WHERE o.chunk_id=c.chunk_id
                 {(' AND '+rel) if rel else ''})''',params).fetchone()[0]
            candidates=[dict(r) for r in db.execute(sql,(self.profile_id,*params))]
            if candidates:
                vectors=[]
                valid_candidates=[]
                for row in candidates:
                    expected=document_input_fingerprint(self.profile_id,input_policy,
                        row['text'],row['context_text'])
                    if row['input_fingerprint']!=expected:
                        if status['synchronized']:
                            raise RuntimeError(f"Fingerprint de input obsoleto para chunk {row['chunk_id']}")
                        continue
                    if row['dimensions']!=info.dimensions or not row['normalized']:
                        raise RuntimeError(f"Vector inválido para chunk {row['chunk_id']}")
                    vector=_decode_vector(row['vector_blob'],row['dimensions'],row['dtype'])
                    length=float(np.linalg.norm(vector))
                    if length==0 or abs(length-1)>1e-4:
                        raise RuntimeError(f"Vector no normalizado para chunk {row['chunk_id']}")
                    vectors.append(vector); valid_candidates.append(row)
                candidates=valid_candidates
            else: vectors=[]
        load_ms=(time.perf_counter()-load_start)*1000
        sim_start=time.perf_counter()
        if candidates:
            matrix=np.vstack(vectors).astype(np.float32,copy=False)
            scores=matrix@q
            order=sorted(range(len(candidates)),key=lambda i:(-float(scores[i]),candidates[i]['chunk_id']))[:query.top_k]
            selected=[(candidates[i]['chunk_id'],float(scores[i])) for i in order]
        else: selected=[]
        score_ms=(time.perf_counter()-sim_start)*1000
        ids=[item[0] for item in selected]
        if ids:
            marks=','.join('?' for _ in ids)
            with self.rag.connect() as db:
                rows=[dict(r) for r in db.execute(f'''SELECT c.*,d.language AS document_language
                    FROM chunks c JOIN indexed_documents d ON d.document_id=c.indexed_document_id
                    WHERE c.chunk_id IN ({marks})''',ids)]
                by_id={r['chunk_id']:r for r in rows}
                rows=[by_id[chunk_id] for chunk_id in ids]
                occurrence_map=RetrievalServices.occurrences(db,rows,query.scope,query)
                scores_by_id=dict(selected)
                for row in rows: row['score']=scores_by_id[row['chunk_id']]
        else: rows=[]; occurrence_map={}
        hits=RetrievalServices.build_hits(rows,occurrence_map,score_order='higher_is_better',
                                          retriever='numpy-cosine')
        total=(time.perf_counter()-started)*1000
        config={'profile_id':self.profile_id,'provider':info.provider,'model':info.model,
            'requested_revision':info.requested_revision,'effective_revision':info.effective_revision,
            'profile_fingerprint':info.semantic_fingerprint,'dimensions':info.dimensions,
            'normalization':'cosine; persisted float32 L2-normalized','similarity':'cosine',
            'score_order':'higher_is_better','eligible_candidates':eligible_count,
            'vectors_considered':len(candidates),'profile_coverage':status.get('embedded_chunks',0),
            'profile_target':status.get('target_chunks',0),'partial_allowed':self.allow_partial,
            'catalog_generation':status.get('pipeline',{}).get('catalog_generation',0),
            'chunk_generation':status.get('chunk_generation',0),
            'timings_ms':{'total':total,'query_embedding':query_ms,
                'vector_load_and_validate':load_ms,'similarity_and_rank':score_ms}}
        warnings=() if status['synchronized'] else ('Perfil parcial; los candidatos ausentes no pudieron recuperarse.',)
        result = RetrievalResult(query.text,query.text,query.scope,'numpy-cosine',config,hits,total,warnings)
        if query.call_context:
            from .applicability import prioritize_call_scope
            result = prioritize_call_scope(result, self.rag, query)
        return result
