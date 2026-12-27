"""Navegación documental del investigador con corpus sintético."""

import hashlib
import json
import uuid

import pytest
from sqlalchemy import select

from corpus_fixture import build
from public_grants.investigation.service import (
    InvestigationStore,
    investigate,
    investigation_configuration_fingerprint,
)
from public_grants.investigation.contracts import ACTION_NAMES
from public_grants.investigation import controller as controller_module
from public_grants.investigation.controller import _compact_recent_result
from public_grants.investigation.tools import InvestigationTools
from public_grants.knowledge import KnowledgeService
from public_grants.llm import GenerationResult
from public_grants.persistence.models import (
    Chunk,
    ChunkOccurrence,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    Grant,
    GrantCapture,
    IndexedDocument,
    Investigation,
)


class ActionProvider:
    model_identity = {"model": "synthetic-agent"}

    def __init__(self, actions):
        self.actions = iter(actions)
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return GenerationResult(
            response=json.dumps(next(self.actions)),
            provider="fixture",
            requested_model=request.model,
            effective_model={"name": "synthetic-agent"},
            input_tokens=20,
            output_tokens=10,
            total_ms=1,
            finish_reason="stop",
        )


def _tools(tmp_path, source="bdns", identifier="B-1"):
    pipe, engine = build(tmp_path)
    pipe.acquire()
    pipe.sync()
    knowledge = KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    grant = knowledge.get_grant(source, identifier)
    evaluation_id = str(uuid.uuid4())
    store = InvestigationStore(knowledge.sessions, knowledge)
    manifest = {
        "call": {"source": source, "identifier": identifier},
        "document_identity": {"fingerprint": "synthetic-document-fingerprint"},
        "objective": "Leer la documentación",
        "scope": "focused",
    }
    store.create(evaluation_id, manifest, {})
    tools = InvestigationTools(
        knowledge=knowledge,
        store=store,
        evaluation_id=evaluation_id,
        source=source,
        call_id=identifier,
        call_context={},
        memory={},
    )
    return pipe, engine, knowledge, grant, store, evaluation_id, tools


def _add_page_chunks(knowledge, grant_id, document):
    """Da al documento dos chunks solapados entre páginas para probar lectura directa."""
    rep_id = document["representation_ids"][0]
    with knowledge.sessions.begin() as session:
        ref = session.get(DocumentReference, document["document_id"])
        original = session.scalar(
            select(Chunk)
            .join(IndexedDocument, IndexedDocument.id == Chunk.indexed_document_id)
            .where(IndexedDocument.representation_id == rep_id)
            .order_by(Chunk.position)
        )
        original.page_start = 1
        original.page_end = 2
        original.text = "Presupuesto inicial: 100.000 euros."
        original.content_hash = hashlib.sha256(original.text.encode()).hexdigest()
        second = Chunk(
            id=str(uuid.uuid4()),
            indexed_document_id=original.indexed_document_id,
            content_hash=hashlib.sha256(b"Resolucion modificativa: 125.000 euros").hexdigest(),
            text="Resolución modificativa: cuantía vigente 125.000 euros.",
            position=original.position + 1,
            locator={"context_text": "Resolución modificativa"},
            page_start=2,
            page_end=3,
            section_hierarchy=["Resolución modificativa"],
            chunking_version=knowledge.retrieval._active_chunking_version(),
        )
        session.add(second)
        session.flush()
        session.add(
            ChunkOccurrence(
                id=str(uuid.uuid4()),
                chunk_id=second.id,
                capture_id=ref.capture_id,
                reference_id=ref.id,
                relation="official_document",
                provenance={"file_name": ref.label},
            )
        )
    return original.id, second.id


def _add_amendment_document(knowledge, grant_id, label, content):
    with knowledge.sessions.begin() as session:
        capture = knowledge._capture(session, grant_id)
        grant = session.get(Grant, grant_id)
        digest = hashlib.sha256((label + content).encode()).hexdigest()
        obj = DocumentObject(
            id=str(uuid.uuid4()),
            sha256=digest,
            size_bytes=len(content.encode()),
            mime_type="application/pdf",
            original_path=f"documents/{label}",
            processing_status="processed",
            detected_format="pdf",
            format_detection_source="synthetic",
        )
        session.add(obj)
        session.flush()
        ref = DocumentReference(
            id=str(uuid.uuid4()),
            grant_id=grant.id,
            capture_id=capture.id,
            object_id=obj.id,
            url=None,
            label=label,
            role="official_document",
            metadata_json={"publication_date": "2026-11-30", "document_kind": "resolution"},
        )
        session.add(ref)
        rep = DocumentRepresentation(
            id=str(uuid.uuid4()),
            object_id=obj.id,
            task_id=None,
            processor=knowledge.config.processing.processor,
            version=str(knowledge.config.processing.version),
            config_hash=knowledge.retrieval._active_processing_hash(),
            kind="docling_json",
            path=f"derived/{digest}.json",
            content_sha256=digest,
            language="es",
        )
        session.add(rep)
        session.flush()
        indexed = IndexedDocument(id=str(uuid.uuid4()), representation_id=rep.id)
        session.add(indexed)
        session.flush()
        chunk = Chunk(
            id=str(uuid.uuid4()),
            indexed_document_id=indexed.id,
            content_hash=hashlib.sha256(content.encode()).hexdigest(),
            text=content,
            position=1,
            locator={"context_text": label},
            page_start=1,
            page_end=1,
            section_hierarchy=["Resolución"],
            chunking_version=knowledge.retrieval._active_chunking_version(),
        )
        session.add(chunk)
        session.flush()
        session.add(
            ChunkOccurrence(
                id=str(uuid.uuid4()),
                chunk_id=chunk.id,
                capture_id=capture.id,
                reference_id=ref.id,
                relation="official_document",
                provenance={"file_name": label, "publication_date": "2026-11-30"},
            )
        )
    return ref.id, chunk.id


def test_document_inventory_is_paged_and_describes_processing(tmp_path):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    first = knowledge.list_documents(grant["id"], limit=1)
    assert first["total"] >= 2
    assert first["next_offset"] == 1
    doc = first["documents"][0]
    assert doc["document_id"] and doc["title"] and doc["role"]
    assert "publication_metadata" in doc
    assert "representations_available" in doc and "chunk_count" in doc
    assert doc["processing_status"]
    second = knowledge.list_documents(grant["id"], limit=1, offset=first["next_offset"])
    assert second["documents"][0]["document_id"] != doc["document_id"]
    engine.dispose()


def test_search_evidence_scope_is_document_specific_and_cache_keyed(tmp_path, monkeypatch):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path)
    documents = knowledge.list_documents(grant["id"])["documents"]
    docs = [knowledge.document(grant["id"], x["document_id"]) for x in documents]
    selected = [x for x in docs if x["representation_ids"] and x["chunk_count"]]
    assert len(selected) >= 2
    calls = []

    def empty_search(query, **kwargs):
        calls.append(kwargs["representation_ids"])
        return []

    monkeypatch.setattr(knowledge, "search_chunks", empty_search)
    first = tools.search_evidence("presupuesto", document_ids=[selected[0]["document_id"]])
    repeated = tools.search_evidence("presupuesto", document_ids=[selected[0]["document_id"]])
    other_scope = tools.search_evidence("presupuesto", document_ids=[selected[1]["document_id"]])
    assert first["repeated"] is False and repeated["repeated"] is True
    assert other_scope["repeated"] is False
    assert calls[0] == selected[0]["representation_ids"][:1]
    assert calls[1] == selected[1]["representation_ids"][:1]
    engine.dispose()


def test_read_document_is_sequential_page_aware_and_handles_multi_page_chunks(tmp_path):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path)
    documents = knowledge.list_documents(grant["id"])["documents"]
    doc = next(knowledge.document(grant["id"], x["document_id"]) for x in documents if x["chunk_count"])
    first_id, second_id = _add_page_chunks(knowledge, grant["id"], doc)
    first = tools.read_document(doc["document_id"], offset=0, limit=1)
    second = tools.read_document(doc["document_id"], offset=1, limit=1)
    assert first["selected_chunk_ids"] == [first_id]
    assert first["next_offset"] == 1
    assert second["selected_chunk_ids"] == [second_id]
    overlap = tools.read_document(doc["document_id"], page_start=2, page_end=2, limit=5)
    assert set(overlap["selected_chunk_ids"]) == {first_id, second_id}
    assert all(item["page_start"] <= 2 <= item["page_end"] for item in overlap["chunks"])
    engine.dispose()


def test_read_document_uses_position_when_page_locators_are_missing(tmp_path):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path)
    docs = knowledge.list_documents(grant["id"])["documents"]
    doc = next(knowledge.document(grant["id"], x["document_id"]) for x in docs if x["page_start"] is None)
    page = tools.read_document(doc["document_id"], page_start=2, page_end=2)
    assert page["page_filter_unavailable"] is True
    assert page["chunks"]
    assert page["chunks"][0]["page_start"] is None
    engine.dispose()


def test_context_omissions_are_not_marked_read_and_can_be_recovered(tmp_path, monkeypatch):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path)
    docs = knowledge.list_documents(grant["id"])["documents"]
    doc = next(knowledge.document(grant["id"], x["document_id"]) for x in docs if x["chunk_count"])
    chunk_id, _ = _add_page_chunks(knowledge, grant["id"], doc)
    monkeypatch.setattr(tools, "_available_evidence_budget", lambda *_: 0)
    omitted = tools.read_document(doc["document_id"], offset=0, limit=1)
    assert omitted["evidence_ids"] == []
    assert omitted["omitted_chunk_ids"] == [chunk_id]
    assert chunk_id not in tools.direct_read_chunks
    monkeypatch.setattr(tools, "_available_evidence_budget", lambda *_: 3000)
    recovered = tools.read_document(doc["document_id"], offset=0, limit=1)
    assert recovered["selected_chunk_ids"] == [chunk_id]
    assert recovered["evidence_ids"]
    engine.dispose()


def test_read_evidence_can_recover_items_omitted_by_its_context_budget(tmp_path, monkeypatch):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path)
    docs = knowledge.list_documents(grant["id"])["documents"]
    doc = next(knowledge.document(grant["id"], x["document_id"]) for x in docs if x["chunk_count"])
    first_id, second_id = _add_page_chunks(knowledge, grant["id"], doc)
    rows = []
    for position, chunk_id in enumerate((first_id, second_id), 1):
        chunk = knowledge.get_chunk(chunk_id, grant_id=grant["id"])
        provenance = chunk["provenance"][0]
        rows.append({
            "chunk_id": chunk_id,
            "representation_id": provenance["representation_id"],
            "text": chunk["text"],
            "locator": chunk["locator"],
            "position": position,
            "occurrences": chunk["provenance"],
            "applicability": {"classification": "unknown", "basis": "synthetic"},
        })
    monkeypatch.setattr(knowledge, "search_chunks", lambda *args, **kwargs: rows)
    search = tools.search_evidence("presupuesto definitivo", document_ids=[doc["document_id"]])
    ids = search["evidence_ids"]
    assert len(ids) == 2
    projected = [tools._for_model(tools.evidence_by_id[item]) for item in ids]
    costs = [tools.token_estimator.count(json.dumps(item, ensure_ascii=False)) for item in projected]
    monkeypatch.setattr(tools, "_available_evidence_budget", lambda *_: max(costs))
    first_read = tools.read_evidence(ids)
    assert len(first_read["selected_evidence_ids"]) == 1
    assert len(first_read["omitted_evidence_ids"]) == 1
    assert set(first_read["selected_evidence_ids"]).isdisjoint(first_read["omitted_evidence_ids"])
    monkeypatch.setattr(tools, "_available_evidence_budget", lambda *_: 3000)
    second_read = tools.read_evidence(ids)
    assert second_read["selected_evidence_ids"] == first_read["omitted_evidence_ids"]
    assert second_read["repeated"] is False
    engine.dispose()


def test_foreign_document_is_rejected_and_sedia_navigation_is_supported(tmp_path):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path, "bdns", "B-1")
    other = knowledge.get_grant("sedia", "S-1")
    foreign_doc = knowledge.list_documents(other["id"])["documents"][0]
    with pytest.raises(KeyError):
        tools.read_document(foreign_doc["document_id"])
    sedia_tools = _tools(tmp_path / "sedia", "sedia", "S-1")
    _, sedia_engine, sedia_knowledge, sedia_grant, _, _, sedia = sedia_tools
    inventory = sedia.list_documents()
    assert inventory["documents"]
    doc = inventory["documents"][0]
    if doc["chunk_count"]:
        assert sedia.read_document(doc["document_id"])["document_id"] == doc["document_id"]
    engine.dispose()
    sedia_engine.dispose()


def test_search_and_direct_read_restore_document_evidence_and_scope(tmp_path, monkeypatch):
    pipe, engine, knowledge, grant, store, evaluation_id, tools = _tools(tmp_path)
    docs = knowledge.list_documents(grant["id"])["documents"]
    doc = next(knowledge.document(grant["id"], x["document_id"]) for x in docs if x["chunk_count"])
    chunk_id, _ = _add_page_chunks(knowledge, grant["id"], doc)
    result = tools.read_document(doc["document_id"], limit=1)
    evidence_id = result["evidence_ids"][0]
    original_reference = result["chunks"][0]["document_references"][0]["file_name"]
    store.append_action(evaluation_id, {
        "iteration": 1,
        "action": "read_document",
        "arguments": {"document_id": doc["document_id"], "offset": 0, "limit": 1},
        "status": "completed",
        "result": {"evidence_ids": result["evidence_ids"], "selected_chunk_ids": result["selected_chunk_ids"]},
    })
    restored = InvestigationTools(
        knowledge=knowledge, store=store, evaluation_id=evaluation_id, source="bdns",
        call_id="B-1", call_context={}, memory={},
    )
    restored.restore_actions(store.actions(evaluation_id))
    assert chunk_id in restored.direct_read_chunks
    evidence = next(x for x in store.evidences(evaluation_id) if x["evidence_id"] == evidence_id)
    assert evidence["document_references"][0]["file_name"] == original_reference
    assert evidence["document_references"][0]["reference_id"] == doc["document_id"]
    assert evidence["origin"] == "document_read"
    assert evidence["applicability"]
    assert evidence["evidence_id"] in restored.evidence_by_id
    engine.dispose()


def test_search_scope_changes_are_not_cached_as_equivalent(tmp_path, monkeypatch):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path)
    docs = knowledge.list_documents(grant["id"])["documents"]
    ids = [x["document_id"] for x in docs]
    monkeypatch.setattr(knowledge, "search_chunks", lambda *args, **kwargs: [])
    a = tools.search_evidence("resolución cuantía", document_ids=[ids[0]])
    b = tools.search_evidence("resolución cuantía", document_ids=[ids[1]])
    assert a["repeated"] is False and b["repeated"] is False
    engine.dispose()


def test_simulated_agent_reads_later_amendment_and_cites_unverified_evidence(tmp_path):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    document_id, chunk_id = _add_amendment_document(
        knowledge,
        grant["id"],
        "Resolución modificativa posterior.pdf",
        "La resolución modificativa actualiza el presupuesto vigente a 125.000 euros.",
    )
    provider = ActionProvider([
        {"action": "list_documents", "arguments": {"offset": 0, "limit": 30}},
        {"action": "read_document", "arguments": {"document_id": document_id, "page_start": 1, "page_end": 1}},
        {"action": "update_memory", "arguments": {"changes": {"findings": [{
            "statement": "La resolución modificativa fija el presupuesto vigente en 125.000 euros.",
            "kind": "condition", "obligation": "mandatory", "evidence_ids": ["E001"]}],
            "coverage_status": "sufficient"}}},
        {"action": "finish_evaluation", "arguments": {"status": "completed",
            "conclusion": "La cuantía vigente es 125.000 euros según F001."}},
    ])
    result = investigate(
        knowledge=knowledge,
        source="bdns",
        identifier="B-1",
        objective="Determinar la cuantía vigente considerando resoluciones modificativas posteriores.",
        provider=provider,
        model="synthetic-agent",
        max_iterations=5,
    )
    assert result["status"] == "completed"
    assert "125.000 euros" in result["conclusion"]
    finding = result["findings"][0]
    assert finding["verification_status"] == "unverified"
    reference = finding["references"][0]
    assert reference["evidence_id"] == "E001"
    evidence = next(x for x in InvestigationStore(knowledge.sessions, knowledge).evidences(result["evaluation_id"]) if x["evidence_id"] == "E001")
    assert evidence["chunk_ids"] == [chunk_id]
    assert evidence["origin"] == "document_read"
    assert evidence["document_references"][0]["reference_id"] == document_id
    assert provider.requests[0].json_schema["properties"]["action"]["enum"]
    engine.dispose()


def test_persistent_equivalent_document_actions_are_blocked_with_alternatives(tmp_path):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    docs = knowledge.list_documents(grant["id"])["documents"]
    document_id = next(x["document_id"] for x in docs if x["chunk_count"])
    repeated = {"action": "read_document", "arguments": {"document_id": document_id, "offset": 0, "limit": 5}}
    finish = {"action": "finish_evaluation", "arguments": {"status": "partial", "conclusion": "No se resolvió el objetivo."}}
    provider = ActionProvider([repeated, repeated, repeated, repeated, finish])
    result = investigate(
        knowledge=knowledge, source="bdns", identifier="B-1", objective="Revisar el documento disponible.",
        provider=provider, model="synthetic-agent", max_iterations=6,
    )
    actions = InvestigationStore(knowledge.sessions, knowledge).actions(result["evaluation_id"])
    blocked = [x for x in actions if x.get("status") == "blocked"]
    assert len(blocked) == 1
    assert blocked[0]["loop_prevention"]["reason"] == "repeated_signature_without_progress"
    assert "Alternativas" in blocked[0]["error"]
    assert result["status"] == "partial"
    assert provider.requests[3].json_schema["properties"]["action"]["enum"] == list(ACTION_NAMES)
    assert "available_alternatives" in provider.requests[4].messages[-1]["content"]
    engine.dispose()


def test_inventory_repetition_keeps_document_recovery_available(tmp_path):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    document_id = knowledge.list_documents(grant["id"])["documents"][0]["document_id"]
    provider = ActionProvider([
        {"action": "list_documents", "arguments": {}},
        {"action": "list_documents", "arguments": {}},
        {"action": "read_document", "arguments": {"document_id": document_id}},
        {"action": "finish_evaluation", "arguments": {"status": "partial", "conclusion": "No se resolvió el objetivo."}},
    ])
    result = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Revisar el documento.",
        provider=provider, model="synthetic-agent", max_iterations=8)
    assert result["metrics"]["iterations"] == 4
    assert provider.requests[2].json_schema["properties"]["action"]["enum"] == list(ACTION_NAMES)
    actions = InvestigationStore(knowledge.sessions, knowledge).actions(result["evaluation_id"])
    assert actions[0]["result"]["new_document_ids"]
    assert actions[1]["result"]["new_document_ids"] == []
    assert actions[2]["action"] == "read_document"
    engine.dispose()


def test_consecutive_direct_reads_can_make_progress(tmp_path):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    docs = knowledge.list_documents(grant["id"])["documents"]
    doc = next(knowledge.document(grant["id"], x["document_id"]) for x in docs if x["chunk_count"])
    _add_page_chunks(knowledge, grant["id"], doc)
    provider = ActionProvider([
        {"action": "read_document", "arguments": {"document_id": doc["document_id"], "offset": 0, "limit": 1}},
        {"action": "read_document", "arguments": {"document_id": doc["document_id"], "offset": 1, "limit": 1}},
        {"action": "finish_evaluation", "arguments": {"status": "partial", "conclusion": "No se resolvió el objetivo."}},
    ])
    result = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Leer el documento.",
        provider=provider, model="synthetic-agent", max_iterations=8)
    actions = InvestigationStore(knowledge.sessions, knowledge).actions(result["evaluation_id"])
    assert len(set(actions[0]["result"]["evidence_ids"] + actions[1]["result"]["evidence_ids"])) == 2
    assert provider.requests[1].json_schema["properties"]["action"]["enum"] == list(ACTION_NAMES)
    engine.dispose()


def test_empty_search_can_switch_strategy_and_recover(tmp_path, monkeypatch):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    rows = knowledge.search_chunks("memoria", grant_id=grant["id"], limit=2)
    assert rows
    calls = []
    def search(query, **kwargs):
        calls.append(query)
        return [] if len(calls) == 1 else rows
    monkeypatch.setattr(knowledge, "search_chunks", search)
    provider = ActionProvider([
        {"action": "search_evidence", "arguments": {"query": "consulta vacía"}},
        {"action": "list_documents", "arguments": {}},
        {"action": "search_evidence", "arguments": {"query": "memoria"}},
        {"action": "finish_evaluation", "arguments": {"status": "partial", "conclusion": "Queda investigación pendiente."}},
    ])
    result = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Buscar información.",
        provider=provider, model="synthetic-agent", max_iterations=8)
    assert result["evidence_ids"]
    assert calls == ["consulta vacía", "memoria"]
    assert provider.requests[1].json_schema["properties"]["action"]["enum"] == list(ACTION_NAMES)
    engine.dispose()


def test_invalid_memory_reference_allows_recovery_tools(tmp_path):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    rows = knowledge.search_chunks("memoria", grant_id=grant["id"], limit=1)
    assert rows
    provider = ActionProvider([
        {"action": "update_memory", "arguments": {"changes": {"findings": [{"statement": "Dato inventado.", "evidence_ids": []}]}}},
        {"action": "search_evidence", "arguments": {"query": "memoria"}},
        {"action": "update_memory", "arguments": {"changes": {"findings": [{"statement": "Requisito documentado.", "evidence_ids": ["E001"]}]}}},
        {"action": "finish_evaluation", "arguments": {"status": "partial", "conclusion": "El requisito se documenta en F001."}},
    ])
    result = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Revisar requisitos.",
        provider=provider, model="synthetic-agent", max_iterations=8)
    actions = InvestigationStore(knowledge.sessions, knowledge).actions(result["evaluation_id"])
    assert actions[0]["status"] == "error"
    assert actions[1]["action"] == "search_evidence"
    assert provider.requests[1].json_schema["properties"]["action"]["enum"] == list(ACTION_NAMES)
    assert result["findings"][0]["evidence_ids"]
    engine.dispose()


def test_empty_memory_update_does_not_force_finish_and_sufficient_requires_evidence(tmp_path):
    pipe, engine, knowledge, grant, _, _, tools = _tools(tmp_path)
    with pytest.raises(ValueError, match="hallazgos sustentados"):
        tools.update_memory({"coverage_status": "sufficient"})
    provider = ActionProvider([
        {"action": "update_memory", "arguments": {"changes": {"pending_questions": ["¿Qué documento contiene el dato?"]}}},
        {"action": "list_documents", "arguments": {}},
        {"action": "finish_evaluation", "arguments": {"status": "partial", "conclusion": "No se encontró evidencia suficiente."}},
    ])
    result = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Investigar un dato.",
        provider=provider, model="synthetic-agent", max_iterations=8)
    assert result["metrics"]["iterations"] == 3
    assert provider.requests[1].json_schema["properties"]["action"]["enum"] == list(ACTION_NAMES)
    engine.dispose()


def test_fingerprint_changes_with_effective_controller_prompt_and_preserves_history(tmp_path, monkeypatch):
    pipe, engine, knowledge, grant, store, _, _ = _tools(tmp_path)
    rows = knowledge.search_chunks("memoria", grant_id=grant["id"], limit=1)
    assert rows
    actions = [
        {"action": "search_evidence", "arguments": {"query": "memoria"}},
        {"action": "update_memory", "arguments": {"changes": {"findings": [{"statement": "Se requiere memoria técnica.", "evidence_ids": ["E001"]}]}}},
        {"action": "finish_evaluation", "arguments": {"status": "completed", "conclusion": "Se requiere memoria técnica según F001."}},
    ]
    first = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Investigar memoria técnica.",
        provider=ActionProvider(actions), model="synthetic-agent", max_iterations=8)
    assert first["status"] == "completed"
    provider = ActionProvider(actions)
    before, _ = investigation_configuration_fingerprint(knowledge, model="synthetic-agent", scope="focused", provider=provider)
    monkeypatch.setattr(controller_module, "SYSTEM_PROMPT", controller_module.SYSTEM_PROMPT + " Orientación alterada.")
    after, _ = investigation_configuration_fingerprint(knowledge, model="synthetic-agent", scope="focused", provider=provider)
    assert before != after
    second = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Investigar memoria técnica.",
        provider=provider, model="synthetic-agent", max_iterations=8)
    assert second["evaluation_id"] != first["evaluation_id"]
    with knowledge.sessions() as session:
        assert session.query(Investigation).filter(Investigation.objective == "Investigar memoria técnica.").count() == 2
    engine.dispose()


def test_budget_exhaustion_returns_partial_with_registered_findings(tmp_path):
    pipe, engine, knowledge, grant, _, _, _ = _tools(tmp_path)
    provider = ActionProvider([
        {"action": "search_evidence", "arguments": {"query": "memoria"}},
        {"action": "update_memory", "arguments": {"changes": {"findings": [{"statement": "Se requiere memoria técnica.", "evidence_ids": ["E001"]}]}}},
        {"action": "read_memory", "arguments": {}},
    ])
    result = investigate(knowledge=knowledge, source="bdns", identifier="B-1", objective="Investigar memoria técnica.",
        provider=provider, model="synthetic-agent", max_iterations=3)
    assert result["status"] == "partial"
    assert result["findings"] and "F001" in result["conclusion"]
    assert "budget" in result["termination_reason"] or "iteration" in result["termination_reason"]
    engine.dispose()


def test_document_inventory_projection_keeps_ids_and_pagination_for_next_action():
    value = {
        "documents": [{
            "document_id": "doc-1", "title": "Bases reguladoras", "role": "official_document",
            "chunk_count": 14, "processing_status": "processed", "private_payload": "discard",
        }],
        "total": 3,
        "offset": 0,
        "next_offset": 1,
        "new_document_ids": ["doc-1"],
        "inventory_seen_count": 1,
        "inventory_complete": False,
    }
    projected = _compact_recent_result(value)
    assert projected["documents"] == [{
        "document_id": "doc-1", "title": "Bases reguladoras", "role": "official_document",
        "chunk_count": 14, "processing_status": "processed",
    }]
    assert projected["document_inventory"] == {
        "total": 3, "offset": 0, "next_offset": 1, "new_document_ids": ["doc-1"],
        "inventory_seen_count": 1, "inventory_complete": False,
    }
    assert "private_payload" not in json.dumps(projected)


@pytest.mark.parametrize("with_evidence", [False, True])
def test_provider_reported_error_preserves_recovered_evidence(tmp_path, with_evidence):
    pipe, engine, knowledge, _, _, _, _ = _tools(tmp_path)
    try:
        class UnavailableProvider(ActionProvider):
            def generate(self, request):
                if with_evidence and not self.requests:
                    return super().generate(request)
                self.requests.append(request)
                return GenerationResult(
                    response="",
                    provider="fixture",
                    requested_model=request.model,
                    error={"type": "Unavailable", "message": "Servicio simulado caído"},
                )

        provider = UnavailableProvider([
            {"action": "search_evidence", "arguments": {"query": "memoria técnica"}},
        ])
        result = investigate(
            knowledge=knowledge,
            source="bdns",
            identifier="B-1",
            objective="Investigar la memoria técnica",
            provider=provider,
            model="synthetic-agent",
            max_iterations=4,
        )

        assert result["status"] == ("partial" if with_evidence else "interrupted")
        assert result["termination_reason"] == "provider_error"
        assert len(provider.requests) == (2 if with_evidence else 1)
        store = InvestigationStore(pipe.sessions, knowledge)
        assert store.result(result["evaluation_id"]) == result
        evidence = store.evidences(result["evaluation_id"])
        assert bool(evidence) is with_evidence
        assert store.actions(result["evaluation_id"])[-1]["error"]["type"] == "Unavailable"
    finally:
        engine.dispose()


def test_investigation_rejects_context_before_calling_provider(tmp_path):
    pipe, engine, knowledge, _, _, _, _ = _tools(tmp_path)
    try:
        provider = ActionProvider([])
        result = investigate(
            knowledge=knowledge,
            source="bdns",
            identifier="B-1",
            objective="Investigar requisitos documentales",
            provider=provider,
            model="synthetic-agent",
            context_window=256,
            max_tokens=128,
        )

        assert provider.requests == []
        assert result["status"] == "partial"
        assert result["technical_status"] == "context_budget_exceeded"
        assert result["coverage_limitations"]
        store = InvestigationStore(pipe.sessions, knowledge)
        assert store.manifest(result["evaluation_id"])["status"] == "partial"
        action, = store.actions(result["evaluation_id"])
        assert action["action"] == "context_preflight_rejected"
        assert action["error"]["preflight"]["fits"] is False
    finally:
        engine.dispose()
