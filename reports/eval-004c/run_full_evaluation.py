from __future__ import annotations

import json
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from public_grants.classification.semantic_evaluation import (
    CATEGORIES, JUDGE_SCHEMA, OPEN_FIELDS, SCHEMA_VERSION, SYSTEM_PROMPT,
    fingerprint, judge_messages, validate_judgments,
)
from public_grants.llm.providers import CodexCLIProvider, GenerationRequest

OUT = Path(__file__).resolve().parent
SOURCE = ROOT / "reports/eval-003"
JUDGE = "gpt-6-luna"
EFFORT = "medium"


def jsonl(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def save_append(path, item):
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")
        f.flush()


def main():
    predictions = jsonl(SOURCE / "predictions.jsonl")
    run_items = {}
    for run_path in (SOURCE / "runs").glob("*.json"):
        run = json.loads(run_path.read_text(encoding="utf-8"))
        for item in run.get("items", []):
            run_items[(item["model"], item["identifier"])] = item
    refs_doc = json.loads((SOURCE / "reference-gold-silver.json").read_text(encoding="utf-8"))
    refs = defaultdict(dict)
    for row in refs_doc["annotations"]:
        refs[row["identifier"]][row["field"]] = row["reference_value"]
    eligible = [r for r in predictions if r["field"] in OPEN_FIELDS]
    if len(predictions) != 1280 or len(eligible) != 960:
        raise ValueError(f"EVAL-003 esperaba 1280 pares y 960 campos compatibles con v3; recibidos {len(predictions)}/{len(eligible)}")

    # Reuse every valid EVAL-004C rating by the stable logical identity.
    cached = {}
    for row in jsonl(OUT / "judge-effective-results.jsonl"):
        cached[(row["model"], row["identifier"], row["field"])] = row
    all_groups = defaultdict(list)
    for row in eligible:
        all_groups[(row["model_candidate"], row["grant_identifier"])].append(row)

    attempts_path = OUT / "full-judge-results.jsonl"
    attempts = jsonl(attempts_path)
    successful = {}
    for a in attempts:
        if a.get("status") == "complete":
            for j in a["judgments"]:
                successful[(a["model_candidate"], a["grant_identifier"], j["field"])] = (a, j)

    try:
        version = __import__("subprocess").run(["codex", "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        version = None
    provider = CodexCLIProvider(model=JUDGE, reasoning_effort=EFFORT, timeout_seconds=300)
    for (model, identifier), group in sorted(all_groups.items()):
        ordered = sorted(group, key=lambda x: OPEN_FIELDS.index(x["field"]))
        # Sample results are already valid outputs of the same frozen prompt and schema.
        missing = [r for r in ordered if (model, identifier, r["field"]) not in cached
                   and (model, identifier, r["field"]) not in successful]
        if not missing:
            continue
        first = ordered[0]
        run_item = run_items[(model, identifier)]
        context = run_item["context"]
        fields = [r["field"] for r in missing]
        messages = judge_messages(identifier=identifier, title=run_item["title"], context=context,
                                  reference=refs[identifier],
                                  candidate={r["field"]: r["generated_value"] for r in missing}, fields=fields)
        prompt_fp = fingerprint({"messages": messages, "schema": JUDGE_SCHEMA, "schema_version": SCHEMA_VERSION})
        valid_chunks = {d["chunk_id"] for d in context.get("documents", []) if d.get("chunk_id")}
        # At most one technical retry; a valid judgment is never retried.
        for retry_index in range(2):
            started = time.perf_counter()
            result = provider.generate(GenerationRequest(model=JUDGE, messages=messages, json_schema=JUDGE_SCHEMA,
                timeout_seconds=300, max_tokens=2200, prompt_id=prompt_fp))
            attempt = {"call_id": str(uuid.uuid4()), "execution_id": "eval-004c-full", "model_candidate": model,
                       "grant_identifier": identifier, "fields": fields, "provider": "codex_cli", "judge_model": JUDGE,
                       "reasoning_effort": EFFORT, "codex_cli_version": version, "schema_version": SCHEMA_VERSION,
                       "prompt_fingerprint": prompt_fp, "latency_ms": result.total_ms or (time.perf_counter()-started)*1000,
                       "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
                       "reasoning_tokens": result.reasoning_tokens, "effective_model": result.effective_model,
                       "effective_parameters": result.effective_parameters, "retry_index": retry_index,
                       "status": "error", "error": result.error}
            if not result.error:
                try:
                    payload = json.loads(result.response)
                    judgments = validate_judgments(payload, fields, valid_chunks)
                    attempt.update(status="complete", error=None, judgments=judgments)
                except Exception as exc:
                    attempt["contract_error"] = {"type": type(exc).__name__, "message": str(exc)}
            elif isinstance(result.error, dict):
                attempt["error_category"] = result.error.get("type")
            save_append(attempts_path, attempt)
            attempts.append(attempt)
            if attempt["status"] == "complete":
                for j in attempt["judgments"]:
                    successful[(model, identifier, j["field"])] = (attempt, j)
                break

    # Canonical row-level results: cache first, then newly judged rows.
    output = dict(cached)
    for (model, identifier, field), (attempt, judgment) in successful.items():
        source_row = next(x for x in all_groups[(model, identifier)] if x["field"] == field)
        output[(model, identifier, field)] = {"model": model, "identifier": identifier, "field": field,
            "source": source_row["source"], "reference_level": source_row["reference_level"],
            "candidate": source_row["generated_value"], "reference": source_row["reference_value"],
            "judge_rating": judgment["rating"], "judgment": judgment, "call_id": attempt["call_id"],
            "prompt_fingerprint": attempt["prompt_fingerprint"], "origin": "full_evaluation"}
    all_rows = []
    for row in eligible:
        key = (row["model_candidate"], row["grant_identifier"], row["field"])
        item = output.get(key)
        if item:
            all_rows.append(item)
    (OUT / "full-effective-results.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False)+"\n" for x in all_rows), encoding="utf-8")
    print(json.dumps({"eligible_pairs": len(eligible), "effective_pairs": len(all_rows), "attempts": len(attempts),
                      "complete_calls": sum(a.get("status")=="complete" for a in attempts), "failures": sum(a.get("status")!="complete" for a in attempts)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
