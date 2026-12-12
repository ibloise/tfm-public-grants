"""Coordinación incremental de adquisición y preparación del corpus.

Las dependencias externas (clientes HTTP, Docling, embeddings y LLM) se inyectan;
las pruebas usan dobles y la importación del módulo no activa red ni modelos.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection
from datetime import datetime, timezone
from hashlib import sha256

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..acquisition.service import CorpusAcquisition
from ..documents.processing import DocumentPreparation
from ..documents.readiness import preparation_status
from ..documents.storage import DocumentStorage
from ..persistence.config import ApplicationConfig, CorpusManifest
from ..persistence.identity import _hash
from ..persistence.models import (
    Chunk,
    ChunkEmbedding,
    ChunkLexicalIndex,
    ChunkOccurrence,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    EmbeddingProfile,
    Grant,
    GrantCapture,
    GrantClassification,
    GrantEmbedding,
    GrantLexicalIndex,
    GrantSearchRepresentation,
    IndexedDocument,
    ModelInference,
    PipelineRun,
    PipelineTask,
)
from ..retrieval.indexing import CorpusIndexing
from ..retrieval.service import CorpusRetrieval
from .progress import emit_progress

CLASSIFIER_FIELDS = (
    "summary",
    "topics",
    "sectors",
    "activities",
    "target_entities",
    "geographic_scope",
    "participation_mode",
    "funding_type",
)


class CorpusPipeline:
    def __init__(
        self,
        config: ApplicationConfig,
        manifest: CorpusManifest,
        sessions,
        *,
        clients=None,
        processor=None,
        embedding_provider=None,
        classifier=None,
        storage=None,
    ):
        self.retrieval = CorpusRetrieval(config, sessions, embedding_provider)
        self.manifest = manifest
        self.sessions = sessions
        self.clients = clients or {}
        self.processor = processor
        self.classifier = classifier
        self.storage = storage or DocumentStorage(config.storage)

    @property
    def config(self):
        return self.retrieval.config

    @config.setter
    def config(self, value):
        self.retrieval.config = value

    @property
    def embedding_provider(self):
        return self.retrieval.embedding_provider

    @embedding_provider.setter
    def embedding_provider(self, value):
        self.retrieval.embedding_provider = value

    def acquire(
        self,
        *,
        source: str | None = None,
        identifier: str | None = None,
        identifiers: Collection[str] | None = None,
        dry_run: bool = False,
        progress: Callable[[dict], None] | None = None,
    ) -> dict:
        operation = CorpusAcquisition(
            self.manifest, self.sessions, self.clients, self.storage
        )
        return operation.acquire(
            source=source,
            identifier=identifier,
            identifiers=identifiers,
            dry_run=dry_run,
            progress=progress,
        )

    def reclassify_objects(
        self,
        *,
        source: str | None = None,
        identifier: str | None = None,
        progress: Callable[[dict], None] | None = None,
    ) -> dict:
        operation = DocumentPreparation(
            self.config, self.sessions, self.storage, self.processor
        )
        return operation.reclassify_objects(
            source=source, identifier=identifier, progress=progress
        )

    def sync(
        self, *, source=None, identifier=None, stages=None, dry_run=False, progress=None
    ):
        selected = self._db_grants(source, identifier)
        if dry_run:
            return {
                "grants": len(selected),
                "stages": stages
                or ["process", "chunk", "lexical", "embed", "classify", "grant-index"],
                "dry_run": True,
            }
        stages = stages or [
            "process",
            "chunk",
            "lexical",
            "embed",
            "classify",
            "grant-index",
        ]
        if not selected:
            return {
                "grants": 0,
                "stages": {name: {"processed": 0} for name in stages},
                "status": [],
            }
        run_id = str(uuid.uuid4())
        with self.sessions.begin() as s:
            s.add(
                PipelineRun(
                    id=run_id,
                    kind="sync",
                    status="running",
                    selection={
                        "source": source,
                        "identifier": identifier,
                        "stages": stages,
                    },
                )
            )
        outcomes = {}
        sync_started = datetime.now(timezone.utc)
        final_status = "complete"
        funcs = {
            "process": self.process,
            "chunk": self.chunk,
            "lexical": self.index_lexical,
            "embed": self.embed_documents,
            "classify": self.classify,
            "grant-index": self.index_grants,
        }
        try:
            for stage in stages:
                if stage not in funcs:
                    raise ValueError(f"Etapa desconocida: {stage}")
                emit_progress(progress, stage, "started", grant_count=len(selected))
                task_id = str(uuid.uuid4())
                with self.sessions.begin() as s:
                    s.add(
                        PipelineTask(
                            id=task_id,
                            run_id=run_id,
                            stage=stage,
                            target_id="selection",
                            status="running",
                            details={"grant_count": len(selected)},
                        )
                    )
                try:
                    outcomes[stage] = funcs[stage](
                        grant_ids=selected, progress=progress
                    )
                except Exception as exc:
                    with self.sessions.begin() as s:
                        t = s.get(PipelineTask, task_id)
                        t.status = "failed"
                        t.error = str(exc)
                        t.updated_at = datetime.now(timezone.utc)
                    emit_progress(progress, stage, "failed", error=str(exc))
                    raise
                if isinstance(outcomes[stage], dict) and outcomes[stage].get(
                    "failed", 0
                ):
                    final_status = "partial"
                all_failed = (
                    stage == "classify"
                    and len(selected) > 0
                    and outcomes[stage].get("failed", 0) >= len(selected)
                    and outcomes[stage].get("classified", 0) == 0
                    and outcomes[stage].get("reused", 0) == 0
                )
                with self.sessions.begin() as s:
                    t = s.get(PipelineTask, task_id)
                    t.status = "failed" if all_failed else "complete"
                    t.error = (
                        "Todas las inferencias de caracterización fallaron."
                        if all_failed
                        else None
                    )
                    t.details = {**t.details, "result": outcomes[stage]}
                    t.updated_at = datetime.now(timezone.utc)
                if all_failed:
                    emit_progress(
                        progress,
                        stage,
                        "failed",
                        result=outcomes[stage],
                        error="Todas las inferencias de caracterización fallaron.",
                    )
                else:
                    emit_progress(progress, stage, "complete", result=outcomes[stage])
            outcomes["status"] = [self.status_one(gid) for gid in selected]
            outcomes["status_summary"] = {
                "final_status": final_status,
                "duration_seconds": (
                    datetime.now(timezone.utc) - sync_started
                ).total_seconds(),
                "candidates": len(selected),
                "completed": len(selected) if final_status == "complete" else None,
                "failed": sum(
                    value.get("failed", 0)
                    for value in outcomes.values()
                    if isinstance(value, dict)
                ),
            }
            emit_progress(progress, "sync", final_status, **outcomes["status_summary"])
            with self.sessions.begin() as s:
                r = s.get(PipelineRun, run_id)
                r.status = final_status
                r.finished_at = datetime.now(timezone.utc)
                r.selection = {**r.selection, "result": outcomes}
        except KeyboardInterrupt:
            with self.sessions.begin() as s:
                r = s.get(PipelineRun, run_id)
                r.status = "interrupted"
                r.finished_at = datetime.now(timezone.utc)
                r.error = "Operación interrumpida por el usuario."
                for task in s.scalars(
                    select(PipelineTask).where(
                        PipelineTask.run_id == run_id, PipelineTask.status == "running"
                    )
                ):
                    task.status = "interrupted"
                    task.error = r.error
                    task.updated_at = datetime.now(timezone.utc)
            emit_progress(
                progress,
                "sync",
                "interrupted",
                candidates=len(selected),
                completed=sum(
                    int(value.get("processed", 0))
                    for value in outcomes.values()
                    if isinstance(value, dict)
                ),
                elapsed_seconds=(
                    datetime.now(timezone.utc) - sync_started
                ).total_seconds(),
            )
            raise
        except Exception as exc:
            with self.sessions.begin() as s:
                r = s.get(PipelineRun, run_id)
                r.status = "failed"
                r.finished_at = datetime.now(timezone.utc)
                r.error = str(exc)
                for task in s.scalars(
                    select(PipelineTask).where(
                        PipelineTask.run_id == run_id, PipelineTask.status == "running"
                    )
                ):
                    task.status = "failed"
                    task.error = str(exc)
                    task.updated_at = datetime.now(timezone.utc)
            raise
        return outcomes

    def _db_grants(self, source=None, identifier=None):
        with self.sessions() as s:
            q = select(Grant.id)
            if source:
                q = q.where(Grant.source_id == source)
            if identifier is not None:
                q = q.where(Grant.official_id == str(identifier))
            return list(s.scalars(q.order_by(Grant.source_id, Grant.official_id)))

    def _active_processing_hash(self):
        return self.retrieval._active_processing_hash()

    def _active_chunking_version(self):
        return self.retrieval._active_chunking_version()

    def process(
        self,
        *,
        grant_ids: Collection[str] | None = None,
        progress: Callable[[dict], None] | None = None,
    ) -> dict:
        operation = DocumentPreparation(
            self.config, self.sessions, self.storage, self.processor
        )
        return operation.process(grant_ids=grant_ids, progress=progress)

    def chunk(
        self,
        *,
        grant_ids: Collection[str] | None = None,
        progress: Callable[[dict], None] | None = None,
    ) -> dict:
        operation = DocumentPreparation(
            self.config, self.sessions, self.storage, self.processor
        )
        return operation.chunk(grant_ids=grant_ids, progress=progress)

    def index_lexical(
        self,
        *,
        grant_ids: Collection[str] | None = None,
        progress: Callable[[dict], None] | None = None,
    ) -> dict:
        operation = CorpusIndexing(self.retrieval)
        return operation.index_lexical(grant_ids=grant_ids, progress=progress)

    def _profile(self):
        return self.retrieval._profile()

    _vector_blob = staticmethod(CorpusRetrieval._vector_blob)

    _valid_blob = staticmethod(CorpusRetrieval._valid_blob)

    def embed_documents(
        self,
        *,
        grant_ids: Collection[str] | None = None,
        progress: Callable[[dict], None] | None = None,
    ) -> dict:
        operation = CorpusIndexing(self.retrieval)
        return operation.embed_documents(grant_ids=grant_ids, progress=progress)

    def classify(self, *, grant_ids=None, progress=None):
        if self.classifier is None:
            return {
                "classified": 0,
                "pending": len(grant_ids or self._db_grants()),
                "reason": "provider_not_configured",
            }
        if self.config.classification_context.mode == "rag" and self.embedding_provider is None:
            return {
                "classified": 0,
                "pending": len(grant_ids or self._db_grants()),
                "reason": "embedding_provider_not_configured_for_rag_context",
            }
        count = 0
        with self.sessions() as s:
            grants = list(
                s.scalars(
                    select(Grant).where(Grant.id.in_(grant_ids) if grant_ids else True)
                )
            )
        reused = 0
        failed = 0
        emit_progress(
            progress,
            "classify",
            "runtime_ready",
            model=self.config.models.classification,
            total=len(grants),
        )
        for position, grant in enumerate(grants, 1):
            context, context_trace = self.retrieval._classification_context_details(grant)
            from ..classification.context import classification_context_fingerprint

            fingerprint = (
                _hash(context)
                if context_trace["mode"] == "metadata"
                else classification_context_fingerprint(context, context_trace)
            )
            limits = self.config.inference.per_role.get("classification", {})
            effective_classification_config = {
                "model": self.config.models.classification,
                "prompt": "classification-v2",
                "context_tokens": limits.get("context_tokens", self.config.inference.context_tokens),
                "max_output_tokens": limits.get("max_output_tokens", self.config.inference.max_output_tokens),
            }
            if context_trace["mode"] == "rag":
                effective_classification_config |= {
                    "context_mode": "rag",
                    "context_strategy": {
                        key: context_trace.get(key) for key in (
                            "strategy_version", "query_set_version", "queries",
                            "retrieval_config", "retrieval_policy_version",
                        )
                    },
                }
            configuration_fingerprint = _hash(effective_classification_config)
            with self.sessions() as s:
                current = self.current_characterization(
                    s, grant, context_fingerprint=fingerprint,
                    configuration_fingerprint=configuration_fingerprint,
                )
            if current:
                reused += 1
                emit_progress(
                    progress,
                    "classify",
                    "grant_reused",
                    identifier=grant.official_id,
                    total=len(grants),
                    processed=position,
                    reused=reused,
                )
                continue
            started = datetime.now(timezone.utc)
            try:
                emit_progress(
                    progress,
                    "classify",
                    "inference_started",
                    identifier=grant.official_id,
                    total=len(grants),
                    processed=position - 1,
                    model=self.config.models.classification,
                )
                output = self.classifier.classify(
                    context, model=self.config.models.classification
                )
                result = (
                    output.get("result", output) if isinstance(output, dict) else output
                )
                from ..classification.service import validate_characterization

                result = validate_characterization(result)
            except Exception as exc:
                with self.sessions.begin() as s:
                    s.add(
                        ModelInference(
                            id=str(uuid.uuid4()),
                            requested_model=self.config.models.classification,
                            status="failed",
                            error=f"{type(exc).__name__}: {exc}",
                            attempts=[
                                {
                                    "prompt_version": "classification-v2",
                                    "started_at": started.isoformat(),
                                }
                            ],
                        )
                    )
                failed += 1
                emit_progress(
                    progress,
                    "classify",
                    "inference_failed",
                    identifier=grant.official_id,
                    error=str(exc),
                    total=len(grants),
                    processed=position,
                    failed=failed,
                )
                continue
            effective_identity = (
                output.get("effective_model") if isinstance(output, dict) else None
            )
            effective_name = (
                effective_identity.get("name")
                if isinstance(effective_identity, dict)
                else None
            )
            effective_digest = (
                effective_identity.get("digest")
                if isinstance(effective_identity, dict)
                else None
            )
            model_id = (
                f"{effective_name}@{str(effective_digest)[:12]}"
                if effective_name and effective_digest
                else (
                    output.get("model", self.config.models.classification)
                    if isinstance(output, dict)
                    else self.config.models.classification
                )
            )
            prompt_version = (
                output.get("prompt_version", "classification-v2")
                if isinstance(output, dict)
                else "classification-v2"
            )
            classifier_version = (
                output.get("classifier_version", prompt_version)
                if isinstance(output, dict)
                else prompt_version
            )
            inference_id = str(uuid.uuid4())
            classification = GrantClassification(
                id=str(uuid.uuid4()),
                grant_id=grant.id,
                model_id=model_id,
                prompt_version=prompt_version,
                classifier_version=classifier_version,
                configuration_fingerprint=configuration_fingerprint,
                status="complete",
                inference_id=inference_id,
                result=result,
                context_fingerprint=fingerprint,
            )
            with self.sessions.begin() as s:
                s.add(
                    ModelInference(
                        id=inference_id,
                        requested_model=self.config.models.classification,
                        effective_model=classification.model_id,
                        tokens_input=output.get("input_tokens")
                        if isinstance(output, dict)
                        else None,
                        tokens_output=output.get("output_tokens")
                        if isinstance(output, dict)
                        else None,
                        latency_ms=output.get("latency_ms")
                        if isinstance(output, dict)
                        else None,
                        status="complete",
                        attempts=[
                            {
                                "prompt_version": classification.prompt_version,
                                "started_at": started.isoformat(),
                                "context_mode": context_trace["mode"],
                                "context_trace": context_trace,
                                "context": context,
                                "effective_model_identity": effective_identity,
                                "preflight": output.get("preflight")
                                if isinstance(output, dict)
                                else None,
                                "finish_reason": output.get("finish_reason")
                                if isinstance(output, dict)
                                else None,
                            }
                        ],
                    )
                )
                s.flush()
                s.add(classification)
            count += 1
            emit_progress(
                progress,
                "classify",
                "inference_complete",
                identifier=grant.official_id,
                total=len(grants),
                processed=position,
                reused=reused,
                failed=failed,
                input_tokens=output.get("input_tokens")
                if isinstance(output, dict)
                else None,
                output_tokens=output.get("output_tokens")
                if isinstance(output, dict)
                else None,
                latency_ms=output.get("latency_ms")
                if isinstance(output, dict)
                else None,
                effective_model=output.get("effective_model")
                if isinstance(output, dict)
                else None,
                runtime_checks=output.get("preflight")
                if isinstance(output, dict)
                else None,
            )
        return {"classified": count, "reused": reused, "failed": failed, "pending": 0}

    def index_grants(
        self,
        *,
        grant_ids: Collection[str] | None = None,
        progress: Callable[[dict], None] | None = None,
    ) -> dict:
        operation = CorpusIndexing(self.retrieval)
        return operation.index_grants(grant_ids=grant_ids, progress=progress)

    def _classification_context(self, grant: Grant):
        return self.retrieval._classification_context(grant)

    def current_characterization(self, session: Session, grant: Grant, *, context_fingerprint=None, configuration_fingerprint=None):
        return self.retrieval.current_characterization(
            session, grant, context_fingerprint=context_fingerprint,
            configuration_fingerprint=configuration_fingerprint,
        )

    def status_one(self, grant_id):
        with self.sessions() as s:
            grant = s.get(Grant, grant_id)
            if grant is None:
                raise KeyError(grant_id)
            return {
                "grant_id": grant.id,
                "source_id": grant.source_id,
                "official_id": grant.official_id,
                "title": grant.title,
                **preparation_status(
                    s, grant_id, application=self.config, storage=self.storage
                ),
            }

    def status(self, *, source=None, identifier=None):
        output = []
        for gid in self._db_grants(source, identifier):
            output.append(self.status_one(gid))
        return output

    def check(self, *, source=None, identifier=None):
        issues = []
        scoped_grants = (
            self._db_grants(source, identifier)
            if source or identifier is not None
            else None
        )
        with self.sessions() as s:
            fk = s.execute(text("PRAGMA foreign_key_check")).all()
            if fk:
                issues.append(
                    {"code": "foreign_key_check", "rows": [tuple(x) for x in fk]}
                )
            integrity = s.execute(text("PRAGMA integrity_check")).scalar()
            if integrity != "ok":
                issues.append({"code": "sqlite_integrity", "detail": integrity})
            object_query = select(DocumentObject)
            representation_query = select(DocumentRepresentation)
            if scoped_grants is not None:
                scoped_objects = set(
                    s.scalars(
                        select(DocumentReference.object_id).where(
                            DocumentReference.grant_id.in_(scoped_grants),
                            DocumentReference.object_id.is_not(None),
                        )
                    )
                )
                object_query = object_query.where(
                    DocumentObject.id.in_(scoped_objects or {"__none__"})
                )
                representation_query = representation_query.where(
                    DocumentRepresentation.object_id.in_(scoped_objects or {"__none__"})
                )
            objects = list(s.scalars(object_query))
            representations = list(s.scalars(representation_query))
            profiles = {p.id: p for p in s.scalars(select(EmbeddingProfile))}
            rep_ids = {r.id for r in representations}
            indexed_ids = set(
                s.scalars(
                    select(IndexedDocument.id).where(
                        IndexedDocument.representation_id.in_(rep_ids or {"__none__"})
                    )
                )
            )
            chunk_ids = set(
                s.scalars(
                    select(Chunk.id).where(
                        Chunk.indexed_document_id.in_(indexed_ids or {"__none__"})
                    )
                )
            )
            latest_captures = {}
            for grant_id in {
                row[0]
                for row in s.execute(
                    select(GrantCapture.grant_id, GrantCapture.id).order_by(
                        GrantCapture.version.desc()
                    )
                )
            }:
                latest_captures[grant_id] = s.scalar(
                    select(GrantCapture.id)
                    .where(GrantCapture.grant_id == grant_id)
                    .order_by(GrantCapture.version.desc())
                    .limit(1)
                )
            if scoped_grants is not None:
                latest_captures = {
                    gid: cid
                    for gid, cid in latest_captures.items()
                    if gid in scoped_grants
                }
            eligible_rows = s.execute(
                select(
                    Chunk.id,
                    Chunk.indexed_document_id,
                    ChunkOccurrence.capture_id,
                    GrantCapture.grant_id,
                    DocumentRepresentation.processor,
                    DocumentRepresentation.version,
                    DocumentRepresentation.config_hash,
                    Chunk.chunking_version,
                )
                .join(ChunkOccurrence, ChunkOccurrence.chunk_id == Chunk.id)
                .join(GrantCapture, GrantCapture.id == ChunkOccurrence.capture_id)
                .join(IndexedDocument, IndexedDocument.id == Chunk.indexed_document_id)
                .join(
                    DocumentRepresentation,
                    DocumentRepresentation.id == IndexedDocument.representation_id,
                )
            ).all()
            expected_chunks = {
                row[0]
                for row in eligible_rows
                if latest_captures.get(row[3]) == row[2]
                and row[4] == self.config.processing.processor
                and row[5] == str(self.config.processing.version)
                and row[6] == self._active_processing_hash()
                and row[7] == self._active_chunking_version()
            }
            existing_chunk_lex = set(
                s.scalars(
                    select(ChunkLexicalIndex.chunk_id).where(
                        ChunkLexicalIndex.chunk_id.in_(expected_chunks or {"__none__"})
                    )
                )
            )
            missing_lexical = expected_chunks - existing_chunk_lex
            embeddings = list(
                s.scalars(
                    select(ChunkEmbedding).where(
                        ChunkEmbedding.chunk_id.in_(chunk_ids or {"__none__"})
                    )
                )
            )
            grant_query = select(GrantSearchRepresentation)
            if scoped_grants is not None:
                grant_query = grant_query.where(
                    GrantSearchRepresentation.grant_id.in_(
                        scoped_grants or {"__none__"}
                    )
                )
            grant_reps = list(s.scalars(grant_query))
            grant_rep_ids = {x.id for x in grant_reps}
            grant_embeddings = list(
                s.scalars(
                    select(GrantEmbedding).where(
                        GrantEmbedding.representation_id.in_(
                            grant_rep_ids or {"__none__"}
                        )
                    )
                )
            )
            expected_grants = (
                set(scoped_grants)
                if scoped_grants is not None
                else set(s.scalars(select(Grant.id)))
            )
            grants_with_rep = {r.grant_id for r in grant_reps}
            grant_lexical_reps = set(
                s.scalars(
                    select(GrantLexicalIndex.representation_id).where(
                        GrantLexicalIndex.representation_id.in_(
                            grant_rep_ids or {"__none__"}
                        )
                    )
                )
            )
            chunk_hashes = {
                c.id: c.content_hash
                for c in s.scalars(
                    select(Chunk).where(Chunk.id.in_(chunk_ids or {"__none__"}))
                )
            }
            grant_fingerprints = {r.id: r.fingerprint for r in grant_reps}
        with self.sessions.begin() as s:
            for table in ("document_fts", "chunk_fts", "grant_fts"):
                try:
                    s.execute(
                        text(
                            f"INSERT INTO {table}({table},rank) VALUES('integrity-check',1)"
                        )
                    )
                except Exception as exc:
                    issues.append(
                        {"code": "fts_integrity", "table": table, "detail": str(exc)}
                    )
        for obj in objects:
            if not self.storage.verify_path(
                obj.original_path, obj.sha256, obj.size_bytes
            ):
                issues.append({"code": "object_hash_mismatch", "object_id": obj.id})
        for rep in representations:
            try:
                data = (self.storage.root / rep.path).read_bytes()
            except OSError:
                data = b""
            if not data or sha256(data).hexdigest() != rep.content_sha256:
                issues.append(
                    {
                        "code": "representation_hash_mismatch",
                        "representation_id": rep.id,
                    }
                )
        for emb in embeddings:
            profile = profiles.get(emb.profile_id)
            if (
                profile is None
                or profile.dimensions != emb.dimensions
                or emb.dtype != "float32"
                or not self._valid_blob(emb.vector_blob, emb.dimensions, emb.normalized)
                or chunk_hashes.get(emb.chunk_id) != emb.representation_hash
            ):
                issues.append({"code": "embedding_invalid", "embedding_id": emb.id})
        for emb in grant_embeddings:
            profile = profiles.get(emb.profile_id)
            if (
                profile is None
                or profile.dimensions != emb.dimensions
                or emb.dtype != "float32"
                or not self._valid_blob(emb.vector_blob, emb.dimensions, emb.normalized)
                or grant_fingerprints.get(emb.representation_id)
                != emb.representation_hash
            ):
                issues.append({"code": "embedding_invalid", "embedding_id": emb.id})
        if missing_lexical:
            issues.append(
                {
                    "code": "chunk_lexical_coverage_missing",
                    "chunk_ids": sorted(missing_lexical),
                }
            )
        expected_profile = {
            "model": self.config.embedding.model,
            "revision": self.config.embedding.revision,
            "dimensions": self.config.embedding.dimensions,
            "normalization": self.config.embedding.normalization,
            "dtype": self.config.embedding.dtype,
            "document_prefix": self.config.embedding.document_prefix,
            "length_policy": self.config.embedding.length_policy,
            "max_sequence_length": self.config.embedding.max_sequence_length,
        }
        active_profiles = {
            p.id
            for p in profiles.values()
            if all(
                v is None or p.config.get(k) == v for k, v in expected_profile.items()
            )
        }
        missing_grant_reps = expected_grants - grants_with_rep
        if missing_grant_reps:
            issues.append(
                {
                    "code": "grant_representation_coverage_missing",
                    "grant_ids": sorted(missing_grant_reps),
                }
            )
        missing_grant_lexical = {
            r.id for r in grant_reps if r.id not in grant_lexical_reps
        }
        if missing_grant_lexical:
            issues.append(
                {
                    "code": "grant_lexical_coverage_missing",
                    "representation_ids": sorted(missing_grant_lexical),
                }
            )
        grant_vector_reps = {
            e.representation_id
            for e in grant_embeddings
            if e.profile_id in active_profiles
            and self._valid_blob(e.vector_blob, e.dimensions, e.normalized)
            and e.representation_hash == grant_fingerprints.get(e.representation_id)
        }
        missing_grant_vectors = {r.id for r in grant_reps} - grant_vector_reps
        if missing_grant_vectors:
            issues.append(
                {
                    "code": "grant_vector_coverage_missing",
                    "representation_ids": sorted(missing_grant_vectors),
                    "profile_ids": sorted(active_profiles),
                }
            )
        if expected_chunks:
            vector_chunks = {
                e.chunk_id
                for e in embeddings
                if e.profile_id in active_profiles
                and e.chunk_id in expected_chunks
                and self._valid_blob(e.vector_blob, e.dimensions, e.normalized)
                and e.representation_hash == chunk_hashes.get(e.chunk_id)
            }
            missing_vectors = expected_chunks - vector_chunks
            if missing_vectors:
                issues.append(
                    {
                        "code": "chunk_vector_coverage_missing",
                        "chunk_ids": sorted(missing_vectors),
                        "profile_ids": sorted(active_profiles),
                    }
                )
        return {
            "ok": not issues,
            "issues": issues,
            "objects": len(objects),
            "representations": len(representations),
            "embeddings": len(embeddings) + len(grant_embeddings),
        }
