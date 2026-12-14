"""Investigación documental persistida sobre el corpus común."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from difflib import SequenceMatcher

from sqlalchemy import func, or_, select

from ..persistence.models import (
    ActionExecution,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    Grant,
    GrantCapture,
    IndexedDocument,
    Investigation,
    Turn,
)
from .controller import InvestigationController
from .store import InvestigationStore, _now
from .tools import InvestigationTools


def investigation_fingerprint(knowledge, grant_id):
    """Fingerprint semántico y local; no depende de índices ni marcas temporales."""
    from hashlib import sha256

    from ..persistence.models import Chunk, ChunkOccurrence

    volatile = {
        "capturedat",
        "createdat",
        "updatedat",
        "fetchedat",
        "downloadedat",
        "retrievedat",
        "lastcheckedat",
        "fecharecepcion",
        "datecreated",
        "datechanged",
        "lastupdate",
        "lastupdated",
        "lastmodified",
        "modificationdate",
    }

    def stable(value):
        if isinstance(value, dict):
            return {
                k: stable(v)
                for k, v in sorted(value.items())
                if "".join(c.lower() for c in k if c.isalnum()) not in volatile
            }
        if isinstance(value, list):
            return [stable(x) for x in value]
        return value

    with knowledge.sessions() as s:
        row = s.get(Grant, grant_id)
        if row is None:
            raise KeyError(f"No existe la convocatoria {grant_id}.")
        capture = (
            knowledge._current_capture(s, grant_id)
            if hasattr(knowledge, "_current_capture")
            else s.scalar(
                select(GrantCapture)
                .where(GrantCapture.grant_id == grant_id)
                .order_by(GrantCapture.version.desc())
                .limit(1)
            )
        )
        refs = []
        if capture:
            for ref in s.scalars(
                select(DocumentReference).where(
                    DocumentReference.grant_id == grant_id,
                    DocumentReference.capture_id == capture.id,
                )
            ):
                obj = s.get(DocumentObject, ref.object_id) if ref.object_id else None
                refs.append(
                    {
                        "sha256": obj.sha256 if obj else None,
                        "url": ref.url,
                        "label": ref.label,
                        "role": ref.role,
                        "metadata": stable(ref.metadata_json or {}),
                        "resolved": bool(obj),
                    }
                )
        object_hashes = {x["sha256"] for x in refs if x["sha256"]}
        representations = []
        if object_hashes:
            for rep in s.scalars(
                select(DocumentRepresentation)
                .join(
                    IndexedDocument,
                    IndexedDocument.representation_id == DocumentRepresentation.id,
                )
                .join(Chunk, Chunk.indexed_document_id == IndexedDocument.id)
                .join(ChunkOccurrence, ChunkOccurrence.chunk_id == Chunk.id)
                .where(ChunkOccurrence.capture_id == capture.id)
            ):
                obj = s.get(DocumentObject, rep.object_id)
                if (
                    obj
                    and obj.sha256 in object_hashes
                    and rep.processor == knowledge.config.processing.processor
                    and rep.version == str(knowledge.config.processing.version)
                    and rep.config_hash == knowledge.retrieval._active_processing_hash()
                    and rep.kind in {"markdown", "docling_json"}
                ):
                    representations.append(
                        {
                            "object_sha256": obj.sha256,
                            "processor": rep.processor,
                            "version": rep.version,
                            "config_hash": rep.config_hash,
                            "kind": rep.kind,
                            "content_sha256": rep.content_sha256,
                        }
                    )
        official = {
            k: getattr(row, k)
            for k in (
                "source_id",
                "official_id",
                "title",
                "description",
                "program",
                "awarding_body",
                "opening_at",
                "closing_at",
                "indefinite_deadline",
                "deadline_original",
                "official_status",
                "budget_amount",
                "currency",
                "official_url",
            )
        }
        snapshot = {
            "grant": official,
            "capture_payload": stable(capture.raw_payload) if capture else {},
            "capture_coverage": {
                "document": capture.document_coverage,
                "regulatory": capture.regulatory_coverage,
            }
            if capture
            else None,
            "references": sorted(
                refs, key=lambda x: json.dumps(x, sort_keys=True, default=str)
            ),
            "representations": sorted(
                representations, key=lambda x: json.dumps(x, sort_keys=True)
            ),
            "processing": knowledge.retrieval._active_processing_hash(),
            "chunking": knowledge.retrieval._active_chunking_version(),
        }
    return sha256(
        json.dumps(
            snapshot,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        ).encode()
    ).hexdigest()


def investigation_configuration_fingerprint(knowledge, *, model, scope, provider=None, reuse_scope_id=None):
    from hashlib import sha256

    from ..retrieval.applicability import POLICY_VERSION
    from . import controller as controller_module
    from . import tools as tools_module

    identity = getattr(provider, "model_identity", None) or {"model": model}
    config_data = knowledge.config.model_dump(mode="json")
    payload = {
        "application": config_data,
        "model": model,
        "effective_model_identity": identity,
        "scope": scope,
        "prompt": controller_module.SYSTEM_PROMPT,
        "action_schema": controller_module.ACTION_SCHEMA,
        "controller_behavior_version": controller_module.CONTROLLER_BEHAVIOR_VERSION,
        "tool_behavior_version": tools_module.TOOL_BEHAVIOR_VERSION,
        "document_applicability_policy": POLICY_VERSION,
    }
    if reuse_scope_id is not None:
        payload["reuse_scope_id"] = reuse_scope_id
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest(), identity


def investigate(
    *,
    knowledge,
    source,
    identifier,
    objective,
    provider,
    model=None,
    max_iterations=12,
    evaluation_id=None,
    scope="focused",
    on_event=None,
    context_window=8192,
    max_tokens=1200,
    conversation_id=None,
    turn_id=None,
):
    """Ejecuta investigación documental sobre el corpus local."""
    if scope not in {"focused", "eligibility"}:
        raise ValueError("scope debe ser focused o eligibility.")
    grant = knowledge.get_grant(source, identifier)
    grant_id = grant["id"]
    preparation = knowledge.preparation(grant_id)
    fingerprint = investigation_fingerprint(knowledge, grant_id)
    context = {
        "source": source,
        "identifier": str(identifier),
        "title": grant.get("title"),
    }
    effective_model = model or knowledge.config.models.investigation
    config_fingerprint, model_identity = investigation_configuration_fingerprint(
        knowledge, model=effective_model, scope=scope, provider=provider,
        reuse_scope_id=(conversation_id if knowledge.conversation_scoped_investigation_reuse else None),
    )
    manifest = {
        "schema_version": "investigation-v1",
        "controller_version": InvestigationController.CONTROLLER_BEHAVIOR_VERSION,
        "evaluation_id": evaluation_id or str(uuid.uuid4()),
        "call": context,
        "objective": objective.strip(),
        "scope": scope,
        "model": model or knowledge.config.models.investigation,
        "call_context": context,
        "status": "initializing",
        "max_iterations": max_iterations,
        "iterations": 0,
        "document_identity": {"fingerprint": fingerprint},
        "created_at": _now(),
        "updated_at": _now(),
        "configuration_fingerprint": config_fingerprint,
        "model_identity": model_identity,
        "contract_version": "investigation-action-v1",
    }
    memory = {
        "evaluation_id": manifest["evaluation_id"],
        "call_id": str(identifier),
        "objective": objective.strip(),
        "findings": [],
        "pending_questions": [],
        "contradictions": [],
        "coverage_limitations": preparation.get("limitations", []),
        "coverage_status": "unknown",
        "updated_at": _now(),
    }
    traced = bool(getattr(provider, "model_service_traced", False))
    store = InvestigationStore(
        knowledge.sessions,
        knowledge,
        conversation_id=conversation_id,
        turn_id=turn_id,
        model_service_traced=traced,
    )
    if evaluation_id is None:
        with knowledge.sessions() as s:
            candidates = list(
                s.scalars(
                    select(Investigation)
                    .where(
                        Investigation.grant_id == grant_id,
                        Investigation.document_fingerprint == fingerprint,
                        Investigation.configuration_fingerprint == config_fingerprint,
                    )
                    .order_by(Investigation.created_at.desc())
                )
            )
        prior = next(
            (item for item in candidates if _same_objective(item.objective, objective)),
            None,
        )
        if prior and prior.status == "completed":
            cached = store.result(prior.id)
            if cached:
                return {
                    **cached,
                    "reused": True,
                    "reused_for_objective": objective.strip(),
                }
        if (
            prior
            and prior.status in {"partial", "failed", "interrupted"}
            and conversation_id
            and turn_id
        ):
            with knowledge.sessions() as s:
                same_turn = any(
                    (row.input or {}).get("investigation_id") == prior.id
                    for row in s.scalars(
                        select(ActionExecution).where(
                            ActionExecution.name.like("investigation:%"),
                            ActionExecution.conversation_id == conversation_id,
                            ActionExecution.turn_id == turn_id,
                        )
                    )
                )
            if same_turn:
                cached = store.result(prior.id)
                if cached:
                    return {
                        **cached,
                        "reused": True,
                        "reused_for_objective": objective.strip(),
                    }
        if prior:
            evaluation_id = prior.id
            manifest = store.manifest(evaluation_id)
            memory = store.memory(evaluation_id)
        else:
            store.create(manifest["evaluation_id"], manifest, memory)
    else:
        existing = store.manifest(evaluation_id)
        if (existing.get("call") or {}).get("source") != source or str(
            (existing.get("call") or {}).get("identifier")
        ) != str(identifier):
            raise ValueError("La investigación pertenece a otra convocatoria.")
        if (
            existing.get("objective") != objective.strip()
            or existing.get("scope") != scope
        ):
            raise ValueError("Identidad de investigación incompatible.")
        if existing.get("document_identity", {}).get("fingerprint") != fingerprint:
            raise ValueError(
                "Cambió la identidad documental; cree una investigación nueva."
            )
        if existing.get(
            "configuration_fingerprint"
        ) != config_fingerprint or existing.get("model") != (
            model or knowledge.config.models.investigation
        ):
            raise ValueError(
                "La configuración o identidad de modelo de la investigación no es compatible."
            )
        manifest = existing
        memory = store.memory(evaluation_id)
    tools = InvestigationTools(
        knowledge=knowledge,
        store=store,
        evaluation_id=manifest["evaluation_id"],
        source=source,
        call_id=identifier,
        call_context=context,
        memory=memory,
        objective=objective,
        context_window=context_window,
        max_generation_tokens=max_tokens,
    )
    controller = InvestigationController(
        store=store,
        evaluation_id=manifest["evaluation_id"],
        manifest=manifest,
        memory=memory,
        tools=tools,
        provider=provider,
        model=manifest["model"],
        model_identity=getattr(
            provider, "model_identity", {"model": manifest["model"]}
        ),
        context_window=context_window,
        max_tokens=max_tokens,
        on_event=on_event,
        turn_iteration_budget=max_iterations,
        turn_iterations_used=_turn_investigation_iterations(
            knowledge, conversation_id, turn_id
        ),
    )
    from ..observability import log_rss

    log_rss(
        "investigation_started",
        grant_id=grant_id,
        scope=scope,
        evaluation_id=manifest["evaluation_id"],
    )
    try:
        remaining = max(0, max_iterations - controller.turn_iterations_used)
        if remaining:
            result = controller.run(remaining)
        else:
            result = controller._record_terminal(
                "partial",
                f"Se agotó el presupuesto de {max_iterations} iteraciones de investigación de este turno.",
                "turn_iteration_budget_exhausted",
            )
    except Exception:
        log_rss(
            "investigation_failed",
            grant_id=grant_id,
            evaluation_id=manifest["evaluation_id"],
        )
        raise
    log_rss(
        "investigation_finished",
        grant_id=grant_id,
        evaluation_id=manifest["evaluation_id"],
        status=result.get("status") if isinstance(result, dict) else "unknown",
        findings=len(result.get("findings", [])) if isinstance(result, dict) else 0,
    )
    return result


def _turn_investigation_iterations(knowledge, conversation_id, turn_id):
    if not conversation_id or not turn_id:
        return 0
    with knowledge.sessions() as s:
        turn = s.get(Turn, turn_id)
        logical_id = (turn.logical_turn_id or turn.id) if turn else turn_id
        turns = select(Turn.id).where(
            Turn.conversation_id == conversation_id,
            or_(Turn.logical_turn_id == logical_id, Turn.id == turn_id),
        )
        return (
            s.scalar(
                select(func.count())
                .select_from(ActionExecution)
                .where(
                    ActionExecution.conversation_id == conversation_id,
                    ActionExecution.turn_id.in_(turns),
                    ActionExecution.name.like("investigation:%"),
                )
            )
            or 0
        )


def _same_objective(left, right):
    def tokens(value):
        normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
        normalized = "".join(
            char for char in normalized if not unicodedata.combining(char)
        )
        ignored = {
            "de",
            "del",
            "la",
            "el",
            "los",
            "las",
            "un",
            "una",
            "y",
            "o",
            "sobre",
            "para",
            "por",
            "en",
            "a",
            "the",
            "of",
            "and",
            "for",
            "to",
            "investiga",
            "investigar",
            "investigue",
            "revisar",
            "analiza",
            "analizar",
            "consulta",
            "consultar",
        }
        suffixes = (
            "aciones",
            "acion",
            "encias",
            "encia",
            "imientos",
            "imiento",
            "ales",
            "ario",
            "aria",
            "arios",
            "arias",
            "icos",
            "icas",
            "ico",
            "ica",
            "es",
            "s",
        )
        result = set()
        for word in re.findall(r"[a-z0-9]+", normalized):
            if word in ignored:
                continue
            for suffix in suffixes:
                if word.endswith(suffix) and len(word) - len(suffix) >= 4:
                    word = word[: -len(suffix)]
                    break
            result.add(word)
        return result

    first, second = tokens(left), tokens(right)
    if not first or not second:
        return False
    shared = len(first & second)
    overlap = shared / len(first | second)
    similarity = SequenceMatcher(
        None, " ".join(sorted(first)), " ".join(sorted(second))
    ).ratio()
    containment = shared / min(len(first), len(second))
    return (
        overlap >= 0.8
        or (shared >= 3 and containment >= 0.75)
        or (min(len(first), len(second)) >= 2 and similarity >= 0.86)
    )
