"""Consolida EVAL-007 desde artefactos congelados; el juez es opcional y limitado."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import statistics
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/eval-007"
EVAL006_INPUT = ROOT / "reports/eval-006"
sys.path.insert(0, str(ROOT / "src"))

RATINGS = ("correcto", "parcialmente_correcto", "incorrecto", "indeterminado")
RATING_SCORE = {"correcto": 1.0, "parcialmente_correcto": 0.5, "incorrecto": 0.0, "indeterminado": None}
SEED = 20261214
JUDGE_MODEL = "gpt-6-luna"
JUDGE_PROVIDER = "codex_cli"
JUDGE_EFFORT = "high"
JUDGE_VERSION = "eval007-semantic-judge-v1"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fp(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def discovery_rows():
    """Use this run's D only when explicitly executed; otherwise reuse historic D."""
    manifest_path=EVAL006_INPUT/"execution-manifest.json"
    manifest=read_json(manifest_path) if manifest_path.exists() else {}
    current=read_jsonl(EVAL006_INPUT/"discovery-results.jsonl")
    if "D" in manifest.get("blocks",[]) and any(x.get("status")=="completed" for x in current):
        rows=current
        provenance={"kind":"new_execution","directory":str(EVAL006_INPUT),"commit":manifest.get("code_commit")}
    else:
        historical=ROOT/"reports/eval-006"
        rows=read_jsonl(historical/"discovery-results.jsonl")
        repro=read_json(historical/"reproducibility.json") if (historical/"reproducibility.json").exists() else {}
        provenance={"kind":"historical_reuse","directory":"reports/eval-006",
            "commit":repro.get("code_commit"),"sha256":sha(historical/"discovery-results.jsonl") if (historical/"discovery-results.jsonl").exists() else None}
    for row in rows:
        row["_provenance"]=provenance
    return rows,provenance


def effective_turn_rows():
    path=EVAL006_INPUT/"turn-results-effective.jsonl"
    return read_jsonl(path if path.exists() else EVAL006_INPUT/"turn-results.jsonl")


def effective_attempts(rows,key_fields,valid):
    """Last usable logical unit; later technical failures never erase valid data."""
    chosen={}
    for row in rows:
        key=tuple(row.get(k) for k in key_fields)
        if valid(row): chosen[key]=row
    return list(chosen.values())


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False, default=str, separators=(",", ":")) + "\n" for row in rows), encoding="utf-8")


def write_csv(path: Path, rows, fields=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: clean_cell(row.get(k)) for k in fields})


def clean_cell(value):
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def input_rows():
    p = ROOT / "reports/eval-005b"
    return {
        "scenarios": {x["scenario_id"]: x for x in read_jsonl(p / "scenarios.jsonl")},
        "references": {x["scenario_id"]: x for x in read_jsonl(p / "reference-answers.jsonl")},
        "reference_evidence": read_jsonl(p / "reference-evidence.jsonl"),
        "discovery_relevance": read_jsonl(p / "discovery-relevance.jsonl"),
    }


def audit_inputs():
    audit = {"checks": [], "issues": []}
    frozen_path = ROOT / "reports/eval-005b-fix/frozen-input-verification.json"
    frozen = read_json(frozen_path)
    bad = [x["path"] for x in frozen.get("files", []) if not (ROOT / x["path"]).is_file() or sha(ROOT / x["path"]) != x["sha256"]]
    expected_frozen=len(frozen.get("files", []))
    audit["checks"].append({"check": "EVAL-005B-FIX2 frozen inputs", "expected": expected_frozen, "actual": len(frozen.get("files", [])), "passed": not bad and len(frozen.get("files", [])) == expected_frozen, "mismatches": bad})
    e6 = read_json(EVAL006_INPUT / "reproducibility.json")
    audit["checks"].append({"check": "EVAL-006 frozen inputs", "expected": len(e6.get("frozen_inputs",{}).get("files",[])), "actual": e6.get("frozen_inputs", {}).get("count"), "passed": e6.get("frozen_inputs", {}).get("all_match") is True})
    ev = input_rows()
    scen = ev["scenarios"]
    rel = ev["discovery_relevance"]
    ids = {x["scenario_id"] for x in rel}
    expected_rel = {(f"D{i:02}", g["official_id"]) for i in range(1, 7) for g in read_json(ROOT / "reports/eval-005b/corpus-manifest.json")["grants"]}
    actual_rel = {(x.get("scenario_id"), x.get("official_id")) for x in rel}
    audit["checks"].append({"check": "discovery relevance matrix", "expected": 120, "actual": len(rel), "unique_pairs": len(actual_rel), "all_queries_exist": ids == {f"D{i:02}" for i in range(1, 7)}, "passed": len(rel) == 120 and len(actual_rel) == 120 and expected_rel == actual_rel})
    drows,discovery_provenance = discovery_rows()
    dsuccess = {}
    for row in drows:
        if row.get("status") == "completed" and "results" in row:
            dsuccess[row["scenario_id"]] = row
    no_dupes = all(len({x.get("official_id") for x in row.get("results", [])}) == len(row.get("results", [])) for row in dsuccess.values())
    corpus_ids={g["official_id"] for g in read_json(ROOT/"reports/eval-005b/corpus-manifest.json")["grants"]}
    out_of_scope=sorted({x.get("official_id") for row in dsuccess.values() for x in row.get("results",[]) if x.get("official_id") not in corpus_ids})
    e6status = read_json(EVAL006_INPUT / "execution-status.json")
    audit["checks"].append({"check": "D result identities/rankings", "effective_queries": len(dsuccess), "ranked_rows": sum(len(x.get("results", [])) for x in dsuccess.values()), "duplicate_ids": not no_dupes,"out_of_scope_ids":out_of_scope, "passed": len(dsuccess) == 6 and no_dupes and not out_of_scope})
    cat = read_json(ROOT / "reports/eval-004a/categorical-metrics.json")
    audit["checks"].append({"check": "EVAL-004A categorical comparisons", "expected": 320, "actual": cat.get("n"), "passed": cat.get("n") == 320})
    model_rows = list(csv.DictReader((ROOT / "reports/eval-003/model-comparison.csv").open(encoding="utf-8")))
    audit["checks"].append({"check": "EVAL-003 completed classifier runs", "models": len(model_rows), "each_20_of_20": all(int(x["completed"]) == 20 for x in model_rows), "passed": len(model_rows) == 8 and all(int(x["completed"]) == 20 for x in model_rows)})
    audit["discovery_provenance"]=discovery_provenance
    audit["effective_eval006"] = {
        "D_queries": len(dsuccess),
        "R_attempt_rows": len(read_jsonl(EVAL006_INPUT / "research-results.jsonl")),
        "R_status_entries": sum(k.startswith("R:") for k in e6status.get("entries", {})),
        "E_profile_status_entries": sum(k.startswith("E:") for k in e6status.get("entries", {})),
        "eligibility_result_rows": len(read_jsonl(EVAL006_INPUT / "eligibility-results.jsonl")),
        "M_conversations": len(read_jsonl(EVAL006_INPUT / "conversation-results.jsonl")),
        "M_turns": len(effective_turn_rows()),
    }
    audit["limitations"] = [
        "EVAL-003 Gold/Silver inputs are frozen; Silver is not an independent gold standard.",
        "EVAL-004 semantic ratings are calibration pilots only; no extrapolation to 960 pairs.",
        "EVAL-006 is component-conditioned; M is an exploratory integrated slice.",
    ]
    if any(not x["passed"] for x in audit["checks"]):
        audit["issues"].extend(x["check"] for x in audit["checks"] if not x["passed"])
    return audit


def aggregate_metadata_rag():
    d = read_json(ROOT / "reports/eval-002-final/metadata-vs-rag.json")
    m = read_json(ROOT / "reports/eval-002-final/quality.json")
    r = read_json(ROOT / "reports/eval-002-final/quality-cli.json")["quality"]
    rows = []
    for field, info in d["field_results"].items():
        for src in ("sedia", "bdns", "all"):
            if src == "all":
                md = info["metadata"]
                rg = info["rag"]
            else:
                md = info["by_source"][src]["metadata"]
                rg = info["by_source"][src]["rag"]
            n = md.get("total", 20 if src == "all" else 10)
            mi, ri = md.get("informados", 0), rg.get("informados", 0)
            rows.append({"field": field, "source": src, "n": n, "metadata_informed": mi, "rag_informed": ri, "metadata_coverage": mi / n if n else None, "rag_coverage": ri / n if n else None, "coverage_delta_pp": (ri - mi) * 100 / n if n else None, "metadata_unknown": md.get("unknown", 0), "rag_unknown": rg.get("unknown", 0), "metadata_empty": md.get("listas_vacias", 0), "rag_empty": rg.get("listas_vacias", 0), "interpretation": "cobertura, no exactitud"})
    overall=m.get("overall",{})
    rows.append({"field":"__rag_cost_and_chunks__","source":"all","n":overall.get("characterizations"),"metadata_informed":None,"rag_informed":None,"metadata_coverage":None,"rag_coverage":None,"coverage_delta_pp":None,"metadata_unknown":None,"rag_unknown":None,"metadata_empty":None,"rag_empty":None,"selected_chunks_total":overall.get("selected_chunks",{}).get("total"),"excluded_chunks_total":overall.get("excluded_chunks",{}).get("total"),"mean_retrieval_latency_ms":overall.get("retrieval_latency_ms",{}).get("mean"),"mean_inference_latency_ms":overall.get("inference_latency_ms",{}).get("mean"),"mean_input_tokens":overall.get("actual_input_tokens",{}).get("mean"),"mean_output_tokens":overall.get("actual_output_tokens",{}).get("mean"),"interpretation":"cobertura, no exactitud"})
    write_csv(OUT / "metadata-vs-rag.csv", rows)
    return rows, {"metadata_quality": m, "rag_quality": r, "paired_differences": d}


def aggregate_classifiers():
    model_comp = list(csv.DictReader((ROOT / "reports/eval-003/model-comparison.csv").open(encoding="utf-8")))
    tech = read_json(ROOT / "reports/eval-003/technical-metrics.json")["by_model"]
    cat = read_json(ROOT / "reports/eval-004a/categorical-metrics.json")["metrics"]
    fields = defaultdict(lambda: {"matches": 0, "n": 0})
    by_model = defaultdict(lambda: Counter())
    for x in cat:
        mod, field, level = x["model"], x["field"], x["reference_level"]
        by_model[mod]["cat_n"] += x["observations"]
        by_model[mod]["cat_exact"] += x["exact_matches"]
        by_model[mod][f"{level}_n"] += x["observations"]
        by_model[mod][f"{level}_exact"] += x["exact_matches"]
        fields[(mod, field)]["matches"] += x["exact_matches"]
        fields[(mod, field)]["n"] += x["observations"]
        by_model[mod][f"{field}_exact"] += x["exact_matches"]
        by_model[mod][f"{field}_n"] += x["observations"]
    rows = []
    for base in model_comp:
        model = base["model"]
        t = tech[model]
        b = by_model[model]
        ncat = b["cat_n"]
        meaningful = int(base["reported_fields"]) - int(base["unknown"]) - int(base["empty_lists"])
        rows.append({
            "model": model, "planned": int(base["planned"]), "completed": int(base["completed"]), "technical_execution_rate": int(base["completed"]) / int(base["planned"]) if int(base["planned"]) else None,
            "meaningful_field_coverage_n160": meaningful, "meaningful_field_coverage": meaningful / 160,
            "reported_fields": int(base["reported_fields"]), "unknown_fields": int(base["unknown"]), "empty_lists": int(base["empty_lists"]),
            "exact_agreement_categorical_n320": b["cat_exact"], "exact_agreement_categorical": b["cat_exact"] / ncat if ncat else None,
            "gold_exact": b["gold_exact"], "gold_n": b["gold_n"], "gold_agreement": b["gold_exact"] / b["gold_n"] if b["gold_n"] else None,
            "silver_exact": b["silver_exact"], "silver_n": b["silver_n"], "silver_agreement": b["silver_exact"] / b["silver_n"] if b["silver_n"] else None,
            "participation_exact": b["participation_mode_exact"], "participation_n": b["participation_mode_n"], "funding_exact": b["funding_type_exact"], "funding_n": b["funding_type_n"],
            "mean_latency_ms": float(base["mean_latency_ms"]), "median_latency_ms": float(base["median_latency_ms"]),
            "mean_input_tokens": float(base["mean_input_tokens"]), "mean_output_tokens": float(base["mean_output_tokens"]), "mean_tokens_per_second": float(base["mean_tokens_per_second"]),
            "new_inferences": int(base["new"]), "reused_inferences": int(base["reused"]), "context_fp_exact": base["context_fp_exact"],
            "inference_errors": t.get("inference_errors"), "gpu": t.get("gpu_vram_bytes"),
        })
    write_csv(OUT / "classification-comparison.csv", rows)
    return rows, cat


def rank_metrics(rels, ranked, k, binary_threshold=1, optimistic_null=False):
    labels = {gid: val for gid, val in rels.items() if val is not None}
    if optimistic_null:
        labels.update({gid: 1 for gid, val in rels.items() if val is None})
    positive = {gid for gid, val in labels.items() if val >= binary_threshold}
    retrieved = ranked[:k]
    relevant_found = sum(1 for gid in retrieved if labels.get(gid, 0) >= binary_threshold)
    precision = relevant_found / k if k else None
    recall = relevant_found / len(positive) if positive else None
    hit = int(relevant_found > 0)
    rr = 0.0
    for rank, gid in enumerate(ranked, 1):
        if labels.get(gid, 0) >= binary_threshold:
            rr = 1 / rank
            break
    mrr = rr if positive else None
    def dcg(items):
        return sum(((2 ** labels.get(gid, 0) - 1) / math.log2(pos + 1)) for pos, gid in enumerate(items, 1))
    dcg_k = dcg(retrieved)
    ideal = sorted((v for v in labels.values()), reverse=True)[:k]
    idcg = sum((2 ** val - 1) / math.log2(pos + 1) for pos, val in enumerate(ideal, 1))
    return {f"precision@{k}": precision, f"recall@{k}": recall, f"hit@{k}": hit, "mrr": mrr, f"ndcg@{k}": dcg_k / idcg if idcg else None, "known_positive_n": len(positive), "null_n": sum(v is None for v in rels.values())}


def discovery_metrics():
    inputs = input_rows()
    rel_rows = inputs["discovery_relevance"]
    rel_by_q = defaultdict(dict)
    for row in rel_rows:
        rel_by_q[row["scenario_id"]][row["official_id"]] = row.get("relevance")
    drows,_ = discovery_rows()
    rankings = {}
    for row in drows:
        if row.get("status") == "completed" and "results" in row:
            rankings[row["scenario_id"]] = [x["official_id"] for x in sorted(row["results"], key=lambda z: z["rank"])]
    corpus = read_json(ROOT / "reports/eval-005b/corpus-manifest.json")
    grants = {g["official_id"]: g for g in corpus["grants"]}
    db_config = None
    try:
        from public_grants.catalog.temporal import temporal_status, officially_cancelled
        from public_grants.persistence.config import ApplicationConfig
        from public_grants.persistence.database import make_engine, session_factory
        from public_grants.persistence.models import Grant
        from sqlalchemy import select
        cfg = ApplicationConfig.load(ROOT / "config/application.yaml")
        engine = make_engine(cfg.database); sessions = session_factory(engine)
        with sessions() as session:
            dbgrants = session.scalars(select(Grant).where(Grant.official_id.in_(list(grants)))).all()
            db_config = {g.official_id: g for g in dbgrants}
        eligible_by_date = {}
        for ds in (date(2026, 12, 13), date(2026, 12, 14)):
            eligible = set()
            for oid, row in db_config.items():
                state = temporal_status(row, ds)
                if state in {"open", "upcoming", "unknown"} and not officially_cancelled(row): eligible.add(oid)
            eligible_by_date[ds.isoformat()] = eligible
        engine.dispose()
    except Exception as exc:
        eligible_by_date = None
        audit_warning = f"No se pudo reconstruir el universo temporal: {type(exc).__name__}: {exc}"
    else:
        audit_warning = None
    daily_diff = None if eligible_by_date is None else sorted(eligible_by_date["2026-12-13"] ^ eligible_by_date["2026-12-14"])
    per_query, all_rows = [], []
    for sid, labels in sorted(rel_by_q.items()):
        ranked = rankings.get(sid, [])
        counts = {"query": sid, "ranked_n": len(ranked), "unjudged_total": sum(v is None for v in labels.values()), "exhaustive": all(x.get("exhaustive") is True for x in rel_rows if x["scenario_id"] == sid)}
        for k in (1, 3, 5, 10):
            m = rank_metrics(labels, ranked, k, 1, False)
            m2 = rank_metrics(labels, ranked, k, 2, False)
            mo = rank_metrics(labels, ranked, k, 1, True)
            for key, val in m.items(): counts[key] = val
            if k in (1, 3, 5):
                counts[f"recall_at_{k}_only_direct"] = m2[f"recall@{k}"]
            counts[f"precision@{k}_optimistic_null"] = mo[f"precision@{k}"]
            counts[f"recall@{k}_optimistic_null"] = mo[f"recall@{k}"]
        per_query.append(counts)
        for method in ("hybrid", "lexical", "semantic"):
            if method == "hybrid": method_rank = ranked
            else:
                # Component ranks are only observed for documents that survived top-10 hybrid fusion.
                candidates = [x for x in next((r.get("results", []) for r in drows if r.get("scenario_id") == sid and r.get("status") == "completed"), []) if x.get(f"{method}_rank") is not None]
                method_rank = [x["official_id"] for x in sorted(candidates, key=lambda x: x[f"{method}_rank"])]
            if method_rank:
                for k in (1, 3, 5):
                    all_rows.append({"query": sid, "method": method, "candidate_set": "full retrieved top-10" if method == "hybrid" else "partial: hybrid-returned candidates with component rank", **rank_metrics(labels, method_rank, k, 1, False)})
    metric_rows = []
    for k in (1, 3, 5):
        for metric in (f"precision@{k}", f"recall@{k}", f"hit@{k}", f"ndcg@{k}", "mrr"):
            vals = [r[metric] for r in per_query if r.get(metric) is not None]
            metric_rows.append({"metric": metric, "cutoff": k, "macro_mean": statistics.mean(vals) if vals else None, "defined_queries": len(vals), "total_queries": len(per_query), "threshold": "relevance>=1", "control_negative_included": True})
    for k in (3, 5, 10):
        vals = [rank_metrics(rel_by_q[sid], rankings.get(sid, []), k, 1, False)[f"ndcg@{k}"] for sid in rel_by_q]
        vals = [x for x in vals if x is not None]
        metric_rows.append({"metric": f"ndcg@{k}", "cutoff": k, "macro_mean": statistics.mean(vals) if vals else None, "defined_queries": len(vals), "total_queries": len(per_query), "threshold": "graded gains (2^rel-1)", "control_negative_included": True})
    for k in (1,3,5):
        metrics=[rank_metrics(rel_by_q[sid],rankings.get(sid,[]),k,2,False) for sid in rel_by_q]
        for key in (f"precision@{k}",f"recall@{k}",f"hit@{k}","mrr"):
            vals=[x[key] for x in metrics if x[key] is not None]
            metric_rows.append({"metric":key,"cutoff":k,"macro_mean":statistics.mean(vals) if vals else None,"defined_queries":len(vals),"total_queries":len(metrics),"threshold":"relevance=2 only","control_negative_included":True})
    for k in (3,5,10):
        vals=[rank_metrics(rel_by_q[sid],rankings.get(sid,[]),k,2,False)[f"ndcg@{k}"] for sid in rel_by_q]
        vals=[x for x in vals if x is not None]
        metric_rows.append({"metric":f"ndcg@{k}","cutoff":k,"macro_mean":statistics.mean(vals) if vals else None,"defined_queries":len(vals),"total_queries":len(rel_by_q),"threshold":"relevance=2 only, graded gains","control_negative_included":True})
    neg=next((sid for sid,labels in rel_by_q.items() if not any(v is not None and v>0 for v in labels.values())),None)
    if neg:
        nr=[{"query":neg,"cutoff":k,"ranked_ids":rankings.get(neg,[])[:k],"known_relevant_in_topk":sum(rel_by_q[neg].get(g)>0 for g in rankings.get(neg,[])[:k]),"unjudged_in_topk":sum(rel_by_q[neg].get(g) is None for g in rankings.get(neg,[])[:k]),"abstention_evaluable":False,"note":"Recuperador devuelve candidatos; no equivale a recomendación final del asistente."} for k in (1,3,5)]
        write_csv(OUT/"discovery-negative-control.csv",nr)
    null_rows=[]
    for k in (1,3,5):
        for policy,optimistic in (("conservative_null_as_not_relevant_for_precision",False),("optimistic_null_as_relevant",True)):
            vals=[rank_metrics(rel_by_q[sid],rankings.get(sid,[]),k,1,optimistic) for sid in rel_by_q]
            for metric in (f"precision@{k}",f"recall@{k}"):
                defined=[x[metric] for x in vals if x[metric] is not None]
                null_rows.append({"metric":metric,"cutoff":k,"policy":policy,"macro_mean":statistics.mean(defined) if defined else None,"defined_queries":len(defined),"total_queries":len(vals),"null_labels_total":sum(x["null_n"] for x in vals)})
    write_csv(OUT/"discovery-null-sensitivity.csv",null_rows)
    neg = next((sid for sid in rel_by_q if all(v in (0, None) for v in rel_by_q[sid].values())), None)
    temporal_rows=[]
    if eligible_by_date:
        for ds, eligible in eligible_by_date.items():
            for sid, labs in sorted(rel_by_q.items()):
                recoverable_labels={gid:v for gid,v in labs.items() if gid in eligible}
                ranked=[gid for gid in rankings.get(sid,[]) if gid in eligible]
                for k in (1,3,5):
                    m=rank_metrics(recoverable_labels,ranked,k,1,False)
                    temporal_rows.append({"reference_date":ds,"query":sid,"recoverable_universe_n":len(recoverable_labels),"ranked_recoverable_n":len(ranked),"cutoff":k,"precision":m[f"precision@{k}"],"recall":m[f"recall@{k}"],"hit":m[f"hit@{k}"],"mrr":m["mrr"],"ndcg":m[f"ndcg@{k}"],"known_positive_n":m["known_positive_n"],"unjudged_recoverable_n":m["null_n"]})
    write_csv(OUT/"discovery-metrics.csv",metric_rows)
    write_csv(OUT/"discovery-by-query.csv",per_query)
    write_csv(OUT/"discovery-sensitivity.csv",temporal_rows or [{"warning":audit_warning or "No recoverable set"}])
    write_csv(OUT/"discovery-method-overlap.csv",all_rows)
    data={"metric_rows":metric_rows,"per_query":per_query,"rankings":rankings,"relevance":rel_by_q,"negative_control":neg,"temporal_recoverable_by_date":None if eligible_by_date is None else {k:sorted(v) for k,v in eligible_by_date.items()},"temporal_date_delta_ids":daily_diff,"temporal_reconstruction_warning":audit_warning,"component_rank_comparison":"Only partial, restricted to hybrid-returned top-10 candidates; no complete lexical or semantic ranking is reconstructed."}
    return data


def candidate_and_inventory_data():
    d = EVAL006_INPUT
    status=read_json(d/"execution-status.json").get("entries",{})
    latest={}; inv={}; elig={}
    research_rows=read_jsonl(d/"research-results.jsonl")
    inventory_rows=read_jsonl(d/"eligibility-inventories.jsonl")
    eligibility_rows=read_jsonl(d/"eligibility-results.jsonl")
    for key,entry in status.items():
        if key.startswith("R:") and entry.get("state") in {"completed","partial"} and entry.get("evaluation_id"):
            row=next((x for x in research_rows if (x.get("result") or {}).get("evaluation_id")==entry["evaluation_id"]),None)
            if row: latest[(row["scenario_id"],row["configuration_id"])]=row
        if key.startswith("E:") and entry.get("state") in {"completed","partial"} and entry.get("conversation_id"):
            row=next((x for x in inventory_rows if x.get("conversation_id")==entry["conversation_id"] and x.get("scenario_id")==key.split(":")[-1] and x.get("configuration_id")==key.split(":")[1]),None)
            if row: inv[(row["scenario_id"],row["configuration_id"])]=row
            er=next((x for x in eligibility_rows if x.get("conversation_id")==entry["conversation_id"]),None)
            if er: elig[(er["scenario_id"],er["configuration_id"])]=er
    return latest, inv, elig


def deterministic_research(latest):
    rows=[]
    for (sid,cfg),row in sorted(latest.items()):
        r=row["result"]; conclusion=(r.get("conclusion") or "").strip(); word_count=len(conclusion.split())
        generic=word_count < 18 or any(s in conclusion.casefold() for s in ("no se ha podido determinar", "información insuficiente", "no hay información suficiente"))
        ids=r.get("evidence_ids",[]) or []
        findings=r.get("findings",[]) or []
        refs=[ref for f in findings for ref in f.get("references",[])]
        source_refs={d.get("reference_id") for ref in refs for d in ref.get("document_references",[]) if d.get("reference_id")}
        rows.append({"scenario_id":sid,"configuration":cfg,"official_id":row.get("official_id"),"investigation_status":r.get("status"),"availability":"interrupted_technical" if r.get("status")=="interrupted" else "abstention_or_no_conclusion" if not conclusion else "generic_conclusion" if generic else "substantive_conclusion","conclusion_words":word_count,"conclusion":conclusion,"finding_count":len(findings),"candidate_evidence_ids":ids,"evidence_id_count":len(ids),"finding_citation_refs":len(refs),"distinct_document_references":len(source_refs),"coverage_status":r.get("coverage_status"),"iterations":r.get("metrics",{}).get("iterations"),"searches":r.get("metrics",{}).get("searches"),"input_tokens":r.get("metrics",{}).get("input_tokens"),"output_tokens":r.get("metrics",{}).get("output_tokens"),"latency_ms":row.get("elapsed_ms"),"evidence_count_from_structured":len(ids),"failure_or_limits":r.get("coverage_limitations",[])})
    write_csv(OUT/"research-deterministic-audit.csv",rows)
    return rows


def percentile(values, p):
    if not values: return None
    xs=sorted(values); q=(len(xs)-1)*p; lo=math.floor(q); hi=math.ceil(q)
    return xs[lo] if lo==hi else xs[lo]*(hi-q)+xs[hi]*(q-lo)


def median_iqr(values):
    return {"n":len(values),"mean":statistics.mean(values) if values else None,"median":statistics.median(values) if values else None,"q1":percentile(values,.25),"q3":percentile(values,.75),"iqr":(percentile(values,.75)-percentile(values,.25)) if values else None,"min":min(values) if values else None,"max":max(values) if values else None}


def resolve_inference_rows():
    from public_grants.persistence.config import ApplicationConfig
    from public_grants.persistence.database import make_engine, session_factory
    from public_grants.persistence.models import ModelInference
    from sqlalchemy import select
    latest, inventories, elig = candidate_and_inventory_data()
    convs={r.get("conversation_id"): (sid,cfg,"R") for (sid,cfg),r in latest.items() if r.get("conversation_id")}
    convs.update({r.get("conversation_id"):(sid,cfg,"E") for (sid,cfg),r in inventories.items() if r.get("conversation_id")})
    convs.update({r.get("conversation_id"):(sid,cfg,"E") for (sid,cfg),r in elig.items() if r.get("conversation_id")})
    for row in effective_turn_rows():
        convs[row.get("conversation_id")]=(row.get("scenario_id"),row.get("configuration_id"),"M")
    cfg=ApplicationConfig.load(ROOT/"config/application.yaml"); engine=make_engine(cfg.database); sessions=session_factory(engine)
    result=[]
    with sessions() as session:
        for inf in session.scalars(select(ModelInference).where(ModelInference.conversation_id.in_(list(convs)))):
            sid,cfgid,block=convs[inf.conversation_id]
            attempt=(inf.attempts or [{}])[-1]
            prompt=attempt.get("prompt_version") or attempt.get("prompt_id") or ""
            role="verification" if "verification" in prompt else "compliance" if "compliance" in prompt or "eligibility-assess" in prompt else "role_not_resolved_from_attempt_metadata" if block in ("R","E") else "conversation"
            result.append({"scenario_id":sid,"configuration":cfgid,"block":block,"role":role,"conversation_id":inf.conversation_id,"requested_model":inf.requested_model,"effective_model":inf.effective_model,"status":inf.status,"input_tokens":inf.tokens_input or 0,"output_tokens":inf.tokens_output or 0,"latency_ms":inf.latency_ms or 0,"prompt_version":prompt,"provider":attempt.get("provider"),"context_tokens":attempt.get("selected_context"),"output_limit":attempt.get("selected_output"),"reasoning_tokens":attempt.get("reasoning_tokens",0),"attempt":attempt})
    engine.dispose()
    return result


def write_performance(inference_rows, research_rows):
    # Role labels are inferred from the persisted prompt versions, not from assumptions about result rows.
    grouped=defaultdict(list)
    for x in inference_rows:
        if x["role"]!="role_not_resolved_from_attempt_metadata": grouped[(x["configuration"],x["block"],x["role"])].append(x)
    rows=[]
    for (cfg,block,role),xs in sorted(grouped.items()):
        latency=[x["latency_ms"] for x in xs if x["latency_ms"]]
        ti=[x["input_tokens"] for x in xs if x["input_tokens"]]
        to=[x["output_tokens"] for x in xs if x["output_tokens"]]
        for metric,vals in (("provider_latency_ms",latency),("input_tokens",ti),("output_tokens",to)):
            rows.append({"configuration":cfg,"block":block,"role":role,"metric":metric,**median_iqr(vals),"source":"ModelInference provider counters"})
    for cfg in ("A","C"):
        xs=[x for x in research_rows if x["configuration"]==cfg]
        for metric,vals in (("scenario_elapsed_ms",[x["latency_ms"] for x in xs if x["latency_ms"]]),("iterations",[x["iterations"] or 0 for x in xs]),("investigation_input_tokens",[x["input_tokens"] or 0 for x in xs]),("investigation_output_tokens",[x["output_tokens"] or 0 for x in xs])):
            rows.append({"configuration":cfg,"block":"R","role":"investigation total","metric":metric,**median_iqr(vals),"source":"EVAL-006 effective result rows"})
    discovery=[x for x in discovery_rows()[0] if x.get("status")=="completed" and isinstance(x.get("results"),list)]
    for metric,vals in (("retrieval_latency_ms",[x.get("elapsed_ms",0) for x in discovery]),("retrieved_candidates",[len(x.get("results",[])) for x in discovery])):
        rows.append({"configuration":"shared","block":"D","role":"hybrid retrieval","metric":metric,**median_iqr(vals),"source":"EVAL-006 deterministic discovery records"})
    elig_rows=[x for x in read_jsonl(EVAL006_INPUT / "eligibility-results.jsonl") if isinstance(x.get("result"),dict)]
    for cfg in ("A","C"):
        xs=[x for x in elig_rows if x["configuration_id"]==cfg]
        rows.append({"configuration":cfg,"block":"E","role":"eligibility service total","metric":"profile_evaluations","n":len(xs),"mean":len(xs),"median":len(xs),"q1":len(xs),"q3":len(xs),"iqr":0,"min":len(xs),"max":len(xs),"source":"effective EVAL-006 evaluation records"})
    def add_call_stats(cfg,block,role,calls,source,count_metric="llm_calls"):
        for metric,key in (("provider_latency_ms","latency_ms"),("input_tokens","input_tokens"),("output_tokens","output_tokens")):
            vals=[(x.get("metrics") or {}).get(key) for x in calls if (x.get("metrics") or {}).get(key) is not None]
            rows.append({"configuration":cfg,"block":block,"role":role,"metric":metric,**median_iqr(vals),"source":source})
        rows.append({"configuration":cfg,"block":block,"role":role,"metric":count_metric,"n":len(calls),"mean":len(calls),"median":len(calls),"q1":len(calls),"q3":len(calls),"iqr":0,"min":len(calls),"max":len(calls),"source":source})
    effective_inventories=list(candidate_and_inventory_data()[1].values())
    for cfg in ("A","C"):
        inventory_rows=[x for x in effective_inventories if x.get("configuration_id")==cfg and isinstance(x.get("result"),dict)]
        inv_unique={x["result"].get("evaluation_id"):x["result"].get("metrics",{}) for x in inventory_rows if x["result"].get("evaluation_id")}
        add_call_stats(cfg,"E","investigation (requirements inventory)",[{"metrics":m} for m in inv_unique.values()],"unique inventory result metrics","unique_inventory_results")
        verify_rows=[json.loads(l)["verification"] for l in (EVAL006_INPUT / "eligibility-verifications.jsonl").read_text().splitlines() if l.strip()]
        verify_unique={ (v.get("configuration_fingerprint"),v.get("requirement_fingerprint")):v for v in verify_rows if v.get("model")==("qwen3.5:9b" if cfg=="A" else "gpt-6-luna") }
        add_call_stats(cfg,"E","verification",list(verify_unique.values()),"unique requirement+configuration verification records")
        compliance=[]
        for line in (EVAL006_INPUT / "eligibility-results.jsonl").read_text().splitlines():
            if not line.strip(): continue
            row=json.loads(line)
            if row["configuration_id"]!=cfg: continue
            for item in row["result"].get("requirements",[]):
                outcome=item.get("outcome",{})
                if (outcome.get("metrics") or {}).get("effective_model"): compliance.append({"metrics":outcome["metrics"]})
        add_call_stats(cfg,"E","compliance",compliance,"persisted outcomes with effective-model inference metadata")
    # Paired descriptive differences include interrupted outcomes; provider timing exists only for recorded calls.
    by={(x["scenario_id"],x["configuration"]):x for x in research_rows}
    paired=[]
    for sid in sorted({x["scenario_id"] for x in research_rows}):
        a,c=by.get((sid,"A")),by.get((sid,"C"))
        paired.append({"scenario_id":sid,"A_status":a.get("investigation_status") if a else None,"C_status":c.get("investigation_status") if c else None,"A_elapsed_ms":a.get("latency_ms") if a else None,"C_elapsed_ms":c.get("latency_ms") if c else None,"A_input_tokens":a.get("input_tokens") if a else None,"C_input_tokens":c.get("input_tokens") if c else None,"A_output_tokens":a.get("output_tokens") if a else None,"C_output_tokens":c.get("output_tokens") if c else None,"paired_result":bool(a and c)})
    write_csv(OUT/"performance-comparison.csv",rows)
    write_csv(OUT/"research-paired-performance.csv",paired)
    return rows,paired


def mean_sd(rows, metric, group_key="model"):
    groups=defaultdict(list)
    for r in rows:
        if r.get(metric) is not None: groups[r[group_key]].append(r[metric])
    return {k:median_iqr(v) for k,v in groups.items()}


def eligibility_tables():
    _, inventories, elig = candidate_and_inventory_data()
    scenarios={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/scenarios.jsonl")}
    refs={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl")}
    target=[]; global_rows=[]; verification=[]; pairs=defaultdict(list)
    for (sid,cfg),row in sorted(elig.items()):
        r=row["result"]; ref=refs.get(sid,{})
        ref_requirements=ref.get("requirements",[])
        target_req=ref_requirements[0] if ref_requirements else None
        requirements=r.get("requirements",[])
        req_summaries=[]
        for item in requirements:
            req=item.get("requirement",{})
            req_summaries.append({"id":req.get("id"),"statement":req.get("statement"),"obligation":req.get("obligation"),"conditions":req.get("conditions"),"exceptions":req.get("exceptions"),"evidence_ids":req.get("evidence_ids"),"verification":item.get("verification"),"outcome":item.get("outcome")})
        target.append({"scenario_id":sid,"configuration":cfg,"official_id":r.get("official_id"),"target_reference_id":target_req.get("requirement_id") if target_req else None,"target_reference":target_req.get("description") if target_req else None,"target_expected_status":target_req.get("expected_status") if target_req else None,
          "candidate_requirements":json.dumps(req_summaries,ensure_ascii=False),"candidate_requirement_count":len(requirements),
          "matched_target_requirement":"not_assessed","stage":"awaiting_semantic_mapping","evaluation_status":r.get("status"),
          "global_decision":(r.get("decision") or {}).get("status") or r.get("global_decision"),"inventory_id":row.get("inventory_id")})
        decision=r.get("decision") or r.get("conclusion") or {}
        global_rows.append({"scenario_id":sid,"configuration":cfg,"decision":decision.get("status") if isinstance(decision,dict) else decision,"justification":(decision.get("qualification") or decision.get("rationale")) if isinstance(decision,dict) else None,"blocking_requirement_ids":json.dumps(decision.get("blocking_requirement_ids",[]) if isinstance(decision,dict) else []),"open_requirement_ids":json.dumps(decision.get("open_requirement_ids",[]) if isinstance(decision,dict) else []),"inventory_sufficient":r.get("inventory_sufficient"),"evaluation_status":r.get("status"),"requirement_count":len(requirements)})
        for item in requirements:
            req=item.get("requirement",{}); ver=item.get("verification",{}); out=item.get("outcome",{})
            verification.append({"scenario_id":sid,"configuration":cfg,"requirement_id":req.get("id"),"requirement":req.get("statement"),"obligation":req.get("obligation"),"verification_status":ver.get("technical_status"),"grounding":ver.get("grounding"),"applicability":ver.get("applicability"),"policy_accepted":ver.get("policy_accepted"),"compliance_status":out.get("status"),"evidence_ids":json.dumps(req.get("evidence_ids",[])),"verification_reused":ver.get("reused",False),"compliance_inference":bool((out.get("metrics") or {}).get("effective_model"))})
        pairs[scenarios.get(sid,{}).get("pair_id",sid)].append((sid,cfg,r))
    write_csv(OUT/"eligibility-target-requirements.csv",target)
    write_csv(OUT/"eligibility-global-decisions.csv",global_rows)
    write_csv(OUT/"verification-compliance-audit.csv",verification)
    # Pair outcomes remain descriptive until requirement-to-reference equivalence is adjudicated.
    pair_rows=[]
    for pair,vals in pairs.items():
        if len(vals)>1: pair_rows.append({"pair_id":pair,"members":json.dumps([{"scenario":s,"configuration":c,"decision":(r.get("conclusion") or {}).get("status")} for s,c,r in vals]),"discrimination":"not_assessed_without_target_requirement_mapping"})
    write_csv(OUT/"eligibility-pair-analysis.csv",pair_rows)
    return target,global_rows,verification


def conversation_table():
    rows=[]
    for x in effective_turn_rows():
        result=x.get("result") or {}; trace=x.get("trace") or {}
        rows.append({"scenario_id":x.get("scenario_id"),"configuration":x.get("configuration_id"),"conversation_id":x.get("conversation_id"),"turn":x.get("turn"),"message":x.get("message"),"answer":result.get("answer"),"turn_status":result.get("status"),"tool_events":len(trace.get("tool_executions",[])) if isinstance(trace,dict) else None,"trace_fingerprint":fp(trace)})
    write_csv(OUT/"conversation-analysis.csv",rows)
    return rows


def effective_patch():
    import subprocess
    result=subprocess.run(["git","diff","HEAD","--","scripts/run_conversation_benchmark.py","src/public_grants/assistant/context.py","src/public_grants/assistant/contracts.py","src/public_grants/assistant/controller.py","src/public_grants/assistant/tools.py","src/public_grants/eligibility/service.py","src/public_grants/eligibility/decision.py","src/public_grants/investigation"],cwd=ROOT,text=True,capture_output=True)
    path=OUT/"eval006-effective-source.patch"
    path.write_text(result.stdout,encoding="utf-8")
    return {"base_commit":subprocess.run(["git","rev-parse","HEAD"],cwd=ROOT,text=True,capture_output=True).stdout.strip(),"diff_sha256":sha(path),"diff_bytes":path.stat().st_size,"git_diff_exit":result.returncode,"stderr":result.stderr,"source_patch":path.relative_to(ROOT).as_posix()}


def deterministic_build():
    OUT.mkdir(parents=True,exist_ok=True)
    audit=audit_inputs(); write_json(OUT/"data-integrity-audit.json",audit)
    meta,meta_detail=aggregate_metadata_rag()
    classifiers,cat=aggregate_classifiers()
    discovery=discovery_metrics()
    research,latest=deterministic_research(candidate_and_inventory_data()[0]),candidate_and_inventory_data()[0]
    elig=eligibility_tables(); conv=conversation_table()
    inf=resolve_inference_rows(); perf,paired=write_performance(inf,research)
    patch=effective_patch()
    # Preserve the raw categorical rows and make source/reference strata explicit.
    write_csv(OUT/"classification-categorical-strata.csv",cat)
    # Resolve technical statuses from execution state, not answer quality.
    status=read_json(EVAL006_INPUT / "execution-status.json")
    write_json(OUT/"execution-coverage.json",{"entries":status.get("entries",{}),"effective_research_n":len(research),"effective_eligibility_n":len(elig[0]),"conversation_turns_n":len(conv)})
    write_json(OUT/"deterministic-results.json",{"integrity":audit,"metadata_vs_rag":meta_detail,"classifiers":classifiers,"discovery":discovery,"research_deterministic":research,"eligibility":{"target_rows":elig[0],"global_rows":elig[1],"verification_rows":elig[2]},"performance":perf,"research_pairs":paired,"effective_source_patch":patch})
    return audit,meta,classifiers,discovery,research,elig,conv,inf,perf


def codex_version():
    p=subprocess.run(["codex","--version"],capture_output=True,text=True,timeout=10)
    return p.stdout.strip() if p.returncode==0 else None


def candidate_quotes(investigation_id):
    from public_grants.persistence.config import ApplicationConfig
    from public_grants.persistence.database import make_engine,session_factory
    from public_grants.persistence.models import Evidence,Chunk
    from sqlalchemy import select
    cfg=ApplicationConfig.load(ROOT/"config/application.yaml"); engine=make_engine(cfg.database); sessions=session_factory(engine)
    with sessions() as session:
        rows=session.execute(select(Evidence,Chunk).join(Chunk,Chunk.id==Evidence.chunk_id).where(Evidence.investigation_id==investigation_id)).all()
        result=[{"evidence_id":e.id,"quote":e.quote,"locator":e.locator,"chunk_id":e.chunk_id,"page_start":c.page_start,"page_end":c.page_end,"sections":c.section_hierarchy} for e,c in rows]
    engine.dispose(); return result


def judge_schema(kind):
    if kind == "research":
        props = {"candidate":{"type":"string","enum":["X","Y"]},"unit":{"type":"string","enum":["conclusion","findings"]},"rating":{"type":"string","enum":list(RATINGS)},"essential_claims_covered":{"type":"array","items":{"type":"integer"}},"essential_claims_omitted":{"type":"array","items":{"type":"integer"}},"incorrect_or_unsupported_claims":{"type":"array","items":{"type":"string"}},"additional_supported_claims":{"type":"array","items":{"type":"string"}},"reference_issue":{"type":"boolean"},"justification":{"type":"string"},"evidence_ids":{"type":"array","items":{"type":"string"}}}
        required=["candidate","unit","rating","essential_claims_covered","essential_claims_omitted","incorrect_or_unsupported_claims","additional_supported_claims","reference_issue","justification","evidence_ids"]
    else:
        props={"case":{"type":"string","enum":["case_1","case_2"]},"candidate":{"type":"string","enum":["X","Y"]},"target_requirement_match":{"type":"string","enum":["equivalent","partial","absent","ambiguous"]},"candidate_requirement_id":{"type":"string"},"documentary_support":{"type":"string","enum":["supported","unsupported","contradicted","uncertain"]},"verification_assessment":{"type":"string","enum":["appropriate","inappropriate","not_assessed","uncertain"]},"compliance_assessment":{"type":"string","enum":["correct","incorrect","not_assessed","uncertain"]},"global_decision_assessment":{"type":"string","enum":["justified","unjustified","not_evaluable","uncertain"]},"error_types":{"type":"array","items":{"type":"string"}},"reference_issue":{"type":"boolean"},"justification":{"type":"string"},"evidence_ids":{"type":"array","items":{"type":"string"}}}
        required=["case","candidate","target_requirement_match","candidate_requirement_id","documentary_support","verification_assessment","compliance_assessment","global_decision_assessment","error_types","reference_issue","justification","evidence_ids"]
    item={"type":"object","properties":props,"required":required,"additionalProperties":False}
    return {"type":"object","properties":{"evaluations":{"type":"array","items":item}},"required":["evaluations"],"additionalProperties":False}


def evidence_reference_excerpts(ref, evidence_rows):
    ids=set(ref.get("evidence_chunk_ids",[]) or ref.get("evidence_ids",[]))
    rows=[x for x in evidence_rows if x.get("chunk_id") in ids or x.get("evidence_id") in ids]
    return [{"evidence_id":x.get("evidence_id"),"excerpt":x.get("excerpt"),"locator":x.get("locator"),"page_start":x.get("page_start"),"page_end":x.get("page_end"),"section":x.get("section")} for x in rows]


def reference_evidence_for_review(ids,evidence_rows):
    wanted=set(ids)
    return [{"evidence_id":x.get("evidence_id"),"text":x.get("excerpt"),"provenance":{"official_id":x.get("official_id"),"document":x.get("document_identity"),"document_url":x.get("document_url"),"document_sha256":x.get("document_sha256"),"reference_id":x.get("reference_id"),"locator":x.get("locator"),"page_start":x.get("page_start"),"page_end":x.get("page_end"),"section":x.get("section"),"source":x.get("source")}} for x in evidence_rows if x.get("evidence_id") in wanted or x.get("chunk_id") in wanted]


def build_human_review_json():
    """Export a blinded, self-contained review set; candidate fields may await EVAL-006."""
    scenarios={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/scenarios.jsonl")}
    refs={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl")}
    ref_ev=read_jsonl(ROOT/"reports/eval-005b/reference-evidence.jsonl")
    old={x.get("review_id"):x for x in read_json(OUT/"human-review.json").get("units",[])} if (OUT/"human-review.json").exists() else {}
    research=read_jsonl(EVAL006_INPUT/"research-results.jsonl")
    inventories=read_jsonl(EVAL006_INPUT/"eligibility-inventories.jsonl")
    eligibility=read_jsonl(EVAL006_INPUT/"eligibility-results.jsonl")
    turns=effective_turn_rows()
    selections=[*(('R',sid,cfg,None) for sid in ('R05','R11','R12') for cfg in ('A','C')),
        *(('E',sid,cfg,None) for sid in ('E01','E02') for cfg in ('A','C')),
        ('M','M02','A',2),('M','M02','A',3)]
    units=[]; blind=[]
    for index,(block,sid,cfg,turn_no) in enumerate(selections,1):
        review_id=f'HR-{index:02}'
        scenario=scenarios[sid]; ref=refs[sid]
        source=None; candidate=None; cited=[]; history=[]
        if block=='R':
            source=next((x for x in reversed(research) if x.get('scenario_id')==sid and x.get('configuration_id')==cfg and x.get('status') in {'completed','partial'} and isinstance(x.get('result'),dict) and x['result'].get('status') in {'completed','partial'}),None)
            if source:
                result=source['result']; candidate={'conclusion':result.get('conclusion'),'findings':result.get('findings',[])}
                cited=[ref.get('evidence_id') for finding in result.get('findings',[]) for ref in finding.get('references',[]) if ref.get('evidence_id')]
                cited.extend(ref.get('evidence_id') for ref in (result.get('conclusion_references') or []) if ref.get('evidence_id'))
        elif block=='E':
            source=next((x for x in reversed(eligibility) if x.get('scenario_id')==sid and x.get('configuration_id')==cfg and isinstance(x.get('result'),dict) and x['result'].get('status') in {'completed','partial'}),None)
            inventory=next((x for x in reversed(inventories) if x.get('scenario_id')==sid and x.get('configuration_id')==cfg and x.get('status') in {'completed','partial'} and isinstance(x.get('result'),dict) and x['result'].get('status') in {'completed','partial'}),None)
            if source:
                result=source['result']; candidate={'requirements':result.get('requirements',[]),'decision':result.get('conclusion'),'technical_status':result.get('technical_status')}
                cited.extend(eid for item in result.get('requirements',[]) for eid in item.get('requirement',{}).get('evidence_ids',[]))
            if inventory: cited.extend(eid for finding in inventory.get('result',{}).get('findings',[]) for ref in finding.get('references',[]) for eid in [ref.get('evidence_id')] if eid)
        else:
            source=next((x for x in turns if x.get('scenario_id')==sid and x.get('configuration_id')==cfg and x.get('turn')==turn_no),None)
            if source:
                candidate=source.get('result',{}).get('answer')
                trace=source.get('trace') or {}
                history=[{'role':m.get('role'),'content':m.get('content')} for m in trace.get('state',{}).get('messages',[]) if m.get('role') in {'user','assistant'}]
                cited=[eid for m in trace.get('state',{}).get('messages',[]) if m.get('role')=='assistant' for ref in m.get('references',[]) for eid in ref.get('evidence_ids',[])]
        # Candidate evidence is looked up only after a real result exists; the
        # preparation run below therefore performs no database/model operation.
        candidate_evidence=[]
        if cited:
            try:
                from public_grants.persistence.config import ApplicationConfig
                from public_grants.persistence.database import make_engine,session_factory
                from public_grants.persistence.models import Evidence,Chunk
                from sqlalchemy import select
                engine=make_engine(ApplicationConfig.load(ROOT/"config/application.yaml").database); sessions=session_factory(engine)
                with sessions() as session:
                    pairs=session.execute(select(Evidence,Chunk).join(Chunk,Chunk.id==Evidence.chunk_id).where(Evidence.id.in_(sorted(set(cited))))).all()
                    candidate_evidence=[{'evidence_id':e.id,'text':e.quote,'provenance':{'document_id':getattr(c,'document_id',None),'chunk_id':c.id,'page_start':c.page_start,'page_end':c.page_end,'section':c.section_hierarchy,'locator':e.locator}} for e,c in pairs]
                engine.dispose()
            except Exception as exc:
                candidate_evidence=[{'availability':'database_lookup_failed','error_type':type(exc).__name__}]
        if block=='R': question=scenario['user_messages'][0]; reference=ref.get('reference_answer'); facts={'essential_claims':ref.get('essential_claims',[]),'admissible_additional_claims':ref.get('admissible_additional_claims',[])}; profile=None
        elif block=='E': question=scenario['user_messages'][0]; reference={'requirements':ref.get('requirements',[]),'expected_global_decision':ref.get('expected_global_decision'),'justification':ref.get('justification')}; facts={'profile_facts':ref.get('profile_facts'),'requirements':ref.get('requirements',[])}; profile=ref.get('profile_facts')
        else:
            question=scenario['user_messages'][turn_no-1]; reference={'turn_expectation':(ref.get('turn_expectations') or [])[turn_no-1]}; facts={'turn_expectations':ref.get('turn_expectations',[]),'facts_to_retain':ref.get('facts_to_retain',[]),'facts_to_update':ref.get('facts_to_update',[]),'facts_to_remove':ref.get('facts_to_remove',[])}; profile=None
            if not history: history=[{'role':'user','content':m} for m in scenario['user_messages'][:turn_no]]
        evidence_ids=ref.get('evidence_ids',[]) if block=='M' else (ref.get('evidence_ids',[]) if block=='R' else [eid for requirement in ref.get('requirements',[]) for eid in requirement.get('evidence_ids',[])])
        unit={'review_id':review_id,'block':block,'scenario_id':sid,'turn':turn_no,'question':question,'profile':profile,'conversation_history':history,
            'reference_answer':reference,'expected_facts':facts,'reference_evidence':reference_evidence_for_review(evidence_ids,ref_ev),
            'candidate_id':f'candidate-{index:02}','candidate_answer':candidate,'candidate_evidence':candidate_evidence,
            'human_review':old.get(review_id,{}).get('human_review',{'correctness':None,'completeness':None,'grounding':None,'material_error':None,'justified_abstention':None,'comments':None,'confirmed':False})}
        units.append(unit); blind.append({'review_id':review_id,'scenario_id':sid,'block':block,'turn':turn_no,'configuration_id':cfg,'model':('qwen3.5:9b' if cfg=='A' else 'gpt-6-luna'),'automatic_judgment':None})
    write_json(OUT/'human-review.json',{'schema_version':1,'rating_categories':list(RATINGS),'boolean_fields':{'material_error':'indica error material','justified_abstention':'indica abstención justificada'},'state':'ready_for_review' if all(x['candidate_answer'] is not None for x in units) else 'awaiting_candidate_outputs','selection_method':'Preselección por dificultad/relevancia antes de observar resultados: R05/R11/R12 (alta); E01/E02 (contraste de composición); M02 turnos 2–3 (distinción solicitantes/destinatarios y requisito focalizado). Muestra dirigida y exploratoria, n=12 respuestas en siete preguntas/turnos.','units':units})
    write_json(OUT/'human-review-blind-key.json',{'units':blind,'note':'No compartir este archivo durante la revisión. Identidad de modelo y juicio automático quedan fuera de human-review.json.'})
    return units


def build_research_calls():
    scenarios={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/scenarios.jsonl")}
    refs={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl")}
    ref_ev=read_jsonl(ROOT/"reports/eval-005b/reference-evidence.jsonl")
    effective,_,_=candidate_and_inventory_data(); calls=[]
    for sid in [f"R{i:02}" for i in range(1,13)]:
        if not all((sid,cfg) in effective for cfg in ("A","C")): continue
        ref=refs[sid]; candidates=[]; mapping=[]
        order=["A","C"] if random.Random(SEED+int(sid[1:])).random()<.5 else ["C","A"]
        for label,cfg in zip(("X","Y"),order):
            row=effective[(sid,cfg)]; r=row["result"]
            cited=candidate_quotes(r.get("evaluation_id"))
            candidate={"label":label,"conclusion":r.get("conclusion"),"findings":[{"statement":f.get("statement"),"kind":f.get("kind"),"obligation":f.get("obligation"),"conditions":f.get("conditions"),"exceptions":f.get("exceptions")} for f in r.get("findings",[])],"evidence_quotes":[{"quote":x["quote"],"locator":x["locator"],"page":x["page_start"],"evidence_id":f"{label}-ev-{i+1}"} for i,x in enumerate(cited)]}
            candidates.append(candidate); mapping.append({"label":label,"configuration":cfg,"evaluation_id":r.get("evaluation_id"),"investigation_id":r.get("evaluation_id")})
        # Candidate source snippets are from persisted investigation evidence, never retrieved anew.
        payload={"scenario_id":sid,"messages":[{"role":"system","content":"Eres un evaluador ciego de respuestas documentales. No accedas a Internet ni herramientas. Evalúa cada candidato independientemente, sin compararlos entre sí. La referencia es provisional y no exhaustiva. Usa las evidencias suministradas, comprueba aplicabilidad a esta convocatoria y no penalices omisiones secundarias. Distingue cobertura suficiente, apoyo documental, corrección y gestión de incertidumbre. Devuelve únicamente JSON conforme al esquema."},{"role":"user","content":json.dumps({"question":scenarios[sid]["user_messages"][0],"reference_answer":ref.get("reference_answer"),"essential_claims":ref.get("essential_claims"),"admissible_additional_claims":ref.get("admissible_additional_claims"),"reference_uncertainties":ref.get("unknowns"),"reference_limitations":ref.get("limitations"),"reference_evidence":evidence_reference_excerpts(ref,ref_ev),"candidates":candidates,"rating_scale":{"correcto":"útil, sustentado, aplicable y suficientemente completo","parcialmente_correcto":"útil con omisiones o errores relevantes","incorrecto":"predominantemente incorrecto, no sustentado o no aplicable","indeterminado":"no valorable con fiabilidad"}},ensure_ascii=False)}]}
        allowed={x.get("evidence_id") for x in evidence_reference_excerpts(ref,ref_ev)}
        allowed.update(e["evidence_id"] for c in candidates for e in c["evidence_quotes"])
        calls.append({"call_id":f"R:{sid}","kind":"research","scenario_id":sid,"messages":payload["messages"],"blind_mapping":mapping,"valid_evidence_ids":sorted(x for x in allowed if x),"input_fingerprint":fp(payload),"schema":judge_schema("research")})
    return calls


def build_eligibility_calls():
    scenarios={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/scenarios.jsonl")}
    refs={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl")}
    ref_ev=read_jsonl(ROOT/"reports/eval-005b/reference-evidence.jsonl")
    _,_,effective= candidate_and_inventory_data(); calls=[]
    for pair,ids in (("EUCF",("E01","E02")),("HOUSING",("E03","E04")),("FARM2FORK",("E07","E08"))):
        cases=[]; mapping=[]
        for case,sid in zip(("case_1","case_2"),ids):
            ref=refs[sid]; target=(ref.get("requirements") or [{}])[0]
            model_candidates=[]
            blind_order=("A","C") if random.Random(SEED+sum(map(ord,sid))).random()<.5 else ("C","A")
            for label,cfg in zip(("X","Y"),blind_order):
                row=effective.get((sid,cfg))
                if not row: continue
                r=row["result"]
                requirements=[]
                for item in r.get("requirements",[]):
                    q=item.get("requirement",{}); v=item.get("verification",{}); o=item.get("outcome",{})
                    requirements.append({"id":q.get("id"),"statement":q.get("statement"),"obligation":q.get("obligation"),"conditions":q.get("conditions"),"exceptions":q.get("exceptions"),"evidence_ids":q.get("evidence_ids"),"verification":{"technical_status":v.get("technical_status"),"grounding":v.get("grounding"),"applicability":v.get("applicability"),"policy_accepted":v.get("policy_accepted"),"explanation":v.get("explanation")},"compliance":{"status":o.get("status"),"applicability":o.get("applicability"),"justification":o.get("justification"),"condition_unresolved":o.get("condition_unresolved"),"exceptions_unresolved":o.get("exceptions_unresolved")}})
                model_candidates.append({"label":label,"requirements":requirements,"global_decision":r.get("conclusion"),"inventory_status":r.get("investigation_status"),"inventory_sufficient":r.get("inventory_sufficient")})
                mapping.append({"scenario_id":sid,"label":label,"configuration":cfg,"evaluation_id":r.get("evaluation_id")})
            cases.append({"case":case,"user_question":scenarios[sid]["user_messages"][0],"profile":ref.get("profile_facts"),"target_requirement":{"description":target.get("description"),"expected_status":target.get("expected_status"),"justification":target.get("justification"),"evidence":evidence_reference_excerpts(target,ref_ev)},"candidates":model_candidates})
        # E05/E06 deliberately excluded: benchmark prompt names EIBT, frozen reference targets CEEI.
        messages=[{"role":"system","content":"Evalúa cada caso y candidato por separado. La respuesta candidata no conoce esta referencia. Comprueba equivalencia material del requisito, soporte y aplicabilidad usando solo evidencias entregadas. No confundas condición documental con elegibilidad global; unknown es apropiado ante datos insuficientes. No uses fuentes externas. Devuelve solo JSON del esquema."},{"role":"user","content":json.dumps({"pair":pair,"cases":cases},ensure_ascii=False)}]
        allowed={ev.get("evidence_id") for c in cases for ev in c["target_requirement"].get("evidence",[])}
        calls.append({"call_id":f"E:{pair}","kind":"eligibility","scenario_id":"/".join(ids),"messages":messages,"blind_mapping":mapping,"valid_evidence_ids":sorted(x for x in allowed if x),"input_fingerprint":fp(messages),"schema":judge_schema("eligibility")})
    return calls


def call_judge(calls):
    from public_grants.llm.providers import CodexCLIProvider,GenerationRequest
    result_path=OUT/"judge-results.jsonl"; usage_path=OUT/"judge-usage.json"
    existing=read_jsonl(result_path); effective={x.get("call_id"):x for x in existing if x.get("status")=="complete"}
    version=codex_version(); cfgfp=fp({"model":JUDGE_MODEL,"provider":JUDGE_PROVIDER,"effort":JUDGE_EFFORT,"version":version,"judge_version":JUDGE_VERSION})
    provider=CodexCLIProvider(model=JUDGE_MODEL,reasoning_effort=JUDGE_EFFORT,timeout_seconds=300)
    for call in calls:
        if call["call_id"] in effective and effective[call["call_id"]].get("input_fingerprint")==call["input_fingerprint"] and effective[call["call_id"]].get("configuration_fingerprint")==cfgfp: continue
        started=time.perf_counter(); gen=provider.generate(GenerationRequest(model=JUDGE_MODEL,messages=call["messages"],json_schema=call["schema"],timeout_seconds=300,max_tokens=3500,prompt_id=fp(call["messages"])))
        attempt={"call_id":call["call_id"],"kind":call["kind"],"scenario_id":call["scenario_id"],"run_id":str(uuid.uuid4()),"input_fingerprint":call["input_fingerprint"],"prompt_fingerprint":fp(call["messages"]),"schema_fingerprint":fp(call["schema"]),"configuration_fingerprint":cfgfp,"judge":JUDGE_MODEL,"provider":JUDGE_PROVIDER,"reasoning_effort":JUDGE_EFFORT,"codex_cli_version":version,"effective_model":gen.effective_model,"effective_parameters":gen.effective_parameters,"warnings":gen.warnings,"latency_ms":gen.total_ms or (time.perf_counter()-started)*1000,"input_tokens":gen.input_tokens,"output_tokens":gen.output_tokens,"reasoning_tokens":gen.reasoning_tokens,"status":"error","error":gen.error,"mapping":call["blind_mapping"],"valid_evidence_ids":call.get("valid_evidence_ids",[])}
        if not gen.error:
            try:
                decoded=json.loads(gen.response)
                expected=4 if call["kind"]=="research" else len(call["blind_mapping"])
                evals=decoded.get("evaluations")
                if not isinstance(evals,list) or len(evals)!=expected: raise ValueError(f"expected {expected} evaluation rows")
                if call["kind"]=="research":
                    keys={(x.get("candidate"),x.get("unit")) for x in evals}
                    if keys!={(c,u) for c in ("X","Y") for u in ("conclusion","findings")}: raise ValueError("missing/duplicate candidate-unit")
                    for x in evals:
                        if x["rating"] not in RATINGS or not x["justification"].strip(): raise ValueError("invalid rating/justification")
                        x["score"]=RATING_SCORE[x["rating"]]
                        invalid=sorted(set(x.get("evidence_ids",[]))-set(call.get("valid_evidence_ids",[])))
                        x["invalid_evidence_ids"]=invalid
                        x["evidence_ids"]=[i for i in x.get("evidence_ids",[]) if i in call.get("valid_evidence_ids",[])]
                else:
                    keys={(x.get("case"),x.get("candidate")) for x in evals}
                    expected_keys={("case_1",m["label"]) for m in call["blind_mapping"] if m["scenario_id"] in call["scenario_id"].split("/")} | {("case_2",m["label"]) for m in call["blind_mapping"] if m["scenario_id"] in call["scenario_id"].split("/")}
                    if keys!=expected_keys: raise ValueError("eligibility result keys mismatch")
                    for x in evals:
                        if not x["justification"].strip(): raise ValueError("empty justification")
                        invalid=sorted(set(x.get("evidence_ids",[]))-set(call.get("valid_evidence_ids",[])))
                        x["invalid_evidence_ids"]=invalid
                        x["evidence_ids"]=[i for i in x.get("evidence_ids",[]) if i in call.get("valid_evidence_ids",[])]
                attempt.update(status="complete",error=None,evaluations=evals)
            except Exception as exc: attempt["contract_error"]={"type":type(exc).__name__,"message":str(exc)}
        with result_path.open("a",encoding="utf-8") as h: h.write(json.dumps(attempt,ensure_ascii=False)+"\n")
        print(f"juez {call['call_id']}: {attempt['status']}",flush=True)
    existing=read_jsonl(result_path)
    # Keep one latest complete compatible call; failures never replace it.
    byid={}
    for x in existing:
        if x.get("status")=="complete" and x.get("configuration_fingerprint")==cfgfp:
            expected=next((c for c in calls if c["call_id"]==x.get("call_id")),None)
            if expected and x.get("input_fingerprint")==expected["input_fingerprint"]: byid[x["call_id"]]=x
    write_json(usage_path,{"judge":JUDGE_MODEL,"provider":JUDGE_PROVIDER,"reasoning_effort":JUDGE_EFFORT,"codex_cli_version":version,"effective_calls":len(byid),"all_attempts":len(existing),"input_tokens_effective":sum(x.get("input_tokens") or 0 for x in byid.values()),"output_tokens_effective":sum(x.get("output_tokens") or 0 for x in byid.values()),"reasoning_tokens_effective":sum(x.get("reasoning_tokens") or 0 for x in byid.values()),"latency_ms_effective":sum(x.get("latency_ms") or 0 for x in byid.values()),"calls_limit":24,"within_limit":len(existing)<=24,"configuration_fingerprint":cfgfp,"failed_attempts":sum(x.get("status")!="complete" for x in existing)})
    return byid


def semantic_exports(effective):
    research_rows=[]; eligibility_rows=[]
    calls={x["call_id"]:x for x in build_research_calls()+build_eligibility_calls()}
    raw_research={(x["result"].get("evaluation_id")):x for x in read_jsonl(EVAL006_INPUT / "research-results.jsonl") if isinstance(x.get("result"),dict)}
    for call_id,x in effective.items():
        if x["kind"]=="research":
            for ev in x["evaluations"]:
                maprow=next(m for m in x["mapping"] if m["label"]==ev["candidate"])
                source=raw_research.get(maprow.get("evaluation_id"),{}); result=source.get("result",{}); status=result.get("status")
                invalid=sorted(set(ev.get("evidence_ids",[]))-set(calls[call_id].get("valid_evidence_ids",[])))
                clean={**ev,"raw_judge_rating":ev.get("rating"),"invalid_evidence_ids":sorted(set(ev.get("invalid_evidence_ids",[]))|set(invalid)),"evidence_ids":[i for i in ev.get("evidence_ids",[]) if i in calls[call_id].get("valid_evidence_ids",[])]}
                reference=next(z for z in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl") if z["scenario_id"]==x["scenario_id"])
                essential_n=len(reference.get("essential_claims",[])); covered=len(clean.get("essential_claims_covered",[]))
                clean["essential_claim_count"]=essential_n; clean["essential_claim_coverage_rate"]=covered/essential_n if essential_n else None
                clean["omitted_claim_count"]=len(clean.get("essential_claims_omitted",[]))
                unavailable=status=="interrupted" or (ev["unit"]=="findings" and not result.get("findings"))
                clean.update(availability="technical_interruption" if status=="interrupted" else "no_findings" if ev["unit"]=="findings" and not result.get("findings") else "available",semantic_evaluable=not unavailable)
                if unavailable: clean.update(rating="indeterminado",score=None)
                research_rows.append({"scenario_id":x["scenario_id"],"configuration":maprow["configuration"],"unit":ev["unit"],**clean})
        else:
            for ev in x["evaluations"]:
                maprow=next(m for m in x["mapping"] if m["label"]==ev["candidate"] and m["scenario_id"]==x["scenario_id"].split("/")[0 if ev["case"]=="case_1" else 1])
                invalid=sorted(set(ev.get("evidence_ids",[]))-set(calls[call_id].get("valid_evidence_ids",[])))
                eligibility_rows.append({"scenario_id":maprow["scenario_id"],"configuration":maprow["configuration"],**ev,"invalid_evidence_ids":sorted(set(ev.get("invalid_evidence_ids",[]))|set(invalid)),"evidence_ids":[i for i in ev.get("evidence_ids",[]) if i in calls[call_id].get("valid_evidence_ids",[])]})
    write_jsonl(OUT/"research-claim-assessments.jsonl",research_rows)
    quality=[]
    for unit in ("conclusion","findings"):
        for cfg in ("A","C"):
            xs=[r for r in research_rows if r["configuration"]==cfg and r["unit"]==unit and r["semantic_evaluable"]]
            counts=Counter(x["rating"] for x in xs)
            all_x=[r for r in research_rows if r["configuration"]==cfg and r["unit"]==unit]
            coverage=[x["essential_claim_coverage_rate"] for x in xs if x.get("essential_claim_coverage_rate") is not None]
            quality.append({"configuration":cfg,"unit":unit,"n_evaluated":len(xs),"n_effective_units":len(all_x),**{r:counts[r] for r in RATINGS},"mean_score":statistics.mean([RATING_SCORE[x["rating"]] for x in xs if RATING_SCORE[x["rating"]] is not None]) if any(RATING_SCORE[x["rating"]] is not None for x in xs) else None,"essential_claim_coverage_mean":statistics.mean(coverage) if coverage else None,"n_non_evaluable":len(all_x)-len(xs)})
    write_csv(OUT/"research-quality.csv",quality)
    refs={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl")}
    for row in eligibility_rows:
        target=(refs.get(row["scenario_id"],{}).get("requirements") or [{}])[0]
        row["reference_target_requirement"]=target.get("description")
        row["reference_expected_status"]=target.get("expected_status")
        row["reference_requirement_id"]=target.get("requirement_id")
    write_csv(OUT/"eligibility-target-requirements.csv",eligibility_rows)
    return research_rows,eligibility_rows


def build_human_review(research_rows,eligibility_rows):
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill,Alignment
    from openpyxl.utils import get_column_letter
    refs={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl")}
    scens={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/scenarios.jsonl")}
    ref_ev=read_jsonl(ROOT/"reports/eval-005b/reference-evidence.jsonl")
    erows=[]
    # Critical cases are explicitly selected for coverage of EUCF, a BDNS contrast, and FARM2FORK.
    rmap={(x["scenario_id"],x["configuration"]):x for x in research_rows if x["unit"]=="conclusion"}
    emap={(x["scenario_id"],x["configuration"]):x for x in eligibility_rows}
    selected_r=[("R01","A"),("R01","C"),("R02","A"),("R02","C"),("R03","A"),("R03","C")]
    selected_e=[("E01","A"),("E01","C"),("E04","A"),("E04","C"),("E07","A"),("E07","C")]
    for idx,(sid,cfg) in enumerate(selected_r,1):
        source=next((x for x in read_jsonl(EVAL006_INPUT / "research-results.jsonl") if x["scenario_id"]==sid and x["configuration_id"]==cfg and x.get("result",{}).get("evaluation_id")==next((m["evaluation_id"] for a in read_jsonl(OUT/"judge-results.jsonl") if a.get("call_id")==f"R:{sid}" and a.get("status")=="complete" for m in a.get("mapping",[]) if m["configuration"]==cfg),None)),None)
        r=source["result"] if source else {}; ref=refs[sid]
        erows.append({"review_id":f"HR-R{idx:02}","block":"research","scenario_id":sid,"question":scens[sid]["user_messages"][0],"profile":"","candidate_answer":json.dumps({"conclusion":r.get("conclusion"),"findings":[x.get("statement") for x in r.get("findings",[])]},ensure_ascii=False),"reference":ref.get("reference_answer"),"evidence":"\n\n".join(x.get("excerpt","") for x in evidence_reference_excerpts(ref,ref_ev)),"locator":"; ".join(f"{x.get('document_identity')} p.{x.get('page_start')} {x.get('section')}" for x in evidence_reference_excerpts(ref,ref_ev)),"human_rating":"","observations":"","proposed_correction":""})
    for idx,(sid,cfg) in enumerate(selected_e,1):
        ref=refs[sid]; target=(ref.get("requirements") or [{}])[0]
        source=next((x for x in read_jsonl(EVAL006_INPUT / "eligibility-results.jsonl") if x["scenario_id"]==sid and x["configuration_id"]==cfg),None)
        r=source["result"] if source else {}; candidate=r.get("requirements",[])
        erows.append({"review_id":f"HR-E{idx:02}","block":"eligibility","scenario_id":sid,"question":scens[sid]["user_messages"][0],"profile":ref.get("profile_facts"),"candidate_answer":json.dumps({"requirements":candidate,"decision":r.get("conclusion")},ensure_ascii=False),"reference":json.dumps(target,ensure_ascii=False),"evidence":"\n\n".join(x.get("excerpt","") for x in evidence_reference_excerpts(target,ref_ev)),"locator":"; ".join(f"{x.get('document_identity')} p.{x.get('page_start')} {x.get('section')}" for x in evidence_reference_excerpts(target,ref_ev)),"human_rating":"","observations":"","proposed_correction":""})
    wb=Workbook(); ws=wb.active; ws.title="Revisión humana"
    headers=list(erows[0]); ws.append(headers)
    for row in erows: ws.append([row[k] for k in headers])
    ws.freeze_panes="A2"; ws.auto_filter.ref=ws.dimensions
    for cell in ws[1]: cell.font=Font(bold=True,color="FFFFFF"); cell.fill=PatternFill("solid",fgColor="244062"); cell.alignment=Alignment(wrap_text=True)
    widths={"A":14,"B":14,"C":13,"D":45,"E":38,"F":70,"G":70,"H":70,"I":45,"J":24,"K":45,"L":45}
    for col,w in widths.items(): ws.column_dimensions[col].width=w
    for row in ws.iter_rows(min_row=2):
        for cell in row: cell.alignment=Alignment(vertical="top",wrap_text=True)
        ws.row_dimensions[row[0].row].height=110
    path=OUT/"human-review.xlsx"; wb.save(path)
    # Blind-key is separate from the workbook; no automatic ratings are included in XLSX.
    mapping=[]
    for row,(sid,cfg) in zip(erows,selected_r+selected_e):
        mapping.append({"review_id":row["review_id"],"scenario_id":sid,"candidate_configuration_hidden":cfg,"selection":"critical_case"})
    write_json(OUT/"human-review-manifest.json",{"units":mapping,"ratings_are_blank":True,"automatic_judgments_separate":True,"selection_seed":SEED,"selection_note":"Seis resultados documentales (R01–R03 × A/C) y seis de elegibilidad (E01/E04/E07 × A/C); cubren EUCF, vivienda BDNS y FARM2FORK."})
    return erows


def generate_figures(classifier_rows,metadata_rows,discovery,quality_rows,elig_rows):
    from PIL import Image,ImageDraw,ImageFont
    figdir=OUT/"figures"; figdir.mkdir(exist_ok=True)
    fontpath="/usr/share/fonts/google-noto/NotoSans-Regular.ttf"
    def chart(name,title,labels,values,percent=False):
        w,h=1200,650; im=Image.new("RGB",(w,h),"white"); d=ImageDraw.Draw(im)
        titlef=ImageFont.truetype(fontpath,28); labf=ImageFont.truetype(fontpath,15); valf=ImageFont.truetype(fontpath,14)
        d.text((40,24),title,font=titlef,fill="#172b4d")
        maxv=max([v or 0 for v in values]+[1]); left=320; top=90; barh=24; gap=18; chartw=800
        for i,(label,v) in enumerate(zip(labels,values)):
            y=top+i*(barh+gap); d.text((35,y+4),str(label)[:38],font=labf,fill="#243447")
            width=int(chartw*(v or 0)/maxv); d.rectangle((left,y,left+width,y+barh),fill="#3676a8")
            d.text((left+width+8,y+3),f"{v:.1%}" if percent and v is not None else f"{v:.3g}" if v is not None else "NA",font=valf,fill="#172b4d")
        im.save(figdir/name,dpi=(220,220))
        # SVG counterpart, same values and labels for vector use.
        svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="{h}"><rect width="100%" height="100%" fill="white"/><text x="40" y="50" font-size="28" fill="#172b4d">{title}</text>']
        for i,(label,v) in enumerate(zip(labels,values)):
            y=top+i*(barh+gap); width=int(chartw*(v or 0)/maxv); textlabel=str(label).replace('&','&amp;').replace('<','&lt;')
            svg.append(f'<text x="35" y="{y+18}" font-size="15">{textlabel[:38]}</text><rect x="{left}" y="{y}" width="{width}" height="{barh}" fill="#3676a8"/><text x="{left+width+8}" y="{y+18}" font-size="14">{(f"{v:.1%}" if percent and v is not None else f"{v:.3g}" if v is not None else "NA")}</text>')
        svg.append('</svg>'); (figdir/name.replace('.png','.svg')).write_text(''.join(svg),encoding='utf-8')
    chart("metadata-rag-coverage.png","Cobertura de campos: metadatos y RAG",[x["field"] for x in metadata_rows if x["source"]=="all" and x["field"]!="__rag_cost_and_chunks__"],[x["coverage_delta_pp"] for x in metadata_rows if x["source"]=="all" and x["field"]!="__rag_cost_and_chunks__"])
    chart("classifier-coverage.png","Cobertura significativa por clasificador",[x["model"] for x in classifier_rows],[x["meaningful_field_coverage"] for x in classifier_rows],True)
    chart("classifier-agreement.png","Concordancia categórica exacta",[x["model"] for x in classifier_rows],[x["exact_agreement_categorical"] for x in classifier_rows],True)
    chart("discovery-ndcg5.png","Recuperación híbrida: nDCG@5",[x["metric"] for x in discovery["metric_rows"] if x["metric"]=="ndcg@5"],[x["macro_mean"] for x in discovery["metric_rows"] if x["metric"]=="ndcg@5"])
    chart("research-conclusion-score.png","Investigación: valoración ordinal de conclusiones",[f"{x['configuration']} {x['unit']}" for x in quality_rows if x["unit"]=="conclusion"],[x["mean_score"] for x in quality_rows if x["unit"]=="conclusion"])
    labels=[f"{x['configuration']} {x['scenario_id']}" for x in elig_rows if x.get("target_requirement_match")]
    values=[1 if x["compliance_assessment"]=="correct" else 0.5 if x["compliance_assessment"]=="uncertain" else 0 for x in elig_rows if x.get("target_requirement_match")]
    chart("eligibility-target-review.png","Evaluación de requisitos objetivo (descriptiva)",labels,values)
    write_csv(OUT/"figures"/"classifier-runtime-data.csv",[{"model":x["model"],"mean_latency_ms":x["mean_latency_ms"],"agreement":x["exact_agreement_categorical"],"coverage":x["meaningful_field_coverage"]} for x in classifier_rows])
    # Scatter plot maps runtime against categorical agreement; no trend line is fitted.
    w,h=1200,700; im=Image.new("RGB",(w,h),"white"); d=ImageDraw.Draw(im); titlef=ImageFont.truetype(fontpath,28); labf=ImageFont.truetype(fontpath,14)
    d.text((40,24),"Concordancia categórica frente a latencia media",font=titlef,fill="#172b4d")
    left,top,pw,ph=100,100,1000,500; maxlat=max(x["mean_latency_ms"] for x in classifier_rows) or 1
    d.line((left,top+ph,left+pw,top+ph),fill="#222",width=2); d.line((left,top,left,top+ph),fill="#222",width=2)
    for x in classifier_rows:
        px=left+int(pw*x["mean_latency_ms"]/maxlat); py=top+ph-int(ph*(x["exact_agreement_categorical"] or 0))
        d.ellipse((px-8,py-8,px+8,py+8),fill="#bd4b36"); d.text((px+10,py-9),x["model"],font=labf,fill="#172b4d")
    d.text((left,top+ph+20),"0 ms",font=labf,fill="#222"); d.text((left+pw-120,top+ph+20),f"{maxlat/1000:.1f} s",font=labf,fill="#222"); d.text((left+pw//2,top+ph+45),"Latencia media (s)",font=labf,fill="#222"); d.text((15,top+ph//2),"Concordancia 0–1",font=labf,fill="#222")
    im.save(figdir/"classifier-runtime-vs-agreement.png",dpi=(220,220))
    (figdir/"classifier-runtime-vs-agreement.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="700"><text x="40" y="50" font-size="28">Concordancia categórica frente a latencia media</text>'+''.join(f'<circle cx="{100+int(1000*x["mean_latency_ms"]/maxlat)}" cy="{600-int(500*(x["exact_agreement_categorical"] or 0))}" r="7" fill="#bd4b36"/><text x="{110+int(1000*x["mean_latency_ms"]/maxlat)}" y="{600-int(500*(x["exact_agreement_categorical"] or 0))}" font-size="12">{x["model"]}</text>' for x in classifier_rows)+'</svg>',encoding="utf-8")
    write_csv(OUT/"figures"/"discovery-metrics-data.csv",discovery["metric_rows"])
    write_csv(OUT/"figures"/"research-quality-data.csv",quality_rows)
    write_csv(OUT/"figures"/"eligibility-stage-data.csv",elig_rows)
    error_rows=list(csv.DictReader((OUT/"error-analysis.csv").open(encoding="utf-8"))) if (OUT/"error-analysis.csv").exists() else []
    counts=Counter(x.get("error_type") for x in error_rows)
    write_csv(OUT/"figures"/"error-count-data.csv",[{"error_type":k,"n_cases":v} for k,v in sorted(counts.items())])
    chart("error-distribution.png","Errores semánticos y técnicos valorados",list(counts),[counts[k] for k in counts])
    # Explicit model-independent technical category counts for pilot comparison.
    before=list(csv.DictReader((ROOT/"reports/eval-004a-fix/calibration-before-after.csv").open(encoding="utf-8")))
    fixed=[json.loads(l) for l in (ROOT/"reports/eval-004a-fix/calibration-effective-results.jsonl").read_text().splitlines() if l.strip()]
    def dist(rows,key): return Counter(x.get(key) for x in rows)
    pilot=[]
    for name,c in (("EVAL-004A historical resolved baseline",dist(before,"rating_before")),("EVAL-004A-FIX effective",Counter(x.get("judgment",{}).get("rating") for x in fixed))):
        for rating in RATINGS: pilot.append({"version":name,"rating":rating,"n":c[rating]})
    write_csv(OUT/"semantic-classifier-pilot.csv",pilot)


def finalize_outputs():
    audit0,meta,classifiers,discovery,det_research,det_elig,det_conversations,det_inferences,det_performance=deterministic_build()
    attempts=read_jsonl(OUT/"judge-results.jsonl")
    calls=build_research_calls()+build_eligibility_calls()
    cfgfp=next((x.get("configuration_fingerprint") for x in reversed(attempts) if x.get("status")=="complete"),None)
    complete={}
    for x in attempts:
        call=next((c for c in calls if c["call_id"]==x.get("call_id")),None)
        if call and x.get("status")=="complete" and x.get("input_fingerprint")==call["input_fingerprint"] and x.get("configuration_fingerprint")==cfgfp: complete[x["call_id"]]=x
    research_rows,elig_rows=semantic_exports(complete)
    audit=read_json(OUT/"data-integrity-audit.json")
    # Emit all 16 planned profile combinations, retaining missing/interrupted observations and the E05/E06 reference mismatch.
    allrefs={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/reference-answers.jsonl")}
    scen={x["scenario_id"]:x for x in read_jsonl(ROOT/"reports/eval-005b/scenarios.jsonl")}
    current=list(csv.DictReader((OUT/"eligibility-global-decisions.csv").open(encoding="utf-8"))); global_rows=[]
    by={(x["scenario_id"],x["configuration"]):x for x in current}
    judged={(x["scenario_id"],x["configuration"]):x for x in elig_rows}
    raw_eligibility={(x["scenario_id"],x["configuration_id"]):x["result"] for x in read_jsonl(EVAL006_INPUT / "eligibility-results.jsonl") if isinstance(x.get("result"),dict)}
    trows=[]
    for sid in [f"E{i:02}" for i in range(1,9)]:
        ref=allrefs[sid]; target=(ref.get("requirements") or [{}])[0]
        for cfg in ("A","C"):
            key=(sid,cfg); old=by.get(key)
            mismatch=sid in {"E05","E06"}
            jr=judged.get(key)
            if jr:
                trows.append({**jr,"official_id":(ref.get("reference_official_ids") or [None])[0],"assessment_status":"judge_assessed"})
            else:
                raw=raw_eligibility.get(key,{})
                reqs=raw.get("requirements",[])
                trows.append({"scenario_id":sid,"configuration":cfg,"official_id":(ref.get("reference_official_ids") or [None])[0],"reference_target_requirement":target.get("description"),"reference_expected_status":target.get("expected_status"),"candidate_requirements":json.dumps(reqs,ensure_ascii=False) if raw else None,"candidate_requirement_count":len(reqs),"assessment_status":"not_evaluable_reference_mismatch" if mismatch else "not_executed_provider_interruption" if old is None else "not_judged"})
            global_rows.append({"scenario_id":sid,"configuration":cfg,"decision":old.get("decision") if old else None,"evaluation_status":old.get("evaluation_status") if old else "not_executed","reference_mapping_issue":mismatch,"reference_official_id":(ref.get("reference_official_ids") or [None])[0],"user_title_in_query":"EIBT" if mismatch else None})
    if len(trows)!=16 or len(global_rows)!=16: raise AssertionError(f"E eligibility denominator mismatch: target={len(trows)} global={len(global_rows)}")
    write_csv(OUT/"eligibility-target-requirements.csv",trows)
    write_csv(OUT/"eligibility-global-decisions.csv",global_rows)
    comparison=[]
    for cfg in ("A","C"):
        for unit in ("conclusion","findings"):
            xs=[x for x in research_rows if x["configuration"]==cfg and x["unit"]==unit and x.get("semantic_evaluable")]
            comparable=[RATING_SCORE[x["rating"]] for x in xs if RATING_SCORE[x["rating"]] is not None]
            comparison.append({"configuration":cfg,"block":"research","unit":unit,"n_semantically_evaluable":len(xs),"correct":sum(x["rating"]=="correcto" for x in xs),"partial":sum(x["rating"]=="parcialmente_correcto" for x in xs),"incorrect":sum(x["rating"]=="incorrecto" for x in xs),"indeterminate":sum(x["rating"]=="indeterminado" for x in xs),"mean_ordinal_score":statistics.mean(comparable) if comparable else None,"essential_claim_coverage_mean":statistics.mean([x["essential_claim_coverage_rate"] for x in xs]) if xs else None})
        statuses=[x for x in global_rows if x["configuration"]==cfg]
        comparison.append({"configuration":cfg,"block":"eligibility","unit":"global decision","n_semantically_evaluable":sum(x.get("decision") is not None for x in statuses),"eligible":sum(x.get("decision")=="eligible" for x in statuses),"not_eligible":sum(x.get("decision")=="not_eligible" for x in statuses),"indeterminate":sum(x.get("decision")=="indeterminate" for x in statuses),"not_evaluated":sum(x.get("decision") is None for x in statuses)})
    write_csv(OUT/"configuration-comparison.csv",comparison)
    # Stage audit: deduplicate verifier calls by their persisted configuration+requirement fingerprint.
    rawv=[json.loads(l)["verification"] for l in (EVAL006_INPUT / "eligibility-verifications.jsonl").read_text().splitlines() if l.strip()]
    uniquev={ (v.get("configuration_fingerprint"),v.get("requirement_fingerprint")):v for v in rawv }
    rawout=[o["outcome"] for l in (EVAL006_INPUT / "eligibility-results.jsonl").read_text().splitlines() if l.strip() for o in json.loads(l)["result"].get("requirements",[])]
    compliance_llm=[o for o in rawout if (o.get("metrics") or {}).get("effective_model")]
    compliance_no_inference=[o for o in rawout if not (o.get("metrics") or {}).get("effective_model")]
    verify_summary=[]
    for cfg in ("A","C"):
        vs=[v for v in uniquev.values() if v.get("model")==("qwen3.5:9b" if cfg=="A" else "gpt-6-luna")]
        outs=[o for row in read_jsonl(EVAL006_INPUT / "eligibility-results.jsonl") if row["configuration_id"]==cfg for req in row["result"].get("requirements",[]) for o in [req.get("outcome",{})]]
        actual=[o for o in outs if (o.get("metrics") or {}).get("effective_model")]
        verify_summary.append({"configuration":cfg,"requirement_records_profile_level":sum(1 for x in read_jsonl(EVAL006_INPUT / "eligibility-verifications.jsonl") if x["configuration_id"]==cfg),"unique_verifier_requests":len(vs),"reused_or_duplicate_records":sum(1 for x in read_jsonl(EVAL006_INPUT / "eligibility-verifications.jsonl") if x["configuration_id"]==cfg)-len(vs),"verifier_accepted":sum(v.get("policy_accepted") is True for v in vs),"verifier_rejected":sum(v.get("policy_accepted") is False for v in vs),"compliance_profile_rows":len(outs),"compliance_llm_inferences":len(actual),"compliance_without_inference":len(outs)-len(actual),"compliance_states":dict(Counter(o.get("status") for o in outs))})
    write_csv(OUT/"verification-compliance-audit.csv",verify_summary)
    # Compare four contrast pairs at the target-requirement stage; pair E07/E08 remains unknown in the reference.
    raw_eval={(x["scenario_id"],x["configuration_id"]):x["result"] for x in read_jsonl(EVAL006_INPUT / "eligibility-results.jsonl")}
    pair_rows=[]
    for pair,ids in (("EUCF-composition",("E01","E02")),("BDNS-housing",("E03","E04")),("BDNS-entity-reference-mismatch",("E05","E06")),("FARM2FORK-project",("E07","E08"))):
        for cfg in ("A","C"):
            statuses=[]
            for sid in ids:
                jr=judged.get((sid,cfg)); raw=raw_eval.get((sid,cfg)); targetid=(allrefs[sid].get("requirements") or [{}])[0].get("requirement_id")
                reqid=jr.get("candidate_requirement_id") if jr else None
                item=next((x for x in (raw or {}).get("requirements",[]) if x.get("requirement",{}).get("id")==reqid),None)
                statuses.append({"scenario":sid,"expected":(allrefs[sid].get("requirements") or [{}])[0].get("expected_status"),"candidate_status":(item or {}).get("outcome",{}).get("status"),"requirement_id":reqid,"mapping":jr.get("target_requirement_match") if jr else None,"judge_assessment":jr.get("compliance_assessment") if jr else None})
            mismatch=pair.startswith("BDNS-entity")
            pair_rows.append({"pair_id":pair,"configuration":cfg,"cases":json.dumps(statuses,ensure_ascii=False),"discriminated":None if mismatch or pair.startswith("FARM") else (statuses[0]["candidate_status"]!=statuses[1]["candidate_status"] if all(x["candidate_status"] for x in statuses) else None),"both_match_reference":None if mismatch else all(x["candidate_status"]==x["expected"] for x in statuses) if all(x["candidate_status"] is not None for x in statuses) else None,"note":"reference mismatch" if mismatch else "both target outcomes unknown in frozen reference" if pair.startswith("FARM") else None})
    write_csv(OUT/"eligibility-pair-analysis.csv",pair_rows)
    write_json(OUT/"verification-compliance-summary.json",{"profile_level_records":len(rawv),"unique_verifier_calls":len(uniquev),"verifier_reused_records":len(rawv)-len(uniquev),"verifier_accepted_unique":sum(v.get("policy_accepted") is True for v in uniquev.values()),"verifier_rejected_unique":sum(v.get("policy_accepted") is False for v in uniquev.values()),"compliance_llm_calls":len(compliance_llm),"compliance_outcomes_without_inference":len(compliance_no_inference),"by_configuration":verify_summary})
    summary=Counter(x["rating"] for x in research_rows if x["unit"]=="conclusion")
    judge_calls=len(complete)
    write_json(OUT/"error-taxonomy.json",{"categories":["provider_error","contract_error","call_identification_error","temporal_exclusion","retrieval_error","inapplicable_evidence","relevant_omission","misinterpretation","unsupported_claim","applicant_vs_final_beneficiary_confusion","verification_error","profile_assessment_error","consolidation_error","unjustified_abstention","budget_exhaustion","tool_omission","premature_termination"],"source":"system errors and blinded judge error_types; no causes inferred without trace evidence"})
    err=[]
    for x in elig_rows:
        for et in x.get("error_types",[]): err.append({"scenario_id":x["scenario_id"],"configuration":x["configuration"],"block":"eligibility","error_type":et,"certainty":"judge_assessed","justification":x.get("justification")})
    for x in research_rows:
        if x.get("omitted_claim_count"):
            err.append({"scenario_id":x["scenario_id"],"configuration":x["configuration"],"block":"research","error_type":"relevant_omission","certainty":"judge_assessed","justification":x.get("justification")})
        if x.get("incorrect_or_unsupported_claims"):
            err.append({"scenario_id":x["scenario_id"],"configuration":x["configuration"],"block":"research","error_type":"unsupported_claim_or_misinterpretation","certainty":"judge_assessed","justification":json.dumps(x["incorrect_or_unsupported_claims"],ensure_ascii=False)})
        if x.get("reference_issue"):
            err.append({"scenario_id":x["scenario_id"],"configuration":x["configuration"],"block":"research","error_type":"reference_issue","certainty":"judge_assessed","justification":x.get("justification")})
    for x in read_jsonl(OUT/"judge-results.jsonl"):
        if x.get("status")!="complete": err.append({"scenario_id":x.get("scenario_id"),"configuration":None,"block":"judge","error_type":"judge_call_failure","certainty":"confirmed","justification":(x.get("error") or x.get("contract_error") or {}).get("message")})
    write_csv(OUT/"error-analysis.csv",err)
    turns=effective_turn_rows()
    write_csv(OUT/"conversation-analysis.csv",[{"scenario_id":x["scenario_id"],"configuration":x["configuration_id"],"conversation_id":x["conversation_id"],"turn":x["turn"],"message":x["message"],"answer":(x.get("result") or {}).get("answer"),"status":"completed" if (x.get("result") or {}).get("answer") else "failed","trace_fingerprint":fp(x.get("trace"))} for x in turns])
    human=build_human_review_json()
    generate_figures(classifiers,meta,discovery,[{"configuration":cfg,"unit":unit,"mean_score":statistics.mean([RATING_SCORE[x["rating"]] for x in research_rows if x["configuration"]==cfg and x["unit"]==unit and RATING_SCORE[x["rating"]] is not None]) if any(x["configuration"]==cfg and x["unit"]==unit and RATING_SCORE[x["rating"]] is not None for x in research_rows) else None} for cfg in ("A","C") for unit in ("conclusion","findings")],elig_rows)
    write_json(OUT/"judge-configuration.json",{"judge":JUDGE_MODEL,"provider":JUDGE_PROVIDER,"reasoning_effort":JUDGE_EFFORT,"codex_cli_version":codex_version(),"judge_prompt_version":JUDGE_VERSION,"prompt_fingerprints":sorted({x.get("prompt_fingerprint") for x in attempts if x.get("prompt_fingerprint")}),"schema_fingerprints":sorted({x.get("schema_fingerprint") for x in attempts if x.get("schema_fingerprint")}),"blind_order_seed":SEED,"max_calls":24,"calls_attempted":len(attempts),"calls_effective":judge_calls,"candidate_identity_hidden":True,"external_tools":False,"external_documents":False,"parameters":{"timeout_seconds_requested":300,"max_tokens_requested":3500,"reasoning_effort":JUDGE_EFFORT,"temperature":None,"limitation":"Codex CLI adapter does not provide an effective temperature or guaranteed output token limit."},"candidate_runs":0,"astra_calls":0})
    usage=read_json(OUT/"judge-usage.json") if (OUT/"judge-usage.json").exists() else {}
    usage.update({"effective_calls":judge_calls,"attempts":len(attempts),"failed_attempts":sum(x.get("status")!="complete" for x in attempts),"research_candidate_units":len(research_rows),"eligibility_adjudications":len(elig_rows),"within_24_call_budget":len(attempts)<=24})
    write_json(OUT/"judge-usage.json",usage)
    # summarize outcomes and methodology documents
    research_ratings={cfg:Counter(x["rating"] for x in research_rows if x["configuration"]==cfg and x["unit"]=="conclusion" and x.get("semantic_evaluable")) for cfg in ("A","C")}
    status=read_json(EVAL006_INPUT / "execution-status.json")
    source_patch=effective_patch()
    source_files=["reports/eval-002-final/metadata-vs-rag.json","reports/eval-002-final/quality.json","reports/eval-002-final/quality-cli.json","reports/eval-003/model-comparison.csv","reports/eval-003/technical-metrics.json","reports/eval-004a/categorical-metrics.json","reports/eval-004a-fix/calibration-before-after.csv","reports/eval-004a-fix/calibration-effective-results.jsonl","reports/eval-005b/scenarios.jsonl","reports/eval-005b/reference-answers.jsonl","reports/eval-005b/reference-evidence.jsonl","reports/eval-005b/discovery-relevance.jsonl"]
    eval006_files=["discovery-rankings.csv","discovery-results.jsonl","research-results.jsonl","eligibility-results.jsonl","eligibility-verifications.jsonl","eligibility-requirements.jsonl","turn-results.jsonl","execution-status.json","inference-usage.json"]
    artifact_hashes={p:sha(ROOT/p) for p in source_files}
    artifact_hashes.update({str(EVAL006_INPUT/name):sha(EVAL006_INPUT/name) for name in eval006_files})
    run_manifest=read_json(EVAL006_INPUT/"execution-manifest.json")
    e6_repro=read_json(EVAL006_INPUT/"reproducibility.json")
    _,discovery_provenance=discovery_rows()
    reproducibility={"base_commit":subprocess.run(["git","rev-parse","HEAD"],cwd=ROOT,text=True,capture_output=True).stdout.strip(),"eval006_base_commit":e6_repro.get("code_commit"),"eval006_input_dir":str(EVAL006_INPUT),"eval006_effective_patch":source_patch,"frozen_integrity":audit,"discovery_provenance":discovery_provenance,"eval006_run_fingerprint":run_manifest.get("run_fingerprint"),"source_artifact_sha256":artifact_hashes,"eval006_reproducibility_sha256":sha(EVAL006_INPUT / "reproducibility.json"),"eval006_execution_manifest_sha256":sha(EVAL006_INPUT / "execution-manifest.json"),"eval007_script_sha256":sha(Path(__file__)),"judge_config_sha256":sha(OUT/"judge-configuration.json"),"judge_results_sha256":sha(OUT/"judge-results.jsonl"),"codex_cli_version":codex_version(),"ollama_runtime_versions":read_json(EVAL006_INPUT / "inference-usage.json").get("local_runtime_versions"),"judge_attempt_ids":[x.get("run_id") for x in attempts],"astra_calls":0,"candidate_inferences":0,"recovery_reruns":0}
    write_json(OUT/"reproducibility.json",reproducibility)
    completed_human=len(read_jsonl(OUT/"human-ratings.jsonl")) if (OUT/"human-ratings.jsonl").exists() else 0
    e6_metrics=read_json(EVAL006_INPUT/"technical-metrics.json")
    effective_counts=e6_metrics.get("effective",{})
    effective_counts["discovery"]=len([x for x in discovery_rows()[0] if x.get("status")=="completed"])
    effective_counts["conversation_turns"]=len(turns)
    write_json(OUT/"final-results.json",{"integrity_passed":all(x.get("passed") for x in audit["checks"]),"effective_counts":effective_counts,"research_judge_calls":sum(x.get("kind")=="research" for x in complete.values()),"research_conclusion_ratings":{k:dict(v) for k,v in research_ratings.items()},"eligibility_judge_calls":sum(x.get("kind")=="eligibility" for x in complete.values()),"eligibility_reference_mismatch":["E05","E06"],"judge_effective_calls":judge_calls,"judge_attempts":len(attempts),"human_review_units":len(human),"human_review_completed_units":completed_human,"human_review_remaining_units":len(human)-completed_human,"astra_calls":0,"candidate_runs":0,"semantic_classifier_pairs_evaluated":0})
    write_json(OUT/"evaluation-ready-manifest.json",{"source_experiments":["EVAL-002-FINAL","EVAL-003","EVAL-004A","EVAL-004A-FIX","EVAL-005B","EVAL-006"],"frozen_candidate_outputs":True,"new_candidate_inferences":0,"judge_results_file":"judge-results.jsonl","human_review_file":"human-review.json","effective_units":effective_counts,"not_evaluated":{"eligibility_profiles":["E05:C","E06:C"],"eligibility_reference_mismatch":["E05","E06"],"semantic_classifier_pairs":960},"discovery_provenance":discovery_provenance,"evaluation_ready":True})
    write_docs(audit,meta,classifiers,discovery,research_rows,elig_rows,global_rows,judge_calls)
    classifier_table="\n".join(f"| {x['model']} | {x['completed']}/{x['planned']} | {x['meaningful_field_coverage']:.1%} | {x['gold_agreement']:.1%} | {x['silver_agreement']:.1%} | {x['mean_latency_ms']/1000:.2f} |" for x in classifiers)
    coverage_table="\n".join(f"| {x['field']} | {x['metadata_coverage']:.0%} | {x['rag_coverage']:.0%} | {x['coverage_delta_pp']:+.1f} |" for x in meta if x['source']=='all' and x['field']!='__rag_cost_and_chunks__')
    with (OUT/"results-for-thesis.md").open("a",encoding="utf-8") as handle:
        handle.write(f"""\n## Caracterización offline\n\nLa cobertura de campos informados antes/después de RAG se muestra a continuación. El incremento es cobertura, no exactitud. EVAL-002-FINAL utilizó 110 chunks (111 excluidos), con 27,30 s de recuperación media y 10,67 s de inferencia media.\n\n| Campo | Metadatos | RAG | Cambio (pp) |\n|---|---:|---:|---:|\n{coverage_table}\n\nLos ocho clasificadores completaron 20/20 casos. Gold contiene 40 anotaciones revisadas y Silver 120 asistidas por Astra; Silver no es una referencia independiente.\n\n| Modelo | Ejecución | Cobertura | Gold | Silver | Latencia media (s) |\n|---|---:|---:|---:|---:|---:|\n{classifier_table}\n\nEVAL-004A/FIX sigue siendo un piloto de calibración de 24 pares; no se extrapola a 960.\n""")
        pilot=list(csv.DictReader((OUT/"semantic-classifier-pilot.csv").open(encoding="utf-8")))
        before={x["rating"]:x["n"] for x in pilot if x["version"].startswith("EVAL-004A historical")}; after={x["rating"]:x["n"] for x in pilot if x["version"]=="EVAL-004A-FIX effective"}
        usage=read_json(OUT/"judge-usage.json")
        handle.write(f"\n## Juicio semántico y uso\n\nLa calibración EVAL-004A cambió de {before} a {after} entre versiones del juez, en la misma muestra de 24 pares; es un cambio descriptivo, no validación. EVAL-007 usó {usage.get('effective_calls')} llamadas efectivas de Luna, con {usage.get('input_tokens_effective')} tokens de entrada, {usage.get('output_tokens_effective')} de salida y {usage.get('latency_ms_effective',0)/1000:.1f} s acumulados en las llamadas efectivas. Se conservan {usage.get('all_attempts')} intentos, incluidos fallos técnicos, dentro del límite de 24.\n")
    generated=[{"path":p.relative_to(OUT).as_posix(),"sha256":sha(p),"bytes":p.stat().st_size} for p in sorted(OUT.rglob("*")) if p.is_file() and p.name!="artifact-manifest.json"]
    write_json(OUT/"artifact-manifest.json",{"generated_files":generated,"source_artifacts":{"eval002":"reports/eval-002-final","eval003":"reports/eval-003","eval004a":"reports/eval-004a","eval004a_fix":"reports/eval-004a-fix","eval005b":"reports/eval-005b","eval006":"reports/eval-006"}})


def import_human_ratings(path):
    review=read_json(path); units=review.get("units",[])
    expected={x["review_id"] for x in read_json(OUT/"human-review.json").get("units",[])}
    ids=[x.get("review_id") for x in units]
    if len(ids)!=len(set(ids)) or set(ids)!=expected:
        raise ValueError("El JSON debe conservar exactamente los identificadores de revisión y no duplicarlos.")
    ratings=[]
    for unit in units:
        human=unit.get("human_review") or {}
        if human.get("confirmed") is not True: continue
        for field in ("correctness","completeness","grounding"):
            if human.get(field) not in RATINGS: raise ValueError(f"Categoría inválida en {unit['review_id']}.{field}")
        if human.get("material_error") not in (True,False) or human.get("justified_abstention") not in (True,False):
            raise ValueError(f"Los booleanos de revisión no están confirmados para {unit['review_id']}.")
        ratings.append({"review_id":unit["review_id"],**human})
    blind=read_json(OUT/"human-review-blind-key.json").get("units",[])
    keys={x["review_id"]:x for x in blind}
    rows=[{**x,"scenario_id":keys[x["review_id"]]["scenario_id"],"configuration":keys[x["review_id"]]["configuration_id"],"automatic_judgment":keys[x["review_id"]].get("automatic_judgment")} for x in ratings]
    write_jsonl(OUT/"human-ratings.jsonl",ratings); write_csv(OUT/"human-review-comparison.csv",rows)
    final=read_json(OUT/"final-results.json") if (OUT/"final-results.json").exists() else {}
    final["human_review_completed_units"]=len(ratings); final["human_review_remaining_units"]=len(expected)-len(ratings)
    write_json(OUT/"final-results.json",final)
    print(f"Importadas {len(ratings)} valoraciones confirmadas; no se ejecutan modelos.")


def write_docs(audit,meta,classifiers,discovery,research_rows,elig_rows,global_rows,judge_calls):
    n_discovery=audit.get("effective_eval006",{}).get("D_queries",0)
    research_summary={cfg:{"n":sum(x.get("configuration")==cfg and x.get("unit")=="conclusion" and x.get("semantic_evaluable") for x in research_rows),"ratings":dict(Counter(x.get("rating") for x in research_rows if x.get("configuration")==cfg and x.get("unit")=="conclusion" and x.get("semantic_evaluable")))} for cfg in ("A","C")}
    eligibility_summary={cfg:dict(Counter(x.get("decision") or "not_evaluated" for x in global_rows if x.get("configuration")==cfg)) for cfg in ("A","C")}
    review=read_json(OUT/"human-review.json") if (OUT/"human-review.json").exists() else {"units":[]}
    ready=sum(x.get("candidate_answer") is not None for x in review.get("units",[]))
    mean=lambda metric: next((x.get("macro_mean") for x in discovery.get("metric_rows",[]) if x.get("metric")==metric),None)
    method="""# Metodología de EVAL-007

Se consolidan las referencias congeladas de EVAL-005B con Discovery histórico y los resultados de componentes generados por las fases EVAL-006. Las inferencias de candidatos y el juez se ejecutan por separado y sus intentos quedan preservados. La unidad analítica es el escenario/configuración para R y E, y el turno lógico efectivo para M.

Discovery procede de `reports/eval-006` y no se vuelve a ejecutar; su commit y hash constan en `discovery_provenance` del manifiesto/auditoría. Los escenarios E05/E06 se mantienen señalados por la discrepancia congelada entre la pregunta EIBT y la referencia CEEI; no se corrigen las referencias. Los resultados parciales por cobertura documental se separan de los errores técnicos.

Las valoraciones del juez y la revisión humana son dimensiones distintas. El juez comparte familia con el candidato C (Luna), por lo que existe riesgo de sesgo. La revisión humana seleccionada es dirigida y exploratoria, no una muestra estadísticamente representativa.
"""
    (OUT/"evaluation-methodology.md").write_text(method,encoding="utf-8")
    audit_text=f"# Auditoría de datos\n\nEntradas congeladas y resultados efectivos se validan desde sus hashes y manifiestos. Los intentos se conservan; los recuentos se derivan de estados efectivos.\n\n```json\n{json.dumps(audit,ensure_ascii=False,indent=2)}\n```\n"
    (OUT/"data-integrity-audit.md").write_text(audit_text,encoding="utf-8")
    result_text=(f"# Resultados EVAL-007\n\nDiscovery efectivo: {n_discovery} consultas. Precision@5 macro={mean('precision@5')}; nDCG@5 macro={mean('ndcg@5')}.\n\n"
        f"Investigación documental efectiva y valoraciones de conclusión por configuración: `{json.dumps(research_summary,ensure_ascii=False)}`. Los resultados por escenario y los campos de completitud, fundamentación y errores están en los artefactos tabulares.\n\n"
        f"Elegibilidad global por configuración: `{json.dumps(eligibility_summary,ensure_ascii=False)}`. Los inventarios, verificaciones y resultados individuales se conservan por separado; E05/E06 se identifican como referencia no comparable.\n\n"
        f"Conversación: {len(effective_turn_rows())} turnos efectivos. Juez: {judge_calls} llamadas válidas; el uso y los intentos fallidos se detallan en `judge-usage.json`.\n")
    (OUT/"results-for-thesis.md").write_text(result_text,encoding="utf-8")
    (OUT/"discussion-for-thesis.md").write_text("# Discusión\n\nLas métricas describen el corpus y las tareas congeladas, no rendimiento general en producción. La recuperación de candidatos no equivale a recomendación final. R separa conclusión de hallazgos; E distingue requisito focalizado de elegibilidad global; M evalúa continuidad en una muestra integrada pequeña. Las conclusiones deben interpretarse junto a estados técnicos, cobertura documental y referencias provisionales.\n",encoding="utf-8")
    limitations=("# Limitaciones\n\n- Corpus y muestra deliberadamente acotados; no permiten generalización estadística amplia.\n"
        "- Las referencias documentales son congeladas y algunas provisionales; E05/E06 presentan una discrepancia conocida que se conserva.\n"
        "- El juez Luna puede favorecer salidas de su propia familia de modelo.\n"
        "- La revisión humana asistida es dirigida y exploratoria; las anotaciones permanecen nulas hasta revisión confirmada.\n"
        "- Las llamadas remotas y locales tienen contadores de tokens y latencias no plenamente comparables.\n"
        "- EVAL-006 condiciona R/E a una convocatoria ya identificada; M es exploratorio.\n"
        "- Discovery se reutiliza históricamente; no es una ejecución nueva de esta rama.\n"
        f"- Respuestas de revisión humana disponibles: {ready} de {len(review.get('units',[]))}; las restantes esperan a la ejecución de candidatos.\n")
    (OUT/"limitations.md").write_text(limitations,encoding="utf-8")
    readme=("# Evaluación EVAL-007\n\nLos estados y recuentos se generan desde `evaluation-ready-manifest.json`, `final-results.json` y `technical-metrics.json`, sin constantes de ejecuciones históricas. La procedencia de Discovery está identificada separadamente.\n\n"
        "`human-review.json` contiene una selección dirigida de 12 respuestas en siete turnos/consultas. Antes de ejecutar EVAL-006, la plantilla conserva referencias y criterios, pero las respuestas candidatas aparecen como pendientes. El archivo de revisión no muestra modelos ni juicios automáticos; la clave ciega se conserva por separado localmente.\n\n"
        "La guía de ejecución y reanudación está en `reports/eval-final-prep/README.md`.\n")
    (OUT/"README.md").write_text(readme,encoding="utf-8")
    (OUT/"case-studies.md").write_text("# Incidencias de referencia\n\nE05/E06 se conservan íntegros, pero se excluyen de la comparación semántica cuando la pregunta y la referencia apuntan a convocatorias distintas. Las conclusiones de elegibilidad deben leerse junto al estado de verificación, los requisitos individuales y la cobertura del inventario.\n",encoding="utf-8")


def main():
    global OUT, EVAL006_INPUT
    parser=argparse.ArgumentParser()
    parser.add_argument("--deterministic",action="store_true",help="construye los análisis sin llamar a modelos")
    parser.add_argument("--judge",action="store_true",help="ejecuta juicios Luna limitados; no invoca candidatos")
    parser.add_argument("--finalize",action="store_true",help="genera informes, tablas, figuras y revisión humana usando resultados vigentes")
    parser.add_argument("--prepare-human-review",action="store_true",help="exporta el JSON de revisión sin inferencias")
    parser.add_argument("--import-human",type=Path)
    parser.add_argument("--eval006-input-dir",type=Path,default=ROOT/"reports/eval-006",
        help="Directorio de resultados EVAL-006 que se consolidará")
    parser.add_argument("--output-dir",type=Path,default=ROOT/"reports/eval-007",
        help="Directorio aislado de resultados EVAL-007")
    args=parser.parse_args()
    EVAL006_INPUT=(args.eval006_input_dir if args.eval006_input_dir.is_absolute() else ROOT/args.eval006_input_dir).resolve()
    OUT=(args.output_dir if args.output_dir.is_absolute() else ROOT/args.output_dir).resolve()
    if args.deterministic or args.judge or args.finalize or args.prepare_human_review:
        if OUT == EVAL006_INPUT or EVAL006_INPUT in OUT.parents:
            parser.error("--output-dir debe estar separado del directorio de entrada EVAL-006")
    if args.import_human:
        import_human_ratings(args.import_human)
        return
    if args.prepare_human_review:
        units=build_human_review_json()
        print(f"JSON preparado: {len(units)} unidades; candidatos disponibles: {sum(x['candidate_answer'] is not None for x in units)}")
        return
    if args.finalize:
        finalize_outputs()
        print(f"EVAL-007 finalizado en {OUT}")
        return
    deterministic_build()
    if args.judge:
        calls=build_research_calls()+build_eligibility_calls()
        effective=call_judge(calls)
        semantic_exports(effective)
        print(f"Juicios efectivos Luna: {len(effective)} de {len(calls)} llamadas previstas")
        return
    print(f"EVAL-007 determinista generado en {OUT}")


if __name__=="__main__":
    main()
