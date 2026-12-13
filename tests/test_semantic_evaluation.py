import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from public_grants.classification.semantic_evaluation import (
    CATEGORIES, JUDGE_SCHEMA, OPEN_FIELDS, SCORES, validate_judgments,
)

ROOT = Path(__file__).resolve().parents[1]
FIX_RUNNER_PATH = ROOT / "reports/eval-004a-fix/run_eval_004a_fix.py"
spec = importlib.util.spec_from_file_location("eval004a_fix_runner", FIX_RUNNER_PATH)
FIX = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(FIX)


def judgment(field="summary", **overrides):
    row = {
        "field": field,
        "rating": "correcto",
        "reference_relation": "equivalent",
        "error_types": [],
        "reference_issue": False,
        "justification": "Sustentado en el fragmento citado.",
        "evidence_chunk_ids": ["chunk-1"],
    }
    row.update(overrides)
    return row


def test_score_is_derived_deterministically_from_rating():
    for rating, expected in SCORES.items():
        result = validate_judgments({"judgments": [judgment(rating=rating)]}, ["summary"], {"chunk-1"})
        assert result[0]["score"] == expected


def test_requested_fields_must_match_exactly_and_evidence_must_be_supplied():
    with pytest.raises(ValueError, match="distintos de solicitados"):
        validate_judgments({"judgments": [judgment()]}, ["summary", "topics"], {"chunk-1"})
    with pytest.raises(ValueError, match="no suministrados"):
        validate_judgments({"judgments": [judgment(evidence_chunk_ids=["invented"])]}, ["summary"], {"chunk-1"})


def test_duplicate_fields_and_invalid_rating_are_rejected():
    with pytest.raises(ValueError, match="duplicado"):
        validate_judgments({"judgments": [judgment(), judgment()]}, ["summary"], {"chunk-1"})
    with pytest.raises(ValueError, match="rating"):
        validate_judgments({"judgments": [judgment(rating="almost") ]}, ["summary"], {"chunk-1"})


def test_contract_has_six_open_fields_and_four_categories():
    assert len(OPEN_FIELDS) == 6
    assert CATEGORIES == ("correcto", "parcialmente_correcto", "incorrecto", "indeterminado")


def test_codex_schema_does_not_use_unsupported_unique_items_keyword():
    def walk(node):
        if isinstance(node, dict):
            assert "uniqueItems" not in node
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(JUDGE_SCHEMA)


def test_context_object_is_passed_through_without_chunk_reconstruction():
    context = {
        "metadata": {"title": "T", "source_url": "https://example.invalid/a"},
        "documents": [{
            "chunk_id": "chunk-1", "text": "Fragmento", "sections": ["A", "A.1"],
            "locator": {"source_refs": ["#/texts/1"]},
            "page_start": 4, "page_end": 5,
            "reference": {"reference_id": "doc-1", "document_label": "Bases.pdf", "document_url": "https://example.invalid/bases"},
            "custom_provenance": {"capture_id": "capture-1"},
        }],
        "additional_context_metadata": {"opaque": [1, 2]},
    }
    from public_grants.classification.semantic_evaluation import judge_messages

    messages = judge_messages(identifier="id-1", title="T", context=context,
                              reference={"summary": "R"}, candidate={"summary": "C"}, fields=["summary"])
    user = json.loads(messages[1]["content"])
    assert user["documentary_context"] == context
    assert user["documentary_context"]["documents"][0]["reference"]["document_url"] == "https://example.invalid/bases"


def test_contract_rejects_missing_extra_bad_types_and_empty_justification():
    valid = judgment()
    missing = dict(valid); del missing["reference_issue"]
    with pytest.raises(ValueError, match="todos y únicamente"):
        validate_judgments({"judgments": [missing]}, ["summary"], {"chunk-1"})
    extra = dict(valid, unexpected=True)
    with pytest.raises(ValueError, match="todos y únicamente"):
        validate_judgments({"judgments": [extra]}, ["summary"], {"chunk-1"})
    with pytest.raises(ValueError, match="booleano"):
        validate_judgments({"judgments": [judgment(reference_issue="false")]}, ["summary"], {"chunk-1"})
    with pytest.raises(ValueError, match="no vacío"):
        validate_judgments({"judgments": [judgment(justification=" ")]}, ["summary"], {"chunk-1"})


def _expected_call():
    group = [
        {"pair_id": "p1", "field": "summary", "model": "candidate-a", "identifier": "grant-1", "source": "bdns", "level": "gold", "reference": "r1", "candidate": "c1", "context_fingerprint": "ctx", "chunks": ["chunk-1"]},
        {"pair_id": "p2", "field": "topics", "model": "candidate-a", "identifier": "grant-1", "source": "bdns", "level": "silver", "reference": ["r2"], "candidate": ["c2"], "context_fingerprint": "ctx", "chunks": ["chunk-1"]},
    ]
    expected = {
        "call_key": "call", "pair_ids": ["p1", "p2"], "requested_fields": ["summary", "topics"],
        "input_fingerprint": "input", "context_fingerprint": "ctx", "context_object_fingerprint": "object",
        "prompt_fingerprint": "prompt", "configuration_fingerprint": "config",
        "schema_version": "semantic-judge-v2-full-context-completeness", "provider": "codex_cli",
        "judge_model": "gpt-6-astra", "reasoning_effort": "high",
        "generation_parameters": {"timeout": 300}, "valid_chunk_ids": {"chunk-1"}, "group": group,
    }
    sample_by_id = {row["pair_id"]: row for row in group}
    judgments = [dict(judgment("summary"), pair_id="p1"), dict(judgment("topics"), pair_id="p2")]
    attempt = {key: value for key, value in expected.items() if key != "group" and key != "valid_chunk_ids"}
    attempt.update({"evaluation_run_id": "run-1", "status": "complete", "judgments": judgments,
                    "latency_ms": 125, "input_tokens": 30, "output_tokens": 4, "reasoning_tokens": 2})
    return expected, sample_by_id, attempt


def test_resolver_uses_one_complete_group_call_and_ignores_later_failure_or_incompatible_success():
    expected, sample_by_id, complete = _expected_call()
    failed_later = dict(complete, evaluation_run_id="run-2", status="error", judgments=None, error={"type": "timeout"})
    failed_but_mislabeled_complete = dict(complete, evaluation_run_id="run-2b", error={"type": "provider_error"})
    incompatible_later = dict(complete, evaluation_run_id="run-3", configuration_fingerprint="old-config")
    effective = FIX.resolve_current_results([complete, failed_later, failed_but_mislabeled_complete, incompatible_later], {"call": expected}, sample_by_id)
    assert [row["pair_id"] for row in effective] == ["p1", "p2"]
    assert {row["call_id"] for row in effective} == {"run-1"}
    summary = FIX.summarize(effective, [complete, failed_later, failed_but_mislabeled_complete, incompatible_later], [complete])
    assert summary["effective_unique_calls"] == 1
    assert summary["effective_input_tokens"] == 30
    assert summary["all_attempt_count"] == 4
    assert summary["all_attempt_status_counts"] == {"complete": 3, "error": 1}


def test_result_reuse_requires_all_input_and_configuration_fingerprints():
    expected, sample_by_id, complete = _expected_call()
    incompatible = []
    for key, bad in (
        ("input_fingerprint", "other-input"),
        ("context_fingerprint", "other-context"),
        ("context_object_fingerprint", "other-context-object"),
        ("prompt_fingerprint", "other-prompt"),
        ("configuration_fingerprint", "other-config"),
        ("schema_version", "old-schema"),
        ("provider", "other-provider"),
        ("judge_model", "other-judge"),
        ("reasoning_effort", "low"),
        ("generation_parameters", {"timeout": 1}),
        ("requested_fields", ["summary"]),
        ("pair_ids", ["p1"]),
    ):
        incompatible.append(dict(complete, evaluation_run_id=f"bad-{key}", **{key: bad}))
    resolved = FIX.resolve_current_results(incompatible, {"call": expected}, sample_by_id)
    assert resolved == []


def test_frozen_samples_and_review_workbooks_are_loaded_and_never_rewritten():
    paths = [FIX.HIST / name for name in (*FIX.SAMPLE_FILES, *FIX.XLSX_FILES)]
    before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    _refs, calibration, validation, _manifest, _hashes, _sources = FIX.load_frozen_inputs()
    after = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    assert len(calibration) == 24
    assert len(validation) == 48
    assert before == after


def test_historical_runner_validates_frozen_artifacts_then_aborts_without_overwriting():
    paths = [FIX.HIST / name for name in (*FIX.SAMPLE_FILES, *FIX.XLSX_FILES)]
    before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    legacy_path = ROOT / "reports/eval-004a/run_eval_004a.py"
    legacy_spec = importlib.util.spec_from_file_location("eval004a_legacy_guard_test", legacy_path)
    legacy = importlib.util.module_from_spec(legacy_spec)
    assert legacy_spec and legacy_spec.loader
    legacy_spec.loader.exec_module(legacy)
    with pytest.raises(RuntimeError, match="validados y preservados"):
        legacy.main()
    after = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    assert before == after


def test_call_attempt_aggregates_count_a_grouped_provider_call_once():
    attempt = {
        "evaluation_run_id": "one-call-for-two-fields", "status": "complete",
        "latency_ms": 125, "input_tokens": 30, "output_tokens": 4, "reasoning_tokens": 2,
    }
    totals = FIX.aggregate_attempts([attempt])
    assert totals == {
        "unique_call_attempts": 1,
        "status_counts": {"complete": 1},
        "latency_ms": 125,
        "input_tokens": 30,
        "output_tokens": 4,
        "reasoning_tokens": 2,
    }
    with pytest.raises(ValueError, match="IDs de llamada únicos"):
        FIX.aggregate_attempts([attempt, attempt])
