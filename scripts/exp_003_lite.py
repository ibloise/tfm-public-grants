#!/usr/bin/env python3
"""Reevaluación V2 de EXP-002 con bundles RAG contextualizados."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'scripts/exp_001_lite'))
sys.path.insert(0, str(ROOT / 'src'))

import exp_002_lite as runner
import lite_cli as exp001
from public_grants.call_context import resolve_call_context
from public_grants.extraction import load_field_catalog
from public_grants.rag.evidence import EvidenceBundle, EvidenceSelector
from public_grants.rag.retrieval import RetrievalQuery, RetrievalScope

OUT = ROOT / 'reports/exp-003-lite'
HISTORICAL = ROOT / 'reports/exp-002-lite'
CORPUS = ROOT / 'corpus_exp001'
CONFIG = ROOT / 'reports/exp-001-lite/experiment_config.json'
MANIFEST = 'manifest.json'


def digest_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_manifest():
    path = OUT / MANIFEST
    if not path.is_file():
        raise RuntimeError('Ejecute prepare-bundles primero.')
    return json.loads(path.read_text(encoding='utf-8'))


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n',
                    encoding='utf-8')
    temp.replace(path)


def prepare_bundles():
    original_path = HISTORICAL / MANIFEST
    original = json.loads(original_path.read_text(encoding='utf-8'))
    rows = original.get('rows') or []
    if len(rows) != 20 or len({row['sample_id'] for row in rows}) != 20:
        raise RuntimeError('El manifiesto histórico no contiene exactamente 20 pares únicos.')
    args = argparse.Namespace(corpus=CORPUS, config=CONFIG,
        output=ROOT / 'reports/exp-001-lite')
    retriever = exp001._retriever_objects(args, ('rrf',))['rrf']
    catalog = load_field_catalog()
    updated = []
    for source_row in rows:
        row = dict(source_row)
        scope = RetrievalScope(calls=(('sedia', row['call_id']),))
        context = resolve_call_context(CORPUS, 'sedia', row['call_id'], title=row.get('call_title'))
        bundle_path = OUT / 'bundles' / f"{row['sample_id']}.json"
        bundle = None
        if bundle_path.is_file():
            try:
                candidate = EvidenceBundle.load(bundle_path)
                query = candidate.data.get('query') or {}
                if (query.get('call_context') == context.to_dict() and
                    candidate.data.get('retrieval', {}).get('retriever') == 'weighted-rrf-v1'):
                    bundle = candidate
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        if bundle is None:
            query_text = ' '.join(catalog[row['field_id']].queries)
            retrieval = retriever.retrieve(RetrievalQuery(query_text, scope, top_k=30,
                call_context=context))
            bundle = EvidenceSelector().select(retrieval, purpose=f"field:{row['field_id']}")
            bundle.save(bundle_path)
        row['bundle_path'] = str(bundle_path.relative_to(ROOT))
        row['bundle_fingerprint'] = bundle.data['identity']['content_fingerprint']
        row['call_context'] = context.to_dict()
        updated.append(row)
        print(f"Bundle {len(updated)}/20 | {row['call_id']} | {row['field_id']} | "
              f"{row['sample_id']} | {bundle.data['retrieval']['retriever']}", flush=True)
    manifest = {'schema_version': 'exp-003-lite-manifest-v1',
        'experiment_id': 'EXP-003-LITE', 'source_experiment_id': 'EXP-002-LITE',
        'source_manifest': str(original_path.relative_to(ROOT)),
        'source_manifest_sha256': digest_file(original_path),
        'source_sample_fingerprint': original['sample_fingerprint'],
        'sample_fingerprint': runner.digest([{k: row[k] for k in ('sample_id','call_id','field_id')}
            for row in updated]),
        'pair_count': len(updated), 'variant': 'V2', 'contract': runner.CONTRACT_VERSION,
        'adapter': runner.ADAPTER_VERSION, 'models': runner.ALL_MODELS,
        'generation_configuration': {'ollama': {'temperature': 0, 'seed': 42,
            'context_window': runner.CONTEXT, 'max_tokens': runner.MAX_TOKENS, 'think': False},
            'codex-cli': {'reasoning_effort': 'medium'}},
        'retrieval': {'method': 'weighted-rrf-v1', 'top_k': 30,
            'context_version': 'call-context-v1', 'applicability_version': 'call-applicability-v1'},
        'rows': updated}
    _write_json(OUT / MANIFEST, manifest)
    print(f"Manifiesto EXP-003-LITE: {len(updated)} pares; {OUT / MANIFEST}")


def _set_runner():
    runner.OUT = OUT
    runner.EXPERIMENT_ID = 'EXP-003-LITE'


def run_model(model, retry_errors=False, limit=None):
    _set_runner()
    command = ['run', '--variant', 'v2', '--model', model]
    if limit is not None:
        command.extend(['--limit', str(limit)])
    if retry_errors:
        command.append('--retry-errors')
    return runner.main(command)


def _case_value(path, field_id):
    if not path:
        return None, None
    path = Path(path)
    path = path if path.is_absolute() else ROOT / path
    if not path.is_file():
        return None, None
    record = json.loads(path.read_text(encoding='utf-8'))
    fields = ((record.get('domain_validation') or {}).get('parsed') or {}).get('fields') or []
    field = next((item for item in fields if item.get('field') == field_id), {})
    value = field.get('value') if field.get('status') == 'extracted' else None
    return field.get('status'), value


def report():
    _set_runner()
    manifest = load_manifest()
    historical_manifest = json.loads((HISTORICAL / MANIFEST).read_text(encoding='utf-8'))
    if manifest['source_sample_fingerprint'] != historical_manifest['sample_fingerprint']:
        raise RuntimeError('El manifiesto fuente no coincide con EXP-002-LITE.')
    detailed = []
    summary = []
    for model in runner.ALL_MODELS:
        model_rows = []
        for row in manifest['rows']:
            new = runner._result_record(row, model, 'V2')
            old_row = next(item for item in historical_manifest['rows']
                if item['sample_id'] == row['sample_id'])
            runner.OUT = HISTORICAL
            old = runner._result_record(old_row, model, 'V2')
            runner.OUT = OUT
            old_status, old_value = _case_value(old.get('artifact'), row['field_id'])
            new_status, new_value = _case_value(new.get('artifact'), row['field_id'])
            both_values = old_status == new_status == 'extracted'
            same_value = runner.canonical(old_value) == runner.canonical(new_value) if both_values else None
            bundle = EvidenceBundle.load(ROOT / row['bundle_path'])
            counts = {}
            for item in bundle.data.get('evidence', []):
                label = (item.get('applicability') or {}).get('classification', 'unclassified')
                counts[label] = counts.get(label, 0) + 1
            context_incidents = sum(decision.get('decision') == 'excluded_other_topic'
                for decision in bundle.data.get('selection', {}).get('decisions', []))
            entry = {'sample_id': row['sample_id'], 'call_id': row['call_id'],
                'field_id': row['field_id'], 'model': model,
                'historical_status': old.get('execution_status'), 'new_status': new.get('execution_status'),
                'historical_state': old.get('state'), 'new_state': new.get('state'),
                'historical_positive': old.get('positive_coverage'), 'new_positive': new.get('positive_coverage'),
                'historical_abstention': old.get('abstention'), 'new_abstention': new.get('abstention'),
                'historical_validity': old.get('domain_validity_status'),
                'new_validity': new.get('domain_validity_status'),
                'historical_truncated': old.get('truncated'), 'new_truncated': new.get('truncated'),
                'historical_incidence': old.get('incidence_code'), 'new_incidence': new.get('incidence_code'),
                'historical_value': old_value, 'new_value': new_value,
                'both_positive_values': both_values, 'values_agree': same_value,
                'context_target_specific': counts.get('target_specific', 0),
                'context_general_or_parent': counts.get('general_or_parent_call', 0) + counts.get('general_conditions', 0),
                'context_mixed_scope': counts.get('mixed_scope', 0),
                'context_unknown': counts.get('unknown', 0),
                'context_other_topic_excluded': context_incidents,
                'bundle_fingerprint': row['bundle_fingerprint']}
            detailed.append(entry)
            model_rows.append((old, new))
        for label, column in (('EXP-002-V2', 0), ('EXP-003-V2', 1)):
            records = [pair[column] for pair in model_rows]
            summary.append({'model': model, 'result': label, 'planned': len(records),
                'responses': sum(record.get('response_generated') is True for record in records),
                'positive_extractions': sum(record.get('positive_coverage') is True for record in records),
                'abstentions': sum(record.get('abstention') is True for record in records),
                'parse_valid': sum(record.get('parse_status') == 'valid' for record in records),
                'schema_valid': sum(record.get('schema_conformance_status') == 'valid' for record in records),
                'valid_domain': sum(record.get('domain_validity_status') == 'valid' for record in records),
                'truncations': sum(record.get('truncated') is True for record in records),
                'context_budget_incidents': sum(record.get('incidence_code') == 'context_budget_exceeded'
                    for record in records),
                'other_topic_evidence_excluded': (sum(item['context_other_topic_excluded'] for item in detailed
                    if item['model'] == model) if column == 1 else None)})
    OUT.mkdir(parents=True, exist_ok=True)
    for filename, rows in (('metrics.csv', summary), ('paired_comparison.csv', detailed)):
        with (OUT / filename).open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader(); writer.writerows(rows)
    lines = ['# EXP-003-LITE — Comparación de V2 contextualizada', '',
        'Misma muestra congelada de EXP-002-LITE (20 pares); extractor compacto V2 y configuraciones originales. '
        'EXP-003 regenera EvidenceBundles con BM25 + E5 + RRF, CallContext y clasificación de aplicabilidad. '
        'Las extracciones históricas y sus artefactos permanecen intactos.', '',
        '| Modelo | Resultado | Pares | Respuestas | Positivas | Abstenciones | Dominio válido | Truncadas | Incidencias de contexto | Otros topics excluidos |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for item in summary:
        lines.append('| {model} | {result} | {planned} | {responses} | {positive_extractions} | {abstentions} | {valid_domain} | {truncations} | {context_budget_incidents} | {other_topic_evidence_excluded} |'.format(**item))
    agreements = [item for item in detailed if item['both_positive_values']]
    agrees = sum(item['values_agree'] is True for item in agreements)
    lines += ['', f'Concordancia de valores positivos: {agrees}/{len(agreements)} casos en los que ambas versiones extrajeron un valor.',
        'El detalle por par incluye estados, validez, truncamiento, incidencias, valores y diagnóstico de ámbito contextual.',
        'Artefactos: metrics.csv, paired_comparison.csv, manifest.json, bundles/ y runs/.']
    (OUT / 'REPORT.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f"Informe EXP-003-LITE: {OUT / 'REPORT.md'}")


def main(argv=None):
    parser = argparse.ArgumentParser(description='Reevaluación contextualizada de EXP-002-LITE')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('prepare-bundles')
    run = sub.add_parser('run'); run.add_argument('--model', choices=runner.ALL_MODELS, required=True)
    run.add_argument('--limit', type=int); run.add_argument('--retry-errors', action='store_true')
    sub.add_parser('report')
    args = parser.parse_args(argv)
    if args.command == 'prepare-bundles':
        prepare_bundles(); return 0
    if args.command == 'report':
        report(); return 0
    if args.limit is not None and args.limit < 1:
        parser.error('--limit debe ser mayor que cero.')
    return run_model(args.model, args.retry_errors, args.limit)


if __name__ == '__main__':
    raise SystemExit(main())
