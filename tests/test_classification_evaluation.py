import yaml
import pytest
from sqlalchemy import select

from corpus_fixture import build
from public_grants.application import ApplicationService
from public_grants.classification.evaluation import ClassificationEvaluation
from public_grants.classification.service import FIELDS
from public_grants.persistence.models import Grant, GrantClassification, ModelConfiguration


def test_experimental_characterizations_coexist_and_resume_without_operational_changes(tmp_path, monkeypatch):
    pipeline, engine = build(tmp_path)
    pipeline.acquire()
    pipeline.sync()
    app = ApplicationService(pipeline.config, pipeline.manifest, pipeline.sessions, pipeline=pipeline)
    selection = tmp_path / "selection.yaml"
    selection.write_text(yaml.safe_dump({"id": "test-eval", "selection": {"sedia": [], "bdns": {"estatal": ["B-1"], "autonomica": [], "local": []}}}), encoding="utf-8")
    evaluation = ClassificationEvaluation(app, selection)
    before = app.knowledge.get_grant("bdns", "B-1")["characterization"]
    calls = []

    def fake_classify(context, model, provider, **kwargs):
        calls.append(model)
        if model == "failing-model":
            return {"status": "failed", "error": {"type": "offline", "message": "simulated"}, "raw_response": ""}
        identity = {"name": model, "digest": "fixture-digest"} if not model.startswith("gpt-") else {"name": model, "cli_version": "codex-cli test"}
        return {"status": "completed", "characterization": {
            "summary": model, "topics": [], "sectors": [], "activities": [], "target_entities": [],
            "geographic_scope": [], "participation_mode": "unknown", "funding_type": "unknown",
        }, "effective_model": identity, "input_tokens": 10, "output_tokens": 5, "latency_ms": 2}

    monkeypatch.setattr("public_grants.classification.evaluation.classify_context", fake_classify)
    monkeypatch.setattr("public_grants.llm.runtime.ModelRuntime.provider_for_model", lambda self, model, **kwargs: object())
    preparations = []
    def prepare_model(self, provider, model, **kwargs):
        preparations.append(model)
        return {"processor": "100% GPU"}
    monkeypatch.setattr("public_grants.llm.runtime.ModelRuntime.prepare_model", prepare_model)
    monkeypatch.setattr("public_grants.classification.evaluation.ClassificationEvaluation._preflight_identity", staticmethod(lambda provider, provider_name, model: {"name": model, "digest": "fixture-digest"} if provider_name == "ollama" else {"name": model, "cli_version": "codex-cli test"}))
    initial = evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"])
    evaluation.run(model="gpt-6-astra", grant_ids=["B-1"], reasoning_effort="high")
    resumed = evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"])
    assert resumed["results"][0]["status"] == "reused"
    assert resumed["results"][0]["inference_id"] == initial["results"][0]["inference_id"]
    original_prompt = __import__("public_grants.classification.evaluation", fromlist=["classification_prompt"]).classification_prompt
    monkeypatch.setattr("public_grants.classification.evaluation.classification_prompt", lambda context: (original_prompt(context)[0] + " prompt revision", original_prompt(context)[1]))
    prompt_revision = evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"])
    assert prompt_revision["results"][0]["status"] == "complete"
    monkeypatch.setattr("public_grants.classification.evaluation.classification_prompt", original_prompt)
    changed_limits = evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"], max_tokens=1100)
    assert changed_limits["results"][0]["status"] == "complete"
    assert prompt_revision["results"][0]["prompt_fingerprint"] != initial["results"][0]["prompt_fingerprint"]
    assert prompt_revision["results"][0]["configuration_fingerprint"] == initial["results"][0]["configuration_fingerprint"]
    assert changed_limits["results"][0]["configuration_fingerprint"] != initial["results"][0]["configuration_fingerprint"]
    failed = evaluation.run(model="failing-model", grant_ids=["B-1"])
    assert failed["results"][0]["status"] == "failed"
    skipped = evaluation.run(model="failing-model", grant_ids=["B-1"])
    assert skipped["results"][0]["status"] == "failed_retry_requires_flag"
    evaluation.run(model="failing-model", grant_ids=["B-1"], retry_failed=True)
    assert preparations.count("qwen3.5:9b") == 4
    assert preparations.count("failing-model") == 3
    assert calls == ["qwen3.5:9b", "gpt-6-astra", "qwen3.5:9b", "qwen3.5:9b", "failing-model", "failing-model"]
    with app.sessions() as session:
        grant = session.scalar(select(Grant).where(Grant.official_id == "B-1"))
        rows = list(session.scalars(select(GrantClassification).where(GrantClassification.grant_id == grant.id)))
        assert len(rows) == 7  # Operativa y resultados experimentales independientes.
        assert len({row.inference_id for row in rows}) == 7
        assert sum(row.status == "failed" for row in rows) == 2
        assert sum(not row.active for row in session.scalars(select(ModelConfiguration))) >= 2
    assert app.knowledge.get_grant("bdns", "B-1")["characterization"] == before
    exported = tmp_path / "export.json"
    with pytest.raises(ValueError, match="incompleta o ambigua"):
        evaluation.export(exported)
    status = evaluation.status(experiment_id="test-eval", model="gpt-6-astra", run_id="eval-001")
    assert len(status) == 1 and status[0]["effective_model_identity"]["cli_version"] == "codex-cli test"
    filtered = evaluation.export(
        tmp_path / "filtered.json",
        experiment_id="test-eval",
        model="gpt-6-astra",
        configuration_fingerprint=status[0]["configuration_fingerprint"],
        run_id="eval-001",
    )
    assert filtered["exported"] == 1 and not any(filtered["issues"].values())
    engine.dispose()


def test_review_sample_is_reproducible_balanced_and_contains_abstentions(tmp_path):
    rows = []
    for index in range(20):
        source = "sedia" if index < 10 else "bdns"
        result = {
            "summary": "summary" if index % 2 else "",
            "topics": ["topic"] if index % 2 else [],
            "sectors": ["sector"] if index % 2 else [],
            "activities": ["activity"] if index % 2 else [],
            "target_entities": ["entity"] if index % 2 else [],
            "geographic_scope": ["EU"] if index % 2 else [],
            "participation_mode": "individual" if index % 2 else "unknown",
            "funding_type": "grant" if index % 2 else "unknown",
        }
        rows.append({
            "classification_id": f"class-{index}", "inference_id": f"infer-{index}",
            "source": source, "identifier": f"{source}-{index}", "title": f"Grant {index}",
            "experiment_id": "test-eval", "result": result,
            "context": {"title": f"Grant {index}", "description": "exact model context"},
        })
    path = tmp_path / "review.xlsx"
    first = ClassificationEvaluation._export_review_xlsx(rows, path, seed=1234)
    second_path = tmp_path / "review-again.xlsx"
    second = ClassificationEvaluation._export_review_xlsx(rows, second_path, seed=1234)
    assert first["annotations"] == 40
    assert first["by_source"] == {"sedia": 20, "bdns": 20}
    from contextlib import closing

    from openpyxl import load_workbook

    with closing(load_workbook(path, read_only=True)) as workbook:
        values = list(workbook["Revisión humana"].iter_rows(values_only=True))
    with closing(load_workbook(second_path, read_only=True)) as workbook:
        other_values = list(workbook["Revisión humana"].iter_rows(values_only=True))
    assert len(values) == 41
    assert [row[0] for row in values[1:]] == [row[0] for row in other_values[1:]]
    assert {field: sum(row[4] == field for row in values[1:]) for field in FIELDS} == {field: 5 for field in FIELDS}
    assert all(row[9] == "pendiente" for row in values[1:])
    assert {row[4] for row in values[1:]} == set(FIELDS)
    assert all("exact model context" in row[6] for row in values[1:])


def test_context_modes_coexist_and_rag_records_selected_evidence(tmp_path, monkeypatch):
    pipeline, engine = build(tmp_path)
    pipeline.acquire()
    pipeline.sync()
    app = ApplicationService(pipeline.config, pipeline.manifest, pipeline.sessions, pipeline=pipeline)
    app.ensure_embedding_provider = lambda: pipeline.embedding_provider
    selection = tmp_path / "selection.yaml"
    selection.write_text(yaml.safe_dump({"id": "mode-test", "context_budget": {"safety_factor": 1.5, "safety_margin_tokens": 512, "estimation_strategy_version": "estimated-input-scale-v1"}, "selection": {"sedia": [], "bdns": {"estatal": ["B-1"], "autonomica": [], "local": []}}}), encoding="utf-8")
    evaluation = ClassificationEvaluation(app, selection)
    monkeypatch.setattr("public_grants.llm.runtime.ModelRuntime.provider_for_model", lambda self, model, **kwargs: object())
    monkeypatch.setattr("public_grants.llm.runtime.ModelRuntime.prepare_model", lambda self, provider, model, **kwargs: {"gpu": "100%"})
    monkeypatch.setattr("public_grants.classification.evaluation.ClassificationEvaluation._preflight_identity", staticmethod(lambda provider, provider_name, model: {"name": model, "digest": "fixture"}))
    received_contexts = []
    def fake_classify(context, model, provider, **kwargs):
        received_contexts.append(context)
        from public_grants.classification.service import OUTPUT_SCHEMA, classification_prompt
        from public_grants.llm import GenerationRequest, generation_preflight
        system, user = classification_prompt(context)
        preflight = generation_preflight(GenerationRequest(
            model=model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            json_schema=OUTPUT_SCHEMA, context_window=kwargs["context_window"], max_tokens=kwargs["max_tokens"],
        ), safety_factor=kwargs["safety_factor"], safety_margin=kwargs["safety_margin_tokens"])
        return {
            "status": "completed", "characterization": {"summary": "ok", "topics": [], "sectors": [], "activities": [], "target_entities": [], "geographic_scope": [], "participation_mode": "unknown", "funding_type": "unknown"},
            "effective_model": {"name": model, "digest": "fixture"}, "input_tokens": 9, "output_tokens": 2,
            "preflight": preflight, "finish_reason": "stop",
        }
    monkeypatch.setattr("public_grants.classification.evaluation.classify_context", fake_classify)
    metadata = evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"], context_mode="metadata")
    rag = evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"], context_mode="rag")
    assert metadata["results"][0]["context_fingerprint"] != rag["results"][0]["context_fingerprint"]
    resumed = evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"], context_mode="rag")
    assert resumed["results"][0]["status"] == "reused"
    assert resumed["results"][0]["inference_id"] == rag["results"][0]["inference_id"]
    rows = evaluation.status(experiment_id="mode-test", context_mode="rag")
    assert len(rows) == 1 and rows[0]["attempt"]["context_trace"]["mode"] == "rag"
    trace = rows[0]["attempt"]["context_trace"]
    assert trace["retrieval_latency_ms"] >= 0
    assert trace["selected_count"] >= 1
    assert trace["safety_factor"] == 1.5
    assert rows[0]["attempt"]["preflight"]["safety_factor"] == 1.5
    assert rows[0]["attempt"]["finish_reason"] == "stop"
    assert all(item["reference"].get("reference_id") for item in trace["document_state"])
    exported = evaluation.export(tmp_path / "rag.json", experiment_id="mode-test", model="qwen3.5:9b", context_mode="rag", identifiers=["B-1"])
    assert exported["exported"] == 1
    payload = __import__("json").loads((tmp_path / "rag.json").read_text(encoding="utf-8"))
    assert payload["items"][0]["inference_trace"]["finish_reason"] == "stop"

    frozen_reference = tmp_path / "frozen-reference.json"
    evaluation.export(
        frozen_reference,
        experiment_id="mode-test",
        model="qwen3.5:9b",
        context_mode="rag",
        identifiers=["B-1"],
    )
    frozen_context = rows[0]["attempt"]["context"]
    frozen_fingerprint = rows[0]["context_fingerprint"]
    monkeypatch.setattr(
        "public_grants.classification.evaluation.build_classification_context",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("RAG no debe reconstruirse")),
    )
    frozen_run = evaluation.run(
        model="qwen3.5:4b",
        grant_ids=["B-1"],
        context_mode="rag",
        context_reference=str(frozen_reference),
        run_id="frozen-test",
    )
    assert frozen_run["results"][0]["context_fingerprint"] == frozen_fingerprint
    assert received_contexts[-1] == frozen_context
    frozen_status = evaluation.status(
        experiment_id="mode-test", model="qwen3.5:4b", run_id="frozen-test", context_mode="rag"
    )
    trace = frozen_status[0]["attempt"]
    assert trace["frozen_context_reference"]["context_fingerprint"] == frozen_fingerprint
    assert trace["context_trace"] == rows[0]["attempt"]["context_trace"]
    engine.dispose()
