#!/usr/bin/env python3
"""Filtra los derivados EXP-001-PREP para la muestra congelada LITE."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil


def load_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]


def save_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n' for row in rows), encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sample', type=Path, default=Path('reports/exp-001-lite/sample.jsonl'))
    parser.add_argument('--source', type=Path, default=Path('reports/exp-001-lite/prep-refresh'))
    parser.add_argument('--output', type=Path, default=Path('reports/exp-001-lite'))
    args = parser.parse_args(argv)
    selected = [row for row in load_jsonl(args.sample) if row.get('sample_role') == 'primary']
    calls = {row['call_id'] for row in selected}
    pairs = {(row['call_id'],row['field_id']) for row in selected}
    silver = [row for row in load_jsonl(args.source/'silver_standard.jsonl')
        if (row.get('call_id'),row.get('current_field_id')) in pairs]
    corpus = [row for row in load_jsonl(args.source/'corpus_mapping.jsonl') if row.get('call_id') in calls]
    evidence = [row for row in load_jsonl(args.source/'evidence_mapping.jsonl')
        if row.get('call_id') in calls and row.get('included_in_silver')]
    if len(silver) != len(pairs):
        raise ValueError(f'Esperados {len(pairs)} pares, silver filtrado contiene {len(silver)}')
    save_jsonl(args.output/'silver_standard.jsonl', silver)
    save_jsonl(args.output/'corpus_mapping.jsonl', corpus)
    save_jsonl(args.output/'evidence_mapping.jsonl', evidence)
    shutil.copyfile(args.source/'field_mapping.json', args.output/'field_mapping.json')
    shutil.copyfile(args.source/'status_mapping.json', args.output/'status_mapping.json')
    from collections import Counter
    result = {'calls':len(calls),'pairs':len(silver),'evidences':len(evidence),
        'document_correspondence':dict(Counter(r['document_correspondence'] for r in corpus)),
        'evidence_correspondence':dict(Counter(r['match_type'] for r in evidence)),
        'evidence_documents_hash_available':sum(bool(r.get('document_available_by_hash')) for r in evidence),
        'evidence_linked_to_chunks':sum(bool(r.get('chunk_ids')) for r in evidence),
        'evidence_exact_or_normalized_chunk':sum(r.get('match_type') in {
            'exact_chunk_match','normalized_chunk_match','multiple_chunk_match'} for r in evidence),
        'all_pairs_retained':True}
    (args.output/'reference_refresh_metrics.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
