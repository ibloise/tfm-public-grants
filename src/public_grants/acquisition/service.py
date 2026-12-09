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
                        resume_incomplete = bool(
                            previous_capture
                            and previous_capture.document_coverage
                            in {"pending", "partial"}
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
                        if normalized["official_id"] != str(official_id):
                            raise ValueError(
                                "El codigoBDNS recibido no coincide con el identificador solicitado"
                            )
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
                        if cap.document_coverage == "partial" or (
                            cap.regulatory_coverage == "partial"
                        ):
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
        from ..documents.text import strip_html

        payload = _mapping(raw)
        output = []
        for document in payload.get("documentos") or []:
            if not isinstance(document, dict):
                continue
            output.append(
                {
                    "key": document.get("id"),
                    "url": None,
                    "label": document.get("nombreFic") or document.get("descripcion"),
                    "role": "official_document",
                    "metadata": {
                        **document,
                        "document_kind": "bdns_attachment",
                        "declared_size_bytes": document.get("long"),
                        "publication_date": document.get("datPublicacion"),
                        "modification_date": document.get("datMod"),
                    },
                }
            )

        for index, announcement in enumerate(payload.get("anuncios") or []):
            if not isinstance(announcement, dict):
                continue
            for field, language in (("texto", "es"), ("textoLeng", "lengua_cooficial")):
                original_text = announcement.get(field)
                if not isinstance(original_text, str) or not original_text.strip():
                    continue
                text = strip_html(original_text)
                if not text:
                    continue
                number = announcement.get("numAnuncio")
                output.append(
                    {
                        "key": f"announcement:{number}:{index}:{field}",
                        "url": announcement.get("url"),
                        "bytes": text.encode("utf-8"),
                        "label": f"Extracto {number} ({language})",
                        "role": "official_announcement",
                        "metadata": {
                            **announcement,
                            "source_field": field,
                            "language": language,
                            "original_text": original_text,
                            "announcement_index": index,
                        },
                    }
                )

        bases_title = payload.get("descripcionBasesReguladoras")
        bases_url = payload.get("urlBasesReguladoras")
        if bases_title or bases_url:
            output.append(
                {
                    "key": f"regulatory-bases:{bases_url or bases_title}",
                    "url": bases_url if isinstance(bases_url, str) else None,
                    "label": bases_title or "Bases reguladoras",
                    "role": "regulatory_reference",
                    "metadata": {
                        "description": bases_title,
                        "url": bases_url,
                        "download_policy": "existing_document_host_allowlist",
                    },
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
                        and x.metadata_json.get("reference_key") == str(ref.get("key"))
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
            discrepancy = None
            try:
                if (
                    source == "sedia"
                    and ref.get("url")
                    and urlsplit(ref["url"]).hostname not in DOCUMENT_HOSTS
                ):
                    excluded_policy = True
                elif content is None and (
                    (ref.get("url") and source == "sedia")
                    or (source == "bdns" and type(ref.get("key")) is int)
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
                    if content is not None and source == "bdns":
                        content = bytes(content)
                        metadata = _mapping(ref.get("metadata"))
                        expected_size = metadata.get("long")
                        if expected_size is not None and len(content) != expected_size:
                            discrepancy = (
                                f"size_mismatch: declared={expected_size}; "
                                f"actual={len(content)}"
                            )
                        if not content:
                            discrepancy = "empty_document"
                        if (
                            _mapping(ref.get("metadata")).get("document_kind")
                            == "bdns_attachment"
                        ):
                            from tempfile import NamedTemporaryFile

                            from ..documents.formats import identify_format

                            filename = metadata.get("nombreFic") or ""
                            with NamedTemporaryFile(
                                suffix=Path(filename).suffix, delete=True
                            ) as temporary:
                                temporary.write(content)
                                temporary.flush()
                                detected = identify_format(
                                    temporary.name, original_name=filename
                                )
                            ref["metadata"]["detected_format"] = detected.format
                            ref["metadata"]["format_detection_source"] = detected.source
                            declared_suffix = Path(filename).suffix.casefold()
                            expected_formats = {
                                ".pdf": "pdf",
                                ".docx": "docx",
                                ".txt": "text",
                            }
                            expected_format = expected_formats.get(declared_suffix)
                            if expected_format and detected.format != expected_format:
                                format_discrepancy = (
                                    "format_mismatch: "
                                    f"declared={expected_format}; detected={detected.format}"
                                )
                                discrepancy = "; ".join(
                                    value
                                    for value in (discrepancy, format_discrepancy)
                                    if value
                                )
                            if detected.format not in {"pdf", "docx", "text"}:
                                format_discrepancy = (
                                    f"unsupported_or_invalid_format:{detected.format}"
                                )
                                discrepancy = "; ".join(
                                    value
                                    for value in (discrepancy, format_discrepancy)
                                    if value
                                )
                elif source == "bdns" and ref.get("role") == "regulatory_reference":
                    host = urlsplit(ref.get("url") or "").hostname
                    if host in DOCUMENT_HOSTS:
                        from ..acquisition.documents import (
                            download_document as download_official_url,
                        )

                        content, downloaded_content_type = download_official_url(
                            self.clients[source], ref["url"], include_metadata=True
                        )
                        downloaded = content is not None
                        if content:
                            from tempfile import NamedTemporaryFile

                            from ..documents.formats import identify_format

                            with NamedTemporaryFile(delete=True) as temporary:
                                temporary.write(content)
                                temporary.flush()
                                detected = identify_format(
                                    temporary.name,
                                    content_type=downloaded_content_type,
                                    original_name=Path(ref["url"]).name,
                                )
                            ref["metadata"]["detected_format"] = detected.format
                            ref["metadata"]["format_detection_source"] = detected.source
                            if detected.format not in {"pdf", "docx", "text"}:
                                discrepancy = (
                                    "unsupported_or_invalid_regulatory_format:"
                                    f"{detected.format}"
                                )
                    else:
                        excluded_policy = True
                elif (
                    source == "bdns"
                    and ref.get("role") == "official_document"
                    and type(ref.get("key")) is not int
                ):
                    error = "invalid_document_id: documentos[].id debe ser entero"
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            object_id = None
            if content is not None and discrepancy is None:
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
                if discrepancy:
                    error = discrepancy
                emit_progress(
                    progress,
                    "acquire",
                    "reference_excluded_by_policy"
                    if excluded_policy
                    else "document_inconsistent"
                    if discrepancy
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
                    else "inconsistent"
                    if discrepancy
                    else "downloaded"
                    if object_id
                    else ("failed" if error else "pending_external")
                )
                metadata = {
                    **_mapping(ref.get("metadata")),
                    "acquisition_status": acquisition_status,
                    "reference_classification": ref_class,
                    "exclusion_reason": (
                        "external_bdns_base_url_not_downloaded_by_security_policy"
                        if excluded_policy and ref.get("role") == "regulatory_reference"
                        else "host_not_allowed"
                        if excluded_policy
                        else None
                    ),
                    "downloaded_content_type": downloaded_content_type,
                    "error": error,
                    "discrepancy": discrepancy,
                    "reference_key": str(ref.get("key")),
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
            if source == "bdns":
                attachments = [
                    r
                    for r in document_refs
                    if r.metadata_json.get("document_kind") == "bdns_attachment"
                ]
                regulations = [
                    r for r in document_refs if r.role == "regulatory_reference"
                ]
                cap.document_coverage = (
                    "complete"
                    if attachments and all(r.object_id for r in attachments)
                    else "partial"
                    if attachments
                    else "unknown"
                )
                cap.regulatory_coverage = (
                    "unknown"
                    if not regulations
                    else "partial"
                    if any(not r.object_id for r in regulations)
                    else "documented"
                )
            else:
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
