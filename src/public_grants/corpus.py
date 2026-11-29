"""Almacén de objetos SHA-256 e índice local SQLite del corpus."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile


class ObjectStore:
    def __init__(self, root, *, max_bytes=50 * 1024 * 1024):
        self.root, self.max_bytes = Path(root), max_bytes

    def put(self, chunks):
        objects = self.root / 'objects'
        objects.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix='.partial-', dir=objects)
        digest, size = hashlib.sha256(), 0
        try:
            with os.fdopen(fd, 'wb') as stream:
                for chunk in chunks:
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise ValueError(f'Objeto supera el límite de {self.max_bytes} bytes')
                    stream.write(chunk); digest.update(chunk)
                stream.flush(); os.fsync(stream.fileno())
            key = digest.hexdigest()
            path = objects / key[:2] / key
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and self.verify(key, size):
                os.unlink(temp_name)
            else:
                os.replace(temp_name, path)
            return {'sha256': key, 'size_bytes': size, 'path': str(path.relative_to(self.root))}
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def verify(self, sha256, size_bytes=None):
        path = self.root / 'objects' / sha256[:2] / sha256
        try:
            digest, size = hashlib.sha256(), 0
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(64 * 1024), b''):
                    size += len(block)
                    digest.update(block)
        except OSError:
            return False
        return digest.hexdigest() == sha256 and (size_bytes is None or size == size_bytes)


class CorpusIndex:
    """Índice normalizado mínimo; los JSON originales permanecen íntegros."""
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'index.sqlite3'
        with self.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS calls(source TEXT, source_id TEXT, PRIMARY KEY(source,source_id));
            CREATE TABLE IF NOT EXISTS captures(id TEXT PRIMARY KEY, source TEXT, source_id TEXT, captured_at TEXT, raw_json TEXT, status TEXT);
            CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, source TEXT, reference TEXT, sha256 TEXT, size_bytes INTEGER, status TEXT, metadata_json TEXT, UNIQUE(source,reference,sha256));
            CREATE TABLE IF NOT EXISTS relations(source TEXT, source_id TEXT, document_id INTEGER, relation TEXT, capture_id TEXT, FOREIGN KEY(document_id) REFERENCES documents(id));
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, source TEXT, started_at TEXT, status TEXT, plan_json TEXT);
            ''')

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def record_capture(self, source, source_id, capture_id, captured_at, raw, status='details_retrieved'):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO calls VALUES (?,?)', (source, str(source_id)))
            db.execute('INSERT OR REPLACE INTO captures VALUES (?,?,?,?,?,?)',
                       (capture_id, source, str(source_id), captured_at, json.dumps(raw, ensure_ascii=False), status))

    def record_document(self, source, source_id, capture_id, reference, relation, metadata, stored=None, status='pending'):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO calls VALUES (?,?)', (source, str(source_id)))
            db.execute('INSERT OR IGNORE INTO documents(source,reference,sha256,size_bytes,status,metadata_json) VALUES (?,?,?,?,?,?)',
                       (source, str(reference), stored and stored['sha256'], stored and stored['size_bytes'], status,
                        json.dumps(metadata, ensure_ascii=False)))
            row = db.execute('SELECT id FROM documents WHERE source=? AND reference=? AND sha256 IS ?',
                             (source, str(reference), stored and stored['sha256'])).fetchone()
            db.execute('INSERT INTO relations VALUES (?,?,?,?,?)', (source, str(source_id), row['id'], relation, capture_id))

    def status(self):
        with self.connect() as db:
            return {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    for table in ('calls','captures','documents','relations','runs')}

    def inspect(self, source, source_id):
        with self.connect() as db:
            return {
                'captures': [dict(r) for r in db.execute('SELECT * FROM captures WHERE source=? AND source_id=? ORDER BY captured_at', (source, str(source_id)))],
                'documents': [dict(r) for r in db.execute('''SELECT d.*, r.relation, r.capture_id
                    FROM documents d JOIN relations r ON r.document_id=d.id
                    WHERE r.source=? AND r.source_id=? ORDER BY r.capture_id,d.id''', (source, str(source_id)))],
            }

    def pending_documents(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM documents WHERE status IN ('pending','failed') ORDER BY id")]

    def export(self, path):
        with self.connect() as db:
            payload = {'version': 1, 'calls': [dict(r) for r in db.execute('SELECT * FROM calls ORDER BY source,source_id')],
                       'captures': [dict(r) for r in db.execute('SELECT * FROM captures ORDER BY captured_at,id')],
                       'documents': [dict(r) for r in db.execute('SELECT * FROM documents ORDER BY id')],
                       'relations': [dict(r) for r in db.execute('SELECT * FROM relations ORDER BY source,source_id,document_id')],
                       'runs': [dict(r) for r in db.execute('SELECT * FROM runs ORDER BY started_at,id')]}
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return payload
