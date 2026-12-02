"""Métricas pequeñas para juicios de evidencia versionados y revisables."""
from __future__ import annotations

import math


def _norm(value):
    return ' '.join(str(value or '').casefold().split())


def annotation_covers_hit(annotation, hit):
    """Correspondencia auditable por documento/hash/localizador/texto, no por página sola."""
    if annotation.get('document_id') and annotation['document_id'] != hit.document_id:
        return False
    expected_hash = annotation.get('representation_sha256') or annotation.get('artifact_sha256')
    if expected_hash and expected_hash != hit.representation_sha256:
        return False
    loc = annotation.get('locator') or {}
    hit_loc = hit.locator or {}
    refs = set(hit_loc.get('source_refs') or ())
    if loc.get('source_ref') and loc['source_ref'] not in refs:
        return False
    if loc.get('path') and loc['path'] not in str(hit_loc):
        return False
    page_start = annotation.get('page_start')
    page_end = annotation.get('page_end', page_start)
    if page_start is not None:
        hit_start = hit.document_page_start
        hit_end = hit.document_page_end or hit_start
        if hit_start is None or hit_end is None or hit_end < page_start or hit_start > page_end:
            return False
    quote = _norm(annotation.get('reference_text'))
    if quote and quote not in _norm(hit.text):
        return False
    # At least one stable content locator is required. A shared document alone is too broad.
    return bool(loc.get('source_ref') or loc.get('path') or quote)


def evaluate_retrieval(rankings, annotations, *, ks=(5, 10, 20)):
    """Evalúa solo consultas validadas; conserva cobertura y candidatos sin juzgar."""
    annotations_by_query = {}
    for row in annotations:
        annotations_by_query.setdefault(row['query_id'], row)
    per_query = {}
    aggregate = {int(k): {'queries': 0, 'recall_values': [], 'precision_values': [],
                          'hit_values': [], 'mrr_values': [], 'ndcg_values': [],
                          'judgment_coverage_values': [], 'multiple_evidence_values': []}
                 for k in ks}
    excluded = {'pending_or_proposed': 0, 'no_positive_evidence': 0}
    for query_id, hits in rankings.items():
        annotation = annotations_by_query.get(query_id)
        if not annotation or annotation.get('annotation_status') != 'human_validated':
            excluded['pending_or_proposed'] += 1
            continue
        units = [item for item in annotation.get('evidence_annotations', [])
                 if item.get('annotation_status', 'human_validated') == 'human_validated'
                 and int(item.get('relevance', 0)) > 0]
        if not units:
            excluded['no_positive_evidence'] += 1
            continue
        matched_relevance = []
        for hit in hits:
            relevances = [int(item.get('relevance', 0)) for item in units
                          if annotation_covers_hit(item, hit)]
            matched_relevance.append(max(relevances, default=0))
        judged_ids = set(annotation.get('judged_chunk_ids') or ())
        per_query[query_id] = {}
        for k in ks:
            k = int(k)
            gains = matched_relevance[:k]
            found = set()
            for unit_index, unit in enumerate(units):
                if any(annotation_covers_hit(unit, hit) for hit in hits[:k]):
                    found.add(unit_index)
            recall = len(found) / len(units)
            judged = [i for i, hit in enumerate(hits[:k]) if hit.chunk_id in judged_ids]
            relevant_judged = sum(matched_relevance[i] > 0 for i in judged)
            precision = relevant_judged / len(judged) if judged else None
            returned = min(k, len(hits))
            coverage = len(judged) / returned if returned else 0.0
            first = next((i + 1 for i, value in enumerate(matched_relevance[:k]) if value > 0), None)
            mrr = 1 / first if first else 0.0
            dcg = sum((2 ** value - 1) / math.log2(i + 2)
                      for i, value in enumerate(gains))
            ideal = sorted((int(item.get('relevance', 0)) for item in units), reverse=True)[:k]
            idcg = sum((2 ** value - 1) / math.log2(i + 2)
                       for i, value in enumerate(ideal))
            ndcg = dcg / idcg if idcg else None
            required = [i for i, item in enumerate(units) if item.get('required', False)]
            multi = (all(i in found for i in required) if required else None)
            per_query[query_id][str(k)] = {'recall_known_evidence': recall,
                'precision_judged_only': precision, 'judgment_coverage': coverage,
                'hit_rate': float(bool(found)), 'mrr': mrr, 'ndcg': ndcg,
                'all_required_evidence_recovered': multi,
                'known_evidence_units': len(units), 'judged_candidates': len(judged),
                'returned_candidates': returned}
            slot = aggregate[k]
            slot['queries'] += 1
            slot['recall_values'].append(recall); slot['hit_values'].append(float(bool(found)))
            slot['mrr_values'].append(mrr); slot['judgment_coverage_values'].append(coverage)
            if precision is not None: slot['precision_values'].append(precision)
            if ndcg is not None: slot['ndcg_values'].append(ndcg)
            if multi is not None: slot['multiple_evidence_values'].append(float(multi))
    summary = {}
    for k, values in aggregate.items():
        summary[str(k)] = {'validated_queries': values['queries'],
            'recall_known_evidence': _mean(values['recall_values']),
            'precision_judged_only': _mean(values['precision_values']),
            'hit_rate': _mean(values['hit_values']), 'mrr': _mean(values['mrr_values']),
            'ndcg': _mean(values['ndcg_values']),
            'judgment_coverage': _mean(values['judgment_coverage_values']),
            'multiple_evidence_coverage': _mean(values['multiple_evidence_values'])}
    return {'status': 'preliminary' if excluded['pending_or_proposed'] or excluded['no_positive_evidence'] else 'human_validated',
            'per_query': per_query, 'summary': summary,
            'excluded_queries': excluded,
            'precision_policy': 'Precision usa solo candidatos incluidos en judged_chunk_ids; no juzgados no se tratan como negativos.',
            'recall_policy': 'Recall cubre solo unidades de evidencia positivas conocidas y validadas; no implica exhaustividad documental.'}


def _mean(values):
    return sum(values) / len(values) if values else None
