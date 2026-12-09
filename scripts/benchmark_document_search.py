#!/usr/bin/env python3
"""Benchmark reproducible de búsqueda documental, sin servicios ni inferencia LLM.

Uso: .venv/bin/python scripts/benchmark_document_search.py
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
sys.path.insert(0,str(ROOT/'src'))

from test_corpus_pipeline import build,seed_search_scale
from public_grants.observability import rss_snapshot


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chunks',type=int,default=31705)
    parser.add_argument('--occurrences',type=int,default=367957)
    parser.add_argument('--repeats',type=int,default=3)
    args=parser.parse_args()
    with TemporaryDirectory(prefix='public-grants-search-bench-') as tmp:
        pipe,engine=build(Path(tmp),dimensions=384)
        pipe.acquire();pipe.sync()
        seed_search_scale(pipe,chunks=args.chunks,occurrences=args.occurrences)
        baseline=rss_snapshot()['vmrss_bytes']
        previous=baseline
        for iteration in range(1,args.repeats+1):
            started=perf_counter()
            rows=pipe.search_documents('requisitos presupuesto convocatoria',limit=10)
            elapsed=perf_counter()-started
            current=rss_snapshot()['vmrss_bytes']
            print(f'iter={iteration} results={len(rows)} seconds={elapsed:.3f} '
                  f'rss_mib={current/1024**2:.1f} delta_mib={(current-baseline)/1024**2:.1f} '
                  f'growth_mib={(current-previous)/1024**2:.1f}')
            previous=current
        engine.dispose()


if __name__=='__main__':
    main()
