from __future__ import annotations

import concurrent.futures
import argparse
import json
import sys
import threading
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

CALIBRATION = OUT / "luna-calibration-attempts.jsonl"
OUTPUT = OUT / "luna-full-attempts.jsonl"
LOCK = threading.Lock()
TIME_BUDGET_SECONDS = 12 * 60  # calibration already used ~138 s of the 15 minute total


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def jsonl(path):
    return [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines() if s.strip()] if path.exists() else []


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args()
    # Reuse EVAL-004A's frozen-data loader, which validates pair/context/reference integrity.
    import importlib.util
    spec = importlib.util.spec_from_file_location("eval004a_inputs", ROOT / "reports/eval-004a/run_eval_004a.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    _, all_rows, _ = module.load()
    rows = [r for r in all_rows if r["field"] in {"summary", "topics", "sectors", "activities", "target_entities", "geographic_scope"}]
    if len(rows) != 960:
        raise ValueError(f"Esperados 960 pares semánticos; recibidos {len(rows)}")
    cal_attempts = jsonl(CALIBRATION)
    calibrated = {j["pair_id"]: j for a in cal_attempts if a.get("status") == "complete" for j in a.get("judgments", [])}
    if len(calibrated) != 24:
        raise RuntimeError(f"Se esperaban 24 resultados Luna compatibles para reutilizar; recibidos {len(calibrated)}")
    groups = defaultdict(list)
    for row in rows:
        if row["pair_id"] not in calibrated:
            groups[(row["model"], row["identifier"])].append(row)
    if len(groups) > 160:
        raise RuntimeError(f"Preflight bloqueado: {len(groups)} llamadas supera 160")

    config = load_json(ROOT / "reports/eval-004a/judge-configuration.json")
    system = config["system_prompt"] + "\n\nAclaraciones: La referencia no es necesariamente correcta ni exhaustiva. Evalúa las predicciones frente al contexto documental. Penaliza omisiones relevantes para la recuperación de convocatorias. Admite agrupaciones y equivalencias semánticas que preserven la información. Admite enriquecimiento geográfico jerárquico sin confundirlo con ampliación de la elegibilidad. Diferencia información incorrecta de información indeterminable. No atribuyas información de otros topics a la convocatoria analizada."
    estimator = TokenEstimator()
    plans = []
    for (model, identifier), group in groups.items():
        fields = [r["field"] for r in group]
        user = {"grant_identifier": identifier, "grant_title": group[0]["title"], "field_definitions": {f: FIELD_DEFINITIONS[f] for f in fields},
                "documentary_context": group[0]["context"], "reference_values": {r["field"]: r["reference"] for r in group},
                "candidate_values": {r["field"]: r["candidate"] for r in group}, "requested_fields": fields}
        request = GenerationRequest(model="gpt-6-luna", messages=[{"role": "system", "content": system}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}],
                                    json_schema=JUDGE_SCHEMA, parameters={"reasoning_effort": "medium"}, timeout_seconds=45, max_tokens=2200)
        estimate = generation_preflight(request, safety_factor=1.5, safety_margin=0)["corrected_input_tokens_estimated"]
        plans.append({"model": model, "identifier": identifier, "rows": group, "fields": fields, "estimated_input_tokens": estimate})
    calibration_tokens = sum((a.get("reported_input_tokens") or a.get("estimated_input_tokens") or 0) for a in cal_attempts)
    full_tokens_estimate = sum(p["estimated_input_tokens"] for p in plans)
    if calibration_tokens + full_tokens_estimate > 3_000_000:
        (OUT / "luna-full-preflight.json").write_text(json.dumps({"status": "not_executed_budget_estimate_exceeded", "calibration_input_tokens_reported_or_estimated": calibration_tokens,
            "additional_calls": len(plans), "additional_input_tokens_estimated_conservative": full_tokens_estimate,
            "total_estimated_conservative": calibration_tokens + full_tokens_estimate, "limit": 3000000}, ensure_ascii=False, indent=2) + "\n")
        print("BUDGET_PRECHECK_EXCEEDED", calibration_tokens, full_tokens_estimate)
        return
    (OUT / "luna-full-preflight.json").write_text(json.dumps({"status": "eligible", "calibration_input_tokens_reported_or_estimated": calibration_tokens,
        "additional_calls": len(plans), "additional_input_tokens_estimated_conservative": full_tokens_estimate,
        "total_estimated_conservative": calibration_tokens + full_tokens_estimate, "estimator": estimator.version,
        "workers": 3, "timeout_per_call_seconds": 45, "time_budget_seconds": TIME_BUDGET_SECONDS}, ensure_ascii=False, indent=2) + "\n")
    if args.preflight_only:
        print(json.dumps({"status": "eligible", "additional_calls": len(plans), "additional_estimated_tokens": full_tokens_estimate,
                          "calibration_tokens": calibration_tokens, "total_estimated_tokens": calibration_tokens + full_tokens_estimate}, ensure_ascii=False))
        return

    started = time.monotonic()
    deadline = started + TIME_BUDGET_SECONDS
    def call(plan):
        if time.monotonic() >= deadline:
            return None
        group = plan["rows"]; fields = plan["fields"]
        user = {"grant_identifier": plan["identifier"], "grant_title": group[0]["title"], "field_definitions": {f: FIELD_DEFINITIONS[f] for f in fields},
                "documentary_context": group[0]["context"], "reference_values": {r["field"]: r["reference"] for r in group},
                "candidate_values": {r["field"]: r["candidate"] for r in group}, "requested_fields": fields}
        request = GenerationRequest(model="gpt-6-luna", messages=[{"role": "system", "content": system}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}],
                                    json_schema=JUDGE_SCHEMA, parameters={"reasoning_effort": "medium"}, timeout_seconds=45, max_tokens=2200)
        provider = CodexCLIProvider(model="gpt-6-luna", timeout_seconds=45, reasoning_effort="medium")
        result = provider.generate(request)
        attempt = {"call_id": str(uuid.uuid4()), "pair_ids": [r["pair_id"] for r in group], "model": plan["model"], "identifier": plan["identifier"],
                   "fields": fields, "provider": result.provider, "judge_model": result.requested_model, "reasoning_effort": "medium",
                   "estimated_input_tokens": plan["estimated_input_tokens"], "reported_input_tokens": result.input_tokens,
                   "reported_output_tokens": result.output_tokens, "reported_reasoning_tokens": result.reasoning_tokens,
                   "latency_ms": result.total_ms, "status": "error" if result.error else "complete", "error": result.error,
                   "effective_model": result.effective_model, "effective_parameters": result.effective_parameters}
        if not result.error:
            try:
                payload = json.loads(result.response)
                valid_ids = {c["chunk_id"] for c in group[0]["context"].get("documents", [])}
                judgments = validate_judgments(payload, fields, valid_ids)
                by_field = {j["field"]: j for j in judgments}
                attempt["judgments"] = [{"pair_id": next(r["pair_id"] for r in group if r["field"] == f), **by_field[f]} for f in fields]
            except Exception as exc:
                attempt["status"] = "contract_error"; attempt["contract_error"] = {"type": type(exc).__name__, "message": str(exc)}
        with LOCK, OUTPUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(attempt, ensure_ascii=False) + "\n")
        return attempt

    done = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        futures = {executor.submit(call, plan): plan for plan in plans}
        pending = set(futures)
        while pending and time.monotonic() < deadline:
            completed, pending = concurrent.futures.wait(pending, timeout=1, return_when=concurrent.futures.FIRST_COMPLETED)
            for future in completed:
                try:
                    value = future.result()
                    if value is not None: done.append(value)
                except Exception as exc:
                    plan = futures[future]
                    attempt = {"call_id": str(uuid.uuid4()), "pair_ids": [r["pair_id"] for r in plan["rows"]], "model": plan["model"], "identifier": plan["identifier"],
                               "estimated_input_tokens": plan["estimated_input_tokens"], "status": "error", "error": {"type": type(exc).__name__, "message": str(exc)}}
                    with LOCK, OUTPUT.open("a", encoding="utf-8") as f: f.write(json.dumps(attempt, ensure_ascii=False) + "\n")
                    done.append(attempt)
        for future in pending:
            future.cancel()
    attempts = jsonl(OUTPUT)
    judged = {j["pair_id"]: j for a in attempts if a.get("status") == "complete" for j in a.get("judgments", [])}
    judged.update(calibrated)
    metrics = {"status": "complete" if len(judged) == 960 else "partial", "expected_pairs": 960, "effective_pairs": len(judged),
               "additional_calls_planned": len(plans), "additional_calls_attempted": len(attempts),
               "additional_calls_complete": sum(a.get("status") == "complete" for a in attempts), "additional_calls_error": sum(a.get("status") != "complete" for a in attempts),
               "calibration_pairs_reused": len(calibrated), "pairs_pending": 960-len(judged), "elapsed_additional_seconds": time.monotonic()-started,
               "estimated_input_tokens_additional": sum(a.get("estimated_input_tokens",0) for a in attempts),
               "reported_input_tokens_additional": sum(a.get("reported_input_tokens") or 0 for a in attempts),
               "reported_output_tokens_additional": sum(a.get("reported_output_tokens") or 0 for a in attempts),
               "reported_reasoning_tokens_additional": sum(a.get("reported_reasoning_tokens") or 0 for a in attempts),
               "self_evaluation_pairs": [r["pair_id"] for r in rows if r["model"] == "gpt-6-luna"],
               "judge_results": [{"pair_id": pid, "rating": v["rating"]} for pid,v in judged.items()]}
    (OUT / "luna-full-metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: metrics[k] for k in ("status", "effective_pairs", "additional_calls_attempted", "additional_calls_complete", "pairs_pending", "elapsed_additional_seconds", "estimated_input_tokens_additional")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
