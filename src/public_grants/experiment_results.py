"""Resolución determinista de artefactos de ejecuciones experimentales."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable


TERMINAL_STATUSES = {
    'completed', 'completed_with_issues', 'invalid_response', 'completed_invalid',
}
PRE_RESPONSE_STATUSES = {
    'failed', 'error_recoverable', 'error_definitive', 'provider_error',
    'context_incident', 'not_evaluable', 'pending',
}


def _read_record(item: Any) -> tuple[dict[str, Any], str | None]:
    if isinstance(item, (str, Path)):
        path = Path(item)
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            return {'status': 'artifact_error', 'artifact': str(path),
                    'artifact_error': f'{type(exc).__name__}: {exc}'}, str(path)
        return value, str(path)
    if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], dict):
        return item[0], str(item[1])
    if isinstance(item, dict):
        return item, item.get('_artifact')
    return {'status': 'invalid_record', 'record_type': type(item).__name__}, None


def _generated_response(record: dict[str, Any]) -> bool:
    if isinstance(record.get('raw_response'), str) and record['raw_response'].strip():
        return True
    if isinstance(record.get('response'), str) and record['response'].strip():
        return True
    for output in record.get('outputs') or []:
        provider = output.get('provider') or {}
        response = provider.get('response')
        if isinstance(response, str) and response.strip():
            return True
        if output.get('raw_response'):
            return True
    return False


def _compatibility_key(record: dict[str, Any], context: str | None) -> tuple[Any, ...]:
    return (
        record.get('experiment_id') or 'EXP-001-LITE',
        record.get('sample_id'),
        record.get('model_key') or record.get('model'),
        record.get('context') or context,
        record.get('field_id'),
        record.get('bundle_fingerprint'),
        record.get('configuration_fingerprint') or record.get('execution_fingerprint'),
        record.get('prompt_sha256'),
        record.get('schema_sha256'),
        record.get('schema_adapter_version'),
    )


def _content_fingerprint(record: dict[str, Any]) -> str:
    generated = record.get('raw_response') or record.get('response')
    if generated is None:
        generated = [((output.get('provider') or {}).get('response') or output.get('raw_response'))
                     for output in record.get('outputs') or []]
    encoded = json.dumps(generated, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class Resolution:
    status: str
    record: dict[str, Any] | None
    artifact: str | None
    candidates: tuple[str, ...]
    incident: dict[str, Any] | None = None

    @property
    def has_response(self) -> bool:
        return self.record is not None and _generated_response(self.record)


def resolve_experiment_result(items: Iterable[Any], *, context: str | None = None,
                              expected: dict[str, Any] | None = None) -> Resolution:
    """Elige un único resultado terminal o informa conflicto; nunca usa orden de hash.

    Rechazos del proveedor sin respuesta generada se conservan como intentos pero
    no compiten con respuestas terminales. Dos respuestas terminales solo son
    duplicados admisibles si comparten identidad experimental y contenido.
    """
    loaded = [_read_record(item) for item in items]
    records = []
    for record, artifact in loaded:
        if expected and any(record.get(key) != value for key, value in expected.items()):
            continue
        if context and record.get('context') and record.get('context') != context:
            continue
        records.append((record, artifact))
    generated = [(record, path) for record, path in records
                 if _generated_response(record) and record.get('status') in TERMINAL_STATUSES]
    if not generated:
        pre_response = [(record, path) for record, path in records
                        if record.get('status') in PRE_RESPONSE_STATUSES or record.get('status') == 'artifact_error']
        if pre_response:
            # El estado más informativo prevalece sobre un placeholder pendiente;
            # la ruta solo estabiliza la representación, no selecciona respuestas.
            statuses = {record.get('status') for record, _ in pre_response}
            status = 'identity_conflict' if len(statuses) > 1 and 'artifact_error' in statuses else next(iter(statuses))
            record, artifact = sorted(pre_response, key=lambda pair: pair[1] or '')[-1]
            return Resolution(status, record, artifact, tuple(path or '' for _, path in pre_response))
        return Resolution('pending', None, None, tuple(path or '' for _, path in records))

    keys = {_compatibility_key(record, context) for record, _ in generated}
    content = {_content_fingerprint(record) for record, _ in generated}
    if len(keys) > 1 or len(content) > 1:
        return Resolution('identity_conflict', None, None,
            tuple(sorted(path or '' for _, path in generated)),
            {'code': 'multiple_terminal_results', 'identities': [list(key) for key in sorted(keys, key=str)],
             'response_fingerprints': sorted(content)})
    # Terminal duplicates are content-identical; choose a stable artifact path.
    record, artifact = sorted(generated, key=lambda pair: pair[1] or '')[0]
    return Resolution('resolved', record, artifact, tuple(sorted(path or '' for _, path in generated)))
