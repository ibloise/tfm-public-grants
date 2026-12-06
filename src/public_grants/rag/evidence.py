"""Selección determinista de evidencias, bundles serializables y renderer."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import uuid


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _sha(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


class TokenEstimator:
    """Estimador reproducible orientativo: ceil(bytes UTF-8 / 4). No sustituye tokenizer LLM."""
    version = 'utf8-bytes-div-4-v1'

    def count(self, text: str) -> int:
        return math.ceil(len(text.encode('utf-8')) / 4)


@dataclass(frozen=True)
class EvidenceSelectionConfig:
    max_evidence: int = 12
    token_budget: int = 4000
    strategy: str = 'ranked-budget-v1'
    duplicate_policy: str = 'normalized-text-v1'
    document_limit: int | None = None
    version: str = 'evidence-selection-v1'
    def __post_init__(self):
        if self.max_evidence < 1 or self.token_budget < 1:
            raise ValueError('max_evidence y token_budget deben ser positivos')
        if self.strategy != 'ranked-budget-v1' or self.duplicate_policy != 'normalized-text-v1':
            raise ValueError('Estrategia de selección no soportada')
        if self.document_limit is not None and self.document_limit < 1:
            raise ValueError('document_limit debe ser positivo')


class EvidenceBundle:
    """Artefacto histórico autosuficiente; no se actualiza al cambiar el catálogo."""
    SCHEMA_VERSION = 'evidence-bundle-v1'

    def __init__(self, data):
        self.data = data
        self.validate()

    def validate(self):
        if self.data.get('schema_version') != self.SCHEMA_VERSION:
            raise ValueError('Versión de esquema EvidenceBundle no soportada')
        evidence = self.data.get('evidence', [])
        ids = [item.get('evidence_id') for item in evidence]
        if len(ids) != len(set(ids)) or any(not item for item in ids):
            raise ValueError('Identificadores de evidencia inválidos o duplicados')
        required = {'evidence_id', 'chunk_ids', 'document_id', 'text', 'context_text',
                    'representation_type', 'representation_sha256', 'text_origin',
                    'locator', 'retrieval', 'selection_reason', 'occurrences',
                    'document_references', 'occurrence_count', 'occurrences_truncated'}
        for item in evidence:
            if not required <= item.keys() or not item.get('chunk_ids') or not item.get('text'):
                raise ValueError('Cada evidencia debe conservar identidad, texto, representación y selección')
            if not item.get('document_id') or not item.get('representation_sha256'):
                raise ValueError('Identidad documental o hash de representación ausente')
            if item['occurrence_count'] < len(item['occurrences']):
                raise ValueError('El contador de procedencias es menor que las conservadas')
        identity = self.data.get('identity') or {}
        if not identity.get('content_fingerprint'):
            raise ValueError('Fingerprint de contenido ausente')
        stable = {key: value for key, value in self.data.items() if key != 'identity'}
        expected = _sha(_canonical(_without_runtime_fields(stable)))
        if identity['content_fingerprint'] != expected:
            raise ValueError('Fingerprint de contenido EvidenceBundle inválido')
        return self

    def to_dict(self):
        return self.data

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return path

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding='utf-8')))

    def resolve_citation(self, evidence_id):
        for item in self.data['evidence']:
            if item['evidence_id'] == evidence_id:
                return item
        raise KeyError(evidence_id)


class EvidenceRenderer:
    def __init__(self, estimator=None):
        self.estimator = estimator or TokenEstimator()

    @staticmethod
    def render_items(items):
        rendered = []
        for item in items:
            parts = [f"[{item['evidence_id']}]"]
            refs = item.get('document_references') or []
            if refs:
                ref = refs[0]
                label = ref.get('reference') or ref.get('file_name') or ref.get('source_id') or ref.get('document_id') or 'Documento'
                parts.append(f'Documento: {label}')
            locator = item.get('locator') or {}
            pages = item.get('page_start')
            if pages:
                pages = str(pages) if pages == item.get('page_end') else f"{pages}–{item.get('page_end')}"
            locator_label = locator.get('label') or locator.get('section')
            location = ', '.join(part for part in (f'página {pages}' if pages else '', locator_label or '') if part)
            if location:
                parts.append(f'Localizador: {location}')
            parts.append(f"Tipo: {item.get('block_type') or 'desconocido'}")
            if item.get('context_text'):
                parts.extend(['Contexto:', item['context_text']])
            applicability=item.get('applicability') or {}
            if applicability:
                parts.append('Ámbito de convocatoria: ' + str(applicability.get('classification','unknown')))
                if applicability.get('basis'):
                    parts.append('Fundamento del ámbito: ' + '; '.join(applicability['basis']))
            parts.extend(['Evidencia:', item['text']])
            rendered.append('\n'.join(parts))
        return '\n\n'.join(rendered)

    def render(self, bundle: EvidenceBundle | dict, *, token_budget=None):
        data = bundle.data if isinstance(bundle, EvidenceBundle) else bundle
        text = self.render_items(data.get('evidence', []))
        measured = self.estimator.count(text)
        budget = token_budget if token_budget is not None else data.get('selection', {}).get('token_budget')
        if budget is not None and measured > budget:
            raise ValueError(f'El renderizado excede el presupuesto: {measured}>{budget} tokens estimados')
        return text


class EvidenceSelector:
    def __init__(self, *, config=None, estimator=None):
        self.config = config or EvidenceSelectionConfig()
        self.estimator = estimator or TokenEstimator()
        self.renderer = EvidenceRenderer(self.estimator)

    def select(self, retrieval_result, *, purpose=None, limitations=(), corpus_generation=None,
               catalog_generation=None, chunk_generation=None,
               chunk_fingerprint=None, snapshots=()):
        selected = []
        decisions = []
        by_chunk = set()
        by_text = {}
        document_counts = {}
        warnings = list(getattr(retrieval_result, 'warnings', ()))
        candidates = list(retrieval_result.hits)
        for hit in candidates:
            applicability = (hit.retrieval_details or {}).get('call_applicability')
            if applicability and applicability.get('classification') == 'other_topic_specific':
                decisions.append({'chunk_id':hit.chunk_id,'decision':'excluded_other_topic',
                    'applicability':applicability,
                    'reason':'Fragmento estructuralmente asignado a otro topic; no se usa como evidencia directa.'})
                continue
            if hit.chunk_id in by_chunk:
                decisions.append({'chunk_id': hit.chunk_id, 'decision': 'duplicate_chunk',
                                  'reason': 'El chunk ya está representado en el bundle'})
                continue
            by_chunk.add(hit.chunk_id)
            text = hit.text or ''
            normalized = ' '.join(text.casefold().split())
            if not normalized:
                decisions.append({'chunk_id': hit.chunk_id, 'decision': 'invalid_provenance',
                                  'reason': 'Evidencia textual vacía'})
                continue
            normalized_context = ' '.join((hit.context_text or '').casefold().split())
            text_fingerprint = _sha(_canonical([normalized, normalized_context]))
            if text_fingerprint in by_text:
                item = selected[by_text[text_fingerprint]]
                item['chunk_ids'].append(hit.chunk_id)
                item['source_hits'].append(self._hit_summary(hit))
                item['occurrences'] = self._merge_occurrences(item['occurrences'], hit.occurrences)
                item['document_references'] = self._references(item['occurrences'])
                item['occurrence_count'] = max(item['occurrence_count'], hit.occurrence_count,
                                               len(item['occurrences']))
                decisions.append({'chunk_id': hit.chunk_id, 'decision': 'duplicate_text',
                                  'consolidated_into': item['evidence_id'],
                                  'reason': 'Texto normalizado idéntico; procedencias conservadas'})
                continue
            if len(selected) >= self.config.max_evidence:
                decisions.append({'chunk_id': hit.chunk_id, 'decision': 'evidence_limit_reached',
                                  'reason': 'Se alcanzó el máximo de evidencias'})
                continue
            if self.config.document_limit is not None and document_counts.get(hit.document_id, 0) >= self.config.document_limit:
                decisions.append({'chunk_id': hit.chunk_id, 'decision': 'document_limit_reached',
                                  'reason': f"Se alcanzó el límite por documento {hit.document_id}"})
                continue
            if not hit.document_id or not hit.occurrences:
                decisions.append({'chunk_id': hit.chunk_id, 'decision': 'invalid_provenance',
                                  'reason': 'No se pudo conservar una procedencia resoluble'})
                continue
            item = self._item(hit, len(selected) + 1, text_fingerprint)
            if applicability:
                item['applicability'] = applicability
            proposed = selected + [item]
            rendered = self.renderer.render_items(proposed)
            cost = self.estimator.count(rendered)
            if cost > self.config.token_budget:
                decisions.append({'chunk_id': hit.chunk_id, 'decision': 'budget_exceeded',
                                  'estimated_tokens': cost, 'remaining_tokens': max(0, self.config.token_budget - self.estimator.count(
                                      self.renderer.render_items(selected))),
                                  'reason': 'Evidencia completa y etiquetas exceden el presupuesto'})
                continue
            item['estimated_context_tokens'] = cost - self.estimator.count(self.renderer.render_items(selected))
            item['selection_reason'] = ('Prioridad por ámbito de convocatoria y ranking dentro del presupuesto'
                if applicability else 'Siguiente candidato elegible por ranking dentro del presupuesto')
            selected.append(item)
            document_counts[hit.document_id] = document_counts.get(hit.document_id, 0) + 1
            by_text[text_fingerprint] = len(selected) - 1
            decisions.append({'chunk_id': hit.chunk_id, 'decision': 'selected',
                              'evidence_id': item['evidence_id'], 'estimated_tokens': cost})
        # Cada candidato debe conservar el diagnóstico de ámbito, aunque el
        # selector lo haya descartado por duplicación, presupuesto u otro límite.
        applicability_by_chunk = {
            hit.chunk_id: (hit.retrieval_details or {}).get('call_applicability')
            for hit in candidates
        }
        for decision in decisions:
            applicability = applicability_by_chunk.get(decision.get('chunk_id'))
            if applicability:
                decision.setdefault('applicability', applicability)
        prior_tokens = 0
        for position, item in enumerate(selected, 1):
            current_tokens = self.estimator.count(self.renderer.render_items(selected[:position]))
            item['estimated_context_tokens'] = current_tokens - prior_tokens
            prior_tokens = current_tokens
        rendered = self.renderer.render_items(selected)
        context_tokens = self.estimator.count(rendered)
        if context_tokens > self.config.token_budget:
            raise AssertionError('La selección produjo un contexto por encima del presupuesto')
        now = datetime.now(timezone.utc).isoformat()
        if not snapshots:
            snapshots = sorted({occ.get('capture_id') for item in selected
                                for occ in item.get('occurrences', []) if occ.get('capture_id')})
        content = {
            'schema_version': EvidenceBundle.SCHEMA_VERSION,
            'query': {'text': retrieval_result.original_query, 'scope': asdict(retrieval_result.scope),
                      'purpose': purpose,
                      'call_context':retrieval_result.configuration.get('call_context')},
            'origin': {'catalog_generation': (catalog_generation if catalog_generation is not None
                           else retrieval_result.configuration.get('catalog_generation', 'unknown')),
                       'chunk_generation': (chunk_generation if chunk_generation is not None else
                           corpus_generation if corpus_generation is not None else
                           retrieval_result.configuration.get('chunk_generation')),
                       'selected_snapshots': list(snapshots),
                       'chunk_fingerprint': chunk_fingerprint or _sha(_canonical([
                           (item['chunk_ids'], item['representation_sha256'], item['text_fingerprint'])
                           for item in selected]))},
            'retrieval': {'retriever': retrieval_result.retriever,
                          'configuration': retrieval_result.configuration,
                          'candidate_count': len(candidates), 'warnings': warnings},
            'selection': {'strategy': self.config.strategy, 'configuration': asdict(self.config),
                          'call_applicability_version':retrieval_result.configuration.get('applicability_version'),
                          'token_estimator': self.estimator.version,
                          'token_budget': self.config.token_budget,
                          'estimated_tokens': context_tokens, 'selected_count': len(selected),
                          'decisions': decisions},
            'evidence': selected,
            'limitations': list(limitations),
            'empty_reason': self._empty_reason(candidates, decisions,
                                               retrieval_result.configuration),
        }
        content = json.loads(_canonical(content))
        fingerprint = _sha(_canonical(_without_runtime_fields(content)))
        content['identity'] = {'bundle_id': 'eb-' + uuid.uuid4().hex,
                               'content_fingerprint': fingerprint,
                               'built_at': now}
        return EvidenceBundle(content)

    def _item(self, hit, number, text_fingerprint):
        occurrences = self._merge_occurrences([], hit.occurrences)
        return {'evidence_id': f'E{number:03d}', 'chunk_ids': [hit.chunk_id],
            'document_id': hit.document_id, 'text': hit.text, 'text_fingerprint': text_fingerprint,
            'context_text': hit.context_text, 'block_type': hit.block_type,
            'representation_type': hit.representation_type,
            'representation_sha256': hit.representation_sha256,
            'text_origin': {'docling_json': 'docling_processed_text',
                            'markdown': 'markdown_fallback_text',
                            'normalized_json': 'normalized_api_text',
                            'normalized_sedia_consolidated_capture': 'normalized_api_text'}.get(
                                hit.representation_type, 'processed_representation_text'),
            'quote_fidelity': 'Texto canónico indexado; no se garantiza literalidad exacta del PDF original.',
            'locator': hit.locator, 'page_start': hit.document_page_start,
            'page_end': hit.document_page_end,
            'document_references': self._references(occurrences),
            'occurrences': occurrences,
            'occurrence_count': max(hit.occurrence_count, len(occurrences)),
            'occurrences_truncated': hit.occurrences_truncated,
            'retrieval': self._hit_summary(hit), 'source_hits': [self._hit_summary(hit)],
            'selection_reason': None, 'estimated_context_tokens': 0}

    @staticmethod
    def _references(occurrences):
        refs = []
        seen = set()
        for row in occurrences:
            ref = {'source': row.get('source'), 'source_id': row.get('source_id'),
                   'capture_id': row.get('capture_id'),
                   'corpus_document_id': row.get('corpus_document_id'),
                   'relation': row.get('relation'),
                   'reference': (row.get('provenance') or {}).get('reference') or
                                (row.get('provenance') or {}).get('variant_reference'),
                   'corpus_reference': (row.get('provenance') or {}).get('corpus_reference'),
                   'file_name': ((row.get('provenance') or {}).get('observation') or {}).get('nombreFic'),
                   'url': (row.get('provenance') or {}).get('url')}
            key = _canonical(ref)
            if key not in seen:
                seen.add(key); refs.append(ref)
        return refs

    @staticmethod
    def _merge_occurrences(first, second):
        output = list(first)
        known = {_canonical(item) for item in output}
        for item in second:
            value = dict(item)
            key = _canonical(value)
            if key not in known:
                known.add(key); output.append(value)
        return output

    @staticmethod
    def _hit_summary(hit):
        return {'retriever': hit.retriever, 'rank': hit.rank, 'score': hit.score,
                'score_order': hit.score_order,
                'retrieval_details': hit.retrieval_details}

    @staticmethod
    def _empty_reason(candidates, decisions, configuration=None):
        if candidates:
            if decisions and all(row['decision'] == 'budget_exceeded' for row in decisions):
                return 'budget_excluded'
            if decisions and all(row['decision'] in {'budget_exceeded', 'invalid_provenance',
                    'evidence_limit_reached', 'document_limit_reached'} for row in decisions):
                return 'selection_excluded'
            return None
        configuration = configuration or {}
        eligible = configuration.get('eligible_candidates')
        if eligible is None:
            eligible = (configuration.get('vector') or {}).get('eligible_candidates')
        return 'no_indexable_documents' if eligible == 0 else 'no_candidates'


def _without_runtime_fields(value):
    if isinstance(value, dict):
        return {key: _without_runtime_fields(item) for key, item in value.items()
                if key not in {'timings_ms', 'elapsed_ms', 'built_at', 'created_at',
                               'bundle_id', 'manifest_path'}}
    if isinstance(value, list):
        return [_without_runtime_fields(item) for item in value]
    return value
