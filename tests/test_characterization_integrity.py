"""Coherencia de la caracterización y de su inferencia en el catálogo."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from corpus_fixture import build
from public_grants.persistence.models import Grant, GrantClassification, ModelInference


@pytest.fixture
def catalog(tmp_path):
    pipeline, engine = build(tmp_path)
    try:
        pipeline.acquire()
        yield pipeline
    finally:
        engine.dispose()


def _add_characterization(session, grant_id, key, *, model="synthetic@revision",
                           effective_model=None, inference_status="complete", year=2025):
    inference = ModelInference(
        id=key, requested_model="synthetic", effective_model=effective_model or model,
        status=inference_status, attempts=[{"context_mode": "rag"}],
    )
    session.add(inference)
    session.flush()
    row = GrantClassification(
        id=key, grant_id=grant_id, model_id=model, prompt_version="classification-v2",
        result={"summary": key}, inference_id=inference.id, context_fingerprint="context",
        configuration_fingerprint="configuration",
        created_at=datetime(year, 1, 1, tzinfo=timezone.utc),
    )
    session.add(row)
    session.flush()
    return row


@pytest.mark.parametrize("with_context", [False, True])
def test_rag_catalog_uses_older_valid_inference_over_newer_inconsistent_rows(catalog, with_context):
    catalog.config.classification_context.mode = "rag"
    with catalog.sessions.begin() as session:
        grant = session.scalar(select(Grant).where(Grant.official_id == "B-1"))
        good = _add_characterization(session, grant.id, "valid")
        _add_characterization(session, grant.id, "failed", inference_status="failed", year=2026)
        _add_characterization(session, grant.id, "wrong-effective", effective_model="different", year=2027)
        _add_characterization(session, grant.id, "similar-name", model="synthetic-extra", year=2028)
        _add_characterization(session, grant.id, "missing", year=2029).inference_id = None
        session.flush()

        filters = {"context_fingerprint": "context", "configuration_fingerprint": "configuration"} if with_context else {}
        result = catalog.retrieval.current_characterization(session, grant, **filters)

        assert result.id == good.id


@pytest.mark.parametrize(
    ("bad_field", "bad_value", "message"),
    [
        ("id", "missing", "manifiesto congelado"),
        ("grant_id", "other", "manifiesto congelado"),
        ("status", "error", "manifiesto congelado"),
        ("context_fingerprint", "obsolete", "manifiesto congelado"),
        ("model_id", "another@revision", "manifiesto congelado"),
        ("prompt_version", "obsolete", "manifiesto congelado"),
        ("classifier_version", "obsolete", "manifiesto congelado"),
        ("inference_id", None, "no está íntegra"),
        ("inference_status", "failed", "no está íntegra"),
        ("effective_model", "another@revision", "no está íntegra"),
    ],
)
def test_frozen_characterization_rejects_mismatch_and_accepts_repaired_snapshot(
    catalog, monkeypatch, bad_field, bad_value, message
):
    with catalog.sessions.begin() as session:
        grants = {grant.official_id: grant for grant in session.scalars(select(Grant))}
        grant = grants["B-1"]
        row = _add_characterization(session, grant.id, "frozen")
        fields = ("id", "context_fingerprint", "model_id", "prompt_version", "classifier_version")
        expected = {field: getattr(row, field) for field in fields}
        catalog.retrieval.selected_characterization_ids = {grant.id: expected}

        with monkeypatch.context() as patch:
            if bad_field in expected:
                patch.setitem(expected, bad_field, bad_value)
            elif bad_field in {"inference_status", "effective_model"}:
                inference = session.get(ModelInference, row.inference_id)
                field = "status" if bad_field == "inference_status" else bad_field
                patch.setattr(inference, field, bad_value)
            else:
                if bad_field == "grant_id":
                    bad_value = grants["S-1"].id
                patch.setattr(row, bad_field, bad_value)
            with pytest.raises(ValueError, match=message):
                catalog.retrieval.current_characterization(session, grant)

        assert catalog.retrieval.current_characterization(session, grant).id == row.id
        assert catalog.retrieval.current_characterization(session, grants["S-1"]) is None
