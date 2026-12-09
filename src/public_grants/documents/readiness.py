"""Preparación técnica y cobertura documental calculadas desde relaciones."""

import json
from hashlib import sha256

from sqlalchemy import select

from ..catalog.temporal import officially_cancelled, temporal_status
from ..classification.compatibility import resolve_characterization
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
    GrantLexicalIndex,
    GrantSearchRepresentation,
    IndexedDocument,
)


def _fingerprint(value):
    return sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode()
    ).hexdigest()


def _status(total, ready):
    return (
        "unknown"
        if total == 0
        else ("ready" if ready == total else ("missing" if ready == 0 else "partial"))
    )


def preparation_status(session, grant_id, *, application=None, storage=None):
    grant = session.get(Grant, grant_id)
    if grant is None:
        raise KeyError(f"Convocatoria inexistente: {grant_id}")
    capture = session.scalar(
        select(GrantCapture)
        .where(GrantCapture.grant_id == grant_id)
        .order_by(GrantCapture.version.desc(), GrantCapture.captured_at.desc())
        .limit(1)
    )
    base = {
        "temporal_state": temporal_status(grant),
        "official_cancellation": officially_cancelled(grant),
        "discovery": "ready" if grant.official_id else "partial",
    }
    if capture is None:
        return {
            **base,
            "capture_id": None,
            "acquisition": "missing",
            "document_coverage": "unknown",
            "regulatory_coverage": "unknown",
            "known_references": 0,
            "downloaded_documents": 0,
            "pending_external_references": 0,
            "excluded_policy_references": 0,
            "processable_documents": 0,
            "pending_documents": 0,
            "failed_conversions": 0,
            "unsupported_documents": 0,
            "excluded_web_pages": 0,
            "processed_documents": 0,
            "processing": "missing",
            "chunks": 0,
            "fragmentation": "missing",
            "lexical_chunks": 0,
            "lexical_index": "missing",
            "vector_chunks": 0,
            "vector_index": "missing",
            "characterization": "missing",
            "documentary_investigation": "unavailable",
            "errors": [],
            "limitations": ["No existe captura adquirida."],
        }
    refs = list(
        session.scalars(
            select(DocumentReference).where(DocumentReference.capture_id == capture.id)
        )
    )
    downloaded_refs = []
    errors = []
    pending = 0
    excluded_policy = 0
    for ref in refs:
        if not ref.object_id:
            status = (ref.metadata_json or {}).get("acquisition_status")
            if (
                status == "excluded_by_policy"
                or (ref.metadata_json or {}).get("reference_classification")
                == "excluded_by_policy"
            ):
                excluded_policy += 1
            elif ref.url:
                pending += 1
            continue
        obj = session.get(DocumentObject, ref.object_id)
        if obj and (
            storage is None
            or storage.verify_path(obj.original_path, obj.sha256, obj.size_bytes)
        ):
            downloaded_refs.append((ref, obj))
        else:
            errors.append(f"objeto_ausente_o_hash_invalido:{ref.id}")
    object_ids = {obj.id for _, obj in downloaded_refs}
    object_refs = {}
    for ref, obj in downloaded_refs:
        object_refs.setdefault(obj.id, []).append(ref)
    object_rows = {obj.id: obj for _, obj in downloaded_refs}
    api_description_ids = {
        obj_id
        for obj_id, rows in object_refs.items()
        if any(ref.role == "api_description" for ref in rows)
    }
    excluded_web_pages = {
        obj_id
        for obj_id, obj in object_rows.items()
        if obj.detected_format == "html" and obj_id not in api_description_ids
    }
    unsupported = {
        obj_id
        for obj_id, obj in object_rows.items()
        if obj.processing_status == "excluded" and obj_id not in excluded_web_pages
    }
    failed_conversions = {
        obj_id
        for obj_id, obj in object_rows.items()
        if obj.processing_status == "failed"
    }
    processable_object_ids = object_ids - excluded_web_pages - unsupported
    processing = (
        application.processing.model_dump()
        if application
        else {"processor": "docling", "version": "2", "options": {}}
    )
    processing_hash = _fingerprint(
        {
            **processing.get("options", {}),
            "processor": processing["processor"],
            "version": processing["version"],
        }
    )
    reps = list(
        session.scalars(
            select(DocumentRepresentation).where(
                DocumentRepresentation.object_id.in_(
                    processable_object_ids or {"__none__"}
                ),
                DocumentRepresentation.processor == processing["processor"],
                DocumentRepresentation.version == str(processing["version"]),
                DocumentRepresentation.config_hash == processing_hash,
            )
        )
    )
    valid_rep_ids = set()
    for rep in reps:
        path = (storage.root / rep.path) if storage else None
        if path is None or not path.is_file():
            errors.append(f"representacion_ausente:{rep.id}")
            continue
        if sha256(path.read_bytes()).hexdigest() != rep.content_sha256:
            errors.append(f"representacion_hash_invalido:{rep.id}")
            continue
        valid_rep_ids.add(rep.id)
    processed_object_ids = {rep.object_id for rep in reps if rep.id in valid_rep_ids}
    indexed = list(
        session.scalars(
            select(IndexedDocument).where(
                IndexedDocument.representation_id.in_(valid_rep_ids or {"__none__"})
            )
        )
    )
    indexed_by_rep = {x.representation_id: x for x in indexed}
    indexed_ids = {x.id for x in indexed}
    if application:
        from ..documents.chunking import ChunkingConfig

        chunking = application.chunking
        active_chunk_version = ChunkingConfig(
            target_tokens=chunking.target_tokens,
            max_tokens=chunking.max_tokens,
            overlap_tokens=chunking.overlap_tokens,
        ).fingerprint
    else:
        active_chunk_version = None
    chunk_query = select(Chunk).where(
        Chunk.indexed_document_id.in_(indexed_ids or {"__none__"})
    )
    if active_chunk_version:
        chunk_query = chunk_query.where(Chunk.chunking_version == active_chunk_version)
    chunks = list(session.scalars(chunk_query))
    current_occurrences = list(
        session.scalars(
            select(ChunkOccurrence).where(
                ChunkOccurrence.capture_id == capture.id,
                ChunkOccurrence.reference_id.in_({r.id for r in refs} or {"__none__"}),
            )
        )
    )
    occurrence_ids = {o.chunk_id for o in current_occurrences}
    accessible = {c.id for c in chunks} & occurrence_ids
    lexical_chunk_ids = set(
        session.scalars(
            select(ChunkLexicalIndex.chunk_id).where(
                ChunkLexicalIndex.chunk_id.in_(accessible or {"__none__"})
            )
        )
    )
    lexical_chunks = {
        c.id for c in chunks if c.id in accessible and c.id in lexical_chunk_ids
    }
    profile_ids = set()
    if application:
        expected = {
            "model": application.embedding.model,
            "revision": application.embedding.revision,
            "dimensions": application.embedding.dimensions,
            "normalization": application.embedding.normalization,
            "dtype": application.embedding.dtype,
            "document_prefix": application.embedding.document_prefix,
            "length_policy": application.embedding.length_policy,
            "max_sequence_length": application.embedding.max_sequence_length,
        }
        for profile in session.scalars(select(EmbeddingProfile)):
            if all(
                v is None or profile.config.get(k) == v for k, v in expected.items()
            ):
                profile_ids.add(profile.id)
    vector_chunks = set()
    if profile_ids:
        for emb in session.scalars(
            select(ChunkEmbedding).where(
                ChunkEmbedding.profile_id.in_(profile_ids),
                ChunkEmbedding.chunk_id.in_(accessible or {"__none__"}),
            )
        ):
            prof = session.get(EmbeddingProfile, emb.profile_id)
            if (
                prof
                and emb.dtype == "float32"
                and emb.dimensions == prof.dimensions
                and len(emb.vector_blob) == 4 * prof.dimensions
            ):
                import numpy as np

                vec = np.frombuffer(emb.vector_blob, dtype=np.float32)
                if np.isfinite(vec).all() and (
                    not emb.normalized or abs(float(np.linalg.norm(vec)) - 1) < 1e-4
                ):
                    vector_chunks.add(emb.chunk_id)
    compatible = resolve_characterization(session, grant, application) is not None
    # Una convocatoria puede descubrirse por metadatos aunque todavía no tenga LLM.
    search_rep = session.scalar(
        select(GrantSearchRepresentation.id)
        .where(GrantSearchRepresentation.grant_id == grant_id)
        .limit(1)
    )
    search_lex = bool(
        session.scalar(
            select(GrantLexicalIndex.id)
            .where(GrantLexicalIndex.grant_id == grant_id)
            .limit(1)
        )
    )
    tech = (
        "ready"
        if capture.technical_status in {"acquired", "completed", "complete"}
        else capture.technical_status
    )
    all_refs_downloaded = bool(refs) and len(downloaded_refs) == len(refs)
    # Cada referencia descargada debe poder llegar a un chunk actual, léxico y vectorial.
    occurrence_map = {}
    for occ in current_occurrences:
        occurrence_map.setdefault(occ.reference_id, set()).add(occ.chunk_id)
    reps_by_object = {rep.object_id: rep.id for rep in reps if rep.id in valid_rep_ids}
    refs_have_chunks = (
        all(
            r.object_id
            and r.object_id in reps_by_object
            and reps_by_object[r.object_id] in indexed_by_rep
            and any(
                c.indexed_document_id == indexed_by_rep[reps_by_object[r.object_id]].id
                and c.id in occurrence_map.get(r.id, set())
                for c in chunks
            )
            for r in refs
        )
        if refs
        else False
    )
    fully_indexed = (
        bool(accessible)
        and accessible.issubset(lexical_chunks)
        and accessible.issubset(vector_chunks)
    )
    investigable = all_refs_downloaded and refs_have_chunks and fully_indexed
    limitations = []
    if not refs:
        limitations.append(
            "La fuente no proporcionó referencias documentales; no se infiere ausencia de requisitos."
        )
    if pending:
        limitations.append(f"{pending} referencias externas siguen pendientes.")
    if excluded_policy:
        limitations.append(
            f"{excluded_policy} referencias externas excluidas por la política de adquisición."
        )
    if excluded_web_pages:
        limitations.append(
            f"{len(excluded_web_pages)} páginas web genéricas se conservan como originales y no se indexan."
        )
    if unsupported:
        limitations.append(
            f"{len(unsupported)} objetos tienen formatos no compatibles."
        )
    return {
        **base,
        "capture_id": capture.id,
        "acquisition": tech,
        "document_coverage": capture.document_coverage or "unknown",
        "regulatory_coverage": capture.regulatory_coverage or "unknown",
        "known_references": len(refs),
        "downloaded_documents": len(downloaded_refs),
        "pending_external_references": pending,
        "excluded_policy_references": excluded_policy,
        "processable_documents": len(processable_object_ids),
        "pending_documents": len(processable_object_ids - processed_object_ids),
        "failed_conversions": len(failed_conversions),
        "unsupported_documents": len(unsupported),
        "excluded_web_pages": len(excluded_web_pages),
        "processed_documents": len(processed_object_ids),
        "processing": _status(len(processable_object_ids), len(processed_object_ids)),
        "chunks": len(accessible),
        "fragmentation": _status(
            len(indexed_ids),
            len({c.indexed_document_id for c in chunks if c.id in accessible}),
        ),
        "lexical_chunks": len(lexical_chunks),
        "lexical_index": _status(len(accessible), len(lexical_chunks)),
        "vector_chunks": len(vector_chunks),
        "vector_index": _status(len(accessible), len(vector_chunks)),
        "characterization": "ready" if compatible else "missing",
        "search_representation": "ready" if search_rep else "missing",
        "discovery": "ready" if search_rep and search_lex else "partial",
        "documentary_investigation": "ready"
        if investigable
        else ("unavailable" if not refs else "partial"),
        "errors": errors,
        "limitations": limitations,
    }
