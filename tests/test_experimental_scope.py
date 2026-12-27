"""Ámbito cerrado y reutilización aislada para evaluaciones conversacionales."""

import pytest
from sqlalchemy import select

from corpus_fixture import build
from public_grants.application import ApplicationService
from public_grants.investigation.service import investigation_configuration_fingerprint
from public_grants.persistence.models import Grant
from scripts.run_conversation_benchmark import (
    embedding_execution_mode,
    retryable_provider_failure,
)


def test_experimental_scope_limits_search_and_direct_identifier_but_default_is_global(tmp_path):
    pipe, engine = build(tmp_path / "scoped")
    pipe.acquire()
    pipe.sync()
    with pipe.sessions() as session:
        grants = {g.official_id: g.id for g in session.scalars(select(Grant))}
    outside = next(key for key in grants if key not in {"B-1"})

    normal_pipe, normal_engine = build(tmp_path / "normal")
    normal_pipe.acquire()
    normal_pipe.sync()
    normal = ApplicationService(normal_pipe.config, normal_pipe.manifest, normal_pipe.sessions, pipeline=normal_pipe)
    assert len(normal.catalog()) == 2
    restricted = ApplicationService(
        pipe.config,
        pipe.manifest,
        pipe.sessions,
        pipeline=pipe,
        allowed_grant_ids={grants["B-1"]},
        conversation_scoped_investigation_reuse=True,
    )
    assert [row["id"] for row in restricted.catalog()] == [grants["B-1"]]
    assert restricted.catalog(identifier=outside) == []
    assert all(row["grant"].id == grants["B-1"] for row in restricted.knowledge.search_grants("energía"))
    assert all(all(p["grant_id"] == grants["B-1"] for p in row["occurrences"]) for row in restricted.knowledge.search_chunks("presupuesto"))
    with pytest.raises(KeyError):
        restricted.knowledge.get_grant_by_id(grants[outside])
    with pytest.raises(KeyError):
        restricted.knowledge.require_grant(grants[outside])
    assert restricted.knowledge.allowed_grant_ids == {grants["B-1"]}
    assert normal.knowledge.allowed_grant_ids is None
    engine.dispose()
    normal_engine.dispose()


def test_investigation_reuse_fingerprint_is_scoped_only_when_requested(tmp_path):
    pipe, engine = build(tmp_path)
    pipe.acquire()
    pipe.sync()
    normal = ApplicationService(pipe.config, pipe.manifest, pipe.sessions, pipeline=pipe)
    scoped = ApplicationService(
        pipe.config,
        pipe.manifest,
        pipe.sessions,
        pipeline=pipe,
        conversation_scoped_investigation_reuse=True,
    )

    def fingerprint(knowledge, scope_id=None):
        return investigation_configuration_fingerprint(
            knowledge,
            model="synthetic",
            scope="focused",
            reuse_scope_id=(scope_id if knowledge.conversation_scoped_investigation_reuse else None),
        )[0]

    assert fingerprint(normal.knowledge, "one") == fingerprint(normal.knowledge, "two")
    assert fingerprint(scoped.knowledge, "one") != fingerprint(scoped.knowledge, "two")
    assert fingerprint(scoped.knowledge, "one") == fingerprint(scoped.knowledge, "one")
    engine.dispose()


def test_retry_policy_retries_provider_timeout_not_agent_contract_failure():
    timeout = [{"conversation_id": "c-timeout", "trace": {"inferences": [
        {"status": "failed", "error": '{"type": "ReadTimeout", "message": "timed out"}'}
    ]}}]
    contract = [{"conversation_id": "c-contract", "trace": {"inferences": [
        {"status": "complete", "error": None}
    ], "actions": [{"name": "invalid_action", "output": {"error": "ActionValidationError"}}]}}]

    assert retryable_provider_failure("c-timeout", timeout)
    assert not retryable_provider_failure("c-contract", contract)


def test_retry_policy_ignores_failures_from_other_conversations():
    rows = [{"conversation_id": "other", "trace": {"inferences": [
        {"status": "failed", "error": '{"type": "ReadTimeout"}'}
    ]}}]

    assert not retryable_provider_failure("target", rows)


def test_embedding_execution_mode_records_validation_without_recalculation():
    assert embedding_execution_mode({"representations_verified": 20}) == "not_computed"
    assert embedding_execution_mode({"embedding_device": "cuda:0"}) == "cuda:0"
