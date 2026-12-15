import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("eval006_runner", ROOT / "scripts/run_eval006.py")
eval006 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eval006)


def test_eval006_resume_fingerprint_rejects_changed_inputs(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    for name in (
        "scenarios.jsonl", "reference-answers.jsonl", "experiment-configurations.json",
        "characterization-manifest.json",
    ):
        (inputs / name).write_text(name, encoding="utf-8")
    config = tmp_path / "application.yaml"
    config.write_text("version: 1", encoding="utf-8")
    kwargs = dict(input_dir=inputs, blocks=["E"], configs=["A"], scenarios=[],
        frozen_files={"fixture": "sha256"}, config_path=config)
    fingerprint = eval006.run_fingerprint(**kwargs)
    eval006.validate_resume({"run_fingerprint": fingerprint}, fingerprint)
    (inputs / "scenarios.jsonl").write_text("changed", encoding="utf-8")
    changed = eval006.run_fingerprint(**kwargs)
    with pytest.raises(ValueError, match="Fingerprint incompatible"):
        eval006.validate_resume({"run_fingerprint": fingerprint}, changed)


def test_eval006_classifies_failures_and_suspension_is_resumable(tmp_path):
    assert eval006.failure_category("ConnectError: connection refused") == "infrastructure"
    assert eval006.failure_category("SchemaValidationError: invalid schema") == "contract"
    assert eval006.failure_category("provider returned an error") == "provider"
    status = {"run_fingerprint": "same", "entries": {}}
    eval006.suspend_execution(status, block="E", configuration_id="A", scenario_id="E01",
        error="Ollama timeout")
    assert status["state"] == "suspended"
    assert status["suspension"]["failure_category"] == "infrastructure"
    eval006.validate_resume(status, "same")


def test_eval006_refuses_to_overwrite_unidentified_output_artifacts(tmp_path):
    output=tmp_path/"output"
    output.mkdir()
    status_path=output/"execution-status.json"
    (output/"historical.json").write_text("{}",encoding="utf-8")
    with pytest.raises(ValueError,match="no está vacío"):
        eval006.validate_output_directory(output,status_path,resume=False)
    (output/"historical.json").unlink()
    (output/".runner.lock").touch()
    eval006.validate_output_directory(output,status_path,resume=False)


def test_eval006_checks_sqlite_and_allows_isolated_output_directory(tmp_path):
    engine = create_engine("sqlite://")
    try:
        config = SimpleNamespace(embedding=SimpleNamespace(device="cpu"))
        runtime = SimpleNamespace()
        result = eval006.preflight_runtime(runtime, config, [], sqlite_engine=engine)
        assert result["sqlite"] == "available"
        assert result["roles"] == {}
    finally:
        engine.dispose()


def test_eval007_cli_exposes_independent_eval006_input_and_output_dirs():
    import subprocess

    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/evaluate_eval007.py"), "--help"],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0
    assert "--eval006-input-dir" in result.stdout
    assert "--output-dir" in result.stdout


def test_eval006_status_uses_separate_output_directory_without_touching_default(tmp_path):
    import subprocess

    output = tmp_path / "isolated-eval006"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/run_eval006.py"), "--status", "--output-dir", str(output)],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"state": "not_started"}
    assert not output.exists()
