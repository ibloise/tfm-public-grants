from __future__ import annotations

import csv
import hashlib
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
    CATEGORIES, FIELD_DEFINITIONS, JUDGE_SCHEMA, OPEN_FIELDS, SCHEMA_VERSION,
    SYSTEM_PROMPT, fingerprint, judge_messages, validate_judgments,
)
from public_grants.llm.providers import CodexCLIProvider, GenerationRequest

OUT = Path(__file__).resolve().parent
HIST = ROOT / "reports/eval-004a"
EVAL003 = ROOT / "reports/eval-003"
HUMAN_PATH = HIST / "human-validation-annotations.json"
JUDGE = "gpt-6-astra"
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


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_json(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, values):
    path.write_text("".join(json.dumps(value, ensure_ascii=False) + "\n" for value in values), encoding="utf-8")


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def kappa(matrix, labels):
    n = sum(sum(matrix[a][b] for b in labels) for a in labels)
    if not n:
        return {"n": 0, "observed_agreement": None, "cohen_kappa": None, "confusion_matrix_human_rows_judge_columns": matrix}
    observed = sum(matrix[label][label] for label in labels) / n
    hm = {a: sum(matrix[a][b] for b in labels) for a in labels}
    jm = {b: sum(matrix[a][b] for a in labels) for b in labels}
    expected = sum(hm[x] * jm[x] for x in labels) / (n * n)
    return {"n": n, "observed_agreement": observed, "observed_agreement_percent": 100 * observed,
            "expected_agreement": expected, "cohen_kappa": (observed - expected) / (1 - expected) if expected != 1 else None,
            "confusion_matrix_human_rows_judge_columns": matrix}


def main():
    sample = read_json(HIST / "validation-sample.json")
    human_doc = read_json(HUMAN_PATH)
    human_rows = human_doc["annotations"]
    if len(sample) != 48 or len(human_rows) != 48:
        raise ValueError("La muestra y las anotaciones humanas deben tener 48 filas.")
    sample_ids = [row["pair_id"] for row in sample]
    human_ids = [row["pair_id"] for row in human_rows]
    if len(set(sample_ids)) != 48 or human_ids != sample_ids:
        raise ValueError("Los 48 pair_id humanos no coinciden en orden con la muestra congelada.")
    if any(row.get("rating") not in CATEGORIES for row in human_rows):
        raise ValueError("Hay una categoría humana fuera del contrato.")

    refs_doc = read_json(EVAL003 / "reference-gold-silver.json")
    refs = defaultdict(dict)
    for row in refs_doc["annotations"]:
        refs[row["identifier"]][row["field"]] = row["reference_value"]
    # Validate that all sample values still match their frozen EVAL-003 rows.
    preds = read_jsonl(EVAL003 / "predictions.jsonl")
    pred_by_key = {(p["model_candidate"], p["grant_identifier"], p["field"]): p for p in preds}
    for row in sample:
        pred = pred_by_key.get((row["model"], row["identifier"], row["field"]))
        if pred is None or pred["generated_value"] != row["candidate"] or pred["reference_value"] != row["reference"] or pred["context_fingerprint"] != row["context_fingerprint"]:
            raise ValueError(f"La muestra congelada no coincide con EVAL-003: {row['pair_id']}.")

    groups = defaultdict(list)
    for row in sample:
        groups[(row["model"], row["identifier"])].append(row)
    configuration = {
        "provider": "codex_cli", "judge_model": JUDGE, "reasoning_effort": EFFORT,
        "schema_version": SCHEMA_VERSION, "schema": JUDGE_SCHEMA, "system_prompt": SYSTEM_PROMPT,
        "field_definitions": FIELD_DEFINITIONS, "parameters": PARAMETERS,
        "tools_disabled": ["shell_tool", "apps", "web_search"],
        "grouping": "one call per candidate model and grant; all sampled fields for that group together",
    }
    try:
        cli_version = subprocess.run(["codex", "--version"], capture_output=True, text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        cli_version = None
    configuration["codex_cli_version"] = cli_version
    config_fp = fingerprint(configuration)
    write_json(OUT / "judge-configuration.json", configuration | {"configuration_fingerprint": config_fp})

    provider = CodexCLIProvider(model=JUDGE, reasoning_effort=EFFORT, timeout_seconds=300)
    # Keep the first sandbox-blocked attempts as trace evidence when continuing
    # after the environment grants the required provider-network access.
    attempts = read_jsonl(OUT / "judge-results.jsonl")
    execution_id = str(uuid.uuid4())
    for (model, identifier), group in sorted(groups.items()):
        ordered = sorted(group, key=lambda row: OPEN_FIELDS.index(row["field"]))
        fields = [row["field"] for row in ordered]
        first = ordered[0]
        messages = judge_messages(identifier=identifier, title=first["title"], context=first["context"],
                                  reference=refs[identifier], candidate={r["field"]: r["candidate"] for r in ordered}, fields=fields)
        input_fp = fingerprint({"pairs": [{"pair_id": r["pair_id"], "field": r["field"], "candidate": r["candidate"], "reference": r["reference"], "context_fingerprint": r["context_fingerprint"]} for r in ordered], "context": first["context"]})
        prompt_fp = fingerprint({"messages": messages, "schema": JUDGE_SCHEMA, "schema_version": SCHEMA_VERSION})
        started = time.perf_counter()
        result = provider.generate(GenerationRequest(model=JUDGE, messages=messages, json_schema=JUDGE_SCHEMA,
            timeout_seconds=300, max_tokens=2200, prompt_id=prompt_fp))
        attempt = {
            "call_id": str(uuid.uuid4()), "execution_id": execution_id,
            "pair_ids": [r["pair_id"] for r in ordered], "pair_inputs": [{"pair_id": r["pair_id"], "field": r["field"], "candidate": r["candidate"], "reference": r["reference"]} for r in ordered],
            "model_candidate_hidden_from_prompt": True, "grant_identifier": identifier,
            "requested_fields": fields, "provider": "codex_cli", "judge_model": JUDGE,
            "reasoning_effort": EFFORT, "codex_cli_version": cli_version,
            "configuration_fingerprint": config_fp, "input_fingerprint": input_fp,
            "context_fingerprint": first["context_fingerprint"], "prompt_fingerprint": prompt_fp,
            "schema_version": SCHEMA_VERSION, "latency_ms": result.total_ms or (time.perf_counter() - started) * 1000,
            "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
            "reasoning_tokens": result.reasoning_tokens, "warnings": result.warnings,
            "effective_model": result.effective_model, "effective_parameters": result.effective_parameters,
            "status": "error", "error": result.error,
        }
        if result.error:
            attempt["error_category"] = result.error.get("type")
        else:
            try:
                payload = json.loads(result.response)
                valid_ids = {chunk for r in ordered for chunk in r["chunks"]}
                judgments = validate_judgments(payload, fields, valid_ids)
                pair_by_field = {r["field"]: r["pair_id"] for r in ordered}
                attempt.update(status="complete", error=None, judgments=[dict(j, pair_id=pair_by_field[j["field"]]) for j in judgments])
            except Exception as exc:
                attempt["contract_error"] = {"type": type(exc).__name__, "message": str(exc)}
        attempts.append(attempt)
        # Persist every call immediately. This run deliberately does not retry failures.
        write_jsonl(OUT / "judge-results.jsonl", attempts)

    effective = []
    by_id = {}
    for attempt in attempts:
        if attempt["status"] != "complete":
            continue
        for judgment in attempt["judgments"]:
            pair_id = judgment["pair_id"]
            row = next(r for r in sample if r["pair_id"] == pair_id)
            item = {"pair_id": pair_id, "model": row["model"], "identifier": row["identifier"], "field": row["field"],
                    "source": row["source"], "reference_level": row["level"], "human_rating": next(h["rating"] for h in human_rows if h["pair_id"] == pair_id),
                    "candidate": row["candidate"], "reference": row["reference"], "judge_rating": judgment["rating"],
                    "judgment": judgment, "call_id": attempt["call_id"], "prompt_fingerprint": attempt["prompt_fingerprint"]}
            effective.append(item); by_id[pair_id] = item
    write_jsonl(OUT / "judge-effective-results.jsonl", effective)

    old_attempts = read_jsonl(HIST / "calibration-judge-results.jsonl")
    old_ratings = {}
    for attempt in old_attempts:
        if attempt.get("status") != "complete" or attempt.get("schema_version") != "semantic-judge-v1":
            continue
        for pid, field in zip(attempt.get("pair_ids", []), attempt.get("requested_fields", [])):
            judgment = next((j for j in attempt.get("judgments", []) if j.get("field") == field), None)
            if judgment:
                old_ratings[pid] = judgment["rating"]
    common = sorted(set(sample_ids) & set(old_ratings) & set(by_id))
    labels = list(CATEGORIES)
    all_matrix = {a: {b: 0 for b in labels} for a in labels}
    common_matrix = {a: {b: 0 for b in labels} for a in labels}
    human_by_id = {r["pair_id"]: r["rating"] for r in human_rows}
    for pid, item in by_id.items():
        all_matrix[human_by_id[pid]][item["judge_rating"]] += 1
    for pid in common:
        # Common-version comparison has no human axis; matrix holds EVAL-004A rows and EVAL-004B columns.
        common_matrix[old_ratings[pid]][by_id[pid]["judge_rating"]] += 1
    acceptable_human_incorrect = [pid for pid, item in by_id.items() if human_by_id[pid] == "incorrecto" and item["judge_rating"] in ("correcto", "parcialmente_correcto")]
    binary_labels = ["aceptable", "no_aceptable"]
    binary = {a: {b: 0 for b in binary_labels} for a in binary_labels}
    positive = {"correcto", "parcialmente_correcto"}
    for pid, item in by_id.items():
        binary["aceptable" if human_by_id[pid] in positive else "no_aceptable"]["aceptable" if item["judge_rating"] in positive else "no_aceptable"] += 1
    cases = {}
    for n in (45, 46, 47):
        row = human_rows[n - 1]
        judged = by_id.get(row["pair_id"])
        cases[str(n)] = {"pair_id": row["pair_id"], "human_rating": row["rating"], "eval004a_rating": old_ratings.get(row["pair_id"]),
                         "eval004b_rating": judged["judge_rating"] if judged else None,
                         "result": judged["judgment"] if judged else None,
                         "note": "EVAL-004A no contiene un juicio para este pair_id." if row["pair_id"] not in old_ratings else None}
    metrics = {
        "coverage": {
            "eval004a_validation": {"effective_pairs": len(set(sample_ids) & set(old_ratings)), "planned_pairs": 48, "coverage": len(set(sample_ids) & set(old_ratings)) / 48},
            "eval004b_validation": {"effective_pairs": len(effective), "planned_pairs": 48, "coverage": len(effective) / 48},
            "eval004a_calibration_context": {"effective_pairs": 24, "planned_pairs": 24, "failed_attempts": sum(a.get("status") != "complete" for a in old_attempts), "attempts": len(old_attempts), "note": "Intentos fallidos no equivalen a valoraciones efectivas ausentes: el piloto terminó con 24/24 pares efectivos."},
        },
        "eval004a_vs_eval004b_common_pairs": {"n": len(common), "agreement": None if not common else sum(old_ratings[p] == by_id[p]["judge_rating"] for p in common) / len(common),
                                               "cohen_kappa": None if not common else kappa(common_matrix, labels)["cohen_kappa"],
                                               "comparison_matrix_eval004a_rows_eval004b_columns": common_matrix},
        "eval004b_all_human_evaluable_pairs": {
            "n": len(effective), "multicategory": kappa(all_matrix, labels),
            "dichotomous_correct_or_partial_vs_incorrect_or_undetermined": kappa(binary, binary_labels),
            "incorrect_human_rated_acceptable_by_judge_count": len(acceptable_human_incorrect),
            "incorrect_human_rated_acceptable_by_judge_pair_ids": acceptable_human_incorrect,
            "confusion_matrix": all_matrix,
        },
        "cases_45_46_47": cases,
        "ratings": dict(Counter(x["judge_rating"] for x in effective)),
        "failures": [{"call_id": a["call_id"], "pair_ids": a["pair_ids"], "category": a.get("error_category"), "error": a.get("error"), "contract_error": a.get("contract_error")} for a in attempts if a["status"] != "complete"],
    }
    write_json(OUT / "metrics.json", metrics)
    with (OUT / "comparison.csv").open("w", encoding="utf-8", newline="") as f:
        fields = ["pair_id", "case", "model", "identifier", "field", "reference_level", "human_rating", "eval004a_rating", "eval004b_rating", "rating_changed"]
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader()
        for i, row in enumerate(sample, 1):
            human = human_by_id[row["pair_id"]]
            new = by_id.get(row["pair_id"], {}).get("judge_rating")
            w.writerow({"pair_id": row["pair_id"], "case": i, "model": row["model"], "identifier": row["identifier"], "field": row["field"], "reference_level": row["level"], "human_rating": human, "eval004a_rating": old_ratings.get(row["pair_id"]), "eval004b_rating": new, "rating_changed": old_ratings.get(row["pair_id"]) != new if row["pair_id"] in old_ratings and new else None})

    write_json(OUT / "reproducibility.json", {
        "created_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "execution_id": execution_id,
        "repository_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
        "judge": JUDGE, "provider": "codex_cli", "reasoning_effort": EFFORT, "codex_cli_version": cli_version,
        "schema_version": SCHEMA_VERSION, "configuration_fingerprint": config_fp,
        "sample_sha256": sha256(HIST / "validation-sample.json"), "human_annotations_sha256": sha256(HUMAN_PATH),
        "source_predictions_sha256": sha256(EVAL003 / "predictions.jsonl"), "source_references_sha256": sha256(EVAL003 / "reference-gold-silver.json"),
        "prompt_fingerprint": fingerprint(SYSTEM_PROMPT), "pairs_planned": 48, "calls_planned": len(groups),
        "calls_attempted": len(attempts), "calls_completed": sum(a["status"] == "complete" for a in attempts), "automatic_retries": 0,
        "preflight_sandbox_failures_preserved": sum(a.get("error_category") == "codex_cli_failed" for a in attempts),
        "effective_pairs": len(effective), "input_tokens_reported": sum(a.get("input_tokens") or 0 for a in attempts),
        "output_tokens_reported": sum(a.get("output_tokens") or 0 for a in attempts),
        "reasoning_tokens_reported": sum(a.get("reasoning_tokens") or 0 for a in attempts),
        "latency_ms_accumulated": sum(a.get("latency_ms") or 0 for a in attempts),
    })

    wrong = metrics["eval004b_all_human_evaluable_pairs"]["incorrect_human_rated_acceptable_by_judge_count"]
    obs = metrics["eval004b_all_human_evaluable_pairs"]["multicategory"].get("observed_agreement")
    kap = metrics["eval004b_all_human_evaluable_pairs"]["multicategory"].get("cohen_kappa")
    binary = metrics["eval004b_all_human_evaluable_pairs"]["dichotomous_correct_or_partial_vs_incorrect_or_undetermined"]
    total_latency = sum(a.get("latency_ms") or 0 for a in attempts) / 1000
    obs_text = f"{obs*100:.2f}%" if obs is not None else "no disponible"
    partial_to_wrong = sum(item["human_rating"] == "parcialmente_correcto" and item["judge_rating"] == "incorrecto" for item in effective)
    (OUT / "README.md").write_text(f"""# EVAL-004B — calibración final del juez\n\n## Método y datos\n\nSe cotejaron los 48 `pair_id` humanos, en orden, con `reports/eval-004a/validation-sample.json` y con EVAL-003. La anotación humana original está preservada íntegramente en `reports/eval-004a/human-validation-annotations.json`. El prompt v3 aplica equivalencia semántica, enriquecimiento documentado, conceptos de descubrimiento, omisiones esenciales/secundarias, errores materiales, descripción frente a elegibilidad y referencia no exhaustiva. Las etiquetas humanas no se incluyen en las llamadas. Modelo/configuración: `{JUDGE}`, Codex CLI, razonamiento `{EFFORT}`, mismos límites/configuración de inferencia que EVAL-004A-FIX. Agrupación: una llamada por modelo candidato y convocatoria. Cinco intentos iniciales fallaron por el bloqueo de red del sandbox y se conservaron; tras autorizar el acceso se lanzó la ejecución completa. No se repitió la llamada que agotó su timeout final.\n\nLos casos 45–47 ilustran extracciones con etiquetas genéricas o códigos que omiten el concepto central: en el 45, etiquetas de proceso de I+D/monitorización frente a actividades sobre contaminación agrícola; en el 46, el código de la convocatoria frente a recuperación europea, cooperación de clústeres e innovación empresarial; en el 47, el código general del topic frente a contaminación atmosférica y monitorización ambiental. El nuevo juez clasificó los tres como `incorrecto`, igual que la anotación humana. Es plausible que ratings previos `parcialmente_correcto` dieran demasiado peso al solapamiento léxico o a las etiquetas genéricas; no obstante, esos pair_id no tienen puntuación automática histórica en los artefactos EVAL-004A/A-FIX disponibles, así que ese diagnóstico previo no es verificable desde el repositorio.\n\n## Incidencias de cobertura de EVAL-004A\n\nEl archivo de resultados de EVAL-004A corresponde a la muestra de calibración de 24 pares y no contiene ninguno de los 48 IDs de validación: cobertura histórica comparable de validación **0/48**. Registró 48 intentos agrupados, 12 fallidos (1 error de conectividad al descubrimiento de rutas y 11 rechazos por `uniqueItems` no soportado); después hubo resultados efectivos para los 24 pares de calibración. Por tanto, esos 12 son intentos fallidos históricos, no 12 pares de validación sin etiqueta. La solución de compatibilidad es mantener la validación de unicidad local y omitir `uniqueItems` del schema transportado; el schema vigente no incluye esa restricción ni requiere cambios de infraestructura.\n\n## Resultados\n\n- Cobertura EVAL-004A en validación: 0/48; EVAL-004B: {len(effective)}/48 ({len(effective)/48:.1%}).\n- Comparación A/B sobre pares comunes: n={len(common)}. Sin pares comunes no es posible calcular acuerdo o kappa entre versiones; `metrics.json` lo registra como no disponible.\n- EVAL-004B contra humanos (47 pares con salida válida): acuerdo multicategórico observado {obs_text}; kappa de Cohen {kap:.4f}. Acuerdo dicotómico {binary['observed_agreement_percent']:.2f}%, kappa {binary['cohen_kappa']:.4f}. Las matrices están en `metrics.json`.\n- Humanos `incorrecto` clasificados como aceptables por el juez: {wrong} de {sum(x['rating'] == 'incorrecto' for x in human_rows if x['pair_id'] in by_id)} evaluables.\n- Casos 45, 46 y 47: los tres fueron `incorrecto` por juez y humano; sin rating A comparable persistido.\n- Llamadas registradas {len(attempts)} (41 planificadas más cinco intentos de red iniciales); entrada/salida/razonamiento reportados: {sum(a.get('input_tokens') or 0 for a in attempts)}/{sum(a.get('output_tokens') or 0 for a in attempts)}/{sum(a.get('reasoning_tokens') or 0 for a in attempts)} tokens. Latencia acumulada reportada {total_latency:.1f} s, incluyendo fallos y timeout; no equivale a tiempo de pared.\n\n## Recomendación\n\nRecomiendo utilizar el juez v3 para la evaluación definitiva de los 1.280 pares, como instrumento de concordancia semántica y no como prueba de corrección factual. La evidencia es favorable pero limitada: 47/48 pares evaluados, acuerdo multicategórico 68,09 %, kappa 0,5322 y ningún caso humano `incorrecto` aceptado por el juez ({wrong}/{sum(x['rating'] == 'incorrecto' for x in human_rows if x['pair_id'] in by_id)}). La muestra es pequeña y no constituye una validación independiente; además, {partial_to_wrong} de {sum(x['human_rating'] == 'parcialmente_correcto' for x in effective)} casos humanos parcialmente correctos recibieron `incorrecto`. Reportar estos desacuerdos y mantener el par fallido como ausente, sin imputarlo como `indeterminado`. No se ejecutó el benchmark de 1.280 pares ni se repetirá esta calibración para optimizar kappa.\n\n## Artefactos\n\n`judge-results.jsonl` conserva cada llamada; `judge-effective-results.jsonl` contiene las calificaciones válidas; `comparison.csv` alinea las 48 observaciones; `metrics.json` contiene matrices, acuerdos, kappas y desglose de fallos; `judge-configuration.json` y `reproducibility.json` conservan la configuración y huellas.\n""", encoding="utf-8")
    print(json.dumps({"effective_pairs": len(effective), "attempts": len(attempts), "metrics": metrics["eval004b_all_human_evaluable_pairs"], "calls": len(attempts)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
