"""Servicios de lectura y operación para CLI y la interfaz Streamlit."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Collection
from pathlib import Path
from types import SimpleNamespace
from typing import Unpack

from sqlalchemy import func, select

from .assistant.store import ConversationStore
from .corpus.pipeline import CorpusPipeline
from .documents.docling import DoclingProcessor
from .knowledge import KnowledgeService
from .llm.runtime import ModelRuntime
from .persistence.config import ApplicationConfig, CorpusManifest
from .persistence.database import initialize_application, make_engine, session_factory
from .persistence.models import (
    AcquisitionError,
    ActionExecution,
    ApplicantProfile,
    Chunk,
    Conversation,
    ConversationResult,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    EligibilityEvaluation,
    Evidence,
    Finding,
    Grant,
    GrantCapture,
    GrantClassification,
    IndexedDocument,
    Investigation,
    Message,
    ModelInference,
    PipelineTask,
    RequirementAssessment,
    ToolExecution,
    Turn,
    Verification,
)
from .retrieval.query import GrantSearchFilters


class ApplicationService:
    """Fachada sin SQL de negocio en las vistas de Streamlit."""

    _pipeline_lock = threading.Lock()

    def __init__(self, config, manifest, sessions, *, pipeline=None,
                 allowed_grant_ids=None, conversation_scoped_investigation_reuse=False):
        self.config = config
        self.manifest = manifest
        self.sessions = sessions
        self.pipeline = pipeline or CorpusPipeline(config, manifest, sessions)
        self.knowledge = KnowledgeService(
            retrieval=self.pipeline.retrieval, storage=self.pipeline.storage
        )
        if allowed_grant_ids is not None:
            self.pipeline.retrieval.allowed_grant_ids = set(allowed_grant_ids)
            self.knowledge.allowed_grant_ids = set(allowed_grant_ids)
        self.knowledge.conversation_scoped_investigation_reuse = conversation_scoped_investigation_reuse
        self.storage = self.pipeline.storage
        self._embedding_provider = None

    @classmethod
    def open(
        cls,
        config_path="config/application.yaml",
        manifest_path="config/corpus.yaml",
        *,
        initialize=True,
    ):
        config = ApplicationConfig.load(config_path)
        manifest = CorpusManifest.load(manifest_path)
        if initialize:
            initialize_application(config.database, config.storage)
        engine = make_engine(config.database)
        return cls(config, manifest, session_factory(engine))

    def catalog(
        self,
        *,
        source=None,
        identifier=None,
        program=None,
        query=None,
        filters=None,
        limit=50,
        offset=0,
    ):
        if query and query.strip():
            rows = self.search_grants(
                query,
                source=source,
                identifier=identifier,
                limit=max(limit + offset, limit),
                **(filters or {}),
            )
            grants = [
                self._catalog_row(self.knowledge._grant_dict(x["grant"])) for x in rows
            ]
            if program:
                grants = [
                    x
                    for x in grants
                    if (x.get("program") or "").casefold() == program.casefold()
                ]
            return grants[offset : offset + limit]
        if filters:
            rows = [
                self.knowledge._grant_dict(x)
                for x in self.knowledge.catalog_grants(
                    source=source, identifier=identifier, **filters
                )
            ]
        elif identifier is not None:
            with self.sessions() as s:
                rows = [
                    self.knowledge._grant_dict(x)
                    for x in s.scalars(
                        select(Grant).where(
                            Grant.official_id == str(identifier),
                            *([Grant.source_id == source] if source else []),
                            *([Grant.id.in_(self.knowledge.allowed_grant_ids or {"__none__"})]
                              if self.knowledge.allowed_grant_ids is not None else []),
                        )
                    )
                ]
        else:
            rows = self.knowledge.list_grants(source=source)
        if program:
            rows = [
                x
                for x in rows
                if (x.get("program") or "").casefold() == program.casefold()
            ]
        return [self._catalog_row(x) for x in rows[offset : offset + limit]]

    def _catalog_row(self, row):
        characterization = self.knowledge.get_grant(
            row["source_id"], row["official_id"]
        ).get("characterization")
        return {
            **row,
            "characterization": characterization,
            "preparation": self.knowledge.preparation(row["id"]),
        }

    def ensure_embedding_provider(self):
        from .observability import log_rss

        if self.pipeline.embedding_provider is not None:
            return self.pipeline.embedding_provider
        from .retrieval.embeddings import SentenceTransformerProvider

        cfg = self.config.embedding
        log_rss("embedding_initialization_started", model=cfg.model, device=cfg.device)
        provider = SentenceTransformerProvider(
            cfg.model,
            revision=cfg.revision,
            device=cfg.device,
            allow_download=False,
            max_sequence_length=cfg.max_sequence_length,
            length_policy=cfg.length_policy,
            document_prefix=cfg.document_prefix,
            query_prefix=cfg.query_prefix,
        )
        actual = str(getattr(provider.model, "device", ""))
        if cfg.device == "cuda" and not actual.startswith("cuda"):
            raise RuntimeError(
                f"El modelo de embeddings se cargó en {actual}; la configuración requiere CUDA."
            )
        self._embedding_provider = provider
        self.pipeline.embedding_provider = provider
        log_rss("embedding_initialized", model=cfg.model, device=actual)
        return provider

    def search_grants(
        self, query: str, **filters: Unpack[GrantSearchFilters]
    ) -> list[dict]:
        self.ensure_embedding_provider()
        return self.knowledge.search_grants(query, **filters)

    def search_chunks(
        self,
        query: str,
        *,
        grant_id: str | None = None,
        capture_id: str | None = None,
        representation_ids: Collection[str] | None = None,
        limit: int | None = 10,
    ) -> list[dict]:
        self.ensure_embedding_provider()
        return self.knowledge.search_chunks(
            query,
            grant_id=grant_id,
            capture_id=capture_id,
            representation_ids=representation_ids,
            limit=limit,
        )

    def grant_detail(self, source, identifier):
        grant = self.knowledge.get_grant(source, identifier)
        grant_id = grant["id"]
        with self.sessions() as s:
            captures = self.knowledge.grant_documents(grant_id)
            investigations = list(
                s.scalars(
                    select(Investigation)
                    .where(Investigation.grant_id == grant_id)
                    .order_by(Investigation.created_at.desc())
                )
            )
            findings = []
            evidences = []
            verifications = []
            assessments = []
            for inv in investigations:
                finding_rows = list(
                    s.scalars(select(Finding).where(Finding.investigation_id == inv.id))
                )
                findings.extend(
                    {
                        "investigation_id": inv.id,
                        "id": f.id,
                        "kind": f.kind,
                        "text": f.text,
                        "status": f.status,
                        "attributes": f.attributes,
                    }
                    for f in finding_rows
                )
                for evidence in s.scalars(
                    select(Evidence).where(Evidence.investigation_id == inv.id)
                ):
                    chunk = self.knowledge.get_chunk(evidence.chunk_id)
                    evidences.append(
                        {
                            "id": evidence.id,
                            "quote": evidence.quote,
                            "locator": evidence.locator,
                            "chunk": chunk,
                            "capture_id": evidence.capture_id,
                            "reference_id": evidence.reference_id,
                        }
                    )
                verifications.extend(
                    {
                        "id": v.id,
                        "finding_id": v.finding_id,
                        "model": v.verifier_model,
                        "status": v.status,
                        "result": v.result,
                    }
                    for v in s.scalars(
                        select(Verification).where(
                            Verification.investigation_id == inv.id
                        )
                    )
                )
            evaluations = list(
                s.scalars(
                    select(EligibilityEvaluation)
                    .where(EligibilityEvaluation.grant_id == grant_id)
                    .order_by(EligibilityEvaluation.created_at.desc())
                )
            )
            for evaluation in evaluations:
                assessments.extend(
                    {
                        "evaluation_id": evaluation.id,
                        "status": x.status,
                        "detail": x.detail,
                    }
                    for x in s.scalars(
                        select(RequirementAssessment).where(
                            RequirementAssessment.evaluation_id == evaluation.id
                        )
                    )
                )
        return {
            **grant,
            "preparation": self.knowledge.preparation(grant_id),
            "captures": captures,
            "investigations": [
                {
                    "id": x.id,
                    "status": x.status,
                    "objective": x.objective,
                    "scope": x.scope,
                    "memory": x.memory,
                    "document_fingerprint": x.document_fingerprint,
                    "configuration_fingerprint": x.configuration_fingerprint,
                }
                for x in investigations
            ],
            "findings": findings,
            "evidences": evidences,
            "verifications": verifications,
            "eligibility_evaluations": [
                {
                    "id": x.id,
                    "status": x.status,
                    "profile_id": x.profile_id,
                    "result": x.result,
                    "created_at": x.created_at,
                }
                for x in evaluations
            ],
            "requirement_assessments": assessments,
        }

    def catalog_filters(self):
        with self.sessions() as s:
            return {
                "sources": list(
                    s.scalars(
                        select(Grant.source_id).distinct().order_by(Grant.source_id)
                    )
                ),
                "programs": list(
                    s.scalars(
                        select(Grant.program)
                        .where(Grant.program.is_not(None))
                        .distinct()
                        .order_by(Grant.program)
                    )
                ),
            }

    def corpus_overview(self):
        grants = self.knowledge.list_grants()
        statuses = self.pipeline.status()
        counts = Counter(x.get("acquisition") for x in statuses)
        coverage = {
            key: sum(int(x.get(key, 0) or 0) for x in statuses)
            for key in (
                "known_references",
                "downloaded_documents",
                "pending_external_references",
                "excluded_policy_references",
                "processable_documents",
                "pending_documents",
                "failed_conversions",
                "unsupported_documents",
                "excluded_web_pages",
                "processed_documents",
                "chunks",
                "lexical_chunks",
                "vector_chunks",
            )
        }
        coverage["characterized_grants"] = sum(
            x.get("characterization") == "ready" for x in statuses
        )
        coverage["prepared_for_discovery"] = sum(
            x.get("discovery") == "ready" for x in statuses
        )
        coverage["prepared_for_investigation"] = sum(
            x.get("documentary_investigation") == "ready" for x in statuses
        )
        return {
            "database": str(Path(self.config.database).resolve()),
            "storage": str(Path(self.config.storage).resolve()),
            "grant_count": len(grants),
            "recoverable": sum(bool(x.get("discovery") == "ready") for x in statuses),
            "pending": sum(bool(x.get("discovery") != "ready") for x in statuses),
            "statuses": statuses,
            "by_source": {
                source: {
                    "grants": sum(x["source_id"] == source for x in grants),
                    "recoverable": sum(
                        x.get("source_id") == source and x.get("discovery") == "ready"
                        for x in statuses
                    ),
                    **{
                        key: sum(
                            int(x.get(key, 0) or 0)
                            for x in statuses
                            if x.get("source_id") == source
                        )
                        for key in (
                            "known_references",
                            "downloaded_documents",
                            "pending_external_references",
                            "excluded_policy_references",
                            "processable_documents",
                            "pending_documents",
                            "failed_conversions",
                            "unsupported_documents",
                            "excluded_web_pages",
                            "processed_documents",
                            "chunks",
                            "lexical_chunks",
                            "vector_chunks",
                        )
                    },
                    "characterized_grants": sum(
                        x.get("source_id") == source
                        and x.get("characterization") == "ready"
                        for x in statuses
                    ),
                    "investigation_ready": sum(
                        x.get("source_id") == source
                        and x.get("documentary_investigation") == "ready"
                        for x in statuses
                    ),
                }
                for source in sorted({g["source_id"] for g in grants})
            },
            "counts": self._entity_counts(),
            "coverage": coverage,
            "acquisition_states": dict(counts),
            "errors": self._pending_errors(),
        }

    def _entity_counts(self):
        models = {
            "captures": GrantCapture,
            "references": DocumentReference,
            "objects": DocumentObject,
            "representations": DocumentRepresentation,
            "chunks": Chunk,
            "indexed_documents": IndexedDocument,
            "characterizations": GrantClassification,
            "investigations": Investigation,
            "findings": Finding,
            "evidences": Evidence,
            "verifications": Verification,
            "evaluations": EligibilityEvaluation,
            "inferences": ModelInference,
            "actions": ActionExecution,
            "tools": ToolExecution,
        }
        with self.sessions() as s:
            return {
                k: s.scalar(select(func.count()).select_from(v))
                for k, v in models.items()
            }

    def _pending_errors(self):
        with self.sessions() as s:
            acquisition = list(
                s.scalars(
                    select(AcquisitionError)
                    .order_by(AcquisitionError.occurred_at.desc())
                    .limit(100)
                )
            )
            pipeline = list(
                s.scalars(
                    select(PipelineTask)
                    .where(PipelineTask.status.in_(["failed", "error"]))
                    .order_by(PipelineTask.updated_at.desc())
                    .limit(100)
                )
            )
        return [
            {
                "kind": "acquisition",
                "id": x.id,
                "code": x.code,
                "detail": x.detail,
                "grant_id": x.grant_id,
            }
            for x in acquisition
        ] + [
            {
                "kind": "pipeline",
                "id": x.id,
                "stage": x.stage,
                "detail": x.error,
                "grant_id": x.grant_id,
            }
            for x in pipeline
        ]

    def create_conversation(self):
        return ConversationStore(self.sessions).create()

    def conversation_state(self, conversation_id):
        return ConversationStore(self.sessions).load(conversation_id)

    def select_call_context(self, conversation_id, source, call_id, title=None):
        ConversationStore(self.sessions).select_call(
            conversation_id, source, call_id, title
        )

    def edit_profile(self, conversation_id, field, value, certainty, *, remove=False):
        store = ConversationStore(self.sessions)
        state = store.load(conversation_id)
        old = state.get("profile", {"version": 0, "facts": {}})
        state.setdefault("profile_history", []).append(old)
        facts = dict(old.get("facts", {}))
        if remove:
            facts.pop(field, None)
        else:
            facts[field] = {"value": value, "certainty": certainty}
        state["profile"] = {"version": old.get("version", 0) + 1, "facts": facts}
        store.save(conversation_id, state)

    def run_assistant_turn(
        self, *, conversation_id, message, retry_turn_id=None, on_event=None
    ):
        from .assistant.service import run_turn

        self.ensure_embedding_provider()
        return run_turn(
            knowledge=self.knowledge,
            conversation_id=conversation_id,
            message=message,
            model_service=ModelRuntime(self.config, self.sessions),
            retry_turn_id=retry_turn_id,
            on_event=on_event,
        )

    def get_chunk(self, chunk_id, *, grant_id=None):
        return self.knowledge.get_chunk(chunk_id, grant_id=grant_id)

    def status(self, *, source=None, identifier=None):
        return self.pipeline.status(source=source, identifier=identifier)

    def conversation_data(
        self, conversation_id, *, debug_turn_id=None, include_artifacts=False
    ):
        from sqlalchemy.orm import load_only

        store = ConversationStore(self.sessions)
        state = store.load(conversation_id)
        with self.sessions() as s:
            turns = list(
                s.scalars(
                    select(Turn)
                    .where(Turn.conversation_id == conversation_id)
                    .order_by(Turn.sequence)
                )
            )
            messages = list(
                s.scalars(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.created_at)
                )
            )
            profiles = list(
                s.scalars(
                    select(ApplicantProfile)
                    .where(ApplicantProfile.conversation_id == conversation_id)
                    .order_by(ApplicantProfile.version)
                )
            )
            result_columns = [
                ConversationResult.id,
                ConversationResult.kind,
                ConversationResult.summary,
                ConversationResult.profile_version,
                ConversationResult.profile_fingerprint,
                ConversationResult.turn_id,
                ConversationResult.created_at,
            ]
            if include_artifacts:
                result_columns.append(ConversationResult.artifact)
            result_query = select(*result_columns).where(
                ConversationResult.conversation_id == conversation_id
            )
            if include_artifacts and debug_turn_id:
                result_query = result_query.where(
                    ConversationResult.turn_id == debug_turn_id
                )
            rows = s.execute(result_query.order_by(ConversationResult.created_at)).all()
            results = []
            for row in rows:
                result_data = dict(row._mapping)
                artifact = result_data.pop("artifact", None)
                results.append(SimpleNamespace(**result_data, artifact=artifact))
            actions = list(
                s.scalars(
                    select(ActionExecution)
                    .options(
                        load_only(
                            ActionExecution.id,
                            ActionExecution.turn_id,
                            ActionExecution.name,
                            ActionExecution.output,
                            ActionExecution.status,
                            ActionExecution.input,
                            ActionExecution.error,
                            ActionExecution.latency_ms,
                            ActionExecution.created_at,
                        )
                    )
                    .where(
                        ActionExecution.conversation_id == conversation_id,
                        ActionExecution.name == "respond",
                    )
                    .order_by(ActionExecution.created_at)
                )
            )
            events = []
            inferences = []
            investigations = []
            if debug_turn_id:
                actions = list(
                    s.scalars(
                        select(ActionExecution)
                        .where(
                            ActionExecution.conversation_id == conversation_id,
                            ActionExecution.turn_id == debug_turn_id,
                        )
                        .order_by(ActionExecution.created_at)
                    )
                )
                events = list(
                    s.scalars(
                        select(ToolExecution)
                        .where(
                            ToolExecution.conversation_id == conversation_id,
                            ToolExecution.turn_id == debug_turn_id,
                        )
                        .order_by(ToolExecution.created_at)
                    )
                )
                inferences = list(
                    s.scalars(
                        select(ModelInference)
                        .where(
                            ModelInference.conversation_id == conversation_id,
                            ModelInference.turn_id == debug_turn_id,
                        )
                        .order_by(ModelInference.created_at)
                    )
                )
                investigations = list(
                    s.scalars(
                        select(Investigation)
                        .join(Grant, Investigation.grant_id == Grant.id)
                        .join(
                            EligibilityEvaluation,
                            EligibilityEvaluation.grant_id == Grant.id,
                        )
                        .where(EligibilityEvaluation.conversation_id == conversation_id)
                        .distinct()
                    )
                )
            action_by_turn = {
                row.turn_id: row
                for row in s.execute(
                    select(
                        ActionExecution.turn_id,
                        func.count(ActionExecution.id).label("count"),
                        func.sum(
                            ActionExecution.status.in_(["recovered", "retried"])
                        ).label("recoveries"),
                        func.sum(ActionExecution.status.in_(["failed", "error"])).label(
                            "failures"
                        ),
                    )
                    .where(ActionExecution.conversation_id == conversation_id)
                    .group_by(ActionExecution.turn_id)
                )
            }
            inference_by_turn = {
                row.turn_id: row
                for row in s.execute(
                    select(
                        ModelInference.turn_id,
                        func.count(ModelInference.id).label("count"),
                        func.coalesce(func.sum(ModelInference.tokens_input), 0).label(
                            "tokens_input"
                        ),
                        func.coalesce(func.sum(ModelInference.tokens_output), 0).label(
                            "tokens_output"
                        ),
                        func.coalesce(func.sum(ModelInference.latency_ms), 0).label(
                            "latency_ms"
                        ),
                    )
                    .where(ModelInference.conversation_id == conversation_id)
                    .group_by(ModelInference.turn_id)
                )
            }
            summaries = []
            for turn in turns:
                action_metrics = action_by_turn.get(turn.id)
                inference_metrics = inference_by_turn.get(turn.id)
                summaries.append(
                    {
                        "turn_id": turn.id,
                        "status": turn.status,
                        "actions": action_metrics.count if action_metrics else 0,
                        "recoveries": (action_metrics.recoveries or 0)
                        if action_metrics
                        else 0,
                        "terminal_failures": (action_metrics.failures or 0)
                        if action_metrics
                        else 0,
                        "inferences": inference_metrics.count
                        if inference_metrics
                        else 0,
                        "tokens_input": inference_metrics.tokens_input
                        if inference_metrics
                        else 0,
                        "tokens_output": inference_metrics.tokens_output
                        if inference_metrics
                        else 0,
                        "latency_ms": inference_metrics.latency_ms
                        if inference_metrics
                        else 0,
                    }
                )
            counts = s.execute(
                select(
                    func.count(ModelInference.id),
                    func.coalesce(func.sum(ModelInference.tokens_input), 0),
                    func.coalesce(func.sum(ModelInference.tokens_output), 0),
                    func.coalesce(func.sum(ModelInference.latency_ms), 0),
                ).where(ModelInference.conversation_id == conversation_id)
            ).one()
            action_counts = s.execute(
                select(
                    func.count(ActionExecution.id),
                    func.sum(ActionExecution.status.in_(["recovered", "retried"])),
                    func.sum(ActionExecution.status.in_(["failed", "error"])),
                ).where(ActionExecution.conversation_id == conversation_id)
            ).one()
            conversation_metrics = {
                "turns": len(turns),
                "actions": action_counts[0],
                "inferences": counts[0],
                "tokens_input": counts[1],
                "tokens_output": counts[2],
                "latency_ms": counts[3],
                "recoveries": action_counts[1] or 0,
                "terminal_failures": (action_counts[2] or 0),
            }
            investigation_metrics = []
            for investigation in {x.id: x for x in investigations}.values():
                inv_actions = [
                    x
                    for x in actions
                    if (x.input or {}).get("investigation_id") == investigation.id
                ]
                inv_inferences = [
                    x
                    for x in inferences
                    if any(
                        (attempt.get("trace_context") or {}).get("investigation_id")
                        == investigation.id
                        or attempt.get("investigation_id") == investigation.id
                        for attempt in (x.attempts or [])
                    )
                ]
                investigation_metrics.append(
                    {
                        "investigation_id": investigation.id,
                        "status": investigation.status,
                        "actions": len(inv_actions),
                        "inferences": len(inv_inferences),
                        "tokens_input": sum(
                            x.tokens_input or 0 for x in inv_inferences
                        ),
                        "tokens_output": sum(
                            x.tokens_output or 0 for x in inv_inferences
                        ),
                        "latency_ms": sum(x.latency_ms or 0 for x in inv_inferences),
                        "errors": sum(
                            x.status in {"failed", "error"} for x in inv_actions
                        )
                        + sum(x.status in {"failed", "error"} for x in inv_inferences),
                    }
                )
        return {
            "state": state,
            "turns": turns,
            "messages": messages,
            "profiles": profiles,
            "results": results,
            "actions": actions,
            "events": events,
            "inferences": inferences,
            "conversation_metrics": conversation_metrics,
            "turn_metrics": summaries,
            "investigation_metrics": investigation_metrics,
        }

    def conversation_results(self, conversation_id, turn_id):
        from .observability import log_rss

        log_rss("conversation_artifacts_loading", turn_id=turn_id)
        with self.sessions() as s:
            results = list(
                s.scalars(
                    select(ConversationResult)
                    .where(
                        ConversationResult.conversation_id == conversation_id,
                        ConversationResult.turn_id == turn_id,
                    )
                    .order_by(ConversationResult.created_at)
                )
            )
        log_rss(
            "conversation_artifacts_loaded", turn_id=turn_id, artifacts=len(results)
        )
        return results

    def list_conversations(self):
        with self.sessions() as s:
            return [
                {"id": x.id, "updated_at": x.updated_at, "status": x.status}
                for x in s.execute(
                    select(
                        Conversation.id, Conversation.updated_at, Conversation.status
                    ).order_by(Conversation.updated_at.desc())
                )
            ]

    def reference_detail(self, conversation_id, label):
        store = ConversationStore(self.sessions)
        ref = store.reference(conversation_id, label)
        if ref["kind"] == "call":
            return {
                "kind": "call",
                "reference": label,
                "results": [
                    store.result(conversation_id, x)[1]
                    for x in ref.get("result_ids", [])
                ],
            }
        details = []
        for result_id in ref.get("result_ids", []):
            _, artifact = store.result(conversation_id, result_id)
            for finding in artifact.get("findings", []):
                if label in finding.get("evidence_references", []):
                    details.append(finding)
            evidence_ids = ref.get("evidence_ids") or (
                [ref["evidence_id"]] if ref.get("evidence_id") else []
            )
            evaluation_id = ref.get("evaluation_id")
            if evaluation_id and evidence_ids:
                from .investigation.service import InvestigationStore

                for evidence in InvestigationStore(
                    self.sessions, self.knowledge
                ).evidences(evaluation_id):
                    if evidence["evidence_id"] in evidence_ids:
                        with self.sessions() as s:
                            inv = s.get(Investigation, evaluation_id)
                            db_eid = (
                                (inv.scope or {})
                                .get("evidence_ids", {})
                                .get(evidence["evidence_id"])
                                if inv
                                else None
                            )
                            db_evidence = s.get(Evidence, db_eid) if db_eid else None
                            docref = (
                                s.get(DocumentReference, db_evidence.reference_id)
                                if db_evidence and db_evidence.reference_id
                                else None
                            )
                            obj = (
                                s.get(DocumentObject, docref.object_id)
                                if docref and docref.object_id
                                else None
                            )
                            cap = (
                                s.get(GrantCapture, db_evidence.capture_id)
                                if db_evidence and db_evidence.capture_id
                                else None
                            )
                            rep = (
                                s.get(
                                    DocumentRepresentation,
                                    db_evidence.representation_id,
                                )
                                if db_evidence
                                else None
                            )
                        evidence = {
                            **evidence,
                            "original_path": obj.original_path if obj else None,
                            "document_label": (
                                docref.label
                                if docref and docref.label
                                else f"Documento {obj.sha256[:12]}"
                                if obj
                                else None
                            ),
                            "document_url": docref.url if docref else None,
                            "capture_version": cap.version if cap else None,
                            "representation_path": rep.path if rep else None,
                        }
                        details.append(
                            {
                                "evidence": evidence,
                                "expanded": self.knowledge.get_chunk(
                                    evidence["chunk_ids"][0]
                                ),
                            }
                        )
        return {"kind": "evidence", "reference": label, "details": details}

    def evidence_detail(self, evaluation_id, evidence_id):
        """Resuelve una evidencia persistida sin depender del artefacto que la citó."""
        from .investigation.service import InvestigationStore

        rows = InvestigationStore(self.sessions, self.knowledge).evidences(
            evaluation_id
        )
        item = next((x for x in rows if x.get("evidence_id") == evidence_id), None)
        if item is None:
            raise KeyError(f"No existe la evidencia {evidence_id} en {evaluation_id}.")
        with self.sessions() as session:
            investigation = session.get(Investigation, evaluation_id)
            db_id = (
                (investigation.scope or {}).get("evidence_ids", {}).get(evidence_id)
                if investigation
                else None
            )
            evidence = session.get(Evidence, db_id) if db_id else None
            reference = (
                session.get(DocumentReference, evidence.reference_id)
                if evidence and evidence.reference_id
                else None
            )
            obj = (
                session.get(DocumentObject, reference.object_id)
                if reference and reference.object_id
                else None
            )
            capture = (
                session.get(GrantCapture, evidence.capture_id)
                if evidence and evidence.capture_id
                else None
            )
            representation = (
                session.get(DocumentRepresentation, evidence.representation_id)
                if evidence
                else None
            )
            grant = (
                session.get(Grant, investigation.grant_id) if investigation else None
            )
            official_url = grant.official_url if grant else None
        return {
            **item,
            "original_path": obj.original_path if obj else None,
            "document_label": (
                reference.label
                if reference and reference.label
                else f"Documento {obj.sha256[:12]}"
                if obj
                else None
            ),
            "document_url": reference.url if reference else None,
            "capture_version": capture.version if capture else None,
            "representation_path": representation.path if representation else None,
            "official_url": official_url,
        }

    def open_original(self, relative_path):
        path = Path(relative_path)
        path = path if path.is_absolute() else self.storage.root / path
        resolved = path.resolve()
        root = self.storage.root.resolve()
        if root not in resolved.parents:
            raise ValueError("Ruta fuera del almacén documental.")
        return resolved.read_bytes()

    def update_models(self, models, *, config_path="config/application.yaml"):
        """Escritura explícita de perfiles en el único YAML operativo."""
        import yaml

        path = Path(config_path)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if set(models) != set(raw["models"]):
            raise ValueError(
                "Se requiere un modelo explícito para cada función configurada."
            )
        if any(
            not isinstance(value, str) or not value.strip() for value in models.values()
        ):
            raise ValueError("Los nombres de modelo no pueden estar vacíos.")
        raw["models"] = {key: value.strip() for key, value in models.items()}
        candidate = ApplicationConfig.model_validate(raw)
        path.write_text(
            yaml.safe_dump(
                candidate.model_dump(mode="json"), allow_unicode=True, sort_keys=False
            ),
            encoding="utf-8",
        )
        self.config = candidate
        self.pipeline.config = candidate
        return candidate

    def manifest_preview(self):
        return {
            source: {
                "enabled": setting.enabled,
                "mode": setting.selection["mode"],
                "identifiers": list(setting.selection["identifiers"]),
            }
            for source, setting in self.manifest.sources.items()
        }

    def close(self):
        bind = self.sessions.kw.get("bind")
        if bind:
            bind.dispose()

    def acquire(self, *, source=None, identifier=None, dry_run=False, progress=None):
        if not self._pipeline_lock.acquire(blocking=False):
            raise RuntimeError("Ya hay una operación incompatible del corpus en curso.")
        try:
            from contextlib import ExitStack

            from .acquisition.bdns import BDNSClient
            from .acquisition.sedia import EUClient

            with ExitStack() as stack:
                names = (
                    [source]
                    if source
                    else [n for n, x in self.manifest.sources.items() if x.enabled]
                )
                clients = {
                    name: stack.enter_context(
                        BDNSClient() if name == "bdns" else EUClient()
                    )
                    for name in names
                }
                operation = CorpusPipeline(
                    self.config,
                    self.manifest,
                    self.sessions,
                    clients=clients,
                    storage=self.storage,
                )
                result = operation.acquire(
                    source=source,
                    identifier=identifier,
                    dry_run=dry_run,
                    progress=progress,
                )
            return result
        finally:
            self._pipeline_lock.release()

    def sync(
        self, *, source=None, identifier=None, stages=None, dry_run=False, progress=None
    ):
        if not self._pipeline_lock.acquire(blocking=False):
            raise RuntimeError("Ya hay una operación incompatible del corpus en curso.")
        try:
            processor = embedding_provider = classifier = None
            requested = set(
                stages
                or ["process", "chunk", "lexical", "embed", "classify", "grant-index"]
            )
            if not dry_run and "process" in requested:
                processor = DoclingProcessor(self.config, progress=progress)
            if not dry_run and (
                ({"embed", "grant-index"} & requested)
                or ("classify" in requested and self.config.classification_context.mode == "rag")
            ):
                embedding_provider = self.ensure_embedding_provider()
            if not dry_run and "classify" in requested:
                from .classification.service import classify_context
                from .llm.runtime import ModelRuntime

                runtime = ModelRuntime(self.config, self.sessions)

                class Classifier:
                    def classify(self, context, model):
                        limits = self.config.inference.per_role.get(
                            "classification", {}
                        )
                        provider, _ = runtime.role_provider(
                            "classification", record=False
                        )
                        result = classify_context(
                            context,
                            model,
                            provider,
                            max_tokens=limits.get(
                                "max_output_tokens",
                                self.config.inference.max_output_tokens,
                            ),
                            context_window=limits.get(
                                "context_tokens", self.config.inference.context_tokens
                            ),
                        )
                        if result.get("status") != "completed":
                            raise ValueError(
                                f"Caracterización no completada: {result.get('error')}"
                            )
                        return {
                            "result": result["characterization"],
                            "model": model,
                            "prompt_version": "classification-v2",
                            "classifier_version": "classification-v2",
                            "input_tokens": result.get("input_tokens"),
                            "output_tokens": result.get("output_tokens"),
                            "latency_ms": result.get("latency_ms"),
                            "effective_model": result.get("effective_model"),
                            "preflight": result.get("preflight"),
                        }

                Classifier.config = self.config
                classifier = Classifier()
            operation = CorpusPipeline(
                self.config,
                self.manifest,
                self.sessions,
                processor=processor,
                embedding_provider=embedding_provider,
                classifier=classifier,
                storage=self.storage,
            )
            return operation.sync(
                source=source,
                identifier=identifier,
                stages=stages,
                dry_run=dry_run,
                progress=progress,
            )
        finally:
            self._pipeline_lock.release()

    def check(self, *, source=None, identifier=None):
        return self.pipeline.check(source=source, identifier=identifier)

    def reclassify_objects(self, *, source=None, identifier=None, progress=None):
        if not self._pipeline_lock.acquire(blocking=False):
            raise RuntimeError("Ya hay una operación incompatible del corpus en curso.")
        try:
            return self.pipeline.reclassify_objects(
                source=source, identifier=identifier, progress=progress
            )
        finally:
            self._pipeline_lock.release()

    def export_conversation(self, conversation_id):
        from .persistence.exports import export_conversation_bundle

        return export_conversation_bundle(self, conversation_id)
