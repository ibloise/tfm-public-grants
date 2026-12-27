"""Recuperación del turno ante respuestas inválidas y errores del proveedor."""

import pytest

from corpus_fixture import build
from public_grants.assistant.service import run_turn
from public_grants.assistant.store import ConversationStore
from public_grants.knowledge import KnowledgeService
from test_domain_services import ActionSequenceProvider


@pytest.fixture
def knowledge(tmp_path):
    pipeline, engine = build(tmp_path)
    try:
        pipeline.acquire()
        pipeline.sync()
        yield KnowledgeService(retrieval=pipeline.retrieval, storage=pipeline.storage)
    finally:
        engine.dispose()


def _turn(knowledge, provider, **limits):
    return run_turn(
        knowledge=knowledge,
        conversation_id=None,
        message="Busca ayudas de energía",
        provider=provider,
        model="synthetic-agent",
        investigator_provider=ActionSequenceProvider([]),
        verifier_provider=ActionSequenceProvider([]),
        compliance_provider=ActionSequenceProvider([]),
        **limits,
    )


def _response(references=(), recommendations=()):
    return {
        "action": "respond",
        "arguments": {
            "answer": "Resultado de la búsqueda.",
            "references": list(references),
            "recommended_refs": list(recommendations),
            "pending_questions": [],
        },
    }


@pytest.mark.parametrize("repair", [True, False], ids=["corregida", "agotada"])
def test_citation_repair_preserves_valid_search_reference(knowledge, repair):
    provider = ActionSequenceProvider([
        {"action": "search_calls", "arguments": {"query": "ayuda energía"}},
        _response(["C001", "C999"]),
        _response(["C001"] if repair else ["C001", "C999"]),
    ])

    result = _turn(knowledge, provider, max_iterations=4)

    assert result["status"] == ("completed" if repair else "partial")
    assert [ref["conversation_ref"] for ref in result["references"]] == ["C001"]
    assert ("No pude validar" in result["answer"]) is (not repair)
    logs = ConversationStore(knowledge.sessions).action_logs(result["conversation_id"])
    rejected = [row for row in logs if row.get("status") == "invalid_reference"]
    assert len(rejected) == (1 if repair else 2)
    assert rejected[0]["result"]["valid_references"] == ["C001"]


def test_repeated_unretrieved_recommendation_is_never_published(knowledge):
    provider = ActionSequenceProvider([_response(recommendations=["C999"])] * 2)

    result = _turn(knowledge, provider, max_iterations=4)

    assert result["status"] == "partial"
    assert "No pude validar las recomendaciones" in result["answer"]
    store = ConversationStore(knowledge.sessions)
    assert not store.load(result["conversation_id"]).get("recommended_calls")
    assert sum(row.get("status") == "invalid_recommendation"
               for row in store.action_logs(result["conversation_id"])) == 2


def test_invalid_actions_stop_before_running_a_tool(knowledge):
    provider = ActionSequenceProvider([{"action": "unknown", "arguments": {}}] * 3)

    result = _turn(knowledge, provider, max_iterations=8)

    assert result["status"] == "failed"
    assert result["result_ids"] == []
    assert provider.calls == 3
    logs = ConversationStore(knowledge.sessions).action_logs(result["conversation_id"])
    assert [row["action"] for row in logs if row.get("status") == "invalid"] == [
        "invalid_action", "invalid_action", "invalid_action",
    ]


def test_orchestrator_rejects_context_before_calling_provider(knowledge):
    provider = ActionSequenceProvider([])

    result = _turn(knowledge, provider, context_window=256, max_tokens=128)

    assert provider.calls == 0
    assert result["status"] == "partial"
    assert result["pending_questions"]
    logs = ConversationStore(knowledge.sessions).action_logs(result["conversation_id"])
    rejected, = [row for row in logs if row.get("action") == "context_preflight_rejected"]
    assert rejected["error"]["type"] == "ContextBudgetExceeded"
    assert rejected["result"]["preflight"]["fits"] is False


@pytest.mark.parametrize(("exception", "attempts", "log_status"), [
    (RuntimeError("Falló la recuperación"), 1, "error"),
    (ValueError("Filtro inválido"), 3, "recoverable_error"),
])
def test_tool_failure_preserves_completed_search_and_stops_at_error_budget(
    knowledge, monkeypatch, exception, attempts, log_status
):
    calls = []

    def fail(source, identifier):
        calls.append((source, identifier))
        raise exception

    monkeypatch.setattr(knowledge, "get_grant", fail)
    provider = ActionSequenceProvider([
        {"action": "search_calls", "arguments": {"query": "ayuda energía"}},
        *[{"action": "get_call", "arguments": {"source": "bdns", "call_id": "B-1"}}] * attempts,
    ])

    result = _turn(knowledge, provider, max_iterations=7)

    assert result["status"] == "partial"
    assert calls == [("bdns", "B-1")] * attempts
    assert provider.calls == 1 + attempts
    search_id, = result["result_ids"]
    assert search_id in result["answer"]
    store = ConversationStore(knowledge.sessions)
    record, artifact = store.result(result["conversation_id"], search_id)
    assert record["kind"] == "search"
    assert artifact["candidates"]
    logs = store.action_logs(result["conversation_id"])
    failures = [row for row in logs if row.get("action") == "get_call"]
    assert [row["status"] for row in failures] == [log_status] * attempts
