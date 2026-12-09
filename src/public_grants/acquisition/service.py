"""Adquisición de capturas y conservación de documentos originales."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from ..catalog.normalization import _mapping, _records, normalize_bdns, normalize_sedia
from ..corpus.progress import emit_progress
from ..persistence.identity import _hash
from ..persistence.models import (
    AcquisitionError,
    AcquisitionRun,
    DocumentObject,
    DocumentReference,
    Grant,
    GrantCapture,
    Source,
)

SOURCES = {"bdns": "BDNS / SNPSAP", "sedia": "EU Funding & Tenders (SEDIA)"}


class CorpusAcquisition:
    """Adquisición de capturas y conservación de documentos originales."""

    def __init__(self, manifest, sessions, clients, storage):
        self.manifest = manifest
        self.sessions = sessions
        self.clients = clients
        self.storage = storage

    def _selection(self, source=None, identifier=None, identifiers=None):
        result = {}
        for name, setting in self.manifest.sources.items():
            if not setting.enabled or (source and name != source):
                continue
            ids = [str(x) for x in setting.selection["identifiers"]]
            if identifier is not None:
                ids = [x for x in ids if x == str(identifier)]
            if identifiers is not None:
                allowed = {str(x) for x in identifiers}
                ids = [x for x in ids if x in allowed]
            result[name] = ids
        return result

    def acquire(
        self,
        *,
        source=None,
        identifier=None,
        identifiers=None,
        dry_run=False,
        progress=None,
    ):
        selection = self._selection(source, identifier, identifiers)
        if dry_run:
            return {
                "selection": selection,
                "dry_run": True,
                "count": sum(map(len, selection.values())),
            }
        result = {"selection": selection, "acquired": 0, "errors": []}
        partial_count = 0
        total = sum(map(len, selection.values()))
        processed = 0
        started = datetime.now(timezone.utc)
        any_incomplete = False
        emit_progress(progress, "acquire", "started", total=total, selection=selection)
        for name, ids in selection.items():
            if not ids:
                continue
            client = self.clients.get(name)
            with self.sessions.begin() as s:
                s.merge(
                    Source(id=name, name=SOURCES[name], enabled=True, metadata_json={})
                )
                s.flush()
                pending_runs = list(
                    s.scalars(
                        select(AcquisitionRun)
                        .where(
                            AcquisitionRun.source_id == name,
                            AcquisitionRun.status.in_(["running", "partial"]),
                        )
                        .order_by(AcquisitionRun.started_at.desc())
                    )
                )
                prior_run = next(
                    (
                        x
                        for x in pending_runs
                        if x.selection_json.get("identifiers") == ids
                    ),
                    None,
                )
                if prior_run:
                    run_id = prior_run.id
                    prior_run.status = "running"
                    prior_run.finished_at = None
                else:
                    run_id = str(uuid.uuid4())
                    s.add(
                        AcquisitionRun(
                            id=run_id,
                            source_id=name,
                            status="running",
                            selection_json={"identifiers": ids},
                        )
                    )
            source_incomplete = False
            for position, official_id in enumerate(ids, 1):
                item_started = datetime.now(timezone.utc)
                emit_progress(
                    progress,
                    "acquire",
                    "item_started",
                    source=name,
                    identifier=official_id,
                    position=position,
                    total=len(ids),
                    processed=processed,
                )
                grant_id = None
                try:
                    if client is None:
                        raise RuntimeError(f"No hay cliente configurado para {name}.")
                    with self.sessions() as s:
                        grant_before = s.scalar(
                            select(Grant).where(
                                Grant.source_id == name,
                                Grant.official_id == str(official_id),
                            )
                        )
                        previous_capture = (
                            s.scalar(
                                select(GrantCapture)
                                .where(GrantCapture.grant_id == grant_before.id)
                                .order_by(GrantCapture.version.desc())
                                .limit(1)
                            )
                            if grant_before
                            else None
                        )
                        prior_refs = (
                            list(
                                s.scalars(
                                    select(DocumentReference).where(
                                        DocumentReference.capture_id
                                        == previous_capture.id
                                    )
                                )
                            )
                            if previous_capture
                            else []
                        )
                        resume_incomplete = bool(
                            previous_capture
                            and any(ref.object_id is None for ref in prior_refs)
                        )
                        previous_payload = (
                            previous_capture.raw_payload if resume_incomplete else None
                        )
                    if resume_incomplete:
                        raw = previous_payload
                    else:
                        emit_progress(
                            progress,
                            "acquire",
                            "api_started",
                            source=name,
                            identifier=official_id,
                        )
                        if name == "bdns":
                            raw = client.get_call(official_id)
                        else:
                            raw = client.search_topic_by_identifier_all_pages(
                                official_id
                            )
                    if name == "bdns":
                        normalized = normalize_bdns(raw)
                        variants = []
                        refs = self._bdns_references(raw)
                    else:
                        variants = _records(raw)
                        normalized = normalize_sedia(official_id, variants)
                        refs = self._sedia_references(client, variants)
                    emit_progress(
                        progress,
                        "acquire",
                        "metadata_retrieved",
                        source=name,
                        identifier=official_id,
                        variants=len(variants) if name == "sedia" else 1,
                        reference_count=len(refs),
                    )
                    if not normalized["official_id"]:
                        normalized["official_id"] = str(official_id)
                    with self.sessions.begin() as s:
                        grant = s.scalar(
                            select(Grant).where(
                                Grant.source_id == name,
                                Grant.official_id == normalized["official_id"],
                            )
                        )
                        if grant is None:
                            grant = Grant(
                                id=str(uuid.uuid4()),
                                source_id=name,
                                official_id=normalized["official_id"],
                            )
                            s.add(grant)
                        grant_id = grant.id
                        for key, value in normalized.items():
                            if key not in ("official_id", "source_metadata"):
                                setattr(grant, key, value)
                        grant.source_metadata = normalized["source_metadata"]
                        grant.updated_at = datetime.now(timezone.utc)
                        prior = s.scalar(
                            select(GrantCapture)
                            .where(GrantCapture.grant_id == grant.id)
                            .order_by(GrantCapture.version.desc())
                            .limit(1)
                        )
                        if prior and _hash(prior.raw_payload) == _hash(raw):
                            capture_id = prior.id
                        else:
                            version = (prior.version + 1) if prior else 1
                            capture = GrantCapture(
                                id=str(uuid.uuid4()),
                                grant_id=grant.id,
                                run_id=run_id,
                                version=version,
                                technical_status="acquired",
                                document_coverage="pending",
                                regulatory_coverage="unknown",
                                raw_payload=raw,
                            )
                            s.add(capture)
                            capture_id = capture.id
                    self._persist_reference_payload(
                        name,
                        official_id,
                        raw,
                        refs,
                        grant_id,
                        capture_id,
                        progress=progress,
                    )
                    with self.sessions.begin() as s:
                        cap = s.get(GrantCapture, capture_id)
                        if cap.document_coverage == "partial":
                            source_incomplete = True
                            partial_count += 1
                            s.add(
                                AcquisitionError(
                                    id=str(uuid.uuid4()),
                                    run_id=run_id,
                                    grant_id=grant_id,
                                    code="document_coverage_partial",
                                    detail="La captura conserva referencias documentales pendientes o fallidas.",
                                )
                            )
                    result["acquired"] += 1
                    processed += 1
                    emit_progress(
                        progress,
                        "acquire",
                        "item_complete",
                        source=name,
                        identifier=official_id,
                        position=position,
                        total=len(ids),
                        processed=processed,
                        coverage=cap.document_coverage,
                        duration_seconds=(
                            datetime.now(timezone.utc) - item_started
                        ).total_seconds(),
                    )
                except KeyboardInterrupt:
                    with self.sessions.begin() as s:
                        run = s.get(AcquisitionRun, run_id)
                        run.status = "interrupted"
                        run.finished_at = datetime.now(timezone.utc)
                    emit_progress(
                        progress,
                        "acquire",
                        "interrupted",
                        source=name,
                        identifier=official_id,
                        total=total,
                        processed=processed,
                        pending=total - processed,
                        acquired=result["acquired"],
                        failed=len(result["errors"]),
                        elapsed_seconds=(
                            datetime.now(timezone.utc) - started
                        ).total_seconds(),
                    )
                    raise
                except Exception as exc:
                    result["errors"].append(
                        {"source": name, "identifier": official_id, "error": str(exc)}
                    )
                    processed += 1
                    with self.sessions.begin() as s:
                        persisted_grant_id = s.scalar(
                            select(Grant.id).where(
                                Grant.source_id == name,
                                Grant.official_id == str(official_id),
                            )
                        )
                        s.add(
                            AcquisitionError(
                                id=str(uuid.uuid4()),
                                run_id=run_id,
                                grant_id=persisted_grant_id,
                                code=type(exc).__name__,
                                detail=(
                                    f"source={name}; official_id={official_id}; {exc}"
                                ),
                            )
                        )
                    emit_progress(
                        progress,
                        "acquire",
                        "item_failed",
                        source=name,
                        identifier=official_id,
                        position=position,
                        total=len(ids),
                        processed=processed,
                        error=str(exc),
                        duration_seconds=(
                            datetime.now(timezone.utc) - item_started
                        ).total_seconds(),
                    )
                emit_progress(
                    progress,
                    "acquire",
                    "progress",
                    source=name,
                    total=total,
                    processed=processed,
                    pending=total - processed,
                    acquired=result["acquired"],
                    partial=partial_count,
                    failed=len(result["errors"]),
                    elapsed_seconds=(
                        datetime.now(timezone.utc) - started
                    ).total_seconds(),
                )
            with self.sessions.begin() as s:
                run = s.get(AcquisitionRun, run_id)
                run.status = (
                    "partial"
                    if source_incomplete
                    or any(e["source"] == name for e in result["errors"])
                    else "complete"
                )
                run.finished_at = datetime.now(timezone.utc)
            any_incomplete = any_incomplete or source_incomplete
        result["status"] = (
            "partial" if result["errors"] or any_incomplete else "complete"
        )
        result["partial"] = partial_count
        result["failed"] = len(result["errors"])
        result["pending"] = total - processed
        result["duration_seconds"] = (
            datetime.now(timezone.utc) - started
        ).total_seconds()
        emit_progress(
            progress,
            "acquire",
            "complete",
            **{
                k: v
                for k, v in result.items()
                if k not in {"selection", "status", "errors"}
            },
            final_status=result["status"],
            total=total,
            processed=processed,
            elapsed_seconds=result["duration_seconds"],
        )
        return result

    @staticmethod
    def _bdns_references(raw):
        rows = []

        def walk(v):
            if isinstance(v, dict):
                if any(
                    k in v
                    for k in ("idDocumento", "documentoId", "idDocumentoConvocatoria")
                ):
                    rows.append(v)
                for child in v.values():
                    walk(child)
            elif isinstance(v, list):
                for child in v:
                    walk(child)

        walk(raw)
        output = []
        for row in rows:
            docid = row.get(
                "idDocumento",
                row.get("documentoId", row.get("idDocumentoConvocatoria")),
            )
            output.append(
                {
                    "key": str(docid),
                    "url": row.get("url"),
                    "label": row.get("nombre") or row.get("descripcion"),
                    "role": row.get("tipoDocumento") or "official_document",
                    "metadata": row,
                }
            )
        return output

    @staticmethod
    def _sedia_references(client, variants):
        output = []
        method = getattr(client, "get_document_references", None)
        for index, variant in enumerate(variants):
            found = method(variant) if method else []
            if isinstance(found, dict):
                found = found.get("documents", found.get("references", []))
            for item in found or []:
                if isinstance(item, str):
                    item = {"url": item}
                output.append(
                    {
                        "key": str(
                            item.get("url") or item.get("reference") or _hash(item)
                        ),
                        "url": item.get("url")
                        or item.get("downloadUrl")
                        or item.get("reference"),
                        "label": item.get("title") or item.get("name"),
                        "role": item.get("type") or "official_document",
                        "metadata": {
                            "variant_index": index,
                            "variant_identifier": variant.get("identifier"),
                            "callIdentifier": variant.get("callIdentifier"),
                            "language": variant.get("language"),
                            **item,
                        },
                    }
                )
        return output

    def _persist_reference_payload(
        self, source, official_id, raw, refs, grant_id, capture_id, progress=None
    ):
        from urllib.parse import urlsplit

        from ..acquisition.documents import DOCUMENT_HOSTS

        candidates = list(refs)
        if source == "bdns":
            description = _mapping(raw).get("descripcion")
            if isinstance(description, str) and description.strip():
                candidates.append(
                    {
                        "key": "api-description",
                        "bytes": description.encode(),
                        "label": "Descripción oficial (respuesta API)",
                        "role": "api_description",
                        "metadata": {"field": "descripcion", "format": "html-or-text"},
                    }
                )
        for index, ref in enumerate(candidates, 1):
            with self.sessions() as s:
                prior_refs = list(
                    s.scalars(
                        select(DocumentReference).where(
                            DocumentReference.capture_id == capture_id
                        )
                    )
                )
                prior = next(
                    (
                        x
                        for x in prior_refs
                        if x.role == ref.get("role")
                        and x.metadata_json.get("reference_key") == ref.get("key")
                    ),
                    None,
                )
                if prior is not None and prior.object_id is not None:
                    emit_progress(
                        progress,
                        "acquire",
                        "document_reused",
                        source=source,
                        identifier=official_id,
                        document=ref.get("label") or ref.get("key"),
                        position=index,
                        total=len(candidates),
                    )
                    continue
            content = ref.get("bytes")
            error = None
            downloaded = False
            excluded_policy = False
            downloaded_content_type = None
            try:
                if (
                    source == "sedia"
                    and ref.get("url")
                    and urlsplit(ref["url"]).hostname not in DOCUMENT_HOSTS
                ):
                    excluded_policy = True
                elif content is None and (
                    (ref.get("url") and source == "sedia")
                    or (source == "bdns" and ref.get("key"))
                ):
                    emit_progress(
                        progress,
                        "acquire",
                        "document_download_started",
                        source=source,
                        identifier=official_id,
                        document=ref.get("label") or ref.get("key"),
                        position=index,
                        total=len(candidates),
                    )
                    if source == "sedia":
                        metadata_downloader = getattr(
                            self.clients[source],
                            "download_document_with_metadata",
                            None,
                        )
                        if metadata_downloader:
                            content, downloaded_content_type = metadata_downloader(
                                ref["url"]
                            )
                        else:
                            content = self.clients[source].download_document(ref["url"])
                    else:
                        content = self.clients[source].download_document(ref["key"])
                    downloaded = content is not None
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            object_id = None
            if content is not None:
                if isinstance(content, str):
                    content = content.encode()
                path, digest = self.storage.put(
                    content, suffix=Path(ref.get("url") or "").suffix[:12]
                )
                from ..documents.formats import identify_format

                detection = identify_format(
                    path,
                    content_type=downloaded_content_type
                    or ref.get("metadata", {}).get("format"),
                    original_name=Path(ref.get("url") or ref.get("label") or "").name,
                )
                with self.sessions.begin() as s:
                    obj = s.scalar(
                        select(DocumentObject).where(DocumentObject.sha256 == digest)
                    )
                    if obj is None:
                        obj = DocumentObject(
                            id=str(uuid.uuid4()),
                            sha256=digest,
                            size_bytes=len(content),
                            mime_type=detection.mime_type,
                            original_path=path.relative_to(
                                self.storage.root
                            ).as_posix(),
                            detected_format=detection.format,
                            format_detection_source=detection.source,
                        )
                        s.add(obj)
                    else:
                        obj.mime_type = detection.mime_type
                        obj.detected_format = detection.format
                        obj.format_detection_source = detection.source
                    object_id = obj.id
            else:
                emit_progress(
                    progress,
                    "acquire",
                    "reference_excluded_by_policy"
                    if excluded_policy
                    else "document_failed"
                    if error
                    else "document_pending",
                    source=source,
                    identifier=official_id,
                    document=ref.get("label") or ref.get("key"),
                    position=index,
                    total=len(candidates),
                    error=error,
                    reason="host_not_allowed" if excluded_policy else None,
                )
            with self.sessions.begin() as s:
                ref_class = (
                    "excluded_by_policy"
                    if excluded_policy
                    else "official_description"
                    if object_id and ref.get("role") == "api_description"
                    else "web_page"
                    if object_id and detection.format == "html"
                    else "downloadable"
                    if object_id
                    else "external"
                )
                acquisition_status = (
                    "excluded_by_policy"
                    if excluded_policy
                    else "downloaded"
                    if object_id
                    else ("failed" if error else "pending_external")
                )
                metadata = {
                    **_mapping(ref.get("metadata")),
                    "acquisition_status": acquisition_status,
                    "reference_classification": ref_class,
                    "exclusion_reason": "host_not_allowed" if excluded_policy else None,
                    "downloaded_content_type": downloaded_content_type,
                    "error": error,
                    "reference_key": ref.get("key"),
                }
                if prior is None:
                    s.add(
                        DocumentReference(
                            id=str(uuid.uuid4()),
                            grant_id=grant_id,
                            capture_id=capture_id,
                            object_id=object_id,
                            url=ref.get("url"),
                            label=ref.get("label"),
                            role=ref.get("role"),
                            metadata_json=metadata,
                        )
                    )
                else:
                    existing = s.get(DocumentReference, prior.id)
                    existing.object_id = object_id
                    existing.metadata_json = metadata
            if object_id:
                emit_progress(
                    progress,
                    "acquire",
                    "document_downloaded" if downloaded else "document_persisted",
                    source=source,
                    identifier=official_id,
                    document=ref.get("label") or ref.get("key"),
                    position=index,
                    total=len(candidates),
                    size_bytes=len(content),
                )
        with self.sessions.begin() as s:
            cap = s.get(GrantCapture, capture_id)
            document_refs = list(
                s.scalars(
                    select(DocumentReference).where(
                        DocumentReference.capture_id == capture_id
                    )
                )
            )
            cap.document_coverage = (
                "complete"
                if document_refs and all(r.object_id for r in document_refs)
                else ("partial" if document_refs else "unknown")
            )
            cap.regulatory_coverage = (
                "unknown"
                if not document_refs
                else (
                    "partial"
                    if any(not r.object_id for r in document_refs)
                    else "documented"
                )
            )
