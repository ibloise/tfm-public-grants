from __future__ import annotations

from public_grants.investigation.tools import InvestigationTools
from public_grants.retrieval.applicability import (
    classify_call_applicability,
    filter_other_call_chunks,
    reserve_target_call_result,
)


TARGET = "HORIZON-HLTH-2027-03-TOOL-08"


def test_target_call_is_reserved_while_general_and_unknown_keep_their_order():
    selected, reserved = reserve_target_call_result(
        ["general-1", "unknown-1", "general-2", "unknown-2"],
        ["target-1", "target-2"],
        3,
    )

    assert selected == ["general-1", "unknown-1", "target-1"]
    assert reserved is True
    assert len(selected) == 3


def test_no_target_keeps_legacy_order_and_scope_categories_remain_distinct():
    ranked = ["general", "unknown", "other"]
    scopes = {
        "general": {"classification": "general_conditions"},
        "unknown": {"classification": "unknown"},
        "other": {"classification": "other_call"},
    }
    included = filter_other_call_chunks(ranked, scopes)
    selected, reserved = reserve_target_call_result(included, [], 2)

    assert included == ["general", "unknown"]
    assert selected == included
    assert reserved is False
    assert classify_call_applicability(TARGET, ["General conditions"])["classification"] == "general_conditions"
    assert classify_call_applicability(TARGET, ["No heading"])["classification"] == "unknown"
    assert classify_call_applicability(
        TARGET, ["HORIZON-HLTH-2027-03-TOOL-07 Scope"]
    )["classification"] == "other_call"


class _MemoryStore:
    def append_evidence(self, evaluation_id, item):
        return None


class _Knowledge:
    def __init__(self, corpus_rows):
        self.corpus_rows = corpus_rows
        self.calls = []

    def preparation(self, grant_id):
        return {"documentary_investigation": "ready", "limitations": []}

    def document(self, grant_id, document_id):
        return {"representation_ids": [f"representation-{document_id}"]}

    def search_chunks(self, query, *, grant_id, representation_ids=None, limit=5):
        self.calls.append((query, representation_ids, limit))
        if representation_ids:
            rows = [row for row in self.corpus_rows if row["representation_id"] in representation_ids]
        else:
            rows = self.corpus_rows
        return rows[:limit]

    def get_chunk(self, chunk_id, *, grant_id):
        row = next(item for item in self.corpus_rows if item["chunk_id"] == chunk_id)
        return {"provenance": [{"capture_id": "capture-1", "reference_id": "ref-1", "provenance": {}}],
                "section_hierarchy": row["section_hierarchy"], "page_start": None, "page_end": None}


def _tool(knowledge, objective):
    tool = object.__new__(InvestigationTools)
    tool.knowledge = knowledge
    tool.store = _MemoryStore()
    tool.evaluation_id = "evaluation-1"
    tool.source = "sedia"
    tool.call_id = TARGET
    tool.call_context = {}
    tool.memory = {"coverage_limitations": []}
    tool.objective = objective
    tool.context_window = 8192
    tool.max_generation_tokens = 1200
    from public_grants.documents.tokens import TokenEstimator
    tool.token_estimator = TokenEstimator()
    tool.evidence_by_id = {}
    tool.evidence_keys = {}
    tool.searches = {}
    tool.search_scope_notices = {}
    tool.search_history = []
    tool.seen_search_evidence = set()
    tool.searched_evidence_since_update = set()
    tool.research_actions_since_update = 0
    tool._grant_id = lambda: "grant-1"
    tool._available_evidence_budget = lambda extra="": 10000
    return tool


def _row(chunk_id, representation_id, classification):
    return {"chunk_id": chunk_id, "representation_id": representation_id,
            "text": f"Texto {chunk_id}", "locator": {"context_text": "Scope"},
            "section_hierarchy": ["Scope"], "page_start": None, "page_end": None,
            "applicability": {"classification": classification, "basis": "test", "directly_applicable": classification == "target_call"},
            "representation_sha256": "rep-hash", "occurrences": [], "document_references": []}


def test_restricted_search_adds_bounded_target_call_evidence_and_explains_it():
    knowledge = _Knowledge([
        _row("general-1", "representation-doc-1", "general_conditions"),
        _row("target-1", "representation-specific", "target_call"),
        _row("target-2", "representation-specific", "target_call"),
    ])
    tool = _tool(knowledge, "Investiga los objetivos y requisitos de esta convocatoria.")

    result = tool.search_evidence("objetivos requisitos", top_k=2, document_ids=["doc-1"])

    assert len(result["evidence"]) == 2
    assert result["evidence"][-1]["applicability"]["classification"] == "target_call"
    assert "búsqueda complementaria acotada" in result["scope_notice"]
    assert [call[1] for call in knowledge.calls] == [["representation-doc-1"], None]
    assert all(call[2] <= 2 for call in knowledge.calls)


def test_explicit_document_limit_is_respected_and_missing_target_keeps_old_results():
    rows = [_row("general-1", "representation-doc-1", "general_conditions")]
    explicit_knowledge = _Knowledge(rows)
    explicit_tool = _tool(explicit_knowledge, "Usa solo los documentos seleccionados.")
    explicit = explicit_tool.search_evidence("requisitos", document_ids=["doc-1"])
    assert len(explicit_knowledge.calls) == 1
    assert "se ha respetado la restricción expresa" in explicit["scope_notice"].casefold()
    assert [item["text"] for item in explicit["evidence"]] == ["Texto general-1"]

    no_target_knowledge = _Knowledge(rows)
    no_target_tool = _tool(no_target_knowledge, "Investiga la convocatoria.")
    unchanged = no_target_tool.search_evidence("requisitos", document_ids=["doc-1"])
    assert len(no_target_knowledge.calls) == 2
    assert unchanged["scope_notice"] is None
    assert [item["text"] for item in unchanged["evidence"]] == ["Texto general-1"]
