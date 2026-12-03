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
from .verification import VerificationStatus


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


def _candidate_key(candidate):
    def normalize(value):
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, str):
            try:
                number = Decimal(value)
                if number.is_finite():
                    return format(number.normalize(), 'f')
            except InvalidOperation:
                pass
        return value
    return _canonical({'value': normalize(candidate.get('value')),
                       'scope': candidate.get('scope'), 'conditions': candidate.get('conditions')})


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
        for output in extraction.get('outputs', []):
            parsed = (output.get('validation') or {}).get('parsed') or {}
            for candidate in parsed.get('fields', []):
                if candidate.get('field') in by_field:
                    by_field[candidate['field']].append({'candidate': candidate, 'output': output,
                        'run_id': extraction.get('run_id'), 'validation': output.get('validation', {})})
    if capture_ids is None and len(observed_captures) > 1:
        raise ValueError('No se mezclan capturas; declare explícitamente el conjunto compatible')
    if capture_ids is None and observed_captures:
        capture_ids = sorted(observed_captures)
    verification_map = {}
    for run in verifications:
        source_id = run.get('source_run_id') or (run.get('manifest') or {}).get('source_run_id')
        for result in run.get('results', []):
            verification_map[(result.get('source_run_id') or source_id,
                              result.get('field'), result.get('bundle_fingerprint'))] = result.get('verification') or {}
        for field in run.get('fields', []):
            verification_map[(field.get('source_run_id'), field.get('field'),
                              field.get('bundle_fingerprint'))] = field
    consolidated = []
    for field in requested:
        records = by_field[field]
        candidates = []
        for record in records:
            candidate = record['candidate']
            check = next((item for item in record['validation'].get('checks', [])
                          if item.get('field') == candidate.get('field')), None)
            valid = bool(check.get('field_valid') if check else record['validation'].get('valid'))
            verification = verification_map.get((record['run_id'], field,
                record['output'].get('bundle_fingerprint')), {})
            if 'verification' in verification:
                verification = verification['verification']
            candidates.append({'candidate': candidate, 'source_run_id': record['run_id'],
                'valid': valid, 'verification_status': verification.get('verification_status', 'not_evaluated'),
                'verification': verification,
                'bundle_fingerprint': record['output'].get('bundle_fingerprint'),
                'bundle_file': record['output'].get('bundle_file'),
                'extraction_run_directory': record['output'].get('extraction_run_directory'),
                'evidence_ids': candidate.get('evidence_ids', [])})
        valid = [item for item in candidates if item['valid']]
        supported = [item for item in valid if item['verification_status'] == VerificationStatus.SUPPORTED]
        unsupported = [item for item in valid if item['verification_status'] in
                       {VerificationStatus.UNSUPPORTED, VerificationStatus.CONTRADICTED}]
        keys = {_candidate_key(item['candidate']) for item in supported}
        if candidates and all(item['candidate'].get('status') == 'not_applicable'
                              and item['verification_status'] == VerificationStatus.SUPPORTED
                              for item in candidates):
            state, selected = 'not_applicable', None
            reason = 'La inaplicabilidad cuenta con respaldo semántico explícito.'
        elif not candidates or all(item['candidate'].get('status') in {'not_found', 'insufficient_evidence'} for item in candidates):
            state, selected = 'unknown', None
            reason = 'Sin candidato utilizable; la recuperación limitada no demuestra ausencia documental.'
        elif len(keys) == 1 and supported and not unsupported:
            state, selected = 'resolved', supported[0]['candidate']
            reason = 'Candidato formalmente válido y respaldado; candidatos equivalentes conservados.'
        elif supported and len(keys) > 1:
            state, selected = 'conflicting', None
            reason = 'Hay candidatos respaldados distintos; no se aplica mayoría.'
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
