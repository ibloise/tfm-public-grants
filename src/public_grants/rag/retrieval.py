"""Contrato común y recuperación léxica SQLite FTS5."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Protocol

from ..call_context import CallContext
from .index import RAGIndex
from .chunking import CHUNKER_VERSION

_WORD = re.compile(r"[\w]+", re.UNICODE)
LEXICAL_VERSION = 'fts5-unicode61-v1'


@dataclass(frozen=True)
class RetrievalScope:
    """Filtros elegibles. Los valores de cada dimensión se combinan con OR."""
    sources: tuple[str, ...] = ()
    calls: tuple[tuple[str, str], ...] = ()
    capture_ids: tuple[str, ...] = ()
    document_ids: tuple[str, ...] = ()
    corpus_document_ids: tuple[int, ...] = ()
    representation_types: tuple[str, ...] = ()
    block_types: tuple[str, ...] = ()
    document_languages: tuple[str, ...] = ()
    variant_languages: tuple[str, ...] = ()

    def __post_init__(self):
        if any(not source or not identifier for source, identifier in self.calls):
            raise ValueError('Cada convocatoria requiere fuente e identificador no vacíos')
        if self.sources and self.calls and not set(self.sources).intersection(source for source, _ in self.calls):
            raise ValueError('Los filtros de fuente y convocatoria no tienen intersección')
        if any(not value for name in ('sources', 'capture_ids', 'document_ids',
                                      'representation_types', 'block_types',
                                      'document_languages', 'variant_languages')
               for value in getattr(self, name)):
            raise ValueError('Los filtros no pueden contener valores vacíos')


@dataclass(frozen=True)
class RetrievalQuery:
    text: str
    scope: RetrievalScope = field(default_factory=RetrievalScope)
    top_k: int = 10
    raw_match: bool = False
    max_occurrences_per_hit: int = 10
    include_all_provenance: bool = False
    call_context: CallContext | dict[str, Any] | None = None

    def __post_init__(self):
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError('La consulta no puede estar vacía')
        if self.top_k < 1:
            raise ValueError('top_k debe ser mayor que cero')
        if self.max_occurrences_per_hit < 1:
            raise ValueError('max_occurrences_per_hit debe ser mayor que cero')
        object.__setattr__(self, 'call_context', CallContext.from_mapping(self.call_context))


@dataclass(frozen=True)
class RetrievalHit:
    chunk_id: str
    document_id: str
    text: str
    context_text: str
    block_type: str
    rank: int
    score: float
    score_order: str
    retriever: str
    locator: dict[str, Any]
    document_page_start: int | None
    document_page_end: int | None
    representation_type: str
    representation_sha256: str
    document_language: str | None
    occurrence_count: int
    occurrences_truncated: bool
    occurrences: tuple[dict[str, Any], ...] = ()
    retrieval_details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RetrievalResult:
    original_query: str
    executed_query: str
    scope: RetrievalScope
    retriever: str
    configuration: dict[str, Any]
    hits: tuple[RetrievalHit, ...]
    elapsed_ms: float
    warnings: tuple[str, ...] = ()


class Retriever(Protocol):
    def retrieve(self, query: RetrievalQuery) -> RetrievalResult: ...


@dataclass(frozen=True)
class LexicalConfig:
    text_weight: float = 1.0
    context_weight: float = 0.5
    tokenizer: str = 'unicode61 remove_diacritics 2'
    version: str = LEXICAL_VERSION

    def __post_init__(self):
        if self.text_weight < 0 or self.context_weight < 0:
            raise ValueError('Los pesos BM25 no pueden ser negativos')
        if not self.text_weight and not self.context_weight:
            raise ValueError('Al menos un peso BM25 debe ser positivo')
        if self.tokenizer != 'unicode61 remove_diacritics 2':
            raise ValueError('Tokenizador no soportado por esta versión')

    @property
    def fingerprint(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()

    @property
    def index_fingerprint(self):
        return hashlib.sha256(json.dumps({'version': self.version,
            'tokenizer': self.tokenizer}, sort_keys=True).encode()).hexdigest()


class LexicalIndex:
    """Mantiene una fila FTS por chunk y sincroniza en transacción SQLite."""
    def __init__(self, directory, *, index_path=None, config=None, initialize=True, read_only=False):
        if initialize and read_only:
            raise ValueError('Un índice léxico de solo lectura no puede inicializarse ni modificarse.')
        self.index = RAGIndex(directory, path=index_path, read_only=read_only)
        self.config = config or LexicalConfig()
        if initialize:
            self._initialize()

    @staticmethod
    def _fts_available(db):
        try:
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.__rag_fts_probe USING fts5(value)")
            db.execute('DROP TABLE temp.__rag_fts_probe')
            return True
        except sqlite3.OperationalError:
            return False

    def _initialize(self):
        with self.index.connect() as db:
            if not self._fts_available(db):
                raise RuntimeError('SQLite no dispone de FTS5; no se puede usar RAG léxico')
            db.execute('''CREATE VIRTUAL TABLE IF NOT EXISTS lexical_fts USING fts5(
                text, context, chunk_id UNINDEXED,
                tokenize='unicode61 remove_diacritics 2')''')
            db.execute('''CREATE TABLE IF NOT EXISTS lexical_entries(
                chunk_id TEXT PRIMARY KEY, fts_rowid INTEGER NOT NULL UNIQUE,
                content_fingerprint TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS lexical_meta(
                key TEXT PRIMARY KEY, value TEXT NOT NULL)''')
            db.execute("INSERT OR IGNORE INTO lexical_meta(key,value) VALUES ('index_generation','0')")
            for operation in ('INSERT', 'UPDATE', 'DELETE'):
                db.execute(f'''CREATE TRIGGER IF NOT EXISTS lexical_entries_{operation.lower()}_generation
                    AFTER {operation} ON lexical_entries BEGIN
                    UPDATE lexical_meta SET value=CAST(value AS INTEGER)+1
                    WHERE key='index_generation'; END''')
            db.execute('''CREATE INDEX IF NOT EXISTS idx_chunk_occurrences_chunk_scope
                ON chunk_occurrences(chunk_id,source,source_id,capture_id)''')
            db.execute("INSERT OR IGNORE INTO rag_meta(key,value) VALUES ('lexical_source_generation','0')")
            for operation in ('INSERT', 'UPDATE', 'DELETE'):
                db.execute(f'''CREATE TRIGGER IF NOT EXISTS lexical_chunks_{operation.lower()}
                    AFTER {operation} ON chunks BEGIN
                    UPDATE rag_meta SET value=CAST(value AS INTEGER)+1
                    WHERE key='lexical_source_generation'; END''')

    def _generation(self, db):
        row = db.execute("SELECT value FROM rag_meta WHERE key='lexical_source_generation'").fetchone()
        return int(row['value']) if row else 0

    def status(self):
        with self.index.connect() as db:
            pipeline = self.index.pipeline_status(db=db)
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lexical_fts'").fetchone()
            if not exists:
                chunks = db.execute('SELECT COUNT(*) FROM chunks').fetchone()[0]
                catalog = db.execute("SELECT value FROM rag_meta WHERE key='build_config_version'").fetchone()
                chunker = db.execute("SELECT value FROM rag_meta WHERE key='chunker_code_version'").fetchone()
                return {'fts5_available': self._fts_available(db), 'index_exists': False,
                    'chunks': chunks, 'indexed_chunks': 0, 'fts_entries': 0,
                    'pending_chunks': chunks, 'stale_entries': 0, 'mismatched_entries': 0,
                    'source_generation': self._generation(db), 'indexed_generation': None,
                    'configuration': asdict(self.config),
                    'configuration_fingerprint': self.config.fingerprint,
                    'catalog_version': catalog['value'] if catalog else None,
                    'catalog_current': bool(catalog and catalog['value'] == 'rag-catalog-v2'),
                    'chunker_code_version': chunker['value'] if chunker else None,
                    'chunker_current': bool(chunker and chunker['value'] == CHUNKER_VERSION),
                    'pipeline': pipeline, 'synchronized': False, 'empty_valid_index': False}
            chunks = db.execute('SELECT COUNT(*) FROM chunks').fetchone()[0]
            entries = db.execute('SELECT COUNT(*) FROM lexical_entries').fetchone()[0]
            fts = db.execute('SELECT COUNT(*) FROM lexical_fts').fetchone()[0]
            pending = db.execute('''SELECT COUNT(*) FROM chunks c LEFT JOIN lexical_entries e
                ON e.chunk_id=c.chunk_id WHERE e.chunk_id IS NULL''').fetchone()[0]
            stale = db.execute('''SELECT COUNT(*) FROM lexical_entries e LEFT JOIN chunks c
                ON c.chunk_id=e.chunk_id WHERE c.chunk_id IS NULL''').fetchone()[0]
            mismatched = db.execute('''SELECT COUNT(*) FROM lexical_entries e
                JOIN chunks c ON c.chunk_id=e.chunk_id
                LEFT JOIN lexical_fts f ON f.rowid=e.fts_rowid
                WHERE f.rowid IS NULL OR f.chunk_id<>c.chunk_id OR f.text<>c.text OR f.context<>c.context_text''').fetchone()[0]
            meta = {r['key']: r['value'] for r in db.execute('SELECT key,value FROM lexical_meta')}
            generation = self._generation(db)
            catalog = db.execute("SELECT value FROM rag_meta WHERE key='build_config_version'").fetchone()
            catalog_current = bool(catalog and catalog['value'] == 'rag-catalog-v2')
            chunker = db.execute("SELECT value FROM rag_meta WHERE key='chunker_code_version'").fetchone()
            chunker_current = bool(chunker and chunker['value'] == CHUNKER_VERSION)
            synchronized = (meta.get('config_fingerprint') == self.config.index_fingerprint
                            and meta.get('source_generation') == str(generation)
                            and chunks == entries == fts and not pending and not stale
                            and not mismatched and catalog_current and chunker_current
                            and pipeline['occurrences_current'])
            return {'fts5_available': True, 'index_exists': True,
                    'chunks': chunks, 'indexed_chunks': entries,
                    'fts_entries': fts, 'pending_chunks': pending,
                    'stale_entries': stale, 'mismatched_entries': mismatched,
                    'source_generation': generation,
                    'indexed_generation': meta.get('source_generation'),
                    'configuration': asdict(self.config),
                    'configuration_fingerprint': self.config.fingerprint,
                    'catalog_version': catalog['value'] if catalog else None,
                    'catalog_current': catalog_current,
                    'chunker_code_version': chunker['value'] if chunker else None,
                    'chunker_current': chunker_current,
                    'pipeline': pipeline,
                    'synchronized': synchronized,
                    'empty_valid_index': synchronized and chunks == 0}

    def quick_status(self):
        """Comprueba generaciones y prerequisitos sin contar ni comparar todos los vectores/entradas."""
        with self.index.connect() as db:
            tables = {r['name'] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('lexical_fts','lexical_meta')")}
            if len(tables) != 2:
                return {'synchronized': False, 'index_exists': False, 'reason': 'index_missing'}
            meta = {r['key']: r['value'] for r in db.execute('SELECT key,value FROM lexical_meta')}
            generation = self._generation(db)
            pipeline = self.index.pipeline_status(db=db)
            catalog = db.execute("SELECT value FROM rag_meta WHERE key='build_config_version'").fetchone()
            chunker = db.execute("SELECT value FROM rag_meta WHERE key='chunker_code_version'").fetchone()
            current = (meta.get('config_fingerprint') == self.config.index_fingerprint
                       and meta.get('source_generation') == str(generation)
                       and catalog is not None and catalog['value'] == 'rag-catalog-v2'
                       and chunker is not None and chunker['value'] == CHUNKER_VERSION
                       and pipeline['occurrences_current'])
            return {'synchronized': current, 'index_exists': True,
                    'source_generation': generation,
                    'indexed_generation': meta.get('source_generation'),
                    'pipeline': pipeline,
                    'configuration_fingerprint': meta.get('config_fingerprint')}

    def sync(self, *, rebuild=False):
        with self.index.connect() as db:
            if not self._fts_available(db):
                raise RuntimeError('SQLite no dispone de FTS5')
            catalog = db.execute("SELECT value FROM rag_meta WHERE key='build_config_version'").fetchone()
            if not catalog or catalog['value'] != 'rag-catalog-v2':
                raise RuntimeError('Catálogo RAG obsoleto; ejecute `public-grants rag build` y después `public-grants rag chunk`')
            chunker = db.execute("SELECT value FROM rag_meta WHERE key='chunker_code_version'").fetchone()
            if not chunker or chunker['value'] != CHUNKER_VERSION:
                raise RuntimeError('Chunks obsoletos para la versión actual; ejecute `public-grants rag chunk`')
            pipeline = self.index.pipeline_status(db=db)
            if not pipeline['occurrences_current']:
                raise RuntimeError('Catálogo o relaciones sin materializar en chunks; ejecute `public-grants rag chunk`')
            source = {r['chunk_id']: (r['text'], r['context_text'])
                      for r in db.execute('SELECT chunk_id,text,context_text FROM chunks')}
            existing = {r['chunk_id']: (r['fts_rowid'], r['content_fingerprint'])
                        for r in db.execute('SELECT chunk_id,fts_rowid,content_fingerprint FROM lexical_entries')}
            if rebuild:
                db.execute('DELETE FROM lexical_fts')
                db.execute('DELETE FROM lexical_entries')
                existing = {}
            changed = 0
            for chunk_id in sorted(existing.keys() - source.keys()):
                rowid = existing[chunk_id][0]
                db.execute('DELETE FROM lexical_fts WHERE rowid=?', (rowid,))
                db.execute('DELETE FROM lexical_entries WHERE chunk_id=?', (chunk_id,))
                changed += 1
            next_rowid = db.execute('SELECT COALESCE(MAX(fts_rowid),0)+1 FROM lexical_entries').fetchone()[0]
            for chunk_id in sorted(source):
                text, context = source[chunk_id]
                fingerprint = hashlib.sha256((text + '\0' + context).encode('utf-8')).hexdigest()
                prior = existing.get(chunk_id)
                if prior and prior[1] == fingerprint:
                    continue
                rowid = prior[0] if prior else next_rowid
                if not prior:
                    next_rowid += 1
                else:
                    db.execute('DELETE FROM lexical_fts WHERE rowid=?', (rowid,))
                db.execute('INSERT INTO lexical_fts(rowid,text,context,chunk_id) VALUES (?,?,?,?)',
                           (rowid, text, context, chunk_id))
                db.execute('''INSERT INTO lexical_entries(chunk_id,fts_rowid,content_fingerprint)
                    VALUES (?,?,?) ON CONFLICT(chunk_id) DO UPDATE SET
                    fts_rowid=excluded.fts_rowid,content_fingerprint=excluded.content_fingerprint''',
                           (chunk_id, rowid, fingerprint))
                changed += 1
            db.execute("INSERT OR REPLACE INTO lexical_meta(key,value) VALUES ('config_fingerprint',?)",
                       (self.config.index_fingerprint,))
            db.execute("INSERT OR REPLACE INTO lexical_meta(key,value) VALUES ('source_generation',?)",
                       (str(self._generation(db)),))
            db.execute("INSERT OR REPLACE INTO lexical_meta(key,value) VALUES ('version',?)",
                       (self.config.version,))
        return {**self.status(), 'changed_entries': changed, 'rebuilt': bool(rebuild)}


def build_match_query(text: str, *, raw_match=False) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValueError('La consulta no puede estar vacía')
    if raw_match:
        return text.strip()
    terms = _WORD.findall(text)
    if not terms:
        raise ValueError('La consulta no contiene términos indexables')
    # Quoted individual terms prevent FTS operators and punctuation from being
    # interpreted as syntax. Hyphenated identifiers become their word parts.
    return ' OR '.join('"' + term.replace('"', '""') + '"' for term in dict.fromkeys(terms))


class RetrievalServices:
    """Semántica de ámbito/procedencia compartida por los recuperadores."""

    @staticmethod
    def filter_sql(scope, alias='o', doc_alias='d', chunk_alias='c'):
        clauses, params = [], []
        def in_filter(column, values):
            if values:
                clauses.append(f"{column} IN ({','.join('?' for _ in values)})")
                params.extend(values)
        in_filter(f'{alias}.source', scope.sources)
        if scope.calls:
            clauses.append('(' + ' OR '.join(f'({alias}.source=? AND {alias}.source_id=?)'
                                              for _ in scope.calls) + ')')
            for call in scope.calls:
                params.extend(call)
        in_filter(f'{alias}.capture_id', scope.capture_ids)
        in_filter(f'{alias}.corpus_document_id', scope.corpus_document_ids)
        if scope.variant_languages:
            clauses.append(f"json_extract({alias}.provenance_json,'$.variant_language') IN (" +
                           ','.join('?' for _ in scope.variant_languages) + ')')
            params.extend(scope.variant_languages)
        in_filter(f'{doc_alias}.language', scope.document_languages)
        in_filter(f'{doc_alias}.document_id', scope.document_ids)
        in_filter(f'{chunk_alias}.representation_type', scope.representation_types)
        in_filter(f'{chunk_alias}.block_type', scope.block_types)
        return clauses, params

    @staticmethod
    def validate_capture_scope(index, root, scope):
        if not scope.capture_ids:
            return
        with index.connect() as db:
            marks = ','.join('?' for _ in scope.capture_ids)
            materialized = {r['capture_id'] for r in db.execute(
                f'SELECT DISTINCT capture_id FROM document_relations WHERE capture_id IN ({marks})',
                scope.capture_ids)}
        missing = set(scope.capture_ids) - materialized
        if not missing:
            return
        corpus_path = Path(root) / 'index.sqlite3'
        known = set()
        if corpus_path.exists():
            corpus = sqlite3.connect(f'{corpus_path.as_uri()}?mode=ro', uri=True)
            try:
                if corpus.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='captures'").fetchone():
                    marks = ','.join('?' for _ in missing)
                    known = {r[0] for r in corpus.execute(
                        f'SELECT id FROM captures WHERE id IN ({marks})', tuple(sorted(missing)))}
            finally:
                corpus.close()
        if known:
            raise ValueError('La captura existe en el índice de adquisición pero no en el catálogo RAG; ejecute rag build con esa captura explícita')
        raise ValueError('La captura solicitada no está materializada en el catálogo RAG')

    @staticmethod
    def occurrences(db, rows, scope, query):
        return LexicalRetriever._occurrences(None, db, rows, scope, query)

    @staticmethod
    def build_hits(rows, occurrence_map, *, score_order, retriever, score_key='score'):
        hits = []
        for rank, row in enumerate(rows, 1):
            count, items = occurrence_map.get(row['chunk_id'], (0, []))
            hits.append(RetrievalHit(
                row['chunk_id'], row['indexed_document_id'], row['text'], row['context_text'],
                row['block_type'], rank, float(row[score_key]), score_order, retriever,
                json.loads(row['locator_json']) if isinstance(row['locator_json'], str) else row['locator_json'],
                row['page_start'], row['page_end'], row['representation_type'],
                row['representation_sha256'], row.get('document_language'), count,
                count > len(items), tuple(items)))
        return tuple(hits)


class LexicalRetriever:
    def __init__(self, directory, *, index_path=None, config=None, read_only=False):
        self.root = Path(directory).resolve()
        self.lexical = LexicalIndex(directory, index_path=index_path, config=config,
                                    initialize=not read_only, read_only=read_only)
        self.index = self.lexical.index

    @staticmethod
    def _filter_sql(scope, alias='o', doc_alias='d', chunk_alias='c'):
        return RetrievalServices.filter_sql(scope, alias, doc_alias, chunk_alias)

    def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        start = time.perf_counter()
        status = self.lexical.quick_status()
        if not status['synchronized']:
            raise RuntimeError('Índice o etapas RAG obsoletos/incompletos; ejecute `public-grants rag build`, `public-grants rag chunk` y `public-grants rag index-lexical` según el diagnóstico `rag status`')
        match = build_match_query(query.text, raw_match=query.raw_match)
        scope = query.scope
        RetrievalServices.validate_capture_scope(self.index, self.root, scope)
        clauses, params = RetrievalServices.filter_sql(scope)
        sql = f'''SELECT c.*,d.representation_type AS catalog_representation_type,
                  d.representation_sha256 AS catalog_representation_sha256,
                  d.language AS document_language,
                  bm25(lexical_fts,?,?) AS score
            FROM lexical_fts JOIN lexical_entries e ON e.fts_rowid=lexical_fts.rowid
            JOIN chunks c ON c.chunk_id=e.chunk_id
            JOIN indexed_documents d ON d.document_id=c.indexed_document_id
            WHERE lexical_fts MATCH ?
              AND EXISTS (SELECT 1 FROM chunk_occurrences o WHERE o.chunk_id=c.chunk_id{(' AND ' + ' AND '.join(clauses)) if clauses else ''})
            ORDER BY score ASC,c.chunk_id ASC LIMIT ?'''
        # All relational filters stay on one correlated occurrence.
        bind = [self.lexical.config.text_weight, self.lexical.config.context_weight, match]
        bind.extend(params)
        bind.append(query.top_k)
        try:
            with self.index.connect() as db:
                eligible_count = db.execute(f'''SELECT COUNT(DISTINCT c.chunk_id)
                    FROM chunks c JOIN indexed_documents d ON d.document_id=c.indexed_document_id
                    WHERE EXISTS (SELECT 1 FROM chunk_occurrences o WHERE o.chunk_id=c.chunk_id
                    {(' AND ' + ' AND '.join(clauses)) if clauses else ''})''', params).fetchone()[0]
                rows = [dict(row) for row in db.execute(sql, bind)]
                occurrences = RetrievalServices.occurrences(db, rows, scope, query)
        except sqlite3.OperationalError as exc:
            if query.raw_match:
                raise ValueError(f'Sintaxis FTS5 no válida: {exc}') from exc
            raise
        hits = RetrievalServices.build_hits(rows, occurrences, score_order='lower_is_better',
                                            retriever='sqlite-fts5-bm25')
        result = RetrievalResult(query.text, match, scope, 'sqlite-fts5-bm25',
            {'version': self.lexical.config.version, 'fingerprint': self.lexical.config.fingerprint,
             'tokenizer': self.lexical.config.tokenizer,
             'catalog_generation': status['pipeline']['catalog_generation'],
             'chunk_generation': status['pipeline']['chunk_generation'],
             'bm25_weights': {'text': self.lexical.config.text_weight,
                              'context': self.lexical.config.context_weight},
             'eligible_candidates': eligible_count,
             'statistics_scope': 'índice FTS completo; los filtros limitan candidatos, no estadísticas BM25'},
            hits, (time.perf_counter()-start)*1000)
        if query.call_context:
            from .applicability import prioritize_call_scope
            result = prioritize_call_scope(result, self.index, query)
        return result

    def _occurrences(self, db, rows, scope, query):
        if not rows:
            return {}
        ids = [row['chunk_id'] for row in rows]
        in_chunks = ','.join('?' for _ in ids)
        clauses, params = RetrievalServices.filter_sql(scope)
        where = (' AND ' + ' AND '.join(clauses)) if clauses else ''
        limit_per_hit = 10**9 if query.include_all_provenance else query.max_occurrences_per_hit
        sql = f'''WITH eligible AS (
            SELECT o.chunk_id,o.occurrence_id,o.source,o.source_id,o.capture_id,
                o.corpus_document_id,o.document_occurrence_key,o.relation,
                COALESCE(json_extract(o.provenance_json,'$.variant_reference'),json_extract(r.provenance_json,'$.variant_reference')) AS variant_reference,
                COALESCE(json_extract(o.provenance_json,'$.variant_language'),json_extract(r.provenance_json,'$.variant_language')) AS variant_language,
                COALESCE(json_extract(o.provenance_json,'$.result_page'),json_extract(r.provenance_json,'$.result_page')) AS result_page,
                COALESCE(json_extract(o.provenance_json,'$.result_position'),json_extract(r.provenance_json,'$.result_position')) AS result_position,
                COALESCE(json_extract(o.provenance_json,'$.url'),json_extract(r.provenance_json,'$.url')) AS url,
                COALESCE(json_extract(o.provenance_json,'$.source_path'),json_extract(r.provenance_json,'$.source_path')) AS source_path,
                o.provenance_json,
                r.provenance_json AS relation_provenance_json,
                COUNT(*) OVER (PARTITION BY o.chunk_id) AS total,
                ROW_NUMBER() OVER (PARTITION BY o.chunk_id
                    ORDER BY o.source,o.source_id,o.capture_id,o.occurrence_id) AS ordinal
            FROM chunk_occurrences o JOIN chunks c ON c.chunk_id=o.chunk_id
            JOIN indexed_documents d ON d.document_id=c.indexed_document_id
            LEFT JOIN document_relations r
              ON r.relation_id=json_extract(o.provenance_json,'$._relation_id')
            WHERE o.chunk_id IN ({in_chunks}){where})
            SELECT * FROM eligible WHERE ordinal<=? ORDER BY chunk_id,ordinal'''
        output = {chunk_id: (0, []) for chunk_id in ids}
        for row in db.execute(sql, [*ids, *params, limit_per_hit]):
            item = dict(row)
            total = item.pop('total'); item.pop('ordinal')
            occurrence_provenance = json.loads(item.pop('provenance_json') or '{}')
            relation_provenance = json.loads(item.pop('relation_provenance_json') or '{}')
            occurrence_provenance.pop('_relation_id', None)
            item['provenance'] = {**relation_provenance, **occurrence_provenance}
            output[row['chunk_id']] = (total, output[row['chunk_id']][1] + [item])
        return output
