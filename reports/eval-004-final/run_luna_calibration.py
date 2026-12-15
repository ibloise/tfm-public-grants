from __future__ import annotations

import json
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "reports/eval-004-final"
sys.path.insert(0, str(ROOT / "src"))
from public_grants.classification.semantic_evaluation import JUDGE_SCHEMA, FIELD_DEFINITIONS, validate_judgments
from public_grants.documents.tokens import TokenEstimator
from public_grants.llm.providers import CodexCLIProvider, GenerationRequest, generation_preflight


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    sample = load_json(ROOT / "reports/eval-004a/calibration-sample.json")
    config = load_json(ROOT / "reports/eval-004a/judge-configuration.json")
    human = load_json(OUT / "human-annotations.json")
    human_by_id = {r["pair_id"]: r["human_rating"] for r in human}
    clarifications = (
        "Aclaraciones: La referencia no es necesariamente correcta ni exhaustiva. "
        "Evalúa las predicciones frente al contexto documental. Penaliza omisiones relevantes para la recuperación de convocatorias. "
        "Admite agrupaciones y equivalencias semánticas que preserven la información. "
        "Admite enriquecimiento geográfico jerárquico sin confundirlo con ampliación de la elegibilidad. "
        "Diferencia información incorrecta de información indeterminable. "
        "No atribuyas información de otros topics a la convocatoria analizada."
    )
    system = config["system_prompt"] + "\n\n" + clarifications
    groups = defaultdict(list)
    for row in sample:
        groups[(row["model"], row["identifier"])].append(row)
    if len(groups) > 18:
        raise RuntimeError(f"Preflight bloqueado: {len(groups)} grupos supera 18 llamadas.")
    estimator = TokenEstimator()
    preflight_rows = []
    for (model, identifier), group in groups.items():
        fields = [r["field"] for r in group]
        user = {
            "grant_identifier": identifier,
            "grant_title": group[0]["title"],
            "field_definitions": {f: FIELD_DEFINITIONS[f] for f in fields},
            "documentary_context": group[0]["context"],
            "reference_values": {r["field"]: r["reference"] for r in group},
            "candidate_values": {r["field"]: r["candidate"] for r in group},
            "requested_fields": fields,
        }
        messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]
        request = GenerationRequest(model="gpt-6-luna", messages=messages, json_schema=JUDGE_SCHEMA,
                                    parameters={"reasoning_effort": "medium"}, timeout_seconds=45, max_tokens=2200)
        estimate = generation_preflight(request, safety_factor=1.5, safety_margin=0)
        preflight_rows.append({"model": model, "identifier": identifier, "pair_ids": [r["pair_id"] for r in group],
                               "fields": fields, "estimated_input_tokens_conservative": estimate["corrected_input_tokens_estimated"]})
    estimate_total = sum(r["estimated_input_tokens_conservative"] for r in preflight_rows)
    if estimate_total > 3_000_000:
        raise RuntimeError(f"Preflight bloqueado: estimación {estimate_total} supera 3M tokens.")
    (OUT / "luna-preflight.json").write_text(json.dumps({"calls_planned": len(groups), "estimated_input_tokens_conservative": estimate_total,
        "estimator": estimator.version, "timeout_per_call_seconds": 45, "reasoning_effort": "medium", "groups": preflight_rows}, ensure_ascii=False, indent=2) + "\n")

    provider = CodexCLIProvider(model="gpt-6-luna", timeout_seconds=45, reasoning_effort="medium")
    attempts = []
    started_all = time.monotonic()
    for item in preflight_rows:
        if time.monotonic() - started_all >= 900:
            break
        group = [next(r for r in sample if r["pair_id"] == pid) for pid in item["pair_ids"]]
        fields = item["fields"]
        user = {"grant_identifier": item["identifier"], "grant_title": group[0]["title"],
                "field_definitions": {f: FIELD_DEFINITIONS[f] for f in fields},
                "documentary_context": group[0]["context"],
                "reference_values": {r["field"]: r["reference"] for r in group},
                "candidate_values": {r["field"]: r["candidate"] for r in group}, "requested_fields": fields}
        request = GenerationRequest(model="gpt-6-luna", messages=[{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)}], json_schema=JUDGE_SCHEMA,
            parameters={"reasoning_effort": "medium"}, timeout_seconds=45, max_tokens=2200)
        started = time.monotonic()
        result = provider.generate(request)
        attempt = {"call_id": str(uuid.uuid4()), "pair_ids": item["pair_ids"], "models": [r["model"] for r in group],
                   "identifier": item["identifier"], "fields": fields, "provider": result.provider,
                   "judge_model": result.requested_model, "reasoning_effort": "medium", "estimated_input_tokens": item["estimated_input_tokens_conservative"],
                   "reported_input_tokens": result.input_tokens, "reported_output_tokens": result.output_tokens,
                   "reported_reasoning_tokens": result.reasoning_tokens, "latency_ms": result.total_ms,
                   "status": "error" if result.error else "complete", "error": result.error,
                   "effective_model": result.effective_model, "effective_parameters": result.effective_parameters}
        if not result.error:
            try:
                payload = json.loads(result.response)
                valid_ids = {c["chunk_id"] for c in group[0]["context"].get("documents", [])}
                judgments = validate_judgments(payload, fields, valid_ids)
                by_field = {j["field"]: j for j in judgments}
                attempt["judgments"] = [{"pair_id": next(r["pair_id"] for r in group if r["field"] == f), **by_field[f]} for f in fields]
            except Exception as exc:
                attempt["status"] = "contract_error"
                attempt["contract_error"] = {"type": type(exc).__name__, "message": str(exc)}
        attempts.append(attempt)
        with (OUT / "luna-calibration-attempts.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(attempt, ensure_ascii=False) + "\n")
    elapsed = time.monotonic() - started_all
    effective = {}
    for attempt in attempts:
        if attempt["status"] == "complete":
            for judgment in attempt["judgments"]:
                effective[judgment["pair_id"]] = judgment["rating"]
    conf = {h: {p: 0 for p in ("correcto", "parcialmente_correcto", "incorrecto", "indeterminado")} for h in conf_categories()}
    for pid, rating in effective.items():
        conf[human_by_id[pid]][rating] += 1
    n = len(effective)
    observed = sum(conf[c][c] for c in conf) / n if n else 0
    hm = {c: sum(conf[c].values()) for c in conf}
    jm = {c: sum(conf[h][c] for h in conf) for c in conf}
    expected = sum(hm[c] * jm[c] for c in conf) / (n*n) if n else 0
    metrics = {"calls_attempted": len(attempts), "calls_effective": sum(a["status"] == "complete" for a in attempts),
               "pairs_effective": n, "pairs_pending": 24-n, "elapsed_seconds": elapsed,
               "estimated_input_tokens": sum(a["estimated_input_tokens"] for a in attempts),
               "reported_input_tokens": sum(a["reported_input_tokens"] or 0 for a in attempts),
               "reported_output_tokens": sum(a["reported_output_tokens"] or 0 for a in attempts),
               "reported_reasoning_tokens": sum(a["reported_reasoning_tokens"] or 0 for a in attempts),
               "exact_matches": sum(conf[c][c] for c in conf), "observed_agreement": observed,
               "cohen_kappa": (observed-expected)/(1-expected) if n and expected != 1 else None,
               "confusion_matrix_human_rows_judge_columns": conf,
               "continuation_criterion_met": n == 24 and observed >= .70 and ((observed-expected)/(1-expected)) >= .50 if n and expected != 1 else False,
               "self_evaluation_pair_ids": sorted(r["pair_id"] for r in sample if r["model"] == "gpt-6-luna"),
               "judge_results": [{"pair_id": pid, "human_rating": human_by_id[pid], "luna_rating": rating,
                                  "self_evaluation": next(r["model"] for r in sample if r["pair_id"] == pid) == "gpt-6-luna"}
                                 for pid, rating in effective.items()]}
    (OUT / "luna-calibration-metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: metrics[k] for k in ("calls_attempted", "calls_effective", "pairs_effective", "elapsed_seconds", "estimated_input_tokens", "reported_input_tokens", "exact_matches", "observed_agreement", "cohen_kappa", "continuation_criterion_met")}, ensure_ascii=False))


def conf_categories():
    return ("correcto", "parcialmente_correcto", "incorrecto", "indeterminado")


if __name__ == "__main__":
    main()
