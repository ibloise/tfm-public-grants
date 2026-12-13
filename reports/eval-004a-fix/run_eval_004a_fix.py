from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from public_grants.classification.semantic_evaluation import (
    CATEGORIES, JUDGE_SCHEMA, OPEN_FIELDS, SCHEMA_VERSION, SYSTEM_PROMPT,
    FIELD_DEFINITIONS, fingerprint, judge_messages, validate_judgments,
)

HIST = ROOT / "reports/eval-004a"
OUT = ROOT / "reports/eval-004a-fix"
OUT.mkdir(parents=True, exist_ok=True)
SAMPLE_FILES = ("calibration-sample.json", "validation-sample.json", "sample-id-manifest.json")
XLSX_FILES = ("calibration-human-review.xlsx", "validation-human-review.xlsx")
OLD_RESULTS = HIST / "calibration-judge-results.jsonl"
NEW_RESULTS = OUT / "calibration-judge-results.jsonl"
JUDGE = "gpt-6-astra"
PROVIDER_NAME = "codex_cli"
EFFORT = "high"
PARAMETERS = {
    "timeout_seconds_requested": 300,
    "max_tokens_requested": 2200,
    "max_tokens_effective": None,
    "temperature_requested": None,
    "reasoning_effort": EFFORT,
    "limitations": [
        "CodexCLIProvider no transmite GenerationRequest.max_tokens como límite CLI verificable.",
        "CodexCLIProvider no fija temperatura; el valor efectivo no se expone por el adaptador.",
    ],
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def load_legacy_source():
    script = HIST / "run_eval_004a.py"
    spec = importlib.util.spec_from_file_location("eval004a_historical_runner", script)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module.load()


def load_frozen_inputs():
    refs, source_rows, source_hashes = load_legacy_source()
    by_id = {row["pair_id"]: row for row in source_rows if row["field"] in OPEN_FIELDS}
    if len(by_id) != 960:
        raise ValueError(f"EVAL-003 debería aportar 960 pares semánticos; recibidos {len(by_id)}.")
    hashes = {name: sha256(HIST / name) for name in (*SAMPLE_FILES, *XLSX_FILES)}
    frozen = {}
    for name in ("calibration-sample.json", "validation-sample.json"):
        frozen[name] = json.loads((HIST / name).read_text(encoding="utf-8"))
    manifest = json.loads((HIST / "sample-id-manifest.json").read_text(encoding="utf-8"))
    cal, val = frozen["calibration-sample.json"], frozen["validation-sample.json"]
    if len(cal) != 24 or len(val) != 48:
        raise ValueError("Las muestras congeladas deben contener 24 y 48 pares respectivamente.")
    for label, rows in (("calibration", cal), ("validation", val)):
        ids = [row.get("pair_id") for row in rows]
        if any(not isinstance(value, str) or not value for value in ids) or len(ids) != len(set(ids)):
            raise ValueError(f"IDs ausentes o duplicados en la muestra congelada {label}.")
        for sample in rows:
            source = by_id.get(sample["pair_id"])
            if source is None:
                raise ValueError(f"Par congelado inexistente en EVAL-003: {sample['pair_id']}.")
            for key in ("model", "identifier", "source", "title", "field", "reference", "level", "candidate", "context_fingerprint", "context", "chunks"):
                if sample.get(key) != source.get(key):
                    raise ValueError(f"La muestra {label} difiere de EVAL-003 en {sample['pair_id']} ({key}).")
            if fingerprint(sample["context"]) != fingerprint(source["context"]):
                raise ValueError(f"El objeto de contexto congelado cambió: {sample['pair_id']}.")
        if not set(ids) <= set(manifest):
            raise ValueError(f"El manifiesto de IDs no cubre la muestra {label}.")
        for sample in rows:
            expected_manifest = {key: sample[key] for key in ("model", "identifier", "field", "source", "level")}
            if manifest[sample["pair_id"]] != expected_manifest:
                raise ValueError(f"Manifiesto inconsistente para {sample['pair_id']}.")
    cal_ids = {row["pair_id"] for row in cal}
    val_ids = {row["pair_id"] for row in val}
    if cal_ids & val_ids:
        raise ValueError("Las muestras congeladas comparten pares.")
    cal_grants = {row["identifier"] for row in cal}
    val_grants = {row["identifier"] for row in val}
    if cal_grants & val_grants:
        raise ValueError("Las convocatorias de calibración y validación se solapan.")
    for filename, rows in ((XLSX_FILES[0], cal), (XLSX_FILES[1], val)):
        verify_review_workbook(HIST / filename, rows)
    return refs, cal, val, manifest, hashes, source_hashes


def verify_review_workbook(path: Path, sample_rows: list[dict]) -> None:
    from openpyxl import load_workbook

    if not path.is_file():
        raise FileNotFoundError(f"No existe la revisión humana congelada: {path}.")
    sheet = load_workbook(path, read_only=True, data_only=False).active
    headers = [cell.value for cell in sheet[1]]
    if not headers or headers[0] != "Identificador estable del par":
        raise ValueError(f"La hoja de revisión no tiene la columna ID esperada: {path}.")
    workbook_ids = [row[0] for row in sheet.iter_rows(min_row=2, values_only=True) if row and row[0] is not None]
    expected_ids = [row["pair_id"] for row in sample_rows]
    if workbook_ids != expected_ids:
        raise ValueError(f"Los IDs del XLSX no coinciden en orden y cardinalidad con la muestra: {path}.")


def effective_configuration(codex_version: str | None) -> dict:
    return {
        "provider": PROVIDER_NAME,
        "judge_model": JUDGE,
        "reasoning_effort": EFFORT,
        "schema_version": SCHEMA_VERSION,
        "schema": JUDGE_SCHEMA,
        "system_prompt": SYSTEM_PROMPT,
        "field_definitions": FIELD_DEFINITIONS,
        "parameters": PARAMETERS,
        "codex_cli_version": codex_version,
        "tools_disabled": ["shell_tool", "apps", "web_search"],
    }


def call_payload(group: list[dict], references: dict) -> tuple[list[dict], list[str], list[dict], str, str]:
    ordered = sorted(group, key=lambda row: OPEN_FIELDS.index(row["field"]))
    fields = [row["field"] for row in ordered]
    first = ordered[0]
    candidate = {row["field"]: row["candidate"] for row in ordered}
    messages = judge_messages(
        identifier=first["identifier"], title=first["title"], context=first["context"],
        reference=references[first["identifier"]], candidate=candidate, fields=fields,
    )
    pairs = [
        {"pair_id": row["pair_id"], "field": row["field"], "candidate": row["candidate"],
         "reference": row["reference"], "context_fingerprint": row["context_fingerprint"]}
        for row in ordered
    ]
    input_fp = fingerprint({"pairs": pairs, "context": first["context"]})
    prompt_fp = fingerprint({"messages": messages, "schema": JUDGE_SCHEMA, "schema_version": SCHEMA_VERSION})
    return messages, fields, pairs, input_fp, prompt_fp


def attempt_compatible(attempt: dict, expected: dict) -> bool:
    if attempt.get("status") != "complete" or attempt.get("error") is not None or attempt.get("contract_error") is not None:
        return False
    keys = (
        "call_key", "pair_ids", "requested_fields", "input_fingerprint", "context_fingerprint",
        "context_object_fingerprint", "prompt_fingerprint", "configuration_fingerprint",
        "schema_version", "provider", "judge_model", "reasoning_effort", "generation_parameters",
    )
    return all(attempt.get(key) == expected.get(key) for key in keys)


def resolve_current_results(attempts: list[dict], expected_calls: dict[str, dict], sample_by_id: dict[str, dict]) -> list[dict]:
    """Resolve one compatible complete judgment per pair; a later failure cannot erase success."""
    latest_complete: dict[str, tuple[int, dict, dict]] = {}
    for index, attempt in enumerate(attempts):
        call_key = attempt.get("call_key")
        expected = expected_calls.get(call_key)
        if expected is None or not attempt_compatible(attempt, expected):
            continue
        pair_ids = attempt.get("pair_ids")
        if not isinstance(pair_ids, list) or len(pair_ids) != len(set(pair_ids)) or pair_ids != expected["pair_ids"]:
            continue
        judgments = attempt.get("judgments")
        if not isinstance(judgments, list) or len(judgments) != len(pair_ids):
            continue
        by_field = {}
        expected_pair_by_field = {row["field"]: row["pair_id"] for row in expected["group"]}
        for judgment in judgments:
            if not isinstance(judgment, dict):
                by_field = {}; break
            field = judgment.get("field")
            if field in by_field or judgment.get("pair_id") != expected_pair_by_field.get(field):
                by_field = {}; break
            by_field[field] = {key: value for key, value in judgment.items() if key not in {"pair_id", "score"}}
        try:
            validated = validate_judgments({"judgments": list(by_field.values())}, expected["requested_fields"], expected["valid_chunk_ids"])
        except (TypeError, ValueError):
            continue
        if set(by_field) != set(expected["requested_fields"]):
            continue
        for pair_id, judgment in zip(pair_ids, validated, strict=True):
            sample = sample_by_id.get(pair_id)
            if sample is None or sample["field"] != judgment["field"]:
                continue
            latest_complete[pair_id] = (index, attempt, judgment)
    effective = []
    for pair_id, sample in sample_by_id.items():
        picked = latest_complete.get(pair_id)
        if picked is None:
            continue
        _index, attempt, judgment = picked
        effective.append({
            "pair_id": pair_id, "call_id": attempt["evaluation_run_id"],
            "model": sample["model"], "identifier": sample["identifier"], "field": sample["field"],
            "source": sample["source"], "reference_level": sample["level"],
            "reference": sample["reference"], "candidate": sample["candidate"],
            "context_fingerprint": sample["context_fingerprint"],
            "input_fingerprint": attempt["input_fingerprint"],
            "prompt_fingerprint": attempt["prompt_fingerprint"],
            "schema_version": attempt["schema_version"],
            "judge_model": attempt["judge_model"], "provider": attempt["provider"],
            "reasoning_effort": attempt["reasoning_effort"],
            "judgment": judgment,
        })
    ids = [row["pair_id"] for row in effective]
    if len(ids) != len(set(ids)):
        raise ValueError("Hay más de un resultado vigente para un par.")
    return effective


def historical_effective(old_attempts: list[dict], sample_rows: list[dict]) -> dict[str, dict]:
    """Resolve the last complete v1 judgment per pair; failed later attempts are ignored."""
    sample_by_id = {row["pair_id"]: row for row in sample_rows}
    latest: dict[str, dict] = {}
    for attempt in old_attempts:
        if (attempt.get("status") != "complete" or attempt.get("schema_version") != "semantic-judge-v1"
                or attempt.get("provider") != "codex_cli" or attempt.get("judge_model") != JUDGE
                or attempt.get("reasoning_effort") != EFFORT):
            continue
        pair_ids = attempt.get("pair_ids", [])
        if not pair_ids or any(not isinstance(value, str) for value in pair_ids) or len(pair_ids) != len(set(pair_ids)):
            continue
        fields = attempt.get("requested_fields", [])
        if not isinstance(fields, list) or len(fields) != len(pair_ids) or any(not isinstance(field, str) for field in fields) or any(pid not in sample_by_id for pid in pair_ids):
            continue
        judgments = attempt.get("judgments", [])
        if len(judgments) != len(pair_ids):
            continue
        by_field = {row.get("field"): row for row in judgments if isinstance(row, dict) and isinstance(row.get("field"), str)}
        if len(by_field) != len(judgments) or set(by_field) != set(fields):
            continue
        for pair_id, field in zip(pair_ids, fields, strict=True):
            sample = sample_by_id[pair_id]
            if attempt.get("grant_identifier") != sample["identifier"] or attempt.get("context_fingerprint") != sample["context_fingerprint"]:
                continue
            judgment = dict(by_field[field])
            judgment.pop("score", None)
            try:
                validated = validate_judgments({"judgments": [judgment]}, [field], set(sample["chunks"]))[0]
            except (TypeError, ValueError):
                continue
            latest[pair_id] = {"attempt": attempt, "judgment": validated}
    return latest


def summarize(effective: list[dict], attempts: list[dict], effective_calls: list[dict]) -> dict:
    ratings = Counter(row["judgment"]["rating"] for row in effective)
    relations = Counter(row["judgment"]["reference_relation"] for row in effective)
    errors = Counter(error for row in effective for error in row["judgment"]["error_types"])
    scores = [row["judgment"]["score"] for row in effective if row["judgment"]["score"] is not None]
    call_ids = [row["evaluation_run_id"] for row in effective_calls]
    if len(call_ids) != len(set(call_ids)):
        raise ValueError("Una llamada agrupada se contabilizaría más de una vez.")
    attempted_call_ids = [row.get("evaluation_run_id") for row in attempts if row.get("evaluation_run_id")]
    if len(attempted_call_ids) != len(set(attempted_call_ids)):
        raise ValueError("El historial contiene IDs de llamada duplicados.")
    return {
        "effective_pairs": len(effective),
        "rating_counts": {rating: ratings.get(rating, 0) for rating in CATEGORIES},
        "ordinal_score_mean_excluding_indeterminate": sum(scores) / len(scores) if scores else None,
        "ordinal_score_non_null_n": len(scores),
        "reference_relation_counts": dict(sorted(relations.items())),
        "error_type_counts": dict(sorted(errors.items())),
        "reference_issue_count": sum(row["judgment"]["reference_issue"] for row in effective),
        "effective_unique_calls": len(effective_calls),
        "effective_call_latency_ms": sum(row.get("latency_ms", 0) or 0 for row in effective_calls),
        "effective_input_tokens": sum(row.get("input_tokens", 0) or 0 for row in effective_calls),
        "effective_output_tokens": sum(row.get("output_tokens", 0) or 0 for row in effective_calls),
        "effective_reasoning_tokens": sum(row.get("reasoning_tokens", 0) or 0 for row in effective_calls),
        "all_attempt_count": len(attempts),
        "all_attempt_status_counts": dict(Counter(row.get("status", "missing") for row in attempts)),
        "all_attempt_latency_ms": sum(row.get("latency_ms", 0) or 0 for row in attempts),
        "all_attempt_input_tokens": sum(row.get("input_tokens", 0) or 0 for row in attempts),
        "all_attempt_output_tokens": sum(row.get("output_tokens", 0) or 0 for row in attempts),
        "all_attempt_reasoning_tokens": sum(row.get("reasoning_tokens", 0) or 0 for row in attempts),
    }


def aggregate_attempts(attempts: list[dict]) -> dict:
    call_ids = [row.get("evaluation_run_id") for row in attempts]
    if any(not isinstance(value, str) or not value for value in call_ids) or len(call_ids) != len(set(call_ids)):
        raise ValueError("El historial de intentos debe tener IDs de llamada únicos y presentes.")
    return {
        "unique_call_attempts": len(attempts),
        "status_counts": dict(Counter(row.get("status", "missing") for row in attempts)),
        "latency_ms": sum(row.get("latency_ms", 0) or 0 for row in attempts),
        "input_tokens": sum(row.get("input_tokens", 0) or 0 for row in attempts),
        "output_tokens": sum(row.get("output_tokens", 0) or 0 for row in attempts),
        "reasoning_tokens": sum(row.get("reasoning_tokens", 0) or 0 for row in attempts),
    }


def main() -> None:
    refs, calibration, validation, manifest, frozen_hashes, source_hashes = load_frozen_inputs()
    frozen_before = {name: sha256(HIST / name) for name in (*SAMPLE_FILES, *XLSX_FILES)}
    if frozen_before != frozen_hashes:
        raise ValueError("Los hashes de los artefactos congelados cambiaron durante la validación.")
    sample_by_id = {row["pair_id"]: row for row in calibration}
    if len(sample_by_id) != 24:
        raise ValueError("La muestra de calibración debe tener exactamente 24 IDs únicos.")
    references = defaultdict(dict)
    for annotation in refs["annotations"]:
        references[annotation["identifier"]][annotation["field"]] = annotation["reference_value"]

    try:
        codex_version = subprocess.run(["codex", "--version"], capture_output=True, text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        codex_version = None
    configuration = effective_configuration(codex_version)
    config_fp = fingerprint(configuration)
    config_path = OUT / "judge-configuration.json"
    write_json(config_path, configuration | {"configuration_fingerprint": config_fp, "configuration_version": SCHEMA_VERSION})

    calls = defaultdict(list)
    for row in calibration:
        calls[(row["model"], row["identifier"])].append(row)
    expected_calls = {}
    for (model, identifier), group in calls.items():
        messages, fields, pairs, input_fp, prompt_fp = call_payload(group, references)
        ordered = sorted(group, key=lambda row: OPEN_FIELDS.index(row["field"]))
        first = ordered[0]
        call_key = fingerprint({"model": model, "identifier": identifier, "pair_ids": [row["pair_id"] for row in ordered]})
        expected_calls[call_key] = {
            "call_key": call_key, "pair_ids": [row["pair_id"] for row in ordered], "requested_fields": fields,
            "input_fingerprint": input_fp, "context_fingerprint": first["context_fingerprint"],
            "context_object_fingerprint": fingerprint(first["context"]), "prompt_fingerprint": prompt_fp,
            "configuration_fingerprint": config_fp, "schema_version": SCHEMA_VERSION,
            "provider": PROVIDER_NAME, "judge_model": JUDGE, "reasoning_effort": EFFORT,
            "generation_parameters": PARAMETERS, "messages": messages,
            "valid_chunk_ids": set(first["chunks"]), "group": ordered,
        }

    attempts = jsonl(NEW_RESULTS)
    # Persistently resolve only complete attempts compatible with this exact frozen input/config.
    previous_effective = resolve_current_results(attempts, expected_calls, sample_by_id)
    previous_ids = {row["pair_id"] for row in previous_effective}
    from public_grants.llm.providers import CodexCLIProvider, GenerationRequest

    provider = CodexCLIProvider(model=JUDGE, reasoning_effort=EFFORT, timeout_seconds=300)
    execution_id = str(uuid.uuid4())
    for call_key, expected in expected_calls.items():
        call_group = expected["group"]
        if set(expected["pair_ids"]) <= previous_ids:
            continue
        started = time.perf_counter()
        generation = provider.generate(GenerationRequest(
            model=JUDGE, messages=expected["messages"], json_schema=JUDGE_SCHEMA,
            timeout_seconds=PARAMETERS["timeout_seconds_requested"],
            max_tokens=PARAMETERS["max_tokens_requested"],
            prompt_id=expected["prompt_fingerprint"],
        ))
        latency_ms = generation.total_ms or (time.perf_counter() - started) * 1000
        attempt = {
            "evaluation_run_id": str(uuid.uuid4()), "execution_id": execution_id, "call_key": call_key,
            "pair_ids": expected["pair_ids"], "requested_fields": expected["requested_fields"],
            "pair_inputs": [
                {"pair_id": row["pair_id"], "field": row["field"], "candidate": row["candidate"], "reference": row["reference"]}
                for row in call_group
            ],
            "provider": PROVIDER_NAME, "judge_model": JUDGE, "reasoning_effort": EFFORT,
            "generation_parameters": PARAMETERS, "provider_adapter_version": getattr(provider, "ADAPTER_VERSION", None),
            "codex_cli_version": codex_version, "configuration_fingerprint": config_fp,
            "context_fingerprint": expected["context_fingerprint"],
            "context_object_fingerprint": expected["context_object_fingerprint"],
            "input_fingerprint": expected["input_fingerprint"], "prompt_fingerprint": expected["prompt_fingerprint"],
            "schema_version": SCHEMA_VERSION, "latency_ms": latency_ms,
            "input_tokens": generation.input_tokens, "output_tokens": generation.output_tokens,
            "reasoning_tokens": generation.reasoning_tokens, "status": "error", "error": generation.error,
        }
        if generation.error:
            attempt["error_category"] = generation.error.get("type")
        else:
            try:
                decoded = json.loads(generation.response)
                validated = validate_judgments(decoded, expected["requested_fields"], expected["valid_chunk_ids"])
                pair_by_field = {row["field"]: row["pair_id"] for row in call_group}
                attempt.update(status="complete", error=None, judgments=[dict(row, pair_id=pair_by_field[row["field"]]) for row in validated])
            except Exception as exc:
                attempt["contract_error"] = {"type": type(exc).__name__, "message": str(exc)}
        attempts.append(attempt)
        with NEW_RESULTS.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(attempt, ensure_ascii=False) + "\n")
        previous_effective = resolve_current_results(attempts, expected_calls, sample_by_id)
        previous_ids = {row["pair_id"] for row in previous_effective}

    effective = resolve_current_results(attempts, expected_calls, sample_by_id)
    if len(effective) != 24:
        pending = sorted(set(sample_by_id) - {row["pair_id"] for row in effective})
        raise RuntimeError(f"Piloto incompleto; no se generarán entregables finales. Pares pendientes: {pending}.")
    if len({row["pair_id"] for row in effective}) != 24:
        raise ValueError("Debe existir exactamente un resultado efectivo por par.")
    effective_call_ids = {row["call_id"] for row in effective}
    effective_calls = [attempt for attempt in attempts if attempt["evaluation_run_id"] in effective_call_ids]
    if len(effective_calls) != len(effective_call_ids):
        raise ValueError("No se pudo resolver inequívocamente la llamada efectiva de cada par.")
    effective_by_id = {row["pair_id"]: row for row in effective}
    effective = [effective_by_id[row["pair_id"]] for row in calibration]
    write_jsonl(OUT / "calibration-effective-results.jsonl", effective)

    old_attempts = jsonl(OLD_RESULTS)
    historical = historical_effective(old_attempts, calibration)
    if set(historical) != set(sample_by_id):
        missing = sorted(set(sample_by_id) - set(historical))
        raise RuntimeError(f"No se pudieron resolver los 24 juicios históricos compatibles: {missing}.")
    old_configuration_hash = sha256(HIST / "judge-configuration.json")
    old_by_id = {pair_id: value for pair_id, value in historical.items()}
    rating_order = list(CATEGORIES)
    transitions = {old: {new: 0 for new in rating_order} for old in rating_order}
    before_after = []
    descriptive = Counter()
    old_call_ids = set()
    for pair in calibration:
        pair_id = pair["pair_id"]
        before = old_by_id[pair_id]
        after = effective_by_id[pair_id]
        old_j, new_j = before["judgment"], after["judgment"]
        old_attempt = before["attempt"]
        old_call_ids.add(old_attempt["evaluation_run_id"])
        transitions[old_j["rating"]][new_j["rating"]] += 1
        changed = old_j["rating"] != new_j["rating"]
        before_after.append({
            "pair_id": pair_id, "identifier": pair["identifier"], "field": pair["field"],
            "rating_before": old_j["rating"], "score_before": old_j.get("score"),
            "rating_after": new_j["rating"], "score_after": new_j["score"],
            "reference_relation_before": old_j["reference_relation"], "reference_relation_after": new_j["reference_relation"],
            "error_types_before": old_j["error_types"], "error_types_after": new_j["error_types"],
            "justification_before": old_j["justification"], "justification_after": new_j["justification"],
            "reference_issue_before": old_j["reference_issue"], "reference_issue_after": new_j["reference_issue"],
            "rating_changed": changed,
        })
        if changed: descriptive["rating_changed"] += 1
        if "omission" in old_j["error_types"] or "omission" in new_j["error_types"]: descriptive["omission_in_either"] += 1
        if "unjustified_abstention" in old_j["error_types"] or "unjustified_abstention" in new_j["error_types"]: descriptive["abstention_error_in_either"] += 1
        if "wrong_applicability" in old_j["error_types"] or "wrong_applicability" in new_j["error_types"]: descriptive["applicability_error_in_either"] += 1
        if "role_confusion" in old_j["error_types"] or "role_confusion" in new_j["error_types"]: descriptive["role_confusion_in_either"] += 1
        if new_j["reference_relation"] == "candidate_more_informative": descriptive["new_candidate_more_informative"] += 1
    for theme in ("omission", "unjustified_abstention", "wrong_applicability", "role_confusion"):
        before_count = sum(theme in row["error_types_before"] for row in before_after)
        after_count = sum(theme in row["error_types_after"] for row in before_after)
        descriptive[f"{theme}_before_count"] = before_count
        descriptive[f"{theme}_after_count"] = after_count
        descriptive[f"{theme}_rating_changed"] = sum(
            row["rating_changed"] and theme in (row["error_types_before"] + row["error_types_after"])
            for row in before_after
        )
    descriptive["candidate_more_informative_before"] = sum(row["reference_relation_before"] == "candidate_more_informative" for row in before_after)
    descriptive["candidate_more_informative_after"] = sum(row["reference_relation_after"] == "candidate_more_informative" for row in before_after)
    descriptive["additional_information_accepted_after"] = sum(
        row["reference_relation_after"] == "candidate_more_informative" and row["rating_after"] in ("correcto", "parcialmente_correcto")
        for row in before_after
    )
    with (OUT / "calibration-before-after.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(before_after[0]))
        writer.writeheader(); writer.writerows(before_after)
    write_json(OUT / "rating-transition-matrix.json", {"category_order": rating_order, "matrix": transitions, "n": sum(sum(row.values()) for row in transitions.values())})

    metrics = summarize(effective, attempts, effective_calls)
    old_attempt_metrics = aggregate_attempts(old_attempts)
    all_attempt_metrics = aggregate_attempts(old_attempts + attempts)
    metrics["fix_attempts_unique"] = aggregate_attempts(attempts)
    metrics["historical_eval004a_attempts_unique"] = old_attempt_metrics
    metrics["all_versions_attempts_unique"] = all_attempt_metrics
    metrics["historical_before"] = {
        "effective_pairs": len(historical),
        "rating_counts": {rating: sum(value["judgment"]["rating"] == rating for value in historical.values()) for rating in CATEGORIES},
        "unique_calls": len(old_call_ids),
        "configuration": "EVAL-004A semantic-judge-v1; historical results are comparison baseline only",
    }
    metrics["descriptive_before_after"] = dict(descriptive)
    write_json(OUT / "calibration-metrics.json", metrics)

    # Mark historical FIX attempts superseded only when a later compatible success exists.
    last_success = {}
    for attempt in attempts:
        if attempt.get("status") == "complete":
            for pair_id in attempt.get("pair_ids", []):
                expected = expected_calls.get(attempt.get("call_key"))
                if expected and attempt_compatible(attempt, expected):
                    last_success[pair_id] = attempt["evaluation_run_id"]
    for attempt in attempts:
        superseding = sorted({last_success[pid] for pid in attempt.get("pair_ids", []) if pid in last_success and last_success[pid] != attempt.get("evaluation_run_id")})
        if superseding:
            attempt["superseded_by_attempt_ids"] = superseding
    write_jsonl(NEW_RESULTS, attempts)

    # Calculate README values from effective rows and unique calls; do not hand-edit aggregates.
    rating_counts = metrics["rating_counts"]
    old_counts = metrics["historical_before"]["rating_counts"]
    old_calls = [attempt for attempt in old_attempts if attempt.get("evaluation_run_id") in old_call_ids]
    old_input = sum(row.get("input_tokens", 0) or 0 for row in old_calls)
    old_latency = sum(row.get("latency_ms", 0) or 0 for row in old_calls)
    all_attempts_total = metrics["all_versions_attempts_unique"]
    all_attempt_statuses = json.dumps(all_attempts_total["status_counts"], ensure_ascii=False, sort_keys=True)
    new_ratings = ", ".join(f"{key} {rating_counts[key]}" for key in rating_order)
    old_ratings = ", ".join(f"{key} {old_counts[key]}" for key in rating_order)
    transitions_text = "; ".join(f"{old}→{new}: {count}" for old in rating_order for new, count in transitions[old].items() if count)
    change_text = "; ".join(
        f"{theme}: {descriptive[f'{theme}_before_count']}→{descriptive[f'{theme}_after_count']} (ratings changed on {descriptive[f'{theme}_rating_changed']} pairs)"
        for theme in ("omission", "unjustified_abstention", "wrong_applicability", "role_confusion")
    )
    readme = f"""# EVAL-004A-FIX

Corrección metodológica y técnica del juez semántico de EVAL-004A. Los artefactos EVAL-004A, las muestras congeladas y los XLSX se leyeron sin modificarlos.

## Integridad de los datos congelados

- 24 pares de calibración y 48 pares de validación leídos y cotejados con las predicciones, referencias y contextos RAG de EVAL-003.
- Identificadores únicos y consistentes con `sample-id-manifest.json`; fingerprints validados.
- No hay convocatorias compartidas entre calibración y validación.
- IDs de los dos XLSX verificados en orden y cardinalidad. No se reescribieron ni se añadieron resultados del juez al XLSX de validación.
- SHA-256 de muestras, manifiesto y XLSX en `reproducibility.json`.

## Resultados del piloto

Se ejecutaron los 24 pares de calibración con `{JUDGE}`, Codex CLI, razonamiento `{EFFORT}` y schema `{SCHEMA_VERSION}`, agrupados en {metrics['effective_unique_calls']} llamadas. Juicios vigentes: {metrics['effective_pairs']}; distribución: {new_ratings}. Puntuación ordinal media excluyendo indeterminados: {metrics['ordinal_score_mean_excluding_indeterminate']:.3f}. Tokens de entrada/salida/razonamiento por llamada efectiva: {metrics['effective_input_tokens']}/{metrics['effective_output_tokens']}/{metrics['effective_reasoning_tokens']}; latencia efectiva acumulada: {metrics['effective_call_latency_ms'] / 1000:.1f} s.

La serie anterior, resuelta como último resultado completo compatible con semantic-judge-v1, tenía {metrics['historical_before']['effective_pairs']} pares, distribución {old_ratings}, {metrics['historical_before']['unique_calls']} llamadas únicas, {old_input} tokens de entrada y {old_latency / 1000:.1f} s. Transiciones de rating: {transitions_text}. Cambió la categoría en {descriptive['rating_changed']} pares. Etiquetas antes→después: {change_text}. La relación `candidate_more_informative` apareció en {descriptive['candidate_more_informative_before']}→{descriptive['candidate_more_informative_after']} pares; se aceptó con rating correcto/parcial en {descriptive['additional_information_accepted_after']} casos nuevos. Son descripciones de los juicios, no evidencia de mejora del evaluador.

El contexto nuevo se pasa completo desde el objeto congelado: metadata y chunks íntegros, incluidas referencias, URLs, páginas, localizadores y demás atributos. Las URLs solo son metadatos; Codex no tiene herramientas de navegación. La configuración corrige el umbral de completitud para descubrimiento, aclara abstenciones y separa elegibilidad de entidad/modalidad. No se atribuye causalmente ningún cambio a una sola modificación, porque cambiaron contexto e instrucciones.

Los juicios históricos permanecen en `reports/eval-004a/calibration-judge-results.jsonl`. El nuevo `calibration-judge-results.jsonl` conserva todos los intentos FIX, incluidos fallos y resultados incompatibles; solo los éxitos compatibles con el fingerprint, schema, proveedor, juez, esfuerzo, entradas y parámetros vigentes contribuyen a métricas. Un fallo posterior no invalida un éxito compatible. `calibration-effective-results.jsonl` contiene exactamente un resultado por par. En total, ambos historiales conservan {all_attempts_total['unique_call_attempts']} llamadas únicas (estados: `{all_attempt_statuses}`); el agregado acumulado es {all_attempts_total['input_tokens']} tokens de entrada, {all_attempts_total['output_tokens']} de salida y {all_attempts_total['latency_ms'] / 1000:.1f} s. Las métricas separan llamadas efectivas, todos los intentos FIX, intentos históricos y el total acumulado entre versiones. Latencia/tokens se agregan por llamada única, no por campo.

## Limitaciones

- El piloto no es validación humana y no demuestra mejora del juez.
- Las métricas acumuladas de intentos se separan de las métricas de llamadas/resultados vigentes.
- Codex CLI `{codex_version or 'no verificada'}`; `CodexCLIProvider` no permite confirmar límite efectivo de tokens ni temperatura, documentados en la configuración.
- No se ejecutó validación (48) ni evaluación completa (960); no se eligió modelo.

## Artefactos

- Configuración: `judge-configuration.json`.
- Intentos y resultados vigentes: `calibration-judge-results.jsonl`, `calibration-effective-results.jsonl`.
- Métricas: `calibration-metrics.json`.
- Comparación y transición: `calibration-before-after.csv`, `rating-transition-matrix.json`.
- Huellas y comprobaciones: `reproducibility.json`.
- Muestras y hojas humanas referenciadas sin copia: `../eval-004a/calibration-sample.json`, `../eval-004a/validation-sample.json`, `../eval-004a/sample-id-manifest.json`, `../eval-004a/calibration-human-review.xlsx`, `../eval-004a/validation-human-review.xlsx`.
"""
    (OUT / "README.md").write_text(readme, encoding="utf-8")

    after_hashes = {name: sha256(HIST / name) for name in (*SAMPLE_FILES, *XLSX_FILES)}
    if after_hashes != frozen_hashes:
        raise RuntimeError("Se detectó una modificación en muestras o XLSX congelados.")
    sample_distributions = {}
    for label, rows in (("calibration", calibration), ("validation", validation)):
        sample_distributions[label] = {
            "by_source": dict(Counter(row["source"] for row in rows)),
            "by_reference_level": dict(Counter(row["level"] for row in rows)),
            "by_field": dict(Counter(row["field"] for row in rows)),
            "by_model": dict(Counter(row["model"] for row in rows)),
            "grant_count": len({row["identifier"] for row in rows}),
        }
    generated_names = (
        "README.md", "judge-configuration.json", "calibration-judge-results.jsonl",
        "calibration-effective-results.jsonl", "calibration-metrics.json",
        "calibration-before-after.csv", "rating-transition-matrix.json",
    )
    protected_historical_names = (
        "categorical-predictions.jsonl", "categorical-metrics.json",
        "categorical-model-comparison.csv", "confusion-matrices.json", "sensitivity-analysis.json",
    )
    write_json(OUT / "reproducibility.json", {
        "fix_execution_id": execution_id, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "judge_configuration_fingerprint": config_fp, "judge_prompt_schema_version": SCHEMA_VERSION,
        "judge_model": JUDGE, "provider": PROVIDER_NAME, "reasoning_effort": EFFORT,
        "codex_cli_version": codex_version, "provider_adapter_version": getattr(provider, "ADAPTER_VERSION", None),
        "generation_parameters": PARAMETERS, "configuration_limitations": PARAMETERS["limitations"],
        "source_eval003_sha256": source_hashes, "frozen_artifact_sha256_before_after": {"before": frozen_hashes, "after": after_hashes, "unchanged": frozen_hashes == after_hashes},
        "frozen_sample_ids_unique": True, "sample_to_eval003_matches": True, "context_fingerprints_verified": True,
        "frozen_sample_distributions": sample_distributions,
        "calibration_validation_grants_disjoint": True, "xlsx_ids_verified": True, "xlsx_files_modified": False,
        "historical_results_sha256": sha256(OLD_RESULTS), "fix_attempt_file_sha256": sha256(NEW_RESULTS),
        "judge_configuration_sha256": sha256(config_path), "effective_pairs": len(effective),
        "execution_source_sha256": {
            "semantic_evaluation.py": sha256(ROOT / "src/public_grants/classification/semantic_evaluation.py"),
            "run_eval_004a_fix.py": sha256(Path(__file__)),
        },
        "protected_eval004a_artifact_sha256": {name: sha256(HIST / name) for name in protected_historical_names},
        "generated_artifact_sha256": {name: sha256(OUT / name) for name in generated_names},
        "effective_unique_calls": metrics["effective_unique_calls"], "attempts": len(attempts),
        "attempt_status_counts": metrics["all_attempt_status_counts"],
        "effective_prompt_fingerprints": sorted({row["prompt_fingerprint"] for row in effective}),
        "effective_context_fingerprints": sorted({row["context_fingerprint"] for row in effective}),
        "no_validation_or_full_evaluation_run": True,
    })
    print(json.dumps({"effective_pairs": len(effective), "effective_calls": metrics["effective_unique_calls"], "attempts": len(attempts), "ratings": rating_counts, "transition_matrix": transitions}, ensure_ascii=False))


if __name__ == "__main__":
    main()
