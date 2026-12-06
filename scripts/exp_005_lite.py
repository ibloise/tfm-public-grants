#!/usr/bin/env python3
"""EXP-005-LITE: verificación ciega, individual y multidimensional de candidatos V3."""
from __future__ import annotations

import argparse
import csv
import copy
from collections import Counter, defaultdict
from contextlib import contextmanager
import fcntl
import hashlib
import itertools
import json
import os
import statistics
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'scripts'))

from public_grants.call_context import CallContext
from public_grants.exp005_verification import (DIMENSIONS, DIMENSION_STATES,
    EXP005_CONTRACT_VERSION, EXP005_PROMPT_VERSION, JUDGMENT_SCHEMA,
    acceptance_policy, build_verification_prompt, compare_assertions,
    derive_global_status, fingerprint, structural_decision, validate_judgment)
from public_grants.extraction import load_field_catalog
from public_grants.llm import (CodexCLIProvider, GenerationRequest, OllamaProvider,
    generation_preflight)
from public_grants.rag.evidence import EvidenceBundle
import exp_002_lite as exp2

OUT = ROOT / 'reports/exp-005-lite'
EXP4 = ROOT / 'reports/exp-004-lite'
MODELS = {'qwen': 'qwen3.5:9b', 'ministral': 'ministral-3:8b', 'luna': 'gpt-6-luna'}
EXTRACTORS = tuple(MODELS)
LOCAL = {'context_window': 8192, 'max_tokens': 512, 'temperature': 0, 'seed': 42, 'think': False}
PREPARATION_VERSION = 'exp-005-preparation-v1'
def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
        default=str) + '\n', encoding='utf-8')
    temp.replace(path)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def manifest_path():
    return OUT / 'manifest.json'


def derived_manifest_path():
    return OUT / 'manifest-derived-v2.json'


def load_manifest(*, original=False):
    path = manifest_path() if original or not derived_manifest_path().is_file() else derived_manifest_path()
    if not path.is_file():
        raise RuntimeError('Ejecute prepare primero.')
    return read_json(path)


def _issue(code, **details):
    return {'code': code, **details}


def derive_manifest_offline():
    """Revalida procedencias y asignaciones sin tocar el manifiesto experimental original."""
    original = load_manifest(original=True)
    original_hash = sha256_file(manifest_path())
    derived = copy.deepcopy(original)
    incidents, discrepancies = [], []
    bundle_cache = {}
    for candidate in derived.get('candidates', []):
        case = candidate.get('case') or {}
        sample_id = case.get('sample_id')
        bundle_path = ROOT / str(case.get('bundle_path', ''))
        bundle = bundle_cache.get(str(bundle_path))
        bundle_issues = []
        if not bundle_path.is_file():
            bundle_issues.append(_issue('bundle_missing', path=str(bundle_path)))
        else:
            try:
                current_bundle_hash = sha256_file(bundle_path)
            except OSError as exc:
                bundle_issues.append(_issue('bundle_hash_read_error', error_type=type(exc).__name__,
                    message=str(exc), path=str(bundle_path)))
                current_bundle_hash = None
            if case.get('bundle_hash') and current_bundle_hash != case['bundle_hash']:
                bundle_issues.append(_issue('bundle_sha256_mismatch', expected=case['bundle_hash'],
                    actual=current_bundle_hash, path=str(bundle_path)))
            try:
                bundle = EvidenceBundle.load(bundle_path)
                bundle_cache[str(bundle_path)] = bundle
                actual_fp = bundle.data.get('identity', {}).get('content_fingerprint')
                if actual_fp != candidate.get('bundle_fingerprint'):
                    bundle_issues.append(_issue('bundle_fingerprint_mismatch',
                        expected=candidate.get('bundle_fingerprint'), actual=actual_fp))
                context = case.get('call_context')
                if not context:
                    bundle_issues.append(_issue('call_context_missing'))
                elif context != bundle.data.get('query', {}).get('call_context'):
                    bundle_issues.append(_issue('call_context_bundle_mismatch'))
                elif str(context.get('identifier')) != str(case.get('call_id')):
                    bundle_issues.append(_issue('call_context_target_mismatch',
                        call_id=case.get('call_id'), identifier=context.get('identifier')))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                bundle_issues.append(_issue('bundle_parse_error', error_type=type(exc).__name__,
                    message=str(exc), path=str(bundle_path)))
        for incident in bundle_issues:
            incidents.append({'candidate_id': candidate.get('candidate_id'), 'sample_id': sample_id,
                'stage': 'derived_manifest', **incident})

        occurrences = []
        for provenance in candidate.get('provenance', []):
            occurrence = copy.deepcopy(provenance)
            source_path = ROOT / str(provenance.get('source_artifact', ''))
            occurrence_issues = []
            source_candidate = None
            if not source_path.is_file():
                occurrence_issues.append(_issue('source_artifact_missing', path=str(source_path)))
            else:
                try:
                    actual_sha = sha256_file(source_path)
                except OSError as exc:
                    occurrence_issues.append(_issue('source_artifact_hash_read_error',
                        error_type=type(exc).__name__, message=str(exc), path=str(source_path)))
                    actual_sha = None
                if actual_sha != provenance.get('source_artifact_sha256'):
                    occurrence_issues.append(_issue('source_artifact_sha256_mismatch',
                        expected=provenance.get('source_artifact_sha256'), actual=actual_sha,
                        path=str(source_path)))
                try:
                    artifact = read_json(source_path)
                    if (artifact.get('sample_id') != sample_id or artifact.get('call_id') != case.get('call_id')
                            or artifact.get('field_id') != case.get('field_id')
                            or artifact.get('model_key') != provenance.get('extractor')):
                        occurrence_issues.append(_issue('source_artifact_case_identity_mismatch'))
                    validation = artifact.get('candidate_validation') or {}
                    rows = validation.get('candidates')
                    if not isinstance(rows, list):
                        occurrence_issues.append(_issue('source_candidate_list_invalid'))
                    else:
                        source_candidate = next((item for item in rows
                            if item.get('candidate_index') == provenance.get('candidate_index')), None)
                        if source_candidate is None:
                            occurrence_issues.append(_issue('source_candidate_missing',
                                candidate_index=provenance.get('candidate_index')))
                        elif source_candidate.get('raw_candidate') != provenance.get('raw_candidate'):
                            occurrence_issues.append(_issue('source_candidate_payload_mismatch'))
                except (OSError, ValueError, TypeError, AttributeError) as exc:
                    occurrence_issues.append(_issue('source_artifact_parse_error',
                        error_type=type(exc).__name__, message=str(exc), path=str(source_path)))

            if source_candidate is None:
                decision = {'structurally_valid': False, 'decision': 'excluded_structural',
                    'issues': [_issue['code'] for _issue in occurrence_issues],
                    'normalization_status': candidate.get('normalization_status')}
            elif bundle is None or bundle_issues:
                decision = {'structurally_valid': False, 'decision': 'integrity_incident',
                    'issues': [item['code'] for item in occurrence_issues + bundle_issues],
                    'normalization_status': (source_candidate.get('normalization') or {}).get('normalization_status')}
            else:
                decision = structural_decision(source_candidate, expected_sample_id=sample_id,
                    row=case, bundle=bundle)
                if occurrence_issues:
                    decision['structurally_valid'] = False
                    decision['decision'] = 'integrity_incident'
                    decision['issues'].extend(item['code'] for item in occurrence_issues)
            if decision['structurally_valid'] != provenance.get('source_candidate_structurally_valid'):
                discrepancy = {'candidate_id': candidate.get('candidate_id'), 'sample_id': sample_id,
                    'extractor': provenance.get('extractor'), 'candidate_index': provenance.get('candidate_index'),
                    'code': 'occurrence_structural_validity_changed',
                    'original': provenance.get('source_candidate_structurally_valid'),
                    'revalidated': decision['structurally_valid']}
                discrepancies.append(discrepancy)
            occurrence_id = fingerprint({'candidate_id': candidate.get('candidate_id'),
                'extractor': provenance.get('extractor'), 'source_artifact': provenance.get('source_artifact'),
                'source_artifact_sha256': provenance.get('source_artifact_sha256'),
                'candidate_index': provenance.get('candidate_index')})
            occurrence.update({'occurrence_id': occurrence_id,
                'structural_validation': decision, 'integrity_issues': occurrence_issues + bundle_issues,
                'eligible_verifiers': [verifier for verifier in EXTRACTORS
                    if verifier != provenance.get('extractor') and decision['structurally_valid']],
                'excluded_verifiers': [verifier for verifier in EXTRACTORS
                    if verifier != provenance.get('extractor') and not decision['structurally_valid']]})
            occurrences.append(occurrence)
            for incident in occurrence_issues:
                incidents.append({'candidate_id': candidate.get('candidate_id'), 'sample_id': sample_id,
                    'occurrence_id': occurrence_id, 'extractor': provenance.get('extractor'),
                    'stage': 'source_artifact', **incident})

        # Cada combinación se asigna a una procedencia válida; las inválidas permanecen excluidas.
        assignments, excluded = [], []
        for extractor in EXTRACTORS:
            for verifier in EXTRACTORS:
                if extractor == verifier:
                    continue
                valid_occurrences = [item for item in occurrences
                    if item.get('extractor') == extractor and verifier in item['eligible_verifiers']]
                invalid_occurrences = [item for item in occurrences
                    if item.get('extractor') == extractor and verifier in item['excluded_verifiers']]
                if valid_occurrences:
                    assignments.append({'extractor': extractor, 'verifier': verifier,
                        'occurrence_ids': [item['occurrence_id'] for item in valid_occurrences],
                        'result_reused': False})
                if invalid_occurrences:
                    excluded.append({'extractor': extractor, 'verifier': verifier,
                        'occurrence_ids': [item['occurrence_id'] for item in invalid_occurrences],
                        'reason': 'structurally_invalid_or_integrity_incident'})
        for verifier in EXTRACTORS:
            assigned_for_verifier = [item for item in assignments if item['verifier'] == verifier]
            if assigned_for_verifier:
                owner = assigned_for_verifier[0]
                for item in assigned_for_verifier:
                    item['result_reused'] = item is not owner
        aggregate_valid = any(item['structural_validation']['structurally_valid'] for item in occurrences)
        original_validation = candidate.get('structural_validation') or {}
        if original_validation.get('structurally_valid') != aggregate_valid:
            discrepancies.append({'candidate_id': candidate.get('candidate_id'), 'sample_id': sample_id,
                'code': 'deduplicated_candidate_structural_validity_changed',
                'original': original_validation.get('structurally_valid'), 'revalidated': aggregate_valid})
        candidate['occurrences'] = occurrences
        candidate['assignments'] = assignments
        candidate['excluded_assignments'] = excluded
        candidate['assignment_provenance'] = assignments
        candidate['verifiers'] = sorted({item['verifier'] for item in assignments})
        candidate['structural_validation'] = {'structurally_valid': aggregate_valid,
            'decision': 'eligible_if_any_occurrence_valid' if aggregate_valid else 'excluded',
            'occurrence_count': len(occurrences),
            'valid_occurrences': sum(item['structural_validation']['structurally_valid'] for item in occurrences),
            'invalid_occurrences': sum(not item['structural_validation']['structurally_valid'] for item in occurrences),
            'issues': list(dict.fromkeys(code for item in occurrences
                for code in item['structural_validation'].get('issues', [])))}

    derived.update({'schema_version': 'exp-005-lite-manifest-derived-v2',
        'derived_from': {'manifest': 'manifest.json', 'sha256': original_hash},
        'derivation': {'method': 'offline-provenance-structural-revalidation-v2',
            'inference_performed': False, 'prompts_or_semantic_results_modified': False},
        'structural_discrepancies': discrepancies, 'integrity_incidents': incidents})
    write_json(derived_manifest_path(), derived)
    return derived, discrepancies, incidents


def _attempt_files(extractor, sample_id):
    folder = EXP4 / 'runs' / extractor / sample_id
    return sorted(folder.glob('attempt-*.json')) if folder.is_dir() else []


def _candidate_identity(sample_id, field_id, value, normalized, bundle_fp, evidence_ids):
    citations = None if not isinstance(evidence_ids, list) else sorted(
        {json.dumps(item, ensure_ascii=False, sort_keys=True) for item in evidence_ids})
    return {'sample_id': sample_id, 'field_id': field_id, 'value': value,
        'normalized_value': normalized, 'bundle_fingerprint': bundle_fp,
        'evidence_ids': citations if citations is not None else evidence_ids}


def _reference_evidence(row, bundle):
    ids = set((row.get('reference') or {}).get('evidence_ids') or [])
    return [item for item in bundle.data.get('evidence', []) if item.get('evidence_id') in ids]


def _append_provenance(record, provenance):
    """Deduplica la inferencia, pero conserva cada procedencia de extracción."""
    if provenance not in record['provenance']:
        record['provenance'].append(provenance)


def prepare():
    source_manifest_path = EXP4 / 'manifest.json'
    source = read_json(source_manifest_path)
    if source.get('experiment_id') != 'EXP-004-LITE' or len(source.get('rows', [])) != 20:
        raise RuntimeError('EXP-004 debe aportar sus mismos 20 pares experimentales.')
    exp2_manifest_path = ROOT / 'reports/exp-002-lite/manifest.json'
    exp3_manifest_path = ROOT / 'reports/exp-003-lite/manifest.json'
    exp2_manifest, exp3_manifest = read_json(exp2_manifest_path), read_json(exp3_manifest_path)
    for source_key, path in (('EXP-002', exp2_manifest_path), ('EXP-003', exp3_manifest_path)):
        registered = (source.get('source_manifests') or {}).get(source_key, {}).get('sha256')
        if registered and registered != sha256_file(path):
            raise RuntimeError(f"El manifiesto fuente {source_key} cambió desde EXP-004.")
    identity = lambda rows: [(row['sample_id'], row['call_id'], row['field_id']) for row in rows]
    source_identity = identity(source['rows'])
    if source_identity != identity(exp2_manifest.get('rows', [])) or source_identity != identity(exp3_manifest.get('rows', [])):
        raise RuntimeError('Los casos de EXP-004 no coinciden exactamente con EXP-002 y EXP-003.')
    source_hash = sha256_file(source_manifest_path)
    source_bundle_rows = {row['sample_id']: row for row in exp3_manifest['rows']}
    unique = {}
    source_results = []
    case_payloads = []
    planned = Counter()
    for row in source['rows']:
        bundle_path = ROOT / row['bundle_path']
        bundle = EvidenceBundle.load(bundle_path)
        bundle_fp = bundle.data['identity']['content_fingerprint']
        if bundle_fp != row['bundle_fingerprint']:
            raise RuntimeError(f"Fingerprint de bundle EXP-003 incorrecto: {row['sample_id']}")
        exp3_row = source_bundle_rows[row['sample_id']]
        if row['bundle_path'] != exp3_row['bundle_path'] or bundle_fp != exp3_row['bundle_fingerprint']:
            raise RuntimeError(f"EXP-004 no reutiliza el bundle registrado por EXP-003: {row['sample_id']}")
        if bundle.data.get('retrieval', {}).get('retriever') != 'weighted-rrf-v1':
            raise RuntimeError(f"Bundle sin recuperación contextualizada EXP-003: {row['sample_id']}")
        context = row.get('call_context') or bundle.data.get('query', {}).get('call_context')
        if not context:
            raise RuntimeError(f"Falta CallContext: {row['sample_id']}")
        CallContext.from_mapping(context)
        if context != bundle.data.get('query', {}).get('call_context'):
            raise RuntimeError(f"CallContext distinto entre EXP-004 y bundle EXP-003: {row['sample_id']}")
        if str(context.get('identifier')) != str(row['call_id']):
            raise RuntimeError(f"CallContext no corresponde al caso: {row['sample_id']}")
        case_info = {'sample_id': row['sample_id'], 'call_id': row['call_id'],
            'call_title': row.get('call_title'), 'field_id': row['field_id'],
            'call_context': context, 'bundle_path': row['bundle_path'],
            'bundle_fingerprint': bundle_fp, 'reference': row.get('reference'),
            'bundle_hash': sha256_file(bundle_path)}
        case_payloads.append(case_info)
        for extractor in EXTRACTORS:
            attempts = _attempt_files(extractor, row['sample_id'])
            if not attempts:
                source_results.append({'sample_id': row['sample_id'], 'extractor': extractor,
                    'status': 'source_attempt_missing', 'candidate_ids': []})
                continue
            artifact_path = attempts[-1]
            artifact_hash = sha256_file(artifact_path)
            attempt = read_json(artifact_path)
            case_matches = (attempt.get('sample_id') == row['sample_id'] and
                attempt.get('call_id') == row['call_id'] and attempt.get('field_id') == row['field_id'] and
                attempt.get('model_key') == extractor)
            validation = attempt.get('candidate_validation') or {}
            candidates = validation.get('candidates') or []
            candidate_ids = []
            for candidate in candidates:
                value = candidate.get('value_text')
                normalization = candidate.get('normalization') or {}
                normalized = normalization.get('normalized_value')
                identity = _candidate_identity(row['sample_id'], row['field_id'], value,
                    normalized, bundle_fp, candidate.get('evidence_ids'))
                cid = fingerprint(identity)
                candidate_ids.append(cid)
                decision = structural_decision(candidate, expected_sample_id=row['sample_id'],
                    row=case_info, bundle=bundle)
                if not case_matches:
                    decision['structurally_valid'] = False
                    decision['decision'] = 'excluded_structural'
                    decision['issues'].append('source_artifact_case_identity_mismatch')
                record = unique.setdefault(cid, {'candidate_id': cid, 'case': case_info,
                    'value_original': value, 'normalized_value': normalized,
                    'normalization_status': normalization.get('normalization_status'),
                    'normalization_issues': normalization.get('issues', []),
                    'evidence_ids': candidate.get('evidence_ids') or [],
                    'bundle_fingerprint': bundle_fp, 'candidate_fingerprint': cid,
                    'structural_validation': decision, 'provenance': [],
                    'verifiers': [], 'deduplicated_from': []})
                if record['candidate_fingerprint'] != cid:
                    raise RuntimeError('Colisión de fingerprint de candidato.')
                provenance = {'extractor': extractor, 'source_artifact': str(artifact_path.relative_to(ROOT)),
                    'source_artifact_sha256': artifact_hash, 'candidate_index': candidate.get('candidate_index'),
                    'raw_candidate': candidate.get('raw_candidate'),
                    'source_candidate_structurally_valid': candidate.get('structurally_valid') is True}
                _append_provenance(record, provenance)
                assignment = record.setdefault('_assignments', [])
                for verifier in EXTRACTORS:
                    if verifier != extractor:
                        pair = {'extractor': extractor, 'verifier': verifier}
                        if pair not in assignment:
                            assignment.append(pair)
                        planned[(extractor, verifier, row['field_id'])] += 1
                if decision['structurally_valid']:
                    for verifier in EXTRACTORS:
                        if any(p['extractor'] != verifier for p in record['provenance']):
                            if verifier not in record['verifiers']:
                                record['verifiers'].append(verifier)
            source_results.append({'sample_id': row['sample_id'], 'extractor': extractor,
                'source_artifact': str(artifact_path.relative_to(ROOT)),
                'source_artifact_sha256': artifact_hash, 'status': attempt.get('status'),
                'schema_valid': validation.get('schema_valid'),
                'candidate_ids': candidate_ids, 'candidate_count': len(candidates),
                'candidate_empty': len(candidates) == 0})

    # Assignments are built after provenance is complete to support duplicates across extractors.
    for record in unique.values():
        provenance_extractors = {item['extractor'] for item in record['provenance']}
        record['verifiers'] = sorted(verifier for verifier in EXTRACTORS
            if any(extractor != verifier for extractor in provenance_extractors))
        record['assignments'] = sorted({(item['extractor'], verifier)
            for item in record['provenance'] for verifier in EXTRACTORS
            if verifier != item['extractor']})
        record['assignments'] = [{'extractor': extractor, 'verifier': verifier}
            for extractor, verifier in record['assignments']]
        record['deduplicated_from'] = [{'extractor': item['extractor'],
            'candidate_index': item['candidate_index'], 'source_artifact': item['source_artifact']}
            for item in record['provenance']]
        record.pop('_assignments', None)

    manifest = {'schema_version': 'exp-005-lite-manifest-v1', 'preparation_version': PREPARATION_VERSION,
        'experiment_id': 'EXP-005-LITE',
        'source': {'experiment': 'EXP-004-LITE', 'manifest': str(source_manifest_path.relative_to(ROOT)),
            'manifest_sha256': source_hash, 'sample_fingerprint': source.get('sample_fingerprint'),
            'upstream_manifests': {
                'EXP-002-LITE': {'path': str(exp2_manifest_path.relative_to(ROOT)), 'sha256': sha256_file(exp2_manifest_path)},
                'EXP-003-LITE': {'path': str(exp3_manifest_path.relative_to(ROOT)), 'sha256': sha256_file(exp3_manifest_path)}}},
        'prompt_version': EXP005_PROMPT_VERSION, 'contract_version': EXP005_CONTRACT_VERSION,
        'judgment_schema': JUDGMENT_SCHEMA, 'models': MODELS,
        'generation_configuration': {'ollama': LOCAL, 'codex-cli': {'reasoning_effort': 'medium'}},
        'context_scope': 'cited_evidence_only_not_exhaustive', 'autoverification': False,
        'candidate_count_after_strict_deduplication': len(unique),
        'source_candidate_count': sum(len(item['candidate_ids']) for item in source_results),
        'planned_evaluations_by_pair': [
            {'extractor': extractor, 'verifier': verifier, 'field_id': field_id, 'planned': count}
            for (extractor, verifier, field_id), count in sorted(planned.items())],
        'cases': case_payloads, 'source_extractions': source_results,
        'candidates': list(unique.values())}
    refresh_preparation = False
    if manifest_path().exists():
        existing = read_json(manifest_path())
        if fingerprint(existing) != fingerprint(manifest):
            if existing.get('source', {}).get('manifest_sha256') != source_hash:
                raise RuntimeError('El manifiesto EXP-005 está congelado y EXP-004 cambió desde prepare.')
            if any((OUT / 'runs').rglob('attempt-*.json')):
                raise RuntimeError('No se puede actualizar el manifiesto con verificaciones ya iniciadas.')
            print('Actualizando la preparación offline EXP-005; no hay inferencias previas.')
            refresh_preparation = True
        else:
            print(f"Manifiesto congelado sin cambios: {manifest_path()}")
            return 0
    OUT.mkdir(parents=True, exist_ok=True)
    write_json(manifest_path(), manifest)
    queue_path = OUT / 'adjudication_queue.jsonl'
    if not queue_path.exists() or refresh_preparation:
        prior_adjudications = {}
        if queue_path.exists():
            for line in queue_path.read_text(encoding='utf-8').splitlines():
                if line.strip():
                    old_entry=json.loads(line)
                    prior_adjudications[old_entry['candidate_id']] = old_entry.get('adjudication') or {}
        with queue_path.open('w', encoding='utf-8') as stream:
            for item in manifest['candidates']:
                case = item['case']; bundle = EvidenceBundle.load(ROOT / case['bundle_path'])
                cited = [bundle.resolve_citation(eid) for eid in item['evidence_ids']
                    if any(e.get('evidence_id') == eid for e in bundle.data.get('evidence', []))]
                entry = {'candidate_id': item['candidate_id'], 'case': {key: case[key]
                    for key in ('sample_id', 'call_id', 'call_title', 'field_id', 'call_context')},
                    'value_original': item['value_original'], 'normalized_value': item['normalized_value'],
                    'evidence_ids': item['evidence_ids'], 'evidence': cited,
                    'reference_evidence_auxiliary': _reference_evidence(case, bundle),
                    'reference_astra_auxiliary': case.get('reference'), 'provenance': item['provenance'],
                    'adjudication': prior_adjudications.get(item['candidate_id']) or {
                        'grounding': None, 'concept': None, 'applicability': None,
                        'global_correctness': None, 'normalization_correct': None, 'observations': ''}}
                stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n')
    print(f"EXP-005 preparado offline: {len(case_payloads)} casos, "
        f"{manifest['source_candidate_count']} candidatos fuente, {len(unique)} candidatos únicos; "
        f"cola: {queue_path}")
    return 0


def _provider(verifier):
    model = MODELS[verifier]
    if verifier == 'luna':
        return CodexCLIProvider(model=model, reasoning_effort='medium'), None, None
    provider = OllamaProvider()
    identity = exp2._ensure_local_model_loaded(model, provider)
    return provider, identity, 8192


def _make_request(prompt, verifier):
    model = MODELS[verifier]
    if verifier == 'luna':
        return GenerationRequest(model=model, messages=prompt['messages'],
            json_schema=prompt['json_schema'], parameters={'reasoning_effort': 'medium'},
            prompt_id=prompt['sha256'], timeout_seconds=600)
    return GenerationRequest(model=model, messages=prompt['messages'],
        json_schema=prompt['json_schema'], parameters={'temperature': 0, 'think': False},
        prompt_id=prompt['sha256'], context_window=8192, seed=42, max_tokens=512,
        timeout_seconds=300)


def _result_files(verifier, candidate_id):
    directory = OUT / 'runs' / verifier / candidate_id
    return sorted(directory.glob('attempt-*.json')) if directory.is_dir() else []


def _recoverable(record):
    if record.get('status') == 'started':
        return True
    error = record.get('error') or {}
    kind, message = str(error.get('type', '')).lower(), str(error.get('message', '')).lower()
    return any(token in kind + ' ' + message for token in (
        'timeout', 'connect', 'temporar', 'quota', '429', 'rate limit', 'gpu_not_confirmed',
        'gpu_context', 'codex_cli_failed', 'codex_connectivity', 'readtimeout'))


def verify_frozen_assignment(item, verifier, extractor=None):
    """Devuelve incidencias de integridad; una lista vacía autoriza la llamada al proveedor."""
    incidents = []
    case = item.get('case') or {}
    if item.get('candidate_id') != item.get('candidate_fingerprint'):
        incidents.append(_issue('candidate_fingerprint_field_mismatch'))
    recomputed = fingerprint(_candidate_identity(case.get('sample_id'), case.get('field_id'),
        item.get('value_original'), item.get('normalized_value'), item.get('bundle_fingerprint'),
        item.get('evidence_ids')))
    if recomputed != item.get('candidate_id'):
        incidents.append(_issue('candidate_identity_fingerprint_mismatch',
            expected=item.get('candidate_id'), actual=recomputed))
    bundle_path = ROOT / str(case.get('bundle_path', ''))
    try:
        if not bundle_path.is_file():
            incidents.append(_issue('bundle_missing', path=str(bundle_path)))
        else:
            actual_hash = sha256_file(bundle_path)
            if actual_hash != case.get('bundle_hash'):
                incidents.append(_issue('bundle_sha256_mismatch', expected=case.get('bundle_hash'), actual=actual_hash))
            bundle = EvidenceBundle.load(bundle_path)
            actual_fp = bundle.data.get('identity', {}).get('content_fingerprint')
            if actual_fp != item.get('bundle_fingerprint'):
                incidents.append(_issue('bundle_fingerprint_mismatch', expected=item.get('bundle_fingerprint'), actual=actual_fp))
            if case.get('call_context') != bundle.data.get('query', {}).get('call_context'):
                incidents.append(_issue('call_context_bundle_mismatch'))
            try:
                CallContext.from_mapping(case.get('call_context') or {})
            except (TypeError, ValueError, KeyError) as exc:
                incidents.append(_issue('call_context_invalid', error_type=type(exc).__name__, message=str(exc)))
            if str((case.get('call_context') or {}).get('identifier')) != str(case.get('call_id')):
                incidents.append(_issue('call_context_target_mismatch'))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        incidents.append(_issue('bundle_integrity_read_error', error_type=type(exc).__name__, message=str(exc)))

    assignment_rows = [entry for entry in item.get('assignments', [])
        if entry.get('verifier') == verifier and (extractor is None or entry.get('extractor') == extractor)]
    eligible_occurrence_ids = {occurrence_id for entry in assignment_rows
        for occurrence_id in entry.get('occurrence_ids', [])}
    occurrences = {entry.get('occurrence_id'): entry for entry in item.get('occurrences', [])}
    if item.get('occurrences') and not eligible_occurrence_ids:
        incidents.append(_issue('no_structurally_valid_source_assignment', verifier=verifier, extractor=extractor))
    for occurrence_id in sorted(eligible_occurrence_ids):
        occurrence = occurrences.get(occurrence_id)
        if not occurrence:
            incidents.append(_issue('assigned_source_occurrence_missing', occurrence_id=occurrence_id))
            continue
        if not occurrence.get('structural_validation', {}).get('structurally_valid'):
            incidents.append(_issue('assigned_source_occurrence_not_valid', occurrence_id=occurrence_id))
        source_path = ROOT / str(occurrence.get('source_artifact', ''))
        if not source_path.is_file():
            incidents.append(_issue('source_artifact_missing', path=str(source_path), occurrence_id=occurrence_id))
            continue
        try:
            actual_hash = sha256_file(source_path)
        except OSError as exc:
            incidents.append(_issue('source_artifact_hash_read_error', path=str(source_path),
                occurrence_id=occurrence_id, error_type=type(exc).__name__, message=str(exc)))
            continue
        if actual_hash != occurrence.get('source_artifact_sha256'):
            incidents.append(_issue('source_artifact_sha256_mismatch', path=str(source_path),
                expected=occurrence.get('source_artifact_sha256'), actual=actual_hash,
                occurrence_id=occurrence_id))
            continue
        try:
            artifact = read_json(source_path)
            if (artifact.get('sample_id') != case.get('sample_id') or artifact.get('call_id') != case.get('call_id')
                    or artifact.get('field_id') != case.get('field_id')
                    or artifact.get('model_key') != occurrence.get('extractor')):
                incidents.append(_issue('source_artifact_case_identity_mismatch', occurrence_id=occurrence_id))
                continue
            candidate_rows = (artifact.get('candidate_validation') or {}).get('candidates')
            source_candidate = next((row for row in candidate_rows or []
                if row.get('candidate_index') == occurrence.get('candidate_index')), None)
            if not isinstance(source_candidate, dict) or source_candidate.get('raw_candidate') != occurrence.get('raw_candidate'):
                incidents.append(_issue('source_candidate_payload_mismatch', occurrence_id=occurrence_id))
                continue
            source_identity = fingerprint(_candidate_identity(case.get('sample_id'), case.get('field_id'),
                source_candidate.get('value_text'), (source_candidate.get('normalization') or {}).get('normalized_value'),
                item.get('bundle_fingerprint'), source_candidate.get('evidence_ids')))
            if source_identity != item.get('candidate_id'):
                incidents.append(_issue('source_candidate_fingerprint_mismatch', occurrence_id=occurrence_id,
                    expected=item.get('candidate_id'), actual=source_identity))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            incidents.append(_issue('source_artifact_read_error', occurrence_id=occurrence_id,
                error_type=type(exc).__name__, message=str(exc)))
    return incidents


def _persist_runner_error(item, verifier, error, *, phase, retry_errors=False):
    candidate_id = item['candidate_id']
    directory = OUT / 'runs' / verifier / candidate_id
    directory.mkdir(parents=True, exist_ok=True)
    paths = _result_files(verifier, candidate_id)
    prior = [read_json(path) for path in paths]
    if any(record.get('status') == 'completed' for record in prior):
        return 'preserved'
    stale_structural = prior and all(record.get('status') in {'excluded_structural','integrity_incident'} for record in prior)
    if prior and not stale_structural and (not retry_errors or not all(_recoverable(record) for record in prior)):
        return 'error_preserved'
    if len(paths) >= 2:
        return 'retry_limit'
    number = len(paths) + 1
    record = {'schema_version': 'exp-005-verification-attempt-v1', 'experiment_id': 'EXP-005-LITE',
        'candidate_id': candidate_id, 'verifier': verifier, 'model': MODELS[verifier],
        'attempt': number, 'status': 'technical_error', 'phase': phase,
        'error': {'type': type(error).__name__, 'message': str(error)},
        'inference_invoked': False, 'started_at': time.time(),
        'call_id': (item.get('case') or {}).get('call_id'), 'field_id': (item.get('case') or {}).get('field_id')}
    write_json(directory / f'attempt-{number:03}.json', record)
    return 'technical_error'


def _run_one(item, verifier, provider, gpu_identity, *, extractor=None, retry_errors=False):
    cid = item['candidate_id']; directory = OUT / 'runs' / verifier / cid
    directory.mkdir(parents=True, exist_ok=True)
    prior_paths = _result_files(verifier, cid)
    prior = []
    for path in prior_paths:
        try:
            old = read_json(path)
        except (OSError, ValueError, TypeError):
            return 'error_preserved'
        prior.append(old)
        if old.get('status') == 'completed':
            return 'preserved'
        if old.get('status') in {'invalid_response', 'truncated'}:
            return old['status']
    stale_structural = prior and all(record.get('status') in {'excluded_structural','integrity_incident'} for record in prior)
    if prior_paths and not stale_structural and (not retry_errors or not all(_recoverable(record) for record in prior)):
        return 'error_preserved'
    if len(prior_paths) >= 2:
        return 'retry_limit'
    attempt_number = len(prior_paths) + 1
    case = item['case']
    decision = item['structural_validation']
    matching_assignment = [entry for entry in item.get('assignments', [])
        if entry.get('verifier') == verifier and (extractor is None or entry.get('extractor') == extractor)]
    if not decision['structurally_valid'] or (item.get('occurrences') and not matching_assignment):
        # A deterministic exclusion is persisted and never sent to an LLM.
        record = {'schema_version': 'exp-005-verification-attempt-v1', 'experiment_id': 'EXP-005-LITE',
            'candidate_id': cid, 'verifier': verifier, 'attempt': attempt_number,
            'status': 'excluded_structural', 'deterministic_decision': decision,
            'inference_invoked': False, 'started_at': time.time()}
        write_json(directory / f'attempt-{attempt_number:03}.json', record)
        return 'excluded_structural'
    integrity_issues = verify_frozen_assignment(item, verifier, extractor)
    if integrity_issues:
        write_json(directory / f'attempt-{attempt_number:03}.json', {
            'schema_version': 'exp-005-verification-attempt-v1', 'experiment_id': 'EXP-005-LITE',
            'candidate_id': cid, 'verifier': verifier, 'attempt': attempt_number,
            'status': 'integrity_incident', 'integrity_issues': integrity_issues,
            'inference_invoked': False, 'bundle_fingerprint': item.get('bundle_fingerprint'),
            'started_at': time.time()})
        return 'integrity_incident'
    try:
        bundle = EvidenceBundle.load(ROOT / case['bundle_path'])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        write_json(directory / f'attempt-{attempt_number:03}.json', {
            'schema_version': 'exp-005-verification-attempt-v1', 'experiment_id': 'EXP-005-LITE',
            'candidate_id': cid, 'verifier': verifier, 'attempt': attempt_number,
            'status': 'integrity_incident', 'integrity_issues': [_issue('bundle_load_failed',
                error_type=type(exc).__name__, message=str(exc))], 'inference_invoked': False,
            'started_at': time.time()})
        return 'integrity_incident'
    candidate = {'value': item['value_original'], 'normalized_value': item['normalized_value'],
        'evidence_ids': item['evidence_ids']}
    prompt = build_verification_prompt(call_context=case['call_context'], field_id=case['field_id'],
        candidate=candidate, bundle=bundle)
    request = _make_request(prompt, verifier)
    preflight = generation_preflight(request)
    execution_fp = fingerprint({'candidate_id': cid, 'verifier': verifier, 'model': MODELS[verifier],
        'prompt_sha256': prompt['sha256'], 'schema': JUDGMENT_SCHEMA,
        'configuration': LOCAL if verifier != 'luna' else {'reasoning_effort': 'medium'}})
    started = time.time()
    record = {'schema_version': 'exp-005-verification-attempt-v1', 'experiment_id': 'EXP-005-LITE',
        'candidate_id': cid, 'sample_id': case['sample_id'], 'call_id': case['call_id'],
        'field_id': case['field_id'], 'verifier': verifier, 'provider': 'codex-cli' if verifier == 'luna' else 'ollama',
        'model': MODELS[verifier], 'attempt': attempt_number, 'status': 'started',
        'started_at': time.time(),
        'value_original': item['value_original'], 'normalized_value': item['normalized_value'],
        'normalization_status': item['normalization_status'], 'evidence_ids': item['evidence_ids'],
        'bundle_path': case['bundle_path'], 'bundle_fingerprint': item['bundle_fingerprint'],
        'call_context': case['call_context'], 'system_prompt': prompt['messages'][0]['content'],
        'user_prompt': prompt['messages'][1]['content'], 'messages': prompt['messages'],
        'original_schema': JUDGMENT_SCHEMA, 'transport_schema': None, 'prompt_version': EXP005_PROMPT_VERSION,
        'contract_version': EXP005_CONTRACT_VERSION, 'prompt_sha256': prompt['sha256'],
        'candidate_fingerprint': cid, 'execution_fingerprint': execution_fp,
        'requested_configuration': LOCAL if verifier != 'luna' else {'reasoning_effort': 'medium'},
        'effective_configuration': None, 'preflight': preflight, 'context_requested': request.context_window,
        'context_effective': None, 'gpu_confirmed': bool(gpu_identity),
        'gpu_identity': gpu_identity, 'model_identity': gpu_identity, 'inference_invoked': False,
        'raw_response': None, 'transport_response': None, 'restored_response': None,
        'restoration_error': None, 'validation': None, 'global_status': None,
        'acceptance': None, 'error': None,
        'input_tokens': None, 'output_tokens': None, 'reasoning_tokens': None,
        'finish_reason': None, 'latency_ms': None, 'provider_metadata': None}
    if not preflight['fits']:
        record.update(status='context_incident', error={'type': 'context_insufficient',
            'message': 'El preflight excede el contexto; no se llamó al proveedor.'},
            latency_ms=(time.time() - started) * 1000)
        write_json(directory / f'attempt-{attempt_number:03}.json', record)
        return 'context_incident'
    try:
        record['inference_invoked'] = True
        write_json(directory / f'attempt-{attempt_number:03}.json', record)
        generated = provider.generate(request)
        response = generated.response
        original_response = generated.transport_response if verifier == 'luna' and generated.transport_response is not None else response
        record.update({'raw_response': original_response, 'transport_response': generated.transport_response,
            'restored_response': response,
            'restoration_error': generated.restoration_error,
            'transport_schema': generated.effective_schema,
            'provider_metadata': generated.__dict__, 'effective_configuration': generated.effective_parameters,
            'model_identity': generated.effective_model or gpu_identity,
            'context_effective': ((generated.effective_model or {}).get('gpu_execution') or {}).get('context_length'),
            'gpu_confirmed': verifier == 'luna' or (((generated.effective_model or {}).get('gpu_execution') or {}).get('processor') == '100% GPU'),
            'input_tokens': generated.input_tokens, 'output_tokens': generated.output_tokens,
            'reasoning_tokens': generated.reasoning_tokens, 'finish_reason': generated.finish_reason,
            'latency_ms': generated.total_ms or (time.time() - started) * 1000})
        if generated.error:
            record.update(status='technical_error', error=generated.error)
        elif generated.restoration_error:
            record.update(status='technical_error', error={'type': 'schema_restoration_error',
                'details': generated.restoration_error})
        elif verifier != 'luna' and record['gpu_confirmed'] is not True:
            record.update(status='technical_error', error={'type': 'gpu_postcheck_failed',
                'message': 'La respuesta del runtime no confirma ejecución íntegra en GPU.'})
        elif generated.finish_reason in {'length', 'max_tokens'}:
            record.update(status='truncated', error={'type': 'response_truncated',
                'message': generated.finish_reason})
        else:
            validation = validate_judgment(response)
            record['validation'] = validation
            if not validation['schema_valid']:
                record.update(status='invalid_response', error={'type': 'contract_invalid',
                    'details': validation['errors']})
            else:
                judgment = validation['parsed']
                global_status = derive_global_status(judgment)
                record.update(status='completed', judgment=judgment, global_status=global_status,
                    acceptance=acceptance_policy(global_status, True))
    except Exception as exc:
        record.update(status='technical_error', error={'type': type(exc).__name__, 'message': str(exc)},
            latency_ms=(time.time() - started) * 1000)
    record['processing_latency_ms'] = (time.time() - started) * 1000
    record['provider_latency_ms'] = generated.total_ms if 'generated' in locals() else None
    record['completed_at'] = time.time()
    write_json(directory / f'attempt-{attempt_number:03}.json', record)
    return record['status']


def run(extractor=None, verifier=None, *, run_all=False, retry_errors=False, limit=None):
    manifest, _, _ = derive_manifest_offline()
    combinations = [(assignment['extractor'], assignment['verifier'])
        for candidate in manifest['candidates'] for assignment in candidate['assignments']]
    wanted = sorted(set(combinations), key=lambda x: (x[1], x[0])) if run_all else [(extractor, verifier)]
    completed_errors = 0
    for extractor_key, verifier_key in wanted:
        if extractor_key not in EXTRACTORS or verifier_key not in EXTRACTORS or extractor_key == verifier_key:
            raise ValueError('Combinación extractor/verificador inválida o autoverificación no permitida.')
        candidates = [item for item in manifest['candidates']
            if {'extractor': extractor_key, 'verifier': verifier_key} in item['assignments']]
        if limit is not None:
            candidates = candidates[:limit]
        lock_key = 'ollama-gpu' if verifier_key != 'luna' else 'codex-cli'
        lock_path = OUT / f'.exp005-{lock_key}.lock'
        OUT.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a+') as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(f'Ya hay una ejecución EXP-005 activa con {verifier_key}.') from exc
            try:
                try:
                    provider, gpu_identity, _ = _provider(verifier_key)
                except Exception as exc:
                    for index, item in enumerate(candidates, 1):
                        status = _persist_runner_error(item, verifier_key, exc,
                            phase='provider_setup', retry_errors=retry_errors)
                        completed_errors += status not in {'preserved', 'excluded_structural'}
                        print(f"EXP-005 | {extractor_key}/{verifier_key} | {index}/{len(candidates)} | "
                            f"{item['case']['sample_id']} | {item['candidate_id'][:10]} | {status}", flush=True)
                    continue
                for index, item in enumerate(candidates, 1):
                    try:
                        status = _run_one(item, verifier_key, provider, gpu_identity,
                            extractor=extractor_key, retry_errors=retry_errors)
                    except Exception as exc:
                        status = _persist_runner_error(item, verifier_key, exc,
                            phase='candidate_runner', retry_errors=retry_errors)
                    completed_errors += status in {'technical_error', 'context_incident',
                        'integrity_incident', 'invalid_response', 'truncated',
                        'error_preserved', 'retry_limit', 'started'}
                    print(f"EXP-005 | {extractor_key}/{verifier_key} | {index}/{len(candidates)} | "
                        f"{item['case']['sample_id']} | {item['candidate_id'][:10]} | {status}", flush=True)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    return 1 if completed_errors else 0


def _latest_attempt(verifier, candidate_id):
    paths = _result_files(verifier, candidate_id)
    return read_json(paths[-1]) if paths else None


def _attempt_history(verifier, candidate_id, incidents):
    history = []
    for path in _result_files(verifier, candidate_id):
        try:
            record = read_json(path)
            if not isinstance(record, dict):
                raise TypeError('El artefacto de intento no contiene un objeto JSON.')
            status = record.get('status')
            if status not in {'started','completed','excluded_structural','context_incident',
                    'integrity_incident','technical_error','invalid_response','truncated'}:
                incidents.append({'code':'unexpected_attempt_status','path':str(path),
                    'candidate_id':candidate_id,'verifier':verifier,'status':status})
            record['_artifact_path'] = str(path)
            record['_candidate_id'] = candidate_id
            history.append((path, record))
        except (OSError, ValueError, TypeError) as exc:
            incident = {'code':'invalid_attempt_artifact','path':str(path),
                'candidate_id':candidate_id,'verifier':verifier,
                'error_type':type(exc).__name__,'message':str(exc)}
            incidents.append(incident)
            history.append((path, {'status':'artifact_invalid','artifact_issue':incident,
                '_artifact_path':str(path),'_candidate_id':candidate_id,
                'inference_invoked':None, 'input_tokens':None, 'output_tokens':None,
                'reasoning_tokens':None, 'latency_ms':None}))
    return history


def _adjudications(incidents=None):
    incidents = incidents if incidents is not None else []
    path = OUT / 'adjudication_queue.jsonl'
    results = {}
    if path.is_file():
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if not line.strip(): continue
            try:
                item = json.loads(line)
                if not isinstance(item, dict) or not item.get('candidate_id'):
                    raise ValueError('La fila debe ser un objeto con candidate_id.')
                results[item['candidate_id']] = item.get('adjudication') or {}
            except (ValueError, TypeError) as exc:
                incidents.append({'code':'invalid_adjudication_row','path':str(path),
                    'line':number,'error_type':type(exc).__name__,'message':str(exc)})
    # Las adjudicaciones del visor son un archivo separado para preservar
    # intacta la cola congelada. El archivo externo prevalece por candidato.
    external = Path(os.getenv('EXP005_HUMAN_ADJUDICATIONS', OUT / 'adjudications-human.jsonl'))
    if external.is_file():
        for number, line in enumerate(external.read_text(encoding='utf-8').splitlines(), 1):
            if not line.strip(): continue
            try:
                item = json.loads(line)
                if not isinstance(item, dict) or not item.get('candidate_id'):
                    raise ValueError('La fila debe ser un objeto con candidate_id.')
                results[item['candidate_id']] = item.get('adjudication') or {}
            except (ValueError, TypeError) as exc:
                incidents.append({'code':'invalid_adjudication_row','path':str(external),
                    'line':number,'error_type':type(exc).__name__,'message':str(exc)})
    return results


def _kappa(left, right, categories):
    if not left: return None
    observed = sum(a == b for a, b in zip(left, right)) / len(left)
    left_counts, right_counts = Counter(left), Counter(right)
    expected = sum(left_counts[c] * right_counts[c] for c in categories) / (len(left) ** 2)
    return None if expected == 1 else (observed - expected) / (1 - expected)


def report():
    manifest, discrepancies, incidents = derive_manifest_offline()
    candidate_map = {item['candidate_id']: item for item in manifest.get('candidates', [])}
    history = {}
    for candidate in manifest.get('candidates', []):
        cid = candidate['candidate_id']
        for verifier in EXTRACTORS:
            history[(cid, verifier)] = _attempt_history(verifier, cid, incidents)
    latest = {key: items[-1][1] if items else None for key, items in history.items()}
    outcomes = {}
    for candidate in manifest.get('candidates', []):
        cid = candidate['candidate_id']
        for verifier in candidate.get('verifiers', []):
            raw = latest.get((cid, verifier))
            if raw and raw.get('status') in {'excluded_structural', 'integrity_incident'}:
                discrepancies.append({'candidate_id':cid,'verifier':verifier,
                    'code':'historical_nonsemantic_status_on_currently_eligible_unit',
                    'archived_status':raw.get('status')})
                outcomes[(cid,verifier)] = {'status':'pending',
                    'archived_attempt_status':raw.get('status'), 'inference_invoked':False}
            else:
                outcomes[(cid,verifier)] = raw
    paired, logical_pairs = [], set()
    owner_occurrence = {}
    for candidate in manifest.get('candidates', []):
        for verifier in EXTRACTORS:
            eligible = [occ for occ in candidate.get('occurrences', [])
                if verifier in occ.get('eligible_verifiers', [])]
            if eligible:
                owner_occurrence[(candidate['candidate_id'], verifier)] = eligible[0]['occurrence_id']
        for occurrence in candidate.get('occurrences', []):
            extractor = occurrence.get('extractor')
            for verifier in EXTRACTORS:
                if verifier == extractor:
                    continue
                is_valid = occurrence.get('structural_validation', {}).get('structurally_valid') is True
                integrity = bool(occurrence.get('integrity_issues')) or occurrence.get('structural_validation', {}).get('decision') == 'integrity_incident'
                attempt = latest.get((candidate['candidate_id'], verifier))
                outcome = outcomes.get((candidate['candidate_id'], verifier))
                history_rows = history.get((candidate['candidate_id'], verifier), [])
                archived_status = attempt.get('status') if attempt else None
                if not is_valid:
                    row_status = 'integrity_incident' if integrity else 'excluded_structural'
                    semantic = {}
                else:
                    row_status = (outcome or {}).get('status', 'pending')
                    semantic = (attempt.get('judgment') or {}) if row_status == 'completed' and attempt else {}
                logical_pairs.add((extractor, verifier, candidate['case']['field_id']))
                paired.append({'logical_assignment': True, 'candidate_id': candidate['candidate_id'],
                    'occurrence_id': occurrence.get('occurrence_id'),
                    'sample_id': candidate['case']['sample_id'], 'call_id': candidate['case']['call_id'],
                    'field_id': candidate['case']['field_id'], 'extractor': extractor, 'verifier': verifier,
                    'value_original': candidate.get('value_original'),
                    'normalized_value': json.dumps(candidate.get('normalized_value'), ensure_ascii=False),
                    'normalization_status': candidate.get('normalization_status'),
                    'normalization_issues': json.dumps(candidate.get('normalization_issues', []), ensure_ascii=False),
                    'evidence_ids': json.dumps(candidate.get('evidence_ids', []), ensure_ascii=False),
                    'bundle_fingerprint': candidate.get('bundle_fingerprint'),
                    'structural_valid': is_valid, 'structural_decision': occurrence.get('structural_validation', {}).get('decision'),
                    'structural_issues': json.dumps(occurrence.get('structural_validation', {}).get('issues', [])),
                    'status': row_status, 'archived_attempt_status': archived_status if not is_valid or (outcome or {}).get('archived_attempt_status') else None,
                    'result_reused': is_valid and occurrence.get('occurrence_id') != owner_occurrence.get((candidate['candidate_id'], verifier)),
                    **{key: semantic.get(key) for key in DIMENSIONS},
                    'global_status': attempt.get('global_status') if semantic else None,
                    'acceptance': attempt.get('acceptance') if semantic else None,
                    'explanation': semantic.get('explanation'),
                    'inference_invoked': outcome.get('inference_invoked') if outcome else None,
                    'input_tokens': attempt.get('input_tokens') if attempt else None,
                    'output_tokens': attempt.get('output_tokens') if attempt else None,
                    'reasoning_tokens': attempt.get('reasoning_tokens') if attempt else None,
                    'latency_ms': attempt.get('latency_ms') if attempt else None,
                    'issues': json.dumps({'structural': occurrence.get('structural_validation', {}).get('issues'),
                        'integrity': occurrence.get('integrity_issues'),
                        'validation': ((attempt.get('validation') or {}).get('errors') if attempt else None),
                        'error': attempt.get('error') if attempt else None}, ensure_ascii=False, sort_keys=True)})

    # Registros conservados que ya no tienen una asignación válida permanecen visibles como históricos.
    for (cid, verifier), entries in history.items():
        candidate = candidate_map.get(cid)
        if not candidate or not entries:
            continue
        has_logical_row = any(row['candidate_id'] == cid and row['verifier'] == verifier for row in paired)
        if verifier not in candidate.get('verifiers', []) and not has_logical_row:
            attempt = entries[-1][1]
            paired.append({'logical_assignment': False, 'candidate_id': cid,
                'sample_id': candidate['case'].get('sample_id'), 'call_id': candidate['case'].get('call_id'),
                'field_id': candidate['case'].get('field_id'), 'extractor': None, 'verifier': verifier,
                'value_original': candidate.get('value_original'), 'normalized_value': json.dumps(candidate.get('normalized_value')),
                'evidence_ids': json.dumps(candidate.get('evidence_ids', [])),
                'bundle_fingerprint': candidate.get('bundle_fingerprint'), 'structural_valid': False,
                'structural_decision': 'archived_unassigned', 'status': 'archived_unassigned',
                'archived_attempt_status': attempt.get('status'), 'result_reused': False,
                'global_status': None, 'grounding': None, 'concept': None, 'applicability': None,
                'inference_invoked': attempt.get('inference_invoked'),
                'issues': json.dumps({'code':'result_has_no_valid_current_assignment'}, ensure_ascii=False)})
            incidents.append({'code':'result_has_no_valid_current_assignment','candidate_id':cid,
                'verifier':verifier,'archived_status':attempt.get('status')})

    # Archivo de intentos huérfanos o con IDs no presentes en el manifiesto original.
    for verifier in EXTRACTORS:
        for path in sorted((OUT / 'runs' / verifier).glob('*/*/attempt-*.json')):
            candidate_id = path.parent.name
            if candidate_id not in candidate_map:
                incidents.append({'code':'orphan_verification_artifact','path':str(path),
                    'candidate_id':candidate_id,'verifier':verifier})

    def valid_units(verifier, field_id=None):
        return {candidate['candidate_id']: outcomes.get((candidate['candidate_id'], verifier))
            for candidate in manifest.get('candidates', [])
            if verifier in candidate.get('verifiers', []) and
            (field_id is None or candidate.get('case', {}).get('field_id') == field_id)}

    def numeric(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def summarize_consumption(attempts, successful_unit_ids=None):
        calls = [item for item in attempts if item.get('inference_invoked') is True]
        successful_ids = set(successful_unit_ids or ())
        successful_calls = [item for item in calls if item.get('_candidate_id') in successful_ids]
        output = {'physical_calls':len(calls), 'physical_retries':max(0, len(calls)-len({item.get('_candidate_id', item.get('candidate_id')) for item in calls}))}
        for key in ('input_tokens','output_tokens','reasoning_tokens'):
            values = [item[key] for item in calls if numeric(item.get(key))]
            output[key + '_total'] = sum(values) if values else None
            output[key + '_measured_calls'] = len(values)
            output[key + '_unknown_calls'] = len(calls)-len(values)
            successful_values = [item[key] for item in successful_calls if numeric(item.get(key))]
            output['successful_units_' + key + '_total'] = sum(successful_values) if successful_values else None
            output['successful_units_' + key + '_measured_calls'] = len(successful_values)
            output['successful_units_' + key + '_unknown_calls'] = len(successful_calls)-len(successful_values)
        def duration(item):
            metadata = item.get('provider_metadata') or {}
            value = item.get('provider_latency_ms')
            if not numeric(value): value = metadata.get('total_ms')
            if not numeric(value): value = item.get('latency_ms')
            return value if numeric(value) else None
        latencies = [duration(item) for item in calls if duration(item) is not None]
        successful = [duration(item) for item in calls if item.get('status') == 'completed' and duration(item) is not None]
        failed = [duration(item) for item in calls if item.get('status') != 'completed' and duration(item) is not None]
        processing = [item['processing_latency_ms'] for item in calls if numeric(item.get('processing_latency_ms'))]
        successful_unit_latency = [duration(item) for item in successful_calls if duration(item) is not None]
        output.update({'latency_mean_ms':sum(latencies)/len(latencies) if latencies else None,
            'latency_median_ms':statistics.median(latencies) if latencies else None,
            'completed_latency_mean_ms':sum(successful)/len(successful) if successful else None,
            'completed_latency_median_ms':statistics.median(successful) if successful else None,
            'failed_latency_mean_ms':sum(failed)/len(failed) if failed else None,
            'failed_latency_median_ms':statistics.median(failed) if failed else None,
            'successful_units_latency_mean_ms':sum(successful_unit_latency)/len(successful_unit_latency) if successful_unit_latency else None,
            'successful_units_latency_median_ms':statistics.median(successful_unit_latency) if successful_unit_latency else None,
            'successful_units_latency_measured_calls':len(successful_unit_latency),
            'successful_units_latency_unknown_calls':len(successful_calls)-len(successful_unit_latency),
            'processing_latency_mean_ms':sum(processing)/len(processing) if processing else None,
            'processing_latency_median_ms':statistics.median(processing) if processing else None,
            'latency_measured_calls':len(latencies), 'latency_unknown_calls':len(calls)-len(latencies),
            'processing_latency_measured_calls':len(processing),
            'processing_latency_unknown_calls':len(calls)-len(processing)})
        return output

    all_attempts_by_verifier = {}
    for verifier in EXTRACTORS:
        rows = []
        for (cid, model), items in history.items():
            if model == verifier:
                rows.extend(record for _, record in items)
        all_attempts_by_verifier[verifier] = rows

    metrics = []
    group_keys = {(extractor, verifier, case['field_id']) for case in manifest.get('cases', [])
        for extractor in EXTRACTORS for verifier in EXTRACTORS if extractor != verifier}
    for extractor, verifier, field_id in sorted(group_keys):
        assignments = [row for row in paired if row.get('logical_assignment') and
            row['extractor'] == extractor and row['verifier'] == verifier and row['field_id'] == field_id]
        evaluable = [row for row in assignments if row.get('structural_valid')]
        ids = sorted({row['candidate_id'] for row in evaluable})
        unit_results = [outcomes.get((cid, verifier)) for cid in ids]
        semantic = [item for item in unit_results if item and item.get('status') == 'completed']
        statuses = Counter(item.get('status') if item else 'pending' for item in unit_results)
        excluded_rows = [row for row in assignments if not row.get('structural_valid')]
        owner_cids = {cid for cid in ids if owner_occurrence.get((cid, verifier)) and
            next((occ.get('extractor') for occ in candidate_map[cid].get('occurrences', [])
                if occ.get('occurrence_id') == owner_occurrence[(cid, verifier)]), None) == extractor}
        physical = [record for cid in owner_cids for _, record in history.get((cid, verifier), [])]
        source_rows = [row for row in manifest.get('source_extractions', []) if row.get('extractor') == extractor
            and next((case.get('field_id') for case in manifest.get('cases', [])
                if case.get('sample_id') == row.get('sample_id')), None) == field_id]
        state_counts = Counter(item.get('global_status') for item in semantic)
        extraction_valid_empty = sum(row.get('candidate_count') == 0 and row.get('status') == 'completed'
            and row.get('schema_valid') is True for row in source_rows)
        extraction_invalid_empty = sum(row.get('candidate_count') == 0 and not (
            row.get('status') == 'completed' and row.get('schema_valid') is True) for row in source_rows)
        reused_rows = sum(row.get('result_reused') is True for row in evaluable)
        successful_textual = sum(bool(item and item.get('global_status') == 'supported') for item in unit_results)
        successful_normalized = sum(bool(item and item.get('global_status') == 'supported' and
            candidate_map[cid].get('normalization_status') == 'normalized') for cid,item in zip(ids, unit_results))
        successful_ids = {cid for cid,item in zip(ids,unit_results) if item and item.get('status')=='completed'}
        consumption = summarize_consumption(physical,successful_ids)
        metrics.append({'model':verifier,'extractor':extractor,'field_id':field_id,
            'source_cases':len(source_rows),'source_cases_with_candidates':sum((r.get('candidate_count') or 0)>0 for r in source_rows),
            'valid_empty_extractions':extraction_valid_empty,'invalid_or_missing_empty_extractions':extraction_invalid_empty,
            'source_candidates':sum(r.get('candidate_count') or 0 for r in source_rows),
            'planned_logical_evaluations':len(assignments),'structurally_excluded':len(excluded_rows),
            'evaluations_reused':reused_rows,'unique_candidate_verifier_units':len(ids),
            'inference_calls':consumption['physical_calls'],'inference_retries':consumption['physical_retries'],
            'completed_verifications':sum(bool(item and item.get('status')=='completed') for item in unit_results),
            'valid_responses':len(semantic),'invalid_responses':statuses['invalid_response'],
            'technical_errors':statuses['technical_error']+statuses['artifact_invalid'],
            'truncations':statuses['truncated'],'context_incidents':statuses['context_incident'],
            'integrity_incidents':statuses['integrity_incident'],'pending':statuses['pending']+statuses['started'],
            'supported':state_counts['supported'],'partially_supported':state_counts['partially_supported'],
            'indeterminate':state_counts['indeterminate'],'unsupported':state_counts['unsupported'],
            'confirmed_textual':successful_textual,'confirmed_normalized':successful_normalized,
            **{key:value for key,value in consumption.items() if key not in {'physical_calls','physical_retries'}}})

    # Agregados por verificador: las llamadas se cuentan una vez por intento físico, con sus reintentos.
    for verifier in EXTRACTORS:
        for field_id in sorted({case['field_id'] for case in manifest.get('cases', [])}):
            candidate_ids = {c['candidate_id'] for c in manifest.get('candidates', [])
                if c.get('case', {}).get('field_id') == field_id}
            units = valid_units(verifier, field_id)
            unit_results = list(units.values())
            semantic = [item for item in unit_results if item and item.get('status') == 'completed']
            statuses = Counter(item.get('status') if item else 'pending' for item in unit_results)
            logical = [row for row in paired if row.get('logical_assignment') and row['verifier']==verifier and row['field_id']==field_id]
            physical = [record for cid in candidate_ids for _,record in history.get((cid,verifier),[])]
            source_rows = [r for r in manifest.get('source_extractions', []) if r.get('extractor') != verifier and
                next((case.get('field_id') for case in manifest.get('cases', [])
                    if case.get('sample_id') == r.get('sample_id')),None)==field_id]
            distributions = Counter(item.get('global_status') for item in semantic)
            successful_ids = {cid for cid,item in units.items() if item and item.get('status')=='completed'}
            consumption = summarize_consumption(physical,successful_ids)
            metrics.append({'model':verifier,'extractor':'ALL','field_id':field_id,
                'source_cases':len(source_rows),'source_cases_with_candidates':sum((r.get('candidate_count') or 0)>0 for r in source_rows),
                'valid_empty_extractions':sum(r.get('candidate_count')==0 and r.get('status')=='completed' and r.get('schema_valid') is True for r in source_rows),
                'invalid_or_missing_empty_extractions':sum(r.get('candidate_count')==0 and not (r.get('status')=='completed' and r.get('schema_valid') is True) for r in source_rows),
                'uninterpretable_extractions':sum('candidate_count' not in r or r.get('candidate_count') is None for r in source_rows),
                'source_candidates':sum(r.get('candidate_count') or 0 for r in source_rows),
                'planned_logical_evaluations':len(logical),
                'structurally_excluded':sum(not row.get('structural_valid') for row in logical),
                'evaluations_reused':sum(row.get('result_reused') is True for row in logical),
                'unique_candidate_verifier_units':len(units),
                'inference_calls':consumption['physical_calls'],'inference_retries':consumption['physical_retries'],
                'completed_verifications':sum(bool(item and item.get('status')=='completed') for item in unit_results),
                'valid_responses':len(semantic),'invalid_responses':statuses['invalid_response'],
                'technical_errors':statuses['technical_error']+statuses['artifact_invalid'],
                'truncations':statuses['truncated'],'context_incidents':statuses['context_incident'],
                'integrity_incidents':statuses['integrity_incident'],'pending':statuses['pending']+statuses['started'],
                'supported':distributions['supported'],'partially_supported':distributions['partially_supported'],
                'indeterminate':distributions['indeterminate'],'unsupported':distributions['unsupported'],
                **{key:value for key,value in consumption.items() if key not in {'physical_calls','physical_retries'}}})

    agreements, by_candidate = [], defaultdict(dict)
    for candidate in manifest.get('candidates', []):
        for verifier in candidate.get('verifiers', []):
            outcome = outcomes.get((candidate['candidate_id'], verifier))
            if outcome and outcome.get('status') == 'completed':
                by_candidate[candidate['candidate_id']][verifier] = outcome
    for field_id in sorted({case['field_id'] for case in manifest.get('cases', [])}):
        for left, right in itertools.combinations(EXTRACTORS, 2):
            shared = [(candidate_map[cid], results[left], results[right]) for cid,results in by_candidate.items()
                if left in results and right in results and candidate_map[cid]['case']['field_id']==field_id]
            for dimension in (*DIMENSIONS,'global_status','acceptance_binary'):
                categories = DIMENSION_STATES if dimension in DIMENSIONS else (
                    ('supported','partially_supported','unsupported','indeterminate') if dimension=='global_status'
                    else ('accepted','not_accepted'))
                left_values, right_values = [], []
                for _, a, b in shared:
                    if dimension=='acceptance_binary':
                        left_values.append('accepted' if a.get('global_status')=='supported' else 'not_accepted')
                        right_values.append('accepted' if b.get('global_status')=='supported' else 'not_accepted')
                    elif dimension=='global_status':
                        left_values.append(a.get('global_status')); right_values.append(b.get('global_status'))
                    else:
                        left_values.append((a.get('judgment') or {}).get(dimension))
                        right_values.append((b.get('judgment') or {}).get(dimension))
                matrix={f'{a}|{b}':sum(x==a and y==b for x,y in zip(left_values,right_values))
                    for a in categories for b in categories}
                agreements.append({'field_id':field_id,'verifier_a':left,'verifier_b':right,
                    'dimension':dimension,'n':len(left_values),
                    'agreement':sum(a==b for a,b in zip(left_values,right_values))/len(left_values) if left_values else None,
                    'cohen_kappa':_kappa(left_values,right_values,categories),
                    'discrepancy_matrix':json.dumps(matrix,sort_keys=True)})

    adjudication = _adjudications(incidents)
    adjudication_metrics = []
    any_adjudication = False
    for verifier in EXTRACTORS:
        assigned = [c for c in manifest.get('candidates', []) if verifier in c.get('verifiers', [])]
        labelled = [c for c in assigned if isinstance(adjudication.get(c['candidate_id'], {}).get('global_correctness'), bool)]
        any_adjudication = any_adjudication or bool(labelled)
        if not labelled:
            continue
        results = [(c, adjudication[c['candidate_id']], outcomes.get((c['candidate_id'],verifier)),
            history.get((c['candidate_id'],verifier),[])) for c in labelled]
        evaluated = [(c,h,r,hs) for c,h,r,hs in results if any(rec.get('inference_invoked') is True for _,rec in hs)]
        valid = [(c,h,r,hs) for c,h,r,hs in results if r and r.get('status')=='completed']
        conclusive = [(c,h,r,hs) for c,h,r,hs in valid if r.get('global_status') in {'supported','unsupported'}]
        accepted = [(c,h,r,hs) for c,h,r,hs in valid if r.get('global_status')=='supported']
        tp=sum(h['global_correctness'] is True and r.get('global_status')=='supported' for _,h,r,_ in conclusive)
        fn=sum(h['global_correctness'] is True and r.get('global_status')=='unsupported' for _,h,r,_ in conclusive)
        fp=sum(h['global_correctness'] is False and r.get('global_status')=='supported' for _,h,r,_ in conclusive)
        tn=sum(h['global_correctness'] is False and r.get('global_status')=='unsupported' for _,h,r,_ in conclusive)
        adjudication_metrics.append({'verifier':verifier,'metric':'global_conclusive_binary',
            'assigned_adjudicated':len(labelled),'structurally_evaluable':len(labelled),
            'evaluated':len(evaluated),'valid_responses':len(valid),'conclusive':len(conclusive),
            'accepted':len(accepted),'partial':sum(r.get('global_status')=='partially_supported' for _,_,r,_ in valid),
            'indeterminate':sum(r.get('global_status')=='indeterminate' for _,_,r,_ in valid),
            'execution_coverage':len(evaluated)/len(labelled) if labelled else None,
            'valid_response_coverage':len(valid)/len(labelled) if labelled else None,
            'conclusive_coverage':len(conclusive)/len(labelled) if labelled else None,
            'acceptance_coverage':len(accepted)/len(labelled) if labelled else None,
            'acceptance_policy':'accepted=supported; rejected=unsupported; partial/indeterminate/errors excluded from binary confusion',
            'binary_denominator_conclusive':len(conclusive),'tp':tp,'fn':fn,'fp':fp,'tn':tn,
            'sensitivity':tp/(tp+fn) if tp+fn else None,'sensitivity_denominator':tp+fn,
            'specificity':tn/(tn+fp) if tn+fp else None,'specificity_denominator':tn+fp,
            'ppv':tp/(tp+fp) if tp+fp else None,'ppv_denominator':tp+fp,
            'npv':tn/(tn+fn) if tn+fn else None,'npv_denominator':tn+fn})
        for dimension in DIMENSIONS:
            pairs=[(h.get(dimension),(r.get('judgment') or {}).get(dimension))
                for _,h,r,_ in valid if h.get(dimension) in DIMENSION_STATES]
            adjudication_metrics.append({'verifier':verifier,'metric':f'{dimension}_exact_agreement',
                'assigned_adjudicated':len(labelled),'structurally_evaluable':len(labelled),
                'evaluated':len(evaluated),'valid_responses':len(pairs),
                'dimension_agreements':sum(a==b for a,b in pairs),'accuracy':sum(a==b for a,b in pairs)/len(pairs) if pairs else None,
                'accuracy_denominator':len(pairs),'valid_response_coverage':len(pairs)/len(labelled) if labelled else None,
                'confusion_matrix':json.dumps({f'{a}|{b}':sum(x==a and y==b for x,y in pairs)
                    for a in DIMENSION_STATES for b in DIMENSION_STATES},sort_keys=True)})

    # Consolidación informativa: nunca elimina afirmaciones independientes.
    consolidation=[]
    accepted_units=[(candidate,verifier,outcomes.get((candidate['candidate_id'],verifier)))
        for candidate in manifest.get('candidates',[]) for verifier in candidate.get('verifiers',[])
        if (outcomes.get((candidate['candidate_id'],verifier)) or {}).get('status')=='completed'
        and outcomes[(candidate['candidate_id'],verifier)].get('global_status')=='supported']
    groups=defaultdict(list)
    for candidate,verifier,_ in accepted_units:
        groups[(candidate['case']['sample_id'],verifier)].append(candidate)
    for (sample_id,verifier), candidates in sorted(groups.items()):
        unique_candidates={item['candidate_id']:item for item in candidates}
        items=list(unique_candidates.values())
        relations=[{'left':a['candidate_id'],'right':b['candidate_id'],
            'relation':compare_assertions(a['case']['field_id'],
                {'value':a.get('value_original'),'normalized_value':a.get('normalized_value')},
                {'value':b.get('value_original'),'normalized_value':b.get('normalized_value')})}
            for a,b in itertools.combinations(items,2)]
        consolidation.append({'sample_id':sample_id,'verifier':verifier,
            'candidate_ids':[item['candidate_id'] for item in items],
            'policy':'Preservar cada afirmación supported independientemente; no inferir contradicción.',
            'pairwise_relations':relations})

    # Fuentes: una lista vacía solo es válida si la extracción terminó y cumplió contrato.
    source_summary=[]
    for extractor in EXTRACTORS:
        rows=[item for item in manifest.get('source_extractions',[]) if item.get('extractor')==extractor]
        valid_empty=sum(item.get('candidate_count')==0 and item.get('status')=='completed' and item.get('schema_valid') is True for item in rows)
        invalid_empty=sum(item.get('candidate_count')==0 and not (item.get('status')=='completed' and item.get('schema_valid') is True) for item in rows)
        uninterpretable=sum('candidate_count' not in item or item.get('candidate_count') is None for item in rows)
        source_summary.append({'extractor':extractor,'source_cases':len(rows),
            'cases_with_candidates':sum((item.get('candidate_count') or 0)>0 for item in rows),
            'valid_empty_extractions':valid_empty,'invalid_or_missing_empty_extractions':invalid_empty,
            'uninterpretable_extractions':uninterpretable,
            'candidate_count':sum(item.get('candidate_count') or 0 for item in rows),
            'cases_pending':sum(item.get('status') in {'source_attempt_missing','failed','started'} for item in rows)})

    eligible_units=[(c,v) for c in manifest.get('candidates',[]) for v in c.get('verifiers',[])]
    all_pairs=sum(len(c.get('occurrences',[]))*2 for c in manifest.get('candidates',[]))
    excluded_evaluations=sum(1 for c in manifest.get('candidates',[]) for occurrence in c.get('occurrences',[])
        for verifier in EXTRACTORS if verifier!=occurrence.get('extractor')
        and verifier in occurrence.get('excluded_verifiers',[]))
    unique_unit_count=len(eligible_units)
    reused_evaluations=sum(row.get('result_reused') is True for row in paired if row.get('logical_assignment') and row.get('structural_valid'))
    physical_total=sum(item.get('inference_invoked') is True for records in all_attempts_by_verifier.values() for item in records)
    unit_statuses=Counter((outcomes.get((c['candidate_id'],v)) or {}).get('status','pending')
        for c,v in eligible_units)
    completed_units=unit_statuses['completed']
    pending_units=sum(unit_statuses[state] for state in ('pending','started','artifact_invalid'))

    OUT.mkdir(parents=True,exist_ok=True)
    _write_csv(OUT/'metrics.csv',metrics)
    _write_csv(OUT/'paired_comparison.csv',paired)
    _write_csv(OUT/'agreement.csv',agreements)
    write_json(OUT/'consolidation'/'candidate_relations.json',{'schema_version':'exp-005-consolidation-v2',
        'derived_manifest':'manifest-derived-v2.json','candidate_groups':consolidation})
    incidents_path=OUT/'integrity_incidents.jsonl'
    incidents_path.write_text(''.join(json.dumps(item,ensure_ascii=False,sort_keys=True)+'\n'
        for item in incidents+discrepancies),encoding='utf-8')
    manifest['structural_discrepancies']=discrepancies
    manifest['integrity_incidents']=incidents
    write_json(derived_manifest_path(),manifest)
    write_json(OUT/'adjudication_metrics.json',{'acceptance_definition':'accepted=supported; rejected=unsupported; '
        'partial/indeterminate/technical errors remain outside binary confusion',
        'available':any_adjudication,'metrics':adjudication_metrics})

    lines=['# EXP-005-LITE — Verificación semántica multidimensional','',
        f"Candidatos originales: {manifest.get('source_candidate_count')}; únicos: {len(manifest.get('candidates',[]))}.",
        f"Evaluaciones lógicas planificadas: {all_pairs}; exclusiones estructurales/integridad: {excluded_evaluations}; "
        f"evaluaciones reutilizadas por deduplicación: {reused_evaluations}; unidades únicas elegibles: {unique_unit_count}.",
        f"Llamadas físicas realizadas (incluye reintentos): {physical_total}; verificaciones completadas: {completed_units}; "
        f"pendientes: {pending_units}; truncadas: {unit_statuses['truncated']}; incidencias de contexto: {unit_statuses['context_incident']}; "
        f"errores técnicos/integridad: {unit_statuses['technical_error']+unit_statuses['integrity_incident']+unit_statuses['artifact_invalid']}; respuestas inválidas: {unit_statuses['invalid_response']}.",'',
        '| Extractor | Casos | Casos con candidatos | Extracciones vacías válidas | Vacías inválidas | Sin respuesta interpretable | Candidatos | Pendientes |',
        '|---|---:|---:|---:|---:|---:|---:|---:|']
    for item in source_summary:
        lines.append('| {extractor} | {source_cases} | {cases_with_candidates} | {valid_empty_extractions} | {invalid_or_missing_empty_extractions} | {uninterpretable_extractions} | {candidate_count} | {cases_pending} |'.format(**item))
    lines += ['', 'La extracción vacía solo se cuenta cuando la respuesta V3 es interpretable y conforme al esquema. Una respuesta ausente, inválida o truncada no equivale a una lista vacía.',
        'La aceptación semántica requiere `supported` en las tres dimensiones. Los resultados parciales, indeterminados y errores no se convierten en rechazos.',
        'La concordancia entre verificadores no mide exactitud. No se calculan métricas semánticas sin adjudicación.', '',
        '| Verificador | Extractor | Campo | Planificadas | Excluidas | Reutilizadas | Unidades únicas | Llamadas físicas | Completadas | Válidas | Inválidas | Parciales | Indeterminadas | Rechazadas | Contexto | Truncadas | Pendientes | Tokens entrada/salida/razón | Latencia media/mediana ms |',
        '|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for item in metrics:
        lines.append('| {model} | {extractor} | {field_id} | {planned_logical_evaluations} | {structurally_excluded} | {evaluations_reused} | {unique_candidate_verifier_units} | {inference_calls} | {completed_verifications} | {valid_responses} | {invalid_responses} | {partially_supported} | {indeterminate} | {unsupported} | {context_incidents} | {truncations} | {pending} | {input_tokens_total}/{output_tokens_total}/{reasoning_tokens_total} | {latency_mean_ms}/{latency_median_ms} |'.format(**item))
    lines += ['', f"Candidatos con adjudicación: {sum(item['assigned_adjudicated'] for item in adjudication_metrics if item['metric']=='global_conclusive_binary')} (solo asignados y estructuralmente evaluables).",
        'Las métricas de adjudicación usan `supported` como aceptación y `unsupported` como rechazo concluyente. `partial`, `indeterminate` y errores técnicos no se cuentan como falsos positivos o negativos.',
        f"Incidencias/discrepancias de integridad registradas: {len(incidents)+len(discrepancies)}.",
        'Resultados exploratorios: muestra pequeña, con candidatos agrupados por convocatoria-campo.']
    if adjudication_metrics:
        lines += ['', '| Verificador | Métrica | Asignados adjudicados | Evaluados | Respuesta válida | Concluyentes | Aceptados | Cobertura ejecución | Cobertura válida | Cobertura concluyente | Cobertura aceptación | TP/FN/FP/TN | Sensibilidad | Especificidad | VPP | VPN |']
        lines.append('|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|')
        for item in adjudication_metrics:
            lines.append(f"| {item.get('verifier')} | {item.get('metric')} | {item.get('assigned_adjudicated')} | "
                f"{item.get('evaluated')} | {item.get('valid_responses')} | {item.get('conclusive')} | "
                f"{item.get('accepted')} | {item.get('execution_coverage')} | {item.get('valid_response_coverage')} | "
                f"{item.get('conclusive_coverage')} | {item.get('acceptance_coverage')} | "
                f"{item.get('tp')}/{item.get('fn')}/{item.get('fp')}/{item.get('tn')} | "
                f"{item.get('sensitivity')} | {item.get('specificity')} | {item.get('ppv')} | {item.get('npv')} |")
    else:
        lines += ['', 'Sin adjudicación de referencia: no se calculan sensibilidad, especificidad, VPP ni VPN.']
    (OUT/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(f"Informe EXP-005 regenerado offline: {OUT/'REPORT.md'}")


def _write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text('', encoding='utf-8'); return
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer=csv.DictWriter(stream, fieldnames=keys); writer.writeheader(); writer.writerows(rows)


def export_diagnostics():
    report()
    manifest = load_manifest()
    target = OUT / 'EXP-005-LITE-diagnostics.zip'
    required = ['manifest.json','manifest-derived-v2.json','metrics.csv','paired_comparison.csv','agreement.csv',
        'integrity_incidents.jsonl','adjudication_queue.jsonl','adjudication_metrics.json','REPORT.md']
    paths = [OUT / item for item in required if (OUT / item).is_file()]
    if (EXP4 / 'manifest.json').is_file():
        paths.append(EXP4 / 'manifest.json')
    for folder in ('runs','consolidation'):
        base=OUT/folder
        if base.exists(): paths.extend(p for p in base.rglob('*') if p.is_file() and not p.name.endswith(('.tmp','.lock')))
    for item in manifest['cases']:
        bundle_path=ROOT/item['bundle_path']
        if bundle_path.is_file():
            paths.append(bundle_path)
    for extraction in manifest['source_extractions']:
        rel=extraction.get('source_artifact')
        if rel:
            path=ROOT/rel
            if path.is_file():
                paths.append(path)
    with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(set(paths)):
            if path.is_relative_to(OUT): name=str(path.relative_to(OUT))
            elif path.is_relative_to(EXP4): name='exp-004-source/'+str(path.relative_to(EXP4))
            else: name='evidence-bundles/'+path.name
            archive.write(path,name)
    print(f"Diagnósticos EXP-005: {target} ({len(paths)} archivos)")


def main(argv=None):
    parser=argparse.ArgumentParser(description='EXP-005-LITE: verificación multidimensional de candidatos')
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('prepare')
    run_parser=sub.add_parser('run')
    run_parser.add_argument('--extractor',choices=EXTRACTORS)
    run_parser.add_argument('--verifier',choices=EXTRACTORS)
    run_parser.add_argument('--all',action='store_true')
    run_parser.add_argument('--retry-errors',action='store_true')
    run_parser.add_argument('--limit',type=int)
    sub.add_parser('report'); sub.add_parser('export-diagnostics')
    args=parser.parse_args(argv)
    if args.command=='prepare': return prepare()
    if args.command=='report': report(); return 0
    if args.command=='export-diagnostics': export_diagnostics(); return 0
    if args.limit is not None and args.limit < 1: parser.error('--limit debe ser > 0')
    if args.all:
        if args.extractor or args.verifier: parser.error('--all no admite --extractor/--verifier')
        return run(run_all=True,retry_errors=args.retry_errors,limit=args.limit)
    if not args.extractor or not args.verifier: parser.error('run requiere --extractor y --verifier, o --all')
    if args.extractor==args.verifier: parser.error('No se permite autoverificación en EXP-005.')
    return run(args.extractor,args.verifier,retry_errors=args.retry_errors,limit=args.limit)


if __name__=='__main__':
    raise SystemExit(main())
