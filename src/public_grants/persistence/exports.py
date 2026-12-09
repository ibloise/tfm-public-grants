"""Exportación derivada de una conversación desde la base unificada."""

from __future__ import annotations

import csv
import json
import zipfile
from datetime import datetime
from io import BytesIO, StringIO

from sqlalchemy import select

from .models import (
    ActionExecution,
    Conversation,
    ConversationResult,
    DocumentObject,
    DocumentReference,
    Evidence,
    GrantCapture,
    GrantSearchRepresentation,
    Investigation,
    Message,
    ModelConfiguration,
    ModelInference,
    Turn,
)


def export_conversation_bundle(application, conversation_id):
    """Devuelve un ZIP autocontenido sin copiar originales ni dependencias históricas."""
    with application.sessions() as s:
        conversation = s.get(Conversation, conversation_id)
        if conversation is None:
            raise KeyError(conversation_id)
        state = conversation.state or {}
        messages = list(
            s.scalars(
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at)
            )
        )
        turns = list(
            s.scalars(
                select(Turn)
                .where(Turn.conversation_id == conversation_id)
                .order_by(Turn.sequence)
            )
        )
        results = list(
            s.scalars(
                select(ConversationResult)
                .where(ConversationResult.conversation_id == conversation_id)
                .order_by(ConversationResult.created_at)
            )
        )
        actions = list(
            s.scalars(
                select(ActionExecution)
                .where(ActionExecution.conversation_id == conversation_id)
                .order_by(ActionExecution.created_at)
            )
        )
        inferences = list(
            s.scalars(
                select(ModelInference)
                .where(ModelInference.conversation_id == conversation_id)
                .order_by(ModelInference.created_at)
            )
        )
        configurations = list(
            s.scalars(
                select(ModelConfiguration).where(ModelConfiguration.active.is_(True))
            )
        )
        artifacts = [(row, row.artifact or {}) for row in results]
        all_requirements = []
        verifications = []
        eligibility = []
        evidence = []
        candidate_rows = []
        snapshot = {}
        for result, artifact in artifacts:
            kind = result.kind
            if kind == "search":
                for rank, item in enumerate(artifact.get("candidates", []), 1):
                    candidate_rows.append(
                        {
                            "result_id": result.id,
                            "position": item.get("position", rank),
                            "source": item.get("source"),
                            "identifier": item.get("identifier", item.get("call_id")),
                            "title": item.get("title"),
                            "score": item.get("score"),
                            "lexical_position": item.get("lexical_position"),
                            "vector_position": item.get("vector_position"),
                            "temporal_state": item.get("temporal_state"),
                            "filters": artifact.get("effective_filters")
                            or artifact.get("requested_filters"),
                        }
                    )
                    rep_id = item.get("representation_id")
                    if rep_id:
                        rep = s.get(GrantSearchRepresentation, rep_id)
                        snapshot[
                            f"search:{result.id}:{item.get('source')}:{item.get('identifier')}"
                        ] = {
                            "source": item.get("source"),
                            "official_id": str(item.get("identifier")),
                            "representation_id": rep_id,
                            "fingerprint": rep.fingerprint if rep else None,
                            "search_filters": artifact.get("effective_filters")
                            or artifact.get("requested_filters"),
                        }
            if kind == "investigation":
                inv_id = artifact.get("evaluation_id")
                for finding in artifact.get("findings", []):
                    all_requirements.append(
                        {
                            "investigation_id": inv_id,
                            "requirement_id": finding.get("id"),
                            "statement": finding.get("statement"),
                            "kind": finding.get("kind"),
                            "obligation": finding.get("obligation"),
                            "conditions": finding.get("conditions"),
                            "exceptions": finding.get("exceptions"),
                            "evidence_ids": finding.get("evidence_ids"),
                        }
                    )
                if inv_id:
                    with application.sessions() as sx:
                        inv = sx.get(Investigation, inv_id)
                        if inv:
                            snapshot[inv_id] = {
                                "grant_id": inv.grant_id,
                                "fingerprint": inv.document_fingerprint,
                                "scope": inv.scope.get("scope")
                                if isinstance(inv.scope, dict)
                                else None,
                            }
                            evidence_rows = list(
                                sx.scalars(
                                    select(Evidence).where(
                                        Evidence.investigation_id == inv_id
                                    )
                                )
                            )
                            for ev in evidence_rows:
                                chunk = application.knowledge.get_chunk(
                                    ev.chunk_id, grant_id=inv.grant_id
                                )
                                ref = (
                                    sx.get(DocumentReference, ev.reference_id)
                                    if ev.reference_id
                                    else None
                                )
                                cap = (
                                    sx.get(GrantCapture, ev.capture_id)
                                    if ev.capture_id
                                    else None
                                )
                                obj = (
                                    sx.get(DocumentObject, ref.object_id)
                                    if ref and ref.object_id
                                    else None
                                )
                                evidence.append(
                                    {
                                        "investigation_id": inv_id,
                                        "evidence_id": ev.id,
                                        "quote": ev.quote,
                                        "chunk_id": ev.chunk_id,
                                        "chunk_text": chunk["text"],
                                        "representation_id": ev.representation_id,
                                        "capture_id": ev.capture_id,
                                        "capture_version": cap.version if cap else None,
                                        "reference_id": ev.reference_id,
                                        "document_label": ref.label if ref else None,
                                        "original_sha256": obj.sha256 if obj else None,
                                        "locator": ev.locator,
                                        "page_start": chunk["page_start"],
                                        "page_end": chunk["page_end"],
                                        "section_hierarchy": chunk["section_hierarchy"],
                                    }
                                )
            if kind == "assessment":
                for item in artifact.get("requirements", []):
                    req = item.get("requirement") or {}
                    ver = item.get("verification") or {}
                    out = item.get("outcome") or {}
                    all_requirements.append(
                        {
                            "investigation_id": artifact.get("investigation_id"),
                            "requirement_id": req.get("id"),
                            "statement": req.get("statement"),
                            "kind": req.get("kind"),
                            "obligation": req.get("obligation"),
                            "conditions": req.get("conditions"),
                            "exceptions": req.get("exceptions"),
                            "evidence_ids": req.get("evidence_ids"),
                        }
                    )
                    verifications.append(
                        {
                            "evaluation_id": artifact.get("evaluation_id"),
                            "requirement_id": req.get("id"),
                            "status": ver.get("global_status"),
                            "explanation": ver.get("explanation"),
                            "model": ver.get("model"),
                            "configuration_fingerprint": ver.get(
                                "configuration_fingerprint"
                            ),
                        }
                    )
                    eligibility.append(
                        {
                            "evaluation_id": artifact.get("evaluation_id"),
                            "requirement_id": req.get("id"),
                            "status": out.get("status"),
                            "justification": out.get("justification"),
                            "profile_facts_used": out.get("profile_facts_used"),
                            "additional_information_needed": out.get(
                                "additional_information_needed"
                            ),
                        }
                    )
        metrics = {
            "conversation_id": conversation_id,
            "turns": len(turns),
            "turn_statuses": {
                x.status: sum(y.status == x.status for y in turns) for x in turns
            },
            "action_count": len(actions),
            "inference_count": len(inferences),
            "tokens_input": sum(x.tokens_input or 0 for x in inferences),
            "tokens_output": sum(x.tokens_output or 0 for x in inferences),
            "latency_ms": sum(x.latency_ms or 0 for x in inferences),
            "errors": sum(bool(x.error) for x in inferences)
            + sum(bool(x.error) for x in actions),
            "reused_operations": sum(x.status == "reused" for x in actions),
        }
        model_config = {
            "application": application.config.model_dump(mode="json"),
            "effective_models": [
                {
                    "purpose": x.purpose,
                    "model": x.model,
                    "revision": x.revision,
                    "config": x.config,
                    "prompt_version": x.prompt_version,
                    "contract_version": x.contract_version,
                }
                for x in configurations
            ],
            "inferences": [
                {
                    "id": x.id,
                    "turn_id": x.turn_id,
                    "requested_model": x.requested_model,
                    "effective_model": x.effective_model,
                    "status": x.status,
                    "attempts": x.attempts,
                    "error": x.error,
                }
                for x in inferences
            ],
        }
        effective_recs = [
            x
            for x in state.get("recommended_calls", [])
            if x.get("recommendation_source") == "orchestrator"
        ]
        action_records = [
            {
                "turn_id": x.turn_id,
                "name": x.name,
                "input": x.input,
                "output": x.output,
                "status": x.status,
                "error": x.error,
                "latency_ms": x.latency_ms,
                "attempts": x.attempts,
            }
            for x in actions
        ]
    files = {}

    def jdump(value):
        return (
            json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n"
        ).encode()

    def jsonl(rows):
        return "".join(
            json.dumps(x, ensure_ascii=False, default=str) + "\n" for x in rows
        ).encode()

    def csv_bytes(rows, fields):
        stream = StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    k: json.dumps(v, ensure_ascii=False, default=str)
                    if isinstance(v, (dict, list))
                    else v
                    for k, v in row.items()
                }
            )
        return stream.getvalue().encode("utf-8-sig")

    files["messages.jsonl"] = jsonl(
        [
            {
                "id": x.id,
                "role": x.role,
                "content": x.content,
                "created_at": x.created_at,
                "turn_id": x.turn_id,
            }
            for x in messages
        ]
    )
    files["profile.json"] = jdump(
        {
            "current": state.get("profile", {}),
            "history": state.get("profile_history", []),
            "version_records": [
                {"version": x.version, "created_at": x.created_at}
                for x in application.conversation_data(conversation_id)["profiles"]
            ],
        }
    )
    files["search_results.csv"] = csv_bytes(
        candidate_rows,
        [
            "result_id",
            "position",
            "source",
            "identifier",
            "title",
            "score",
            "lexical_position",
            "vector_position",
            "temporal_state",
            "filters",
        ],
    )
    files["recommendations.csv"] = csv_bytes(
        effective_recs,
        ["source", "call_id", "title", "recommendation_source", "reason"],
    )
    files["requirements.csv"] = csv_bytes(
        all_requirements,
        [
            "investigation_id",
            "requirement_id",
            "statement",
            "kind",
            "obligation",
            "conditions",
            "exceptions",
            "evidence_ids",
        ],
    )
    files["verification.csv"] = csv_bytes(
        verifications,
        [
            "evaluation_id",
            "requirement_id",
            "status",
            "explanation",
            "model",
            "configuration_fingerprint",
        ],
    )
    files["eligibility.csv"] = csv_bytes(
        eligibility,
        [
            "evaluation_id",
            "requirement_id",
            "status",
            "justification",
            "profile_facts_used",
            "additional_information_needed",
        ],
    )
    files["evidence.jsonl"] = jsonl(evidence)
    files["actions.jsonl"] = jsonl(action_records)
    files["metrics.json"] = jdump(metrics)
    files["configuration.json"] = jdump(model_config)
    files["corpus_snapshot.json"] = jdump(
        {
            "investigations": snapshot,
            "captured_at": datetime.now().astimezone().isoformat(),
        }
    )
    report = [
        f"# Revisión de conversación {conversation_id}",
        "",
        f"Estado: {state.get('turn_status', 'unknown')}",
        f"Mensajes: {len(messages)} · Turnos/intent: {len(turns)} · Hallazgos/requisitos: {len(all_requirements)} · Evidencias: {len(evidence)}",
        "",
        "## Resumen de resultados",
        "",
    ]
    report.extend(f"- {row.kind}: {row.summary}" for row, _ in artifacts)
    report.extend(
        [
            "",
            "## Limitaciones",
            "",
            *["- " + str(x) for x in state.get("pending_questions", [])],
        ]
    )
    files["REPORT.md"] = ("\n".join(report) + "\n").encode("utf-8")
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return output.getvalue()
