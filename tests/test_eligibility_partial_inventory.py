import json

import pytest
from sqlalchemy import select

from corpus_fixture import build
from public_grants.assistant.store import ConversationStore
from public_grants.assistant.tools import ConversationTools
from public_grants.eligibility.decision import consolidate
from public_grants.eligibility.service import EligibilityService
from public_grants.investigation.service import InvestigationStore, investigate
from public_grants.knowledge import KnowledgeService
from public_grants.llm import GenerationResult
from public_grants.persistence.models import Investigation


class ActionProvider:
    model = "synthetic-investigator"
    model_identity = {"model": "synthetic-investigator"}

    def __init__(self, actions):
        self.actions = iter(actions)
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        return GenerationResult(
            response=json.dumps(next(self.actions)),
            provider="fixture",
            requested_model=request.model,
            effective_model={"name": "synthetic-investigator"},
            input_tokens=20,
            output_tokens=10,
            total_ms=2,
            finish_reason="stop",
        )


class StructuredProvider:
    model_identity = {"model": "synthetic-reviewer"}

    def __init__(self, response):
        self.response = response
        self.calls = 0
        self.requests = []

    def generate(self, request):
        self.calls += 1
        self.requests.append(request)
        return GenerationResult(
            response=json.dumps(self.response),
            provider="fixture",
            requested_model=request.model,
            effective_model={"name": "synthetic-reviewer"},
            input_tokens=22,
            output_tokens=12,
            total_ms=3,
            finish_reason="stop",
        )


def _verifier(answer="supported"):
    return StructuredProvider(
        {
            "grounding": answer,
            "interpretation": answer,
            "applicability": answer,
            "explanation": "El texto del fragmento permite contrastar la condición.",
        }
    )


def _compliance(status="met"):
    return StructuredProvider(
        {
            "status": status,
            "applicability": "applicable",
            "condition_status": "satisfied",
            "justification": "Resultado sintético según el perfil explícito.",
            "profile_facts_used": ["tipo_entidad"],
            "additional_information_needed": [],
            "condition_unresolved": False,
            "unresolved_alternatives": False,
            "exceptions_unresolved": False,
        }
    )


def _partial_investigation(tmp_path, *, with_requirement=True):
    pipeline, engine = build(tmp_path)
    pipeline.acquire()
    pipeline.sync()
    knowledge = KnowledgeService(retrieval=pipeline.retrieval, storage=pipeline.storage)
    conversation_id = ConversationStore(knowledge.sessions).create()["conversation_id"]
    actions = [
        {"action": "search_evidence", "arguments": {"query": "memoria técnica requisito"}},
    ]
    if with_requirement:
        actions.append(
            {
                "action": "update_memory",
                "arguments": {
                    "changes": {
                        "findings": [
                            {
                                "statement": "La entidad debe presentar una memoria técnica.",
                                "kind": "requirement",
                                "obligation": "mandatory",
                                "evidence_ids": ["E001"],
                            }
                        ],
                        "coverage_status": "insufficient",
                        "coverage_limitations": ["El inventario documental quedó incompleto."],
                        "pending_questions": ["Quedan documentos sin examinar."],
                    }
                },
            }
        )
    else:
        actions.append(
            {
                "action": "update_memory",
                "arguments": {
                    "changes": {
                        "coverage_status": "insufficient",
                        "coverage_limitations": ["El inventario documental quedó incompleto."],
                        "pending_questions": ["Quedan documentos sin examinar."],
                    }
                },
            }
        )
    actions.append(
        {
            "action": "finish_evaluation",
            "arguments": {
                "status": "partial",
                "conclusion": (
                    "El requisito se documenta en F001."
                    if with_requirement
                    else "No se identificaron requisitos utilizables."
                ),
            },
        }
    )
    investigator = ActionProvider(actions)
    result = investigate(
        knowledge=knowledge,
        source="bdns",
        identifier="B-1",
        objective="Investigar requisitos de elegibilidad",
        provider=investigator,
        model="synthetic-investigator",
        scope="eligibility",
        max_iterations=4,
        conversation_id=conversation_id,
    )
    assert result["status"] == "partial", result
    return pipeline, engine, knowledge, conversation_id, result, investigator


def _profile():
    return {
        "version": 1,
        "facts": {"tipo_entidad": {"value": "municipio", "certainty": "explicit"}},
    }


def test_partial_inventory_with_met_requirement_runs_both_roles_but_global_is_indeterminate(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        verifier, compliance = _verifier(), _compliance("met")
        result = EligibilityService(
            knowledge, verifier_provider=verifier, compliance_provider=compliance
        ).assess(
            investigation["evaluation_id"],
            _profile(),
            conversation_id=conversation_id,
        )
        assert result["investigation_status"] == "partial"
        assert result["inventory_sufficient"] is False
        assert result["technical_status"] == "completed"
        assert result["requirements_identified"] == result["requirements_evaluated"] == 1
        assert verifier.calls == compliance.calls == 1
        assert result["conclusion"]["status"] == "indeterminate"
    finally:
        engine.dispose()


def test_partial_inventory_with_confirmed_mandatory_failure_can_conclude_not_eligible(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        result = EligibilityService(
            knowledge,
            verifier_provider=_verifier(),
            compliance_provider=_compliance("not_met"),
        ).assess(investigation["evaluation_id"], _profile(), conversation_id=conversation_id)
        assert result["conclusion"]["status"] == "not_eligible"
        assert result["conclusion"]["blocking_requirement_ids"] == ["F001"]
        assert result["inventory_sufficient"] is False
    finally:
        engine.dispose()


def test_partial_inventory_with_unresolved_exception_stays_indeterminate():
    row = {
        "requirement": {"id": "F001", "obligation": "mandatory"},
        "verification": {"policy_accepted": True},
        "outcome": {
            "technical_status": "completed",
            "applicability": "applicable",
            "status": "not_met",
            "exceptions_unresolved": True,
        },
    }
    result = consolidate(
        [row],
        coverage_open=True,
        inventory_sufficient=False,
    )
    assert result["status"] == "indeterminate"
    assert result["blocking_requirement_ids"] == []


def test_confirmed_blocker_survives_unrelated_document_contradiction():
    row = {
        "requirement": {"id": "F001", "obligation": "mandatory"},
        "verification": {"policy_accepted": True},
        "outcome": {
            "technical_status": "completed",
            "applicability": "applicable",
            "status": "not_met",
        },
    }
    result = consolidate([row], contradictions=["Contradicción de cobertura ajena a F001"], coverage_open=True)
    assert result["status"] == "not_eligible"
    assert result["blocking_requirement_ids"] == ["F001"]


def test_unaccepted_evidence_keeps_unknown_and_skips_compliance(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        verifier, compliance = _verifier("unsupported"), _compliance()
        result = EligibilityService(
            knowledge, verifier_provider=verifier, compliance_provider=compliance
        ).assess(investigation["evaluation_id"], _profile(), conversation_id=conversation_id)
        assert result["requirements"][0]["outcome"]["status"] == "unknown"
        assert result["conclusion"]["status"] == "indeterminate"
        assert verifier.calls == 1
        assert compliance.calls == 0
    finally:
        engine.dispose()


def test_partial_verification_runs_provisional_compliance(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        verifier, compliance = _verifier("partial"), _compliance()
        result = EligibilityService(
            knowledge, verifier_provider=verifier, compliance_provider=compliance
        ).assess(investigation["evaluation_id"], _profile(), conversation_id=conversation_id)
        outcome = result["requirements"][0]["outcome"]
        assert outcome["status"] == "met"
        assert outcome["provisional"] is True
        assert result["conclusion"]["status"] == "indeterminate"
        assert compliance.calls == 1
        payload = json.loads(compliance.requests[0].messages[-1]["content"])
        assert payload["call_context"]["official_id"] == "B-1"
        assert payload["call_context"]["source"] == "bdns"
        assert payload["call_context"]["title"]
        assert payload["applicant_profile"]["facts"] == _profile()["facts"]
        instruction = compliance.requests[0].messages[0]["content"]
        assert "deducir consecuencias lógicas" in instruction
        assert "beneficiarios finales" in instruction
    finally:
        engine.dispose()


def test_partial_inventory_without_usable_requirements_does_not_call_reviewers(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(
        tmp_path, with_requirement=False
    )
    try:
        verifier, compliance = _verifier(), _compliance()
        result = EligibilityService(
            knowledge, verifier_provider=verifier, compliance_provider=compliance
        ).assess(investigation["evaluation_id"], _profile(), conversation_id=conversation_id)
        assert result["technical_status"] == "not_started"
        assert result["status"] == "partial"
        assert result["requirements_evaluated"] == 0
        assert result["conclusion"]["status"] == "indeterminate"
        assert verifier.calls == compliance.calls == 0
    finally:
        engine.dispose()


def test_failed_investigation_is_rejected(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        with knowledge.sessions.begin() as session:
            row = session.get(Investigation, investigation["evaluation_id"])
            row.status = "failed"
            scope = dict(row.scope)
            scope["result"] = {**scope["result"], "status": "failed"}
            row.scope = scope
        with pytest.raises(ValueError, match="terminal y estar persistida"):
            EligibilityService(
                knowledge, verifier_provider=_verifier(), compliance_provider=_compliance()
            ).assess(investigation["evaluation_id"], _profile(), conversation_id=conversation_id)
    finally:
        engine.dispose()


def test_expanded_inventory_has_a_different_fingerprint_and_is_not_reused(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        verifier, compliance = _verifier(), _compliance()
        service = EligibilityService(
            knowledge, verifier_provider=verifier, compliance_provider=compliance
        )
        first = service.assess(
            investigation["evaluation_id"], _profile(), conversation_id=conversation_id
        )
        store = InvestigationStore(knowledge.sessions, knowledge)
        memory = store.memory(investigation["evaluation_id"])
        memory["findings"].append(
            {
                **memory["findings"][0],
                "id": "F002",
                "statement": "La memoria técnica debe incluir presupuesto.",
            }
        )
        store.save_memory(investigation["evaluation_id"], memory)
        persisted = store.result(investigation["evaluation_id"])
        store.save_result(
            investigation["evaluation_id"],
            {
                **persisted,
                "findings": memory["findings"],
                "coverage_limitations": ["Se amplió el inventario; aún quedan documentos."],
            },
        )
        second = service.assess(
            investigation["evaluation_id"], _profile(), conversation_id=conversation_id
        )
        assert first["inventory_fingerprint"] != second["inventory_fingerprint"]
        assert second.get("reused") is not True
        assert second["requirements_identified"] == 2
        assert verifier.calls == 2
    finally:
        engine.dispose()


def test_assess_call_hands_off_terminal_partial_inventory(tmp_path):
    pipeline, engine, knowledge, conversation_id, investigation, investigator = _partial_investigation(tmp_path)
    try:
        store = ConversationStore(knowledge.sessions)
        state = store.load(conversation_id)
        state["profile"] = _profile()
        store.save(conversation_id, state)
        tools = ConversationTools(
            knowledge=knowledge,
            store=store,
            conversation_id=conversation_id,
            investigator_provider=investigator,
            verifier_provider=_verifier(),
            compliance_provider=_compliance(),
        )
        result = tools.assess_call("bdns", "B-1")
        assert result["investigation_status"] == "partial"
        assert result["inventory_sufficient"] is False
        assert result["requirements_identified"] == 1
        assert result["requirements_evaluated"] == 1
        assert result["verification_count"] == result["compliance_count"] == 1
        assert result["conclusion"]["status"] == "indeterminate"
    finally:
        engine.dispose()


def test_invalid_verification_is_persisted_and_can_be_retried(tmp_path):
    _, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        verifier, compliance = _verifier("invalid"), _compliance()
        service = EligibilityService(
            knowledge, verifier_provider=verifier, compliance_provider=compliance
        )
        failed = service.assess(
            investigation["evaluation_id"], _profile(), conversation_id=conversation_id
        )
        assert failed["technical_status"] == "partial"
        verification, = failed["verifications"]
        assert verification["technical_status"] == "error"
        assert verification["error"]["type"] == "ValueError"
        assert failed["conclusion"]["open_requirement_ids"] == ["F001"]
        assert failed["requirements"][0]["outcome"]["status"] == "unknown"
        assert compliance.calls == 0

        verifier.response = _verifier().response
        retried = service.assess(
            investigation["evaluation_id"], _profile(), conversation_id=conversation_id
        )
        assert retried["technical_status"] == "completed"
        assert retried["evaluation_id"] != failed["evaluation_id"]
        assert retried["verifications"][0]["policy_accepted"] is True
        assert retried["requirements"][0]["outcome"]["status"] == "met"
        assert verifier.calls == 2 and compliance.calls == 1

        from public_grants.persistence.models import Verification

        with knowledge.sessions() as session:
            rows = list(session.scalars(select(Verification).where(
                Verification.investigation_id == investigation["evaluation_id"]
            )))
            assert {row.status for row in rows} == {"error", "completed"}
            assert all(row.result["evidence_ids"] == ["E001"] for row in rows)
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("status", "eligible", "Estado de cumplimiento"),
        ("applicability", "maybe", "Aplicabilidad"),
        ("condition_status", "maybe", "Estado de condición"),
        ("profile_facts_used", [123], "Listas de perfil"),
    ],
)
def test_invalid_compliance_keeps_document_verification_and_open_requirement(
    tmp_path, field, value, message
):
    _, engine, knowledge, conversation_id, investigation, _ = _partial_investigation(tmp_path)
    try:
        verifier, compliance = _verifier(), _compliance()
        compliance.response[field] = value
        result = EligibilityService(
            knowledge, verifier_provider=verifier, compliance_provider=compliance
        ).assess(investigation["evaluation_id"], _profile(), conversation_id=conversation_id)

        item, = result["requirements"]
        assert item["verification"]["policy_accepted"] is True
        assert item["outcome"]["technical_status"] == "error"
        assert item["outcome"]["status"] == "unknown"
        assert message in item["outcome"]["justification"]
        assert result["conclusion"]["blocking_requirement_ids"] == []
        assert result["conclusion"]["open_requirement_ids"] == ["F001"]
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("obligation", "applicability", "condition", "outcome", "expected", "open_ids"),
    [
        ("optional", "applicable", "satisfied", "not_met", "eligible", []),
        ("conditional", "applicable", "not_satisfied", "not_met", "eligible", []),
        ("conditional", "applicable", "unresolved", "not_met", "indeterminate", ["F002"]),
        ("conditional", "unknown", "satisfied", "not_met", "indeterminate", ["F002"]),
        ("mandatory", "not_applicable", "satisfied", "not_met", "eligible", []),
        ("mandatory", "applicable", "satisfied", "unknown", "indeterminate", ["F002"]),
        ("unknown", "applicable", "satisfied", "met", "indeterminate", ["F002"]),
    ],
)
def test_eligibility_distinguishes_unmet_requirement_from_open_or_inapplicable(
    obligation, applicability, condition, outcome, expected, open_ids
):
    verified = {"policy_accepted": True}
    rows = [
        {
            "requirement": {"id": "F001", "obligation": "mandatory"},
            "verification": verified,
            "outcome": {"status": "met", "applicability": "applicable"},
        },
        {
            "requirement": {"id": "F002", "obligation": obligation},
            "verification": verified,
            "outcome": {
                "status": outcome, "applicability": applicability, "condition_status": condition,
            },
        },
    ]

    result = consolidate(rows)

    assert result["status"] == expected
    assert result["open_requirement_ids"] == open_ids
    assert result["blocking_requirement_ids"] == []
