#!/usr/bin/env python3
"""Validación CUDA/RAG-004 de solo lectura sobre catálogo y embeddings existentes."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import math
import os
import random
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
import sqlite3

import numpy as np
import torch

from public_grants.rag.embeddings import (
    SentenceTransformerProvider,
    compose_document_input,
)


MODEL = "intfloat/multilingual-e5-small"
REVISION = "d2648e288f5fe1641aeab663a7fa6d1f0d1daff2"
SEED = 20261201
TARGET_SAMPLE = 512
CPU_BATCHES = (16, 32, 64)
GPU_BATCHES = (32, 64, 128, 256)
DOCUMENT_REPEATS = 3
QUERY_REPEATS = 7
PROFILE_ID = "emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27"

STRATA = (
    (0, 32, "1-32"),
    (33, 128, "33-128"),
    (129, 256, "129-256"),
    (257, 512, "257-512"),
    (513, 1024, "513-1024"),
    (1025, None, ">1024"),
)

QUERIES = [
    {"id": "bdns-beneficiarios", "query": "beneficiarios subvención importe máximo", "calls": [["bdns", "945390"]], "tags": ["es", "corta", "económica"]},
    {"id": "bdns-plazo", "query": "plazo de solicitud convocatoria", "calls": [["bdns", "945390"]], "tags": ["es", "corta", "plazo"]},
    {"id": "bdns-costes", "query": "50% financiación coste proyecto", "calls": [["bdns", "945390"]], "tags": ["es", "económica"]},
    {"id": "bdns-justificacion", "query": "justificación tres meses desviación presupuestaria", "calls": [["bdns", "945390"]], "tags": ["es", "natural", "normativa", "económica"]},
    {"id": "bdns-paraphrase-es", "query": "quién puede pedir esta subvención", "calls": [["bdns", "945390"]], "tags": ["es", "natural"]},
    {"id": "bdns-amount-es", "query": "cuál es la cuantía máxima que puede concederse", "calls": [["bdns", "945390"]], "tags": ["es", "natural", "económica"]},
    {"id": "bdns-id", "query": "945390 requisitos para solicitar la subvención", "calls": [["bdns", "945390"]], "tags": ["es", "identificador"]},
    {"id": "sedia-eligibility", "query": "eligible applicants funding conditions", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "corta"]},
    {"id": "sedia-rate", "query": "maximum funding rate", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "corta", "económica"]},
    {"id": "sedia-consortium", "query": "consortium member countries", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "corta"]},
    {"id": "sedia-legal", "query": "regulation article and legal basis for this call", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "normativa"]},
    {"id": "sedia-natural", "query": "who can participate in this funding opportunity", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "natural"]},
    {"id": "sedia-id", "query": "HORIZON-CL6-2027-02-FARM2FORK-03 eligible costs and contribution", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "identificador", "económica"]},
    {"id": "sedia-deadline", "query": "submission deadline and time limit for applications", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "natural", "plazo"]},
    {"id": "sedia-exceptions", "query": "exceptions and conditions on the funding rate", "calls": [["sedia", "HORIZON-CL6-2027-02-FARM2FORK-03"]], "tags": ["en", "normativa", "económica"]},
]


def readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def bucket(tokens: int) -> str:
    for low, high, label in STRATA:
        if tokens >= low and (high is None or tokens <= high):
            return label
    raise ValueError(tokens)


def apportion(populations: dict[str, int], target: int) -> dict[str, int]:
    """Allocate approximately proportionally to sqrt(N), reserving up to 16 per stratum."""
    labels = [label for _, _, label in STRATA]
    quotas = {label: min(populations.get(label, 0), 16) for label in labels}
    remaining = max(0, min(target, sum(populations.values())) - sum(quotas.values()))
    while remaining:
        eligible = [label for label in labels if quotas[label] < populations.get(label, 0)]
        if not eligible:
            break
        weights = {label: math.sqrt(populations[label]) for label in eligible}
        total = sum(weights.values())
        raw = {label: remaining * weights[label] / total for label in eligible}
        adds = {label: min(populations[label] - quotas[label], int(raw[label])) for label in eligible}
        used = sum(adds.values())
        for label, add in adds.items():
            quotas[label] += add
        remaining -= used
        if remaining and used == 0:
            for label in sorted(eligible, key=lambda x: (-(raw[x] - int(raw[x])), x)):
                if remaining == 0:
                    break
                if quotas[label] < populations[label]:
                    quotas[label] += 1
                    remaining -= 1
    return quotas


def load_catalog(path: Path):
    with readonly(path) as db:
        rows = [dict(r) for r in db.execute("""
            SELECT c.chunk_id,c.indexed_document_id,c.text,c.context_text,c.block_type,
                   c.locator_json,c.representation_type AS chunk_representation,
                   d.representation_type AS document_representation,
                   d.language AS document_language,
                   group_concat(DISTINCT o.source) AS sources,
                   group_concat(DISTINCT o.source || ':' || o.source_id) AS source_calls
            FROM chunks c
            JOIN indexed_documents d ON d.document_id=c.indexed_document_id
            LEFT JOIN chunk_occurrences o ON o.chunk_id=c.chunk_id
            GROUP BY c.chunk_id
            ORDER BY c.chunk_id
        """)]
        generations = {r["key"]: r["value"] for r in db.execute("SELECT key,value FROM rag_meta")}
    if not rows:
        raise RuntimeError(f"El catálogo no contiene chunks: {path}")
    return rows, generations


def corpus_distribution(rows, prepared):
    by_stratum = defaultdict(lambda: {"chunks": 0, "original_text_tokens": 0,
        "prepared_input_tokens": 0, "effective_window_tokens": 0, "windows": 0})
    for item in prepared:
        group = by_stratum[item["stratum"]]
        group["chunks"] += 1
        for key in ("original_text_tokens", "prepared_input_tokens", "effective_window_tokens", "window_count"):
            target = "windows" if key == "window_count" else key
            source = {"original_text_tokens": "original_text_tokens", "prepared_input_tokens": "prepared_input_tokens",
                      "effective_window_tokens": "effective_window_tokens", "window_count": "window_count"}[key]
            group[target] += item[source]
    result = {
        "total_chunks": len(rows),
        "length_strata": dict(Counter(x["stratum"] for x in prepared)),
        "effective_input_volume_by_stratum": dict(by_stratum),
        "sources": {},
        "representations": {},
        "block_types": {},
        "source_representation_block": {},
    }
    for row in rows:
        sources = (row["sources"] or "unknown").split(",")
        rep = row["chunk_representation"] or row["document_representation"]
        block = row["block_type"]
        for source in sources:
            result["sources"][source] = result["sources"].get(source, 0) + 1
            key = "|".join((source, rep, block))
            result["source_representation_block"][key] = result["source_representation_block"].get(key, 0) + 1
        result["representations"][rep] = result["representations"].get(rep, 0) + 1
        result["block_types"][block] = result["block_types"].get(block, 0) + 1
    return result


def make_sample(rows, provider):
    rng = random.Random(SEED)
    prepared = []
    for row in rows:
        composed = compose_document_input(row["text"], row["context_text"])
        windows, input_tokens, truncated = provider._windows(composed, "document")
        effective = sum(len(provider.tokenizer.encode(w, add_special_tokens=True)) for w in windows)
        raw = len(provider.tokenizer.encode(row["text"], add_special_tokens=False))
        context = len(provider.tokenizer.encode(row["context_text"] or "", add_special_tokens=False))
        prepared.append({
            "chunk_id": row["chunk_id"],
            "stratum": bucket(input_tokens),
            "original_text_tokens": raw,
            "context_tokens": context,
            "prepared_input_tokens": input_tokens,
            "effective_window_tokens": effective,
            "window_count": len(windows),
            "truncated": truncated,
            "representation_type": row["chunk_representation"] or row["document_representation"],
            "block_type": row["block_type"],
            "sources": sorted((row["sources"] or "unknown").split(",")),
            "source_calls": sorted((row["source_calls"] or "").split(",")) if row["source_calls"] else [],
            "document_language": row["document_language"],
        })
    populations = dict(Counter(x["stratum"] for x in prepared))
    quotas = apportion(populations, TARGET_SAMPLE)
    by_stratum = defaultdict(list)
    for item in prepared:
        by_stratum[item["stratum"]].append(item)
    selected = []
    for _, _, label in STRATA:
        candidates = sorted(by_stratum[label], key=lambda x: x["chunk_id"])
        rng.shuffle(candidates)
        selected.extend(candidates[:quotas[label]])
    selected_ids = {x["chunk_id"] for x in selected}
    required = {
        ("source", value) for value in ("bdns", "sedia")
    } | {("representation_type", value) for value in sorted({x["representation_type"] for x in prepared})}
    required |= {("block_type", value) for value in sorted({x["block_type"] for x in prepared})}
    added_for_coverage = []
    def covered(item, feature):
        key, value = feature
        if key == "source": return value in item["sources"]
        return item[key] == value
    while True:
        missing = [feature for feature in sorted(required) if not any(covered(x, feature) for x in selected)]
        if not missing:
            break
        candidates = [x for x in prepared if x["chunk_id"] not in selected_ids]
        candidates.sort(key=lambda x: (-sum(covered(x, f) for f in missing), x["chunk_id"]))
        if not candidates or sum(covered(candidates[0], f) for f in missing) == 0:
            break
        chosen = candidates[0]
        selected.append(chosen); selected_ids.add(chosen["chunk_id"])
        added_for_coverage.append(chosen["chunk_id"])
    selected.sort(key=lambda x: (next(i for i, (_, _, l) in enumerate(STRATA) if l == x["stratum"]), x["chunk_id"]))

    # A deterministic 96-chunk CPU subset allocated independently across all length strata.
    cpu_quotas = apportion(dict(Counter(x["stratum"] for x in selected)), 96)
    cpu_ids = set()
    for _, _, label in STRATA:
        candidates = [x for x in selected if x["stratum"] == label]
        rng.shuffle(candidates)
        cpu_ids.update(x["chunk_id"] for x in candidates[:cpu_quotas[label]])
    for item in selected:
        item["cpu_subset"] = item["chunk_id"] in cpu_ids
    return prepared, selected, {"seed": SEED, "target": TARGET_SAMPLE,
        "sample_size": len(selected), "quotas_by_length_stratum": quotas,
        "cpu_subset_size": len(cpu_ids), "cpu_subset_quotas": cpu_quotas,
        "coverage_additions": added_for_coverage,
        "method": "Muestreo aleatorio reproducible con semilla fija; asignación por raíz cuadrada de población con mínimo de 16 por estrato cuando disponible; se añaden casos si faltaba cobertura de fuente, representación o tipo de bloque.",
        "length_definition": "Tokenizer E5: compose_document_input(context,text), prefijo passage, tokens especiales; window_mean con límite 512. Estrato según tokens efectivos iniciales; effective_window_tokens suma tokens de ventanas emitidas."}


def nvidia_snapshot():
    output = subprocess.run([
        "nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.used,memory.free,utilization.gpu",
        "--format=csv,noheader,nounits"], check=True, capture_output=True, text=True).stdout.strip()
    return output


def cuda_sync(device):
    if device == "cuda":
        torch.cuda.synchronize()


def configure_timed_encode(provider, device):
    original = provider.model.encode
    elapsed = [0.0]
    def timed(*args, **kwargs):
        cuda_sync(device)
        start = time.perf_counter()
        result = original(*args, **kwargs)
        cuda_sync(device)
        elapsed[0] += time.perf_counter() - start
        return result
    provider.model.encode = timed
    return elapsed


def load_documents(rows, by_id, ids):
    return [compose_document_input(by_id[cid]["text"], by_id[cid]["context_text"]) for cid in ids]


def vector_quality(vectors):
    array = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(array, axis=1)
    invalid = (~np.isfinite(array).all(axis=1)) | (~np.isfinite(norms)) | (norms == 0)
    return {"dtype": str(array.dtype), "dimensions": int(array.shape[1]),
        "invalid_vectors": int(invalid.sum()), "nan_or_inf_values": int((~np.isfinite(array)).sum()),
        "norm_min": float(norms.min()), "norm_median": float(np.median(norms)),
        "norm_max": float(norms.max()),
        "non_unit_vectors_tolerance_1e-4": int(np.count_nonzero(np.abs(norms - 1) > 1e-4))}


def benchmark_documents(providers, sample_rows, cpu_rows, catalog_rows, repeat_counts):
    by_id = {x["chunk_id"]: x for x in catalog_rows}
    datasets = [
        ("cpu", "cpu_subset", CPU_BATCHES, cpu_rows, "cpu"),
        ("cuda", "full_stratified_sample", GPU_BATCHES, sample_rows, "cuda"),
        ("cuda", "same_cpu_subset", GPU_BATCHES, cpu_rows, "cuda_common"),
    ]
    metrics, outputs = [], {}
    elapsed_by_device = {device: configure_timed_encode(providers[device], device) for device in ("cpu", "cuda")}
    cuda_model_baseline = torch.cuda.memory_allocated()
    gpu_128_peak_by_dataset = {}
    for device, dataset, batches, current_rows, output_namespace in datasets:
        ids = [x["chunk_id"] for x in current_rows]
        texts = load_documents(catalog_rows, by_id, ids)
        windows = sum(x["window_count"] for x in current_rows)
        effective_tokens = sum(x["effective_window_tokens"] for x in current_rows)
        prepared_tokens = sum(x["prepared_input_tokens"] for x in current_rows)
        raw_tokens = sum(x["original_text_tokens"] for x in current_rows)
        provider = providers[device]
        elapsed_encode = elapsed_by_device[device]
        for batch_size in batches:
            provider.batch_size = batch_size
            if device == "cuda" and batch_size == 256:
                free_now, total_now = torch.cuda.mem_get_info()
                prior_peak = gpu_128_peak_by_dataset.get(dataset)
                prior_growth = max(0, prior_peak - cuda_model_baseline) if prior_peak is not None else 0
                predicted_free = free_now - 2 * prior_growth
                reserve = 3 * 1024**3
                if prior_peak is None or predicted_free < reserve:
                    metrics.append({"device": device, "dataset": dataset, "batch_size": batch_size,
                        "chunks": len(ids), "status": "skipped_memory_guard",
                        "reason": "La predicción conservadora a partir del pico medido en batch 128 no preserva 3 GiB libres.",
                        "free_before_bytes": free_now, "predicted_growth_bytes": 2 * prior_growth,
                        "predicted_free_after_bytes": predicted_free, "reserve_bytes": reserve,
                        "errors": []})
                    print(f"benchmark {dataset} cuda batch=256 OMITIDO por margen VRAM", flush=True)
                    continue
            provider.embed_documents(texts[:min(8, len(texts))])
            cuda_sync(device)
            if device == "cuda": torch.cuda.reset_peak_memory_stats()
            totals, inference, output = [], [], None
            errors = []
            repeats = repeat_counts[device]
            for _ in range(repeats):
                elapsed_encode[0] = 0.0
                cuda_sync(device)
                start = time.perf_counter()
                try:
                    output = provider.embed_documents(texts)
                    cuda_sync(device)
                except RuntimeError as exc:
                    if device == "cuda" and "out of memory" in str(exc).lower():
                        errors.append({"type": "out_of_memory", "message": str(exc)[:500]})
                        torch.cuda.empty_cache()
                        break
                    raise
                totals.append(time.perf_counter() - start)
                inference.append(elapsed_encode[0])
            if output is not None:
                outputs[(output_namespace, batch_size)] = np.asarray(output, dtype=np.float32)
            record = {
                "device": device, "dataset": dataset, "batch_size": batch_size, "chunks": len(ids),
                "windows": windows, "original_text_tokens": raw_tokens,
                "prepared_input_tokens_including_context_prefix_special": prepared_tokens,
                "effective_window_tokens_including_prefix_special_per_window": effective_tokens,
                "preparation_and_aggregation_seconds_median": statistics.median([max(0.0, t-i) for t, i in zip(totals, inference)]) if totals else None,
                "inference_seconds_median": statistics.median(inference) if inference else None,
                "total_seconds_median": statistics.median(totals) if totals else None,
                "total_seconds_repetitions": totals,
                "inference_seconds_repetitions": inference,
                "chunks_per_second": len(ids) / statistics.median(totals) if totals else None,
                "windows_per_second": windows / statistics.median(totals) if totals else None,
                "effective_tokens_per_second": effective_tokens / statistics.median(totals) if totals else None,
                "truncated_inputs": sum(x["truncated"] for x in provider.last_document_stats) if output is not None else None,
                "vector_quality": vector_quality(output) if output is not None else None,
                "errors": errors,
            }
            if device == "cuda":
                record["vram_peak_allocated_gib"] = torch.cuda.max_memory_allocated() / 1024**3
                record["vram_peak_reserved_gib"] = torch.cuda.max_memory_reserved() / 1024**3
                if batch_size == 128:
                    gpu_128_peak_by_dataset[dataset] = torch.cuda.max_memory_allocated()
                free, total = torch.cuda.mem_get_info()
                record["vram_after_free_gib"] = free / 1024**3
                record["vram_total_gib"] = total / 1024**3
            metrics.append(record)
            print(f"benchmark {dataset} {device} batch={batch_size}: "
                  f"{record['total_seconds_median']} s; {record['chunks_per_second']} chunks/s; "
                  f"VRAM={record.get('vram_peak_reserved_gib')} GiB; errors={len(errors)}", flush=True)
    return metrics, outputs


def benchmark_by_length(provider, sample_rows, catalog_rows, corpus_strata, batch_size=64, repeats=3):
    by_id = {x["chunk_id"]: x for x in catalog_rows}
    provider.batch_size = batch_size
    output = []
    for _, _, label in STRATA:
        group = [x for x in sample_rows if x["stratum"] == label]
        if not group:
            output.append({"stratum": label, "sample_chunks": 0, "status": "no_sample"})
            continue
        ids = [x["chunk_id"] for x in group]
        texts = load_documents(catalog_rows, by_id, ids)
        window_count = sum(x["window_count"] for x in group)
        effective = sum(x["effective_window_tokens"] for x in group)
        provider.embed_documents(texts[:min(4, len(texts))])
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        durations = []
        for _ in range(repeats):
            torch.cuda.synchronize()
            start = time.perf_counter()
            vectors = provider.embed_documents(texts)
            torch.cuda.synchronize()
            durations.append(time.perf_counter() - start)
        median = statistics.median(durations)
        population = corpus_strata.get(label, {})
        sample_count = len(group)
        sample_effective = max(1, effective)
        full_effective = population.get("effective_window_tokens", 0)
        output.append({
            "stratum": label, "sample_chunks": sample_count,
            "corpus_chunks": population.get("chunks", 0), "windows": window_count,
            "effective_window_tokens": effective,
            "total_seconds_median": median,
            "chunks_per_second": sample_count / median,
            "windows_per_second": window_count / median,
            "effective_tokens_per_second": effective / median,
            "weighted_corpus_estimate_seconds_token_ratio": median * full_effective / sample_effective,
            "weighted_corpus_estimate_seconds_chunk_ratio": median * population.get("chunks", 0) / sample_count,
            "repetitions": durations, "truncated_inputs": sum(x["truncated"] for x in provider.last_document_stats),
            "vector_quality": vector_quality(vectors),
            "vram_peak_allocated_gib": torch.cuda.max_memory_allocated() / 1024**3,
            "vram_peak_reserved_gib": torch.cuda.max_memory_reserved() / 1024**3,
        })
        print(f"length stratum cuda batch={batch_size} {label}: {median:.3f}s for {sample_count}", flush=True)
    available = [x for x in output if x.get("weighted_corpus_estimate_seconds_token_ratio") is not None]
    return {"device": "cuda", "batch_size": batch_size, "repeats": repeats,
        "rows": output,
        "estimated_corpus_seconds_by_effective_token_ratio": sum(x["weighted_corpus_estimate_seconds_token_ratio"] for x in available),
        "estimated_corpus_seconds_by_chunk_ratio": sum(x["weighted_corpus_estimate_seconds_chunk_ratio"] for x in available),
        "warning": "Estimaciones orientativas: suman cocientes estratificados de una muestra sobrerrepresentada; reflejan el coste por token o chunk de cada grupo y no reproducen padding/batching global de una corrida completa."}


def compare_vectors(left, right):
    a = np.asarray(left, dtype=np.float64)
    b = np.asarray(right, dtype=np.float64)
    delta = a - b
    norms_a = np.linalg.norm(a, axis=1)
    norms_b = np.linalg.norm(b, axis=1)
    cosine = np.sum(a*b, axis=1) / (norms_a*norms_b)
    return {"rows": int(a.shape[0]), "dimensions": int(a.shape[1]),
        "max_abs_difference": float(np.max(np.abs(delta))),
        "mean_abs_difference": float(np.mean(np.abs(delta))),
        "rmse": float(np.sqrt(np.mean(delta**2))),
        "cosine_similarity_min": float(cosine.min()),
        "cosine_similarity_median": float(np.median(cosine)),
        "cosine_similarity_max": float(cosine.max()),
        "cosine_similarity_p01": float(np.quantile(cosine, .01)),
        "invalid_cpu": vector_quality(left)["invalid_vectors"],
        "invalid_gpu": vector_quality(right)["invalid_vectors"]}


def query_benchmark(providers):
    per_query, vectors = [], {"cpu": [], "cuda": []}
    for device in ("cpu", "cuda"):
        provider = providers[device]
        provider.batch_size = 16
        for spec in QUERIES:
            provider.embed_queries([spec["query"]])
            cuda_sync(device)
            observations = []
            last = None
            for _ in range(QUERY_REPEATS):
                cuda_sync(device)
                start = time.perf_counter()
                last = provider.embed_queries([spec["query"]])
                cuda_sync(device)
                observations.append(time.perf_counter() - start)
            vectors[device].append(np.asarray(last[0], dtype=np.float32))
            stats = provider.last_query_stats[0]
            per_query.append({"device": device, **spec,
                "token_count_with_query_prefix_special": stats["token_count"],
                "window_count": stats["window_count"],
                "latency_seconds_repetitions": observations,
                "latency_seconds_median": statistics.median(observations),
                "latency_seconds_max": max(observations),
                "vector_quality": vector_quality(last)})
            print(f"query {device} {spec['id']}: median={statistics.median(observations):.6f}s", flush=True)
    cpu_mat = np.vstack(vectors["cpu"])
    gpu_mat = np.vstack(vectors["cuda"])
    return per_query, vectors, compare_vectors(cpu_mat, gpu_mat)


def load_cpu_embeddings(path, catalog_path):
    with readonly(path) as db:
        profiles = [dict(r) for r in db.execute("SELECT * FROM embedding_profiles")]
        builds = [dict(r) for r in db.execute("SELECT * FROM embedding_builds")]
        profile = next((p for p in profiles if p["profile_id"] == PROFILE_ID), None)
        build = next((b for b in builds if b["profile_id"] == PROFILE_ID), None)
        if not profile or not build or build["status"] != "complete" or build["embedded_chunks"] != build["target_chunks"]:
            raise RuntimeError("No se encontró el perfil CPU completo esperado en la BD de embeddings")
        rows = list(db.execute("SELECT chunk_id,vector_blob,dimensions,dtype,normalized FROM chunk_embeddings WHERE profile_id=?", (PROFILE_ID,)))
    ids, vectors = [], []
    for row in rows:
        if row["dimensions"] != 384 or row["dtype"] != "float32" or not row["normalized"]:
            raise RuntimeError(f"Metadatos de embedding inesperados para {row['chunk_id']}")
        vec = np.frombuffer(row["vector_blob"], dtype="<f4")
        if vec.shape != (384,) or not np.isfinite(vec).all():
            raise RuntimeError(f"Vector CPU inválido para {row['chunk_id']}")
        ids.append(row["chunk_id"]); vectors.append(vec.copy())
    mat = np.vstack(vectors).astype(np.float32, copy=False)
    with readonly(catalog_path) as db:
        catalog_ids = {r[0] for r in db.execute("SELECT chunk_id FROM chunks")}
    if set(ids) != catalog_ids:
        raise RuntimeError(f"Embeddings no cubren catálogo: stored={len(ids)} chunks={len(catalog_ids)}")
    return profile, build, ids, mat


def candidate_indices(call_pairs, ids, catalog_path):
    if not call_pairs:
        return np.arange(len(ids), dtype=np.int64)
    clauses = " OR ".join("(source=? AND source_id=?)" for _ in call_pairs)
    params = [v for pair in call_pairs for v in pair]
    with readonly(catalog_path) as db:
        eligible = {r[0] for r in db.execute(f"SELECT DISTINCT chunk_id FROM chunk_occurrences WHERE {clauses}", params)}
    return np.asarray([i for i, chunk_id in enumerate(ids) if chunk_id in eligible], dtype=np.int64)


def rank_one(query, docs, ids, candidate, top_k):
    scores = docs[candidate] @ query
    order = np.lexsort((np.asarray(ids, dtype=object)[candidate], -scores))
    ordered = candidate[order]
    selected = ordered[:top_k]
    id_list = [ids[i] for i in selected]
    selected_scores = [float((docs[i] @ query)) for i in selected]
    kth = selected_scores[-1] if len(selected_scores) == top_k else None
    next_score = float(docs[ordered[top_k]] @ query) if len(ordered) > top_k else None
    return id_list, selected_scores, (kth - next_score) if kth is not None and next_score is not None else None


def compare_rankings(ids, docs, query_cpu, query_gpu, specs, candidate_ids=None, top_ks=(5, 10)):
    return compare_rankings_pair(ids, docs, docs, query_cpu, query_gpu, specs, candidate_ids, top_ks)


def compare_rankings_pair(ids, docs_cpu, docs_gpu, query_cpu, query_gpu, specs, candidate_ids=None, top_ks=(5, 10)):
    id_to_index = {x: i for i, x in enumerate(ids)}
    rows = []
    for qidx, spec in enumerate(specs):
        if candidate_ids and spec["id"] in candidate_ids:
            cand_ids = candidate_ids[spec["id"]]
            candidate = np.asarray([id_to_index[x] for x in cand_ids if x in id_to_index], dtype=np.int64)
        else:
            candidate = np.arange(len(ids), dtype=np.int64)
        result = {"query_id": spec["id"], "scope_calls": spec["calls"], "candidate_count": int(len(candidate)), "top_k": {}}
        for k in top_ks:
            cpu_rank, cpu_scores, cpu_margin = rank_one(query_cpu[qidx], docs_cpu, ids, candidate, k)
            gpu_rank, gpu_scores, gpu_margin = rank_one(query_gpu[qidx], docs_gpu, ids, candidate, k)
            a, b = set(cpu_rank), set(gpu_rank)
            shared = a & b
            cpu_pos = {v: i+1 for i, v in enumerate(cpu_rank)}
            gpu_pos = {v: i+1 for i, v in enumerate(gpu_rank)}
            common_position_changes = sum(cpu_pos[v] != gpu_pos[v] for v in shared)
            union = a | b
            result["top_k"][str(k)] = {
                "cpu_ids": cpu_rank, "gpu_ids": gpu_rank,
                "exact_match": cpu_rank == gpu_rank,
                "set_match_count": len(shared),
                "jaccard": len(shared) / len(union) if union else 1.0,
                "common_result_position_changes": common_position_changes,
                "cpu_gpu_common_score_max_abs_delta": max((abs(cpu_scores[cpu_pos[v]-1] - gpu_scores[gpu_pos[v]-1]) for v in shared), default=0.0),
                "cpu_cutoff_margin_k_vs_kplus1": cpu_margin,
                "gpu_cutoff_margin_k_vs_kplus1": gpu_margin,
                "near_boundary": min(x for x in (cpu_margin, gpu_margin) if x is not None) < 1e-6 if cpu_margin is not None and gpu_margin is not None else False,
            }
        rows.append(result)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, default=Path("/tmp/tfm-rag004-corpus"), help="Copia aislada con rag/rag.sqlite3 y rag/embeddings.sqlite3")
    parser.add_argument("--out", type=Path, default=Path("reports/cuda-validation"))
    parser.add_argument("--cpu-repeats", type=int, default=DOCUMENT_REPEATS)
    parser.add_argument("--gpu-repeats", type=int, default=DOCUMENT_REPEATS)
    args = parser.parse_args()
    catalog_path = args.corpus / "rag" / "rag.sqlite3"
    embeddings_path = args.corpus / "rag" / "embeddings.sqlite3"
    if not catalog_path.is_file() or not embeddings_path.is_file():
        raise SystemExit(f"Faltan catálogo/embeddings RAG en {args.corpus}/rag")
    if not torch.cuda.is_available():
        raise SystemExit("CUDA no disponible desde este proceso; no se ejecuta benchmark parcial engañoso.")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "scripts").mkdir(exist_ok=True)
    rows, generations = load_catalog(catalog_path)
    start = time.perf_counter()
    cpu_provider = SentenceTransformerProvider(MODEL, revision=REVISION, device="cpu", batch_size=32)
    cuda_sync("cpu")
    cpu_load_seconds = time.perf_counter() - start
    info = cpu_provider.describe()
    if info.effective_revision != REVISION or info.dimensions != 384:
        raise RuntimeError(f"Modelo inesperado: {info.effective_revision}, {info.dimensions}")
    semantic = info.semantic_configuration
    expected = {"input_policy": "chunk-context-v1", "length_policy": "window_mean", "normalization": "l2-float32", "dtype": "float32", "document_prefix": "passage: ", "query_prefix": "query: ", "max_sequence_length": 512, "window_aggregation": "mean-then-l2"}
    if any(semantic.get(k) != v for k, v in expected.items()):
        raise RuntimeError(f"Configuración semántica distinta de RAG-004: {semantic}")
    prepared, sample, strategy = make_sample(rows, cpu_provider)
    sample_dist = {
        "total_chunks": len(sample),
        "length_strata": dict(Counter(x["stratum"] for x in sample)),
        "sources": dict(Counter(s for x in sample for s in x["sources"])),
        "representations": dict(Counter(x["representation_type"] for x in sample)),
        "block_types": dict(Counter(x["block_type"] for x in sample)),
        "windows": dict(Counter(str(x["window_count"]) for x in sample)),
    }
    sample_payload = {
        "catalog_path": str(catalog_path), "catalog_generations": generations,
        "corpus_distribution": corpus_distribution(rows, prepared),
        "sample_distribution": sample_dist,
        "strategy": strategy,
        "chunks": sample,
    }
    (args.out / "sample.json").write_text(json.dumps(sample_payload, ensure_ascii=False, indent=2) + "\n")

    initial_smi = nvidia_snapshot()
    initial_cuda_mem = torch.cuda.mem_get_info()
    gpu_start = time.perf_counter()
    gpu_provider = SentenceTransformerProvider(MODEL, revision=REVISION, device="cuda", batch_size=64)
    torch.cuda.synchronize()
    gpu_load_seconds = time.perf_counter() - gpu_start
    providers = {"cpu": cpu_provider, "cuda": gpu_provider}
    precision = {
        "model_parameter_dtypes": sorted({str(p.dtype) for p in gpu_provider.model.parameters()}),
        "cuda_matmul_allow_tf32": torch.backends.cuda.matmul.allow_tf32,
        "cudnn_allow_tf32": torch.backends.cudnn.allow_tf32,
        "autocast_enabled_during_benchmark": False,
        "provider_encode_precision": "SentenceTransformer default; no precision argument/override",
        "model_training_before_first_encode": gpu_provider.model.training,
    }
    repeat_counts = {"cpu": args.cpu_repeats, "cuda": args.gpu_repeats}
    cpu_sample = [x for x in sample if x["cpu_subset"]]
    document_metrics, doc_outputs = benchmark_documents(providers, sample, cpu_sample, rows, repeat_counts)
    full_strata = sample_payload["corpus_distribution"]["effective_input_volume_by_stratum"]
    gpu_length_metrics = benchmark_by_length(gpu_provider, sample, rows, full_strata)
    # Pair same input/order; use CPU batch 32 as CPU reference and GPU batch 64 as operating candidate.
    cpu_reference = doc_outputs[("cpu", 32)]
    gpu_reference = doc_outputs[("cuda_common", 64)]
    numeric = {"document_reference_cpu_batch32_vs_gpu_batch64": compare_vectors(cpu_reference, gpu_reference)}
    numeric["document_all_batch_pairs"] = {}
    for cb in CPU_BATCHES:
        for gb in GPU_BATCHES:
            key = f"cpu{cb}_gpu{gb}"
            if ("cpu", cb) in doc_outputs and ("cuda_common", gb) in doc_outputs:
                numeric["document_all_batch_pairs"][key] = compare_vectors(doc_outputs[("cpu", cb)], doc_outputs[("cuda_common", gb)])
            else:
                numeric["document_all_batch_pairs"][key] = {"status": "unavailable_after_OOM_or_incomplete_run"}

    query_metrics, query_vectors, query_comparison = query_benchmark(providers)
    precision["model_eval_active_during_encode"] = not gpu_provider.model.training
    precision["cpu_model_eval_active_during_encode"] = not cpu_provider.model.training
    profile, build, stored_ids, stored_vectors = load_cpu_embeddings(embeddings_path, catalog_path)
    per_query_scope_ids = {spec["id"]: [stored_ids[i] for i in candidate_indices(spec["calls"], stored_ids, catalog_path)] for spec in QUERIES}
    full_rankings = compare_rankings(stored_ids, stored_vectors, query_vectors["cpu"], query_vectors["cuda"], QUERIES, per_query_scope_ids)

    cpu_ids = [x["chunk_id"] for x in cpu_sample]
    cpu_set = set(cpu_ids)
    cpu_sample_scope_ids = {spec["id"]: [cid for cid in per_query_scope_ids[spec["id"]] if cid in cpu_set] for spec in QUERIES}
    sample_doc_query_rankings = compare_rankings_pair(
        cpu_ids, cpu_reference, gpu_reference,
        query_vectors["cpu"], query_vectors["cuda"], QUERIES, cpu_sample_scope_ids)

    used = torch.cuda.memory_allocated() / 1024**3
    total_mem = torch.cuda.get_device_properties(0).total_memory / 1024**3
    torch_dist = importlib.metadata.distribution("torch")
    metrics = {
        "environment": {
            "python": sys.executable, "torch": torch.__version__, "torch_distribution": "pip wheel metadata; +cu132 build",
            "torch_installer": (torch_dist.read_text("INSTALLER") or "").strip(),
            "torch_direct_url_metadata": torch_dist.read_text("direct_url.json"),
            "torch_cuda_runtime": torch.version.cuda, "cuda_available": torch.cuda.is_available(),
            "device_count": torch.cuda.device_count(), "gpu_name": torch.cuda.get_device_name(0),
            "gpu_total_gib": total_mem, "driver_nvidia_smi_initial": initial_smi,
            "torch_mem_get_info_initial_free_bytes": initial_cuda_mem[0], "torch_mem_get_info_initial_total_bytes": initial_cuda_mem[1],
            "runtime_loaded_model_cpu_seconds": cpu_load_seconds, "runtime_loaded_model_gpu_seconds": gpu_load_seconds,
            "semantic_profile_id": info.profile_id, "semantic_configuration": semantic,
            "effective_revision": info.effective_revision, "precision": precision,
            "nvidia_devices_visible_to_process": [str(p) for p in sorted(Path("/dev").glob("nvidia*"))],
            "cuda_related_environment": {k: os.environ[k] for k in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER", "CUDA_HOME", "CUDA_PATH", "LD_LIBRARY_PATH", "NVIDIA_VISIBLE_DEVICES") if k in os.environ},
            "kernel_release": os.uname().release,
            "execution_context": "proceso Python lanzado con autorización fuera del sandbox; el sandbox ordinario no expone /dev/nvidia*",
        },
        "corpus": {"catalog_chunks": len(rows), "stored_cpu_embedding_profile": profile["profile_id"],
            "stored_cpu_embedding_status": build["status"], "stored_cpu_embeddings": len(stored_ids),
            "sample_size": len(sample), "cpu_comparison_sample_size": len(cpu_sample),
            "tokenizer": "E5 tokenizer through SentenceTransformerProvider", "seed": SEED},
        "document_benchmarks": document_metrics,
        "gpu_performance_by_length_stratum": gpu_length_metrics,
        "equivalence": {"documents": numeric, "queries": query_comparison},
        "query_benchmarks": {"repeats_per_query": QUERY_REPEATS, "rows": query_metrics},
        "ranking_stability": {
            "method": "Exact cosine top-k; full-corpus document vectors are existing CPU profile vectors read-only. Query is alternately CPU/GPU and scope candidate IDs are identical for the pair. Stable tie break: chunk_id ascending.",
            "full_corpus_existing_cpu_documents": full_rankings,
            "sample_regenerated_documents_cpu_vs_gpu_same_subset": {
                "cpu_subset_ids": cpu_ids,
                "end_to_end_cpu_vs_gpu_documents_and_queries": sample_doc_query_rankings,
            },
        },
        "limitations": [
            "La muestra es estratificada y deliberadamente sobrerrepresenta estratos raros; no extrapolar throughput crudo sin ponderar por la distribución completa.",
            "La base original del checkout no contiene chunks; se leyó una copia aislada RAG-004 con 11.107 chunks y 11.107 embeddings CPU completos.",
            "Los rankings miden estabilidad frente a variaciones numéricas, no relevancia/precisión/recall.",
        ],
    }
    (args.out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"out": str(args.out), "sample_size": len(sample), "corpus_chunks": len(rows),
        "cuda": torch.cuda.get_device_name(0), "document_benchmarks": document_metrics,
        "query_cpu_gpu": query_comparison}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
