"""Persistencia SQLite del dominio."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from ..persistence.models import (
    ActionExecution,
    Chunk,
    DocumentRepresentation,
    DocumentObject,
    DocumentReference,
    Evidence,
    Finding,
    FindingEvidence,
    Grant,
    IndexedDocument,
    Investigation,
    ModelInference,
    PendingQuestion,
)


def _now():
    return datetime.now(timezone.utc).isoformat()


class InvestigationStore:
    """Persistencia de investigaciones sin almacenes de archivos auxiliares."""

    def __init__(
        self,
        sessions,
        knowledge,
        *,
        conversation_id=None,
        turn_id=None,
        model_service_traced=False,
    ):
        self.sessions = sessions
        self.knowledge = knowledge
        self.conversation_id = conversation_id
        self.turn_id = turn_id
        self.model_service_traced = model_service_traced

    def create(self, evaluation_id, manifest, memory):
        with self.sessions.begin() as s:
            grant = s.scalar(
                select(Grant).where(
                    Grant.source_id == manifest["call"]["source"],
                    Grant.official_id == str(manifest["call"]["identifier"]),
                )
            )
            if grant is None:
                raise KeyError("Convocatoria inexistente en el catálogo operativo.")
            row = Investigation(
                id=evaluation_id,
                grant_id=grant.id,
                document_fingerprint=manifest["document_identity"]["fingerprint"],
                status="pending",
                memory=memory,
                objective=manifest["objective"],
                scope={"scope": manifest["scope"], "manifest": manifest},
                configuration_fingerprint=manifest.get("configuration_fingerprint", ""),
            )
            s.add(row)

    def _row(self, s, eid):
        row = s.get(Investigation, eid)
        if row is None:
            raise KeyError(f"No existe la investigación {eid}.")
        return row

    def manifest(self, eid):
        with self.sessions() as s:
            row = self._row(s, eid)
            value = dict((row.scope or {}).get("manifest", {}))
            value["status"] = row.status
            value["document_identity"] = {"fingerprint": row.document_fingerprint}
            return value

    def memory(self, eid):
        with self.sessions() as s:
            return dict(self._row(s, eid).memory or {})

    def save_manifest(self, eid, value):
        with self.sessions.begin() as s:
            row = self._row(s, eid)
            row.status = value.get("status", row.status)
            scope = dict(row.scope or {})
            scope["manifest"] = value
            row.scope = scope

    def save_memory(self, eid, value):
        with self.sessions.begin() as s:
            row = self._row(s, eid)
            row.memory = value
            existing = {
                f.attributes.get("external_id"): f
                for f in s.scalars(
                    select(Finding).where(Finding.investigation_id == eid)
                )
            }
            for item in value.get("findings", []):
                ext = item["id"]
                finding = existing.get(ext)
                if finding is None:
                    finding = Finding(
                        id=str(uuid.uuid4()),
                        investigation_id=eid,
                        kind=item.get("kind", "requirement"),
                        text=item["statement"],
                        status="active",
                        attributes={**item, "external_id": ext},
                    )
                    s.add(finding)
                    s.flush()
                else:
                    finding.kind = item.get("kind", "requirement")
                    finding.text = item["statement"]
                    finding.attributes = {**item, "external_id": ext}
                s.execute(
                    FindingEvidence.__table__.delete().where(
                        FindingEvidence.finding_id == finding.id
                    )
                )
                for external_eid in item.get("evidence_ids", []):
                    evidence = self._evidence_by_external(s, eid, external_eid)
                    if evidence:
                        s.add(
                            FindingEvidence(
                                finding_id=finding.id,
                                evidence_id=evidence.id,
                                relation="supports",
                            )
                        )
            active = {item["id"] for item in value.get("findings", [])}
            for ext, finding in existing.items():
                if ext not in active:
                    finding.status = "retired"
            current = {
                q.text: q
                for q in s.scalars(
                    select(PendingQuestion).where(
                        PendingQuestion.investigation_id == eid
                    )
                )
            }
            for item in value.get("pending_questions", []):
                if item not in current:
                    s.add(
                        PendingQuestion(
                            id=str(uuid.uuid4()),
                            investigation_id=eid,
                            text=item,
                            status="open",
                        )
                    )
            for text, q in current.items():
                if text not in value.get("pending_questions", []):
                    q.status = "resolved"

    def append_action(self, eid, value):
        with self.sessions.begin() as s:
            self._row(s, eid)
            iteration = value.get("iteration")
            name = value.get("action", "unknown")
            found = s.scalar(
                select(ActionExecution.id)
                .where(
                    ActionExecution.name.like("investigation:%"),
                    ActionExecution.input["investigation_id"].as_string() == eid,
                    ActionExecution.input["iteration"].as_integer() == iteration,
                )
                .limit(1)
            )
            if found:
                return
            s.add(
                ActionExecution(
                    id=str(uuid.uuid4()),
                    conversation_id=self.conversation_id,
                    turn_id=self.turn_id,
                    name="investigation:" + name,
                    input={
                        "investigation_id": eid,
                        "iteration": iteration,
                        "arguments": value.get("arguments", {}),
                    },
                    output=value.get("result"),
                    status=value.get("status", "completed"),
                    error=json.dumps(value.get("error"), ensure_ascii=False)
                    if value.get("error")
                    else None,
                    attempts=[value],
                )
            )

    def actions(self, eid):
        with self.sessions() as session:
            rows = session.scalars(
                select(ActionExecution.attempts)
                .where(
                    ActionExecution.name.like("investigation:%"),
                    ActionExecution.input["investigation_id"].as_string() == eid,
                )
                .order_by(ActionExecution.created_at)
            )
            return sorted(
                (dict((attempts or [{}])[0]) for attempts in rows),
                key=lambda row: row.get("iteration", 0),
            )

    def append_evidence(self, eid, item):
        if not item.get("chunk_ids"):
            return
        provenance = (item.get("occurrences") or [{}])[0]
        with self.sessions.begin() as s:
            if self._evidence_by_external(s, eid, item["evidence_id"]):
                return
            rep_id = item.get("representation_id") or provenance.get(
                "representation_id"
            )
            if rep_id is None:
                chunk = s.get(Chunk, item["chunk_ids"][0])
                rep_id = (
                    s.scalar(
                        select(DocumentRepresentation.id)
                        .join(
                            IndexedDocument,
                            DocumentRepresentation.id
                            == IndexedDocument.representation_id,
                        )
                        .where(IndexedDocument.id == chunk.indexed_document_id)
                    )
                    if chunk
                    else None
                )
            if not rep_id:
                return
            evidence = Evidence(
                id=str(uuid.uuid4()),
                investigation_id=eid,
                representation_id=rep_id,
                chunk_id=item["chunk_ids"][0],
                capture_id=provenance.get("capture_id"),
                reference_id=provenance.get("reference_id"),
                quote=(item.get("text") or "")[:2000],
                locator=item.get("locator") or {},
            )
            s.add(evidence)
            row = self._row(s, eid)
            extra = dict(row.scope or {})
            external = dict(extra.get("evidence_ids", {}))
            external[item["evidence_id"]] = evidence.id
            extra["evidence_ids"] = external
            metadata = dict(extra.get("evidence_metadata", {}))
            metadata[item["evidence_id"]] = {
                "origin": item.get("origin"),
                "expanded_from": item.get("expanded_from"),
                "applicability": item.get("applicability"),
                "document_references": item.get("document_references", []),
            }
            extra["evidence_metadata"] = metadata
            row.scope = extra

    def _evidence_by_external(self, s, eid, external):
        row = self._row(s, eid)
        identity = (row.scope or {}).get("evidence_ids", {}).get(external)
        if identity is None:
            return None
        return next(
            (
                e
                for e in s.scalars(
                    select(Evidence).where(Evidence.investigation_id == eid)
                )
                if e.id == identity
            ),
            None,
        )

    def evidences(self, eid):
        with self.sessions() as s:
            row = self._row(s, eid)
            keys = (row.scope or {}).get("evidence_ids", {})
            metadata = (row.scope or {}).get("evidence_metadata", {})
            out = []
            for external, identity in keys.items():
                evidence = s.get(Evidence, identity)
                if not evidence:
                    continue
                chunk = s.get(Chunk, evidence.chunk_id)
                rep = s.get(DocumentRepresentation, evidence.representation_id)
                provenance = self.knowledge.get_chunk(evidence.chunk_id)
                reference = s.get(DocumentReference, evidence.reference_id)
                source_grant = s.get(Grant, reference.grant_id) if reference else None
                obj = s.get(DocumentObject, reference.object_id) if reference and reference.object_id else None
                reference_provenance = next(
                    (
                        p for p in provenance.get("provenance", [])
                        if p.get("capture_id") == evidence.capture_id
                        and p.get("reference_id") == evidence.reference_id
                    ),
                    {},
                )
                saved_metadata = metadata.get(external, {})
                filename = (
                    (reference.label if reference else None)
                    or (obj.original_path.rsplit("/", 1)[-1] if obj else None)
                )
                out.append(
                    {
                        "evidence_id": external,
                        "identity_key": identity,
                        "chunk_ids": [evidence.chunk_id],
                        "representation_id": evidence.representation_id,
                        "representation_sha256": rep.content_sha256 if rep else "",
                        "text": chunk.text if chunk else evidence.quote,
                        "text_fingerprint": chunk.content_hash if chunk else "",
                        "locator": evidence.locator,
                        "page_start": chunk.page_start if chunk else None,
                        "page_end": chunk.page_end if chunk else None,
                        "section_hierarchy": chunk.section_hierarchy if chunk else [],
                        "occurrences": [{
                            "capture_id": evidence.capture_id,
                            "reference_id": evidence.reference_id,
                            "provenance": reference_provenance.get("provenance", {}),
                        }],
                        "document_references": ([
                            {
                                "source": source_grant.source_id if source_grant else None,
                                "source_id": source_grant.official_id if source_grant else None,
                                "capture_id": evidence.capture_id,
                                "reference_id": evidence.reference_id,
                                "reference": reference.url if reference else None,
                                "file_name": filename,
                                "provenance": reference_provenance.get("provenance", {}),
                            }
                        ] if reference_provenance or reference else []),
                        "applicability": saved_metadata.get("applicability"),
                        "origin": saved_metadata.get("origin", "restored"),
                        "expanded_from": saved_metadata.get("expanded_from"),
                    }
                )
            return out

    def append_log(self, eid, iteration, value):
        if self.model_service_traced:
            return
        with self.sessions.begin() as s:
            prior = list(s.scalars(select(ModelInference)))
            if any(
                x.attempts
                and x.attempts[0].get("investigation_id") == eid
                and x.attempts[0].get("iteration") == iteration
                for x in prior
            ):
                return
            effective = value.get("effective_model")
            if isinstance(effective, dict):
                effective = effective.get("name") or effective.get("model")
            s.add(
                ModelInference(
                    id=str(uuid.uuid4()),
                    conversation_id=self.conversation_id,
                    turn_id=self.turn_id,
                    requested_model=value.get("model", "unknown"),
                    effective_model=effective,
                    tokens_input=value.get("input_tokens"),
                    tokens_output=value.get("output_tokens"),
                    latency_ms=value.get("latency_ms"),
                    status="failed" if value.get("error") else "complete",
                    error=json.dumps(value.get("error"), ensure_ascii=False)
                    if value.get("error")
                    else None,
                    attempts=[
                        {
                            "investigation_id": eid,
                            "iteration": iteration,
                            "prompt_version": "investigation-action-v1",
                            "record": value,
                        }
                    ],
                )
            )

    def logs(self, eid):
        with self.sessions() as s:
            rows = s.scalars(select(ModelInference).order_by(ModelInference.created_at))
            found = [
                x.attempts[0]["record"]
                for x in rows
                if x.attempts and x.attempts[0].get("investigation_id") == eid
            ]
            if self.model_service_traced and self.conversation_id:
                for row in s.scalars(
                    select(ModelInference)
                    .where(ModelInference.conversation_id == self.conversation_id)
                    .order_by(ModelInference.created_at)
                ):
                    trace = (row.attempts or [{}])[0].get("trace_context") or {}
                    if (
                        trace.get("agent") == "investigation"
                        and trace.get("investigation_id") == eid
                    ):
                        found.append(
                            {
                                "model": row.requested_model,
                                "effective_model": row.effective_model,
                                "input_tokens": row.tokens_input,
                                "output_tokens": row.tokens_output,
                                "latency_ms": row.latency_ms,
                                "error": row.error,
                                "preflight": row.attempts[0].get("preflight"),
                                "iteration": trace.get("iteration"),
                                "request": {
                                    "system_prompt": (
                                        row.attempts[0].get("effective_prompt") or [{}]
                                    )[0].get("content"),
                                    "user_prompt": (
                                        row.attempts[0].get("effective_prompt")
                                        or [{}, {}]
                                    )[-1].get("content"),
                                },
                            }
                        )
            return found

    def save_result(self, eid, value):
        with self.sessions.begin() as s:
            row = self._row(s, eid)
            scope = dict(row.scope or {})
            scope["result"] = value
            row.scope = scope
            row.status = value.get("status", row.status)

    def result(self, eid):
        with self.sessions() as s:
            return (self._row(s, eid).scope or {}).get("result")
