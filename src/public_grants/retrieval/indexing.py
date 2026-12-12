"""Escritura incremental de índices léxicos y vectoriales."""

from __future__ import annotations

import time
import uuid

from sqlalchemy import select

from ..corpus.progress import emit_progress
from ..persistence.identity import _hash, _id
from ..persistence.models import (
    Chunk,
    ChunkEmbedding,
    ChunkLexicalIndex,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    Grant,
    GrantCapture,
    GrantEmbedding,
    GrantLexicalIndex,
    GrantSearchRepresentation,
    IndexedDocument,
    LexicalDocument,
)


class CorpusIndexing:
    """Escritura incremental de índices léxicos y vectoriales."""

    def __init__(self, retrieval):
        self.retrieval = retrieval
        self.sessions = retrieval.sessions
        self.config = retrieval.config

    def index_lexical(self, *, grant_ids=None, progress=None):
        indexed = self._indexed_for(grant_ids)
        count = 0
        chunking_version = self.retrieval._active_chunking_version()
        emit_progress(progress, "lexical", "started", total=len(indexed))
        with self.sessions.begin() as s:
            for position, idx in enumerate(indexed, 1):
                chunks = list(
                    s.scalars(
                        select(Chunk)
                        .where(
                            Chunk.indexed_document_id == idx,
                            Chunk.chunking_version == chunking_version,
                        )
                        .order_by(Chunk.position)
                    )
                )
                if not chunks:
                    continue
                text_body = "\n\n".join(c.text for c in chunks)
                context = "\n".join(
                    str(c.locator.get("context_text", "")) for c in chunks
                )
                row = s.scalar(
                    select(LexicalDocument).where(
                        LexicalDocument.indexed_document_id == idx
                    )
                )
                if row is None:
                    s.add(
                        LexicalDocument(
                            id=_id("lexical", idx),
                            indexed_document_id=idx,
                            text=text_body,
                            context=context,
                        )
                    )
                    count += 1
                elif row.text != text_body or row.context != context:
                    row.text = text_body
                    row.context = context
                    count += 1
                for chunk in chunks:
                    chunk_context = " ".join(
                        str(x)
                        for x in [
                            chunk.locator.get("context_text", ""),
                            *chunk.section_hierarchy,
                        ]
                        if x
                    )
                    chunk_row = s.scalar(
                        select(ChunkLexicalIndex).where(
                            ChunkLexicalIndex.chunk_id == chunk.id
                        )
                    )
                    if chunk_row is None:
                        s.add(
                            ChunkLexicalIndex(
                                id=_id("chunk-lexical", chunk.id),
                                chunk_id=chunk.id,
                                text=chunk.text,
                                context=chunk_context,
                            )
                        )
                        count += 1
                    elif (
                        chunk_row.text != chunk.text
                        or chunk_row.context != chunk_context
                    ):
                        chunk_row.text = chunk.text
                        chunk_row.context = chunk_context
                        count += 1
                emit_progress(
                    progress,
                    "lexical",
                    "document_complete",
                    indexed_document_id=idx,
                    total=len(indexed),
                    processed=position,
                    entries_updated=count,
                )
        return {"lexical_documents_and_chunks_updated": count}

    def _indexed_for(self, grant_ids=None):
        with self.sessions() as s:
            q = (
                select(
                    IndexedDocument,
                    DocumentRepresentation,
                    DocumentObject,
                    DocumentReference,
                )
                .join(
                    DocumentRepresentation,
                    IndexedDocument.representation_id == DocumentRepresentation.id,
                )
                .join(
                    DocumentObject,
                    DocumentRepresentation.object_id == DocumentObject.id,
                )
                .join(
                    DocumentReference, DocumentReference.object_id == DocumentObject.id
                )
            )
            refs = list(s.execute(q))
            grant_ids = grant_ids or None
            latest = {
                g: s.scalar(
                    select(GrantCapture.id)
                    .where(GrantCapture.grant_id == g)
                    .order_by(GrantCapture.version.desc())
                    .limit(1)
                )
                for g in {ref.grant_id for idx, rep, obj, ref in refs}
            }
            active = []
            for idx, rep, obj, ref in refs:
                if grant_ids and ref.grant_id not in grant_ids:
                    continue
                if (
                    ref.capture_id == latest.get(ref.grant_id)
                    and rep.config_hash == self.retrieval._active_processing_hash()
                    and rep.processor == self.config.processing.processor
                    and rep.version == str(self.config.processing.version)
                ):
                    active.append(idx.id)
            return list(dict.fromkeys(active))

    def embed_documents(self, *, grant_ids=None, progress=None):
        embed_started = time.monotonic()
        emit_progress(
            progress,
            "embed",
            "model_loading",
            model=self.config.embedding.model,
            revision=self.config.embedding.revision,
            configured_device=self.config.embedding.device,
        )
        try:
            profile_id, profile = self.retrieval._profile()
        except Exception as exc:
            emit_progress(progress, "embed", "model_failed", error=str(exc))
            raise
        indexed = self._indexed_for(grant_ids)
        inputs = []
        records = []
        reused = 0
        candidate_chunks = 0
        with self.sessions() as s:
            for idx in indexed:
                for chunk in s.scalars(
                    select(Chunk)
                    .where(
                        Chunk.indexed_document_id == idx,
                        Chunk.chunking_version
                        == self.retrieval._active_chunking_version(),
                    )
                    .order_by(Chunk.position)
                ):
                    candidate_chunks += 1
                    input_hash = _hash(
                        [profile_id, chunk.text, chunk.locator.get("context_text", "")]
                    )
                    prior = s.scalar(
                        select(ChunkEmbedding).where(
                            ChunkEmbedding.profile_id == profile_id,
                            ChunkEmbedding.chunk_id == chunk.id,
                        )
                    )
                    if (
                        prior
                        and prior.input_hash == input_hash
                        and prior.representation_hash == chunk.content_hash
                        and self.retrieval._valid_blob(
                            prior.vector_blob,
                            profile["dimensions"],
                            profile["normalization"].startswith("l2"),
                        )
                    ):
                        reused += 1
                        continue
                    text_value = chunk.text
                    if profile["document_prefix"]:
                        text_value = profile["document_prefix"] + text_value
                    inputs.append(text_value)
                    records.append((chunk.id, input_hash, chunk.content_hash))
        emit_progress(
            progress,
            "embed",
            "vectorization_started",
            model=profile["model"],
            revision=profile["revision"],
            dimensions=profile["dimensions"],
            device=str(
                getattr(
                    getattr(self.retrieval.embedding_provider, "model", None),
                    "device",
                    None,
                )
                or self.retrieval.embedding_provider.describe().operational_configuration.get(
                    "device"
                )
                or self.config.embedding.device
            ),
            total=candidate_chunks,
            pending=len(inputs),
            reused=reused,
        )
        count = 0
        try:
            batch_size = 32
            for offset in range(0, len(records), batch_size):
                batch_records = records[offset : offset + batch_size]
                vectors = self.retrieval.embedding_provider.embed_documents(
                    inputs[offset : offset + batch_size]
                )
                if len(vectors) != len(batch_records):
                    raise ValueError(
                        "El proveedor devolvió un número incorrecto de embeddings."
                    )
                with self.sessions.begin() as s:
                    for (chunk_id, input_hash, rep_hash), vector in zip(
                        batch_records, vectors
                    ):
                        blob = self.retrieval._vector_blob(
                            vector,
                            profile["dimensions"],
                            profile["normalization"].startswith("l2"),
                        )
                        row = s.scalar(
                            select(ChunkEmbedding).where(
                                ChunkEmbedding.profile_id == profile_id,
                                ChunkEmbedding.chunk_id == chunk_id,
                            )
                        )
                        values = dict(
                            vector_blob=blob,
                            input_hash=input_hash,
                            dimensions=profile["dimensions"],
                            dtype="float32",
                            normalized=profile["normalization"].startswith("l2"),
                            representation_hash=rep_hash,
                        )
                        if row is None:
                            s.add(
                                ChunkEmbedding(
                                    id=str(uuid.uuid4()),
                                    profile_id=profile_id,
                                    chunk_id=chunk_id,
                                    **values,
                                )
                            )
                        else:
                            for k, v in values.items():
                                setattr(row, k, v)
                        count += 1
                elapsed = time.monotonic() - embed_started
                emit_progress(
                    progress,
                    "embed",
                    "batch_complete",
                    processed=count,
                    total=len(records),
                    reused=reused,
                    pending=len(records) - count,
                    batch_size=len(batch_records),
                    elapsed_seconds=elapsed,
                    fragments_per_second=(count / elapsed if elapsed > 0 else None),
                )
        except Exception as exc:
            emit_progress(
                progress,
                "embed",
                "failed",
                error=str(exc),
                processed=count,
                total=len(records),
                reused=reused,
            )
            raise
        emit_progress(
            progress,
            "embed",
            "complete",
            processed=count,
            total=len(records),
            reused=reused,
            elapsed_seconds=time.monotonic() - embed_started,
            fragments_per_second=(
                count / (time.monotonic() - embed_started)
                if time.monotonic() > embed_started
                else None
            ),
        )
        return {
            "profile_id": profile_id,
            "embeddings_created_or_repaired": count,
            "reused": reused,
            "failed": 0,
        }

    def index_grants(self, *, grant_ids=None, progress=None):
        profile_id, profile = self.retrieval._profile()
        count = 0
        with self.sessions() as s:
            grants = list(
                s.scalars(
                    select(Grant).where(Grant.id.in_(grant_ids) if grant_ids else True)
                )
            )
        reused = 0
        emit_progress(
            progress,
            "grant-index",
            "candidates",
            total=len(grants),
            model=profile["model"],
            revision=profile["revision"],
            dimensions=profile["dimensions"],
        )
        for position, grant in enumerate(grants, 1):
            from ..classification.context import bounded_classification_context

            limits = self.retrieval.config.inference.per_role.get("classification", {})
            context = bounded_classification_context(
                grant,
                context_window=limits.get("context_tokens", self.retrieval.config.inference.context_tokens),
                max_tokens=limits.get("max_output_tokens", self.retrieval.config.inference.max_output_tokens),
            )
            with self.sessions() as s:
                cls = self.retrieval.current_characterization(s, grant)
            from ..classification.context import grant_representation

            text_body, fingerprint = grant_representation(grant, cls, context=context)
            representation_id = _id("grant-representation", grant.id, fingerprint)
            with self.sessions.begin() as s:
                rep = s.get(GrantSearchRepresentation, representation_id)
                if rep is None:
                    s.add(
                        GrantSearchRepresentation(
                            id=representation_id,
                            grant_id=grant.id,
                            version="compact-metadata+classification-v2",
                            text=text_body,
                            fingerprint=fingerprint,
                        )
                    )
                s.flush()
                lex = s.scalar(
                    select(GrantLexicalIndex).where(
                        GrantLexicalIndex.grant_id == grant.id,
                        GrantLexicalIndex.representation_id == representation_id,
                    )
                )
                if lex is None:
                    s.add(
                        GrantLexicalIndex(
                            id=_id("grant-lexical", representation_id),
                            grant_id=grant.id,
                            representation_id=representation_id,
                            text=text_body,
                        )
                    )
            input_text = (
                profile["document_prefix"] + text_body
                if profile["document_prefix"]
                else text_body
            )
            with self.sessions() as s:
                existing = s.scalar(
                    select(GrantEmbedding).where(
                        GrantEmbedding.profile_id == profile_id,
                        GrantEmbedding.grant_id == grant.id,
                        GrantEmbedding.representation_id == representation_id,
                    )
                )
            if (
                existing
                and existing.representation_hash == fingerprint
                and self.retrieval._valid_blob(
                    existing.vector_blob,
                    profile["dimensions"],
                    profile["normalization"].startswith("l2"),
                )
            ):
                reused += 1
                emit_progress(
                    progress,
                    "grant-index",
                    "grant_reused",
                    identifier=grant.official_id,
                    total=len(grants),
                    processed=position,
                    reused=reused,
                )
                continue
            emit_progress(
                progress,
                "grant-index",
                "embedding_started",
                identifier=grant.official_id,
                total=len(grants),
                processed=position - 1,
            )
            vector = self.retrieval.embedding_provider.embed_documents([input_text])[0]
            blob = self.retrieval._vector_blob(
                vector, profile["dimensions"], profile["normalization"].startswith("l2")
            )
            with self.sessions.begin() as s:
                row = s.scalar(
                    select(GrantEmbedding).where(
                        GrantEmbedding.profile_id == profile_id,
                        GrantEmbedding.grant_id == grant.id,
                        GrantEmbedding.representation_id == representation_id,
                    )
                )
                vals = {
                    "vector_blob": blob,
                    "dimensions": profile["dimensions"],
                    "dtype": "float32",
                    "normalized": profile["normalization"].startswith("l2"),
                    "representation_hash": fingerprint,
                }
                if row is None:
                    s.add(
                        GrantEmbedding(
                            id=str(uuid.uuid4()),
                            profile_id=profile_id,
                            grant_id=grant.id,
                            representation_id=representation_id,
                            **vals,
                        )
                    )
                else:
                    for k, v in vals.items():
                        setattr(row, k, v)
            count += 1
            emit_progress(
                progress,
                "grant-index",
                "grant_complete",
                identifier=grant.official_id,
                total=len(grants),
                processed=position,
                reused=reused,
                completed=count,
            )
        return {
            "grant_vectors_created_or_repaired": count,
            "reused": reused,
            "failed": 0,
        }
