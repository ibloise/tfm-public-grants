from __future__ import annotations

import hashlib
import json
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def jsonl(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    metrics_path = OUT / "metrics.json"
    m = load(metrics_path)
    # This file's judge ratings are the validation snapshot, not calibration attempts.
    m.get("coverage", {}).pop("eval004a_calibration_context", None)
    metrics_path.write_text(json.dumps(m, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")

    full_attempts = jsonl(OUT / "full-judge-results.jsonl")
    initial = jsonl(OUT / "judge-results.jsonl")
    all_attempts = initial + full_attempts
    grouped = defaultdict(list)
    for a in full_attempts:
        grouped[(a["model_candidate"], a["grant_identifier"])].append(a)
    completed_groups = sum(any(a.get("status") == "complete" for a in v) for v in grouped.values())
    failed_groups = [k for k, v in grouped.items() if not any(a.get("status") == "complete" for a in v)]
    effective = jsonl(OUT / "full-effective-results.jsonl")
    all_pairs = jsonl(OUT / "all-pairs-evaluation.jsonl")
    complete_responses = [a for a in all_attempts if a.get("status") == "complete"]
    mismatches = [a["call_id"] for a in complete_responses if
        (a.get("effective_model") or {}).get("name") != "gpt-6-luna" or
        (a.get("effective_parameters") or {}).get("reasoning_effort") != "medium"]
    if mismatches:
        raise ValueError(f"Identidad o esfuerzo efectivo inesperado: {mismatches[:3]}")
    counts = Counter(x["evaluation_status"] for x in all_pairs)
    metrics = load(OUT / "definitive-metrics.json")
    metrics["pair_status_counts_over_1280"] = dict(counts)
    (OUT / "definitive-metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2, default=dict)+"\n", encoding="utf-8")

    repro = load(OUT / "reproducibility.json")
    repro["completed_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    repro["branch"] = subprocess.run(["git", "branch", "--show-current"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    repro["full_evaluation"] = {
        "source": "EVAL-003 frozen predictions and run contexts",
        "pairs_in_source": 1280, "fields_supported_by_prompt_v3": 6,
        "eligible_pairs": 960, "effective_ratings": len(effective),
        "coverage_eligible": len(effective)/960, "coverage_all_pairs": len(effective)/1280,
        "excluded_by_frozen_schema": {"participation_mode": 160, "funding_type": 160},
        "missing_ratings": 960-len(effective), "all_pair_status_counts": dict(counts),
        "planned_model_grant_groups": 160, "distinct_groups_attempted": len(grouped),
        "groups_with_valid_response": completed_groups, "groups_without_valid_response": len(failed_groups),
        "failed_groups": [{"model": k[0], "identifier": k[1]} for k in sorted(failed_groups)],
        "attempts": len(full_attempts), "completed_attempts": sum(a.get("status")=="complete" for a in full_attempts),
        "failed_attempts": sum(a.get("status")!="complete" for a in full_attempts),
        "one_retry_max_per_group": True, "retry_attempts": sum(a.get("retry_index")==1 for a in full_attempts),
        "automatic_retry_recovered_groups": sum(any(a.get("retry_index")==1 and a.get("status")=="complete" for a in v) for v in grouped.values()),
        "no_rating_imputed_for_missing": True,
    }
    repro["all_experiment_calls"] = {
        "calls": len(all_attempts), "complete_responses": len(complete_responses),
        "failed_responses": sum(a.get("status")!="complete" for a in all_attempts),
        "input_tokens": sum(a.get("input_tokens") or 0 for a in all_attempts),
        "output_tokens": sum(a.get("output_tokens") or 0 for a in all_attempts),
        "reasoning_tokens_reported": sum(a.get("reasoning_tokens") or 0 for a in all_attempts),
        "latency_ms_accumulated": sum(a.get("latency_ms") or 0 for a in all_attempts),
        "effective_model_mismatches": mismatches,
    }
    input_files = [ROOT / "reports/eval-003/predictions.jsonl", ROOT / "reports/eval-003/reference-gold-silver.json",
        ROOT / "reports/eval-003/technical-metrics.json", ROOT / "reports/eval-004a/validation-sample.json",
        ROOT / "reports/eval-004a/human-validation-annotations.json", ROOT / "reports/eval-004b/judge-effective-results.jsonl"]
    repro["input_hashes_sha256"] = {str(p.relative_to(ROOT)): sha(p) for p in input_files}
    output_files = ["README.md", "run_eval_004c.py", "run_full_evaluation.py", "build_final_report.py", "finalize_metadata.py",
        "judge-configuration.json", "model-preflight.json", "judge-results.jsonl", "judge-effective-results.jsonl",
        "full-judge-results.jsonl", "full-effective-results.jsonl", "all-pairs-evaluation.jsonl", "metrics.json",
        "judge-comparison-48.json", "judge-comparison-48.csv", "definitive-metrics.json", "definitive-results.csv", "model-ranking.csv"]
    repro["artifact_hashes_sha256"] = {name: sha(OUT/name) for name in output_files}
    repro["prompt_source_sha256"] = sha(ROOT / "src/public_grants/classification/semantic_evaluation.py")
    repro["execution_constraints"] = {"judge_model_only": "gpt-6-luna", "reasoning_effort_only": "medium",
        "astra_calls": 0, "prompt_v3_modified": False, "source_extractions_regenerated": False,
        "external_api_or_local_database_used": False}
    (OUT / "reproducibility.json").write_text(json.dumps(repro, ensure_ascii=False, indent=2, default=dict)+"\n", encoding="utf-8")
    print(json.dumps({"valid_ratings": len(effective), "status_counts": counts,
        "full_groups": len(grouped), "valid_groups": completed_groups, "failed_groups": failed_groups,
        "calls": len(all_attempts), "effective_mismatches": mismatches}, ensure_ascii=False, default=dict))


if __name__ == "__main__":
    main()
