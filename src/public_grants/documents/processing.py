"""Preparación y fragmentación de representaciones documentales."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ..catalog.normalization import _mapping
from ..corpus.progress import emit_progress
from ..documents.chunking import (
    ChunkingConfig as StructuralConfig,
)
from ..documents.chunking import (
    DocumentBlock,
    StructuralChunker,
)
from ..persistence.config import ApplicationConfig
from ..persistence.identity import _id, _json, processing_fingerprint
from ..persistence.models import (
    Chunk,
    ChunkOccurrence,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    Grant,
    GrantCapture,
    IndexedDocument,
    ProcessingTask,
)
from .storage import DocumentStorage


class _RecoverableDocumentError(Exception):
    """Error de lectura o conversión aislado a un único objeto."""


class DocumentPreparation:
    """Preparación y fragmentación de representaciones documentales."""

    def __init__(
        self,
        config: ApplicationConfig,
        sessions: sessionmaker,
        storage: DocumentStorage,
        processor,
    ):
        self.storage = storage
        self.processor = processor
        self.sessions = sessions
        self.config = config

    def reclassify_objects(self, *, source=None, identifier=None, progress=None):
        """Revisa formatos y referencias ya persistidos sin acceder a la red."""
        from urllib.parse import urlsplit

        from ..acquisition.documents import DOCUMENT_HOSTS
        from ..documents.formats import identify_format

        with self.sessions() as s:
            refs = list(
                s.scalars(
                    select(DocumentReference)
                    .join(Grant, Grant.id == DocumentReference.grant_id)
                    .where(
                        *([Grant.source_id == source] if source else []),
                        *(
                            [Grant.official_id == str(identifier)]
                            if identifier is not None
                            else []
                        ),
                    )
                )
            )
            object_ids = list(
                dict.fromkeys(ref.object_id for ref in refs if ref.object_id)
            )
            objects = list(
                s.scalars(
                    select(DocumentObject).where(
                        DocumentObject.id.in_(object_ids or {"__none__"})
                    )
                )
            )
        by_object = {}
        for ref in refs:
            if ref.object_id:
                by_object.setdefault(ref.object_id, []).append(ref)
        counts = {
            "pdf": 0,
            "docx": 0,
            "html": 0,
            "text": 0,
            "zip": 0,
            "unknown": 0,
            "excluded_references": 0,
            "errors": [],
        }
        emit_progress(
            progress,
            "reclassify",
            "started",
            total=len(objects) + sum(not r.object_id for r in refs),
        )
        processed = 0
        for obj in objects:
            path = self.storage.resolve_path(obj.original_path)
            names = [r.url for r in by_object.get(obj.id, []) if r.url]
            names.extend(
                _mapping(r.metadata_json).get("name") for r in by_object.get(obj.id, [])
            )
            content_type = next(
                (
                    _mapping(r.metadata_json).get("downloaded_content_type")
                    or _mapping(r.metadata_json).get("format")
                    for r in by_object.get(obj.id, [])
                    if _mapping(r.metadata_json).get("downloaded_content_type")
                    or _mapping(r.metadata_json).get("format")
                ),
                None,
            )
            try:
                if not self.storage.verify_path(
                    obj.original_path, obj.sha256, obj.size_bytes
                ):
                    raise ValueError("original_ausente_o_hash_invalido")
                detection = identify_format(
                    path,
                    content_type=content_type,
                    original_name=next((x for x in names if x), None),
                )
            except Exception as exc:
                with self.sessions.begin() as s:
                    row = s.get(DocumentObject, obj.id)
                    row.processing_status = "failed"
                    row.processing_detail = f"format_detection: {exc}"
                counts["errors"].append(
                    {"object_id": obj.id, "sha256": obj.sha256, "error": str(exc)}
                )
                emit_progress(
                    progress,
                    "reclassify",
                    "object_failed",
                    object_id=obj.id,
                    sha256=obj.sha256,
                    error=str(exc),
                )
                processed += 1
                continue
            with self.sessions.begin() as s:
                row = s.get(DocumentObject, obj.id)
                row.detected_format = detection.format
                row.mime_type = detection.mime_type
                row.format_detection_source = detection.source
                official_description = any(
                    r.role == "api_description" for r in by_object.get(obj.id, [])
                )
                if detection.format == "html" and not official_description:
                    row.processing_status = "excluded"
                    row.processing_detail = "web_page_reference_not_indexed"
                elif (
                    row.processing_status == "excluded"
                    and row.processing_detail == "web_page_reference_not_indexed"
                ):
                    row.processing_status = "pending"
                    row.processing_detail = None
                elif row.processing_status == "failed" and str(
                    row.processing_detail or ""
                ).startswith("format_detection:"):
                    row.processing_status = "pending"
                    row.processing_detail = None
                for ref in s.scalars(
                    select(DocumentReference).where(
                        DocumentReference.object_id == obj.id
                    )
                ):
                    meta = dict(ref.metadata_json or {})
                    meta["reference_classification"] = (
                        "official_description"
                        if ref.role == "api_description"
                        else "web_page"
                        if detection.format == "html"
                        else "downloadable"
                    )
                    ref.metadata_json = meta
            counts[detection.format] += 1
            processed += 1
            emit_progress(
                progress,
                "reclassify",
                "object_classified",
                object_id=obj.id,
                sha256=obj.sha256,
                format=detection.format,
                mime_type=detection.mime_type,
                detection_source=detection.source,
                size_bytes=obj.size_bytes,
                processed=processed,
                total=len(objects) + sum(not r.object_id for r in refs),
            )
        for ref in refs:
            if ref.object_id:
                continue
            metadata = dict(ref.metadata_json or {})
            host = urlsplit(ref.url or "").hostname
            if ref.url and host not in DOCUMENT_HOSTS:
                metadata.update(
                    reference_classification="excluded_by_policy",
                    acquisition_status="excluded_by_policy",
                    exclusion_reason="host_not_allowed",
                    error=None,
                )
                counts["excluded_references"] += 1
            else:
                metadata.setdefault("reference_classification", "external")
            with self.sessions.begin() as s:
                row = s.get(DocumentReference, ref.id)
                row.metadata_json = metadata
            processed += 1
            emit_progress(
                progress,
                "reclassify",
                "reference_classified",
                reference_id=ref.id,
                classification=metadata.get("reference_classification"),
                processed=processed,
                total=len(objects) + sum(not r.object_id for r in refs),
            )
        counts.update(
            total_objects=len(objects),
            processed=processed,
            status="partial" if counts["errors"] else "complete",
        )
        emit_progress(
            progress,
            "reclassify",
            "complete",
            **{k: v for k, v in counts.items() if k not in {"errors", "status"}},
            final_status=counts["status"],
            errors=len(counts["errors"]),
        )
        return counts

    def process(self, *, grant_ids=None, progress=None):
        try:
            return self._process_documents(grant_ids=grant_ids, progress=progress)
        finally:
            close = getattr(self.processor, "close", None)
            if callable(close):
                close()

    def _process_documents(self, *, grant_ids=None, progress=None):
        created = 0
        failed = 0
        excluded = 0
        reused = 0
        processed = 0
        errors = []
        docling_validated = False
        if not self.storage.root.is_dir() or not os.access(self.storage.root, os.R_OK):
            raise RuntimeError(
                f"El almacén documental no está disponible: {self.storage.root}"
            )
        with self.sessions() as s:
            refs = list(
                s.execute(
                    select(DocumentObject, DocumentReference)
                    .join(
                        DocumentReference,
                        DocumentReference.object_id == DocumentObject.id,
                    )
                    .where(
                        DocumentReference.grant_id.in_(grant_ids) if grant_ids else True
                    )
                )
            )
            latest = {
                g: s.scalar(
                    select(GrantCapture.id)
                    .where(GrantCapture.grant_id == g)
                    .order_by(GrantCapture.version.desc())
                    .limit(1)
                )
                for g in {ref.grant_id for _, ref in refs}
            }
            refs = [
                (obj, ref)
                for obj, ref in refs
                if ref.capture_id == latest.get(ref.grant_id)
            ]
            work = {obj.id: obj for obj, ref in refs}
            api_description_ids = {
                obj.id for obj, ref in refs if ref.role == "api_description"
            }
            reference_hints = {
                obj.id: [ref for candidate, ref in refs if candidate.id == obj.id]
                for obj in work.values()
            }
        total = len(work)
        done = 0
        emit_progress(progress, "process", "candidates", total=total)
        for obj in work.values():
            document_started = time.monotonic()
            cfg = {
                **self.config.processing.options,
                "processor": self.config.processing.processor,
                "version": self.config.processing.version,
            }
            config_hash = processing_fingerprint(self.config.processing)
            source = self.storage.resolve_path(obj.original_path)
            try:
                if not self.storage.verify_path(
                    obj.original_path, obj.sha256, obj.size_bytes
                ):
                    raise ValueError("original_ausente_o_hash_invalido")
                hints = reference_hints.get(obj.id, [])
                content_type = next(
                    (
                        _mapping(ref.metadata_json).get("downloaded_content_type")
                        or _mapping(ref.metadata_json).get("format")
                        for ref in hints
                        if _mapping(ref.metadata_json).get("downloaded_content_type")
                        or _mapping(ref.metadata_json).get("format")
                    ),
                    None,
                )
                original_name = next((ref.url for ref in hints if ref.url), source.name)
                from ..documents.formats import identify_format

                detection = identify_format(
                    source, content_type=content_type, original_name=original_name
                )
            except Exception as exc:
                failed += 1
                done += 1
                errors.append(
                    {"object_id": obj.id, "sha256": obj.sha256, "error": str(exc)}
                )
                with self.sessions.begin() as s:
                    row = s.get(DocumentObject, obj.id)
                    row.processing_status = "failed"
                    row.processing_detail = f"format_detection: {exc}"
                emit_progress(
                    progress,
                    "process",
                    "object_failed",
                    object_id=obj.id,
                    sha256=obj.sha256,
                    error=str(exc),
                    total=total,
                    processed=done,
                    failed=failed,
                    size_bytes=obj.size_bytes,
                    duration_seconds=time.monotonic() - document_started,
                )
                continue
            official_description = obj.id in api_description_ids
            if detection.format not in {"pdf", "docx", "html", "text"} or (
                detection.format == "html" and not official_description
            ):
                reason = (
                    "web_page_reference_not_indexed"
                    if detection.format == "html"
                    else f"unsupported_format:{detection.format}"
                )
                with self.sessions.begin() as s:
                    row = s.get(DocumentObject, obj.id)
                    row.mime_type = detection.mime_type
                    row.detected_format = detection.format
                    row.format_detection_source = detection.source
                    row.processing_status = "excluded"
                    row.processing_detail = reason
                excluded += 1
                done += 1
                emit_progress(
                    progress,
                    "process",
                    "object_excluded",
                    object_id=obj.id,
                    sha256=obj.sha256,
                    format=detection.format,
                    processor=None,
                    size_bytes=obj.size_bytes,
                    reason=reason,
                    total=total,
                    processed=done,
                    excluded=excluded,
                    duration_seconds=time.monotonic() - document_started,
                )
                continue
            selected_processor = (
                "docling"
                if detection.format in {"pdf", "docx"}
                else "official-description"
                if official_description
                else "plain-text"
            )
            with self.sessions.begin() as s:
                row = s.get(DocumentObject, obj.id)
                row.mime_type = detection.mime_type
                row.detected_format = detection.format
                row.format_detection_source = detection.source
                row.processing_status = "pending"
                row.processing_detail = None
            emit_progress(
                progress,
                "process",
                "object_started",
                object_id=obj.id,
                sha256=obj.sha256,
                format=detection.format,
                detection_source=detection.source,
                processor=selected_processor,
                size_bytes=obj.size_bytes,
                total=total,
                processed=done,
            )
            with self.sessions() as s:
                existing = s.scalar(
                    select(DocumentRepresentation.id).where(
                        DocumentRepresentation.object_id == obj.id,
                        DocumentRepresentation.processor
                        == self.config.processing.processor,
                        DocumentRepresentation.version
                        == self.config.processing.version,
                        DocumentRepresentation.config_hash == config_hash,
                    )
                )
            if existing:
                with self.sessions.begin() as s:
                    row = s.get(DocumentObject, obj.id)
                    row.processing_status = "processed"
                    row.processing_detail = None
                done += 1
                reused += 1
                processed += 1
                emit_progress(
                    progress,
                    "process",
                    "object_reused",
                    object_id=obj.id,
                    sha256=obj.sha256,
                    format=detection.format,
                    processor=selected_processor,
                    size_bytes=obj.size_bytes,
                    total=total,
                    processed=done,
                    reused=reused,
                    duration_seconds=time.monotonic() - document_started,
                )
                continue
            if detection.format in {"pdf", "docx"}:
                if self.processor is None:
                    raise RuntimeError(
                        "No hay procesador Docling configurado para PDF/DOCX."
                    )
                if not docling_validated and hasattr(self.processor, "validate"):
                    self.processor.validate()
                    docling_validated = True
            task_id = str(uuid.uuid4())
            with self.sessions.begin() as s:
                s.add(
                    ProcessingTask(
                        id=task_id,
                        object_id=obj.id,
                        processor=self.config.processing.processor,
                        version=self.config.processing.version,
                        config=cfg,
                        status="running",
                    )
                )
            try:
                if official_description or detection.format == "text":
                    from ..documents.text import strip_html

                    try:
                        original = source.read_text(encoding="utf-8", errors="replace")
                        markdown = (
                            strip_html(original)
                            if detection.format == "html"
                            else original
                        )
                    except Exception as exc:
                        raise _RecoverableDocumentError(str(exc)) from exc
                    output = {
                        "document_json": {"text": markdown},
                        "markdown": markdown,
                        "language": None,
                        "api_description": official_description,
                    }
                else:
                    suffix = ".pdf" if detection.format == "pdf" else ".docx"
                    with tempfile.TemporaryDirectory(
                        prefix="public-grants-doc-"
                    ) as temp:
                        compatible_input = Path(temp) / ("source" + suffix)
                        shutil.copyfile(source, compatible_input)
                        try:
                            output = self.processor.process(compatible_input)
                        except Exception as exc:
                            raise _RecoverableDocumentError(str(exc)) from exc
                files = []
                kinds = (
                    [
                        ("normalized_json", "document_json", ".json"),
                        ("markdown", "markdown", ".md"),
                    ]
                    if output.get("api_description") or detection.format == "text"
                    else [
                        ("docling_json", "document_json", ".json"),
                        ("markdown", "markdown", ".md"),
                    ]
                )
                for kind, key, suffix in kinds:
                    if key not in output or output[key] is None:
                        continue
                    content = (
                        output[key]
                        if isinstance(output[key], bytes)
                        else (
                            _json(output[key]).encode()
                            if kind == "docling_json"
                            else str(output[key]).encode()
                        )
                    )
                    path, digest = self.storage.put(
                        content, derived=True, suffix=suffix
                    )
                    files.append(
                        (kind, path.relative_to(self.storage.root).as_posix(), digest)
                    )
                with self.sessions.begin() as s:
                    if not files:
                        raise _RecoverableDocumentError(
                            f"No se generaron representaciones para {obj.sha256}."
                        )
                    for kind, path, digest in files:
                        s.add(
                            DocumentRepresentation(
                                id=str(uuid.uuid4()),
                                object_id=obj.id,
                                task_id=task_id,
                                processor=self.config.processing.processor,
                                version=self.config.processing.version,
                                config_hash=config_hash,
                                kind=kind,
                                path=path,
                                content_sha256=digest,
                                language=output.get("language"),
                            )
                        )
                    task = s.get(ProcessingTask, task_id)
                    task.status = "complete"
                    task.finished_at = datetime.now(timezone.utc)
                    row = s.get(DocumentObject, obj.id)
                    row.processing_status = "processed"
                    row.processing_detail = None
                created += len(files)
                processed += 1
                done += 1
                emit_progress(
                    progress,
                    "process",
                    "object_complete",
                    object_id=obj.id,
                    sha256=obj.sha256,
                    format=detection.format,
                    processor=selected_processor,
                    size_bytes=obj.size_bytes,
                    representations=len(files),
                    total=total,
                    processed=done,
                    reused=reused,
                    duration_seconds=time.monotonic() - document_started,
                )
            except Exception as exc:
                with self.sessions.begin() as s:
                    t = s.get(ProcessingTask, task_id)
                    t.status = "failed"
                    t.error = str(exc)
                    t.finished_at = datetime.now(timezone.utc)
                    row = s.get(DocumentObject, obj.id)
                    row.processing_status = "failed"
                    row.processing_detail = f"{type(exc).__name__}: {exc}"
                emit_progress(
                    progress,
                    "process",
                    "object_failed",
                    object_id=obj.id,
                    sha256=obj.sha256,
                    format=detection.format,
                    processor=selected_processor,
                    size_bytes=obj.size_bytes,
                    error=str(exc),
                    total=total,
                    processed=done,
                    failed=failed + 1,
                    duration_seconds=time.monotonic() - document_started,
                )
                if not isinstance(exc, _RecoverableDocumentError):
                    raise
                failed += 1
                errors.append(
                    {"object_id": obj.id, "sha256": obj.sha256, "error": str(exc)}
                )
                done += 1
        return {
            "representations_created": created,
            "objects_seen": len(work),
            "processed": processed,
            "reused": reused,
            "excluded": excluded,
            "failed": failed,
            "pending": total - done,
            "errors": errors,
            "status": "partial" if failed else "complete",
        }

    def chunk(self, *, grant_ids=None, progress=None):
        chunk_count = 0
        occurrence_count = 0
        with self.sessions() as s:
            q = select(DocumentRepresentation, DocumentObject).join(
                DocumentObject, DocumentObject.id == DocumentRepresentation.object_id
            )
            if grant_ids:
                q = q.join(
                    DocumentReference, DocumentReference.object_id == DocumentObject.id
                ).where(DocumentReference.grant_id.in_(grant_ids))
            representations = list(s.execute(q).unique())
            latest = {
                g: s.scalar(
                    select(GrantCapture.id)
                    .where(GrantCapture.grant_id == g)
                    .order_by(GrantCapture.version.desc())
                    .limit(1)
                )
                for g in {ref.grant_id for ref in s.scalars(select(DocumentReference))}
            }
            active_refs = list(
                s.scalars(
                    select(DocumentReference).where(
                        DocumentReference.object_id.is_not(None),
                        DocumentReference.grant_id.in_(grant_ids)
                        if grant_ids
                        else True,
                    )
                )
            )
            excluded_object_ids = set(
                s.scalars(
                    select(DocumentObject.id).where(
                        DocumentObject.processing_status == "excluded"
                    )
                )
            )
            active_object_ids = {
                ref.object_id
                for ref in active_refs
                if ref.capture_id == latest.get(ref.grant_id)
                and ref.object_id not in excluded_object_ids
            }
            active_config = processing_fingerprint(self.config.processing)
            representations = [
                (rep, obj)
                for rep, obj in representations
                if obj.id in active_object_ids
                and rep.config_hash == active_config
                and rep.processor == self.config.processing.processor
                and rep.version == str(self.config.processing.version)
            ]
            has_structured = {
                rep.object_id
                for rep, obj in representations
                if rep.kind in {"docling_json", "normalized_json"}
            }
        config = StructuralConfig(
            target_tokens=self.config.chunking.target_tokens,
            max_tokens=self.config.chunking.max_tokens,
            overlap_tokens=self.config.chunking.overlap_tokens,
        )
        chunker = StructuralChunker(config)
        total = len(representations)
        done = 0
        emit_progress(progress, "chunk", "candidates", total=total)
        for rep, obj in representations:
            if rep.kind == "markdown" and rep.object_id in has_structured:
                done += 1
                emit_progress(
                    progress,
                    "chunk",
                    "document_reused",
                    object_id=obj.id,
                    total=total,
                    processed=done,
                )
                continue
            indexed_id = _id("indexed", rep.id)
            document_started = time.monotonic()
            emit_progress(
                progress,
                "chunk",
                "document_started",
                object_id=obj.id,
                kind=rep.kind,
                total=total,
                processed=done,
            )
            with self.sessions.begin() as s:
                indexed = s.get(IndexedDocument, indexed_id)
                if indexed is None:
                    s.add(IndexedDocument(id=indexed_id, representation_id=rep.id))
            path = self.storage.root / rep.path
            try:
                data = (
                    json.loads(path.read_text(encoding="utf-8"))
                    if rep.kind == "docling_json"
                    else {"text": path.read_text(encoding="utf-8")}
                )
            except Exception as exc:
                emit_progress(
                    progress,
                    "chunk",
                    "document_failed",
                    object_id=obj.id,
                    error=str(exc),
                    total=total,
                    processed=done,
                    duration_seconds=time.monotonic() - document_started,
                )
                continue
            blocks = self._blocks(data, rep.kind)
            chunk_rows, limits = chunker.chunk(
                indexed_id, rep.kind, rep.content_sha256, blocks
            )
            before_chunks, before_occurrences = chunk_count, occurrence_count
            with self.sessions.begin() as s:
                for item in chunk_rows:
                    row = s.get(Chunk, item.chunk_id)
                    locator = dict(item.locator)
                    locator["context_text"] = item.context_text
                    if row is None:
                        row = Chunk(
                            id=item.chunk_id,
                            indexed_document_id=indexed_id,
                            content_hash=sha256(item.text.encode()).hexdigest(),
                            text=item.text,
                            position=item.position,
                            locator=locator,
                            page_start=item.page_start,
                            page_end=item.page_end,
                            section_hierarchy=item.section_hierarchy,
                            chunking_version=item.chunking_version,
                        )
                        s.add(row)
                        chunk_count += 1
                    current_refs = list(
                        s.execute(
                            select(DocumentReference, GrantCapture)
                            .join(
                                GrantCapture,
                                GrantCapture.id == DocumentReference.capture_id,
                            )
                            .where(
                                DocumentReference.object_id == obj.id,
                                DocumentReference.grant_id.in_(grant_ids)
                                if grant_ids
                                else True,
                            )
                        )
                    )
                    for ref, cap in current_refs:
                        latest = s.scalar(
                            select(GrantCapture.id)
                            .where(GrantCapture.grant_id == cap.grant_id)
                            .order_by(GrantCapture.version.desc())
                            .limit(1)
                        )
                        if latest != cap.id:
                            continue
                        occ_id = _id("occurrence", item.chunk_id, cap.id, ref.id)
                        if s.get(ChunkOccurrence, occ_id) is None:
                            s.add(
                                ChunkOccurrence(
                                    id=occ_id,
                                    chunk_id=item.chunk_id,
                                    capture_id=cap.id,
                                    reference_id=ref.id,
                                    relation=ref.role,
                                    provenance={
                                        "grant_id": ref.grant_id,
                                        "object_sha256": obj.sha256,
                                        "limitations": limits,
                                    },
                                )
                            )
                            occurrence_count += 1
            done += 1
            emit_progress(
                progress,
                "chunk",
                "document_complete",
                object_id=obj.id,
                total=total,
                processed=done,
                chunks=chunk_count - before_chunks,
                occurrences=occurrence_count - before_occurrences,
                duration_seconds=time.monotonic() - document_started,
            )
        return {
            "chunks_created": chunk_count,
            "occurrences_created": occurrence_count,
            "representations_seen": len(representations),
        }

    @staticmethod
    def _blocks(data, kind):
        if kind == "docling_json":
            from ..documents.chunking import StructuredDocumentReader

            reader = StructuredDocumentReader(".")
            return reader._docling_blocks(data)
        text_value = data.get("text") if isinstance(data, dict) else str(data)
        output = []
        for i, para in enumerate(re.split(r"\n\s*\n", text_value or "")):
            para = para.strip()
            if para:
                output.append(
                    DocumentBlock(
                        block_type="paragraph",
                        text=para,
                        position=i,
                        source_path=f"text/{i}",
                        group_key="text",
                    )
                )
        return output
