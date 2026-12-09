"""Modelo SQLAlchemy del almacén operativo único."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


def idcol():
    return mapped_column(String(36), primary_key=True)


def stamp():
    return mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class Source(Base):
    __tablename__ = "sources"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class Grant(Base):
    __tablename__ = "grants"
    __table_args__ = (
        UniqueConstraint("source_id", "official_id", name="uq_grant_source_official"),
    )
    id: Mapped[str] = idcol()
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), nullable=False)
    official_id: Mapped[str] = mapped_column(String(240), nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    program: Mapped[str | None] = mapped_column(Text)
    awarding_body: Mapped[str | None] = mapped_column(Text)
    opening_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    indefinite_deadline: Mapped[bool | None] = mapped_column(Boolean)
    deadline_original: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    official_status: Mapped[str | None] = mapped_column(String(120))
    budget_amount: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(8))
    official_url: Mapped[str | None] = mapped_column(Text)
    source_metadata: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = stamp()
    updated_at: Mapped[datetime] = stamp()


class AcquisitionRun(Base):
    __tablename__ = "acquisition_runs"
    id: Mapped[str] = idcol()
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), nullable=False)
    started_at: Mapped[datetime] = stamp()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    selection_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class AcquisitionError(Base):
    __tablename__ = "acquisition_errors"
    id: Mapped[str] = idcol()
    run_id: Mapped[str] = mapped_column(
        ForeignKey("acquisition_runs.id", ondelete="CASCADE"), nullable=False
    )
    grant_id: Mapped[str | None] = mapped_column(ForeignKey("grants.id"))
    code: Mapped[str | None] = mapped_column(String(120))
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_at: Mapped[datetime] = stamp()


class GrantCapture(Base):
    __tablename__ = "grant_captures"
    __table_args__ = (
        UniqueConstraint("grant_id", "version", name="uq_capture_grant_version"),
    )
    id: Mapped[str] = idcol()
    grant_id: Mapped[str] = mapped_column(
        ForeignKey("grants.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[str | None] = mapped_column(ForeignKey("acquisition_runs.id"))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    captured_at: Mapped[datetime] = stamp()
    technical_status: Mapped[str] = mapped_column(String(32), nullable=False)
    document_coverage: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown"
    )
    regulatory_coverage: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown"
    )
    raw_payload: Mapped[dict] = mapped_column(JSON, nullable=False)


class DocumentObject(Base):
    __tablename__ = "document_objects"
    id: Mapped[str] = idcol()
    sha256: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(160))
    original_path: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = stamp()
    detected_format: Mapped[str | None] = mapped_column(String(40))
    format_detection_source: Mapped[str | None] = mapped_column(String(40))
    processing_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    processing_detail: Mapped[str | None] = mapped_column(Text)


class DocumentReference(Base):
    __tablename__ = "document_references"
    id: Mapped[str] = idcol()
    grant_id: Mapped[str] = mapped_column(
        ForeignKey("grants.id", ondelete="CASCADE"), nullable=False
    )
    capture_id: Mapped[str] = mapped_column(
        ForeignKey("grant_captures.id", ondelete="CASCADE"), nullable=False
    )
    object_id: Mapped[str | None] = mapped_column(ForeignKey("document_objects.id"))
    url: Mapped[str | None] = mapped_column(Text)
    label: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str | None] = mapped_column(String(80))
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class ProcessingTask(Base):
    __tablename__ = "processing_tasks"
    id: Mapped[str] = idcol()
    object_id: Mapped[str] = mapped_column(
        ForeignKey("document_objects.id", ondelete="CASCADE"), nullable=False
    )
    processor: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    config: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = stamp()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentRepresentation(Base):
    __tablename__ = "document_representations"
    __table_args__ = (
        UniqueConstraint(
            "object_id",
            "processor",
            "version",
            "config_hash",
            "kind",
            name="uq_representation_processing_kind",
        ),
    )
    id: Mapped[str] = idcol()
    object_id: Mapped[str] = mapped_column(
        ForeignKey("document_objects.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[str | None] = mapped_column(ForeignKey("processing_tasks.id"))
    processor: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str | None] = mapped_column(String(24))
    created_at: Mapped[datetime] = stamp()


class IndexedDocument(Base):
    __tablename__ = "indexed_documents"
    __table_args__ = (
        UniqueConstraint("representation_id", name="uq_indexed_representation"),
    )
    id: Mapped[str] = idcol()
    representation_id: Mapped[str] = mapped_column(
        ForeignKey("document_representations.id", ondelete="CASCADE"), nullable=False
    )


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[str] = idcol()
    indexed_document_id: Mapped[str] = mapped_column(
        ForeignKey("indexed_documents.id", ondelete="CASCADE"), nullable=False
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    locator: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    section_hierarchy: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    chunking_version: Mapped[str] = mapped_column(
        String(120), default="structural-v2", nullable=False
    )


class ChunkOccurrence(Base):
    __tablename__ = "chunk_occurrences"
    id: Mapped[str] = idcol()
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False
    )
    capture_id: Mapped[str] = mapped_column(
        ForeignKey("grant_captures.id", ondelete="CASCADE"), nullable=False
    )
    reference_id: Mapped[str] = mapped_column(
        ForeignKey("document_references.id"), nullable=False
    )
    relation: Mapped[str | None] = mapped_column(String(100))
    provenance: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class EmbeddingProfile(Base):
    __tablename__ = "embedding_profiles"
    id: Mapped[str] = idcol()
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str] = mapped_column(String(240), nullable=False)
    revision: Mapped[str | None] = mapped_column(String(240))
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    config: Mapped[dict] = mapped_column(JSON, nullable=False)


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        UniqueConstraint("profile_id", "chunk_id", name="uq_chunk_profile_embedding"),
        CheckConstraint("dimensions > 0", name="ck_chunk_embedding_dimensions"),
    )
    id: Mapped[str] = idcol()
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("embedding_profiles.id", ondelete="CASCADE"), nullable=False
    )
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False
    )
    vector_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False, default=384)
    dtype: Mapped[str] = mapped_column(String(24), nullable=False, default="float32")
    normalized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    representation_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, default=""
    )


class LexicalDocument(Base):
    __tablename__ = "lexical_documents"
    id: Mapped[str] = idcol()
    indexed_document_id: Mapped[str] = mapped_column(
        ForeignKey("indexed_documents.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[str] = mapped_column(Text, default="", nullable=False)


class ChunkLexicalIndex(Base):
    """Una fila FTS por chunk; las ocurrencias aportan la procedencia al recuperar."""

    __tablename__ = "chunk_lexical_index"
    id: Mapped[str] = idcol()
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[str] = mapped_column(Text, default="", nullable=False)


class GrantClassification(Base):
    __tablename__ = "grant_classifications"
    id: Mapped[str] = idcol()
    grant_id: Mapped[str] = mapped_column(
        ForeignKey("grants.id", ondelete="CASCADE"), nullable=False
    )
    model_id: Mapped[str] = mapped_column(String(240), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(120), nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = stamp()
    context_fingerprint: Mapped[str] = mapped_column(
        String(64), nullable=False, default=""
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="complete")
    classifier_version: Mapped[str] = mapped_column(
        String(120), nullable=False, default="classification-v2"
    )
    configuration_fingerprint: Mapped[str] = mapped_column(
        String(64), nullable=False, default=""
    )
    inference_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "model_inferences.id",
            name="fk_grant_classifications_inference_id_model_inferences",
        )
    )


class GrantSearchRepresentation(Base):
    __tablename__ = "grant_search_representations"
    id: Mapped[str] = idcol()
    grant_id: Mapped[str] = mapped_column(
        ForeignKey("grants.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")


class GrantEmbedding(Base):
    __tablename__ = "grant_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "profile_id", "grant_id", "representation_id", name="uq_grant_embedding"
        ),
        CheckConstraint("dimensions > 0", name="ck_grant_embedding_dimensions"),
    )
    id: Mapped[str] = idcol()
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("embedding_profiles.id"), nullable=False
    )
    grant_id: Mapped[str] = mapped_column(
        ForeignKey("grants.id", ondelete="CASCADE"), nullable=False
    )
    representation_id: Mapped[str] = mapped_column(
        ForeignKey("grant_search_representations.id", ondelete="CASCADE"),
        nullable=False,
    )
    vector_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False, default=384)
    dtype: Mapped[str] = mapped_column(String(24), nullable=False, default="float32")
    normalized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    representation_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, default=""
    )


class GrantLexicalIndex(Base):
    __tablename__ = "grant_lexical_index"
    id: Mapped[str] = idcol()
    grant_id: Mapped[str] = mapped_column(
        ForeignKey("grants.id", ondelete="CASCADE"), nullable=False
    )
    representation_id: Mapped[str] = mapped_column(
        ForeignKey("grant_search_representations.id", ondelete="CASCADE"),
        nullable=False,
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)


class SearchRun(Base):
    __tablename__ = "search_runs"
    id: Mapped[str] = idcol()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    filters: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    profile_id: Mapped[str | None] = mapped_column(ForeignKey("embedding_profiles.id"))
    created_at: Mapped[datetime] = stamp()


class SearchResult(Base):
    __tablename__ = "search_results"
    id: Mapped[str] = idcol()
    run_id: Mapped[str] = mapped_column(
        ForeignKey("search_runs.id", ondelete="CASCADE"), nullable=False
    )
    grant_id: Mapped[str | None] = mapped_column(ForeignKey("grants.id"))
    chunk_id: Mapped[str | None] = mapped_column(ForeignKey("chunks.id"))
    representation_id: Mapped[str | None] = mapped_column(
        ForeignKey("grant_search_representations.id")
    )
    document_representation_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "document_representations.id",
            name="fk_search_results_document_representation_id_document_representations",
        )
    )
    capture_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "grant_captures.id", name="fk_search_results_capture_id_grant_captures"
        )
    )
    reference_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "document_references.id",
            name="fk_search_results_reference_id_document_references",
        )
    )
    final_position: Mapped[int] = mapped_column(Integer, nullable=False)
    lexical_position: Mapped[int | None] = mapped_column(Integer)
    vector_position: Mapped[int | None] = mapped_column(Integer)
    lexical_score: Mapped[float | None] = mapped_column(Float)
    vector_score: Mapped[float | None] = mapped_column(Float)
    rrf_score: Mapped[float] = mapped_column(Float, nullable=False)


class Investigation(Base):
    __tablename__ = "investigations"
    id: Mapped[str] = idcol()
    grant_id: Mapped[str] = mapped_column(ForeignKey("grants.id"), nullable=False)
    document_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    memory: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = stamp()
    objective: Mapped[str] = mapped_column(
        String(240), default="general", nullable=False
    )
    scope: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    configuration_fingerprint: Mapped[str] = mapped_column(
        String(64), default="", nullable=False
    )
    __table_args__ = (
        UniqueConstraint(
            "grant_id",
            "document_fingerprint",
            "objective",
            "configuration_fingerprint",
            name="uq_investigation_identity",
        ),
    )


class Finding(Base):
    __tablename__ = "findings"
    id: Mapped[str] = idcol()
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class Evidence(Base):
    __tablename__ = "evidences"
    id: Mapped[str] = idcol()
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False
    )
    representation_id: Mapped[str] = mapped_column(
        ForeignKey("document_representations.id"), nullable=False
    )
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id"), nullable=False)
    capture_id: Mapped[str | None] = mapped_column(ForeignKey("grant_captures.id"))
    reference_id: Mapped[str | None] = mapped_column(
        ForeignKey("document_references.id")
    )
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    locator: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class FindingEvidence(Base):
    __tablename__ = "finding_evidence"
    finding_id: Mapped[str] = mapped_column(
        ForeignKey("findings.id", ondelete="CASCADE"), primary_key=True
    )
    evidence_id: Mapped[str] = mapped_column(
        ForeignKey("evidences.id", ondelete="CASCADE"), primary_key=True
    )
    relation: Mapped[str] = mapped_column(String(40), nullable=False)


class Verification(Base):
    __tablename__ = "verifications"
    id: Mapped[str] = idcol()
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False
    )
    finding_id: Mapped[str | None] = mapped_column(ForeignKey("findings.id"))
    verifier_model: Mapped[str] = mapped_column(String(240), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)


class PendingQuestion(Base):
    __tablename__ = "pending_questions"
    id: Mapped[str] = idcol()
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = idcol()
    created_at: Mapped[datetime] = stamp()
    updated_at: Mapped[datetime] = stamp()
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    state: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class Turn(Base):
    __tablename__ = "turns"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = stamp()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    retry_of_turn_id: Mapped[str | None] = mapped_column(ForeignKey("turns.id"))
    logical_turn_id: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("conversation_id", "sequence"),)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[str | None] = mapped_column(ForeignKey("turns.id"))
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = stamp()


class ApplicantProfile(Base):
    __tablename__ = "applicant_profiles"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = stamp()
    __table_args__ = (UniqueConstraint("conversation_id", "version"),)


class ProfileFact(Base):
    __tablename__ = "profile_facts"
    __table_args__ = (
        CheckConstraint(
            "certainty IN ('explicit','inferred','unknown','hypothetical')",
            name="ck_profile_fact_certainty",
        ),
    )
    id: Mapped[str] = idcol()
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("applicant_profiles.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    value: Mapped[dict] = mapped_column(JSON, nullable=False)
    certainty: Mapped[str] = mapped_column(String(24), nullable=False)


class ConversationGrant(Base):
    __tablename__ = "conversation_grants"
    __table_args__ = (
        CheckConstraint(
            "state IN ('recovered','recommended','selected','investigated','evaluated')",
            name="ck_conversation_grant_state",
        ),
    )
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    grant_id: Mapped[str] = mapped_column(ForeignKey("grants.id"), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = stamp()


class ConversationResult(Base):
    __tablename__ = "conversation_results"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    artifact: Mapped[dict] = mapped_column(JSON, nullable=False)
    profile_version: Mapped[int | None] = mapped_column(Integer)
    profile_fingerprint: Mapped[str | None] = mapped_column(String(64))
    turn_id: Mapped[str | None] = mapped_column(ForeignKey("turns.id"))
    created_at: Mapped[datetime] = stamp()


class EligibilityEvaluation(Base):
    __tablename__ = "eligibility_evaluations"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    grant_id: Mapped[str] = mapped_column(ForeignKey("grants.id"), nullable=False)
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("applicant_profiles.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = stamp()


class RequirementAssessment(Base):
    __tablename__ = "requirement_assessments"
    id: Mapped[str] = idcol()
    evaluation_id: Mapped[str] = mapped_column(
        ForeignKey("eligibility_evaluations.id", ondelete="CASCADE"), nullable=False
    )
    finding_id: Mapped[str | None] = mapped_column(ForeignKey("findings.id"))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[dict] = mapped_column(JSON, nullable=False)


class ConversationReference(Base):
    __tablename__ = "conversation_references"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[str | None] = mapped_column(ForeignKey("messages.id"))
    evidence_id: Mapped[str | None] = mapped_column(ForeignKey("evidences.id"))
    grant_id: Mapped[str | None] = mapped_column(ForeignKey("grants.id"))
    label: Mapped[str] = mapped_column(String(80), nullable=False)


class ModelConfiguration(Base):
    __tablename__ = "model_configurations"
    id: Mapped[str] = idcol()
    purpose: Mapped[str] = mapped_column(String(80), nullable=False)
    model: Mapped[str] = mapped_column(String(240), nullable=False)
    revision: Mapped[str | None] = mapped_column(String(240))
    config: Mapped[dict] = mapped_column(JSON, nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(120))
    contract_version: Mapped[str | None] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ModelInference(Base):
    __tablename__ = "model_inferences"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    turn_id: Mapped[str | None] = mapped_column(ForeignKey("turns.id"))
    configuration_id: Mapped[str | None] = mapped_column(
        ForeignKey("model_configurations.id")
    )
    requested_model: Mapped[str] = mapped_column(String(240), nullable=False)
    effective_model: Mapped[str | None] = mapped_column(String(240))
    tokens_input: Mapped[int | None] = mapped_column(Integer)
    tokens_output: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = stamp()


class ToolExecution(Base):
    __tablename__ = "tool_executions"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    turn_id: Mapped[str | None] = mapped_column(ForeignKey("turns.id"))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    input: Mapped[dict] = mapped_column(JSON, nullable=False)
    output: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    attempts: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = stamp()


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"
    id: Mapped[str] = idcol()
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    selection: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    started_at: Mapped[datetime] = stamp()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class PipelineTask(Base):
    __tablename__ = "pipeline_tasks"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "stage", "target_id", name="uq_pipeline_stage_target"
        ),
    )
    id: Mapped[str] = idcol()
    run_id: Mapped[str] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    grant_id: Mapped[str | None] = mapped_column(ForeignKey("grants.id"))
    stage: Mapped[str] = mapped_column(String(48), nullable=False)
    target_id: Mapped[str] = mapped_column(String(240), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    details: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = stamp()


Index("ix_capture_grant_time", GrantCapture.grant_id, GrantCapture.captured_at)
Index(
    "uq_active_model_purpose",
    ModelConfiguration.purpose,
    unique=True,
    sqlite_where=ModelConfiguration.active.is_(True),
)
Index("ix_chunk_indexed_position", Chunk.indexed_document_id, Chunk.position)
Index("ix_evidence_investigation", Evidence.investigation_id)
Index(
    "ix_conversation_grant_state",
    ConversationGrant.conversation_id,
    ConversationGrant.state,
)


class ActionExecution(Base):
    __tablename__ = "action_executions"
    id: Mapped[str] = idcol()
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    turn_id: Mapped[str | None] = mapped_column(ForeignKey("turns.id"))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    input: Mapped[dict] = mapped_column(JSON, nullable=False)
    output: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    attempts: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = stamp()
