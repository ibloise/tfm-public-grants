#!/usr/bin/env python3
"""Mide batch 128 por estrato sin repetir la parte CPU del benchmark principal."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
import validate_cuda as validation


def main():
    root = Path(__file__).resolve().parents[3]
    corpus = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/tfm-rag004-corpus")
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else root / "reports/cuda-validation"
    if not torch.cuda.is_available():
        raise SystemExit("CUDA no disponible desde este proceso")
    catalog, generations = validation.load_catalog(corpus / "rag/rag.sqlite3")
    sample_doc = json.loads((out / "sample.json").read_text())
    metrics_doc = json.loads((out / "metrics.json").read_text())
    smi_before = validation.nvidia_snapshot()
    start = time.perf_counter()
    provider = validation.SentenceTransformerProvider(
        validation.MODEL, revision=validation.REVISION, device="cuda", batch_size=128
    )
    torch.cuda.synchronize()
    load_seconds = time.perf_counter() - start
    distribution = sample_doc["corpus_distribution"]["effective_input_volume_by_stratum"]
    result = validation.benchmark_by_length(provider, sample_doc["chunks"], catalog,
        distribution, batch_size=128, repeats=3)
    result["model_load_seconds_for_supplemental_process"] = load_seconds
    result["nvidia_smi_before_model_load"] = smi_before
    metrics_doc["gpu_performance_by_length_stratum_batch128"] = result
    (out / "metrics.json").write_text(json.dumps(metrics_doc, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
