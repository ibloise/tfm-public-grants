"""Almacén de objetos e índice SQLite versionado del corpus local."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile


class ObjectSizeMismatch(ValueError):
    """El stream acabó con un tamaño distinto del tamaño declarado."""
    def __init__(self, expected, actual, sha256):
        self.expected, self.actual, self.sha256 = expected, actual, sha256
        super().__init__(f'tamaño declarado {expected}; recibido {actual}')


class ObjectTooLarge(ValueError):
    pass


class ObjectStore:
    """Publica únicamente objetos completos y verificados por SHA-256."""
    def __init__(self, root, *, max_bytes=50 * 1024 * 1024):
        self.root, self.max_bytes = Path(root), max_bytes

    def path_for(self, sha256):
        return self.root / 'objects' / sha256[:2] / sha256

    def put(self, chunks, *, expected_size=None):
        objects = self.root / 'objects'
        objects.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix='.partial-', dir=objects)
        digest, size = hashlib.sha256(), 0
        try:
            with os.fdopen(fd, 'wb') as stream:
                for chunk in chunks:
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise ObjectTooLarge(f'Objeto supera el límite de {self.max_bytes} bytes')
                    stream.write(chunk)
                    digest.update(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            hexdigest = digest.hexdigest()
            if expected_size is not None and size != expected_size:
                raise ObjectSizeMismatch(expected_size, size, hexdigest)
            path = self.path_for(hexdigest)
            path.parent.mkdir(parents=True, exist_ok=True)
            if not (path.exists() and self.verify(hexdigest, size)):
                os.replace(temp_name, path)
            return {'sha256': hexdigest, 'size_bytes': size,
                    'path': str(path.relative_to(self.root))}
        finally:
            close = getattr(chunks, 'close', None)
            try:
                if close:
                    close()
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)

    def verify(self, sha256, size_bytes=None):
        if not isinstance(sha256, str) or len(sha256) != 64 or any(c not in '0123456789abcdef' for c in sha256):
            return False
        try:
            digest, size = hashlib.sha256(), 0
            with self.path_for(sha256).open('rb') as stream:
                for block in iter(lambda: stream.read(64 * 1024), b''):
                    size += len(block)
                    digest.update(block)
        except OSError:
            return False
        return digest.hexdigest() == sha256 and (size_bytes is None or size == size_bytes)


class CorpusIndex:
    """Índice SQLite con referencias, observaciones por captura y contenidos."""
    SCHEMA_VERSION = 3

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'index.sqlite3'
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version == 0 and self._has_table(db, 'documents'):
                self._migrate_v1(db)
            elif version == 0:
                self._create_schema(db)
                db.execute(f'PRAGMA user_version={self.SCHEMA_VERSION}')
            elif version == 2:
                self._migrate_v2(db)
            elif version != self.SCHEMA_VERSION:
                raise RuntimeError(f'Versión SQLite no soportada: {version}')
            self._create_views(db)

    @staticmethod
    def _has_table(db, name):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _create_schema(db):
        statements = [
            'CREATE TABLE IF NOT EXISTS calls(source TEXT NOT NULL, source_id TEXT NOT NULL, acquisition_status TEXT NOT NULL DEFAULT \'discovered\', PRIMARY KEY(source,source_id))',
            'CREATE TABLE IF NOT EXISTS captures(id TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL, captured_at TEXT NOT NULL, raw_json TEXT NOT NULL, status TEXT NOT NULL, manifest_json TEXT, FOREIGN KEY(source,source_id) REFERENCES calls(source,source_id))',
            'CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, source TEXT NOT NULL, reference TEXT NOT NULL, metadata_json TEXT NOT NULL, is_external INTEGER NOT NULL DEFAULT 0, UNIQUE(source,reference))',
            'CREATE TABLE IF NOT EXISTS contents(sha256 TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL, path TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 1)',
            'CREATE TABLE IF NOT EXISTS document_observations(id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL, capture_id TEXT NOT NULL, status TEXT NOT NULL, sha256 TEXT, observed_sha256 TEXT, size_bytes INTEGER, path TEXT, error TEXT, metadata_json TEXT NOT NULL, UNIQUE(document_id,capture_id), FOREIGN KEY(document_id) REFERENCES documents(id), FOREIGN KEY(capture_id) REFERENCES captures(id), FOREIGN KEY(sha256) REFERENCES contents(sha256))',
            'CREATE TABLE IF NOT EXISTS relations(id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL, document_id INTEGER NOT NULL, relation TEXT NOT NULL, capture_id TEXT NOT NULL, UNIQUE(source,source_id,document_id,relation,capture_id), FOREIGN KEY(source,source_id) REFERENCES calls(source,source_id), FOREIGN KEY(document_id) REFERENCES documents(id), FOREIGN KEY(capture_id) REFERENCES captures(id))',
            '''CREATE TABLE IF NOT EXISTS document_occurrences(
                occurrence_key TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
                capture_id TEXT NOT NULL, page INTEGER, result_position INTEGER NOT NULL,
                reference TEXT, identifier_json TEXT, call_identifier_json TEXT, language_json TEXT,
                url TEXT NOT NULL, relation TEXT NOT NULL, source_path TEXT NOT NULL,
                document_id INTEGER NOT NULL, metadata_json TEXT NOT NULL,
                FOREIGN KEY(source,source_id) REFERENCES calls(source,source_id),
                FOREIGN KEY(capture_id) REFERENCES captures(id),
                FOREIGN KEY(document_id) REFERENCES documents(id))''',
            'CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, source TEXT NOT NULL, started_at TEXT NOT NULL, status TEXT NOT NULL, plan_json TEXT NOT NULL, plan_identity TEXT NOT NULL, mode TEXT NOT NULL)',
            'CREATE TABLE IF NOT EXISTS run_calls(run_id TEXT NOT NULL, source_id TEXT NOT NULL, status TEXT NOT NULL, capture_id TEXT, error TEXT, updated_at TEXT NOT NULL, PRIMARY KEY(run_id,source_id), FOREIGN KEY(run_id) REFERENCES runs(id), FOREIGN KEY(capture_id) REFERENCES captures(id))',
            'CREATE INDEX IF NOT EXISTS idx_observations_status ON document_observations(status)',
            'CREATE INDEX IF NOT EXISTS idx_relations_call ON relations(source,source_id)',
            'CREATE INDEX IF NOT EXISTS idx_occurrences_capture ON document_occurrences(capture_id,page,result_position)',
            'CREATE INDEX IF NOT EXISTS idx_occurrences_document ON document_occurrences(document_id,capture_id)',
            'CREATE INDEX IF NOT EXISTS idx_runs_identity ON runs(source,plan_identity,status)',
        ]
        for statement in statements:
            db.execute(statement)

    @staticmethod
    def _create_views(db):
        """Vistas de lectura para recorrer convocatorias, documentos y contenidos."""
        for name in ('v_corpus_document_occurrences', 'v_corpus_content_reuse', 'v_corpus_document_trace', 'v_corpus_call_summary'):
            db.execute(f'DROP VIEW IF EXISTS {name}')
        statements = [
            '''CREATE VIEW v_corpus_call_summary AS
            SELECT c.source, c.source_id, c.acquisition_status,
                (SELECT cap.id FROM captures cap WHERE cap.source=c.source AND cap.source_id=c.source_id
                 ORDER BY cap.captured_at DESC, cap.id DESC LIMIT 1) AS latest_capture_id,
                (SELECT cap.captured_at FROM captures cap WHERE cap.source=c.source AND cap.source_id=c.source_id
                 ORDER BY cap.captured_at DESC, cap.id DESC LIMIT 1) AS latest_captured_at,
                COUNT(DISTINCT cap.id) AS capture_count,
                COUNT(DISTINCT r.document_id) AS document_count,
                COUNT(DISTINCT CASE WHEN o.status='downloaded' THEN o.id END) AS downloaded_observation_count,
                COUNT(DISTINCT CASE WHEN o.status='reused' THEN o.id END) AS reused_observation_count,
                COUNT(DISTINCT CASE WHEN o.status='pending' THEN o.id END) AS pending_observation_count,
                COUNT(DISTINCT CASE WHEN o.status IN ('failed','inconsistent') THEN o.id END) AS failed_observation_count
            FROM calls c
            LEFT JOIN captures cap ON cap.source=c.source AND cap.source_id=c.source_id
            LEFT JOIN relations r ON r.source=c.source AND r.source_id=c.source_id AND r.capture_id=cap.id
            LEFT JOIN document_observations o ON o.document_id=r.document_id AND o.capture_id=cap.id
            GROUP BY c.source,c.source_id,c.acquisition_status''',
            '''CREATE VIEW v_corpus_document_trace AS
            SELECT r.source, r.source_id, c.acquisition_status, r.capture_id, cap.captured_at,
                cap.status AS capture_status, d.id AS document_id, d.reference, d.is_external,
                r.relation, COALESCE(o.status,'unobserved') AS document_status,
                o.sha256, o.observed_sha256, COALESCE(o.size_bytes, content.size_bytes) AS size_bytes,
                COALESCE(o.path, content.path) AS path, content.verified AS content_verified,
                o.error, d.metadata_json AS document_metadata_json,
                o.metadata_json AS observation_metadata_json
            FROM relations r
            JOIN calls c ON c.source=r.source AND c.source_id=r.source_id
            JOIN captures cap ON cap.id=r.capture_id
            JOIN documents d ON d.id=r.document_id
            LEFT JOIN document_observations o ON o.document_id=d.id AND o.capture_id=r.capture_id
            LEFT JOIN contents content ON content.sha256=o.sha256''',
            '''CREATE VIEW v_corpus_content_reuse AS
            WITH linked AS (
                SELECT t.*, content.sha256 AS content_sha256, content.size_bytes AS content_size_bytes,
                    content.path AS content_path, content.verified AS content_verified
                FROM v_corpus_document_trace t
                JOIN contents content ON content.sha256=t.sha256
                WHERE t.sha256 IS NOT NULL
            ), reuse_counts AS (
                SELECT content_sha256,
                    COUNT(DISTINCT source || '|' || source_id) AS related_call_count,
                    COUNT(DISTINCT source || '|' || reference) AS related_reference_count,
                    COUNT(DISTINCT capture_id) AS observation_capture_count
                FROM linked GROUP BY content_sha256
            )
            SELECT linked.*, reuse_counts.related_call_count,
                reuse_counts.related_reference_count, reuse_counts.observation_capture_count
            FROM linked JOIN reuse_counts USING(content_sha256)''',
            '''CREATE VIEW v_corpus_document_occurrences AS
            SELECT x.occurrence_key,x.source,x.source_id,x.capture_id,x.page,x.result_position,
                x.reference AS variant_reference,x.identifier_json,x.call_identifier_json,x.language_json,
                x.url,x.relation,x.source_path,x.document_id,d.reference AS document_reference,
                o.status AS document_status,o.sha256,content.path AS content_path,
                x.metadata_json AS occurrence_metadata_json
            FROM document_occurrences x JOIN documents d ON d.id=x.document_id
            LEFT JOIN document_observations o ON o.document_id=x.document_id AND o.capture_id=x.capture_id
            LEFT JOIN contents content ON content.sha256=o.sha256''',
        ]
        for statement in statements:
            db.execute(statement)

    def _migrate_v2(self, db):
        """Extiende el índice de forma aditiva; las relaciones existentes no cambian."""
        self._create_schema(db)
        db.execute(f'PRAGMA user_version={self.SCHEMA_VERSION}')

    def _migrate_v1(self, db):
        """Migra esquema inicial preservando sus tablas bajo nombres legacy."""
        for table in ('relations', 'documents', 'runs', 'captures'):
            if self._has_table(db, table):
                db.execute(f'ALTER TABLE {table} RENAME TO legacy_{table}_v1')
        if not self._has_table(db, 'calls'):
            db.execute('CREATE TABLE calls(source TEXT, source_id TEXT, PRIMARY KEY(source,source_id))')
        call_columns = {row['name'] for row in db.execute('PRAGMA table_info(calls)')}
        if 'acquisition_status' not in call_columns:
            db.execute("ALTER TABLE calls ADD COLUMN acquisition_status TEXT NOT NULL DEFAULT 'discovered'")
        self._create_schema(db)
        if self._has_table(db, 'legacy_captures_v1'):
            for capture in db.execute('SELECT * FROM legacy_captures_v1').fetchall():
                db.execute('INSERT OR IGNORE INTO calls(source,source_id) VALUES (?,?)',
                           (capture['source'], capture['source_id']))
                db.execute('INSERT OR IGNORE INTO captures(id,source,source_id,captured_at,raw_json,status,manifest_json) VALUES (?,?,?,?,?,?,NULL)',
                           (capture['id'], capture['source'], capture['source_id'], capture['captured_at'],
                            capture['raw_json'], capture['status']))
        old_docs = db.execute('SELECT * FROM legacy_documents_v1').fetchall()
        old_relations = db.execute('SELECT * FROM legacy_relations_v1').fetchall() if self._has_table(db, 'legacy_relations_v1') else []
        rels_by_doc = {}
        for rel in old_relations:
            rels_by_doc.setdefault(rel['document_id'], []).append(rel)
        for old in old_docs:
            source, ref = old['source'], str(old['reference'] if old['reference'] is not None else f"legacy-row:{old['id']}")
            metadata = old['metadata_json'] if 'metadata_json' in old.keys() else '{}'
            legacy_error = old['error'] if 'error' in old.keys() else None
            db.execute('INSERT OR IGNORE INTO calls(source,source_id) VALUES (?,?)',
                       (source, str(rels_by_doc.get(old['id'], [{'source_id': 'legacy-unknown'}])[0]['source_id'])))
            db.execute('INSERT OR IGNORE INTO documents(source,reference,metadata_json) VALUES (?,?,?)', (source, ref, metadata or '{}'))
            doc_id = db.execute('SELECT id FROM documents WHERE source=? AND reference=?', (source, ref)).fetchone()['id']
            sha = old['sha256']
            content_valid = False
            if sha:
                path = f'objects/{sha[:2]}/{sha}'
                size = old['size_bytes'] or 0
                verified = int(ObjectStore(self.root).verify(sha, size))
                content_valid = bool(verified)
                db.execute('INSERT OR IGNORE INTO contents VALUES (?,?,?,?)', (sha, size, path, verified))
            related = rels_by_doc.get(old['id'], [])
            old_status = old['status'] if content_valid or not sha else 'inconsistent'
            old_error = legacy_error if content_valid or not sha else 'Objeto histórico ausente o corrupto durante migración; registro preservado en legacy_documents_v1.'
            if not related:
                source_id = 'legacy-unknown'
                capture_id = f"legacy-unlinked-document:{old['id']}"
                db.execute('INSERT OR IGNORE INTO calls(source,source_id) VALUES (?,?)', (source, source_id))
                db.execute('INSERT OR IGNORE INTO captures(id,source,source_id,captured_at,raw_json,status) VALUES (?,?,?,?,?,?)',
                           (capture_id, source, source_id, 'unknown', '{}', 'legacy_unlinked'))
                db.execute('INSERT INTO document_observations(document_id,capture_id,status,sha256,observed_sha256,size_bytes,path,error,metadata_json) VALUES (?,?,?,?,?,?,?,?,?)',
                           (doc_id, capture_id, old_status, sha if sha and self._content_exists(db, sha) else None,
                            sha if sha and not content_valid else None, old['size_bytes'], old['path'] if 'path' in old.keys() else None, old_error, metadata or '{}'))
            for rel in related:
                # Legacy relation rows may refer to capture IDs absent from the index.
                capture = db.execute('SELECT id FROM captures WHERE id=?', (rel['capture_id'],)).fetchone()
                capture_id = capture['id'] if capture else f"legacy-missing-capture:{old['id']}:{rel['capture_id']}"
                if not capture:
                    db.execute('INSERT OR IGNORE INTO calls(source,source_id) VALUES (?,?)', (rel['source'], rel['source_id']))
                    db.execute('INSERT OR IGNORE INTO captures(id,source,source_id,captured_at,raw_json,status) VALUES (?,?,?,?,?,?)',
                               (capture_id, rel['source'], rel['source_id'], 'unknown', '{}', 'legacy_capture_missing'))
                db.execute('INSERT OR IGNORE INTO document_observations(document_id,capture_id,status,sha256,observed_sha256,size_bytes,path,error,metadata_json) VALUES (?,?,?,?,?,?,?,?,?)',
                           (doc_id, capture_id, old_status, sha if sha and self._content_exists(db, sha) else None,
                            sha if sha and not content_valid else None, old['size_bytes'], old['path'] if 'path' in old.keys() else None, old_error, metadata or '{}'))
                db.execute('INSERT OR IGNORE INTO calls(source,source_id) VALUES (?,?)', (rel['source'], rel['source_id']))
                db.execute('INSERT OR IGNORE INTO relations(source,source_id,document_id,relation,capture_id) VALUES (?,?,?,?,?)',
                           (rel['source'], rel['source_id'], doc_id, rel['relation'], capture_id))
        if self._has_table(db, 'legacy_runs_v1'):
            for run in db.execute('SELECT * FROM legacy_runs_v1').fetchall():
                plan_json = run['plan_json']
                plan = {}
                try:
                    plan = json.loads(plan_json)
                    identity = self.plan_identity(plan, acquisition={'download_zip': False})
                except (ValueError, TypeError):
                    identity = f"legacy:{run['id']}"
                db.execute('INSERT OR IGNORE INTO runs(id,source,started_at,status,plan_json,plan_identity,mode) VALUES (?,?,?,?,?,?,?)',
                           (run['id'], run['source'], run['started_at'], run['status'], plan_json, identity, 'refresh'))
                selected = plan.get('selected', []) if isinstance(plan, dict) else []
                for item in selected:
                    if not isinstance(item, dict) or item.get('source_id') is None:
                        continue
                    source_id = str(item['source_id'])
                    capture = db.execute('''SELECT id,status FROM captures WHERE source=? AND source_id=?
                        ORDER BY captured_at DESC LIMIT 1''', (run['source'], source_id)).fetchone()
                    call_status = ('completed' if capture and capture['status'] in {'completed', 'completed_technically'}
                                   else 'partial' if capture else 'failed')
                    db.execute('''INSERT OR IGNORE INTO run_calls(run_id,source_id,status,capture_id,error,updated_at)
                        VALUES (?,?,?,?,?,?)''', (run['id'], source_id, call_status,
                        capture['id'] if capture else None, None if capture else 'Sin captura histórica indexada.',
                        run['started_at']))
        db.execute(f'PRAGMA user_version={self.SCHEMA_VERSION}')

    @staticmethod
    def _content_exists(db, sha):
        return db.execute('SELECT 1 FROM contents WHERE sha256=? AND verified=1', (sha,)).fetchone() is not None

    @staticmethod
    def plan_identity(plan, *, acquisition=None):
        selected = [{'source_id': str(item['source_id']), 'selection_date': item.get('selection_date'),
                     'date_status': item.get('date_status'), 'order': item.get('order')}
                    for item in plan.get('selected', [])]
        identity_data = {'source': plan.get('source'), 'parameters': plan.get('parameters', {}),
                         'selected': selected, 'acquisition': acquisition or {}}
        return hashlib.sha256(json.dumps(identity_data, ensure_ascii=False, sort_keys=True,
                                         separators=(',', ':')).encode()).hexdigest()

    def record_capture(self, source, source_id, capture_id, captured_at, raw, status='details_retrieved', manifest=None):
        with self.connect() as db:
            db.execute('INSERT INTO calls(source,source_id) VALUES (?,?) ON CONFLICT(source,source_id) DO NOTHING', (source, str(source_id)))
            db.execute('''INSERT INTO captures(id,source,source_id,captured_at,raw_json,status,manifest_json)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,
                manifest_json=COALESCE(excluded.manifest_json,captures.manifest_json)''',
                       (capture_id, source, str(source_id), captured_at, json.dumps(raw, ensure_ascii=False), status,
                        json.dumps(manifest, ensure_ascii=False) if manifest is not None else None))

    def record_document(self, source, source_id, capture_id, reference, relation, metadata,
                        stored=None, status='pending', *, error=None, observed_sha256=None):
        reference = str(reference)
        metadata_json = json.dumps(metadata, ensure_ascii=False)
        with self.connect() as db:
            db.execute('INSERT INTO calls(source,source_id) VALUES (?,?) ON CONFLICT(source,source_id) DO NOTHING', (source, str(source_id)))
            if not db.execute('SELECT 1 FROM captures WHERE id=?', (capture_id,)).fetchone():
                raise ValueError(f'Captura desconocida: {capture_id}')
            external = int(reference.startswith(('http://', 'https://')))
            db.execute('INSERT INTO documents(source,reference,metadata_json,is_external) VALUES (?,?,?,?) ON CONFLICT(source,reference) DO UPDATE SET metadata_json=excluded.metadata_json,is_external=excluded.is_external',
                       (source, reference, metadata_json, external))
            document_id = db.execute('SELECT id FROM documents WHERE source=? AND reference=?', (source, reference)).fetchone()['id']
            if stored:
                store = ObjectStore(self.root)
                expected_path = store.path_for(stored['sha256']).relative_to(self.root).as_posix()
                if (Path(stored['path']).as_posix() != expected_path
                        or not store.verify(stored['sha256'], stored['size_bytes'])):
                    observed_sha256 = stored['sha256']
                    error = 'El objeto no supera la verificación de ruta, SHA-256 o tamaño al indexar.'
                    status, stored = 'inconsistent', None
                else:
                    stored = {**stored, 'path': expected_path}
            if stored:
                db.execute('INSERT INTO contents(sha256,size_bytes,path,verified) VALUES (?,?,?,1) ON CONFLICT(sha256) DO UPDATE SET size_bytes=excluded.size_bytes,path=excluded.path,verified=1',
                           (stored['sha256'], stored['size_bytes'], stored['path']))
            sha = stored['sha256'] if stored else None
            size = stored['size_bytes'] if stored else None
            db.execute('''INSERT INTO document_observations(document_id,capture_id,status,sha256,observed_sha256,size_bytes,path,error,metadata_json)
                VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(document_id,capture_id) DO UPDATE SET
                status=excluded.status,sha256=excluded.sha256,observed_sha256=excluded.observed_sha256,
                size_bytes=excluded.size_bytes,path=excluded.path,error=excluded.error,metadata_json=excluded.metadata_json''',
                       (document_id, capture_id, status, sha, observed_sha256, size,
                        stored['path'] if stored else None, error, metadata_json))
            db.execute('INSERT INTO relations(source,source_id,document_id,relation,capture_id) VALUES (?,?,?,?,?) ON CONFLICT(source,source_id,document_id,relation,capture_id) DO NOTHING',
                       (source, str(source_id), document_id, relation, capture_id))
        return status

    def record_document_occurrence(self, *, occurrence_key, source, source_id, capture_id,
                                   page, result_position, variant_reference, identifier,
                                   call_identifier, language, url, relation, source_path,
                                   metadata):
        """Registra una aparición exacta sin crear otro contenido ni sobrescribir observaciones."""
        with self.connect() as db:
            capture = db.execute('SELECT source,source_id FROM captures WHERE id=?',
                                 (capture_id,)).fetchone()
            if not capture or capture['source'] != source or capture['source_id'] != str(source_id):
                raise ValueError('La captura no corresponde a la fuente y topic de la aparición')
            db.execute('INSERT INTO calls(source,source_id) VALUES (?,?) ON CONFLICT(source,source_id) DO NOTHING',
                       (source, str(source_id)))
            document_metadata = json.dumps(metadata, ensure_ascii=False)
            external = int(url.startswith(('http://', 'https://')))
            db.execute('''INSERT INTO documents(source,reference,metadata_json,is_external)
                VALUES (?,?,?,?) ON CONFLICT(source,reference) DO NOTHING''',
                       (source, url, document_metadata, external))
            document_id = db.execute('SELECT id FROM documents WHERE source=? AND reference=?',
                                     (source, url)).fetchone()['id']
            db.execute('''INSERT INTO relations(source,source_id,document_id,relation,capture_id)
                VALUES (?,?,?,?,?) ON CONFLICT(source,source_id,document_id,relation,capture_id) DO NOTHING''',
                       (source, str(source_id), document_id, relation, capture_id))
            db.execute('''INSERT OR IGNORE INTO document_occurrences(
                occurrence_key,source,source_id,capture_id,page,result_position,reference,
                identifier_json,call_identifier_json,language_json,url,relation,source_path,
                document_id,metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (occurrence_key, source, str(source_id), capture_id, page, result_position,
                 variant_reference, json.dumps(identifier, ensure_ascii=False),
                 json.dumps(call_identifier, ensure_ascii=False), json.dumps(language, ensure_ascii=False),
                 url, relation, source_path, document_id, document_metadata))
            return document_id

    def set_call_status(self, source, source_id, status):
        with self.connect() as db:
            db.execute('''INSERT INTO calls(source,source_id,acquisition_status) VALUES (?,?,?)
                ON CONFLICT(source,source_id) DO UPDATE SET acquisition_status=excluded.acquisition_status''',
                       (source, str(source_id), status))

    def capture_resources_valid(self, capture_id):
        """Comprueba recursos binarios solicitados sin alterar recursos omitidos."""
        store = ObjectStore(self.root)
        valid = True
        with self.connect() as db:
            rows = db.execute('''SELECT o.id,o.status,o.sha256,o.size_bytes,d.source,d.reference
                FROM document_observations o JOIN documents d ON d.id=o.document_id
                JOIN relations r ON r.document_id=d.id AND r.capture_id=o.capture_id
                WHERE o.capture_id=? AND (r.relation IN
                    ('convocatoria_documento','convocatoria_zip','convocatoria_ficha_pdf')
                    OR r.relation LIKE 'sedia_topic_document%') ''',
                (capture_id,)).fetchall()
            for row in rows:
                if row['status'] in {'not_requested', 'not_applicable', 'unavailable', 'skipped'}:
                    continue
                object_valid = bool(row['sha256']) and store.verify(row['sha256'], row['size_bytes'])
                if row['status'] not in {'downloaded', 'reused'} or not object_valid:
                    valid = False
                    if row['sha256'] and not object_valid:
                        db.execute('UPDATE contents SET verified=0 WHERE sha256=?', (row['sha256'],))
                        db.execute('UPDATE document_observations SET status=?,observed_sha256=?,sha256=NULL,error=? WHERE id=?',
                                   ('failed', row['sha256'], 'Objeto local ausente o corrupto; requiere reanudación.', row['id']))
        return valid

    def status(self):
        with self.connect() as db:
            return {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    for table in ('calls','captures','documents','contents','document_observations','relations','document_occurrences','runs','run_calls')}

    def status_summary(self):
        with self.connect() as db:
            return {
                'calls': {row['acquisition_status']: row['count'] for row in db.execute(
                    'SELECT acquisition_status,COUNT(*) AS count FROM calls GROUP BY acquisition_status')},
                'runs': {row['status']: row['count'] for row in db.execute(
                    'SELECT status,COUNT(*) AS count FROM runs GROUP BY status')},
                'documents': {row['status']: row['count'] for row in db.execute(
                    'SELECT status,COUNT(*) AS count FROM document_observations GROUP BY status')},
            }

    def inspect(self, source, source_id):
        with self.connect() as db:
            return {
                'captures': [dict(r) for r in db.execute('SELECT * FROM captures WHERE source=? AND source_id=? ORDER BY captured_at', (source, str(source_id)))],
                'documents': [dict(r) for r in db.execute('''SELECT d.*, o.status,o.sha256,o.observed_sha256,o.size_bytes,o.path,o.error,o.capture_id,r.relation
                    FROM documents d JOIN relations r ON r.document_id=d.id
                    LEFT JOIN document_observations o ON o.document_id=d.id AND o.capture_id=r.capture_id
                    WHERE r.source=? AND r.source_id=? ORDER BY r.capture_id,d.id''', (source, str(source_id)))],
            }

    def pending_documents(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT d.*,o.status,o.error,o.capture_id FROM documents d JOIN document_observations o ON o.document_id=d.id WHERE o.status IN ('pending','failed','inconsistent') ORDER BY d.id")]

    def export(self, path, *, portable=False):
        """Exporta metadatos verificables; portable=True copia los objetos válidos."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        store = ObjectStore(self.root)
        with self.connect() as db:
            tables = ('calls','captures','documents','contents','document_observations','relations','document_occurrences','runs','run_calls')
            order_by = {'calls': 'source,source_id', 'captures': 'captured_at,id',
                        'documents': 'source,reference', 'contents': 'sha256',
                        'document_observations': 'document_id,capture_id,id',
                        'relations': 'source,source_id,document_id,relation,capture_id',
                        'document_occurrences': 'capture_id,page,result_position,occurrence_key',
                        'runs': 'started_at,id', 'run_calls': 'run_id,source_id'}
            payload = {'version': 3, 'export_type': 'portable' if portable else 'metadata',
                       'database_schema_version': self.SCHEMA_VERSION,
                       'tables': {table: [dict(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY {order_by[table]}')]
                                  for table in tables}}
        verification_errors = []
        object_dir = target.with_name(target.name + '.objects')
        portable_paths = {}
        for content in payload['tables']['contents']:
            source_path = self.root / content['path']
            valid = store.verify(content['sha256'], content['size_bytes'])
            content['verified_at_export'] = valid
            if not valid:
                verification_errors.append(content['sha256'])
                continue
            if portable:
                relative = Path(content['sha256'][:2]) / content['sha256']
                destination = object_dir / 'objects' / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.exists() or not ObjectStore(object_dir).verify(content['sha256'], content['size_bytes']):
                    shutil.copyfile(source_path, destination)
                if not ObjectStore(object_dir).verify(content['sha256'], content['size_bytes']):
                    content['verified_at_export'] = False
                    verification_errors.append(content['sha256'])
                    continue
                content['path'] = (Path(target.name + '.objects') / 'objects' / relative).as_posix()
                portable_paths[content['sha256']] = content['path']
            else:
                content['path'] = Path(content['path']).as_posix()
        for observation in payload['tables']['document_observations']:
            sha = observation.get('sha256')
            if portable and sha in portable_paths:
                observation['path'] = portable_paths[sha]
            elif observation.get('path'):
                observation['path'] = Path(observation['path']).as_posix()
        for capture in payload['tables']['captures']:
            if not capture.get('manifest_json'):
                continue
            manifest = json.loads(capture['manifest_json'])
            if portable:
                manifest['detail_path'] = None
                manifest['detail_embedded'] = True
            for item in manifest.get('documents', []):
                sha = item.get('sha256')
                if sha in portable_paths:
                    item['path'] = portable_paths[sha]
                elif item.get('path'):
                    item['path'] = Path(item['path']).as_posix()
            zip_record = manifest.get('zip') or {}
            if zip_record.get('sha256') in portable_paths:
                zip_record['path'] = portable_paths[zip_record['sha256']]
            elif zip_record.get('path'):
                zip_record['path'] = Path(zip_record['path']).as_posix()
            capture['manifest_json'] = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
        payload['object_verification_errors'] = verification_errors
        payload['portable_objects_directory'] = object_dir.name if portable else None
        payload['portable'] = portable and not verification_errors
        payload['path_base'] = 'manifest_directory' if portable else 'corpus_root'
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return payload
