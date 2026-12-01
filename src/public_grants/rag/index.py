"""SQLite independiente para el catálogo RAG y sus relaciones."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .models import Chunk, ChunkOccurrence, DocumentRelation, IndexedDocument


class RAGIndex:
    SCHEMA_VERSION = 3

    def __init__(self, directory, *, path=None):
        directory = Path(directory)
        self.path = Path(path) if path is not None else directory / 'rag' / 'rag.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2, self.SCHEMA_VERSION):
                raise RuntimeError(f'Versión de RAGIndex no soportada: {version}')
            self._create_schema(db)
            self._migrate_chunk_schema(db)
            db.execute(f'PRAGMA user_version={self.SCHEMA_VERSION}')
            db.execute('INSERT OR REPLACE INTO rag_meta(key,value) VALUES (?,?)',
                       ('schema_version', str(self.SCHEMA_VERSION)))

    @contextmanager
    def connect(self):
        """Abre una conexión corta; el índice no conserva conexiones permanentes."""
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
            '''CREATE TABLE IF NOT EXISTS rag_meta(
                key TEXT PRIMARY KEY, value TEXT NOT NULL)''',
            '''CREATE TABLE IF NOT EXISTS indexed_documents(
                document_id TEXT PRIMARY KEY, source_content_id TEXT NOT NULL,
                source_content_sha256 TEXT, representation_id TEXT NOT NULL,
                representation_sha256 TEXT NOT NULL, representation_type TEXT NOT NULL,
                path TEXT NOT NULL, language TEXT, processing_fingerprint TEXT NOT NULL,
                metadata_json TEXT NOT NULL, alternate_representations_json TEXT NOT NULL,
                config_version TEXT NOT NULL,
                UNIQUE(source_content_id,representation_id))''',
            '''CREATE TABLE IF NOT EXISTS document_relations(
                relation_id TEXT PRIMARY KEY, indexed_document_id TEXT NOT NULL,
                source TEXT NOT NULL, source_id TEXT NOT NULL, capture_id TEXT NOT NULL,
                corpus_document_id INTEGER, document_occurrence_key TEXT, relation TEXT NOT NULL,
                language TEXT, provenance_json TEXT NOT NULL,
                FOREIGN KEY(indexed_document_id) REFERENCES indexed_documents(document_id))''',
            '''CREATE TABLE IF NOT EXISTS chunks(
                chunk_id TEXT PRIMARY KEY, indexed_document_id TEXT NOT NULL, text TEXT NOT NULL,
                position INTEGER NOT NULL, block_type TEXT NOT NULL,
                section_hierarchy_json TEXT NOT NULL, locator_json TEXT NOT NULL,
                page_start INTEGER, page_end INTEGER, chunking_version TEXT NOT NULL,
                representation_type TEXT NOT NULL DEFAULT '',
                representation_sha256 TEXT NOT NULL DEFAULT '',
                token_estimate INTEGER NOT NULL DEFAULT 0,
                context_text TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(indexed_document_id) REFERENCES indexed_documents(document_id))''',
            '''CREATE TABLE IF NOT EXISTS chunk_occurrences(
                occurrence_id TEXT PRIMARY KEY, chunk_id TEXT NOT NULL, source TEXT NOT NULL,
                source_id TEXT NOT NULL, capture_id TEXT NOT NULL, corpus_document_id INTEGER,
                document_occurrence_key TEXT, relation TEXT NOT NULL, language TEXT,
                provenance_json TEXT NOT NULL,
                FOREIGN KEY(chunk_id) REFERENCES chunks(chunk_id))''',
            '''CREATE TABLE IF NOT EXISTS catalog_limitations(
                limitation_id TEXT PRIMARY KEY, code TEXT NOT NULL, source TEXT,
                source_id TEXT, capture_id TEXT, path TEXT, detail TEXT NOT NULL)''',
            '''CREATE TABLE IF NOT EXISTS chunk_builds(
                indexed_document_id TEXT PRIMARY KEY, representation_type TEXT NOT NULL,
                representation_sha256 TEXT NOT NULL, chunking_version TEXT NOT NULL,
                source_representation_type TEXT NOT NULL DEFAULT '',
                source_representation_sha256 TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(indexed_document_id) REFERENCES indexed_documents(document_id))''',
            '''CREATE TABLE IF NOT EXISTS chunk_limitations(
                limitation_id TEXT PRIMARY KEY, indexed_document_id TEXT NOT NULL,
                code TEXT NOT NULL, path TEXT, detail TEXT NOT NULL,
                FOREIGN KEY(indexed_document_id) REFERENCES indexed_documents(document_id))''',
        ]
        for statement in statements:
            db.execute(statement)
        db.execute('CREATE INDEX IF NOT EXISTS idx_rag_relations_call '
                   'ON document_relations(source,source_id,capture_id)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_rag_relations_corpus_document '
                   'ON document_relations(corpus_document_id)')

    @staticmethod
    def _migrate_chunk_schema(db):
        columns = {row['name'] for row in db.execute('PRAGMA table_info(chunks)')}
        additions = {
            'representation_type': "TEXT NOT NULL DEFAULT ''",
            'representation_sha256': "TEXT NOT NULL DEFAULT ''",
            'token_estimate': 'INTEGER NOT NULL DEFAULT 0',
            'context_text': "TEXT NOT NULL DEFAULT ''",
        }
        for name, declaration in additions.items():
            if name not in columns:
                db.execute(f'ALTER TABLE chunks ADD COLUMN {name} {declaration}')
        build_columns = {row['name'] for row in db.execute('PRAGMA table_info(chunk_builds)')}
        for name in ('source_representation_type', 'source_representation_sha256'):
            if name not in build_columns:
                db.execute(f"ALTER TABLE chunk_builds ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _insert_documents(db, documents, config_version):
        for item in documents:
            values = (item.document_id, item.source_content_id, item.source_content_sha256,
                      item.representation_id, item.representation_sha256, item.representation_type,
                      item.path, item.language, item.processing_fingerprint,
                      json.dumps(item.metadata, ensure_ascii=False, sort_keys=True),
                      json.dumps([artifact.__dict__ for artifact in item.alternate_representations],
                                 ensure_ascii=False, sort_keys=True), config_version)
            db.execute('''INSERT INTO indexed_documents(
                document_id,source_content_id,source_content_sha256,representation_id,
                representation_sha256,representation_type,path,language,processing_fingerprint,
                metadata_json,alternate_representations_json,config_version)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(document_id) DO UPDATE SET
                    path=excluded.path,language=excluded.language,metadata_json=excluded.metadata_json,
                    alternate_representations_json=excluded.alternate_representations_json,
                    config_version=excluded.config_version''', values)

    @staticmethod
    def _insert_relations(db, relations):
        for item in relations:
            db.execute('''INSERT INTO document_relations(
                relation_id,indexed_document_id,source,source_id,capture_id,corpus_document_id,
                document_occurrence_key,relation,language,provenance_json)
                VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (item.relation_id, item.indexed_document_id, item.source, item.source_id,
                 item.capture_id, item.corpus_document_id, item.document_occurrence_key,
                 item.relation, item.language,
                 json.dumps(item.provenance, ensure_ascii=False, sort_keys=True)))

    @staticmethod
    def _insert_limitations(db, limitations):
        for item in limitations:
            db.execute('''INSERT OR REPLACE INTO catalog_limitations(
                limitation_id,code,source,source_id,capture_id,path,detail)
                VALUES (?,?,?,?,?,?,?)''',
                (item['limitation_id'], item['code'], item.get('source'), item.get('source_id'),
                 item.get('capture_id'), item.get('path'), item['detail']))

    @staticmethod
    def _prune_orphan_documents(db):
        db.execute('''DELETE FROM chunk_occurrences WHERE chunk_id IN (
            SELECT chunk_id FROM chunks WHERE indexed_document_id IN (
                SELECT d.document_id FROM indexed_documents d WHERE NOT EXISTS (
                    SELECT 1 FROM document_relations r WHERE r.indexed_document_id=d.document_id)))''')
        db.execute('''DELETE FROM chunks WHERE indexed_document_id IN (
            SELECT d.document_id FROM indexed_documents d WHERE NOT EXISTS (
                SELECT 1 FROM document_relations r WHERE r.indexed_document_id=d.document_id))''')
        db.execute('''DELETE FROM chunk_limitations WHERE indexed_document_id IN (
            SELECT d.document_id FROM indexed_documents d WHERE NOT EXISTS (
                SELECT 1 FROM document_relations r WHERE r.indexed_document_id=d.document_id))''')
        db.execute('''DELETE FROM chunk_builds WHERE indexed_document_id IN (
            SELECT d.document_id FROM indexed_documents d WHERE NOT EXISTS (
                SELECT 1 FROM document_relations r WHERE r.indexed_document_id=d.document_id))''')
        db.execute('''DELETE FROM indexed_documents WHERE NOT EXISTS (
            SELECT 1 FROM document_relations r WHERE r.indexed_document_id=indexed_documents.document_id)''')

    def sync(self, documents: list[IndexedDocument], relations: list[DocumentRelation],
             limitations: list[dict], *, config_version: str,
             scope_sources=None, scope_calls=None):
        """Sincroniza un ámbito y conserva documentos y chunks que siguen relacionados.

        ``None`` en ambos parámetros significa catálogo completo. ``scope_calls`` contiene
        pares (fuente, identificador); ``scope_sources`` sustituye todos los calls de esas fuentes.
        """
        with self.connect() as db:
            if scope_sources is None and scope_calls is None:
                db.execute('DELETE FROM document_relations')
                db.execute('DELETE FROM catalog_limitations')
            else:
                sources = set(scope_sources or ())
                calls = set(scope_calls or ())
                predicates, params = [], []
                if sources:
                    placeholders = ','.join('?' for _ in sources)
                    predicates.append(f'source IN ({placeholders})')
                    params.extend(sorted(sources))
                if calls:
                    predicates.extend('(source=? AND source_id=?)' for _ in calls)
                    for source, source_id in sorted(calls):
                        params.extend((source, source_id))
                where = ' OR '.join(predicates) or '0'
                db.execute(f'DELETE FROM document_relations WHERE {where}', params)
                # Limitations can be capture scoped or call/source scoped.
                db.execute(f'DELETE FROM catalog_limitations WHERE {where}', params)
            self._insert_documents(db, documents, config_version)
            self._insert_relations(db, relations)
            self._insert_limitations(db, limitations)
            db.execute('''DELETE FROM chunk_occurrences AS o WHERE NOT EXISTS (
                SELECT 1 FROM chunks c JOIN document_relations r
                  ON r.indexed_document_id=c.indexed_document_id
                WHERE c.chunk_id=o.chunk_id AND r.source=o.source AND r.source_id=o.source_id
                  AND r.capture_id=o.capture_id
                  AND r.corpus_document_id IS o.corpus_document_id
                  AND r.document_occurrence_key IS o.document_occurrence_key
                  AND r.relation=o.relation AND r.language IS o.language
                  AND r.provenance_json=o.provenance_json)''')
            self._prune_orphan_documents(db)
            db.execute('INSERT OR REPLACE INTO rag_meta(key,value) VALUES (?,?)',
                       ('build_config_version', config_version))
        return self.status()

    def rebuild(self, documents: list[IndexedDocument], relations: list[DocumentRelation],
                limitations: list[dict], *, config_version: str):
        """Descarta explícitamente todos los datos derivados y reconstruye el catálogo."""
        with self.connect() as db:
            db.execute('DELETE FROM chunk_occurrences')
            db.execute('DELETE FROM chunks')
            db.execute('DELETE FROM document_relations')
            db.execute('DELETE FROM chunk_limitations')
            db.execute('DELETE FROM chunk_builds')
            db.execute('DELETE FROM indexed_documents')
            db.execute('DELETE FROM catalog_limitations')
            self._insert_documents(db, documents, config_version)
            self._insert_relations(db, relations)
            self._insert_limitations(db, limitations)
            db.execute('INSERT OR REPLACE INTO rag_meta(key,value) VALUES (?,?)',
                       ('build_config_version', config_version))
        return self.status()

    def status(self):
        with self.connect() as db:
            counts = {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                      for table in ('indexed_documents', 'document_relations', 'chunks',
                                    'chunk_occurrences', 'catalog_limitations')}
            counts['documents_chunked'] = db.execute('SELECT COUNT(*) FROM chunk_builds').fetchone()[0]
            counts['chunking_limitations'] = db.execute('SELECT COUNT(*) FROM chunk_limitations').fetchone()[0]
            row = db.execute("SELECT value FROM rag_meta WHERE key='build_config_version'").fetchone()
            counts['build_config_version'] = row['value'] if row else None
            counts['schema_version'] = self.SCHEMA_VERSION
            return counts

    def list_documents(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM indexed_documents ORDER BY document_id')]

    def documents_for_scope(self, *, source=None, identifiers=None):
        query = '''SELECT DISTINCT d.* FROM indexed_documents d
            JOIN document_relations r ON r.indexed_document_id=d.document_id'''
        clauses, params = [], []
        if source:
            clauses.append('r.source=?'); params.append(source)
        if identifiers:
            clauses.append('r.source_id IN (' + ','.join('?' for _ in identifiers) + ')')
            params.extend(identifiers)
        if clauses:
            query += ' WHERE ' + ' AND '.join(clauses)
        query += ' ORDER BY d.document_id'
        with self.connect() as db:
            return [dict(row) for row in db.execute(query, params)]

    def relations_for_documents(self, document_ids):
        if not document_ids:
            return []
        placeholders = ','.join('?' for _ in document_ids)
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                f'SELECT * FROM document_relations WHERE indexed_document_id IN ({placeholders}) '
                'ORDER BY indexed_document_id,source,source_id,capture_id,relation_id', document_ids)]

    def chunk_build_state(self, document_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM chunk_builds WHERE indexed_document_id=?',
                             (document_id,)).fetchone()
            return dict(row) if row else None

    def chunks_for_documents(self, document_ids):
        if not document_ids:
            return {}
        placeholders = ','.join('?' for _ in document_ids)
        with self.connect() as db:
            rows = db.execute(f'SELECT * FROM chunks WHERE indexed_document_id IN ({placeholders}) '
                              'ORDER BY indexed_document_id,position,chunk_id', document_ids).fetchall()
        output = {}
        for row in rows:
            output.setdefault(row['indexed_document_id'], []).append(Chunk(
                chunk_id=row['chunk_id'], indexed_document_id=row['indexed_document_id'],
                text=row['text'], position=row['position'], block_type=row['block_type'],
                section_hierarchy=tuple(json.loads(row['section_hierarchy_json'])),
                locator=json.loads(row['locator_json']), page_start=row['page_start'],
                page_end=row['page_end'], chunking_version=row['chunking_version'],
                representation_type=row['representation_type'],
                representation_sha256=row['representation_sha256'],
                token_estimate=row['token_estimate'], context_text=row['context_text']))
        return output

    def sync_chunks(self, results, occurrences_by_document):
        """Persiste chunks por documento y refresca sus apariciones en una transacción."""
        with self.connect() as db:
            for result in results:
                document_id = result['document_id']
                if result.get('replace'):
                    db.execute('DELETE FROM chunk_limitations WHERE indexed_document_id=?', (document_id,))
                    for limitation in result.get('limitations', []):
                        db.execute('''INSERT OR REPLACE INTO chunk_limitations(
                            limitation_id,indexed_document_id,code,path,detail) VALUES (?,?,?,?,?)''',
                            (limitation['limitation_id'], document_id, limitation['code'],
                             limitation.get('path'), limitation['detail']))
                if result.get('replace'):
                    db.execute('''DELETE FROM chunk_occurrences WHERE chunk_id IN
                        (SELECT chunk_id FROM chunks WHERE indexed_document_id=?)''', (document_id,))
                    db.execute('DELETE FROM chunks WHERE indexed_document_id=?', (document_id,))
                    if result.get('valid'):
                        for item in result.get('chunks', []):
                            db.execute('''INSERT INTO chunks(
                                chunk_id,indexed_document_id,text,position,block_type,
                                section_hierarchy_json,locator_json,page_start,page_end,chunking_version,
                                representation_type,representation_sha256,token_estimate,context_text)
                                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                                (item.chunk_id, item.indexed_document_id, item.text, item.position,
                                 item.block_type, json.dumps(item.section_hierarchy, ensure_ascii=False),
                                 json.dumps(item.locator, ensure_ascii=False, sort_keys=True),
                                 item.page_start, item.page_end, item.chunking_version,
                                 item.representation_type, item.representation_sha256,
                                 item.token_estimate, item.context_text))
                        db.execute('''INSERT INTO chunk_builds(indexed_document_id,representation_type,
                            representation_sha256,chunking_version,source_representation_type,
                            source_representation_sha256) VALUES (?,?,?,?,?,?)
                            ON CONFLICT(indexed_document_id) DO UPDATE SET
                            representation_type=excluded.representation_type,
                            representation_sha256=excluded.representation_sha256,
                            chunking_version=excluded.chunking_version,
                            source_representation_type=excluded.source_representation_type,
                            source_representation_sha256=excluded.source_representation_sha256''',
                            (document_id, result['representation_type'], result['representation_sha256'],
                             result['chunking_version'], result['source_representation_type'],
                             result['source_representation_sha256']))
                    else:
                        db.execute('DELETE FROM chunk_builds WHERE indexed_document_id=?', (document_id,))
                chunk_ids = [row['chunk_id'] for row in db.execute(
                    'SELECT chunk_id FROM chunks WHERE indexed_document_id=?', (document_id,))]
                if chunk_ids:
                    marks = ','.join('?' for _ in chunk_ids)
                    db.execute(f'DELETE FROM chunk_occurrences WHERE chunk_id IN ({marks})', chunk_ids)
                    for item in occurrences_by_document.get(document_id, []):
                        db.execute('''INSERT INTO chunk_occurrences(
                            occurrence_id,chunk_id,source,source_id,capture_id,corpus_document_id,
                            document_occurrence_key,relation,language,provenance_json)
                            VALUES (?,?,?,?,?,?,?,?,?,?)''',
                            (item.occurrence_id, item.chunk_id, item.source, item.source_id,
                             item.capture_id, item.corpus_document_id, item.document_occurrence_key,
                             item.relation, item.language,
                             json.dumps(item.provenance, ensure_ascii=False, sort_keys=True,
                                        separators=(',', ':'))))

    def inspect_chunks(self, *, source=None, identifiers=None, limit=20):
        query = '''SELECT c.*,d.representation_type AS document_representation,
                d.representation_sha256 AS document_representation_sha256,
                o.occurrence_id,o.source,o.source_id,o.capture_id,o.corpus_document_id,
                o.document_occurrence_key,o.relation,o.language,o.provenance_json,
                r.provenance_json AS relation_provenance_json
            FROM chunks c JOIN indexed_documents d ON d.document_id=c.indexed_document_id
            LEFT JOIN chunk_occurrences o ON o.chunk_id=c.chunk_id
            LEFT JOIN document_relations r
              ON r.relation_id=json_extract(o.provenance_json,'$._relation_id')'''
        clauses, params = [], []
        if source:
            clauses.append('o.source=?'); params.append(source)
        if identifiers:
            clauses.append('o.source_id IN (' + ','.join('?' for _ in identifiers) + ')')
            params.extend(identifiers)
        if clauses:
            query += ' WHERE ' + ' AND '.join(clauses)
        query += ' ORDER BY c.indexed_document_id,c.position,c.chunk_id,o.occurrence_id LIMIT ?'
        params.append(limit)
        with self.connect() as db:
            rows = [dict(row) for row in db.execute(query, params)]
        for row in rows:
            row['section_hierarchy'] = json.loads(row.pop('section_hierarchy_json'))
            row['locator'] = json.loads(row.pop('locator_json'))
            occurrence_provenance = json.loads(row.pop('provenance_json')) if row['occurrence_id'] else {}
            relation_provenance = json.loads(row.pop('relation_provenance_json')) if row.get('relation_provenance_json') else {}
            occurrence_provenance.pop('_relation_id', None)
            row['provenance'] = {**relation_provenance, **occurrence_provenance} if row['occurrence_id'] else None
        return rows
