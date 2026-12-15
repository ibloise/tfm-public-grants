from datetime import datetime, timezone

from sqlalchemy import select

from corpus_fixture import build
from public_grants.assistant.store import ConversationStore
from public_grants.assistant.tools import ConversationTools
from public_grants.knowledge import KnowledgeService
from public_grants.persistence.models import Grant


def _tools(knowledge):
    store = ConversationStore(knowledge.sessions)
    conversation = store.create()
    return ConversationTools(
        knowledge=knowledge,
        store=store,
        conversation_id=conversation["conversation_id"],
        investigator_provider=object(),
        verifier_provider=object(),
        compliance_provider=object(),
    )


def _corpus(tmp_path):
    pipeline, engine = build(tmp_path)
    pipeline.acquire()
    pipeline.sync()
    knowledge = KnowledgeService(retrieval=pipeline.retrieval, storage=pipeline.storage)
    return knowledge, engine


def test_known_call_title_resolves_closed_grant_but_discovery_keeps_temporal_filter(tmp_path):
    knowledge, engine = _corpus(tmp_path)
    try:
        with knowledge.sessions.begin() as session:
            grant = session.scalar(select(Grant).where(Grant.source_id == "bdns"))
            grant.title = "Subvención para rehabilitación de vivienda pública"
            grant.official_status = "Cerrada"
            grant.closing_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        tools = _tools(knowledge)

        located = tools.search_calls(
            "Subvención para rehabilitación de vivienda pública",
            search_purpose="known_call",
        )
        assert located["identity_resolution"]["status"] == "known_call_resolved"
        assert located["candidate_count"] == 1
        assert located["candidates"][0]["call_id"] == "B-1"
        assert located["candidates"][0]["temporal_state"] == "closed"

        discovery = tools.search_calls("ayudas para vivienda pública")
        assert all(row["call_id"] != "B-1" for row in discovery["candidates"])

        # Si el modelo pone el título en el filtro de ID y añade el valor
        # predeterminado active, se resuelve por coincidencia exacta de título.
        generated_title_filter = tools.search_calls(
            "Subvención para rehabilitación de vivienda pública",
            filters={"identifier": "Subvención para rehabilitación de vivienda pública", "temporal": "active"},
            search_purpose="known_call",
        )
        assert generated_title_filter["identity_resolution"]["status"] == "known_call_resolved"
        assert generated_title_filter["candidates"][0]["call_id"] == "B-1"

        invalid_identifier = tools.search_calls(
            "No existe",
            filters={"identifier": "BDNS-999999999"},
            search_purpose="known_call",
        )
        assert invalid_identifier["identity_resolution"]["status"] == "identifier_not_found"
        assert invalid_identifier["candidate_count"] == 0
    finally:
        engine.dispose()


def test_known_call_title_resolves_open_grant_and_exact_identifier_still_works(tmp_path):
    knowledge, engine = _corpus(tmp_path)
    try:
        with knowledge.sessions.begin() as session:
            grant = session.scalar(select(Grant).where(Grant.source_id == "bdns"))
            grant.title = "Ayudas municipales de energía limpia"
        tools = _tools(knowledge)
        by_title = tools.search_calls(
            "Ayudas municipales de energía limpia", search_purpose="known_call"
        )
        assert by_title["candidate_count"] == 1
        assert by_title["identity_resolution"]["status"] == "known_call_resolved"

        by_id = tools.search_calls(
            "BDNS B-1", filters={"identifier": "B-1", "source": "bdns"}
        )
        assert by_id["candidate_count"] == 1
        assert by_id["identity_resolution"]["status"] == "exact_identifier"
    finally:
        engine.dispose()


def test_known_call_ambiguous_identity_returns_all_matches_without_thematic_fallback(tmp_path):
    knowledge, engine = _corpus(tmp_path)
    try:
        with knowledge.sessions.begin() as session:
            for grant in session.scalars(select(Grant)):
                grant.title = "Convocatoria de energía y transición local"
        tools = _tools(knowledge)
        result = tools.search_calls(
            "Convocatoria de energía y transición local", search_purpose="known_call"
        )
        assert result["identity_resolution"]["status"] == "known_call_ambiguous"
        assert result["candidate_count"] == 2
        assert {row["call_id"] for row in result["candidates"]} == {"B-1", "S-1"}

        absent = tools.search_calls(
            "Identidad oficial inexistente", search_purpose="known_call"
        )
        assert absent["identity_resolution"]["status"] == "known_call_not_found"
        assert absent["candidate_count"] == 0
    finally:
        engine.dispose()


def test_known_call_respects_explicit_temporal_filter_and_experimental_scope(tmp_path):
    knowledge, engine = _corpus(tmp_path)
    try:
        with knowledge.sessions.begin() as session:
            grants = list(session.scalars(select(Grant).order_by(Grant.source_id)))
            bdns = next(row for row in grants if row.source_id == "bdns")
            sedia = next(row for row in grants if row.source_id == "sedia")
            bdns.title = "Programa nacional de apoyo rural"
            bdns.official_status = "Cerrada"
            bdns.closing_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
            sedia.title = "Programa de apoyo científico"
        tools = _tools(knowledge)
        filtered = tools.search_calls(
            "Programa nacional de apoyo rural",
            filters={"temporal_states": ["open"]},
            search_purpose="known_call",
        )
        assert filtered["candidate_count"] == 0
        assert filtered["identity_resolution"]["status"] == "known_call_filtered_out"

        knowledge.allowed_grant_ids = {sedia.id}
        knowledge.retrieval.allowed_grant_ids = {sedia.id}
        scoped = _tools(knowledge).search_calls(
            "Programa nacional de apoyo rural", search_purpose="known_call"
        )
        assert scoped["candidate_count"] == 0
        assert scoped["identity_resolution"]["status"] == "known_call_not_found"
    finally:
        engine.dispose()


def test_search_purpose_contract_accepts_only_discovery_or_known_call():
    from public_grants.assistant.contracts import ActionValidationError, validate_action
    import pytest

    action = {
        "action": "search_calls",
        "arguments": {"query": "European City Facility", "search_purpose": "known_call"},
    }
    assert validate_action(action)["arguments"]["search_purpose"] == "known_call"
    with pytest.raises(ActionValidationError, match="search_purpose"):
        validate_action({
            "action": "search_calls",
            "arguments": {"query": "subvenciones", "search_purpose": "automático"},
        })
