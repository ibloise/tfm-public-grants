import json
from pathlib import Path

import evaluate_eval007 as eval7
import run_eval006 as eval6


def test_phase_fingerprints_allow_a_then_c_resume(tmp_path):
    input_dir = tmp_path / "inputs"
    input_dir.mkdir()
    config = tmp_path / "application.yaml"
    config.write_text("database: data.sqlite\n", encoding="utf-8")
    common = {
        "input_dir": input_dir,
        "scenarios": set(),
        "frozen_files": {"frozen.json": "abc"},
        "config_path": config,
    }
    phase_a = eval6.run_fingerprint(blocks=["R", "E", "M"], configs=["A"], **common)
    phase_c = eval6.run_fingerprint(blocks=["R", "E"], configs=["C"], **common)
    assert phase_a == phase_c
    eval6.validate_resume({"run_fingerprint": phase_a}, phase_c)


def test_invalid_inventory_attempt_does_not_replace_valid_result():
    rows = [
        {"scenario_id": "E01", "configuration_id": "A", "attempt": 1,
         "status": "partial", "result": {"status": "partial", "findings": ["usable"]}},
        {"scenario_id": "E01", "configuration_id": "A", "attempt": 2,
         "status": "interrupted", "result": {"status": "interrupted", "findings": ["incomplete"]}},
        {"scenario_id": "E01", "configuration_id": "A", "attempt": 3,
         "status": "provider_error", "error": "offline"},
    ]
    effective = eval7.effective_attempts(
        rows, ("scenario_id", "configuration_id"),
        lambda row: row.get("status") in {"completed", "partial"}
        and isinstance(row.get("result"), dict)
        and row["result"].get("status") in {"completed", "partial"},
    )
    assert len(effective) == 1
    assert effective[0]["attempt"] == 1
    assert effective[0]["result"]["findings"] == ["usable"]


def test_discovery_uses_historical_rows_with_explicit_provenance(tmp_path, monkeypatch):
    current = tmp_path / "new"
    history = tmp_path / "reports" / "eval-006"
    current.mkdir()
    history.mkdir(parents=True)
    (current / "execution-manifest.json").write_text(
        json.dumps({"planned_blocks": ["R", "E", "M"]}), encoding="utf-8"
    )
    (history / "discovery-results.jsonl").write_text(
        json.dumps({"scenario_id": "D01", "status": "completed", "results": []}) + "\n",
        encoding="utf-8",
    )
    (history / "reproducibility.json").write_text(
        json.dumps({"code_commit": "historic-commit"}), encoding="utf-8"
    )
    monkeypatch.setattr(eval7, "EVAL006_INPUT", current)
    monkeypatch.setattr(eval7, "ROOT", tmp_path)
    rows, provenance = eval7.discovery_rows()
    assert len(rows) == 1
    assert provenance["kind"] == "historical_reuse"
    assert provenance["commit"] == "historic-commit"
    assert rows[0]["_provenance"] == provenance


def test_human_review_json_is_blinded_and_imports_only_confirmed(tmp_path, monkeypatch):
    monkeypatch.setattr(eval7, "OUT", tmp_path)
    monkeypatch.setattr(eval7, "EVAL006_INPUT", tmp_path / "eval006-empty")
    units = eval7.build_human_review_json()
    review_path = tmp_path / "human-review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    blind = json.loads((tmp_path / "human-review-blind-key.json").read_text(encoding="utf-8"))
    serialized = review_path.read_text(encoding="utf-8").casefold()
    assert len(units) == 12
    assert len({(x["block"], x["scenario_id"], x["turn"]) for x in units}) == 7
    assert all(x["candidate_answer"] is None for x in units)
    assert all(x["human_review"]["confirmed"] is False for x in units)
    assert "qwen" not in serialized and "gpt-6" not in serialized and "automatic_judgment" not in serialized
    assert len(blind["units"]) == 12
    eval7.import_human_ratings(review_path)
    assert (tmp_path / "human-ratings.jsonl").read_text(encoding="utf-8") == ""
