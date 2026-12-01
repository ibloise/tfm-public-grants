"""Adaptadores de lectura del corpus para construir un catálogo RAG local."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from .index import RAGIndex
from .models import DocumentRelation, IndexedDocument, RepresentationArtifact

BUILD_CONFIG_VERSION = 'rag-catalog-v2'
CATALOG_REPRESENTATION_VERSION = '1'


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe(value):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(value)).strip('._') or 'identificador'


def _language(value):
    if isinstance(value, str):
        return value or None
    if isinstance(value, list):
        candidates = [item for item in value if isinstance(item, str) and item]
        return candidates[0] if candidates and len(set(candidates)) == 1 else None
    return None


def _json_value(value):
    if value is None:
        return None
    try:
        return json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        return None


class CorpusReader:
    """Lee el índice original en modo SQLite solo lectura."""
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.path = self.root / 'index.sqlite3'
        if not self.path.is_file():
            raise FileNotFoundError(f'No existe el índice del corpus: {self.path}')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(f'{self.path.as_uri()}?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
        finally:
            db.close()


class CorpusCatalogBuilder:
    def __init__(self, directory, *, index_path=None):
        self.root = Path(directory).resolve()
        self.reader = CorpusReader(self.root)
        if index_path is not None and Path(index_path).resolve() == self.reader.path.resolve():
            raise ValueError('El índice RAG no puede sobrescribir corpus/index.sqlite3')
        self.rag_index = RAGIndex(self.root, path=index_path)
        self.limitations: dict[str, dict[str, Any]] = {}
        self.documents: dict[str, IndexedDocument] = {}
        self.relations: dict[str, DocumentRelation] = {}

    def build(self, *, source=None, identifiers=None, capture_id=None, rebuild=False):
        self.limitations.clear()
        self.documents.clear()
        self.relations.clear()
        selected, excluded = self._select_captures(source, identifiers, capture_id)
        with self.reader.connect() as db:
            has_occurrences = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_occurrences'").fetchone() is not None
            for capture in selected:
                self._read_capture(db, capture, has_occurrences)
        limitations = list(self.limitations.values())
        if rebuild:
            status = self.rag_index.rebuild(
                list(self.documents.values()), list(self.relations.values()), limitations,
                config_version=BUILD_CONFIG_VERSION)
        else:
            scope_sources = {source} if source and not identifiers and not capture_id else None
            scope_calls = None
            if source is not None and (identifiers or capture_id):
                scope_calls = {(source, str(capture['source_id'])) for capture in selected}
            elif identifiers or capture_id:
                scope_calls = {(str(capture['source']), str(capture['source_id']))
                               for capture in selected}
            status = self.rag_index.sync(
                list(self.documents.values()), list(self.relations.values()), limitations,
                config_version=BUILD_CONFIG_VERSION, scope_sources=scope_sources,
                scope_calls=scope_calls)
        related_topics = defaultdict(set)
        for relation in self.relations.values():
            related_topics[relation.indexed_document_id].add(
                (relation.source, relation.source_id, relation.capture_id))
        reused = sum(1 for related in related_topics.values() if len(related) > 1)
        index_path = (self.rag_index.path.relative_to(self.root).as_posix()
                      if self.rag_index.path.is_relative_to(self.root) else str(self.rag_index.path))
        return {
            'status': 'completed', 'mode': 'rebuild' if rebuild else 'sync',
            'build_config_version': BUILD_CONFIG_VERSION,
            'selected_captures': [{'source': c['source'], 'source_id': c['source_id'],
                                   'capture_id': c['id'], 'status': c['status']} for c in selected],
            'excluded_historical_captures': excluded,
            'documents': status['indexed_documents'], 'relations': status['document_relations'],
            'reused_document_count': reused,
            'limitations': status['catalog_limitations'], 'details': limitations,
            'rag_index': index_path,
        }

    def _select_captures(self, source, identifiers, capture_id):
        allowed_sources = {source} if source else {'bdns', 'sedia'}
        if not allowed_sources <= {'bdns', 'sedia'}:
            raise ValueError('RAG admite únicamente BDNS y SEDIA')
        ids = set(map(str, identifiers or []))
        with self.reader.connect() as db:
            rows = [dict(row) for row in db.execute(
                'SELECT id,source,source_id,captured_at,status,manifest_json FROM captures '
                'ORDER BY source,source_id,captured_at,id')]
        rows = [row for row in rows if row['source'] in allowed_sources
                and (not ids or row['source_id'] in ids)
                and (capture_id is None or row['id'] == capture_id)]
        if (ids or capture_id is not None) and not rows:
            raise ValueError('La selección RAG no coincide con capturas del corpus')
        if capture_id is not None:
            if not rows:
                raise ValueError(f'No existe la captura seleccionada: {capture_id}')
            for row in rows:
                if not self._capture_complete(row):
                    self._limitation('explicit_incomplete_capture', row,
                                     'Se incluyó una captura incompleta porque se seleccionó explícitamente.')
            return rows, 0
        groups = defaultdict(list)
        for row in rows:
            groups[(row['source'], row['source_id'])].append(row)
        selected, excluded = [], 0
        for candidates in groups.values():
            complete = [row for row in candidates if self._capture_complete(row)]
            chosen = complete[-1] if complete else candidates[-1]
            selected.append(chosen)
            excluded += len(candidates) - 1
            if not complete:
                self._limitation('no_complete_capture', chosen,
                                 'No hay captura completa; se seleccionó solo la captura más reciente disponible.')
        selected.sort(key=lambda row: (row['source'], row['source_id'], row['captured_at'], row['id']))
        if not selected and rows:
            raise ValueError('No se pudo seleccionar una captura del corpus')
        return selected, excluded

    def _capture_complete(self, capture):
        if capture['status'] in {'completed', 'completed_technically'}:
            return True
        if capture['source'] != 'sedia':
            return False
        try:
            artifact = json.loads((self._call_folder(capture) / 'normalized.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return False
        return (artifact.get('artifact_type') == 'derived_sedia_consolidated_capture'
                and artifact.get('pagination', {}).get('completion') == 'complete')

    def _call_folder(self, capture):
        return (self.root / 'derived' / 'calls' / capture['source'] /
                _safe(capture['source_id']) / capture['id'])

    def _limitation(self, code, capture, detail, path=None):
        item = {'code': code, 'source': capture.get('source') if capture else None,
                'source_id': capture.get('source_id') if capture else None,
                'capture_id': capture.get('id') if capture else None,
                'path': path, 'detail': detail}
        item['limitation_id'] = _sha256(_canonical(item).encode())
        self.limitations[item['limitation_id']] = item

    def _read_capture(self, db, capture, has_occurrences):
        folder = self._call_folder(capture)
        manifest_path = folder / 'manifest.json'
        relative_manifest = manifest_path.relative_to(self.root).as_posix()
        try:
            processing = json.loads(manifest_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            self._limitation('processing_manifest_missing', capture,
                             f'No se puede leer el manifiesto de procesamiento: {exc}', relative_manifest)
            return
        entries = processing.get('documents')
        if not isinstance(entries, list):
            self._limitation('processing_manifest_invalid', capture,
                             'El manifiesto no contiene una lista documents.', relative_manifest)
            return
        json_entry = next((item for item in entries if isinstance(item, dict)
                           and item.get('document_id') is None
                           and item.get('relation') == 'api_json_original'), None)
        if json_entry:
            representation = self._choose_representation(json_entry, capture, 'call_json')
            if representation:
                rag_doc = self._add_document(representation)
                self._add_relation(rag_doc, capture, None, None, 'api_json_original', None,
                                   {'processing_manifest': relative_manifest,
                                    'representation_path': representation['path']})
        else:
            self._limitation('normalized_call_representation_missing', capture,
                             'El manifiesto no declara una representación normalizada de la captura.',
                             relative_manifest)

        document_entries = {}
        for item in entries:
            if not isinstance(item, dict) or item.get('document_id') is None:
                continue
            try:
                document_entries[int(item['document_id'])] = item
            except (ValueError, TypeError):
                self._limitation('invalid_corpus_document_id', capture,
                                 f"Identificador documental inválido: {item.get('document_id')!r}", relative_manifest)
        corpus_documents = {}
        for corpus_id, entry in document_entries.items():
            representation = self._choose_representation(entry, capture, 'document')
            if not representation:
                continue
            rag_doc = self._add_document(representation)
            corpus_documents[corpus_id] = rag_doc

        occurrence_rows = []
        if capture['source'] == 'sedia' and has_occurrences:
            occurrence_rows = db.execute('''SELECT occurrence_key,source,source_id,capture_id,
                    reference,identifier_json,call_identifier_json,language_json,url,relation,
                    source_path,document_id,page,result_position
                FROM document_occurrences WHERE capture_id=?
                ORDER BY page,result_position,occurrence_key''', (capture['id'],)).fetchall()
        if capture['source'] == 'sedia' and occurrence_rows:
            occurrence_relation_keys = {(row['document_id'], row['relation']) for row in occurrence_rows}
            for row in occurrence_rows:
                rag_doc = corpus_documents.get(row['document_id'])
                if not rag_doc:
                    self._limitation('document_representation_missing', capture,
                                     f'No existe representación procesada utilizable para document_id={row["document_id"]}.')
                    continue
                variant_language = _language(_json_value(row['language_json']))
                provenance = {
                    'url': row['url'], 'source_path': row['source_path'],
                    'variant_reference': row['reference'],
                    'variant_language': variant_language,
                    'identifier': _json_value(row['identifier_json']),
                    'callIdentifier': _json_value(row['call_identifier_json']),
                    'result_page': row['page'], 'result_position': row['result_position'],
                }
                self._add_relation(rag_doc, capture, row['document_id'], row['occurrence_key'],
                                   row['relation'], None, provenance)
            fallback_rows = db.execute('''SELECT r.document_id,r.relation,d.reference,
                        o.status,o.metadata_json AS observation_metadata,d.metadata_json
                    FROM relations r JOIN documents d ON d.id=r.document_id
                    LEFT JOIN document_observations o ON o.document_id=r.document_id AND o.capture_id=r.capture_id
                    WHERE r.capture_id=? ORDER BY r.document_id,r.relation''',
                    (capture['id'],)).fetchall()
            missing_occurrence_count = 0
            for row in fallback_rows:
                key = (row['document_id'], row['relation'])
                if row['document_id'] not in corpus_documents or key in occurrence_relation_keys:
                    continue
                rag_doc = corpus_documents[row['document_id']]
                metadata = _json_value(row['metadata_json']) or {}
                self._add_relation(rag_doc, capture, row['document_id'], None, row['relation'],
                                   None,
                                   {'corpus_reference': row['reference'],
                                    'document_language': None,
                                    'source_metadata_language_unverified': metadata.get('language'),
                                    'observation': _json_value(row['observation_metadata']) or {},
                                    'occurrence_provenance_missing': True})
                missing_occurrence_count += 1
            if missing_occurrence_count:
                self._limitation('sedia_occurrence_provenance_partial', capture,
                                 f'{missing_occurrence_count} relaciones documentales no tienen aparición detallada.')
            return
        if capture['source'] == 'sedia':
            self._limitation('sedia_occurrences_unavailable', capture,
                             'No hay apariciones SEDIA registradas; se usan las relaciones documentales agregadas.')
        rows = db.execute('''SELECT r.document_id,r.relation,r.source_id,d.reference,
                o.status,o.sha256,o.metadata_json AS observation_metadata,d.metadata_json
            FROM relations r JOIN documents d ON d.id=r.document_id
            LEFT JOIN document_observations o ON o.document_id=r.document_id AND o.capture_id=r.capture_id
            WHERE r.capture_id=? ORDER BY r.document_id,r.relation''', (capture['id'],)).fetchall()
        for row in rows:
            rag_doc = corpus_documents.get(row['document_id'])
            if not rag_doc:
                if row['status'] in {'downloaded', 'reused'}:
                    self._limitation('document_representation_missing', capture,
                                     f'No existe Docling utilizable para document_id={row["document_id"]}.')
                continue
            metadata = _json_value(row['metadata_json']) or {}
            self._add_relation(rag_doc, capture, row['document_id'], None, row['relation'],
                               _language(metadata.get('language')),
                               {'corpus_reference': row['reference'],
                                'observation': _json_value(row['observation_metadata']) or {}})

    def _choose_representation(self, entry, capture, context):
        representations = entry.get('representations') or []
        by_kind = {item.get('kind'): item for item in representations if isinstance(item, dict)}
        expected = ('normalized_sedia_consolidated_capture' if capture['source'] == 'sedia'
                    else 'normalized_json') if context == 'call_json' else 'docling_json'
        primary = by_kind.get(expected)
        alternative = by_kind.get('markdown') if context == 'document' else None
        if context == 'document' and primary is None and alternative is not None:
            primary, alternative = alternative, None
            self._limitation('docling_json_missing', capture,
                             'Se usa Markdown como representación principal porque falta el JSON Docling.')
        if primary is None:
            self._limitation('representation_missing', capture,
                             f'Falta la representación primaria {expected}.')
            return None
        resolved = self._resolve_representation(primary, capture)
        if not resolved:
            return None
        path, actual_hash = resolved
        alternative_artifacts = []
        if alternative is not None:
            resolved_alternative = self._resolve_representation(alternative, capture)
            if resolved_alternative:
                alt_path, alt_hash = resolved_alternative
                alternative_artifacts.append(RepresentationArtifact(
                    alternative['kind'], alt_path, alternative.get('sha256') or alt_hash))
        kind = primary.get('kind', expected)
        source_hash = self._capture_source_hash(capture, entry) if context == 'call_json' else entry.get('sha256')
        if context == 'document' and (not isinstance(source_hash, str) or not source_hash):
            self._limitation('source_content_hash_missing', capture,
                             f'Falta SHA-256 de origen para document_id={entry.get("document_id")}.')
            return None
        source_content_id = (f'sha256:{source_hash}' if source_hash else
                             f'capture:{capture["source"]}:{capture["source_id"]}:{capture["id"]}')
        conversion = entry.get('conversion') or {}
        fingerprint_data = {
            'catalog_representation_version': CATALOG_REPRESENTATION_VERSION,
            'representation_type': kind,
            'docling_version': conversion.get('docling_version'),
            'configuration': conversion.get('configuration'),
            'status': conversion.get('status'), 'partial': conversion.get('partial'),
        }
        if context == 'call_json':
            fingerprint_data['normalizer'] = 'public_grants.processing.normalize_json'
        fingerprint = _sha256(_canonical(fingerprint_data).encode())
        return {
            'source_content_id': source_content_id, 'source_content_sha256': source_hash,
            'representation_type': kind, 'path': path,
            'representation_hash': entry_hash(primary, actual_hash),
            'fingerprint': fingerprint, 'alternate': tuple(alternative_artifacts),
            'language': None,
            'metadata': {'processing': fingerprint_data,
                         'processing_status': entry.get('processing_status')},
        }

    def _resolve_representation(self, representation, capture):
        raw_path = representation.get('path')
        if not isinstance(raw_path, str) or not raw_path:
            self._limitation('representation_path_missing', capture,
                             'El manifiesto no contiene ruta para una representación.')
            return None
        path = Path(raw_path)
        if path.is_absolute():
            self._limitation('representation_path_not_relative', capture,
                             f'La ruta no es relativa al corpus: {raw_path}', raw_path)
            return None
        full_path = (self.root / path).resolve()
        if not full_path.is_relative_to(self.root):
            self._limitation('representation_path_outside_corpus', capture,
                             f'La ruta queda fuera del corpus: {raw_path}', raw_path)
            return None
        try:
            data = full_path.read_bytes()
        except OSError as exc:
            self._limitation('representation_file_missing', capture,
                             f'No se puede leer {raw_path}: {exc}', raw_path)
            return None
        actual_hash = _sha256(data)
        expected_hash = representation.get('sha256')
        if expected_hash and expected_hash != actual_hash:
            self._limitation('representation_hash_mismatch', capture,
                             f'El SHA-256 de {raw_path} no coincide con el manifiesto.', raw_path)
            return None
        return path.as_posix(), actual_hash

    def _capture_source_hash(self, capture, entry):
        if capture['source'] == 'sedia':
            # La ruta de la representación es relativa a la raíz, por lo que se lee desde el corpus.
            representation_path = next((item.get('path') for item in entry.get('representations', [])
                                        if item.get('kind') == 'normalized_sedia_consolidated_capture'), None)
            if representation_path:
                try:
                    artifact = json.loads((self.root / representation_path).read_text(encoding='utf-8'))
                    page_hashes = [page.get('sha256') for page in artifact.get('derived_from', {}).get('pages', [])
                                   if page.get('sha256')]
                    if page_hashes:
                        return _sha256(_canonical(page_hashes).encode())
                except (OSError, ValueError, TypeError):
                    pass
            return None
        return entry.get('sha256')

    def _add_document(self, representation):
        representation_id = _sha256(_canonical([
            representation['representation_type'], representation['representation_hash'],
            representation['fingerprint']]).encode())
        document_id = _sha256(_canonical([
            representation['source_content_id'], representation_id]).encode())
        item = IndexedDocument(
            document_id=document_id, source_content_id=representation['source_content_id'],
            source_content_sha256=representation['source_content_sha256'],
            representation_id=representation_id,
            representation_sha256=representation['representation_hash'],
            representation_type=representation['representation_type'], path=representation['path'],
            language=representation['language'], processing_fingerprint=representation['fingerprint'],
            metadata=representation['metadata'], alternate_representations=representation['alternate'])
        existing = self.documents.get(document_id)
        if existing is not None and existing != item:
            raise ValueError(f'Identidad RAG determinista en conflicto: {document_id}')
        self.documents[document_id] = item
        return document_id

    def _add_relation(self, rag_doc, capture, corpus_document_id, occurrence_key,
                      relation, language, provenance):
        identity = [rag_doc, capture['source'], capture['source_id'], capture['id'],
                    corpus_document_id, occurrence_key, relation, language, provenance]
        relation_id = _sha256(_canonical(identity).encode())
        self.relations[relation_id] = DocumentRelation(
            relation_id=relation_id, indexed_document_id=rag_doc, source=capture['source'],
            source_id=capture['source_id'], capture_id=capture['id'],
            corpus_document_id=corpus_document_id,
            document_occurrence_key=occurrence_key, relation=relation,
            language=language, provenance=provenance)


def entry_hash(representation, actual_hash):
    return representation.get('sha256') or actual_hash


def build_catalog(directory, *, source=None, identifiers=None, capture_id=None,
                  index_path=None, rebuild=False):
    return CorpusCatalogBuilder(directory, index_path=index_path).build(
        source=source, identifiers=identifiers, capture_id=capture_id, rebuild=rebuild)
