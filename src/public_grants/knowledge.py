"""Interfaz única de conocimiento para CLI, agentes e interfaz de usuario."""

from __future__ import annotations

from collections.abc import Collection
from typing import Unpack

from sqlalchemy import func, select

from .documents.readiness import preparation_status
from .persistence.models import (
    Chunk,
    ChunkOccurrence,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    Grant,
    GrantCapture,
    IndexedDocument,
)
from .retrieval.query import CatalogFilters, GrantSearchFilters


class KnowledgeService:
    """Expone catálogo y recuperación sin leer el manifiesto de adquisición."""

    def __init__(self, *, retrieval, storage):
        self.retrieval = retrieval
        self.storage = storage
        self.sessions = retrieval.sessions
        self.allowed_grant_ids = retrieval.allowed_grant_ids
        self.conversation_scoped_investigation_reuse = False

    def require_grant(self, grant_id):
        if self.allowed_grant_ids is not None and grant_id not in self.allowed_grant_ids:
            raise KeyError(f"La convocatoria {grant_id} queda fuera del ámbito experimental.")

    @property
    def config(self):
        return self.retrieval.config

    def list_grants(self, *, source=None, limit=None, offset=0):
        with self.sessions() as session:
            query = select(Grant).order_by(Grant.source_id, Grant.official_id)
            if source:
                query = query.where(Grant.source_id == source)
            if self.allowed_grant_ids is not None:
                query = query.where(Grant.id.in_(self.allowed_grant_ids or {"__none__"}))
            if offset:
                query = query.offset(offset)
            if limit is not None:
                query = query.limit(limit)
            return [self._grant_dict(item) for item in session.scalars(query)]

    def get_grant(self, source, identifier):
        with self.sessions() as session:
            grant = session.scalar(
                select(Grant).where(
                    Grant.source_id == source, Grant.official_id == str(identifier)
                )
            )
            if grant is None or (self.allowed_grant_ids is not None and grant.id not in self.allowed_grant_ids):
                raise KeyError(f"No existe la convocatoria {source}/{identifier}.")
            result = self._grant_dict(grant)
            current = self.retrieval.current_characterization(session, grant)
            result["characterization"] = (
                {
                    "id": current.id,
                    "model_id": current.model_id,
                    "prompt_version": current.prompt_version,
                    "result": current.result,
                }
                if current
                else None
            )
            return result

    def get_grant_by_id(self, grant_id):
        with self.sessions() as session:
            grant = session.get(Grant, grant_id)
            if grant is None or (self.allowed_grant_ids is not None and grant.id not in self.allowed_grant_ids):
                raise KeyError(grant_id)
            result = self._grant_dict(grant)
            current = self.retrieval.current_characterization(session, grant)
            result["characterization"] = (
                {
                    "id": current.id,
                    "model_id": current.model_id,
                    "prompt_version": current.prompt_version,
                    "result": current.result,
                }
                if current
                else None
            )
            return result

    @staticmethod
    def _current_capture(session, grant_id):
        return KnowledgeService._capture(session, grant_id)

    @staticmethod
    def _grant_dict(grant):
        return {
            key: getattr(grant, key)
            for key in (
                "id",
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
                "source_metadata",
            )
        }

    def references(self, grant_id, *, current=True):
        self.require_grant(grant_id)
        with self.sessions() as session:
            capture = self._capture(session, grant_id) if current else None
            query = select(DocumentReference).where(
                DocumentReference.grant_id == grant_id
            )
            if capture:
                query = query.where(DocumentReference.capture_id == capture.id)
            rows = list(
                session.scalars(
                    query.order_by(DocumentReference.capture_id, DocumentReference.id)
                )
            )
            output = []
            for r in rows:
                obj = session.get(DocumentObject, r.object_id) if r.object_id else None
                output.append(
                    {
                        "id": r.id,
                        "capture_id": r.capture_id,
                        "object_id": r.object_id,
                        "sha256": obj.sha256 if obj else None,
                        "url": r.url,
                        "label": r.label,
                        "role": r.role,
                        "metadata": r.metadata_json,
                    }
                )
            return output

    def list_documents(self, grant_id, *, limit=20, offset=0):
        """Inventario paginado de referencias documentales de la captura vigente."""
        self.require_grant(grant_id)
        _validate_page(limit, offset, maximum=100)
        with self.sessions() as session:
            capture = self._capture(session, grant_id)
            if capture is None:
                return {"documents": [], "total": 0, "offset": offset, "next_offset": None}
            base = select(DocumentReference).where(
                DocumentReference.grant_id == grant_id,
                DocumentReference.capture_id == capture.id,
            )
            total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
            refs = list(
                session.scalars(
                    base.order_by(DocumentReference.id).offset(offset).limit(limit)
                )
            )
            documents = self._document_inventory(session, refs, capture.id)
        next_offset = offset + len(documents) if offset + len(documents) < total else None
        return {"documents": documents, "total": total, "offset": offset, "next_offset": next_offset}

    def document(self, grant_id, document_id):
        """Obtiene una referencia estable solo si pertenece a la convocatoria y captura vigentes."""
        self.require_grant(grant_id)
        with self.sessions() as session:
            capture = self._capture(session, grant_id)
            if capture is None:
                raise KeyError(f"No hay captura documental vigente para {grant_id}.")
            ref = session.scalar(
                select(DocumentReference).where(
                    DocumentReference.id == document_id,
                    DocumentReference.grant_id == grant_id,
                    DocumentReference.capture_id == capture.id,
                )
            )
            if ref is None:
                raise KeyError("El documento no pertenece a la convocatoria o captura investigadas.")
            return self._document_inventory(session, [ref], capture.id)[0]

    def document_chunks(
        self, grant_id, document_id, *, page_start=None, page_end=None, offset=0, limit=5
    ):
        """Lee chunks por posición de una referencia documental vigente."""
        self.require_grant(grant_id)
        _validate_page(limit, offset, maximum=50)
        if page_start is not None and (not isinstance(page_start, int) or page_start < 1):
            raise ValueError("page_start debe ser un entero positivo.")
        if page_end is not None and (not isinstance(page_end, int) or page_end < 1):
            raise ValueError("page_end debe ser un entero positivo.")
        if page_start is not None and page_end is not None and page_end < page_start:
            raise ValueError("page_end no puede ser anterior a page_start.")
        document = self.document(grant_id, document_id)
        representation_ids = document["representation_ids"]
        if not representation_ids:
            return {"chunks": [], "total": 0, "offset": offset, "next_offset": None,
                    "document": document, "page_filter_unavailable": page_start is not None or page_end is not None}
        preferred = representation_ids[0]
        page_filter_unavailable = (
            (page_start is not None or page_end is not None)
            and document["page_start"] is None
            and document["page_end"] is None
        )

        with self.sessions() as session:
            capture_id = document["capture_id"]
            query = (
                select(Chunk)
                .join(IndexedDocument, IndexedDocument.id == Chunk.indexed_document_id)
                .join(ChunkOccurrence, ChunkOccurrence.chunk_id == Chunk.id)
                .where(
                    IndexedDocument.representation_id == preferred,
                    ChunkOccurrence.capture_id == capture_id,
                    ChunkOccurrence.reference_id == document_id,
                    Chunk.chunking_version == self.retrieval._active_chunking_version(),
                )
                .distinct()
            )
            if page_start is not None and not page_filter_unavailable:
                query = query.where(Chunk.page_end.is_not(None), Chunk.page_end >= page_start)
            if page_end is not None and not page_filter_unavailable:
                query = query.where(Chunk.page_start.is_not(None), Chunk.page_start <= page_end)
            total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
            rows = list(session.scalars(query.order_by(Chunk.position, Chunk.id).offset(offset).limit(limit)))
            chunks = []
            seen = set()
            for chunk in rows:
                key = (chunk.position, chunk.content_hash, chunk.page_start, chunk.page_end)
                if key in seen:
                    continue
                seen.add(key)
                full = self.get_chunk(chunk.id, grant_id=grant_id)
                provenance = next(
                    (item for item in full["provenance"]
                     if item["reference_id"] == document_id and item["capture_id"] == capture_id
                     and item["representation_id"] == preferred),
                    None,
                )
                if provenance is None:
                    continue
                chunks.append({
                    "chunk_id": chunk.id,
                    "position": chunk.position,
                    "text": chunk.text,
                    "locator": chunk.locator,
                    "section_hierarchy": chunk.section_hierarchy,
                    "page_start": chunk.page_start,
                    "page_end": chunk.page_end,
                    "representation_id": preferred,
                    "representation_sha256": provenance["representation_sha256"],
                    "reference_id": document_id,
                    "capture_id": capture_id,
                    "occurrences": [provenance],
                })
        next_offset = offset + len(rows) if offset + len(rows) < total else None
        return {"chunks": chunks, "total": total, "offset": offset, "next_offset": next_offset,
                "document": document, "page_filter_unavailable": page_filter_unavailable}

    def _document_inventory(self, session, refs, capture_id):
        if not refs:
            return []
        ids = [ref.id for ref in refs]
        objects = {
            obj.id: obj for obj in session.scalars(
                select(DocumentObject).where(DocumentObject.id.in_({ref.object_id for ref in refs if ref.object_id}))
            )
        }
        active = self.retrieval
        representation_rows = session.execute(
            select(DocumentReference.id, DocumentRepresentation.id, DocumentRepresentation.kind)
            .join(DocumentRepresentation, DocumentRepresentation.object_id == DocumentReference.object_id)
            .where(
                DocumentReference.id.in_(ids),
                DocumentReference.capture_id == capture_id,
                DocumentRepresentation.processor == active.config.processing.processor,
                DocumentRepresentation.version == str(active.config.processing.version),
                DocumentRepresentation.config_hash == active._active_processing_hash(),
            )
        ).all()
        grouped = {}
        for ref_id, rep_id, kind in representation_rows:
            grouped.setdefault(ref_id, {})[rep_id] = {"kind": kind, "chunks": []}
        rows = session.execute(
            select(
                DocumentReference.id,
                DocumentRepresentation.id,
                DocumentRepresentation.kind,
                Chunk.id,
                Chunk.position,
                Chunk.page_start,
                Chunk.page_end,
            )
            .select_from(DocumentReference)
            .join(DocumentRepresentation, DocumentRepresentation.object_id == DocumentReference.object_id)
            .join(IndexedDocument, IndexedDocument.representation_id == DocumentRepresentation.id)
            .join(Chunk, Chunk.indexed_document_id == IndexedDocument.id)
            .join(ChunkOccurrence, ChunkOccurrence.chunk_id == Chunk.id)
            .where(
                DocumentReference.id.in_(ids),
                DocumentReference.capture_id == capture_id,
                ChunkOccurrence.capture_id == capture_id,
                ChunkOccurrence.reference_id == DocumentReference.id,
                DocumentRepresentation.processor == active.config.processing.processor,
                DocumentRepresentation.version == str(active.config.processing.version),
                DocumentRepresentation.config_hash == active._active_processing_hash(),
                Chunk.chunking_version == active._active_chunking_version(),
            )
            .order_by(DocumentReference.id, DocumentRepresentation.kind, DocumentRepresentation.id, Chunk.position)
        ).all()
        for ref_id, rep_id, kind, chunk_id, position, page_start, page_end in rows:
            entry = grouped.setdefault(ref_id, {}).setdefault(rep_id, {"kind": kind, "chunks": []})
            entry["chunks"].append((chunk_id, position, page_start, page_end))
        result = []
        for ref in refs:
            obj = objects.get(ref.object_id)
            alternatives = grouped.get(ref.id, {})
            ordered_reps = sorted(
                alternatives,
                key=lambda rep_id: (
                    0 if alternatives[rep_id]["chunks"] else 1,
                    0 if alternatives[rep_id]["kind"] == "docling_json" else 1,
                    -len(alternatives[rep_id]["chunks"]),
                    rep_id,
                ),
            )
            selected = alternatives[ordered_reps[0]]["chunks"] if ordered_reps else []
            pages = [page for _, _, start, end in selected for page in (start, end) if page is not None]
            result.append({
                "document_id": ref.id,
                "title": ref.label or (obj.original_path.rsplit("/", 1)[-1] if obj else None) or ref.url,
                "label": ref.label,
                "type": (ref.metadata_json or {}).get("type") or (obj.mime_type if obj else None),
                "role": ref.role,
                "publication_metadata": ref.metadata_json or {},
                "capture_id": ref.capture_id,
                "object_id": ref.object_id,
                "representation_ids": ordered_reps,
                "representations_available": bool(ordered_reps),
                "chunk_count": len(selected),
                "page_start": min(pages) if pages else None,
                "page_end": max(pages) if pages else None,
                "processing_status": obj.processing_status if obj else "unavailable",
            })
        return result

    def preparation(self, grant_id):
        self.require_grant(grant_id)
        with self.sessions() as session:
            return preparation_status(
                session,
                grant_id,
                application=self.retrieval.config,
                storage=self.storage,
            )

    def search_grants(
        self, query: str, **filters: Unpack[GrantSearchFilters]
    ) -> list[dict]:
        return self.retrieval.search_grants(query, **filters)

    def catalog_grants(self, **filters: Unpack[CatalogFilters]) -> list[Grant]:
        return self.retrieval.catalog_grants(**filters)

    def search_chunks(
        self,
        query: str,
        *,
        grant_id: str | None = None,
        capture_id: str | None = None,
        representation_ids: Collection[str] | None = None,
        limit: int | None = 10,
    ) -> list[dict]:
        if grant_id is not None:
            self.require_grant(grant_id)
        return self.retrieval.search_documents(
            query,
            grant_id=grant_id,
            capture_id=capture_id,
            representation_ids=representation_ids,
            limit=limit,
        )

    @staticmethod
    def _capture(session, grant_id):
        return session.scalar(
            select(GrantCapture)
            .where(GrantCapture.grant_id == grant_id)
            .order_by(GrantCapture.version.desc(), GrantCapture.captured_at.desc())
            .limit(1)
        )

    def get_chunk(self, chunk_id, *, grant_id=None):
        if grant_id is not None:
            self.require_grant(grant_id)
        with self.sessions() as session:
            chunk = session.get(Chunk, chunk_id)
            if chunk is None:
                raise KeyError(f"No existe el fragmento {chunk_id}.")
            query = (
                select(
                    ChunkOccurrence,
                    GrantCapture,
                    DocumentReference,
                    DocumentObject,
                    IndexedDocument,
                    DocumentRepresentation,
                )
                .join(GrantCapture, GrantCapture.id == ChunkOccurrence.capture_id)
                .join(
                    DocumentReference,
                    DocumentReference.id == ChunkOccurrence.reference_id,
                )
                .join(DocumentObject, DocumentObject.id == DocumentReference.object_id)
                .join(IndexedDocument, IndexedDocument.id == chunk.indexed_document_id)
                .join(
                    DocumentRepresentation,
                    DocumentRepresentation.id == IndexedDocument.representation_id,
                )
                .where(ChunkOccurrence.chunk_id == chunk_id)
            )
            if grant_id:
                query = query.where(GrantCapture.grant_id == grant_id)
            if self.allowed_grant_ids is not None:
                query = query.where(GrantCapture.grant_id.in_(self.allowed_grant_ids or {"__none__"}))
            provenance = []
            current_capture_ids = {}
            for occ, cap, ref, obj, idx, rep in session.execute(query):
                if self.allowed_grant_ids is not None and cap.grant_id not in self.allowed_grant_ids:
                    continue
                if cap.grant_id not in current_capture_ids:
                    current_capture_ids[cap.grant_id] = self._capture(
                        session, cap.grant_id
                    ).id
                if current_capture_ids[cap.grant_id] != cap.id:
                    continue
                provenance.append(
                    {
                        "grant_id": cap.grant_id,
                        "capture_id": cap.id,
                        "reference_id": ref.id,
                        "object_id": obj.id,
                        "original_path": obj.original_path,
                        "representation_id": rep.id,
                        "representation_path": rep.path,
                        "representation_sha256": rep.content_sha256,
                        "relation": occ.relation,
                        "provenance": occ.provenance,
                    }
                )
            if grant_id and not provenance:
                raise KeyError(
                    f"El fragmento {chunk_id} no pertenece a la convocatoria solicitada o no está vigente."
                )
            if self.allowed_grant_ids is not None and not provenance:
                raise KeyError(f"El fragmento {chunk_id} no tiene procedencia dentro del ámbito experimental.")
            return {
                "chunk_id": chunk.id,
                "text": chunk.text,
                "locator": chunk.locator,
                "page_start": chunk.page_start,
                "page_end": chunk.page_end,
                "section_hierarchy": chunk.section_hierarchy,
                "position": chunk.position,
                "provenance": provenance,
            }

    def expand_chunk(self, chunk_id, *, grant_id=None, radius=2):
        if grant_id is not None:
            self.require_grant(grant_id)
        if not isinstance(radius, int) or radius < 0 or radius > 10:
            raise ValueError("radius debe estar entre 0 y 10.")
        from .observability import log_rss
        from .retrieval.applicability import POLICY_VERSION, classify_call_applicability

        center = self.get_chunk(chunk_id, grant_id=grant_id)
        indexed_id = None
        position = center["position"]
        with self.sessions() as session:
            target_identifier = (
                session.scalar(select(Grant.official_id).where(Grant.id == grant_id))
                if grant_id
                else None
            )
            indexed_id = session.scalar(
                select(Chunk.indexed_document_id).where(Chunk.id == chunk_id)
            )
            query = (
                select(Chunk.id, Chunk.section_hierarchy, Chunk.locator)
                .where(
                    Chunk.indexed_document_id == indexed_id,
                    Chunk.position.between(
                        max(0, position - radius), position + radius
                    ),
                )
                .order_by(Chunk.position)
            )
            rows = list(session.execute(query))
        scopes = {}
        if target_identifier:
            scopes = {
                identifier: classify_call_applicability(
                    target_identifier, hierarchy, locator
                )
                for identifier, hierarchy, locator in rows
            }
            center_scope = scopes.get(chunk_id)
            other_ids = [
                identifier
                for identifier, scope in scopes.items()
                if scope["classification"] == "other_call"
            ]
            if center_scope and center_scope["classification"] == "other_call":
                log_rss(
                    "document_expansion_applicability_filtered",
                    policy_version=POLICY_VERSION,
                    candidate_count=len(rows),
                    included_count=0,
                    excluded_other_call_count=len(other_ids),
                    unknown_count=0,
                    center_scope_rejected=True,
                )
                return []
            excluded_set = set(other_ids)
            rows = [row for row in rows if row[0] not in excluded_set]
            included_by_classification = {}
            for identifier, _, _ in rows:
                classification = scopes[identifier]["classification"]
                included_by_classification[classification] = (
                    included_by_classification.get(classification, 0) + 1
                )
            log_rss(
                "document_expansion_applicability_filtered",
                policy_version=POLICY_VERSION,
                candidate_count=len(scopes),
                included_count=len(rows),
                excluded_other_call_count=len(other_ids),
                unknown_count=included_by_classification.get("unknown", 0),
                included_by_classification=included_by_classification,
            )
        output = []
        for identifier, _, _ in rows:
            try:
                item = self.get_chunk(identifier, grant_id=grant_id)
            except KeyError:
                if self.allowed_grant_ids is None or grant_id is not None:
                    raise
                continue
            if identifier in scopes:
                item["applicability"] = scopes[identifier]
            output.append(item)
        return output

    def grant_documents(self, grant_id):
        """Capturas, representaciones e índices vigentes con preparación derivada."""
        self.require_grant(grant_id)
        with self.sessions() as session:
            captures = list(
                session.scalars(
                    select(GrantCapture)
                    .where(GrantCapture.grant_id == grant_id)
                    .order_by(GrantCapture.version.desc())
                )
            )
            output = []
            for capture in captures:
                refs = list(
                    session.scalars(
                        select(DocumentReference).where(
                            DocumentReference.grant_id == grant_id,
                            DocumentReference.capture_id == capture.id,
                        )
                    )
                )
                documents = []
                for ref in refs:
                    obj = (
                        session.get(DocumentObject, ref.object_id)
                        if ref.object_id
                        else None
                    )
                    reps = []
                    if obj:
                        for rep in session.scalars(
                            select(DocumentRepresentation).where(
                                DocumentRepresentation.object_id == obj.id
                            )
                        ):
                            indexed = session.scalar(
                                select(IndexedDocument).where(
                                    IndexedDocument.representation_id == rep.id
                                )
                            )
                            chunks = (
                                list(
                                    session.scalars(
                                        select(Chunk)
                                        .where(Chunk.indexed_document_id == indexed.id)
                                        .order_by(Chunk.position)
                                    )
                                )
                                if indexed
                                else []
                            )
                            reps.append(
                                {
                                    "id": rep.id,
                                    "kind": rep.kind,
                                    "processor": rep.processor,
                                    "version": rep.version,
                                    "config_hash": rep.config_hash,
                                    "path": rep.path,
                                    "sha256": rep.content_sha256,
                                    "indexed_document_id": indexed.id
                                    if indexed
                                    else None,
                                    "chunks": [
                                        {
                                            "id": c.id,
                                            "position": c.position,
                                            "text": c.text,
                                            "locator": c.locator,
                                            "page_start": c.page_start,
                                            "page_end": c.page_end,
                                            "section_hierarchy": c.section_hierarchy,
                                        }
                                        for c in chunks
                                    ],
                                }
                            )
                    documents.append(
                        {
                            "reference_id": ref.id,
                            "label": ref.label,
                            "role": ref.role,
                            "url": ref.url,
                            "metadata": ref.metadata_json,
                            "object_id": obj.id if obj else None,
                            "sha256": obj.sha256 if obj else None,
                            "original_path": obj.original_path if obj else None,
                            "representations": reps,
                        }
                    )
                output.append(
                    {
                        "id": capture.id,
                        "version": capture.version,
                        "captured_at": capture.captured_at,
                        "technical_status": capture.technical_status,
                        "document_coverage": capture.document_coverage,
                        "regulatory_coverage": capture.regulatory_coverage,
                        "documents": documents,
                    }
                )
            return output

    def search_grant_chunks(self, source, identifier, query, *, limit=10):
        grant = self.get_grant(source, identifier)
        return self.search_chunks(query, grant_id=grant["id"], limit=limit)


def _validate_page(limit, offset, *, maximum):
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= maximum:
        raise ValueError(f"limit debe estar entre 1 y {maximum}.")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("offset debe ser un entero no negativo.")
