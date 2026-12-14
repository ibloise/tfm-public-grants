"""Round trips for Codex's strict JSON Schema transport adapter."""

import json

import pytest

from public_grants.assistant.contracts import ACTION_SCHEMA as ASSISTANT_SCHEMA
from public_grants.assistant.contracts import validate_action as validate_assistant
from public_grants.investigation.contracts import ACTION_SCHEMA as INVESTIGATION_SCHEMA
from public_grants.investigation.contracts import validate_action as validate_investigation
from public_grants.llm.providers import CodexCLIProvider, SchemaRestorationError


@pytest.mark.parametrize(
    ("schema", "payload", "validator"),
    [
        (
            ASSISTANT_SCHEMA,
            {"action": "search_calls", "arguments": {"query": "digital", "filters": {"source": "sedia", "identifier": "HORIZON-CL4-2027-01"}, "top_k": 5}},
            validate_assistant,
        ),
        (ASSISTANT_SCHEMA, {"action": "get_call", "arguments": {"call_ref": "C001"}}, validate_assistant),
        (ASSISTANT_SCHEMA, {"action": "select_call", "arguments": {"call_ref": "C001"}}, validate_assistant),
        (ASSISTANT_SCHEMA, {"action": "assess_call", "arguments": {"call_ref": "C001"}}, validate_assistant),
        (
            ASSISTANT_SCHEMA,
            {"action": "investigate_call", "arguments": {"call_ref": "C001", "objective": "Requisitos"}},
            validate_assistant,
        ),
        (
            ASSISTANT_SCHEMA,
            {"action": "update_profile", "arguments": {"changes": [{"field": "country", "value": "ES", "certainty": "explicit", "operation": "set"}]}},
            validate_assistant,
        ),
        (
            ASSISTANT_SCHEMA,
            {"action": "respond", "arguments": {"answer": "Respuesta", "references": ["C001", "E001"], "pending_questions": [], "recommended_refs": ["C001"]}},
            validate_assistant,
        ),
        (
            INVESTIGATION_SCHEMA,
            {"action": "search_evidence", "arguments": {"query": "budget", "top_k": 3, "document_ids": ["doc-1", "doc-2"]}},
            lambda value: validate_investigation(value),
        ),
        (
            INVESTIGATION_SCHEMA,
            {"action": "read_document", "arguments": {"document_id": "doc-1", "page_start": 2, "page_end": 4, "offset": 0, "limit": 5}},
            validate_investigation,
        ),
        (
            INVESTIGATION_SCHEMA,
            {"action": "read_evidence", "arguments": {"evidence_ids": ["E001", "E002"]}},
            validate_investigation,
        ),
        (
            INVESTIGATION_SCHEMA,
            {"action": "update_memory", "arguments": {"changes": {"findings": [{"id": "F001", "statement": "El requisito se aplica", "evidence_ids": ["E001"]}], "coverage_status": "sufficient"}}},
            validate_investigation,
        ),
        (
            INVESTIGATION_SCHEMA,
            {"action": "finish_evaluation", "arguments": {"conclusion": "Se aplica según F001.", "status": "completed"}},
            validate_investigation,
        ),
    ],
)
def test_open_arguments_round_trip_to_functional_tool_contract(schema, payload, validator):
    transported, adaptations = CodexCLIProvider._transport_schema(schema)
    assert {"path": "$.arguments", "change": "open_object_to_json_text"} in adaptations
    assert transported["properties"]["arguments"]["type"] == "string"
    assert "serializado como texto" in transported["properties"]["arguments"]["description"]

    wire_payload = {**payload, "arguments": json.dumps(payload["arguments"], ensure_ascii=False)}
    restored = json.loads(
        CodexCLIProvider._restore_transport_response(
            json.dumps(wire_payload, ensure_ascii=False), adaptations
        )
    )
    assert restored == payload
    assert validator(restored)["arguments"] == payload["arguments"]


def test_closed_object_contract_stays_closed():
    schema = {
        "type": "object",
        "properties": {"action": {"type": "string"}, "arguments": {"type": "object", "properties": {"value": {"type": "string"}}, "additionalProperties": False}},
        "required": ["action", "arguments"],
        "additionalProperties": False,
    }
    transported, adaptations = CodexCLIProvider._transport_schema(schema)
    assert not adaptations
    assert transported["properties"]["arguments"]["additionalProperties"] is False
    assert transported["properties"]["arguments"]["required"] == ["value"]


def test_open_object_must_restore_to_a_json_object():
    _, adaptations = CodexCLIProvider._transport_schema(ASSISTANT_SCHEMA)
    with pytest.raises(SchemaRestorationError, match="debe ser un objeto JSON"):
        CodexCLIProvider._restore_transport_response(
            '{"action":"read_profile","arguments":"[]"}', adaptations
        )
