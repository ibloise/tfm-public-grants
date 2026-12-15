from __future__ import annotations

import csv
import hashlib
import json
import shutil
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "reports/eval-004-final"
MODELS = ["qwen3.5:9b", "qwen3.5:4b", "qwen3.5:2b", "qwen3:4b", "phi4-mini:latest", "gemma4:e4b", "ministral-3:8b", "gpt-6-luna"]


def load(p): return json.loads(p.read_text(encoding="utf-8"))
def jsonl(p): return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
def mean(vals): return sum(vals)/len(vals) if vals else None
def pct(x): return "—" if x is None else f"{100*x:.1f}%"
def dec(x): return "—" if x is None else f"{x:.3f}"
def gib(x): return "—" if x is None else f"{x/1024**3:.2f} GiB"


def main():
    # Preserve the source categorical and operational metrics as derived report artifacts.
    for source, target in [
        ("reports/eval-004a/categorical-metrics.json", "categorical-metrics.json"),
        ("reports/eval-004a/confusion-matrices.json", "categorical-confusion-matrices.json"),
        ("reports/eval-004a/categorical-predictions.jsonl", "categorical-predictions.jsonl"),
        ("reports/eval-004a/categorical-model-comparison.csv", "categorical-model-comparison.csv"),
        ("reports/eval-003/technical-metrics.json", "technical-metrics.json"),
        ("reports/eval-003/model-comparison.csv", "inference-model-comparison.csv"),
        ("reports/eval-003/model-manifest.json", "model-manifest.json"),
        ("reports/eval-003/reproducibility.json", "eval-003-reproducibility.json"),
    ]:
        shutil.copyfile(ROOT / source, OUT / target)
        if target.endswith(".csv"):
            path = OUT / target
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
    sample48 = load(ROOT / "reports/eval-004a/validation-sample.json")
    (OUT / "independent-validation-identifiers.json").write_text(json.dumps({
        "pair_ids": [r["pair_id"] for r in sample48], "pairs": len(sample48),
        "human_annotations_available": False,
        "note": "Muestra independiente congelada; la evaluación del juez no constituye validación independiente porque no hay anotación humana."}, ensure_ascii=False, indent=2)+"\n")

    technical = load(ROOT / "reports/eval-003/technical-metrics.json")["by_model"]
    semantic = load(OUT / "semantic-metrics.json")["metrics"]
    categorical = load(OUT / "categorical-metrics.json")
    cat_rows = categorical if isinstance(categorical, list) else categorical.get("metrics", [])
    cat_by = defaultdict(list)
    for row in cat_rows: cat_by[row["model"]].append(row)
    sem_by = defaultdict(list)
    for row in semantic: sem_by[row["model"]].append(row)
    model_rows = []
    for model in MODELS:
        tech = technical.get(model, {})
        sr = sem_by[model]
        summary = [r for r in sr if r["field"] == "summary"]
        lists = [r for r in sr if r["field"] != "summary"]
        cat = cat_by[model]
        cat_n = sum(r.get("observations", r.get("n", 0)) for r in cat)
        cat_hits = sum(r.get("exact_matches", 0) for r in cat)
        summary_cos = [r["summary_cosine_mean"] for r in summary if r["summary_cosine_mean"] is not None]
        list_f1 = [r["soft_f1_mean"] for r in lists if r["soft_f1_mean"] is not None]
        list_exact = [r["exact_list_match_rate_nonempty"] for r in lists if r["exact_list_match_rate_nonempty"] is not None]
        model_rows.append({"model": model, "semantic_summary_cosine_macro_gold_silver": mean(summary_cos),
            "semantic_list_soft_f1_macro_field_level": mean(list_f1), "semantic_list_exact_match_macro_field_level": mean(list_exact),
            "categorical_exact_agreement_micro": cat_hits/cat_n if cat_n else None, "categorical_pairs": cat_n,
            "completed_inferences": tech.get("complete"), "failed_inferences": tech.get("failed"),
            "reused_inferences": tech.get("reused_inferences"), "mean_latency_ms": tech.get("latency_ms", {}).get("mean"),
            "mean_input_tokens": tech.get("input_tokens", {}).get("mean"), "mean_output_tokens": tech.get("output_tokens", {}).get("mean"),
            "mean_tokens_per_second": tech.get("tokens_per_second", {}).get("mean"), "valid_json_schema": tech.get("valid_json_schema")})
        model_rows[-1]["peak_gpu_vram_bytes"] = max(tech.get("gpu_vram_bytes", []) or [0]) or None
        model_rows[-1]["gpu_execution"] = (tech.get("identity", {}).get("gpu_execution") or {}).get("processor")
    with (OUT / "eight-model-summary.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(model_rows[0]), lineterminator="\n"); w.writeheader(); w.writerows(model_rows)

    # Full judge ratings by model / field / reference level, preserving calibration results.
    all_pairs = jsonl(ROOT / "reports/eval-003/predictions.jsonl")
    pair_meta = {r["pair_id"]: r for r in load(ROOT / "reports/eval-004a/calibration-sample.json")}
    for r in all_pairs:
        if r["field"] in {"summary", "topics", "sectors", "activities", "target_entities", "geographic_scope"}:
            pid = __import__("hashlib").sha256(f"{r['model_candidate']}|{r['grant_identifier']}|{r['field']}".encode()).hexdigest()[:20]
            pair_meta.setdefault(pid, {"pair_id": pid, "model": r["model_candidate"], "identifier": r["grant_identifier"], "field": r["field"], "level": r["reference_level"]})
    judge_rows = {}
    for attempt in jsonl(OUT / "luna-calibration-attempts.jsonl") + jsonl(OUT / "luna-full-attempts.jsonl"):
        if attempt.get("status") == "complete":
            for j in attempt.get("judgments", []): judge_rows[j["pair_id"]] = j
    grouped = defaultdict(list)
    grouped_nonself = defaultdict(list)
    for pid, j in judge_rows.items():
        meta = pair_meta.get(pid)
        if meta:
            key = (meta.get("model"), meta.get("field"), meta.get("level", meta.get("reference_level")))
            grouped[key].append(j)
            if meta.get("model") != "gpt-6-luna": grouped_nonself[key].append(j)
    def format_judge_groups(source):
        formatted=[]
        for key, values in sorted(source.items()):
            counts=Counter(j["rating"] for j in values)
            formatted.append({"model":key[0],"field":key[1],"reference_level":key[2],"pairs_judged":len(values),"rating_counts":dict(counts)})
        return formatted
    val_ids = {r["pair_id"] for r in sample48}
    val_judged_count = len(val_ids & set(judge_rows))
    (OUT / "independent-validation-identifiers.json").write_text(json.dumps({
        "pair_ids": [r["pair_id"] for r in sample48],
        "pair_count": len(sample48),
        "pairs": [{"pair_id": r["pair_id"], "model": r["model"], "identifier": r["identifier"], "field": r["field"],
                   "evaluated_by_luna": r["pair_id"] in judge_rows} for r in sample48],
        "luna_judged_pairs": val_judged_count, "luna_pending_pairs": 48-val_judged_count,
        "human_annotations_available": False, "independent_human_validation_completed": False}, ensure_ascii=False, indent=2)+"\n")
    (OUT / "luna-semantic-metrics.json").write_text(json.dumps({"status": load(OUT / "luna-full-metrics.json").get("status", "partial"),
        "metrics_including_self_evaluation": format_judge_groups(grouped),
        "metrics_excluding_luna_self_evaluation": format_judge_groups(grouped_nonself),
        "self_evaluation_pair_ids": sorted(pid for pid,meta in pair_meta.items() if meta.get("model")=="gpt-6-luna"),
        "independent_validation_sample": {"pair_ids": sorted(val_ids), "pairs": len(val_ids), "evaluated_by_luna": val_judged_count,
            "human_annotations_available": False, "validation_completed": False},
        "semantic_metrics_are_reference_concordance_not_factual_correctness": True}, ensure_ascii=False, indent=2)+"\n")

    cal = load(OUT / "luna-calibration-metrics.json")
    results = cal["judge_results"]
    nonself = [r for r in results if not r["self_evaluation"]]
    def agreement(rows):
        cats = ("correcto", "parcialmente_correcto", "incorrecto", "indeterminado")
        cm = {h:{j:0 for j in cats} for h in cats}
        for r in rows: cm[r["human_rating"]][r["luna_rating"]] += 1
        n = len(rows); po = sum(cm[c][c] for c in cats)/n if n else 0
        hm = {c:sum(cm[c].values()) for c in cats}; jm = {c:sum(cm[h][c] for h in cats) for c in cats}
        pe = sum(hm[c]*jm[c] for c in cats)/(n*n) if n else 0
        return {"n":n,"exact_matches":sum(cm[c][c] for c in cats),"observed_agreement":po,"cohen_kappa":(po-pe)/(1-pe) if n and pe!=1 else None,"confusion_matrix_human_rows_judge_columns":cm}
    cal["non_self_evaluation_agreement"] = agreement(nonself)
    (OUT / "luna-calibration-metrics.json").write_text(json.dumps(cal,ensure_ascii=False,indent=2)+"\n")

    attempts = jsonl(OUT / "luna-calibration-attempts.jsonl") + jsonl(OUT / "luna-full-attempts.jsonl")
    cal_calls = len(jsonl(OUT / "luna-calibration-attempts.jsonl"))
    full_calls = len(jsonl(OUT / "luna-full-attempts.jsonl"))
    cal_tokens = sum(a.get("reported_input_tokens") or a.get("estimated_input_tokens") or 0 for a in jsonl(OUT / "luna-calibration-attempts.jsonl"))
    full_tokens = sum(a.get("reported_input_tokens") or 0 for a in jsonl(OUT / "luna-full-attempts.jsonl"))
    cal_output_tokens = sum(a.get("reported_output_tokens") or 0 for a in jsonl(OUT / "luna-calibration-attempts.jsonl"))
    cal_reasoning_tokens = sum(a.get("reported_reasoning_tokens") or 0 for a in jsonl(OUT / "luna-calibration-attempts.jsonl"))
    full_output_tokens = sum(a.get("reported_output_tokens") or 0 for a in jsonl(OUT / "luna-full-attempts.jsonl"))
    full_reasoning_tokens = sum(a.get("reported_reasoning_tokens") or 0 for a in jsonl(OUT / "luna-full-attempts.jsonl"))
    summary = {
        "calibration_calls": cal_calls, "full_additional_calls_attempted": full_calls,
        "full_additional_calls_complete": sum(a.get("status")=="complete" for a in jsonl(OUT / "luna-full-attempts.jsonl")),
        "full_additional_calls_errors": sum(a.get("status")!="complete" for a in jsonl(OUT / "luna-full-attempts.jsonl")),
        "calibration_input_tokens_reported_or_estimated": cal_tokens, "full_input_tokens_reported": full_tokens,
        "total_input_tokens_reported_or_estimated": cal_tokens+full_tokens,
        "calibration_output_tokens_reported": cal_output_tokens, "full_output_tokens_reported": full_output_tokens,
        "total_output_tokens_reported": cal_output_tokens+full_output_tokens,
        "calibration_reasoning_tokens_reported": cal_reasoning_tokens, "full_reasoning_tokens_reported": full_reasoning_tokens,
        "total_reasoning_tokens_reported": cal_reasoning_tokens+full_reasoning_tokens,
        "calibration_latency_seconds": sum(a.get("latency_ms",0) for a in jsonl(OUT / "luna-calibration-attempts.jsonl"))/1000,
        "full_latency_sum_seconds": sum(a.get("latency_ms",0) for a in jsonl(OUT / "luna-full-attempts.jsonl"))/1000,
        "full_elapsed_wall_seconds": load(OUT / "luna-full-metrics.json").get("elapsed_additional_seconds",0),
        "time_limit_seconds": 900, "per_call_timeout_seconds": 45,
        "uncounted_completed_work_if_any": "La suma de latencias de llamadas concurrentes no equivale al tiempo de pared.",
    }
    (OUT / "inference-usage.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n")

    semantic_status = load(OUT / "luna-full-metrics.json").get("status")
    agreement = cal["observed_agreement"]
    kappa = cal["cohen_kappa"]
    metrics_txt = "\n".join(f"| {r['model']} | {dec(r['semantic_summary_cosine_macro_gold_silver'])} | {dec(r['semantic_list_soft_f1_macro_field_level'])} | {dec(r['semantic_list_exact_match_macro_field_level'])} | {pct(r['categorical_exact_agreement_micro'])} | {r['mean_latency_ms']/1000:.2f} s | {r['mean_input_tokens']:.0f} | {r['mean_output_tokens']:.0f} | {r['gpu_execution'] or '—'} | {gib(r['peak_gpu_vram_bytes'])} |" for r in model_rows)
    full_luna = load(OUT / "luna-full-metrics.json")
    status_es = {"complete": "completa", "partial": "parcial", "not_executed_budget_estimate_exceeded": "no ejecutada"}.get(semantic_status, semantic_status)
    luna_sentence = (f"Luna juzgó {full_luna.get('effective_pairs',0)}/960 pares semánticos; evaluación **{status_es}** tras alcanzar el límite temporal adicional: "
                     f"{full_luna.get('additional_calls_complete',0)} llamadas completas, {full_luna.get('additional_calls_error',0)} errores y {full_luna.get('pairs_pending',0)} pares pendientes. "
                     f"Dentro de la muestra independiente de 48, Luna evaluó {val_judged_count} y dejó {48-val_judged_count} pendientes; no hay etiquetas humanas. "
                     f"Se excluyen sus propias predicciones en el desglose de sesgo de autoevaluación (`luna-semantic-metrics.json`).")
    readme = f'''# EVAL-004-FINAL — Cierre de evaluación experimental

## Estado y recomendación

EVAL-004 queda cerrado. No se repitieron caracterizaciones, contextos RAG ni embeddings documentales; se conservaron las muestras congeladas y la memoria del TFM no se modificó. Se mantiene **Qwen 3.5 9B como modelo operativo provisional**, conforme al criterio de continuidad fijado: la comparación muestra intercambios entre calidad, latencia y recursos, sin una dimensión única ni evidencia suficiente para sustituirlo por otra opción. Qwen 3.5 4B y Gemma 4 E4B son alternativas plausibles para una evaluación posterior, pero esta intervención no abre nuevos experimentos. La evaluación semántica mide concordancia con Gold/Silver, no corrección factual.

| Componente | Estado | Cobertura |
|---|---|---:|
| Concordancia semántica determinista | Completa | 960/960 |
| Evaluación categórica existente | Completa | 320/320 |
| Anotaciones humanas y concordancia Astra V1/V2 | Completa | 24/24 |
| Calibración Luna | Completa | 24/24; 18 llamadas |
| Juez Luna sobre los pares semánticos | Parcial | 742/960; 218 pendientes por límite temporal |
| Validación independiente con anotación humana | No ejecutada | 48 pares congelados sin etiquetas humanas |

## Anotación humana y jueces

Se persistieron las 24 valoraciones por `pair_id`: 12 correctas, 8 parcialmente correctas, 3 incorrectas y 1 indeterminada. Las observaciones de los casos 7, 9, 11 y 12 se conservan en `human-annotations.json`.

| Juez | Acuerdo exacto | Acuerdo observado | Kappa de Cohen |
|---|---:|---:|---:|
| Astra V1 | {agreements_text('V1')} |
| Astra V2 / FIX | {agreements_text('V2')} |
| Luna (calibración) | {cal['exact_matches']}/24 | {pct(agreement)} | {kappa:.4f} |
| Luna sin sus predicciones | {cal['non_self_evaluation_agreement']['exact_matches']}/{cal['non_self_evaluation_agreement']['n']} | {pct(cal['non_self_evaluation_agreement']['observed_agreement'])} | {cal['non_self_evaluation_agreement']['cohen_kappa']:.4f} |

La calibración Luna superó los umbrales preestablecidos (70 % de acuerdo y κ ≥ 0,50), con 18 llamadas y 138 s. {luna_sentence} La muestra independiente congelada de 48 pares sigue sin anotaciones humanas; por tanto, no es una validación independiente completada.

## Métricas comparativas de los ocho modelos

| Modelo | Coseno summary (macro Gold/Silver) | F1 suave de listas (macro campo/nivel) | Coincidencia exacta de listas (macro) | Exactitud categórica micro | Latencia media | Entrada media (tokens) | Salida media (tokens) | Ejecución GPU | VRAM máxima observada |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
{metrics_txt}

La tabla separa dimensiones y no combina resultados en una puntuación ponderada. Los resultados detallados por modelo, campo y nivel están en `semantic-metrics.csv`; las métricas categóricas originales y sus matrices se preservan en los artefactos asociados.

### Fórmulas y normalización semántica

- **Summary:** similitud coseno del embedding de predicción y referencia, usando `intfloat/multilingual-e5-small`, revisión `{load(OUT / 'semantic-metrics.json')['embedding_model']['effective_revision']}`, 384 dimensiones, prefijo `passage:` simétrico para ambos textos. Se promedia solo cuando ambos textos son no vacíos.
- **Normalización de listas para exactitud:** Unicode NFKD, `casefold`, eliminación de diacríticos, extracción de secuencias alfanuméricas y unión por espacios; se comparan multiconjuntos ordenados (se conservan duplicados).
- **Correspondencia uno a uno:** similitud coseno entre cada elemento normalizado de predicción y referencia, luego asignación de peso máximo mediante algoritmo húngaro. Las similitudes negativas se sustituyen por 0 antes de sumar. Precisión suave = suma emparejada / número de elementos predichos; exhaustividad suave = suma / número de referencia; F1 es su media armónica.
- **Listas vacías:** ambos vacíos se cuentan por separado y se excluyen de coincidencia exacta y P/R/F1. Si solo uno está vacío, el caso se cuenta en `one_empty_pairs` y aporta cero a P/R/F1. La cobertura de vacíos se informa por separado. No se optimizaron umbrales.
- Los promedios de F1 y coincidencia exacta en la tabla resumen son medias macro sobre campos y niveles con datos; los datos desglosados retienen los denominadores. No se interpretan como veracidad documental.

## Recursos y consumo

Las caracterizaciones y métricas de latencia/tokens corresponden a las ejecuciones existentes de EVAL-003; no se atribuyen a este cierre. Consulta `inference-usage.json` para contadores Luna, estimaciones conservadoras y tiempo de pared. No se invocó Astra durante este cierre. El encoder se ejecutó localmente en CPU sobre entradas de evaluación; no se generaron embeddings nuevos del corpus.

## Limitaciones

- Gold y Silver son referencias con cobertura y certeza diferentes; incluso Silver no reemplaza verificación factual exhaustiva.
- Similitud de embeddings puede no distinguir contradicciones, elegibilidad, alcance o relaciones entre conceptos.
- Los agregados macro no ponderan cobertura ni relevancia de cada campo para un caso de uso concreto.
- Luna es juez generativo calibrado con una muestra pequeña; la propia predicción del modelo se marca y se presenta separada, pero su evaluación sigue expuesta a sesgo.
- La muestra independiente de 48 pares permanece sin etiquetas humanas.
- Los contadores de tokens reportados por Codex CLI se complementan con estimaciones conservadoras; los estimados no son tokens exactos del modelo.

## Artefactos principales

- `human-annotations.json`, `human-judge-agreement.json`.
- `semantic-metrics.json`, `semantic-metrics.csv`, `eight-model-summary.csv`.
- `categorical-metrics.json`, `categorical-confusion-matrices.json`, `categorical-model-comparison.csv`.
- `luna-calibration-attempts.jsonl`, `luna-calibration-metrics.json`, `luna-full-attempts.jsonl`, `luna-full-metrics.json`, `luna-semantic-metrics.json`.
- `inference-usage.json`, `luna-preflight.json`, `luna-full-preflight.json`, `independent-validation-identifiers.json`.
- `reproducibility.json` contiene huellas SHA-256 de las fuentes congeladas y artefactos generados.
- Los scripts de reproducción se incluyen en el directorio. Las entradas congeladas se referencian en `../eval-003/` y `../eval-004a/` sin alterarlas.
'''
    readme = readme.replace("{agreements_text('V1')}", agreements_text("V1")).replace("{agreements_text('V2')}", agreements_text("V2"))
    (OUT / "README.md").write_text(readme,encoding="utf-8")
    for path in OUT.glob("*.csv"):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
    source_files = ["reports/eval-003/predictions.jsonl", "reports/eval-003/reference-gold-silver.json", "reports/eval-003/model-manifest.json",
                    "reports/eval-003/technical-metrics.json", "reports/eval-004a/calibration-sample.json", "reports/eval-004a/validation-sample.json",
                    "reports/eval-004a/calibration-judge-results.jsonl", "reports/eval-004a-fix/calibration-effective-results.jsonl"]
    artifact_files = sorted(p for p in OUT.iterdir() if p.is_file() and p.name != "reproducibility.json")
    human = load(OUT / "human-annotations.json")
    repro = {"input_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in source_files},
             "artifact_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in artifact_files},
             "semantic_pairs_expected": 960, "semantic_rows_counted": sum(r["pairs"] for r in semantic),
             "semantic_metric_groups": len(semantic), "human_calibration_pairs": 24,
             "human_annotations_by_pair_id_in_frozen_order": len(human),
             "luna_full_status": semantic_status, "luna_effective_pairs": load(OUT / "luna-full-metrics.json").get("effective_pairs"),
             "frozen_48_pair_validation_sample_human_annotated": False,
             "source_frozen_artifacts_modified": False}
    (OUT / "reproducibility.json").write_text(json.dumps(repro, ensure_ascii=False, indent=2)+"\n")


def agreements_text(version):
    a=load(OUT/"human-judge-agreement.json")[version]
    return f"{a['exact_matches']}/24 | {pct(a['observed_agreement'])} | {a['cohen_kappa']:.4f}"


if __name__ == "__main__": main()
