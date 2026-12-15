"""Persistencia SQLite del dominio."""

from __future__ import annotations

import json
import threading
import uuid
from contextlib import nullcontext
from datetime import date, datetime, timezone

from sqlalchemy import select

from ..persistence.models import (
    ActionExecution,
    ApplicantProfile,
    Conversation,
    ConversationGrant,
    ConversationReference,
    ConversationResult,
    Evidence,
    Grant,
    Message,
    ModelInference,
    ProfileFact,
    ToolExecution,
    Turn,
)
from .artifacts import _artifact_evaluation_ids, _artifact_evidence_ids


def _now():
    return datetime.now(timezone.utc).isoformat()


def _jsonable(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


class ConversationStore:
    """Interfaz compatible con ChatController; el estado no sale de SQLite."""

    _locks = {}
    _guard = threading.Lock()

    def __init__(self, sessions, *, model_service_traced=False):
        self.sessions = sessions
        self.model_service_traced = model_service_traced

    def lock(self, conversation_id):
        if conversation_id is None:
            return nullcontext()
        with self._guard:
            return self._locks.setdefault(conversation_id, threading.RLock())

    def create(self, conversation_id=None):
        conversation_id = conversation_id or str(uuid.uuid4())
        state = {
            "conversation_id": conversation_id,
            "created_at": _now(),
            "updated_at": _now(),
            "messages": [],
            "profile": {"version": 0, "facts": {}},
            "profile_history": [],
            "recovered_calls": [],
            "recommended_calls": [],
            "selected_calls": [],
            "evaluated_calls": [],
            "results": [],
            "turns": [],
            "pending_questions": [],
            "turn_status": "idle",
            "reference_registry": {"calls": {}, "evidence": {}},
        }
        with self.sessions.begin() as s:
            s.add(Conversation(id=conversation_id, state=state))
        return state

    def load(self, conversation_id):
        with self.sessions() as s:
            row = s.get(Conversation, conversation_id)
            if row is None:
                raise FileNotFoundError(f"No existe la conversación {conversation_id}.")
            return dict(row.state or {})

    def save(self, conversation_id, data):
        data["updated_at"] = _now()
        data = _jsonable(data)
        with self.sessions.begin() as s:
            row = s.get(Conversation, conversation_id)
            if row is None:
                raise FileNotFoundError(conversation_id)
            row.state = data
            row.updated_at = datetime.now(timezone.utc)
            self._sync_turns(s, conversation_id, data)
            self._sync_messages(s, conversation_id, data)
            self._sync_profile(s, conversation_id, data)
            self._sync_grants(s, conversation_id, data)

    def _sync_messages(self, s, cid, data):
        for item in data.get("messages", []):
            if s.get(Message, item["message_id"]) is None:
                s.add(
                    Message(
                        id=item["message_id"],
                        conversation_id=cid,
                        turn_id=item.get("turn_id"),
                        role=item["role"],
                        content=item["content"],
                    )
                )

    def _sync_turns(self, s, cid, data):
        for seq, item in enumerate(data.get("turns", []), 1):
            row = s.get(Turn, item["turn_id"])
            if row is None:
                s.add(
                    Turn(
                        id=item["turn_id"],
                        conversation_id=cid,
                        sequence=seq,
                        status=item.get("status", "pending"),
                        attempt=item.get("attempt", 1),
                        retry_of_turn_id=item.get("retry_of_turn_id"),
                        logical_turn_id=item.get("logical_turn_id") or item["turn_id"],
                    )
                )
            else:
                row.status = item.get("status", "pending")
                row.finished_at = (
                    datetime.now(timezone.utc)
                    if row.status not in {"running", "pending"}
                    else None
                )
            if row is not None:
                row.attempt = item.get("attempt", 1)
                row.retry_of_turn_id = item.get("retry_of_turn_id")
                row.logical_turn_id = item.get("logical_turn_id") or item["turn_id"]

    def _sync_profile(self, s, cid, data):
        profile = data.get("profile") or {"version": 0, "facts": {}}
        version = profile.get("version", 0)
        row = s.scalar(
            select(ApplicantProfile).where(
                ApplicantProfile.conversation_id == cid,
                ApplicantProfile.version == version,
            )
        )
        if row is None:
            row = ApplicantProfile(
                id=str(uuid.uuid4()), conversation_id=cid, version=version
            )
            s.add(row)
            s.flush()
        s.execute(
            ProfileFact.__table__.delete().where(ProfileFact.profile_id == row.id)
        )
        for name, fact in (profile.get("facts") or {}).items():
            s.add(
                ProfileFact(
                    id=str(uuid.uuid4()),
                    profile_id=row.id,
                    name=name,
                    value={"value": fact.get("value")},
                    certainty=fact.get("certainty", "unknown"),
                )
            )
        for old in data.get("profile_history", []):
            oldrow = s.scalar(
                select(ApplicantProfile).where(
                    ApplicantProfile.conversation_id == cid,
                    ApplicantProfile.version == old.get("version"),
                )
            )
            if oldrow is None:
                oldrow = ApplicantProfile(
                    id=str(uuid.uuid4()),
                    conversation_id=cid,
                    version=old.get("version", 0),
                )
                s.add(oldrow)
                s.flush()
                for name, fact in old.get("facts", {}).items():
                    s.add(
                        ProfileFact(
                            id=str(uuid.uuid4()),
                            profile_id=oldrow.id,
                            name=name,
                            value={"value": fact.get("value")},
                            certainty=fact.get("certainty", "unknown"),
                        )
                    )

    def _sync_grants(self, s, cid, data):
        states = (
            ("recovered_calls", "recovered"),
            ("recommended_calls", "recommended"),
            ("selected_calls", "selected"),
            ("evaluated_calls", "evaluated"),
        )
        current = {
            (x.grant_id, x.state): x
            for x in s.scalars(
                select(ConversationGrant).where(
                    ConversationGrant.conversation_id == cid
                )
            )
        }
        for key, state in states:
            for item in data.get(key, []):
                grant = s.scalar(
                    select(Grant).where(
                        Grant.source_id == item.get("source"),
                        Grant.official_id
                        == str(item.get("call_id", item.get("identifier"))),
                    )
                )
                if grant and (grant.id, state) not in current:
                    s.add(
                        ConversationGrant(
                            id=str(uuid.uuid4()),
                            conversation_id=cid,
                            grant_id=grant.id,
                            state=state,
                        )
                    )

    def append_message(self, cid, role, content, *, turn_id=None):
        item = {
            "message_id": str(uuid.uuid4()),
            "role": role,
            "content": content,
            "at": _now(),
            "turn_id": turn_id or getattr(self, "active_turn_id", None),
        }
        data = self.load(cid)
        data.setdefault("messages", []).append(item)
        self.save(cid, data)
        return item

    def save_result(
        self,
        cid,
        kind,
        artifact,
        summary,
        *,
        profile_version=None,
        profile_fingerprint=None,
        turn_id=None,
    ):
        ref = {
            "result_id": "R" + uuid.uuid4().hex[:12],
            "kind": kind,
            "summary": summary,
            "artifact_file": "db://conversation-results",
            "profile_version": profile_version,
            "profile_fingerprint": profile_fingerprint,
            "turn_id": turn_id,
            "created_at": _now(),
        }
        with self.sessions.begin() as s:
            s.add(
                ConversationResult(
                    id=ref["result_id"],
                    conversation_id=cid,
                    kind=kind,
                    summary=summary,
                    artifact=_jsonable(artifact),
                    profile_version=profile_version,
                    profile_fingerprint=profile_fingerprint,
                    turn_id=turn_id,
                )
            )
        data = self.load(cid)
        data.setdefault("results", []).append(ref)
        self.save(cid, data)
        return ref

    def result(self, cid, result_id):
        data = self.load(cid)
        ref = next(
            (x for x in data.get("results", []) if x["result_id"] == result_id), None
        )
        if not ref:
            raise KeyError(result_id)
        with self.sessions() as s:
            result = s.get(ConversationResult, result_id)
            if result is None or result.conversation_id != cid:
                raise KeyError(result_id)
            return ref, result.artifact

    def call_reference(self, cid, source, call_id):
        data = self.load(cid)
        calls = data.setdefault(
            "reference_registry", {"calls": {}, "evidence": {}}
        ).setdefault("calls", {})
        key = f"{source}\0{call_id}"
        for ref, item in calls.items():
            if item.get("key") == key:
                return ref
        ref = f"C{len(calls) + 1:03d}"
        calls[ref] = {
            "key": key,
            "source": source,
            "call_id": str(call_id),
            "result_ids": [],
        }
        self.save(cid, data)
        with self.sessions.begin() as s:
            grant = s.scalar(
                select(Grant).where(
                    Grant.source_id == source, Grant.official_id == str(call_id)
                )
            )
            s.add(
                ConversationReference(
                    id=str(uuid.uuid4()),
                    conversation_id=cid,
                    grant_id=grant.id if grant else None,
                    label=ref,
                )
            )
        return ref

    def evidence_reference(
        self, cid, evaluation_id, evidence_id, result_id, *, call_ref=None
    ):
        record, artifact = self.result(cid, result_id)
        if (
            record.get("kind") not in {"investigation", "assessment"}
            or evaluation_id not in _artifact_evaluation_ids(artifact)
            or evidence_id not in _artifact_evidence_ids(record["kind"], artifact)
        ):
            raise ValueError(
                "La evidencia no pertenece al resultado conversacional indicado."
            )
        if call_ref:
            call = self.reference(cid, call_ref)
            origin = artifact.get("call") or artifact.get("official") or {}
            if (
                call.get("kind") != "call"
                or call.get("source") != origin.get("source")
                or str(call.get("call_id"))
                != str(origin.get("identifier") or origin.get("call_id"))
            ):
                raise ValueError(
                    "La convocatoria no coincide con la investigación de la evidencia."
                )
        data = self.load(cid)
        refs = data.setdefault(
            "reference_registry", {"calls": {}, "evidence": {}}
        ).setdefault("evidence", {})
        key = f"{evaluation_id}\0{evidence_id}"
        for ref, item in refs.items():
            if item.get("key") == key:
                if result_id not in item["result_ids"]:
                    item["result_ids"].append(result_id)
                    self.save(cid, data)
                if call_ref:
                    item["call_ref"] = call_ref
                    self.save(cid, data)
                return ref
        ref = f"E{len(refs) + 1:03d}"
        refs[ref] = {
            "key": key,
            "evaluation_id": evaluation_id,
            "evidence_id": evidence_id,
            "result_ids": [result_id],
        }
        if call_ref:
            refs[ref]["call_ref"] = call_ref
        self.save(cid, data)
        with self.sessions.begin() as s:
            from ..persistence.models import Investigation

            investigation = s.get(Investigation, evaluation_id)
            dbid = (
                (investigation.scope or {}).get("evidence_ids", {}).get(evidence_id)
                if investigation
                else None
            )
            evidence = s.get(Evidence, dbid) if dbid else None
            if evidence is None:
                raise ValueError(
                    "La evidencia no está persistida en la investigación de origen."
                )
            s.add(
                ConversationReference(
                    id=str(uuid.uuid4()),
                    conversation_id=cid,
                    evidence_id=evidence.id,
                    label=ref,
                )
            )
        return ref

    def link_call_reference_result(self, cid, ref_id, result_id):
        data = self.load(cid)
        item = data.get("reference_registry", {}).get("calls", {}).get(ref_id)
        if item is None:
            raise KeyError(ref_id)
        if result_id not in item.setdefault("result_ids", []):
            item["result_ids"].append(result_id)
            self.save(cid, data)

    def reference(self, cid, ref):
        registry = self.load(cid).get("reference_registry", {})
        for kind in ("calls", "evidence"):
            if ref in registry.get(kind, {}):
                return {"kind": kind[:-1], **registry[kind][ref]}
        raise KeyError(ref)

    def append_event(self, cid, event):
        with self.sessions.begin() as s:
            s.add(
                ToolExecution(
                    id=str(uuid.uuid4()),
                    conversation_id=cid,
                    turn_id=getattr(self, "active_turn_id", None),
                    name="event:" + event.get("event", "unknown"),
                    input=event.get("details", {}),
                    output=event,
                    status=event.get("status", "completed"),
                )
            )

    def append_log(self, cid, turn_id, iteration, value):
        action = value.get("action")
        with self.sessions.begin() as s:
            if action:
                action_input = value.get("arguments", {})
                if value.get("effective_arguments") is not None:
                    action_input = {
                        "arguments": action_input,
                        "effective_arguments": value["effective_arguments"],
                    }
                s.add(
                    ActionExecution(
                        id=str(uuid.uuid4()),
                        conversation_id=cid,
                        turn_id=turn_id,
                        name=action,
                        input=action_input,
                        output=value.get("result"),
                        status=value.get("status", "completed"),
                        error=json.dumps(value.get("error"), ensure_ascii=False)
                        if value.get("error")
                        else None,
                        latency_ms=value.get("elapsed_ms"),
                        attempts=[{"iteration": iteration, **value}],
                    )
                )
            elif not self.model_service_traced:
                s.add(
                    ModelInference(
                        id=str(uuid.uuid4()),
                        conversation_id=cid,
                        turn_id=turn_id,
                        requested_model=value.get("model", "unknown"),
                        effective_model=(value.get("effective_model") or {}).get("name")
                        if isinstance(value.get("effective_model"), dict)
                        else (str(value.get("effective_model") or "") or None),
                        tokens_input=value.get("input_tokens"),
                        tokens_output=value.get("output_tokens"),
                        latency_ms=value.get("latency_ms"),
                        status="failed" if value.get("error") else "complete",
                        error=json.dumps(value.get("error"), ensure_ascii=False)
                        if value.get("error")
                        else None,
                        attempts=[{"iteration": iteration, **value}],
                    )
                )

    def action_logs(self, cid):
        with self.sessions() as s:
            rows = s.scalars(
                select(ActionExecution)
                .where(ActionExecution.conversation_id == cid)
                .order_by(ActionExecution.created_at)
            )
            return [
                {**x.attempts[0], "turn_id": x.turn_id}
                for x in rows
                if x.attempts
            ]

    def list(self):
        with self.sessions() as s:
            return [
                dict(c.state or {})
                for c in s.scalars(
                    select(Conversation).order_by(Conversation.created_at.desc())
                )
            ]

    def select_call(self, conversation_id, source, call_id, title=None):
        state = self.load(conversation_id)
        selected = {"source": source, "call_id": str(call_id)}
        if title:
            selected["title"] = title
        if not any(
            x.get("source") == source and str(x.get("call_id")) == str(call_id)
            for x in state.setdefault("selected_calls", [])
        ):
            state["selected_calls"].append(selected)
            self.save(conversation_id, state)
