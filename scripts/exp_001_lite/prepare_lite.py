#!/usr/bin/env python3
"""Congela una muestra EXP-001-LITE usando solo identidades documentales observables."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sqlite3
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from scripts.exp_001_prep.prepare_reference import FIELD_SOURCES, load_audit, sha256_file

SCRIPT_VERSION = 'exp-001-lite-prep-v1'
DEFAULT_SEED = 20261205
DEVELOPMENT_EXPERIMENTS = ('exp-000', 'rag-004', 'rag-005', 'rag-006', 'rag-007')


def stable_id(*parts: Any) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def family(call_id: str) -> str:
    parts = call_id.split('-')
    if len(parts) > 1 and parts[0] == 'HORIZON':
        return parts[1] if parts[1].startswith('CL') else f'HORIZON-{parts[1]}'
    return parts[0]


def _development_exposures(repo: Path, call_ids: set[str]) -> dict[str, list[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for experiment in DEVELOPMENT_EXPERIMENTS:
        folder = repo / 'reports' / experiment
        if not folder.exists():
            continue
        for path in folder.rglob('*'):
            if not path.is_file() or path.suffix.lower() not in {'.json', '.jsonl', '.md', '.csv'}:
                continue
            try:
                content = path.read_text(encoding='utf-8', errors='ignore')
            except OSError:
                continue
            for call_id in call_ids:
                if call_id in content:
                    found[call_id].add(experiment.upper())
    return {call_id: sorted(found[call_id]) for call_id in sorted(call_ids) if found[call_id]}


def _stored_pdf_hashes(corpus: Path, import_manifest: dict) -> dict[str, set[str]]:
    db = sqlite3.connect(f'file:{(corpus / "index.sqlite3").resolve()}?mode=ro', uri=True)
    try:
        rows = db.execute('''SELECT DISTINCT c.source_id,o.sha256,o.path,o.size_bytes
            FROM document_observations o
            JOIN relations r ON r.document_id=o.document_id AND r.capture_id=o.capture_id
            JOIN captures c ON c.id=r.capture_id
            WHERE c.source='sedia' AND o.status IN ('downloaded','reused')
              AND o.sha256 IS NOT NULL AND o.path IS NOT NULL''').fetchall()
    finally:
        db.close()
    result: dict[str, set[str]] = defaultdict(set)
    for call_id, digest, rel_path, size in rows:
        path = corpus / rel_path
        if path.is_file() and path.stat().st_size == size and sha256_file(path) == digest:
            result[str(call_id)].add(digest)
    return result


def select_calls(candidates: dict[str, dict], *, count: int, seed: int,
                 excluded: set[str]) -> list[str]:
    available = sorted(set(candidates) - excluded)
    if len(available) < count:
        raise ValueError(f'Solo hay {len(available)} convocatorias elegibles; se solicitaron {count}')
    rng = random.Random(seed)
    strata: dict[str, list[str]] = defaultdict(list)
    for call_id in available:
        strata[candidates[call_id]['family']].append(call_id)
    selected = []
    for name in sorted(strata):
        selected.append(rng.choice(sorted(strata[name])))
    selected = selected[:count]
    if len(selected) < count:
        remaining = sorted(set(available) - set(selected))
        rng.shuffle(remaining)
        selected.extend(remaining[:count - len(selected)])
    return selected


def _parse_value(raw: str):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


def _positive_with_documents(annotation: dict, evidence_by_id: dict,
                              stored_hashes: set[str]) -> bool:
    status = set(annotation['original_annotation_status'].split('|'))
    if status.intersection({'not_stated', 'not_assessed', 'not_applicable', 'ambiguous', 'conflicting'}):
        return False
    value = _parse_value(annotation['original_value'])
    if value in (None, '', [], {}):
        return False
    for evidence_id in annotation['original_evidence_ids']:
        evidence = evidence_by_id.get(evidence_id)
        if evidence and evidence.get('document_sha256') in stored_hashes:
            return True
    return False


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open('w', encoding='utf-8', newline='\n') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n')


def prepare(*, repo: Path, audit_zip: Path, corpus: Path, output: Path,
            seed: int = DEFAULT_SEED, count: int = 20) -> dict:
    for existing in (output / 'experiment_config.json', output / 'sample.jsonl', output / 'experiment_manifest.json'):
        if existing.exists():
            raise FileExistsError(f'No se sobrescribe una selección congelada existente: {existing}')
    audit = load_audit(audit_zip)
    imported = json.loads((corpus / 'import-manifest.json').read_text(encoding='utf-8'))
    if imported.get('audit_v2_zip_sha256') != sha256_file(audit_zip):
        raise ValueError('El corpus experimental no deriva de este audit_v2.zip')
    stored = _stored_pdf_hashes(corpus, imported)
    audit_evidence_hashes: dict[str, set[str]] = defaultdict(set)
    for row in audit['evidence']:
        digest = row.get('document_id', '')
        if row.get('source_format', '').lower() == 'pdf' and len(digest) == 64:
            audit_evidence_hashes[row['topic_id']].add(digest)
    inventory = {row['identifier']: row for row in audit['inventory']}
    all_calls = set(inventory)
    exposures = _development_exposures(repo, all_calls)
    candidates = {}
    for call_id in sorted(set(imported['capture_ids']) & all_calls):
        matches = stored.get(call_id, set()) & audit_evidence_hashes.get(call_id, set())
        if matches:
            candidates[call_id] = {'family': family(call_id), 'verified_pdf_hashes': sorted(matches),
                'available_verified_pdf_hashes': sorted(stored.get(call_id, set())),
                'audit_pdf_evidence_hashes': sorted(audit_evidence_hashes.get(call_id, set()))}
    selected = select_calls(candidates, count=count, seed=seed, excluded=set(exposures))

    coverage = {(row['identifier'], row['field']): row for row in audit['coverage']}
    original_evidence = {row['id']: row for row in audit['evidence']}
    silver_path = repo / 'reports' / 'exp-001-prep' / 'silver_standard.jsonl'
    if not silver_path.is_file():
        raise FileNotFoundError(f'No existe el silver standard preparado: {silver_path}')
    silver = [json.loads(line) for line in silver_path.read_text(encoding='utf-8').splitlines() if line]
    silver_by_pair = {(row['call_id'], row['current_field_id']): row for row in silver}
    evidence_by_id = {row['evidence_id']: row for row in (
        json.loads(line) for line in (repo / 'reports/exp-001-prep/evidence_mapping.jsonl').read_text(encoding='utf-8').splitlines())}

    primary_rows = []
    for call_id in selected:
        for current_field, original_field in FIELD_SOURCES.items():
            annotation = silver_by_pair[(call_id, current_field)]
            source_cov = coverage[(call_id, original_field)]
            primary_rows.append({'schema_version': 'exp-001-lite-sample-row-v1',
                'sample_id': stable_id(call_id, current_field), 'sample_role': 'primary',
                'included_in_primary_metrics': True, 'call_id': call_id,
                'title': annotation.get('title'), 'family': candidates[call_id]['family'],
                'field_id': current_field, 'original_field_id': original_field,
                'annotation_id': annotation['annotation_id'],
                'original_status': source_cov['status'], 'original_value': source_cov['value'],
                'evidence_ids': source_cov['evidence'].split('|') if source_cov['evidence'] else [],
                'verified_document_hashes_for_call': candidates[call_id]['verified_pdf_hashes'],
                'human_review_document_available_candidate': any(
                    evidence_by_id.get(eid, {}).get('document_sha256') in
                    set(candidates[call_id]['available_verified_pdf_hashes'])
                    for eid in annotation['original_evidence_ids']),
                'potential_oracle_context': _positive_with_documents(annotation, evidence_by_id,
                    set(candidates[call_id]['available_verified_pdf_hashes'])),
                'development_experiments': [], 'subsamples': {}})
    rng = random.Random(seed)
    positive = [row for row in primary_rows if row['potential_oracle_context']]
    oracle_ids = {row['sample_id'] for row in rng.sample(positive, min(30, len(positive)))}
    human_candidates = list(primary_rows)
    human_ids = {row['sample_id'] for row in rng.sample(human_candidates, min(40, len(human_candidates)))}
    verifier_candidates = list(primary_rows)
    verifier_ids = {row['sample_id'] for row in rng.sample(verifier_candidates, min(50, len(verifier_candidates)))}
    for row in primary_rows:
        row['subsamples'] = {'oracle_context': row['sample_id'] in oracle_ids,
            'verification': row['sample_id'] in verifier_ids,
            'human_review': row['sample_id'] in human_ids}

    diagnostic_rows = []
    for call_id, experiments in sorted(exposures.items()):
        if call_id not in candidates:
            continue
        diagnostic_rows.append({'schema_version': 'exp-001-lite-sample-row-v1',
            'sample_id': stable_id('development-diagnostic', call_id),
            'sample_role': 'development_diagnostic_excluded',
            'included_in_primary_metrics': False, 'call_id': call_id,
            'family': candidates[call_id]['family'],
            'verified_document_hashes_for_call': candidates[call_id]['verified_pdf_hashes'],
            'development_experiments': experiments,
            'exclusion_reason': 'Uso previo detectado en informes de desarrollo/EXP-000; separar de evaluación principal.'})

    output.mkdir(parents=True, exist_ok=True)
    sample_path = output / 'sample.jsonl'
    write_jsonl(sample_path, primary_rows + diagnostic_rows)
    config = {'schema_version': 'exp-001-lite-config-v1', 'experiment_id': 'EXP-001-LITE',
        'sample_seed': seed, 'primary_call_count': len(selected), 'fields_per_call': 10,
        'primary_pair_count': len(primary_rows), 'selection': {
            'method': 'Muestreo estratificado por familia de convocatoria y semilla fija; elegibilidad basada solo en coincidencia exacta de SHA-256 entre evidencia PDF de Astra y objeto local verificado.',
            'excluded_development_calls': sorted(exposures),
            'selected_primary_calls': selected,
            'development_diagnostic_calls': [row['call_id'] for row in diagnostic_rows],
            'candidate_count_before_development_exclusion': len(candidates)},
        'retrieval': {'bm25_top_k': 30, 'e5_top_k': 30, 'rrf_k': 60,
            'rrf_weights': {'bm25': 1.0, 'e5': 1.0}, 'bundle_selector': 'EvidenceSelector vigente'},
        'extraction': {'strategy': 'fieldwise', 'fields': list(FIELD_SOURCES),
            'max_output_tokens_local': 1024, 'context_window_local': 8192,
            'temperature': 0, 'seed': 42, 'thinking': False},
        'models': {'qwen': {'provider':'ollama','name':'qwen3.5:9b',
                'digest':'56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90',
                'quantization':'Q4_K_M','parameters':{'num_ctx':8192,'num_predict':1024,'temperature':0,'seed':42,'think':False}},
            'ministral': {'provider':'ollama','name':'ministral-3:8b',
                'digest':'1922accd5827ebe6829e536369195db25eaf664528dc66206d646ea3bb386b71',
                'quantization':'Q4_K_M','parameters':{'num_ctx':8192,'num_predict':1024,'temperature':0,'seed':42,'think':False}},
            'luna': {'provider':'codex-cli','name':'gpt-6-luna','cli':'codex-cli 0.174.0',
                'reasoning_effort':'medium','status':'pending_isolation_smoke_test'}},
        'oracle_context': {'max_pairs': 30, 'selection_seed': seed,
            'interpretation': 'contexto de referencia aproximado; referencias no se envían a prompts'},
        'verification': {'max_pairs': 50, 'selection_seed': seed,
            'configurations': [['qwen3.5:9b','ministral-3:8b'],['qwen3.5:9b','gpt-6-luna'],
                ['ministral-3:8b','qwen3.5:9b'],['ministral-3:8b','gpt-6-luna'],
                ['gpt-6-luna','qwen3.5:9b']]},
        'human_review': {'max_pairs': 40, 'selection_seed': seed,
            'selection': 'aleatoria reproducible sobre los 200 pares sin sustituir casos no evaluables'}}
    (output / 'experiment_config.json').write_text(json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True)+'\n', encoding='utf-8')

    with zipfile.ZipFile(audit_zip) as zf:
        archive_entries = sorted((x.filename, x.file_size) for x in zf.infolist() if not x.is_dir())
    manifest = {'schema_version': 'exp-001-lite-manifest-v1',
        'reference_commit': 'd921e6c999057111270e0ebe78f57a93cd75eb29',
        'audit_v2_zip_sha256': sha256_file(audit_zip),
        'audit_archive_inventory': archive_entries,
        'catalog_path': 'src/public_grants/data/extraction-fields-v2.json',
        'catalog_sha256': sha256_file(repo/'src/public_grants/data/extraction-fields-v2.json'),
        'corpus_import_fingerprint': imported['source_snapshot_fingerprint'],
        'corpus_import_kind': 'retrospective_astra_import',
        'historical_capture_time': None,
        'corpus_root': str(corpus.resolve()),
        'selection_seed': seed, 'selection_sha256': sha256_file(sample_path),
        'selected_calls': selected, 'development_excluded': exposures,
        'models': {'qwen': {'provider': 'ollama', 'name': 'qwen3.5:9b', 'quantization': 'Q4_K_M',
                            'parameters': {'temperature': 0, 'seed': 42, 'num_ctx': 8192, 'num_predict': 1024, 'think': False}},
                   'ministral': {'provider': 'ollama', 'name': 'ministral-3:8b', 'quantization': 'Q4_K_M',
                                 'parameters': {'temperature': 0, 'seed': 42, 'num_ctx': 8192, 'num_predict': 1024, 'think': False}},
                   'luna': {'provider': 'codex-cli', 'name': 'gpt-6-luna', 'reasoning_effort': 'medium',
                            'status': 'pending_isolation_smoke_test'}},
        'retrieval': config['retrieval'], 'chunker': 'structural-v2',
        'embedding': {'model': 'intfloat/multilingual-e5-small',
            'revision': 'd2648e288f5fe1641aeab663a7fa6d1f0d1daff2', 'dimensions': 384,
            'dtype': 'float32', 'normalization': 'L2', 'length_policy': 'window_mean',
            'device': 'cuda'},
        'scripts': {str(Path(__file__).resolve().relative_to(repo)): {'version': SCRIPT_VERSION,
            'sha256': sha256_file(Path(__file__).resolve())}}}
    (output / 'experiment_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)+'\n', encoding='utf-8')
    metrics_path = output / 'corpus_metrics.csv'
    with metrics_path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['call_id','available_documents','processed_documents',
            'indexed_documents','chunks','occurrences','embeddings_generated','embeddings_reused',
            'processing_errors','processing_ms','indexing_ms','index_bytes','embedding_index_bytes'])
        writer.writeheader()
        for call_id in selected:
            writer.writerow({'call_id': call_id, 'available_documents': len(candidates[call_id]['available_verified_pdf_hashes'])})
    return {'selected': selected, 'primary_pairs': len(primary_rows),
        'oracle_pairs': len(oracle_ids), 'verification_pairs': len(verifier_ids),
        'human_review_pairs': len(human_ids), 'diagnostic_calls': len(diagnostic_rows),
        'eligible_calls': len(candidates)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--zip', type=Path, default=Path('audit_v2.zip'))
    parser.add_argument('--corpus', type=Path, default=Path('corpus_exp001'))
    parser.add_argument('--output', type=Path, default=Path('reports/exp-001-lite'))
    parser.add_argument('--seed', type=int, default=DEFAULT_SEED)
    parser.add_argument('--calls', type=int, default=20)
    args = parser.parse_args(argv)
    result = prepare(repo=args.repo.resolve(), audit_zip=args.zip.resolve(), corpus=args.corpus.resolve(),
        output=args.output.resolve(), seed=args.seed, count=args.calls)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
