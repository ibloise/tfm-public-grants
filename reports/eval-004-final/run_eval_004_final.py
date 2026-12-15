from __future__ import annotations

import csv
import json
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "reports/eval-004-final"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / "src"))

RATINGS = ["correcto", "parcialmente_correcto", "incorrecto", "indeterminado"]
HUMAN = [
    "correcto", "indeterminado", "correcto", "correcto", "correcto", "parcialmente_correcto",
    "incorrecto", "correcto", "parcialmente_correcto", "correcto", "parcialmente_correcto",
    "parcialmente_correcto", "correcto", "correcto", "parcialmente_correcto", "incorrecto",
    "parcialmente_correcto", "correcto", "incorrecto", "correcto", "parcialmente_correcto",
    "correcto", "correcto", "parcialmente_correcto",
]
OBS = {7: "El valor de referencia es más rico y detallado.", 9: "Mejor la referencia.",
       11: "La referencia es más rica.", 12: "La referencia está más enriquecida."}
LIST_FIELDS = {"topics", "sectors", "activities", "target_entities", "geographic_scope"}


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def norm(value):
    text = unicodedata.normalize("NFKD", str(value).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"[\w]+", text, flags=re.UNICODE))


def kappa(confusion):
    n = sum(sum(row.values()) for row in confusion.values())
    if not n:
        return None
    po = sum(confusion[c][c] for c in RATINGS) / n
    human_margins = {c: sum(confusion[c].values()) for c in RATINGS}
    judge_margins = {c: sum(confusion[h][c] for h in RATINGS) for c in RATINGS}
    pe = sum(human_margins[c] * judge_margins[c] for c in RATINGS) / (n * n)
    return {"n": n, "observed_agreement": po, "observed_agreement_percent": 100 * po,
            "expected_agreement": pe, "cohen_kappa": (po - pe) / (1 - pe) if pe != 1 else None}


def assignments(matrix):
    # Hungarian algorithm via scipy already used by the project environment.
    from scipy.optimize import linear_sum_assignment
    if not matrix.size:
        return []
    rows, cols = linear_sum_assignment(-matrix)
    return list(zip(rows.tolist(), cols.tolist()))


def main():
    sample = load_json(ROOT / "reports/eval-004a/calibration-sample.json")
    if len(sample) != len(HUMAN):
        raise ValueError("La muestra de calibración no contiene 24 filas")
    human_rows = []
    for i, (row, rating) in enumerate(zip(sample, HUMAN), 1):
        human_rows.append({"case": i, "pair_id": row["pair_id"], "model": row["model"],
                           "identifier": row["identifier"], "field": row["field"],
                           "human_rating": rating, "observation": OBS.get(i)})
    (OUT / "human-annotations.json").write_text(json.dumps(human_rows, ensure_ascii=False, indent=2) + "\n")

    old_attempts = jsonl(ROOT / "reports/eval-004a/calibration-judge-results.jsonl")
    fix_effective = jsonl(ROOT / "reports/eval-004a-fix/calibration-effective-results.jsonl")
    judge_by_version = {"V1": {}, "V2": {}}
    for attempt in old_attempts:
        if attempt.get("status") != "complete" or attempt.get("judge_model") != "gpt-6-astra" or attempt.get("schema_version") != "semantic-judge-v1":
            continue
        # Groups carry fields in requested order; map each result by matching field.
        requested = attempt.get("requested_fields", [])
        judgments = {j.get("field"): j for j in attempt.get("judgments", [])}
        for pid, field in zip(attempt.get("pair_ids", []), requested):
            if field in judgments:
                judge_by_version["V1"][pid] = judgments[field]["rating"]
    for result in fix_effective:
        if result.get("judge_model") == "gpt-6-astra" and result.get("schema_version") == "semantic-judge-v2-full-context-completeness":
            judge_by_version["V2"][result["pair_id"]] = result["judgment"]["rating"]
    human_by_id = {r["pair_id"]: r["human_rating"] for r in human_rows}
    agreements = {}
    for version, values in judge_by_version.items():
        cm = {h: {p: 0 for p in RATINGS} for h in RATINGS}
        for pid, hr in human_by_id.items():
            if pid in values:
                cm[hr][values[pid]] += 1
        m = kappa(cm)
        m["exact_matches"] = sum(cm[c][c] for c in RATINGS)
        m["confusion_matrix_human_rows_judge_columns"] = cm
        m["missing_pair_ids"] = sorted(set(human_by_id) - set(values))
        agreements[version] = m
    (OUT / "human-judge-agreement.json").write_text(json.dumps(agreements, ensure_ascii=False, indent=2) + "\n")

    predictions = jsonl(ROOT / "reports/eval-003/predictions.jsonl")
    rows = [r for r in predictions if r["field"] == "summary" or r["field"] in LIST_FIELDS]
    if len(rows) != 960:
        raise ValueError(f"Esperados 960 pares semánticos; recibidos {len(rows)}")
    from public_grants.retrieval.embeddings import SentenceTransformerProvider
    provider = SentenceTransformerProvider("intfloat/multilingual-e5-small", revision="d2648e288f5fe1641aeab663a7fa6d1f0d1daff2", device="cpu", batch_size=64, allow_download=False)
    info = provider.describe()

    # Batch unique non-empty strings once; E5 document/query prompts are deliberately symmetric for pairwise agreement.
    texts = sorted({str(item) for r in rows for value in (r["generated_value"], r["reference_value"])
                    for item in (value if isinstance(value, list) else [value])
                    if isinstance(item, str) and item.strip()})
    vectors = provider.embed_documents(texts)
    emb = {t: vectors[i] for i, t in enumerate(texts)}

    groups = defaultdict(list)
    for r in rows:
        groups[(r["model_candidate"], r["field"], r["reference_level"])].append(r)
    output = []
    for (model, field, level), group in sorted(groups.items()):
        exact_n = both_empty = one_empty = nonempty = 0
        cosines = []
        pvals, rvals, fvals = [], [], []
        total_pred = total_ref = 0
        for r in group:
            pred, ref = r["generated_value"], r["reference_value"]
            if field == "summary":
                p = (pred or "").strip() if isinstance(pred, str) else ""
                q = (ref or "").strip() if isinstance(ref, str) else ""
                if p and q:
                    cosines.append(float(emb[p] @ emb[q]))
                elif not p and not q:
                    both_empty += 1
                else:
                    one_empty += 1
                continue
            pv = pred if isinstance(pred, list) else []
            rv = ref if isinstance(ref, list) else []
            pn = [norm(x) for x in pv if norm(x)]
            rn = [norm(x) for x in rv if norm(x)]
            if not pn and not rn:
                both_empty += 1
                continue
            if (not pn) != (not rn):
                one_empty += 1
                total_pred += len(pn); total_ref += len(rn)
                pvals.append(0.0); rvals.append(0.0); fvals.append(0.0)
                continue
            nonempty += 1
            total_pred += len(pn); total_ref += len(rn)
            exact_n += int(sorted(pn) == sorted(rn))
            sim = __import__("numpy").array([[max(0.0, float(emb[a] @ emb[b])) for b in rv if norm(b)] for a in pv if norm(a)], dtype=float)
            matched = [sim[i, j] for i, j in assignments(sim)]
            precision = sum(matched) / len(pn) if pn else 0.0
            recall = sum(matched) / len(rn) if rn else 0.0
            f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
            pvals.append(precision); rvals.append(recall); fvals.append(f1)
        n = len(group)
        output.append({"model": model, "field": field, "reference_level": level, "pairs": n,
                       "summary_cosine_mean": sum(cosines)/len(cosines) if cosines else None,
                       "summary_nonempty_pairs": len(cosines), "exact_list_match_rate_nonempty": exact_n/nonempty if nonempty else None,
                       "soft_precision_mean": sum(pvals)/len(pvals) if pvals else None,
                       "soft_recall_mean": sum(rvals)/len(rvals) if rvals else None,
                       "soft_f1_mean": sum(fvals)/len(fvals) if fvals else None,
                       "both_empty_pairs": both_empty, "one_empty_pairs": one_empty,
                       "both_nonempty_pairs": nonempty,
                       "prediction_empty_rate": sum(1 for r in group if not r["generated_value"])/n,
                       "reference_empty_rate": sum(1 for r in group if not r["reference_value"])/n,
                       "prediction_list_elements": total_pred, "reference_list_elements": total_ref,
                       "soft_metrics_denominator": "one-empty rows included as zero; both-empty excluded"})
    (OUT / "semantic-metrics.json").write_text(json.dumps({"embedding_model": info.__dict__, "metrics": output}, ensure_ascii=False, indent=2, default=str) + "\n")
    with (OUT / "semantic-metrics.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(output[0])); w.writeheader(); w.writerows(output)
    print(json.dumps({"semantic_rows": len(rows), "groups": len(output), "embedding": info.__dict__, "human_counts": dict(Counter(HUMAN)), "agreement": agreements}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
