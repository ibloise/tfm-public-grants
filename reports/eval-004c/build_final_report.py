from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent
LABELS = ["correcto", "parcialmente_correcto", "incorrecto", "indeterminado"]
POS = {"correcto", "parcialmente_correcto"}
SCORES = {"correcto": 1.0, "parcialmente_correcto": 0.5, "incorrecto": 0.0}


def readj(path):
    return json.loads(path.read_text(encoding="utf-8"))


def readjl(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def agreement(humans, judges, ids):
    cm = {a: {b: 0 for b in LABELS} for a in LABELS}
    common = [p for p in ids if p in humans and p in judges and humans[p] in LABELS and judges[p] in LABELS]
    for p in common:
        cm[humans[p]][judges[p]] += 1
    n = len(common)
    if not n:
        return {"n": 0, "coverage": 0.0, "observed_agreement": None, "cohen_kappa": None, "confusion_matrix": cm}
    po = sum(cm[x][x] for x in LABELS) / n
    hr = {x: sum(cm[x].values()) for x in LABELS}
    jr = {x: sum(cm[y][x] for y in LABELS) for x in LABELS}
    pe = sum(hr[x] * jr[x] for x in LABELS) / (n*n)
    return {"n": n, "coverage": n/len(ids) if ids else None, "observed_agreement": po,
            "observed_agreement_percent": 100*po, "expected_agreement": pe,
            "cohen_kappa": (po-pe)/(1-pe) if pe != 1 else None, "confusion_matrix": cm}


def binary_agreement(humans, judges, ids):
    classes = ["aceptable", "no_aceptable"]
    to_binary = lambda x: "aceptable" if x in POS else "no_aceptable"
    cm = {a: {b: 0 for b in classes} for a in classes}
    common = [p for p in ids if p in humans and p in judges and humans[p] in LABELS and judges[p] in LABELS]
    for p in common:
        cm[to_binary(humans[p])][to_binary(judges[p])] += 1
    n = len(common)
    if not n:
        return {"n": 0, "coverage": 0.0, "observed_agreement": None, "cohen_kappa": None, "confusion_matrix": cm}
    po = sum(cm[x][x] for x in classes)/n
    hm = {x: sum(cm[x].values()) for x in classes}
    jm = {x: sum(cm[y][x] for y in classes) for x in classes}
    pe = sum(hm[x]*jm[x] for x in classes)/(n*n)
    return {"n": n, "coverage": n/len(ids), "observed_agreement": po,
        "observed_agreement_percent": 100*po, "expected_agreement": pe,
        "cohen_kappa": (po-pe)/(1-pe) if pe != 1 else None, "confusion_matrix": cm}


def main():
    predictions = readjl(ROOT / "reports/eval-003/predictions.jsonl")
    technical = readj(ROOT / "reports/eval-003/technical-metrics.json")
    rows = readjl(OUT / "full-effective-results.jsonl")
    if len(predictions) != 1280:
        raise ValueError(f"Se esperaban 1280 pares EVAL-003, recibidos {len(predictions)}")
    by_key = {(r["model"], r["identifier"], r["field"]): r for r in rows}
    rated = []
    all_pairs = []
    for p in predictions:
        key = (p["model_candidate"], p["grant_identifier"], p["field"])
        item = by_key.get(key)
        eligible = p["field"] in {"summary", "topics", "sectors", "activities", "target_entities", "geographic_scope"}
        all_pairs.append({"model": p["model_candidate"], "identifier": p["grant_identifier"], "source": p["source"],
            "field": p["field"], "reference_level": p["reference_level"], "candidate": p["generated_value"],
            "reference": p["reference_value"], "judge_rating": item.get("judge_rating") if item else None,
            "evaluation_status": "rated" if item else ("missing_rating" if eligible else "unsupported_by_prompt_v3"),
            "inference_status": p["inference_status"], "context_fingerprint": p.get("context_fingerprint"),
            "inference_id": p.get("inference_id"), "classification_id": p.get("classification_id"),
            "evidence_references": p.get("evidence_references", []), "call_id": item.get("call_id") if item else None,
            "judgment": item.get("judgment") if item else None})
        if not eligible:
            continue
        if item:
            rated.append({**item, "model": p["model_candidate"], "identifier": p["grant_identifier"],
                          "field": p["field"], "reference_level": p["reference_level"]})
    groups = defaultdict(list)
    for r in rated:
        groups[(r["model"], r["field"], r["reference_level"])].append(r)
    tables = []
    for (model, field, level), group in sorted(groups.items()):
        counts = Counter(x["judge_rating"] for x in group)
        scored = [SCORES[x["judge_rating"]] for x in group if x["judge_rating"] in SCORES]
        tables.append({"model": model, "field": field, "reference_level": level,
            "eligible_pairs": sum(1 for p in predictions if p["model_candidate"] == model and p["field"] == field and p["reference_level"] == level),
            "valid_ratings": len(group), "coverage": len(group)/sum(1 for p in predictions if p["model_candidate"] == model and p["field"] == field and p["reference_level"] == level),
            "correcto": counts["correcto"], "parcialmente_correcto": counts["parcialmente_correcto"],
            "incorrecto": counts["incorrecto"], "indeterminado": counts["indeterminado"],
            "acceptable_count": sum(counts[x] for x in POS), "acceptable_proportion": sum(counts[x] for x in POS)/len(group) if group else None,
            "mean_score": sum(scored)/len(scored) if scored else None, "score_denominator": len(scored),
            "mean_inference_seconds": None, "input_tokens": None, "output_tokens": None, "reasoning_tokens": None,
            "telemetry_note": "Latency/tokens are reported by grouped calls; see model-ranking.csv for run totals."})

    # Allocate grouped-call telemetry across the judgments returned by each call to provide field-level summaries.
    attempts = readjl(OUT / "judge-results.jsonl") + readjl(OUT / "full-judge-results.jsonl")
    call_by_id = {a["call_id"]: a for a in attempts}
    by_group = defaultdict(list)
    for r in rated:
        by_group[r["call_id"]].append(r)
    per_model = defaultdict(lambda: {"calls": 0, "complete_calls": 0, "input_tokens": 0, "output_tokens": 0,
                                     "reasoning_tokens": 0, "latency_ms": 0.0, "errors": 0})
    alloc = defaultdict(lambda: {"latency_ms": 0.0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "rows": 0})
    for a in attempts:
        model = a.get("model_candidate") or next((r.get("model") for r in rows if r.get("call_id") == a["call_id"]), "unknown")
        agg = per_model[model]; agg["calls"] += 1; agg["complete_calls"] += int(a.get("status") == "complete")
        agg["errors"] += int(a.get("status") != "complete")
        for key in ("input_tokens", "output_tokens", "reasoning_tokens", "latency_ms"):
            agg[key] += a.get(key) or 0
        call_rows = by_group.get(a["call_id"], [])
        if call_rows:
            n = len(call_rows)
            for r in call_rows:
                z = alloc[(r["model"], r["field"], r["reference_level"])]
                z["rows"] += 1
                for key in ("input_tokens", "output_tokens", "reasoning_tokens", "latency_ms"):
                    z[key] += (a.get(key) or 0)/n
    for t in tables:
        z = alloc[(t["model"], t["field"], t["reference_level"])]
        t["mean_inference_seconds"] = z["latency_ms"]/1000/z["rows"] if z["rows"] else None
        t["input_tokens"] = round(z["input_tokens"])
        t["output_tokens"] = round(z["output_tokens"])
        t["reasoning_tokens"] = round(z["reasoning_tokens"])

    ranks = []
    model_names = sorted({p["model_candidate"] for p in predictions})
    for model in model_names:
        mr = [x for x in rated if x["model"] == model]
        counts = Counter(x["judge_rating"] for x in mr)
        scores = [SCORES[x["judge_rating"]] for x in mr if x["judge_rating"] in SCORES]
        eligible_n = sum(p["model_candidate"] == model and p["field"] in {"summary", "topics", "sectors", "activities", "target_entities", "geographic_scope"} for p in predictions)
        tech = per_model[model]
        extraction = technical["by_model"][model]
        ranks.append({"model": model, "rank": None, "eligible_pairs_v3": eligible_n, "valid_ratings": len(mr),
            "coverage": len(mr)/eligible_n if eligible_n else 0,
            "acceptable_count": sum(counts[x] for x in POS), "acceptable_proportion": sum(counts[x] for x in POS)/len(mr) if mr else None,
            "mean_score": sum(scores)/len(scores) if scores else None, "category_counts": {x: counts[x] for x in LABELS},
            "extractor_inferences": extraction["complete"], "extractor_total_latency_ms": extraction["latency_ms"]["total"],
            "extractor_mean_latency_ms": extraction["latency_ms"]["mean"],
            "extractor_input_tokens": extraction["input_tokens"]["total"], "extractor_output_tokens": extraction["output_tokens"]["total"],
            "judge_calls_including_retries": tech["calls"], "judge_complete_calls": tech["complete_calls"], "judge_errors": tech["errors"],
            "judge_input_tokens": tech["input_tokens"], "judge_output_tokens": tech["output_tokens"],
            "judge_reasoning_tokens_reported": tech["reasoning_tokens"], "judge_latency_ms": tech["latency_ms"],
            "judge_mean_call_seconds": tech["latency_ms"]/tech["calls"]/1000 if tech["calls"] else None})
    ranks.sort(key=lambda x: (-(x["acceptable_proportion"] or 0), -(x["mean_score"] or 0), x["judge_mean_call_seconds"] or float("inf")))
    for i, x in enumerate(ranks, 1): x["rank"] = i

    (OUT / "definitive-metrics.json").write_text(json.dumps({"eligible_fields_prompt_v3": ["summary", "topics", "sectors", "activities", "target_entities", "geographic_scope"],
        "excluded_fields_schema_v3": {"participation_mode": 160, "funding_type": 160}, "expected_eligible_pairs": 960,
        "effective_ratings": len(rated), "overall_eligible_coverage": len(rated)/960,
        "full_pair_coverage_over_1280": len(rated)/1280, "grouped_call_telemetry_by_model": per_model,
        "judge_execution_totals": {"attempts": len(attempts), "completed": sum(a.get("status")=="complete" for a in attempts),
            "errors": sum(a.get("status")!="complete" for a in attempts),
            "input_tokens": sum(a.get("input_tokens") or 0 for a in attempts),
            "output_tokens": sum(a.get("output_tokens") or 0 for a in attempts),
            "reasoning_tokens_reported": sum(a.get("reasoning_tokens") or 0 for a in attempts),
            "latency_ms_accumulated": sum(a.get("latency_ms") or 0 for a in attempts)},
        "model_ranking": ranks, "tables": tables,
        "mean_score_definition": "correcto=1, parcialmente_correcto=0.5, incorrecto=0; indeterminado excluded from score and counted in category; missing ratings excluded, never mapped to indeterminado.",
        "telemetry_allocation": "Grouped call latency and tokens are divided evenly among valid judgments in that call for field tables; model totals are actual provider-reported attempt totals."}, ensure_ascii=False, indent=2, default=dict)+"\n", encoding="utf-8")
    (OUT / "all-pairs-evaluation.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False)+"\n" for x in all_pairs), encoding="utf-8")
    with (OUT / "definitive-results.csv").open("w", encoding="utf-8", newline="") as f:
        w=csv.DictWriter(f, fieldnames=list(tables[0])); w.writeheader(); w.writerows(tables)
    with (OUT / "model-ranking.csv").open("w", encoding="utf-8", newline="") as f:
        w=csv.DictWriter(f, fieldnames=list(ranks[0])); w.writeheader(); w.writerows(ranks)

    # Correct historical comparators: EVAL-004A ratings come from the human annotation snapshot.
    human_doc = readj(ROOT / "reports/eval-004a/human-validation-annotations.json")
    annotations = {r["pair_id"]: r["rating"] for r in human_doc["annotations"]}
    snapshot = {r["pair_id"]: r["rating"] for r in human_doc["agreement_snapshot"]["judge_ratings"] if r.get("rating") in LABELS}
    sample = readj(ROOT / "reports/eval-004a/validation-sample.json")
    ids = [r["pair_id"] for r in sample]
    b = {r["pair_id"]: r["judge_rating"] for r in readjl(ROOT / "reports/eval-004b/judge-effective-results.jsonl")}
    c_rows = readjl(OUT / "judge-effective-results.jsonl")
    c = {r["pair_id"]: r["judge_rating"] for r in c_rows}
    comparisons = {"EVAL-004A_vs_human": agreement(annotations, snapshot, ids),
                   "EVAL-004B_vs_human": agreement(annotations, b, ids),
                   "EVAL-004C_vs_human": agreement(annotations, c, ids),
                   "EVAL-004A_vs_EVAL-004B_common": agreement(snapshot, b, ids),
                   "EVAL-004A_vs_EVAL-004C_common": agreement(snapshot, c, ids),
                   "EVAL-004B_vs_EVAL-004C_common": agreement(b, c, ids)}
    version_maps = {"EVAL-004A": snapshot, "EVAL-004B": b, "EVAL-004C": c}
    human_summary = {}
    for name, ratings in version_maps.items():
        wrong_ids = [p for p in ids if annotations.get(p) == "incorrecto" and ratings.get(p) in POS]
        human_summary[name] = {"multicategory": agreement(annotations, ratings, ids),
            "dichotomous": binary_agreement(annotations, ratings, ids),
            "human_incorrect_rated_acceptable_count": len(wrong_ids),
            "human_incorrect_rated_acceptable_pair_ids": wrong_ids}
    cases = {}
    for n in (45, 46, 47):
        pid = ids[n-1]
        cases[str(n)] = {"pair_id": pid, "human_rating": annotations.get(pid),
            "EVAL-004A": snapshot.get(pid), "EVAL-004B": b.get(pid), "EVAL-004C": c.get(pid)}
    comparisons["human_comparisons_multicategory_and_binary"] = human_summary
    comparisons["cases_45_46_47"] = cases
    comparisons["common_pairs_binary"] = {
        "EVAL-004A_vs_EVAL-004B": binary_agreement(snapshot, b, ids),
        "EVAL-004A_vs_EVAL-004C": binary_agreement(snapshot, c, ids),
        "EVAL-004B_vs_EVAL-004C": binary_agreement(b, c, ids),
    }
    (OUT / "judge-comparison-48.json").write_text(json.dumps(comparisons, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    with (OUT / "judge-comparison-48.csv").open("w", encoding="utf-8", newline="") as f:
        fields = ["pair_id", "case", "human_rating", "eval004a_rating", "eval004b_rating", "eval004c_rating", "all_three_valid"]
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader()
        for i, pid in enumerate(ids, 1):
            w.writerow({"pair_id": pid, "case": i, "human_rating": annotations.get(pid),
                "eval004a_rating": snapshot.get(pid), "eval004b_rating": b.get(pid), "eval004c_rating": c.get(pid),
                "all_three_valid": all(pid in v for v in (snapshot, b, c))})
    print(json.dumps({"ratings":len(rated),"eligible":960,"coverage":len(rated)/960,"ranking":ranks,"comparisons":comparisons}, ensure_ascii=False, default=dict))


if __name__ == "__main__": main()
