"""Clasificación conservadora del ámbito de fragmentos para una convocatoria."""
from __future__ import annotations

from dataclasses import replace
import json
import re

from ..call_context import CallContext
from .retrieval import RetrievalQuery, RetrievalServices


APPLICABILITY_VERSION = 'call-applicability-v1'
_HORIZON_ID = re.compile(r'(?<![A-Z0-9])HORIZON(?:-[A-Z0-9]+){3,}(?![A-Z0-9])', re.I)
_GENERAL = re.compile(r'\b(general conditions|eligibility conditions|who can apply|general rules|general requirements)\b', re.I)


def _contains(text: str, identifier: str) -> bool:
    return bool(identifier and re.search(r'(?<![\w-])' + re.escape(identifier) + r'(?![\w-])',
        text, flags=re.I))


def _json_object_excerpt(text: str, identifier: str) -> str | None:
    """Devuelve el objeto JSON literal más pequeño que contiene el topic id."""
    decoder = json.JSONDecoder()
    offsets = [match.start() for match in re.finditer(re.escape(identifier), text, flags=re.I)]
    for offset in offsets:
        for start in range(offset, -1, -1):
            if text[start] != '{':
                continue
            try:
                value, end = decoder.raw_decode(text[start:])
            except (ValueError, TypeError):
                continue
            if end + start > offset and isinstance(value, dict):
                return text[start:start + end]
    for line in text.splitlines():
        if _contains(line, identifier) and '|' in line:
            return line.strip()
    return None


def classify_applicability(hit, context: CallContext) -> dict:
    value=lambda key,default=None:(hit.get(key,default) if isinstance(hit,dict) else getattr(hit,key,default))
    text = value('text') or ''
    locator=value('locator') or {}
    structure = ' '.join(filter(None, [value('context_text'),
        ' '.join(str(item) for item in locator.get('section_hierarchy', [])),
        str(locator.get('section') or '')]))
    primary_ids=tuple(dict.fromkeys(x for x in (context.topic_id,context.identifier) if x))
    target_ids=tuple(dict.fromkeys(x for x in (*primary_ids,*context.alternate_ids) if x))
    target_matches = [identifier for identifier in target_ids
        if _contains(text, identifier) or _contains(structure, identifier)]
    primary_matches = [identifier for identifier in primary_ids
        if _contains(text,identifier) or _contains(structure,identifier)]
    parent_matches = [context.parent_call_id] if context.parent_call_id and (
        _contains(text, context.parent_call_id) or _contains(structure, context.parent_call_id)) else []
    other_ids = sorted({item.upper() for item in _HORIZON_ID.findall(text + ' ' + structure)
        if item.upper() not in set(x.upper() for x in target_ids)
        and (not context.parent_call_id or item.upper() != context.parent_call_id.upper())})
    excerpt = None
    basis = []
    if target_matches and not primary_matches:
        classification='unknown'
        basis.append('solo coincide un identificador alternativo; no demuestra aplicabilidad del contenido')
    elif target_matches:
        if other_ids:
            excerpt = _json_object_excerpt(text, target_matches[0])
            if excerpt:
                basis.append('extracto estructural literal que contiene la fila/objeto del topic objetivo')
                classification = 'target_specific'
            else:
                classification = 'mixed_scope'
                basis.append('el fragmento mezcla el topic objetivo con otros identificadores Horizon')
        else:
            classification = 'target_specific'
            basis.append('identificador exacto del topic en contenido o estructura del fragmento')
    elif other_ids:
        hierarchy_starts_with_identifier = any(
            _contains(line, other_ids[0]) and line.strip().upper().startswith(other_ids[0])
            for line in structure.split(' > '))
        if hierarchy_starts_with_identifier or (value('block_type') in {'table','table_row','table-cell'} and len(other_ids) == 1):
            classification = 'other_topic_specific'
            basis.append('identificador de otro topic en encabezado estructural o fila tabular')
        else:
            classification = 'unknown'
            basis.append('mención a otra convocatoria sin pertenencia estructural inequívoca')
    elif parent_matches:
        classification = 'general_or_parent_call'
        basis.append('identificador de la call superior; no identifica por sí solo el topic')
    elif _GENERAL.search(structure):
        classification = 'general_conditions'
        basis.append('encabezado estructural de condiciones generales')
    else:
        classification = 'unknown'
        basis.append('no hay identidad de topic ni ámbito estructural suficiente')
    return {'version': APPLICABILITY_VERSION, 'classification': classification,
        'target_matches': target_matches, 'parent_matches': parent_matches,
        'other_topic_ids': other_ids, 'basis': basis, 'excerpt_applied': bool(excerpt),
        'directly_applicable': classification == 'target_specific', 'excerpt': excerpt}


def prioritize_call_scope(result, index, query: RetrievalQuery):
    context = CallContext.from_mapping(query.call_context)
    if context is None:
        return result
    scope = query.scope
    clauses, params = RetrievalServices.filter_sql(scope)
    where_scope = (' AND ' + ' AND '.join(clauses)) if clauses else ''
    primary_ids=tuple(dict.fromkeys(x for x in (context.topic_id,context.identifier) if x))
    identity_ids = tuple(dict.fromkeys(x for x in (*primary_ids,
        *context.alternate_ids, context.parent_call_id) if x))
    exact_rows = []
    if identity_ids:
        identity_sql = ' OR '.join('(instr(lower(c.text),lower(?))>0 OR instr(lower(c.context_text),lower(?))>0 OR instr(lower(c.section_hierarchy_json),lower(?))>0 OR instr(lower(c.locator_json),lower(?))>0)' for _ in identity_ids)
        bind = []
        for identifier in identity_ids:
            bind.extend((identifier, identifier, identifier, identifier))
        sql = f'''SELECT c.*,d.language AS document_language FROM chunks c
            JOIN indexed_documents d ON d.document_id=c.indexed_document_id
            WHERE EXISTS (SELECT 1 FROM chunk_occurrences o WHERE o.chunk_id=c.chunk_id{where_scope})
            AND ({identity_sql}) ORDER BY c.chunk_id LIMIT ?'''
        with index.connect() as db:
            exact_rows = [dict(row) for row in db.execute(sql, [*params, *bind, max(query.top_k * 4, 40)])]
            occurrence_map = RetrievalServices.occurrences(db, exact_rows, scope, query)
        for row in exact_rows:
            row['score']=0.0
        exact_hits = RetrievalServices.build_hits(exact_rows, occurrence_map,
            score_order='identity_priority', retriever='call-identity-exact-v1')
    else:
        exact_hits = ()
    hits_by_id = {hit.chunk_id: hit for hit in result.hits}
    for hit in exact_hits:
        identity_text=' '.join((hit.text or '',hit.context_text or '',str(hit.locator or '')))
        matched_ids=[identifier for identifier in identity_ids if _contains(identity_text,identifier)]
        current = hits_by_id.get(hit.chunk_id)
        if current:
            details = {**current.retrieval_details,
                'identity_exact_match': True, 'identity_exact_matches':matched_ids,
                'identity_retriever': hit.retriever}
            hits_by_id[hit.chunk_id] = replace(current, retrieval_details=details)
        else:
            hits_by_id[hit.chunk_id] = replace(hit,retrieval_details={
                **hit.retrieval_details,'identity_exact_match':True,
                'identity_exact_matches':matched_ids})
    classified = []
    priority = {'target_specific':0, 'general_or_parent_call':1, 'general_conditions':1,
        'unknown':2, 'mixed_scope':3, 'other_topic_specific':4}
    for hit in hits_by_id.values():
        scope_info = classify_applicability(hit, context)
        details = {**hit.retrieval_details, 'call_applicability': {
            key:value for key,value in scope_info.items() if key != 'excerpt'}}
        updated = hit
        if scope_info['excerpt']:
            details['scope_excerpt'] = {'method':'literal_structural_row_v1',
                'parent_chunk_id':hit.chunk_id}
            updated = replace(updated, text=scope_info['excerpt'], retrieval_details=details)
        else:
            updated = replace(updated, retrieval_details=details)
        focused_identity_row=bool(scope_info.get('excerpt_applied'))
        classified.append((priority[scope_info['classification']], not focused_identity_row,
            hit.rank if hit.rank else 10**6, hit.chunk_id, updated, scope_info))
    classified.sort(key=lambda item:item[:4])
    selected = []
    seen = set()
    for _, _, _, _, hit, scope_info in classified:
        if scope_info['classification'] == 'other_topic_specific':
            continue
        if hit.chunk_id in seen:
            continue
        seen.add(hit.chunk_id)
        selected.append(replace(hit, rank=len(selected)+1))
        if len(selected) >= query.top_k:
            break
    configuration = {**result.configuration,
        'call_context':context.to_dict(), 'applicability_version':APPLICABILITY_VERSION,
        'identity_retrieval':{'method':'exact_text_structure_locator_v1',
            'identifiers':list(identity_ids),'candidates_found':len(exact_hits),
            'scope':scope.__dict__}}
    return replace(result, hits=tuple(selected), configuration=configuration)
