#!/usr/bin/env python3
"""Prepara derivados EXP-001-PREP sin modificar la auditoría ni el corpus."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import difflib
import hashlib
import html
import json
import re
import sqlite3
import subprocess
import shutil
import unicodedata
import zipfile
from io import BytesIO
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation


SCRIPT_VERSION = 'exp-001-prep-v1.1'
REVIEW_DECISIONS = ['Pendiente', 'Confirmado', 'Corregido', 'Ambiguo',
                    'Evidencia insuficiente', 'No evaluable', 'Excluido']
SEMANTIC_STATES = ['extracted', 'ambiguous', 'conflicting', 'not_found', 'not_stated',
                   'not_applicable', 'insufficient_evidence', 'not_evaluated', 'error']
TARGET_FIELDS = ['total_budget', 'topic_budget', 'min_grant', 'max_grant',
                 'expected_grants', 'funding_model', 'project_duration',
                 'eligible_countries', 'eligible_entity_types', 'entity_size_requirements']
FIELD_SOURCES = {
    'total_budget': 'total_budget', 'topic_budget': 'topic_budget',
    'min_grant': 'min_grant', 'max_grant': 'max_grant',
    'expected_grants': 'expected_grants', 'funding_model': 'funding_model',
    'project_duration': 'project_duration', 'eligible_countries': 'eligible_countries',
    'eligible_entity_types': 'eligible_entity_types',
    'entity_size_requirements': 'entity_size_requirements',
}
FIELD_CLASSIFICATIONS = {
    'total_budget': ('partial', 'El original puede incluir presupuesto indicativo por nivel y ejercicio; el actual exige presupuesto global de convocatoria.'),
    'topic_budget': ('compatible', 'Coincide el nivel topic cuando el localizador lo confirma; hay que separar el presupuesto superior.'),
    'min_grant': ('compatible', 'Ambos representan un límite vinculante de ayuda; el catálogo actual fija ámbito por proyecto.'),
    'max_grant': ('compatible', 'Ambos representan un techo vinculante; el original conserva también sujeto/ámbito y requiere revisión.'),
    'expected_grants': ('partial', 'El original puede conservar intervalos de previsión; el valor tipado actual es entero puntual.'),
    'funding_model': ('partial', 'El original contiene mecanismos, tasas y denominaciones; el tipo actual es categórico y no debe absorber tasas sin revisión.'),
    'project_duration': ('compatible', 'Ambos refieren a duración del proyecto; el original separa estimación, carácter obligatorio y plazos internos.'),
    'eligible_countries': ('partial', 'El original mezcla financiación, participación, excepciones y reglas generales; el campo actual requiere reglas expresas de país.'),
    'eligible_entity_types': ('partial', 'El original puede combinar participantes, solicitantes, beneficiarios, roles y excepciones.'),
    'entity_size_requirements': ('compatible', 'Coincide el tema de tamaño, pero las condiciones originales pueden necesitar descomposición y aplicabilidad.'),
}
UNMAPPED_CLASSIFICATIONS = {
    'source': ('incompatible', None, 'Identidad de fuente, fuera de los diez campos evaluados.'),
    'source_id': ('incompatible', None, 'Identidad de convocatoria, fuera de los diez campos evaluados.'),
    'title': ('incompatible', None, 'Metadato identificativo, no campo de extracción evaluado.'),
    'authority': ('incompatible', None, 'Rol institucional distinto de los campos actuales.'),
    'programme': ('incompatible', None, 'Programa, no mecanismo de financiación.'),
    'call_id': ('incompatible', None, 'Identificador jerárquico, no campo actual.'),
    'action_type': ('incompatible', None, 'Tipo de acción no equivale al modelo de financiación.'),
    'funding_type': ('incompatible', None, 'Instrumento de ayuda no equivale al modelo de financiación.'),
    'description': ('incompatible', None, 'Descripción libre fuera de los diez campos actuales.'),
    'objectives': ('incompatible', None, 'Objetivos/resultados, fuera de los diez campos actuales.'),
    'publication_date': ('incompatible', None, 'Hito temporal no equivale a duración del proyecto.'),
    'opening_date': ('incompatible', None, 'Hito temporal no equivale a duración del proyecto.'),
    'deadline': ('incompatible', None, 'Plazo de solicitud no equivale a duración del proyecto.'),
    'application_status': ('incompatible', None, 'Estado de publicación no es estado de extracción.'),
    'funding_rate': ('partial', 'funding_model', 'La tasa es una proporción numérica; funding_model es categórico y no se fusiona automáticamente.'),
    'expected_contribution_min': ('incompatible', None, 'Contribución esperada/orientativa no es mínimo vinculante de ayuda.'),
    'expected_contribution_max': ('incompatible', None, 'Contribución esperada/orientativa no es máximo vinculante de ayuda.'),
    'eligible_regions': ('partial', 'eligible_countries', 'Región y país no son intercambiables; puede referir a ubicación del proyecto.'),
    'excluded_entity_types': ('partial', 'eligible_entity_types', 'Exclusión complementaria a elegibilidad; conservar como dimensión separada.'),
    'applicant_role_requirements': ('partial', 'eligible_entity_types', 'Rol de solicitante no equivale al tipo de entidad.'),
    'consortium_requirements': ('incompatible', None, 'Estructura del consorcio no tiene campo actual equivalente.'),
    'eligible_costs': ('incompatible', None, 'Costes elegibles no tienen campo actual equivalente.'),
    'project_location_requirements': ('incompatible', None, 'Localización de actividades/proyecto no equivale a país de elegibilidad.'),
    'sector_requirements': ('incompatible', None, 'Sector de actividad no tiene campo actual equivalente.'),
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def stable_id(*parts: Any) -> str:
    return hashlib.sha256(canonical_json(parts).encode('utf-8')).hexdigest()[:20]


def parse_json_cell(value: str) -> tuple[Any, str | None]:
    if value == '':
        return None, None
    try:
        return json.loads(value), None
    except (json.JSONDecodeError, TypeError):
        return value, 'El valor no es JSON; se conserva como texto literal.'


def normalize_text(text: str) -> str:
    """NFC y colapso de espacios únicamente; no elimina signos ni cambia mayúsculas."""
    text = unicodedata.normalize('NFC', html.unescape(text or ''))
    return ' '.join(text.split())


def literal_match(quote: str, candidate_text: str) -> str | None:
    if quote and quote in candidate_text:
        return 'exact_match'
    normalized_quote = normalize_text(quote)
    normalized_text = normalize_text(candidate_text)
    if normalized_quote and normalized_quote in normalized_text:
        return 'normalized_match'
    return None


def read_csv_bytes(data: bytes, required: set[str], label: str) -> list[dict[str, str]]:
    text = data.decode('utf-8-sig')
    rows = list(csv.DictReader(text.splitlines()))
    if not rows:
        raise ValueError(f'{label}: CSV vacío')
    missing = required - set(rows[0])
    if missing:
        raise ValueError(f'{label}: faltan columnas {sorted(missing)}')
    return rows


def load_audit(archive: Path) -> dict[str, Any]:
    with zipfile.ZipFile(archive) as zf:
        bad = zf.testzip()
        if bad:
            raise ValueError(f'ZIP corrupto en {bad}')
        prefix = 'audit_v2/'
        def table(name, required):
            return read_csv_bytes(zf.read(prefix + name + '.csv'), required, name)
        result = {
            'archive_files': sorted((info.filename, info.file_size) for info in zf.infolist() if not info.is_dir()),
            'readme': zf.read(prefix + 'README.md').decode('utf-8'),
            'quality': json.loads(zf.read(prefix + 'quality.json')),
            'schema_proposal': json.loads(zf.read(prefix + 'schema_proposal.json')),
            'schema_review': zf.read(prefix + 'schema_review.md').decode('utf-8'),
            'inventory': table('corpus_inventory', {'identifier','reference','record','topic_status','identity_check','record_class','pdf_downloaded','pdf_missing'}),
            'coverage': table('field_coverage', {'identifier','field','status','value','source','evidence','notes','sources_examined'}),
            'evidence': table('evidence', {'id','topic_id','field','value','source_type','document_id','source_path','json_path','page','section','quote','applicability','interpretation_notes','location_confidence','interpretation_confidence','availability','source_format'}),
            'sections': table('sections', {'topic_id','source','section','text'}),
            'field_summary': table('field_summary', {'field','selected','assessed','json_explicit','json_nested','document_explicit','document_general','derived','not_stated','not_applicable','ambiguous','conflicting','not_assessed'}),
            'rules': table('eligibility_rules', {'topic_id','field','subject','condition','scope','force','priority','evidence_ids'}),
            'qa_flags': table('qa_flags', {'id','topic_id','field','finding'}),
            'comparison': table('comparison', {'topic_id','field','v1','v2','new_evidence'}),
            'pilot_comparison': table('pilot_comparison', {'field','workbook','cell','excel_value','excel_status','excel_evidence','human_decision','v2_status','v2_value','v2_evidence','ai_review'}),
        }
    return result


def open_corpus(corpus_dir: Path) -> tuple[sqlite3.Connection, sqlite3.Connection, sqlite3.Connection]:
    paths = [corpus_dir / 'index.sqlite3', corpus_dir / 'rag' / 'rag.sqlite3',
             corpus_dir / 'rag' / 'embeddings.sqlite3']
    for path in paths:
        if not path.is_file():
            raise ValueError(f'Falta índice local: {path}')
    return tuple(sqlite3.connect(f'file:{path.resolve()}?mode=ro', uri=True) for path in paths)  # type: ignore[return-value]


def corpus_snapshot(corpus_dir: Path, corpus_db: sqlite3.Connection,
                    rag_db: sqlite3.Connection, embeddings_db: sqlite3.Connection) -> dict[str, Any]:
    calls = [dict(source=s, source_id=i) for s, i in corpus_db.execute(
        'SELECT source,source_id FROM calls ORDER BY source,source_id')]
    captures = [dict(source=s, source_id=i, capture_id=c, captured_at=t, status=st)
                for s, i, c, t, st in corpus_db.execute(
                    'SELECT source,source_id,id,captured_at,status FROM captures ORDER BY source,source_id,id')]
    profile_rows = embeddings_db.execute('SELECT * FROM embedding_profiles ORDER BY profile_id').fetchall()
    embedding_cols = [x[1] for x in embeddings_db.execute('PRAGMA table_info(embedding_profiles)')]
    profiles = [dict(zip(embedding_cols, row)) for row in profile_rows]
    counts = {
        'calls': len(calls), 'captures': len(captures),
        'documents': corpus_db.execute('SELECT COUNT(*) FROM documents').fetchone()[0],
        'verified_contents': corpus_db.execute('SELECT COUNT(*) FROM contents WHERE verified=1').fetchone()[0],
        'indexed_documents': rag_db.execute('SELECT COUNT(*) FROM indexed_documents').fetchone()[0],
        'chunks': rag_db.execute('SELECT COUNT(*) FROM chunks').fetchone()[0],
        'chunk_occurrences': rag_db.execute('SELECT COUNT(*) FROM chunk_occurrences').fetchone()[0],
        'lexical_entries': rag_db.execute('SELECT COUNT(*) FROM lexical_entries').fetchone()[0],
        'embedding_profiles': len(profiles),
        'chunk_embeddings': embeddings_db.execute('SELECT COUNT(*) FROM chunk_embeddings').fetchone()[0],
    }
    identity_paths = (corpus_dir / 'corpus.json', corpus_dir / 'index.sqlite3',
        corpus_dir / 'rag' / 'rag.sqlite3', corpus_dir / 'rag' / 'embeddings.sqlite3')
    identities = {str(path.relative_to(corpus_dir)): sha256_file(path)
                  for path in identity_paths if path.is_file()}
    return {'path': str(corpus_dir.resolve()), 'hashes': identities, 'counts': counts,
            'calls': calls, 'captures': captures, 'embedding_profiles': profiles}


def field_definitions(proposal: dict) -> dict[str, dict]:
    return {row['field']: row for row in proposal.get('fields', [])}


def build_field_mapping(proposal: dict, catalog: dict) -> dict:
    original = field_definitions(proposal)
    target_defs = {row['id']: row for row in catalog['fields']}
    rows = []
    for old_field in sorted(original):
        if old_field in FIELD_SOURCES:
            current_field = FIELD_SOURCES[old_field]
            classification, note = FIELD_CLASSIFICATIONS[old_field]
            new = target_defs[current_field]
            rows.append({'original_field_id': old_field, 'current_field_id': current_field,
                'original_definition': original[old_field].get('definition'),
                'current_definition': new.get('description'), 'original_type': original[old_field].get('type'),
                'current_type': new.get('data_type'), 'original_cardinality': original[old_field].get('cardinality'),
                'current_cardinality': new.get('cardinality'), 'original_unit': original[old_field].get('unit'),
                'current_unit': new.get('unit'), 'scope': {'original': original[old_field].get('definition'),
                    'current': new.get('semantics')}, 'compatibility': classification,
                'differences': [note], 'human_review_required': classification != 'exact'})
        else:
            classification, target, note = UNMAPPED_CLASSIFICATIONS.get(old_field,
                ('undetermined', None, 'Sin equivalencia evaluada; revisión humana requerida.'))
            new = target_defs.get(target) if target else None
            rows.append({'original_field_id': old_field, 'current_field_id': target,
                'original_definition': original[old_field].get('definition'),
                'current_definition': new.get('description') if new else None,
                'original_type': original[old_field].get('type'), 'current_type': new.get('data_type') if new else None,
                'original_cardinality': original[old_field].get('cardinality'),
                'current_cardinality': new.get('cardinality') if new else None,
                'original_unit': original[old_field].get('unit'), 'current_unit': new.get('unit') if new else None,
                'scope': {'original': original[old_field].get('definition'),
                    'current': new.get('semantics') if new else None}, 'compatibility': classification,
                'differences': [note], 'human_review_required': True})
    rows_by_old = {row['original_field_id']: row for row in rows}
    return {'schema_version': 'exp-001-field-mapping-v1', 'current_catalog_version': catalog['schema_version'],
            'rows': rows, 'target_fields': TARGET_FIELDS,
            'notes': ['La coincidencia de nombres no se interpreta como equivalencia.',
                'Las contribuciones esperadas no se mapean a límites vinculantes.',
                'Las reglas generales y particulares conservan su aplicabilidad original.']}


def build_status_mapping(coverage: list[dict[str, str]]) -> dict:
    atomic = Counter(token for row in coverage for token in row['status'].split('|') if token)
    descriptions = {
        'json_explicit': ('provenance', None, 'Dato literal del JSON de fuente; no es veredicto semántico.'),
        'json_nested': ('provenance', None, 'Dato de ruta JSON anidada; no es veredicto semántico.'),
        'document_explicit': ('provenance', None, 'Cita documental particular; no implica respaldo validado.'),
        'document_general': ('provenance', None, 'Regla general; aplicabilidad concreta pendiente.'),
        'derived': ('provenance', None, 'Dato derivado por la auditoría; no es estado de extracción.'),
        'not_stated': ('candidate_absence_on_examined_sources', None, 'No equivale a not_found, insufficient_evidence ni not_applicable.'),
        'not_assessed': ('not_assessed', 'not_evaluated', 'No constituye una referencia negativa.'),
        'ambiguous': ('ambiguous_candidate', 'ambiguous', 'Conservar ambigüedad; no seleccionar valor único.'),
        'conflicting': ('conflicting_candidate', 'conflicting', 'Conservar conflicto; no seleccionar valor único.'),
    }
    rows = []
    for token, count in sorted(atomic.items()):
        kind, candidate, note = descriptions.get(token,
            ('unmapped_source_status', None, 'No hay correspondencia segura; requiere revisión humana.'))
        rows.append({'original_status': token, 'occurrences': count, 'meaning_class': kind,
            'candidate_system_state': candidate, 'automatic_equivalence': False,
            'human_review_required': True, 'notes': note})
    return {'schema_version': 'exp-001-status-mapping-v1', 'rows': rows,
        'composite_statuses': dict(sorted(Counter(row['status'] for row in coverage).items())),
        'explicit_non_equivalences': {
            'not_stated': ['not_found','insufficient_evidence','not_applicable','not_assessed'],
            'not_assessed': ['not_found','insufficient_evidence','not_applicable'],
            'ambiguous': ['extracted'],
        }}


def load_indexed_chunks(corpus_dir: Path, rag_db: sqlite3.Connection,
                        source_ids: set[str]) -> tuple[dict[str, list[dict]], dict[str, Any]]:
    by_call: dict[str, dict[str, dict]] = defaultdict(dict)
    sha_paths: dict[str, str] = {}
    for source_id in sorted(source_ids):
        query = '''SELECT c.chunk_id,c.text,c.position,c.locator_json,c.section_hierarchy_json,
                          c.page_start,c.page_end,c.indexed_document_id,c.representation_sha256,
                          i.source_content_sha256,i.path,i.representation_type
                   FROM chunks c JOIN indexed_documents i ON i.document_id=c.indexed_document_id
                   WHERE EXISTS (SELECT 1 FROM chunk_occurrences o WHERE o.chunk_id=c.chunk_id
                       AND o.source='sedia' AND o.source_id=?) ORDER BY i.source_content_sha256,c.position,c.chunk_id'''
        for row in rag_db.execute(query, (source_id,)):
            (chunk_id,text,position,locator,sections,page_start,page_end,indexed_doc,rep_sha,source_sha,path,rep_type)=row
            item = by_call[source_id].setdefault(chunk_id, {'chunk_id': chunk_id, 'text': text,
                'position': position, 'locator': json.loads(locator), 'section_hierarchy': json.loads(sections),
                'page_start': page_start, 'page_end': page_end, 'indexed_document_id': indexed_doc,
                'representation_sha256': rep_sha, 'source_document_sha256': source_sha,
                'indexed_path': path, 'representation_type':rep_type,'occurrences': []})
            sha_paths[source_sha] = path
    return {key: list(value.values()) for key,value in by_call.items()}, sha_paths


def matching_chunks(quote: str, chunks: list[dict], expected_sha: str | None) -> tuple[list[dict], str | None, str]:
    eligible = [chunk for chunk in chunks if (chunk['source_document_sha256'] == expected_sha
        if expected_sha is not None else chunk['representation_type']=='normalized_sedia_consolidated_capture')]
    found = []
    method = None
    for chunk in eligible:
        status = literal_match(quote, chunk['text'])
        if status:
            found.append((chunk, status))
            method = 'exact' if status == 'exact_match' else (method or 'normalized')
    if found:
        statuses = {status for _,status in found}
        return [chunk for chunk,_ in found], ('exact' if statuses == {'exact_match'} else 'normalized'), 'single_chunk'
    target = normalize_text(quote)
    if not target:
        return [], None, 'unresolved'
    grouped: dict[str, list[dict]] = defaultdict(list)
    for chunk in eligible:
        grouped[chunk['indexed_document_id']].append(chunk)
    for items in grouped.values():
        items.sort(key=lambda x:(x['position'],x['chunk_id']))
        for start in range(len(items)):
            joined = ''
            window=[]
            for item in items[start:start+5]:
                if window and item['position'] != window[-1]['position'] + 1:
                    break
                window.append(item)
                joined += (' ' if joined else '') + normalize_text(item['text'])
                if target in joined:
                    unique = {x['chunk_id']:x for x in window}
                    return list(unique.values()), 'normalized', 'complementary_chunks'
    return [], None, 'unresolved'


def partial_chunk_candidates(quote: str, chunks: list[dict], expected_sha: str,
                             page: str | None) -> tuple[list[dict], float, str | None]:
    normalized_quote=normalize_text(quote)
    if len(normalized_quote)<40:
        return [],0.0,None
    try: page_number=int(page) if page else None
    except (TypeError,ValueError): page_number=None
    candidates=[]
    for chunk in chunks:
        if chunk['source_document_sha256']!=expected_sha:
            continue
        if page_number is not None and not (chunk['page_start'] is not None and chunk['page_end'] is not None
                and chunk['page_start']<=page_number<=chunk['page_end']):
            continue
        text=normalize_text(chunk['text'])
        if not text:
            continue
        block=difflib.SequenceMatcher(None,normalized_quote,text,autojunk=False).find_longest_match()
        ratio=block.size/len(normalized_quote)
        candidates.append((ratio,chunk))
    if not candidates:
        return [],0.0,None
    best=max(ratio for ratio,_ in candidates)
    # This is only a locator suggestion; it cannot establish a quotation or semantic match.
    if best<0.35:
        return [],best,None
    return [chunk for ratio,chunk in candidates if ratio==best],best,('partial' if best>=0.75 else 'approximate_candidate')


def partial_chunk_excerpt(quote: str, chunk: dict) -> str:
    normalized_quote=normalize_text(quote)
    normalized_text=normalize_text(chunk['text'])
    block=difflib.SequenceMatcher(None,normalized_quote,normalized_text,autojunk=False).find_longest_match()
    return normalized_text[block.b:block.b+block.size]


def build_corpus_mapping(audit: dict, corpus_db: sqlite3.Connection,
                         rag_db: sqlite3.Connection, embeddings_db: sqlite3.Connection,
                         corpus_dir: Path) -> tuple[list[dict], dict[str, dict]]:
    current_calls = {(source, str(source_id)) for source,source_id in corpus_db.execute(
        'SELECT source,source_id FROM calls')}
    capture_map: dict[str,list[dict]] = defaultdict(list)
    for source,source_id,capture_id,captured_at,status in corpus_db.execute(
        'SELECT source,source_id,id,captured_at,status FROM captures ORDER BY source,source_id,captured_at'):
        capture_map[str(source_id)].append({'capture_id':capture_id,'captured_at':captured_at,'status':status,'source':source})
    doc_hashes: dict[str,set[str]] = defaultdict(set)
    for source,source_id,sha in corpus_db.execute('''SELECT c.source,c.source_id,o.sha256 FROM document_observations o
        JOIN captures c ON c.id=o.capture_id WHERE o.status IN ('downloaded','reused') AND o.sha256 IS NOT NULL'''):
        doc_hashes[str(source_id)].add(sha)
    indexed_hashes: dict[str,set[str]]=defaultdict(set)
    for source_id,sha in rag_db.execute('''SELECT DISTINCT o.source_id,i.source_content_sha256
        FROM indexed_documents i JOIN chunks c ON c.indexed_document_id=i.document_id
        JOIN chunk_occurrences o ON o.chunk_id=c.chunk_id WHERE o.source='sedia' AND i.source_content_sha256 IS NOT NULL'''):
        indexed_hashes[source_id].add(sha)
    processed_hashes = set()
    for metadata_path in (corpus_dir / 'derived' / 'documents').glob('*/*/metadata.json'):
        try:
            metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if metadata.get('conversion', {}).get('status') == 'success':
            source_sha = metadata.get('identity', {}).get('sha256')
            if source_sha:
                processed_hashes.add(source_sha)
    inv_by_id={row['identifier']:row for row in audit['inventory']}
    ev_hashes: dict[str,set[str]]=defaultdict(set)
    for e in audit['evidence']:
        if e['source_format'].upper()=='PDF' and re.fullmatch(r'[0-9a-f]{64}',e['document_id']):
            ev_hashes[e['topic_id']].add(e['document_id'])
    chunk_counts = {source_id: row[0] for source_id,row in []}
    chunk_rows = rag_db.execute('''SELECT o.source_id,COUNT(DISTINCT c.chunk_id),COUNT(DISTINCT o.occurrence_id)
        FROM chunk_occurrences o JOIN chunks c ON c.chunk_id=o.chunk_id WHERE o.source='sedia'
        GROUP BY o.source_id''').fetchall()
    rag_counts={row[0]:{'unique_chunks':row[1],'occurrences':row[2]} for row in chunk_rows}
    embedded_chunk_ids={row[0] for row in embeddings_db.execute('SELECT DISTINCT chunk_id FROM chunk_embeddings')}
    output=[]; index={}
    for row in sorted(audit['inventory'],key=lambda x:x['identifier']):
        key=row['identifier']; exists=('sedia',key) in current_calls
        exact_hashes=sorted(ev_hashes.get(key,set()) & doc_hashes.get(key,set()))
        audit_hashes=sorted(ev_hashes.get(key,set()))
        if not exists:
            classification='call_absent'
        elif exact_hashes:
            classification='exact_by_identity_and_hash'
        elif audit_hashes:
            classification='possible_unconfirmed'
        else:
            classification='possible_unconfirmed'
        call_captures=capture_map.get(key,[]) if exists else []
        corpus_documents=[]
        if exists:
            doc_query='''SELECT DISTINCT d.id,d.reference,d.metadata_json,r.capture_id,o.status,o.sha256,o.path,r.relation
                FROM relations r JOIN documents d ON d.id=r.document_id
                LEFT JOIN document_observations o ON o.document_id=d.id AND o.capture_id=r.capture_id
                WHERE r.source='sedia' AND r.source_id=? ORDER BY d.id,r.capture_id'''
            seen_docs=set()
            for doc_id,reference,metadata_raw,capture_id,doc_status,doc_sha,doc_path,relation in corpus_db.execute(doc_query,(key,)):
                metadata=json.loads(metadata_raw or '{}')
                identity=(doc_id,capture_id,doc_sha)
                if identity in seen_docs: continue
                seen_docs.add(identity)
                corpus_documents.append({'corpus_document_id':doc_id,'reference':reference,
                    'name':metadata.get('nombreFic') or metadata.get('name') or metadata.get('filename'),
                    'metadata':metadata,'capture_id':capture_id,'relation':relation,
                    'document_status':doc_status,'sha256':doc_sha,'path':doc_path,
                    'processed':bool(doc_sha and doc_sha in processed_hashes),
                    'indexed':bool(doc_sha and doc_sha in indexed_hashes.get(key,set()))})
        indexed_docs=rag_db.execute('''SELECT COUNT(DISTINCT i.document_id) FROM indexed_documents i
            JOIN chunks c ON c.indexed_document_id=i.document_id JOIN chunk_occurrences o ON o.chunk_id=c.chunk_id
            WHERE o.source='sedia' AND o.source_id=?''',(key,)).fetchone()[0] if exists else 0
        call_chunk_ids=[row[0] for row in rag_db.execute('''SELECT DISTINCT o.chunk_id FROM chunk_occurrences o
            WHERE o.source='sedia' AND o.source_id=?''',(key,))] if exists else []
        item={'schema_version':'exp-001-corpus-mapping-row-v1',
            'call_id':key,'audit_reference':row['reference'],'audit_record_class':row['record_class'],
            'audit_topic_status':row['topic_status'],'audit_identity_check':row['identity_check'],
            'corpus_source':'sedia','corpus_call_present':exists,
            'document_correspondence':classification,'audit_pdf_sha256_count':len(audit_hashes),
            'exact_document_sha256_matches':exact_hashes,
            'audit_pdf_sha256_missing_from_call':sorted(set(audit_hashes)-doc_hashes.get(key,set())),
            'corpus_document_sha256_count':len(doc_hashes.get(key,set())),
            'documents':corpus_documents,
            'captures':call_captures,'audit_capture_id':None,
            'capture_correspondence':'not_resolvable_audit_capture_id_missing' if exists else 'not_applicable',
            'processed_document_count':sum(item['processed'] for item in corpus_documents),
            'indexed_document_count':indexed_docs,'documents_processed_or_indexed':indexed_docs,
            'chunk_count':rag_counts.get(key,{}).get('unique_chunks',0),
            'chunk_occurrence_count':rag_counts.get(key,{}).get('occurrences',0),
            'lexical_index_available':bool(indexed_docs and rag_db.execute('''SELECT COUNT(DISTINCT l.chunk_id)
                FROM lexical_entries l JOIN chunk_occurrences o ON o.chunk_id=l.chunk_id
                WHERE o.source='sedia' AND o.source_id=?''',(key,)).fetchone()[0]),
            'vector_index_available':bool(indexed_docs and any(cid in embedded_chunk_ids for cid in call_chunk_ids)),
            'classification_note':'El ID de convocatoria y los hashes son evidencia de identidad; no prueban que la captura temporal sea la de la auditoría ni cobertura documental completa.'}
        output.append(item); index[key]=item
    return output,index


def build_evidence_mapping(audit: dict, corpus_dir: Path, rag_db: sqlite3.Connection,
                           chunks_by_call: dict[str,list[dict]], corpus_mapping: dict[str,dict]) -> list[dict]:
    output=[]
    evidence_by_pair: dict[tuple[str,str],list[str]]=defaultdict(list)
    for e in audit['evidence']:
        evidence_by_pair[(e['topic_id'],e['field'])].append(e['id'])
    for e in sorted(audit['evidence'],key=lambda x:(x['topic_id'],x['field'],x['id'])):
        topic=e['topic_id']; quote=e['quote']; doc_id=e['document_id']
        is_hash=bool(re.fullmatch(r'[0-9a-f]{64}',doc_id))
        source_doc=corpus_dir/'objects'/doc_id[:2]/doc_id if is_hash else None
        sha_available=bool(source_doc and source_doc.is_file() and sha256_file(source_doc)==doc_id)
        mapped,match_kind,relationship=matching_chunks(quote,chunks_by_call.get(topic,[]),doc_id if is_hash else None)
        coverage_ratio=1.0 if mapped else 0.0
        partial_kind=None
        if not mapped and is_hash and sha_available:
            mapped,coverage_ratio,partial_kind=partial_chunk_candidates(quote,chunks_by_call.get(topic,[]),doc_id,e['page'] or None)
            if mapped:
                match_kind='partial' if partial_kind=='partial' else 'approximate'
                relationship='partial_candidate'
        if mapped:
            chunk_keys=sorted({chunk['chunk_id'] for chunk in mapped if not chunk['occurrences']})
            for start in range(0,len(chunk_keys),800):
                batch=chunk_keys[start:start+800]
                placeholders=','.join('?' for _ in batch)
                query=f'''SELECT DISTINCT occurrence_id,chunk_id,capture_id,document_occurrence_key
                    FROM chunk_occurrences WHERE source='sedia' AND source_id=? AND chunk_id IN ({placeholders})
                    ORDER BY capture_id,chunk_id,occurrence_id'''
                for occurrence_id,chunk_id,capture_id,doc_occurrence in rag_db.execute(query,[topic,*batch]):
                    chunk=next((x for x in mapped if x['chunk_id']==chunk_id),None)
                    if chunk is not None:
                        chunk['occurrences'].append({'occurrence_id':occurrence_id,
                            'capture_id':capture_id,'document_occurrence_key':doc_occurrence})
        capture_ids=sorted({occ['capture_id'] for chunk in mapped for occ in chunk['occurrences']})
        occurrences=[occ for chunk in mapped for occ in chunk['occurrences']]
        chunk_ids=sorted({chunk['chunk_id'] for chunk in mapped})
        occurrence_ids=sorted({occ['occurrence_id'] for occ in occurrences})
        if not corpus_mapping.get(topic,{}).get('corpus_call_present'):
            result='document_unavailable' if is_hash and not sha_available else 'unresolved'
        elif is_hash and not sha_available:
            result='document_unavailable'
        elif mapped and not is_hash:
            result='ambiguous_match'
        elif mapped and relationship=='complementary_chunks':
            result='multiple_chunk_match'
        elif mapped and relationship=='partial_candidate' and partial_kind=='partial':
            result='partial_chunk_match'
        elif mapped and relationship=='partial_candidate':
            result='ambiguous_match'
        elif mapped and len(chunk_ids)>1 and is_hash:
            result='multiple_chunk_match'
        elif mapped and len(chunk_ids)>1:
            result='ambiguous_match'
        elif mapped and match_kind=='exact':
            result='exact_chunk_match'
        elif mapped and match_kind=='normalized':
            result='normalized_chunk_match'
        elif sha_available:
            result='document_available_no_chunk_match'
        elif is_hash:
            result='document_unavailable'
        else:
            result='unresolved'
        if not corpus_mapping.get(topic,{}).get('corpus_call_present'):
            literal_status='document_not_available'
        elif is_hash and not sha_available:
            literal_status='document_not_available'
        elif mapped and partial_kind=='partial':
            literal_status='partial'
        elif mapped and partial_kind=='approximate_candidate':
            literal_status='approximate_candidate_not_proof'
        elif mapped and not is_hash:
            literal_status='exact_in_current_representation_identity_unconfirmed' if match_kind=='exact' else 'normalized_in_current_representation_identity_unconfirmed'
        elif mapped:
            literal_status='exact' if match_kind=='exact' else 'normalized_conservative'
        elif sha_available:
            literal_status='not_located_in_indexed_representation'
        else:
            literal_status='document_not_available'
        evidence_path=str(source_doc.resolve()) if sha_available else None
        output.append({'schema_version':'exp-001-evidence-mapping-row-v1',
            'evidence_id':e['id'],'call_id':topic,'field':e['field'],
            'annotation_ids':[stable_id(topic,e['field'])],
            'target_field_id':FIELD_SOURCES.get(e['field']),
            'included_in_silver':e['field'] in FIELD_SOURCES,
            'document_id_original':doc_id,'document_sha256':doc_id if is_hash else None,
            'document_available_by_hash':sha_available,'document_path_local':evidence_path,
            'capture_id_audit':None,'capture_ids_current':capture_ids,
            'original_text':e['quote'],'original_locator':{'source_path':e['source_path'],
                'json_path':e['json_path'],'page':e['page'] or None,'section':e['section']},
            'localized_text':(partial_chunk_excerpt(quote,mapped[0]) if partial_kind and mapped
                else quote if match_kind=='exact' and relationship=='single_chunk'
                else normalize_text(quote) if mapped else None),
            'literal_match_status':literal_status,'literal_match_method':('exact' if match_kind=='exact'
                else 'NFC+HTML-unescape+whitespace-collapse' if match_kind=='normalized'
                else 'page-scoped-longest-common-substring-candidate-not-proof' if partial_kind else None),
            'chunk_ids':chunk_ids,'chunk_occurrence_ids':occurrence_ids,
            'chunk_locations':[{'chunk_id':c['chunk_id'],'page_start':c['page_start'],'page_end':c['page_end'],
                'locator':c['locator'],'section_hierarchy':c['section_hierarchy'],
                'occurrence_ids':sorted({o['occurrence_id'] for o in c['occurrences']})} for c in mapped],
            'match_type':result,'match_relationship':('complementary_fragments' if relationship=='complementary_chunks' else 'equivalent_copies' if len(chunk_ids)>1 else 'single_or_unresolved'),
            'text_coverage':coverage_ratio,
            'method':'SHA-256 document scoping + exact substring; NFC/HTML entity/whitespace fallback; adjacent same-document chunks; page-scoped partial/approximate candidates are not proof',
            'incidents':((['Candidato parcial; la cita completa no quedó localizada.'] if partial_kind=='partial'
                else ['Coincidencia aproximada candidata; no demuestra literalidad ni equivalencia.'] if partial_kind=='approximate_candidate'
                else []) if mapped else ['No se vinculó texto íntegro con un chunk del corpus activo.']),
            'human_review_required':(result not in {'exact_chunk_match','normalized_chunk_match','multiple_chunk_match'} or not sha_available),
            'original_field_applicability':e['applicability'],'source_type':e['source_type'],
            'quote_not_semantic_validation':True})
    return output


def candidate_structural_check(value: Any, data_type: str) -> tuple[bool, str | None]:
    if value is None:
        return False, 'No hay valor positivo serializado.'
    # Validation is deliberately type-only; no parsing or unit/value repair is attempted.
    try:
        if data_type == 'monetary_amount':
            from public_grants.extraction import MonetaryAmount
            MonetaryAmount.model_validate(value)
        elif data_type == 'duration':
            from public_grants.extraction import DurationValue
            DurationValue.model_validate(value)
        elif data_type == 'integer':
            from public_grants.extraction import IntegerValue
            IntegerValue.model_validate(value)
        elif data_type == 'categorical_value':
            from public_grants.extraction import CategoricalValue
            CategoricalValue.model_validate(value)
        elif data_type == 'list':
            from public_grants.extraction import ListValue
            ListValue.model_validate(value)
        elif data_type == 'structured_condition':
            from public_grants.extraction import StructuredCondition
            StructuredCondition.model_validate(value)
        else:
            return False, f'Tipo de catálogo no reconocido: {data_type}'
    except Exception as exc:
        return False, f'No valida el tipo actual sin transformación: {type(exc).__name__}.'
    return True, None


def build_annotations(audit: dict, mapping: dict, current_catalog: dict,
                      corpus_mapping: dict[str,dict], evidence_mapping: list[dict]) -> tuple[list[dict],list[dict]]:
    cov={(r['identifier'],r['field']):r for r in audit['coverage']}
    ev_by_id={e['id']:e for e in audit['evidence']}
    emap={e['evidence_id']:e for e in evidence_mapping}
    current={x['id']:x for x in current_catalog['fields']}
    mappings={r['original_field_id']:r for r in mapping['rows']}
    title_by_call={}
    for (call,field),row in cov.items():
        if field=='title':
            parsed,_=parse_json_cell(row['value'])
            for _ in range(4):
                if isinstance(parsed,list) and len(parsed)==1:
                    parsed=parsed[0]
                    continue
                if isinstance(parsed,str):
                    nested,issue=parse_json_cell(parsed)
                    if issue is None and nested!=parsed:
                        parsed=nested
                        continue
                break
            title_by_call[call]=parsed
    records=[]; incidents=[]
    for call in sorted({r['identifier'] for r in audit['inventory']}):
        for target in TARGET_FIELDS:
            old_field=FIELD_SOURCES[target]; original=cov[(call,old_field)]
            parsed,parse_issue=parse_json_cell(original['value'])
            evidence_ids=original['evidence'].split('|') if original['evidence'] else []
            attached=[ev_by_id[eid] for eid in evidence_ids if eid in ev_by_id]
            mapped_evidence=[emap[eid] for eid in evidence_ids if eid in emap]
            structural,structural_issue=candidate_structural_check(parsed,current[target]['data_type'])
            status_tokens=original['status'].split('|')
            mapped_chunk_ids=sorted({cid for item in mapped_evidence for cid in item['chunk_ids']})
            confirmed_evidence=[item for item in mapped_evidence if item['document_available_by_hash']
                and item['match_type'] in {'exact_chunk_match','normalized_chunk_match','multiple_chunk_match'}]
            confirmed_chunk_ids=sorted({cid for item in confirmed_evidence for cid in item['chunk_ids']})
            confirmed_evidence_ids=sorted({item['evidence_id'] for item in confirmed_evidence})
            map_status=corpus_mapping[call]['document_correspondence']
            literal_count=sum(item['literal_match_status'] in {'exact','normalized_conservative'} for item in mapped_evidence)
            incidents_for=[]
            if parse_issue: incidents_for.append(parse_issue)
            if structural_issue: incidents_for.append(structural_issue)
            if map_status=='call_absent': incidents_for.append('Convocatoria ausente del corpus operativo.')
            if any(token in {'ambiguous','conflicting'} for token in status_tokens): incidents_for.append('La anotación original declara ambigüedad o conflicto.')
            if 'not_stated' in status_tokens: incidents_for.append('Estado negativo del auditado sin una evidencia de ausencia independiente.')
            if any(e['availability']=='document_general' for e in attached): incidents_for.append('Incluye regla general; revisar aplicabilidad concreta.')
            if any(e['availability']=='ambiguous' for e in attached): incidents_for.append('Incluye evidencia marcada ambigua por la auditoría.')
            if map_status in {'possible_unconfirmed'}: incidents_for.append('La convocatoria local no está confirmada por hash documental.')
            if evidence_ids and not mapped_chunk_ids: incidents_for.append('Ninguna evidencia asociada quedó vinculada a chunks.')
            if not evidence_ids and any(token not in {'not_assessed','not_stated'} for token in status_tokens):
                incidents_for.append('No hay identificadores de evidencia asociados.')
            high=bool(any(token in {'ambiguous','conflicting','not_stated'} for token in status_tokens)
                or mappings[old_field]['compatibility']=='incompatible' or map_status=='possible_unconfirmed'
                or any(x in incidents_for for x in ['Incluye regla general; revisar aplicabilidad concreta.','Incluye evidencia marcada ambigua por la auditoría.']))
            medium=bool(not structural or len(mapped_chunk_ids)>1 or len(evidence_ids)>1
                or map_status=='call_absent' or any('no valida' in x.lower() for x in incidents_for))
            priority='alta' if high else 'media' if medium else 'baja'
            # The payload is retained as parsed JSON only; raw JSON text remains adjacent and immutable.
            value_dict=parsed if isinstance(parsed,dict) else {}
            scopes=sorted({e['applicability'] for e in attached if e.get('applicability')})
            record={'schema_version':'exp-001-silver-record-v1',
                'annotation_id':stable_id(call,old_field),'source':'sedia',
                'call_id':call,'capture_id_audit':None,'audit_identity':'audit_v2.zip:corpus_inventory+field_coverage',
                'original_field_id':old_field,'current_field_id':target,
                'original_annotation_status':original['status'],'original_value':original['value'],
                'original_structured_value':parsed,'original_unit':value_dict.get('unit'),
                'original_currency':value_dict.get('currency'),'original_operator':value_dict.get('operator'),
                'original_scope':value_dict.get('scope'),'original_conditions':value_dict.get('conditions'),
                'original_alternatives':value_dict.get('alternatives'),
                'original_observations':original['notes'],'original_evidence_ids':evidence_ids,
                'candidate_state':('ambiguous' if 'ambiguous' in status_tokens else 'conflicting' if 'conflicting' in status_tokens
                    else 'not_evaluated'),
                'candidate_value':parsed,'candidate_unit':value_dict.get('unit'),
                'candidate_currency':value_dict.get('currency'),'candidate_operator':value_dict.get('operator'),
                'candidate_scope':value_dict.get('scope'),'candidate_conditions':value_dict.get('conditions'),
                'evidence_applicabilities_original':scopes,
                'catalog_compatibility':mappings[old_field]['compatibility'],
                'structural_validation':{'valid':structural,'issue':structural_issue},
                'normalization_issues':incidents_for,
                'transformations':['JSON-decode de la celda value si es válido; el texto original se conserva.'],
                'review_state':'Pendiente','validated_value':None,'validated_state':None,
                'validated_evidence_ids':None,'reviewer_observations':None,
                'exclusion_reason':None,'document_correspondence':map_status,
                'evidence_count':len(evidence_ids),'literal_evidence_count':literal_count,
                'linked_chunk_ids':mapped_chunk_ids,'chunk_match_types':sorted({x['match_type'] for x in mapped_evidence}),
                'confirmed_evidence_ids':confirmed_evidence_ids,'confirmed_chunk_ids':confirmed_chunk_ids,
                'evidence_ids_without_confirmed_chunk':sorted(set(evidence_ids)-set(confirmed_evidence_ids)),
                'review_priority':priority,'title':title_by_call.get(call),
                'use_for_retrieval_candidate':bool(confirmed_chunk_ids),
                'use_for_selection_candidate':bool(confirmed_chunk_ids),
                'use_for_extraction_preliminary':bool(structural and mappings[old_field]['compatibility'] in {'exact','compatible'}),
                'use_formal_after_human_review':False,
                'use_for_verification_candidate':bool(mapped_evidence and literal_count and all(
                    x['document_available_by_hash'] and x['match_type'] in {'exact_chunk_match',
                        'normalized_chunk_match','multiple_chunk_match'} for x in mapped_evidence))}
            records.append(record)
            for message in incidents_for:
                incidents.append({'call_id':call,'field':target,'type':'automatic_review_issue',
                    'severity':'high' if priority=='alta' else 'medium' if priority=='media' else 'low',
                    'evidence_ids':evidence_ids,'description':message,'required_action':'Revisión humana; no aceptar como etiqueta de verdad.'})
    return records,incidents


def select_pilot(audit: dict, annotations: list[dict], corpus_mapping: dict[str,dict],
                 exp000_path: Path) -> dict:
    selections=[
        ('HORIZON-CL6-2027-02-FARM2FORK-03','Caso diagnóstico de EXP-000: presupuestos de niveles distintos y reglas de elegibilidad con excepciones.'),
        ('HORIZON-CL6-2027-02-FARM2FORK-09','Excepción de elegibilidad para beneficiarios/afiliadas, reglas territoriales y evidencia distribuida.'),
        ('HORIZON-NATURE-2027-03-01','Regla particular de beneficiarios independientes y condiciones territoriales; compara con las dos oportunidades del cluster.'),
        ('HORIZON-CL6-2026-04-GOVERNANCE-01','Ciclo distinto y banderas QA de unidad/moneda; ejercita presupuesto y revisión de localizadores.'),
        ('LIFE-2025-CET-EUCF','Convocatoria de otro programa, topes por concepto de inversión y datos documentales heterogéneos.'),
        ('HORIZON-CL6-2023-GOVERNANCE-01-13','Competitive call con adquisición parcial y varias coincidencias SEDIA; prueba manejo de identidad incierta.'),
    ]
    inventory={x['identifier']:x for x in audit['inventory']}
    repo_root=exp000_path.parents[2]
    prior_artifacts=[]
    for path in (repo_root/'reports').rglob('*'):
        if not path.is_file() or path.name not in {'experiment-manifest.json','task.json','manifest.json'}:
            continue
        if path.parts[-2:-1]==('exp-001-prep',):
            continue
        prior_artifacts.append(path)
    development_uses={call:set() for call,_ in selections}
    for path in prior_artifacts:
        try: content=path.read_text(encoding='utf-8')
        except (OSError,UnicodeDecodeError): continue
        relative=path.relative_to(repo_root/'reports')
        experiment=relative.parts[0].upper()
        for call,_ in selections:
            if call in content:
                development_uses[call].add(experiment)
    output=[]
    for call,reason in selections:
        row=inventory[call]
        call_annotations=[x for x in annotations if x['call_id']==call]
        prior=sorted(development_uses[call])
        output.append({'call_id':call,'title':next((x['title'] for x in call_annotations if x['title']),None),
            'selection_reason':reason,'corpus_mapping':corpus_mapping[call]['document_correspondence'],
            'audit_record_class':row['record_class'],'used_in_exp_000':'EXP-000' in prior,
            'development_experiments':prior,
            'development_case_warning':bool(prior),
            'annotation_statuses':dict(Counter(x['original_annotation_status'] for x in call_annotations)),
            'human_review_required':True})
    return {'schema_version':'exp-001-pilot-selection-v1','sample_size':len(output),
        'selection_is_provisional':True,'not_formal_evaluation_sample':True,
        'selection_method':'Reglas declaradas de diversidad de programa/año, complejidad, estado de adquisición, presencia en corpus y reglas/valores citados; sin ranking de recuperadores.',
        'cases':output,'coverage_note':'No se selecciona una muestra formal ni se afirma representatividad.'}


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open('w',encoding='utf-8',newline='\n') as stream:
        for row in rows:
            stream.write(json.dumps(row,ensure_ascii=False,sort_keys=True)+'\n')


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')


def excel_value(value: Any) -> Any:
    if isinstance(value,(dict,list,tuple)):
        return json.dumps(value,ensure_ascii=False)
    return value


def make_workbook(path: Path, summary: dict, annotations: list[dict], evidence_rows: list[dict],
                  field_mapping: dict, incidents: list[dict], corpus_dir: Path,
                  source_qa_flags: list[dict]) -> None:
    wb=Workbook()
    wb.properties.created=datetime(2026,12,4,0,0,0)
    wb.properties.modified=datetime(2026,12,4,0,0,0)
    ws=wb.active; ws.title='Resumen'
    ws.append(['Indicador','Valor'])
    for key,value in summary.items(): ws.append([key,json.dumps(value,ensure_ascii=False) if isinstance(value,(dict,list)) else value])
    ann=wb.create_sheet('Anotaciones')
    ann_headers=['ID anotación','ID convocatoria','Título','Campo actual','Campo original','Estado original',
        'Valor original','Valor normalizado candidato','Unidad original','Moneda original','Operador original',
        'Ámbito original','Condiciones originales','ID evidencias','Correspondencia documental',
        'Correspondencia chunks','Incidencias automáticas','Prioridad','Decisión humana','Estado validado',
        'Valor validado','Evidencias validadas','Observaciones del revisor','Motivo de exclusión']
    ann.append(ann_headers)
    for item in annotations:
        ann.append([excel_value(value) for value in [item['annotation_id'],item['call_id'],item.get('title'),item['current_field_id'],
            item['original_field_id'],item['original_annotation_status'],item['original_value'],
            json.dumps(item['candidate_value'],ensure_ascii=False) if item['candidate_value'] is not None else None,
            item['original_unit'],item['original_currency'],item['original_operator'],item['original_scope'],
            json.dumps(item['original_conditions'],ensure_ascii=False) if item['original_conditions'] is not None else None,
            '|'.join(item['original_evidence_ids']),item['document_correspondence'],
            '|'.join(item['chunk_match_types']),'; '.join(item['normalization_issues']),item['review_priority'],
            'Pendiente',None,None,None,None,None]])
    evs=wb.create_sheet('Evidencias')
    ev_headers=['ID evidencia','ID celda original asociado','ID convocatoria','Campo original','Campo actual','Incluido en silver','Documento / SHA',
        'Página o localizador','Cita literal original completa','Texto localizado','Correspondencia literal','Contexto estructural',
        'Chunks relacionados','Occurrences relacionadas','Pertinencia validada','Suficiencia validada',
        'Observaciones','Enlace al documento']
    evs.append(ev_headers)
    for item in evidence_rows:
        link=item.get('document_path_local')
        row=[item['evidence_id'],'|'.join(item['annotation_ids']),item['call_id'],item['field'],
            item['target_field_id'],item['included_in_silver'],
            item['document_sha256'] or item['document_id_original'],json.dumps(item['original_locator'],ensure_ascii=False),
            item['original_text'],item['localized_text'],item['literal_match_status'],
            json.dumps([location.get('section_hierarchy') for location in item['chunk_locations']
                        if location.get('section_hierarchy')],ensure_ascii=False),
            '|'.join(item['chunk_ids']),'|'.join(item['chunk_occurrence_ids']),None,None,None,link]
        evs.append([excel_value(value) for value in row])
        if link:
            cell=evs.cell(evs.max_row,18); cell.hyperlink=Path(link).as_uri(); cell.style='Hyperlink'
    fm=wb.create_sheet('Correspondencia campos')
    fm_headers=['ID original','Observado en auditoría','ID actual','Definición original','Definición actual','Tipo original','Tipo actual',
        'Cardinalidad original','Cardinalidad actual','Unidad original','Unidad actual','Ámbito y semántica',
        'Compatibilidad','Diferencias','Revisión humana']
    fm.append(fm_headers)
    for item in field_mapping['rows']:
        fm.append([item['original_field_id'],item['observed_in_audit'],item['current_field_id'],item['original_definition'],
            item['current_definition'],item['original_type'],item['current_type'],item['original_cardinality'],
            item['current_cardinality'],item['original_unit'],item['current_unit'],
            json.dumps(item['scope'],ensure_ascii=False),item['compatibility'],
            '; '.join(item['differences']),item['human_review_required']])
    inc=wb.create_sheet('Incidencias')
    inc.append(['Convocatoria','Campo','Tipo','Severidad','Evidencias','Descripción','Acción requerida'])
    for item in incidents:
        inc.append([item['call_id'],item['field'],item['type'],item['severity'],
            '|'.join(item['evidence_ids']),item['description'],item['required_action']])
    for flag in source_qa_flags:
        inc.append([flag['topic_id'],flag['field'],'qa_flag_original','media',flag['id'],flag['finding'],
                    'Contrastar localizador, unidad y contexto; flag original preservado.'])
    instructions=wb.create_sheet('Instrucciones')
    guidance=[
        ['Revisión humana de EXP-001-PREP'],
        ['1. Localice la anotación por ID estable, convocatoria y campo.'],
        ['2. Compruebe primero la identidad del documento, hash, captura, página y cita original.'],
        ['3. Valide por separado pertinencia y suficiencia; una coincidencia literal no demuestra respaldo semántico.'],
        ['4. Elija una decisión humana. “Confirmado” puede confirmar una anotación ambigua o insuficiente; no obliga a estado extracted.'],
        ['5. Registre estado y valor validados por separado. No sobrescriba columnas originales.'],
        ['6. Para ausencia: not_stated, not_found, insufficient_evidence, not_applicable y not_assessed no son equivalentes.'],
        ['7. Para reglas generales, compruebe la aplicabilidad de la regla al topic y todas las excepciones.'],
        ['8. Una prioridad baja ordena trabajo; no equivale a validación.'],
        ['Decisiones permitidas: '+', '.join(REVIEW_DECISIONS)],
        ['Los enlaces locales pueden dejar de funcionar al mover el repositorio. No hay macros.'],
    ]
    for row in guidance: instructions.append(row)
    # Differentiated original/editable areas, filters, frozen headers, readable widths.
    header_fill=PatternFill('solid',fgColor='244062')
    original_fill=PatternFill('solid',fgColor='EAF0F6')
    editable_fill=PatternFill('solid',fgColor='FFF2CC')
    for sheet in wb.worksheets:
        sheet.freeze_panes='A2'; sheet.auto_filter.ref=sheet.dimensions
        sheet.row_dimensions[1].height=32
        for cell in sheet[1]:
            cell.fill=header_fill; cell.font=Font(color='FFFFFF',bold=True); cell.alignment=Alignment(wrap_text=True,vertical='center')
        for row in sheet.iter_rows(min_row=2):
            for cell in row: cell.alignment=Alignment(wrap_text=True,vertical='top')
        for col in sheet.columns:
            letter=col[0].column_letter
            max_len=min(55,max(12,max((len(str(c.value or '')) for c in col[:120]),default=12)))
            sheet.column_dimensions[letter].width=max_len
    for col in range(1,len(ann_headers)+1):
        fill=editable_fill if col>=19 else original_fill
        for row in range(2,ann.max_row+1): ann.cell(row,col).fill=fill
    for col in (15,16):
        for row in range(2,evs.max_row+1): evs.cell(row,col).fill=editable_fill
    decision_validation=DataValidation(type='list',formula1='"'+','.join(REVIEW_DECISIONS)+'"',allow_blank=False)
    ann.add_data_validation(decision_validation); decision_validation.add(f'S{2}:S{ann.max_row}')
    state_validation=DataValidation(type='list',formula1='"'+','.join(SEMANTIC_STATES)+'"',allow_blank=True)
    ann.add_data_validation(state_validation); state_validation.add(f'T{2}:T{ann.max_row}')
    evidence_validation=DataValidation(type='list',formula1='"Pendiente,Sí,No"',allow_blank=True)
    evs.add_data_validation(evidence_validation); evidence_validation.add(f'O{2}:P{evs.max_row}')
    path.parent.mkdir(parents=True,exist_ok=True)
    wb.save(path)
    buffer=BytesIO()
    with zipfile.ZipFile(path,'r') as source, zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as target:
        for name in sorted(source.namelist()):
            info=zipfile.ZipInfo(name,date_time=(2026,12,4,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=0o600 << 16
            data=source.read(name)
            if name=='docProps/core.xml':
                data=re.sub(rb'(<dcterms:modified[^>]*>).*?(</dcterms:modified>)',
                    rb'\g<1>2026-12-04T00:00:00Z\g<2>',data)
            target.writestr(info,data,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    path.write_bytes(buffer.getvalue())


def validate_field_summary(audit: dict) -> dict[str,bool]:
    by_field: dict[str,list[dict]]=defaultdict(list)
    for row in audit['coverage']:
        by_field[row['field']].append(row)
    summary={row['field']:row for row in audit['field_summary']}
    checks={'field_sets_match':set(summary)==set(by_field)}
    count_columns=['json_explicit','json_nested','document_explicit','document_general','derived',
        'not_stated','not_applicable','ambiguous','conflicting','not_assessed']
    for field,rows in by_field.items():
        source=summary.get(field,{})
        token_counts=Counter(token for row in rows for token in row['status'].split('|'))
        expected={'selected':len(rows),'assessed':sum(row['status']!='not_assessed' for row in rows),
            **{column:token_counts[column] for column in count_columns}}
        for column,value in expected.items():
            checks[f'{field}:{column}']=int(source.get(column,-1))==value
    return checks


def build_quality(audit: dict, annotations: list[dict], corpus_rows: list[dict],
                  evidence_mapping: list[dict], incidents: list[dict],
                  corpus_unchanged: bool) -> dict:
    pair_keys=[(x['call_id'],x['current_field_id']) for x in annotations]
    evidence_ids=[x['id'] for x in audit['evidence']]
    mapped_ids=[x['evidence_id'] for x in evidence_mapping]
    referenced={eid for a in annotations for eid in a['original_evidence_ids']}
    original_evidence=set(evidence_ids)
    original_values={(r['identifier'],r['field']):r['value'] for r in audit['coverage']}
    original_states={(r['identifier'],r['field']):r['status'] for r in audit['coverage']}
    original_quotes={r['id']:r['quote'] for r in audit['evidence']}
    original_pairs={(r['identifier'],r['field']) for r in audit['coverage']}
    audit_evidence={(r['topic_id'],r['field'],r['id']) for r in audit['evidence']}
    local_hashes_valid=all(not row['document_available_by_hash'] or
        (row['document_path_local'] and sha256_file(Path(row['document_path_local']))==row['document_sha256'])
        for row in evidence_mapping)
    chunk_references_valid=all(set(row['chunk_ids'])=={loc['chunk_id'] for loc in row['chunk_locations']}
        and set(row['chunk_occurrence_ids']) <= {oid for loc in row['chunk_locations'] for oid in loc['occurrence_ids']}
        for row in evidence_mapping)
    field_summary_checks=validate_field_summary(audit)
    source_quality=audit['quality']
    source_quality_checks={
        'cells':source_quality.get('cells')==len(audit['coverage']),
        'fields':source_quality.get('fields')==len({r['field'] for r in audit['coverage']}),
        'evidence':source_quality.get('evidence')==len(audit['evidence']),
        'eligibility_groups':source_quality.get('eligibility_groups')==len(audit['rules']),
        'unassessed':source_quality.get('unassessed')==sum(r['status']=='not_assessed' for r in audit['coverage']),
        'not_stated':source_quality.get('not_stated')==sum('not_stated' in r['status'].split('|') for r in audit['coverage']),
        'source_unit_flags':source_quality.get('source_unit_flags')==len(audit['qa_flags']),
        'pilot_fields':source_quality.get('pilot_fields')==len(audit['pilot_comparison']),
        'literal_claim_reconciles_count_only':source_quality.get('literal_locators_verified')==len(audit['evidence']),
    }
    checks={
        'annotation_ids_unique':len({x['annotation_id'] for x in annotations})==len(annotations),
        'call_field_pairs_unique':len(set(pair_keys))==len(pair_keys),
        'all_calls_have_target_fields':len(annotations)==len(audit['inventory'])*len(TARGET_FIELDS),
        'evidence_ids_unique':len(original_evidence)==len(audit['evidence']),
        'evidence_mapping_one_to_one':len(mapped_ids)==len(audit['evidence']) and len(set(mapped_ids))==len(mapped_ids),
        'all_annotation_evidence_references_resolve':referenced <= original_evidence,
        'evidence_original_annotation_links_resolve':all((row['call_id'],row['field'],row['evidence_id']) in audit_evidence
            and (row['call_id'],row['field']) in original_pairs for row in evidence_mapping),
        'all_evidence_call_ids_resolve':all(x['topic_id'] in {r['identifier'] for r in audit['inventory']} for x in audit['evidence']),
        'original_values_preserved':all(x['original_value']==original_values[(x['call_id'],x['original_field_id'])] for x in annotations),
        'original_states_preserved':all(x['original_annotation_status']==original_states[(x['call_id'],x['original_field_id'])] for x in annotations),
        'original_quotes_preserved':all(x['original_text']==original_quotes[x['evidence_id']] for x in evidence_mapping),
        'available_document_hashes_verified':local_hashes_valid,
        'evidence_chunk_references_resolve':chunk_references_valid,
        'corpus_inputs_unchanged_during_preparation':corpus_unchanged,
        'source_field_summary_matches_cells':all(field_summary_checks.values()),
        'source_quality_counts_reconcile':all(source_quality_checks.values()),
        'no_human_decisions_invented':all(x['review_state']=='Pendiente' and x['validated_state'] is None and x['validated_value'] is None and x['validated_evidence_ids'] is None for x in annotations),
        'all_corpus_call_rows_unique':len({x['call_id'] for x in corpus_rows})==len(corpus_rows),
        'incident_rows_have_description':all(bool(x['description']) for x in incidents),
    }
    distributions=Counter(a['original_annotation_status'] for a in annotations)
    ev_counts=Counter(x['match_type'] for x in evidence_mapping)
    call_matches=Counter(x['document_correspondence'] for x in corpus_rows)
    if not all(checks.values()):
        raise AssertionError({k:v for k,v in checks.items() if not v})
    return {'schema_version':'exp-001-quality-checks-v1','checks':checks,'all_passed':True,
        'counts':{'calls':len(corpus_rows),'current_fields':len(TARGET_FIELDS),'annotations':len(annotations),
            'original_evidence':len(audit['evidence']),'annotation_evidence_references':len(referenced),
            'evidence_mapping_rows':len(evidence_mapping),'incidents':len(incidents)},
        'annotation_status_distribution':dict(sorted(distributions.items())),
        'corpus_call_distribution':dict(sorted(call_matches.items())),
        'evidence_match_distribution':dict(sorted(ev_counts.items())),
        'source_field_summary_checks':field_summary_checks,
        'source_quality_claim_reconciliation':source_quality_checks,
        'limitations':['La integridad literal se contrasta con representaciones/chunks indexados, no con relectura independiente de PDF.',
            'No se afirma suficiencia semántica; todos los registros formales permanecen pendientes de revisión humana.']}


def make_metrics(annotations: list[dict], evidence_mapping: list[dict], corpus_rows: list[dict]) -> dict:
    literal_status=Counter(x['literal_match_status'] for x in evidence_mapping)
    return {'schema_version':'exp-001-prep-metrics-v1','calls':len(corpus_rows),
        'current_fields':len(TARGET_FIELDS),'annotation_pairs':len(annotations),
        'annotations_with_source_value':sum(a['original_annotation_status'] not in {'not_assessed','not_stated'} for a in annotations),
        'annotations_by_original_status':dict(sorted(Counter(a['original_annotation_status'] for a in annotations).items())),
        'annotations_by_priority':dict(sorted(Counter(a['review_priority'] for a in annotations).items())),
        'potential_aptitude':{
            'retrieval_records':sum(a['use_for_retrieval_candidate'] for a in annotations),
            'selection_records':sum(a['use_for_selection_candidate'] for a in annotations),
            'preliminary_extraction_records':sum(a['use_for_extraction_preliminary'] for a in annotations),
            'formal_after_human_review_records':sum(a['use_formal_after_human_review'] for a in annotations),
            'verification_records':sum(a['use_for_verification_candidate'] for a in annotations)},
        'document_call_coverage':dict(sorted(Counter(x['document_correspondence'] for x in corpus_rows).items())),
        'evidence_mapping':dict(sorted(Counter(x['match_type'] for x in evidence_mapping).items())),
        'evidences_with_literal_text_located':sum(x['literal_match_status'] in {'exact','normalized_conservative'} or 'identity_unconfirmed' in x['literal_match_status'] for x in evidence_mapping),
        'evidences_with_linked_chunks':sum(bool(x['chunk_ids']) for x in evidence_mapping),
        'evidences_with_hash_confirmed_chunks':sum(x['document_available_by_hash'] and
            x['match_type'] in {'exact_chunk_match','normalized_chunk_match','multiple_chunk_match'} for x in evidence_mapping),
        'review_state_distribution':dict(Counter(a['review_state'] for a in annotations)),
        'human_review_required':sum(a['review_state']=='Pendiente' for a in annotations),
        'literal_match_status_distribution':dict(sorted(literal_status.items())),
        'target_field_compatibility_distribution':dict(sorted(Counter(
            FIELD_CLASSIFICATIONS[field][0] for field in TARGET_FIELDS).items())),
        'review_effort_estimate_hours':{'pilot_min':5,'pilot_max':9,'all_pairs_min':40,'all_pairs_max':80,
            'assumption':'4–8 minutos por par campo-convocatoria; piloto incluye contraste de evidencias. Estimación inicial a recalibrar tras el piloto; no incluye arbitraje.'}}


def render_report(audit: dict, metrics: dict, quality: dict, pilot: dict, manifest: dict) -> str:
    statuses=metrics['annotations_by_original_status']
    cm=metrics['document_call_coverage']; em=metrics['evidence_mapping']; aptitude=metrics['potential_aptitude']
    literal=metrics['literal_match_status_distribution']
    compatibility=metrics['target_field_compatibility_distribution']
    audit_fields={row['field'] for row in audit['coverage']}
    proposal_fields={row['field'] for row in audit['schema_proposal']['fields']}
    proposal_only=sorted(proposal_fields-audit_fields)
    pilot_lines='\n'.join(f"- `{x['call_id']}` — {x['selection_reason']} {'[uso previo: '+', '.join(x['development_experiments'])+']' if x['development_case_warning'] else ''}" for x in pilot['cases'])
    return f'''# EXP-001-PREP — Preparación del conjunto de referencia\n\n## A. Resumen ejecutivo\n\nSe ha preparado un silver standard candidato de **{metrics['annotation_pairs']} pares convocatoria-campo** (60 convocatorias × 10 campos), conservando el material original de Astra sin validarlo como gold standard. La auditoría y el corpus operativo tienen cobertura limitada y capturas no identificables entre sí. Las decisiones humanas están pendientes. **Decisión: CONDITIONAL GO para iniciar la revisión humana piloto**, condicionada a tratar las seis convocatorias como propuesta provisional, no como muestra formal, y a validar manualmente identidad documental, ámbito y suficiencia de evidencia.\n\n## B. Inventario original\n\n`audit_v2.zip` contiene {len(audit['archive_files'])} ficheros: CSV derivados, README, scripts de auditoría/calidad/piloto, propuesta de esquema, revisión semántica y `quality.json`. El ZIP no incluye los PDF ni la captura original que describe el README. SHA-256: `{manifest['audit_zip_sha256']}`. Recuento recalculado: {len(audit['inventory'])} IDs únicos, {len(audit['coverage'])} filas de cobertura, {len(audit['evidence'])} evidencias, {len(audit['sections'])} secciones, {len(audit['rules'])} grupos de reglas y {len(audit['qa_flags'])} flags QA. `quality.json` declara 2.040 celdas, 34 campos, 1.847 evidencias, 445 `not_stated` y 189 `not_assessed`; los conteos de entrada se recalcularon independientemente. Su cifra de 1.847 localizadores literales solo reconcilia numéricamente con las filas: no pudo verificarse de nuevo frente a los originales ausentes.\n\n## C. Correspondencia de campos\n\nEl mapping cubre {len(audit_fields)} campos con registros en la auditoría y {len(proposal_only)} campos adicionales definidos solo en la propuesta de esquema (`{', '.join(proposal_only)}`). Estos últimos son controles/procedencia y no campos anotados en `field_coverage`. Se comparan los campos de auditoría frente a los diez activos. Presupuesto total/topic, contribución esperada/límite vinculante, tasas/modelo, participante/beneficiario y ubicación/país no se colapsan por nombre. Los diez campos objetivo requieren revisión semántica; compatibilidad: `{json.dumps(compatibility,ensure_ascii=False)}`. Las contribuciones esperadas quedan fuera de `min_grant`/`max_grant`.\n\n## D. Cobertura de anotaciones\n\nDistribución de estados/procedencias originales en los 600 pares: `{json.dumps(statuses,ensure_ascii=False)}`. Los rótulos son los del auditado; varios expresan procedencia (`document_general`, `json_nested`) y no estado semántico. Se conservó `not_stated` separado de ausencia del corpus y de campo no evaluado.\n\n## E. Correspondencia con el corpus\n\nConvocatorias localizadas por ID exacto en el corpus: {cm.get('exact_by_identity_and_hash',0)+cm.get('possible_unconfirmed',0)} de 60 auditadas (distribución documental: `{json.dumps(cm,ensure_ascii=False)}`). Los IDs presentes son los tres topics SEDIA del piloto FARM2FORK-03, FARM2FORK-09 y NATURE-2027-03-01. En estos hay dos capturas locales por topic; el auditado no proporciona capture_id. El índice RAG contiene chunks, FTS5 y un perfil vectorial existente; no se recalcularon embeddings.\n\n## F. Correspondencia de evidencias\n\nSe procesaron {len(audit['evidence'])} evidencias sin usar ranking de recuperadores. Distribución de clasificación: `{json.dumps(em,ensure_ascii=False)}`. Hay {metrics["evidences_with_linked_chunks"]} evidencias con algún candidato a chunk; solo {metrics["evidences_with_hash_confirmed_chunks"]} tienen respaldo de hash documental y coincidencia de chunk exacta/normalizada. Las coincidencias parciales y aproximadas son candidatos diagnósticos, no citas confirmadas. Literalidad local: `{json.dumps(literal,ensure_ascii=False)}`. Para PDF se restringió por SHA-256 del documento; los hashes coincidentes localizan el binario exacto, pero no demuestran identidad de captura. Para referencias JSON sin hash se permite localizar texto candidato por convocatoria, clasificado como identidad no confirmada. La búsqueda de texto es literal o normalización conservadora NFC/HTML/espacios. Ninguna coincidencia demuestra pertinencia o suficiencia semántica.\n\n## G. Aptitud experimental\n\nRegistros candidatos según indicadores observables (no validación): recuperación {aptitude['retrieval_records']}; selección {aptitude['selection_records']}; extracción preliminar {aptitude['preliminary_extraction_records']}; verificación {aptitude['verification_records']}; aptitud formal tras revisión humana: {aptitude['formal_after_human_review_records']}. La preparación no ejecuta experimentos.\n\n## H. Incidencias y limitaciones\n\n- El ZIP carece de los PDF/objetos y de la captura original descritos en su README.\n- Para tres convocatorias hay coincidencias de ID y hashes de algunos PDF; su captura temporal original no es recuperable desde el ZIP.\n- La auditoría contiene adquisiciones previas parciales/sin coincidencia: {dict(Counter(x['record_class'] for x in audit['inventory']))}.\n- Hay {len(audit['qa_flags'])} flags originales de unidades/moneda; se conservaron. Las reglas generales, negativas `not_stated`, ámbitos, contribuciones orientativas y extensas reglas de elegibilidad requieren revisión.\n- Aptitud formal actual: cero; todas las decisiones parten como Pendiente.\n\n## I. Muestra piloto\n\n{pilot_lines}\n\nLa propuesta maximiza diversidad de año/programa, complejidad de reglas, estados de adquisición y cobertura local. FARM2FORK-03 se utilizó en EXP-000 y FARM2FORK-03/09 y NATURE-2027-03-01 aparecen en RAG-004; se marcan como casos diagnósticos de desarrollo y no como observaciones independientes formales. La selección no es definitiva. Esfuerzo estimado: 5–9 horas para el piloto de 60 pares y 40–80 horas para los 600 pares, a 4–8 minutos por par y sin arbitraje adicional; se recalibrará con el tiempo observado en el piloto.\n\n## J. Próximos pasos\n\nRevisar primero hashes/capturas/localizadores y después pertinencia, suficiencia, ámbito, sujeto y excepciones. Registrar decisión humana, estado semántico, valor y evidencias validadas en columnas separadas. Acordar la muestra piloto; no iniciar EXP-001 hasta aprobar estas anotaciones.\n'''


def run(archive: Path, corpus_dir: Path, output_dir: Path, repo_root: Path) -> None:
    archive=archive.resolve(); corpus_dir=corpus_dir.resolve(); output_dir=output_dir.resolve(); repo_root=repo_root.resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        marker=output_dir/'.exp001-prep-incomplete'
        if marker.is_file():
            shutil.rmtree(output_dir)
        else:
            raise FileExistsError(f'No se sobrescribe un directorio con contenido: {output_dir}')
    audit=load_audit(archive)
    catalog_path=repo_root/'src/public_grants/data/extraction-fields-v2.json'
    catalog=json.loads(catalog_path.read_text(encoding='utf-8'))
    if [row['id'] for row in catalog['fields']] != TARGET_FIELDS:
        raise ValueError('El catálogo activo no coincide con los diez campos esperados; actualizar mapping conscientemente.')
    if len({r['identifier'] for r in audit['inventory']}) != len(audit['inventory']):
        raise ValueError('IDs de convocatoria duplicados en el inventario.')
    coverage_keys=[(r['identifier'],r['field']) for r in audit['coverage']]
    if len(coverage_keys)!=len(set(coverage_keys)):
        raise ValueError('Pares convocatoria-campo duplicados en field_coverage.')
    source_fields={item['field'] for item in audit['coverage']}
    expected_coverage={(row['identifier'],field) for row in audit['inventory'] for field in source_fields}
    if set(coverage_keys)!=expected_coverage:
        raise ValueError('field_coverage no contiene una matriz completa convocatoria-campo.')
    by_id={e['id']:e for e in audit['evidence']}
    if len(by_id)!=len(audit['evidence']): raise ValueError('IDs de evidencia duplicados.')
    for row in audit['coverage']:
        ids=row['evidence'].split('|') if row['evidence'] else []
        if len(ids)!=len(set(ids)): raise ValueError(f"Evidencias duplicadas en {row['identifier']}/{row['field']}")
        for eid in ids:
            if eid not in by_id: raise ValueError(f'Referencia de evidencia huérfana: {eid}')
            if (by_id[eid]['topic_id'],by_id[eid]['field'])!=(row['identifier'],row['field']):
                raise ValueError(f'Campo/convocatoria inconsistente en evidencia {eid}')
    cdb,rdb,edb=open_corpus(corpus_dir)
    try:
        snapshot=corpus_snapshot(corpus_dir,cdb,rdb,edb)
        corpus_rows,corpus_index=build_corpus_mapping(audit,cdb,rdb,edb,corpus_dir)
        chunks,sha_paths=load_indexed_chunks(corpus_dir,rdb,set(corpus_index))
        evidence_mapping=build_evidence_mapping(audit,corpus_dir,rdb,chunks,corpus_index)
    finally:
        cdb.close(); rdb.close(); edb.close()
    field_mapping=build_field_mapping(audit['schema_proposal'],catalog)
    observed_fields={row['field'] for row in audit['coverage']}
    for row in field_mapping['rows']:
        row['observed_in_audit']=row['original_field_id'] in observed_fields
    field_mapping['observed_audit_fields']=sorted(observed_fields)
    field_mapping['proposal_only_fields']=sorted({row['original_field_id'] for row in field_mapping['rows']}-observed_fields)
    status_mapping=build_status_mapping(audit['coverage'])
    annotations,incidents=build_annotations(audit,field_mapping,catalog,corpus_index,evidence_mapping)
    for flag in audit['qa_flags']:
        incidents.append({'call_id':flag['topic_id'],'field':flag['field'],'type':'qa_flag_original',
            'severity':'medium','evidence_ids':[flag['id']],'description':flag['finding'],
            'required_action':'Contrastar la cita, unidad y ámbito; conservar el flag original.'})
    exp000=repo_root/'reports/exp-000/experiment-manifest.json'
    pilot=select_pilot(audit,annotations,corpus_index,exp000)
    corpus_unchanged=all((corpus_dir/path).is_file() and sha256_file(corpus_dir/path)==expected
        for path,expected in snapshot['hashes'].items())
    quality=build_quality(audit,annotations,corpus_rows,evidence_mapping,incidents,corpus_unchanged)
    metrics=make_metrics(annotations,evidence_mapping,corpus_rows)
    status='clean' if not subprocess.run(['git','status','--porcelain'],cwd=repo_root,capture_output=True,text=True).stdout.strip() else 'dirty'
    try:
        git_commit=subprocess.run(['git','rev-parse','HEAD'],cwd=repo_root,capture_output=True,text=True,check=True).stdout.strip()
    except Exception: git_commit=None
    catalog_hash=sha256_file(catalog_path)
    manifest={'schema_version':'exp-001-prep-manifest-v1','experiment_id':'EXP-001-PREP',
        'reference_commit':'d921e6c999057111270e0ebe78f57a93cd75eb29','actual_head_commit':git_commit,
        'repository_local_status_at_start':status,
        'audit_zip':str(archive.relative_to(repo_root) if archive.is_relative_to(repo_root) else archive),
        'audit_zip_sha256':sha256_file(archive),'audit_archive_file_count':len(audit['archive_files']),
        'audit_archive_inventory':audit['archive_files'],'audit_original_preserved':True,
        'catalog':{'path':str(catalog_path.relative_to(repo_root)),'schema_version':catalog['schema_version'],
            'version':catalog['version'],'sha256':catalog_hash,'field_ids':TARGET_FIELDS},
        'corpus_snapshot':snapshot,'corpus_mapping_capture_ids':sorted({x['capture_id'] for x in snapshot['captures']}),
        'scripts':{'prepare_reference.py':{'version':SCRIPT_VERSION,
            'sha256':sha256_file(Path(__file__).resolve())}},
        'input_schema_versions':{'audit':'audit_v2/exploratory EU v2','catalog':catalog['schema_version'],
            'corpus_index':'local SQLite schemas inspected read-only'},
        'text_matching':{'unicode':'NFC','html_entities':'html.unescape','whitespace':'split-and-join',
            'case_sensitive':True,'punctuation_removed':False,'approximate_similarity_used_as_proof':False,
            'chunk_window_max':5,'ranking_independent':True},
        'output_artifact_sha256':{},
        'limitations':['audit_v2.zip omite los PDF y datos originales de captura descritos en su README.',
            'No se ejecutaron scripts de auditoría empaquetados, LLM, adquisición, pipeline RAG ni embeddings.']}
    output_dir.mkdir(parents=True,exist_ok=False)
    (output_dir/'.exp001-prep-incomplete').write_text('Propiedad de prepare_reference.py; salida incompleta y regenerable.\n',encoding='utf-8')
    write_json(output_dir/'field_mapping.json',field_mapping)
    write_json(output_dir/'status_mapping.json',status_mapping)
    write_jsonl(output_dir/'corpus_mapping.jsonl',corpus_rows)
    write_jsonl(output_dir/'silver_standard.jsonl',annotations)
    write_jsonl(output_dir/'evidence_mapping.jsonl',evidence_mapping)
    write_json(output_dir/'pilot_selection.json',pilot)
    write_json(output_dir/'quality_checks.json',quality)
    write_json(output_dir/'metrics.json',metrics)
    make_workbook(output_dir/'manual_review.xlsx',metrics,annotations,evidence_mapping,field_mapping,
        incidents,corpus_dir,audit['qa_flags'])
    (output_dir/'REPRODUCE.md').write_text(f'''# Reproducción de EXP-001-PREP\n\nLa preparación es local, de solo lectura sobre el ZIP y el corpus. No invoca red, inferencias ni comandos RAG. Requiere Python y `openpyxl` disponible (versión comprobada: {__import__('openpyxl').__version__}).\n\n```sh\n.venv/bin/python scripts/exp_001_prep/prepare_reference.py \\\n  --zip audit_v2.zip --corpus corpus --output reports/exp-001-prep-repeat\n```\n\nEl directorio de salida debe ser inexistente o vacío; no se sobrescriben resultados anteriores. Compare hashes de todos los artefactos salvo el manifiesto, que registra el estado local al inicio. El script valida entradas, unicidad y relaciones entre convocatoria/campo/evidencia/documento/chunk antes de finalizar.\n''',encoding='utf-8')
    report=render_report(audit,metrics,quality,pilot,manifest)
    (output_dir/'REPORT.md').write_text(report,encoding='utf-8')
    manifest['output_artifact_sha256']={path.name:sha256_file(path) for path in sorted(output_dir.iterdir())
        if path.is_file() and path.name not in {'experiment-manifest.json','.exp001-prep-incomplete'}}
    write_json(output_dir/'experiment-manifest.json',manifest)
    (output_dir/'.exp001-prep-incomplete').unlink()


def main(argv: list[str] | None = None) -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zip',dest='archive',type=Path,required=True,help='Ruta al audit_v2.zip original')
    parser.add_argument('--corpus',type=Path,required=True,help='Ruta al corpus local')
    parser.add_argument('--output',type=Path,required=True,help='Directorio derivado de salida, nuevo o vacío')
    parser.add_argument('--repo-root',type=Path,default=Path(__file__).resolve().parents[2])
    args=parser.parse_args(argv)
    run(args.archive,args.corpus,args.output,args.repo_root)
    print(f'Preparación creada en {args.output.resolve()}')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
