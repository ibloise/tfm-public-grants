"""SQLite independiente para el catálogo RAG y sus relaciones."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .models import DocumentRelation, IndexedDocument


class RAGIndex:
    SCHEMA_VERSION = 1

    def __init__(self, directory, *, path=None):
        directory = Path(directory)
        self.path = Path(path) if path is not None else directory / 'rag' / 'rag.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, self.SCHEMA_VERSION):
                raise RuntimeError(f'Versión de RAGIndex no soportada: {version}')
            self._create_schema(db)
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
        ]
        for statement in statements:
            db.execute(statement)
        db.execute('CREATE INDEX IF NOT EXISTS idx_rag_relations_call '
                   'ON document_relations(source,source_id,capture_id)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_rag_relations_corpus_document '
                   'ON document_relations(corpus_document_id)')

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
            row = db.execute("SELECT value FROM rag_meta WHERE key='build_config_version'").fetchone()
            counts['build_config_version'] = row['value'] if row else None
            counts['schema_version'] = self.SCHEMA_VERSION
            return counts

    def list_documents(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM indexed_documents ORDER BY document_id')]
