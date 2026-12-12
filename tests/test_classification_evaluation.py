import yaml
from sqlalchemy import select

from corpus_fixture import build
from public_grants.application import ApplicationService
from public_grants.classification.evaluation import ClassificationEvaluation
from public_grants.persistence.models import Grant, GrantClassification, ModelConfiguration


def test_experimental_characterizations_coexist_and_resume_without_operational_changes(tmp_path, monkeypatch):
    pipeline, engine = build(tmp_path)
    pipeline.acquire()
    pipeline.sync()
    app = ApplicationService(pipeline.config, pipeline.manifest, pipeline.sessions, pipeline=pipeline)
    selection = tmp_path / "selection.yaml"
    selection.write_text(yaml.safe_dump({"id": "test-eval", "selection": {"sedia": ["S-1"], "bdns": {"estatal": ["B-1"], "autonomica": [], "local": []}}}), encoding="utf-8")
    evaluation = ClassificationEvaluation(app, selection)
    before = app.knowledge.get_grant("bdns", "B-1")["characterization"]
    calls = []

    def fake_classify(context, model, provider, **kwargs):
        calls.append(model)
        if model == "failing-model":
            return {"status": "failed", "error": {"type": "offline", "message": "simulated"}, "raw_response": ""}
        return {"status": "completed", "characterization": {
            "summary": model, "topics": [], "sectors": [], "activities": [], "target_entities": [],
            "geographic_scope": [], "participation_mode": "unknown", "funding_type": "unknown",
        }, "effective_model": {"name": model}, "input_tokens": 10, "output_tokens": 5, "latency_ms": 2}

    monkeypatch.setattr("public_grants.classification.evaluation.classify_context", fake_classify)
    monkeypatch.setattr("public_grants.classification.evaluation.ClassificationEvaluation._prepare_local_model", staticmethod(lambda *args: None))
    evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"])
    evaluation.run(model="gpt-6-astra", grant_ids=["B-1"], reasoning_effort="high")
    evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"])
    evaluation.run(model="qwen3.5:9b", grant_ids=["B-1"], max_tokens=1100)
    failed = evaluation.run(model="failing-model", grant_ids=["B-1"])
    assert failed["results"][0]["status"] == "failed"
    skipped = evaluation.run(model="failing-model", grant_ids=["B-1"])
    assert skipped["results"][0]["status"] == "failed_retry_requires_flag"
    evaluation.run(model="failing-model", grant_ids=["B-1"], retry_failed=True)
    assert calls == ["qwen3.5:9b", "gpt-6-astra", "qwen3.5:9b", "failing-model", "failing-model"]
    with app.sessions() as session:
        grant = session.scalar(select(Grant).where(Grant.official_id == "B-1"))
        rows = list(session.scalars(select(GrantClassification).where(GrantClassification.grant_id == grant.id)))
        assert len(rows) == 6  # Operativa y resultados experimentales independientes.
        assert len({row.inference_id for row in rows}) == 6
        assert sum(row.status == "failed" for row in rows) == 2
        assert sum(not row.active for row in session.scalars(select(ModelConfiguration))) >= 2
    assert app.knowledge.get_grant("bdns", "B-1")["characterization"] == before
    exported = tmp_path / "export.json"
    assert evaluation.export(exported)["exported"] == 3
    engine.dispose()
