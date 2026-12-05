#!/usr/bin/env python3
"""Procesa capturas importadas con DocumentProcessingService y checkpoints reanudables."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime, timezone

from public_grants.corpus import CorpusIndex
from public_grants.processing import DocumentProcessingService


SCRIPT_VERSION = 'exp-001-corpus-processing-v1'


def write_atomic(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)+'\n',
                         encoding='utf-8')
    os.replace(temporary, path)


def process_corpus(corpus_root: Path, progress_path: Path, metrics_path: Path) -> dict:
    corpus_root = corpus_root.resolve()
    local_manifest = json.loads((corpus_root / 'import-manifest.json').read_text(encoding='utf-8'))
    index = CorpusIndex(corpus_root)
    with index.connect() as db:
        captures = {row['source_id']: json.loads(row['manifest_json'] or '{}')
                    for row in db.execute("SELECT source_id,manifest_json FROM captures WHERE source='sedia'")}
    ids = sorted(call_id for call_id in local_manifest['capture_ids']
                 if captures.get(call_id, {}).get('source_payload_kind') == 'topic_record')
    input_fingerprint = local_manifest['source_snapshot_fingerprint']
    prior = {}
    if progress_path.is_file():
        candidate = json.loads(progress_path.read_text(encoding='utf-8'))
        if candidate.get('source_snapshot_fingerprint') == input_fingerprint:
            prior = candidate.get('results', {})
    service = DocumentProcessingService(corpus_root)
    results = dict(prior)
    for call_id in ids:
        existing = results.get(call_id, {})
        capture_id = local_manifest['capture_ids'][call_id]
        output_manifest = (corpus_root / 'derived' / 'calls' / 'sedia' /
                           re.sub(r'[^A-Za-z0-9_.-]+', '_', call_id).strip('._') /
                           capture_id / 'manifest.json')
        if existing.get('status') == 'completed' and output_manifest.is_file():
            continue
        try:
            result = service.process_call('sedia', call_id, capture_id=capture_id)
            results[call_id] = {'status': result['status'],
                'manifest_path': result.get('manifest_path'),
                'document_statuses': dict(Counter(item.get('processing_status')
                    for item in result.get('documents', []))),
                'document_count': len(result.get('documents', [])),
                'processed_at': datetime.now(timezone.utc).isoformat(),
                'error': None}
        except Exception as exc:
            results[call_id] = {'status': 'failed', 'manifest_path': str(output_manifest),
                'document_statuses': {}, 'document_count': 0,
                'processed_at': datetime.now(timezone.utc).isoformat(),
                'error': f'{type(exc).__name__}: {exc}'}
        checkpoint = {'schema_version': 'exp-001-processing-progress-v1',
            'script_version': SCRIPT_VERSION,
            'source_snapshot_fingerprint': input_fingerprint,
            'updated_at': datetime.now(timezone.utc).isoformat(),
            'completed_calls': sum(value.get('status') == 'completed' for value in results.values()),
            'total_calls': len(ids), 'results': results}
        write_atomic(progress_path, checkpoint)
        print(f"[{len(results)}/{len(ids)}] {call_id}: {results[call_id]['status']}", flush=True)

    aggregate_statuses = Counter(value.get('status') for value in results.values())
    document_statuses = Counter()
    for value in results.values():
        document_statuses.update(value.get('document_statuses', {}))
    metrics = {'schema_version': 'exp-001-processing-metrics-v1',
        'script_version': SCRIPT_VERSION, 'source_snapshot_fingerprint': input_fingerprint,
        'source_call_count': len(local_manifest['capture_ids']),
        'processable_call_count': len(ids), 'calls_without_resolved_topic_record':
            len(local_manifest['capture_ids'])-len(ids), 'processed_call_count': sum(
            value.get('status') in {'completed', 'partial'} for value in results.values()),
        'call_status_distribution': dict(sorted(aggregate_statuses.items())),
        'document_processing_status_distribution': dict(sorted(document_statuses.items())),
        'calls_with_errors': {key: value.get('error') for key, value in results.items()
                              if value.get('error')},
        'results': results,
        'limitations': ['Las siete capturas de origen con topic_status=error carecen de documentos PDF resueltos.',
            'Las representaciones se generan con la configuración Docling del baseline; no se aplica OCR.']}
    write_atomic(metrics_path, metrics)
    return metrics


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus', type=Path, required=True)
    parser.add_argument('--progress', type=Path, required=True)
    parser.add_argument('--metrics', type=Path, required=True)
    args = parser.parse_args(argv)
    result = process_corpus(args.corpus, args.progress, args.metrics)
    print(json.dumps({key: value for key, value in result.items() if key != 'results'},
                     ensure_ascii=False, indent=2))
    return 0 if not result['calls_with_errors'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
