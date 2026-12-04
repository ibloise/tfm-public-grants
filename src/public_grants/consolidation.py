"""Consolidación conservadora y determinista de ejecuciones de extracción."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from .extraction import _write_json_atomic, load_field_catalog
from .verification import VerificationStatus, candidate_fingerprint


class ConsolidationStatus(StrEnum):
    RESOLVED = 'resolved'
    AMBIGUOUS = 'ambiguous'
    CONFLICTING = 'conflicting'
    PARTIALLY_RESOLVED = 'partially_resolved'
    UNKNOWN = 'unknown'
    NOT_APPLICABLE = 'not_applicable'
    ERROR = 'error'


class ConsolidatedField(BaseModel):
    model_config = ConfigDict(extra='forbid')
    field: str
    definition: dict
    consolidation_status: ConsolidationStatus
    selected_candidate: dict | None = None
    candidates: list[dict] = Field(default_factory=list)
    extraction_statuses: list[str] = Field(default_factory=list)
    verification_statuses: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    selection_policy: dict


class ConsolidatedCall(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: str
    call: dict
    capture_ids: list[str] | None = None
    fields: list[ConsolidatedField]
    source_extraction_runs: list[str]
    source_verification_runs: list[str | None]
    built_at: str
    limitations: list[str]
    schema_version_fields: str
    fingerprint: str


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def compare_candidates(field: str, left: dict, right: dict) -> str:
    """Comparación conservadora. Nunca elimina operadores, ámbito ni condiciones."""
    lv, rv = left.get('value'), right.get('value')
    if field in {'eligible_countries', 'eligible_entity_types'}:
        # v2 usa ListValue; se aceptan listas históricas de forma explícita.
        def list_parts(candidate, value):
            if isinstance(value, dict) and set(value) <= {'items', 'inclusion', 'exclusions'} and 'items' in value:
                items, inclusion, exclusions = value['items'], value.get('inclusion'), value.get('exclusions', [])
            elif isinstance(value, list):
                items, inclusion, exclusions = value, None, []
            else:
                return None
            if not isinstance(items, list) or not isinstance(exclusions, list):
                return None
            conditions = candidate.get('conditions', [])
            scope = value.get('scope') if isinstance(value, dict) else None
            scope = scope or candidate.get('scope')
            return (sorted(_canonical(x) for x in items), inclusion,
                    sorted(_canonical(x) for x in exclusions),
                    sorted(_canonical(x) for x in conditions or []), _canonical(scope))
        left_parts, right_parts = list_parts(left, lv), list_parts(right, rv)
        if left_parts is None or right_parts is None:
            return 'indeterminate'
        return 'equivalent' if left_parts == right_parts else 'indeterminate'
    if not isinstance(lv, dict) or not isinstance(rv, dict):
        return 'equivalent' if _canonical(lv) == _canonical(rv) else 'indeterminate'
    ls = lv.get('scope') or left.get('scope')
    rs = rv.get('scope') or right.get('scope')
    if ls and rs and ls != rs:
        return 'different_scope'
    lc, rc = left.get('conditions', []), right.get('conditions', [])
    if set(lc or []) != set(rc or []):
        return 'indeterminate'
    if field in {'total_budget', 'topic_budget', 'min_grant', 'max_grant'}:
        if lv.get('currency') != rv.get('currency') or lv.get('unit') != rv.get('unit'):
            return 'indeterminate'
        try:
            amounts_equal = Decimal(str(lv['amount'])) == Decimal(str(rv['amount']))
        except (InvalidOperation, KeyError, TypeError):
            return 'indeterminate'
        if not amounts_equal or lv.get('operator') != rv.get('operator'):
            return 'incompatible'
        return 'equivalent'
    if field == 'project_duration':
        if lv.get('unit') != rv.get('unit'):
            return 'indeterminate'
        def bounds(value):
            parsed = []
            try:
                for key in ('minimum', 'maximum', 'value'):
                    raw = value.get(key)
                    number = Decimal(str(raw)) if raw is not None else None
                    if number is not None and not number.is_finite():
                        return None
                    parsed.append(number)
            except (InvalidOperation, ValueError, TypeError):
                return None
            if not any(item is not None for item in parsed):
                return None
            minimum, maximum, exact = parsed
            if minimum is not None and maximum is not None and minimum > maximum:
                return None
            return minimum, maximum, exact, value.get('operator')
        left_bounds, right_bounds = bounds(lv), bounds(rv)
        if left_bounds is None or right_bounds is None:
            return 'indeterminate'
        if left_bounds[3] != right_bounds[3]:
            return 'indeterminate'
        if left_bounds == right_bounds:
            return 'equivalent'
        lmin, lmax, lexact, _ = left_bounds
        rmin, rmax, rexact, _ = right_bounds
        lmin = lexact if lexact is not None else lmin
        lmax = lexact if lexact is not None else lmax
        rmin = rexact if rexact is not None else rmin
        rmax = rexact if rexact is not None else rmax
        lower_bounds = [item for item in (lmin, rmin) if item is not None]
        upper_bounds = [item for item in (lmax, rmax) if item is not None]
        return ('incompatible' if lower_bounds and upper_bounds and max(lower_bounds) > min(upper_bounds)
                else 'compatible')
    return 'equivalent' if _canonical(lv) == _canonical(rv) else 'indeterminate'


def _candidate_key(candidate):
    return _canonical({'value': candidate.get('value'), 'scope': candidate.get('scope'),
                       'conditions': candidate.get('conditions')})


def consolidate_call(*, source: str, call_id: str, extractions: list[dict],
                     verifications: list[dict] = (), capture_ids: list[str] | None = None,
                     fields: list[str] | None = None) -> dict:
    """Produce vista de consumo sin resolver discrepancias jurídicas."""
    requested = list(fields or load_field_catalog().keys())
    unknown = set(requested) - set(load_field_catalog())
    if unknown:
        raise ValueError(f'Campos desconocidos: {sorted(unknown)}')
    by_field: dict[str, list[dict]] = {name: [] for name in requested}
    observed_captures = set()
    for extraction in extractions:
        task = extraction.get('task') or {}
        if task.get('source') and task.get('source') != source:
            raise ValueError(f"Extracción de otra fuente: {task.get('source')} != {source}")
        if task.get('call_id') and str(task.get('call_id')) != str(call_id):
            raise ValueError(f"Extracción de otra convocatoria: {task.get('call_id')} != {call_id}")
        if capture_ids is not None and task.get('capture_id') not in capture_ids:
            raise ValueError('La captura de extracción no está identificada dentro del ámbito solicitado')
        if task.get('capture_id'):
            observed_captures.add(task['capture_id'])
        for output_index, output in enumerate(extraction.get('outputs', []), 1):
            parsed = (output.get('validation') or {}).get('parsed') or {}
            for candidate in parsed.get('fields', []):
                if candidate.get('field') in by_field:
                    by_field[candidate['field']].append({'candidate': candidate,
                        'output': {**output, 'output_index': output_index},
                        'run_id': extraction.get('run_id'), 'validation': output.get('validation', {})})
    if capture_ids is None and len(observed_captures) > 1:
        raise ValueError('No se mezclan capturas; declare explícitamente el conjunto compatible')
    if capture_ids is None and observed_captures:
        capture_ids = sorted(observed_captures)
    verification_map = {}
    for run in verifications:
        source_id = run.get('source_run_id') or (run.get('manifest') or {}).get('source_run_id')
        for result in run.get('results', []):
            key = result.get('candidate_fingerprint')
            snapshot = result.get('candidate_snapshot')
            recomputed = (candidate_fingerprint(snapshot,
                source_run_id=result.get('source_run_id') or source_id,
                output_index=result.get('source_output_index'),
                bundle_fingerprint=result.get('bundle_fingerprint'),
                schema_version=result.get('schema_version') or 'grant-extraction-v2')
                if isinstance(snapshot, dict) and result.get('source_output_index') is not None
                and result.get('bundle_fingerprint') else None)
            if key and recomputed == key:
                verification_map.setdefault(key, []).append({'verification': result.get('verification') or {},
                    'verification_type': result.get('verification_type'),
                    'bundle_fingerprint': result.get('bundle_fingerprint')})
        for field in run.get('fields', []):
            key = field.get('candidate_fingerprint')
            if key:
                verification_map.setdefault(key, []).append({'verification': field.get('verification') or {},
                    'verification_type': field.get('verification_type'),
                    'bundle_fingerprint': field.get('bundle_fingerprint')})
    consolidated = []
    for field in requested:
        records = by_field[field]
        candidates = []
        for record in records:
            candidate = record['candidate']
            check = next((item for item in record['validation'].get('checks', [])
                          if item.get('field') == candidate.get('field')), None)
            valid = bool(check.get('field_valid') if check else record['validation'].get('valid'))
            provider = record['output'].get('provider') or {}
            operationally_blocked = (bool(provider.get('error'))
                or provider.get('finish_reason') in {'length', 'max_tokens'}
                or bool(record['output'].get('operational_issues')))
            valid = valid and not operationally_blocked
            candidate_fp = candidate_fingerprint(candidate, source_run_id=record['run_id'],
                output_index=record['output'].get('output_index', 1),
                bundle_fingerprint=record['output'].get('bundle_fingerprint'),
                schema_version=(next((item.get('task', {}).get('schema_version') for item in extractions
                    if item.get('run_id') == record['run_id']), None) or 'historical'))
            linked = verification_map.get(candidate_fp, [])
            verification_record = linked[-1] if len(linked) == 1 else {}
            verification = verification_record.get('verification', {})
            if verification_record.get('bundle_fingerprint') and verification_record['bundle_fingerprint'] != record['output'].get('bundle_fingerprint'):
                verification = {}
            if verification_record.get('verification_type') == 'extraction_state':
                # La dimensión de tipo no debe sustituir el veredicto semántico.
                if verification.get('verification_status') == VerificationStatus.SUPPORTED:
                    verification = {**verification, 'verification_status': 'state_supported'}
            if len(linked) > 1:
                verification = {'verification_status': 'indeterminate',
                    'issues': ['Varias verificaciones enlazadas; seleccione una explícitamente.']}
            # Compatibilidad solo para pruebas/artefactos no históricos marcados explícitamente.
            if not candidate_fp and record.get('legacy_link'):
                verification = {}
            candidates.append({'candidate': candidate, 'source_run_id': record['run_id'],
                'candidate_fingerprint': candidate_fp,
                'valid': valid, 'verification_status': verification.get('verification_status', 'not_evaluated'),
                'verification': verification,
                'operationally_blocked': operationally_blocked,
                'bundle_fingerprint': record['output'].get('bundle_fingerprint'),
                'bundle_file': record['output'].get('bundle_file'),
                'extraction_run_directory': record['output'].get('extraction_run_directory'),
                'evidence_ids': candidate.get('evidence_ids', [])})
        valid = [item for item in candidates if item['valid']]
        supported = [item for item in valid if item['verification_status'] == VerificationStatus.SUPPORTED
                     and item['candidate'].get('status') == 'extracted'
                     and item['candidate'].get('value') is not None]
        unsupported = [item for item in valid if item['verification_status'] in
                       {VerificationStatus.UNSUPPORTED, VerificationStatus.CONTRADICTED}]
        blockers = [item for item in candidates if item not in supported and
                    item['candidate'].get('status') not in {'not_found', 'insufficient_evidence'}]
        blocker_relations = [compare_candidates(field, supported[0]['candidate'], item['candidate'])
            for item in blockers] if supported else []
        supported_relations = [compare_candidates(field, left['candidate'], right['candidate'])
            for index, left in enumerate(supported) for right in supported[index + 1:]]
        if candidates and all(item['candidate'].get('status') == 'not_applicable'
                              and item['verification_status'] == 'state_supported'
                              and item['valid'] and not item['operationally_blocked']
                              for item in candidates):
            state, selected = 'not_applicable', None
            reason = 'La inaplicabilidad cuenta con respaldo semántico explícito.'
        elif not candidates or all(item['candidate'].get('status') in {'not_found', 'insufficient_evidence'} for item in candidates):
            state, selected = 'unknown', None
            reason = 'Sin candidato utilizable; la recuperación limitada no demuestra ausencia documental.'
        elif any(relation == 'incompatible' for relation in supported_relations):
            state, selected = 'conflicting', None
            reason = 'Hay candidatos respaldados incompatibles para el mismo concepto y ámbito.'
        elif (supported and all(relation == 'equivalent' for relation in supported_relations)
              and all(relation == 'equivalent' for relation in blocker_relations)
              and not unsupported and not any(item['candidate'].get('status') in {'ambiguous', 'conflicting'}
                                               for item in blockers)):
            state, selected = 'resolved', supported[0]['candidate']
            reason = 'Candidato formalmente válido y respaldado; candidatos semánticamente equivalentes conservados.'
        elif supported and any(relation in {'different_scope', 'compatible', 'indeterminate'}
                               for relation in supported_relations + blocker_relations):
            state, selected = 'ambiguous', None
            reason = 'Las diferencias de ámbito, condiciones o comparabilidad impiden una selección única.'
        elif unsupported and not supported:
            state, selected = 'unknown', None
            reason = 'Candidatos no respaldados o contradichos excluidos de selección.'
        elif any(item['candidate'].get('status') in {'ambiguous', 'conflicting'} for item in candidates):
            state, selected = 'ambiguous', None
            reason = 'Se conservan alternativas sin selección automática.'
        else:
            state, selected = 'partially_resolved' if valid else 'unknown', None
            reason = 'Información parcial o sin verificación suficiente para resolver.'
        consolidated.append({'field': field,
            'definition': load_field_catalog()[field].model_dump(mode='json'),
            'consolidation_status': state, 'selected_candidate': selected,
            'candidates': candidates, 'extraction_statuses': [x['candidate'].get('status') for x in candidates],
            'verification_statuses': [x['verification_status'] for x in candidates],
            'issues': [], 'selection_policy': {'name': 'conservative-supported-v1', 'reason': reason}})
    result = {'schema_version': 'consolidated-call-v1', 'call': {'source': source, 'call_id': str(call_id)},
        'capture_ids': capture_ids, 'fields': consolidated,
        'source_extraction_runs': [x.get('run_id') for x in extractions],
        'source_verification_runs': [(x.get('manifest') or {}).get('run_id') for x in verifications],
        'built_at': datetime.now(timezone.utc).isoformat(),
        'limitations': ['La resolución automática no es certificación jurídica ni validación humana.'],
        'schema_version_fields': 'grant-field-catalog-v2'}
    fingerprint_data = {k: v for k, v in result.items() if k != 'built_at'}
    result['fingerprint'] = hashlib.sha256(_canonical(fingerprint_data).encode()).hexdigest()
    return ConsolidatedCall.model_validate(result).model_dump(mode='json')


def persist_consolidated(result: dict, directory: str | Path) -> Path:
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{result['call']['source']}-{result['call']['call_id']}-{result['fingerprint'][:12]}.json"
    if target.exists():
        raise FileExistsError(f'No se sobrescriben resultados históricos: {target}')
    _write_json_atomic(target, result)
    return target
