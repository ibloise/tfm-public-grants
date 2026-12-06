"""Repositorios de consulta SQLite en solo lectura para el visor."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3


class ReviewRepository:
    def __init__(self, corpus_root: str | Path, rag_path: str | Path | None = None):
        self.root = Path(corpus_root).resolve()
        self.corpus_path = self.root / 'index.sqlite3'
        self.rag_path = Path(rag_path).resolve() if rag_path else self.root / 'rag' / 'rag.sqlite3'

    @staticmethod
    @contextmanager
    def _connect(path: Path):
        if not path.is_file():
            raise FileNotFoundError(path)
        db = sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _rows(db, sql, params=()):
        return [dict(row) for row in db.execute(sql, params)]

    def calls(self, *, source=None, search=None, limit=5000):
        sql = '''SELECT c.*, s.latest_capture_id,s.latest_captured_at,s.capture_count,
          s.document_count,s.downloaded_observation_count,s.pending_observation_count,
          s.failed_observation_count,(SELECT cap.raw_json FROM captures cap WHERE cap.source=c.source
          AND cap.source_id=c.source_id ORDER BY cap.captured_at DESC,cap.id DESC LIMIT 1) raw_json
          FROM calls c LEFT JOIN v_corpus_call_summary s
          USING(source,source_id)'''
        clauses, params = [], []
        if source:
            clauses.append('c.source=?'); params.append(source)
        if search:
            clauses.append('(c.source_id LIKE ? OR EXISTS (SELECT 1 FROM captures x WHERE x.source=c.source AND x.source_id=c.source_id AND x.raw_json LIKE ?))')
            params.extend((f'%{search}%', f'%{search}%'))
        if clauses: sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY c.source,c.source_id LIMIT ?'; params.append(limit)
        with self._connect(self.corpus_path) as db: rows=self._rows(db, sql, params)
        for row in rows:
            try: raw=json.loads(row.get('raw_json') or '{}')
            except (TypeError,ValueError): raw={}
            row['title']=next((raw.get(k) for k in ('title','titulo','nombre','title_en','callTitle','topicTitle') if isinstance(raw.get(k),str)),None)
        return rows

    def call(self, source, source_id):
        with self._connect(self.corpus_path) as db:
            row = db.execute('''SELECT * FROM captures WHERE source=? AND source_id=?
                ORDER BY captured_at DESC,id DESC LIMIT 1''', (source, str(source_id))).fetchone()
            if not row: return None
            data = dict(row)
            try: data['raw'] = json.loads(data['raw_json'])
            except (TypeError, ValueError): data['raw'] = {}
            return data

    def documents_for_call(self, source, source_id):
        with self._connect(self.corpus_path) as db:
            return self._rows(db, '''SELECT t.*,r.relation FROM v_corpus_document_trace t JOIN relations r
                ON r.source=t.source AND r.source_id=t.source_id AND r.document_id=t.document_id
                AND r.capture_id=t.capture_id WHERE t.source=? AND t.source_id=?
                ORDER BY t.document_id,t.capture_id''', (source, str(source_id)))

    def indexed_documents_for_call(self, source, source_id):
        with self._connect(self.rag_path) as db:
            return self._rows(db, '''SELECT DISTINCT d.*,r.relation,r.capture_id,r.corpus_document_id,
                r.document_occurrence_key,r.provenance_json,b.build_status AS processing_status,
                b.error AS processing_error,(SELECT COUNT(*) FROM chunks c WHERE c.indexed_document_id=d.document_id) chunk_count
                FROM indexed_documents d
                JOIN document_relations r ON r.indexed_document_id=d.document_id
                LEFT JOIN chunk_builds b ON b.indexed_document_id=d.document_id
                WHERE r.source=? AND r.source_id=? ORDER BY d.document_id''', (source, str(source_id)))

    def chunks(self, *, source=None, source_id=None, document_id=None, search=None, limit=300):
        sql = '''SELECT DISTINCT c.*,d.path AS document_path,d.representation_type AS document_representation,
          r.source,r.source_id,r.capture_id,r.corpus_document_id,r.relation
          FROM chunks c JOIN indexed_documents d ON d.document_id=c.indexed_document_id
          LEFT JOIN chunk_occurrences r USING(chunk_id)'''
        clauses, params = [], []
        if source: clauses.append('r.source=?'); params.append(source)
        if source_id is not None: clauses.append('r.source_id=?'); params.append(str(source_id))
        if document_id: clauses.append('d.document_id=?'); params.append(document_id)
        if search: clauses.append('(c.text LIKE ? OR c.chunk_id LIKE ? OR c.context_text LIKE ?)'); params.extend([f'%{search}%']*3)
        if clauses: sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY c.indexed_document_id,c.position LIMIT ?'; params.append(limit)
        with self._connect(self.rag_path) as db: return self._rows(db, sql, params)

    def occurrences(self, chunk_id):
        with self._connect(self.rag_path) as db:
            return self._rows(db, 'SELECT * FROM chunk_occurrences WHERE chunk_id=? ORDER BY source,source_id,capture_id', (chunk_id,))

    def stats(self):
        result = {}
        for key, path, tables in [('corpus', self.corpus_path, ('calls','documents','document_observations','contents')),
                                  ('rag', self.rag_path, ('indexed_documents','chunks','chunk_occurrences','lexical_entries'))]:
            try:
                with self._connect(path) as db:
                    result[key] = {t: db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in tables}
            except (FileNotFoundError, sqlite3.Error): result[key] = None
        if result['corpus'] is not None:
            with self._connect(self.corpus_path) as db:
                result['statuses'] = {r['status']:r['n'] for r in db.execute('SELECT status,COUNT(*) n FROM document_observations GROUP BY status')}
        embedding_path=self.root/'rag'/'embeddings.sqlite3'
        try:
            with self._connect(embedding_path) as db:
                profiles=self._rows(db,'SELECT profile_id,provider,model,dimensions FROM embedding_profiles ORDER BY profile_id')
                result['embeddings']={'profiles':profiles,'counts':{p['profile_id']:db.execute('SELECT COUNT(*) FROM chunk_embeddings WHERE profile_id=?',(p['profile_id'],)).fetchone()[0] for p in profiles}}
        except (FileNotFoundError,sqlite3.Error): result['embeddings']=None
        return result

