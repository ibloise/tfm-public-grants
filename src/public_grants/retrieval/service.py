"""Lectura del catálogo y recuperación híbrida sobre los índices vigentes."""

from __future__ import annotations

import math
import re
import uuid
from datetime import date

import numpy as np
from sqlalchemy import and_, column, func, literal_column, select, table, text
from sqlalchemy.orm import defer
from sqlalchemy.orm.attributes import set_committed_value

from ..catalog.normalization import _date
from ..catalog.temporal import officially_cancelled, temporal_status
from ..classification.compatibility import resolve_characterization
from ..documents.chunking import ChunkingConfig as StructuralConfig
from ..persistence.identity import _hash, _id, processing_fingerprint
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
    GrantSearchRepresentation,
    IndexedDocument,
    ModelInference,
    SearchResult,
    SearchRun,
)


def filter_grants_temporally(
    grants,
    *,
    temporal=None,
    temporal_states=None,
    opening_from=None,
    opening_to=None,
    closing_from=None,
    closing_to=None,
    overlaps_from=None,
    overlaps_to=None,
    include_historical=False,
    reference_date=None,
    direct_identifier=False,
):
    """Filtro temporal único compartido por búsqueda y catálogo de aplicación."""
    parsed_reference = _date(reference_date)
    today = parsed_reference.date() if parsed_reference else date.today()
    if temporal == "any":
        include_historical = True
    states = set(
        temporal_states
        or ([temporal] if temporal in {"open", "upcoming", "closed", "unknown"} else ())
    )
    allowed = (
        {"open", "upcoming", "closed", "unknown"}
        if (include_historical or direct_identifier)
        else {"open", "upcoming", "unknown"}
    )
    if states:
        allowed = states
    if not allowed.issubset({"open", "upcoming", "closed", "unknown"}):
        raise ValueError("temporal_states contiene estados no admitidos.")
    output = []
    for grant in grants:
        state = temporal_status(grant, today)
        if state not in allowed:
            continue
        if officially_cancelled(grant) and not (
            include_historical or direct_identifier or "closed" in allowed
        ):
            continue
        opening = grant.opening_at.date() if grant.opening_at else None
        closing = grant.closing_at.date() if grant.closing_at else None
        valid = True
        for bound, actual, lower in (
            (opening_from, opening, True),
            (opening_to, opening, False),
            (closing_from, closing, True),
            (closing_to, closing, False),
        ):
            parsed = _date(bound)
            expected = parsed.date() if parsed else None
            if expected and (
                actual is None or (actual < expected if lower else actual > expected)
            ):
                valid = False
                break
        if not valid:
            continue
        start = _date(overlaps_from)
        end = _date(overlaps_to)
        start = start.date() if start else None
        end = end.date() if end else None
        if start and closing and closing < start:
            continue
        if end and opening and opening > end:
            continue
        output.append(grant)
    return output


def _current_captures():
    versions = (
        select(GrantCapture.grant_id, func.max(GrantCapture.version).label("version"))
        .group_by(GrantCapture.grant_id)
        .subquery()
    )
    return (
        select(GrantCapture.id.label("capture_id"), GrantCapture.grant_id)
        .join(
            versions,
            and_(
                GrantCapture.grant_id == versions.c.grant_id,
                GrantCapture.version == versions.c.version,
            ),
        )
        .subquery()
    )


class CorpusRetrieval:
    """Consultas del corpus y reglas compartidas de identidad de índices."""

    def __init__(self, config, sessions, embedding_provider=None):
        self.config = config
        self.sessions = sessions
        self.embedding_provider = embedding_provider
        self.allowed_grant_ids = None
        self.selected_characterization_ids = None

    def _active_processing_hash(self) -> str:
        return processing_fingerprint(self.config.processing)

    def _active_chunking_version(self):
        return StructuralConfig(
            target_tokens=self.config.chunking.target_tokens,
            max_tokens=self.config.chunking.max_tokens,
            overlap_tokens=self.config.chunking.overlap_tokens,
        ).fingerprint

    def _profile(self):
        if self.embedding_provider is None:
            raise RuntimeError("No hay proveedor de embeddings configurado.")
        info = self.embedding_provider.describe()
        expected = self.config.embedding
        if info.dimensions != expected.dimensions:
            raise ValueError(
                f"Dimensiones efectivas {info.dimensions}; configuración {expected.dimensions}."
            )
        if expected.model != "synthetic" and info.model != expected.model:
            raise ValueError(
                f"Modelo efectivo {info.model} incompatible con perfil {expected.model}."
            )
        expected_revision = expected.revision
        effective_revision = info.effective_revision or info.requested_revision
        if (
            expected_revision
            and expected.model != "synthetic"
            and effective_revision != expected_revision
        ):
            raise ValueError(
                "La revisión de embeddings cargada no coincide con la revisión configurada."
            )
        if expected.model != "synthetic":
            effective_device = getattr(
                getattr(self.embedding_provider, "model", None), "device", None
            )
            if str(effective_device).split(":")[0] != "cuda":
                raise RuntimeError(
                    f"El modelo de embeddings no confirma ejecución CUDA efectiva: {effective_device!r}."
                )
        config = {
            "model": info.model,
            "revision": info.effective_revision or info.requested_revision,
            "dimensions": info.dimensions,
            "normalization": expected.normalization,
            "dtype": expected.dtype,
            "document_prefix": expected.document_prefix,
            "length_policy": expected.length_policy,
            "max_sequence_length": expected.max_sequence_length,
        }
        profile_id = _hash(config)
        with self.sessions.begin() as s:
            if s.get(EmbeddingProfile, profile_id) is None:
                s.add(
                    EmbeddingProfile(
                        id=profile_id,
                        provider=type(self.embedding_provider).__name__,
                        model=info.model,
                        revision=config["revision"],
                        dimensions=info.dimensions,
                        config=config,
                    )
                )
        return profile_id, config

    @staticmethod
    def _vector_blob(vector, dimensions, normalized=True):
        arr = np.asarray(vector, dtype=np.float32)
        if arr.shape != (dimensions,):
            raise ValueError(
                f"Embedding inválido: forma {arr.shape}, se esperaba ({dimensions},)."
            )
        if not np.isfinite(arr).all():
            raise ValueError("Embedding con valores no finitos.")
        norm = float(np.linalg.norm(arr))
        if normalized:
            if not math.isfinite(norm) or norm <= 1e-12:
                raise ValueError("Embedding nulo o no finito; no se puede normalizar.")
            arr = arr / norm
        return arr.tobytes()

    @staticmethod
    def _valid_blob(blob, dimensions, normalized=True):
        if len(blob) != dimensions * 4:
            return False
        arr = np.frombuffer(blob, dtype=np.float32)
        if not np.isfinite(arr).all():
            return False
        return not normalized or abs(float(np.linalg.norm(arr)) - 1) <= 1e-4

    def _classification_context(self, grant):
        return self._classification_context_details(grant)[0]

    def _classification_context_details(self, grant):
        from ..classification.context import build_classification_context

        limits = self.config.inference.per_role.get("classification", {})
        return build_classification_context(
            grant,
            mode=self.config.classification_context.mode,
            retrieval=self,
            context_window=limits.get(
                "context_tokens", self.config.inference.context_tokens
            ),
            max_tokens=limits.get(
                "max_output_tokens", self.config.inference.max_output_tokens
            ),
            documents_per_query=self.config.classification_context.documents_per_query,
        )

    def current_characterization(self, session, grant, *, context_fingerprint=None, configuration_fingerprint=None):
        """Una sola regla para indexación y búsqueda; nunca elige por fecha solamente."""
        selected = self.selected_characterization_ids
        if selected is not None:
            expected = selected.get(grant.id)
            if expected is None:
                return None
            row = session.get(GrantClassification, expected["id"])
            if (row is None or row.grant_id != grant.id or row.status != "complete"
                    or row.context_fingerprint != expected["context_fingerprint"]
                    or row.model_id != expected["model_id"]
                    or row.prompt_version != expected["prompt_version"]
                    or row.classifier_version != expected["classifier_version"]):
                raise ValueError(f"La caracterización seleccionada para {grant.official_id} no coincide con su manifiesto congelado.")
            inference = session.get(ModelInference, row.inference_id) if row.inference_id else None
            if not inference or inference.status != "complete" or inference.effective_model != row.model_id:
                raise ValueError(f"La inferencia de caracterización seleccionada para {grant.official_id} no está íntegra.")
            return row
        return resolve_characterization(
            session, grant, self.config, context_fingerprint=context_fingerprint,
            configuration_fingerprint=configuration_fingerprint,
        )

    def search_grants(
        self,
        query,
        *,
        source=None,
        identifier=None,
        temporal=None,
        temporal_states=None,
        opening_from=None,
        opening_to=None,
        closing_from=None,
        closing_to=None,
        overlaps_from=None,
        overlaps_to=None,
        include_historical=False,
        reference_date=None,
        limit=None,
    ):
        profile_id, _ = self._profile()
        limit = limit or self.config.retrieval.final_top_k
        with self.sessions() as s:
            q = select(Grant).options(defer(Grant.source_metadata))
            if self.allowed_grant_ids is not None:
                q = q.where(Grant.id.in_(self.allowed_grant_ids or {"__none__"}))
            if source:
                q = q.where(Grant.source_id == source)
            if identifier is not None:
                q = q.where(Grant.official_id == str(identifier))
            grants = list(s.scalars(q))
            grants = filter_grants_temporally(
                grants,
                temporal=temporal,
                temporal_states=temporal_states,
                opening_from=opening_from,
                opening_to=opening_to,
                closing_from=closing_from,
                closing_to=closing_to,
                overlaps_from=overlaps_from,
                overlaps_to=overlaps_to,
                include_historical=include_historical,
                reference_date=reference_date,
                direct_identifier=identifier is not None,
            )
            current_reps = {}
            current_classifications = {}
            current_ids = set()
            indexed_current_ids = set()
            grants_by_id = {grant.id: grant for grant in grants}
            for offset in range(0, len(grants), 8):
                batch_ids = [grant.id for grant in grants[offset : offset + 8]]
                metadata_rows = s.execute(
                    select(Grant.id, Grant.source_metadata).where(
                        Grant.id.in_(batch_ids)
                    )
                ).yield_per(8)
                for grant_id, source_metadata in metadata_rows:
                    grant = grants_by_id[grant_id]
                    set_committed_value(grant, "source_metadata", source_metadata)
                    # Representaciones de búsqueda usan metadatos oficiales. La
                    # recuperación documental solo se ejecuta en clasificación explícita.
                    from ..classification.context import bounded_classification_context

                    limits = self.config.inference.per_role.get("classification", {})
                    context = bounded_classification_context(
                        grant,
                        context_window=limits.get("context_tokens", self.config.inference.context_tokens),
                        max_tokens=limits.get("max_output_tokens", self.config.inference.max_output_tokens),
                    )
                    cls = self.current_characterization(s, grant)
                    current_classifications[grant.id] = cls.result if cls else None
                    from ..classification.context import grant_representation

                    _, fingerprint = grant_representation(grant, cls, context=context)
                    rep_id = _id("grant-representation", grant.id, fingerprint)
                    current_reps[grant.id] = rep_id
                    current_ids.add(rep_id)
                    # Se procesa un lote acotado y se libera cada respuesta API.
                    set_committed_value(grant, "source_metadata", None)
            ids = {g.id for g in grants}
            lex = []
            vec = []
            match_query = " OR ".join(
                '"' + t.replace('"', "") + '"' for t in re.findall(r"\w+", query) if t
            )
            if ids and current_ids and match_query:
                # Aplicar filtros y representaciones actuales en SQL antes del ranking.
                grant_marks = ",".join(f":g{i}" for i, _ in enumerate(ids))
                rep_marks = ",".join(f":r{i}" for i, _ in enumerate(current_ids))
                params = {
                    "q": match_query,
                    **{f"g{i}": x for i, x in enumerate(ids)},
                    **{f"r{i}": x for i, x in enumerate(current_ids)},
                }
                rows = s.execute(
                    text(
                        f"SELECT gli.grant_id, gli.representation_id, bm25(grant_fts) score FROM grant_fts JOIN grant_lexical_index gli ON gli.rowid=grant_fts.rowid WHERE grant_fts MATCH :q AND gli.grant_id IN ({grant_marks}) AND gli.representation_id IN ({rep_marks})"
                    ),
                    params,
                ).all()
                best = {}
                for gid, rep_id, score in rows:
                    if current_reps.get(gid) == rep_id and (
                        gid not in best or score < best[gid]
                    ):
                        best[gid] = float(score)
                lex = list(best.items())
            if ids:
                qvec = np.asarray(
                    self.embedding_provider.embed_queries(
                        [self.config.embedding.query_prefix + query]
                    )[0],
                    dtype=np.float32,
                )
                if (
                    qvec.shape != (self.config.embedding.dimensions,)
                    or not np.isfinite(qvec).all()
                ):
                    raise ValueError("Embedding de consulta inválido.")
                norm = float(np.linalg.norm(qvec))
                if norm <= 1e-12:
                    raise ValueError("Embedding de consulta nulo.")
                qvec = qvec / norm
                for emb in s.scalars(
                    select(GrantEmbedding).where(
                        GrantEmbedding.profile_id == profile_id,
                        GrantEmbedding.grant_id.in_(ids),
                        GrantEmbedding.representation_id.in_(
                            current_ids or {"__none__"}
                        ),
                    )
                ):
                    if self._valid_blob(
                        emb.vector_blob, emb.dimensions, emb.normalized
                    ):
                        vec.append(
                            (
                                emb.grant_id,
                                float(
                                    np.dot(
                                        qvec,
                                        np.frombuffer(
                                            emb.vector_blob, dtype=np.float32
                                        ),
                                    )
                                ),
                            )
                        )
            indexed_current_ids = set(
                s.scalars(
                    select(GrantSearchRepresentation.id).where(
                        GrantSearchRepresentation.id.in_(current_ids or {"__none__"})
                    )
                )
            )
        results = self._fuse(grants, lex, vec, limit)
        if not results and not indexed_current_ids:
            # Sin representaciones todavía, el catálogo sigue siendo recuperable
            # mediante sus campos oficiales; el ranking híbrido sigue siendo el
            # camino cuando existe un índice vigente.
            terms = [term.casefold() for term in re.findall(r"\w+", query) if term]
            matches = [
                grant
                for grant in grants
                if any(
                    term
                    in " ".join(
                        str(value or "")
                        for value in (grant.title, grant.description, grant.program)
                    ).casefold()
                    for term in terms
                )
            ]
            results = [
                {
                    "grant": grant,
                    "score": 0.0,
                    "position": position,
                    "lexical_position": None,
                    "vector_position": None,
                    "lexical_score": None,
                    "vector_score": None,
                    "representation_id": None,
                    "temporal_state": temporal_status(grant),
                    "official_cancellation": officially_cancelled(grant),
                }
                for position, grant in enumerate(matches[:limit], 1)
            ]
        for item in results:
            item.setdefault("representation_id", current_reps[item["grant"].id])
            item["characterization"] = current_classifications.get(item["grant"].id)
        with self.sessions.begin() as s:
            run = SearchRun(
                id=str(uuid.uuid4()),
                kind="grant",
                query=query,
                filters={
                    "source": source,
                    "identifier": identifier,
                    "temporal": temporal,
                    "temporal_states": sorted(temporal_states or []),
                    "opening_from": opening_from,
                    "opening_to": opening_to,
                    "closing_from": closing_from,
                    "closing_to": closing_to,
                    "overlaps_from": overlaps_from,
                    "overlaps_to": overlaps_to,
                    "include_historical": include_historical or temporal == "any",
                    "reference_date": str(reference_date)
                    if reference_date is not None
                    else None,
                },
                profile_id=profile_id,
            )
            s.add(run)
            s.flush()
            for item in results:
                s.add(
                    SearchResult(
                        id=str(uuid.uuid4()),
                        run_id=run.id,
                        grant_id=item["grant"].id,
                        representation_id=item["representation_id"],
                        final_position=item["position"],
                        lexical_position=item["lexical_position"],
                        vector_position=item["vector_position"],
                        lexical_score=item.get("lexical_score"),
                        vector_score=item.get("vector_score"),
                        rrf_score=item["score"],
                    )
                )
        return results

    def catalog_grants(
        self,
        *,
        source=None,
        identifier=None,
        temporal_states=None,
        opening_from=None,
        opening_to=None,
        closing_from=None,
        closing_to=None,
        overlaps_from=None,
        overlaps_to=None,
        include_historical=False,
        reference_date=None,
    ):
        with self.sessions() as session:
            query = select(Grant)
            if self.allowed_grant_ids is not None:
                query = query.where(Grant.id.in_(self.allowed_grant_ids or {"__none__"}))
            if source:
                query = query.where(Grant.source_id == source)
            if identifier is not None:
                query = query.where(Grant.official_id == str(identifier))
            grants = list(
                session.scalars(query.order_by(Grant.source_id, Grant.official_id))
            )
        return filter_grants_temporally(
            grants,
            temporal_states=temporal_states,
            opening_from=opening_from,
            opening_to=opening_to,
            closing_from=closing_from,
            closing_to=closing_to,
            overlaps_from=overlaps_from,
            overlaps_to=overlaps_to,
            include_historical=include_historical,
            reference_date=reference_date,
            direct_identifier=identifier is not None,
        )

    def search_documents(
        self,
        query,
        *,
        grant_id=None,
        capture_id=None,
        representation_ids=None,
        limit=10,
    ):
        profile_id, _ = self._profile()
        limit = limit or self.config.retrieval.final_top_k
        from ..observability import log_rss
        from ..retrieval.applicability import (
            POLICY_VERSION,
            classify_call_applicability,
            filter_other_call_chunks,
            reserve_target_call_result,
        )
        from ..retrieval.query import lexical_terms

        log_rss(
            "document_retrieval_started",
            grant_id=grant_id or "",
            capture_id=capture_id or "",
            limit=limit,
        )
        words = lexical_terms(query)
        match_query = " OR ".join('"' + x.replace('"', "") + '"' for x in words)
        with self.sessions() as s:
            connection = s.connection()
            connection.exec_driver_sql("DROP TABLE IF EXISTS _grant_applicable_chunks")
            target_identifier = None
            if grant_id:
                target_identifier = s.scalar(
                    select(Grant.official_id).where(Grant.id == grant_id)
                )
            elif capture_id:
                target_identifier = s.scalar(
                    select(Grant.official_id)
                    .join(GrantCapture, GrantCapture.grant_id == Grant.id)
                    .where(GrantCapture.id == capture_id)
                )
            current_captures = _current_captures()
            conditions = [
                DocumentRepresentation.processor == self.config.processing.processor,
                DocumentRepresentation.version == str(self.config.processing.version),
                DocumentRepresentation.config_hash == self._active_processing_hash(),
                Chunk.chunking_version == self._active_chunking_version(),
            ]
            if grant_id:
                if self.allowed_grant_ids is not None and grant_id not in self.allowed_grant_ids:
                    raise KeyError(f"La convocatoria {grant_id} queda fuera del ámbito experimental.")
                conditions.append(current_captures.c.grant_id == grant_id)
            if capture_id:
                if self.allowed_grant_ids is not None:
                    capture_grant = s.scalar(select(GrantCapture.grant_id).where(GrantCapture.id == capture_id))
                    if capture_grant not in self.allowed_grant_ids:
                        raise KeyError(f"La captura {capture_id} queda fuera del ámbito experimental.")
                conditions.append(current_captures.c.capture_id == capture_id)
            if self.allowed_grant_ids is not None:
                conditions.append(current_captures.c.grant_id.in_(self.allowed_grant_ids or {"__none__"}))
            if representation_ids is not None:
                conditions.append(
                    DocumentRepresentation.id.in_(representation_ids or {"__none__"})
                )
            base = (
                select(Chunk.id.label("chunk_id"))
                .select_from(Chunk)
                .join(ChunkOccurrence, ChunkOccurrence.chunk_id == Chunk.id)
                .join(
                    current_captures,
                    current_captures.c.capture_id == ChunkOccurrence.capture_id,
                )
                .join(IndexedDocument, IndexedDocument.id == Chunk.indexed_document_id)
                .join(
                    DocumentRepresentation,
                    DocumentRepresentation.id == IndexedDocument.representation_id,
                )
                .where(*conditions)
                .distinct()
            )
            candidate_subquery = base.subquery("candidate_chunks")
            candidate_ids = list(s.scalars(select(candidate_subquery.c.chunk_id)))
            applicability_by_chunk = {}
            applicability_metrics = {
                "policy_version": POLICY_VERSION,
                "target_identifier": target_identifier,
                "candidate_count": len(candidate_ids),
                "included_count": len(candidate_ids),
                "excluded_other_call_count": 0,
                "unknown_count": 0,
                "included_by_classification": {},
                "target_call_available_count": 0,
                "target_call_prioritized_in_results": 0,
            }
            target_call_ids = []
            if target_identifier:
                if candidate_ids:
                    scoped_rows = s.execute(
                        select(Chunk.id, Chunk.section_hierarchy, Chunk.locator).join(
                            candidate_subquery,
                            candidate_subquery.c.chunk_id == Chunk.id,
                        )
                    )
                    for cid, hierarchy, locator in scoped_rows:
                        applicability_by_chunk[cid] = classify_call_applicability(
                            target_identifier, hierarchy, locator
                        )
                excluded_ids = [
                    cid
                    for cid, scope in applicability_by_chunk.items()
                    if scope["classification"] == "other_call"
                ]
                included_ids = filter_other_call_chunks(candidate_ids, applicability_by_chunk)
                counts = {}
                for cid in included_ids:
                    classification = applicability_by_chunk[cid]["classification"]
                    counts[classification] = counts.get(classification, 0) + 1
                    if classification == "target_call":
                        target_call_ids.append(cid)
                applicability_metrics.update(
                    included_count=len(included_ids),
                    excluded_other_call_count=len(excluded_ids),
                    unknown_count=counts.get("unknown", 0),
                    included_by_classification=counts,
                    target_call_available_count=len(target_call_ids),
                )
                if included_ids:
                    connection.exec_driver_sql(
                        "CREATE TEMP TABLE _grant_applicable_chunks (chunk_id TEXT PRIMARY KEY)"
                    )
                    connection.exec_driver_sql(
                        "INSERT INTO _grant_applicable_chunks (chunk_id) VALUES (?)",
                        [(cid,) for cid in included_ids],
                    )
                    scope_ids = table("_grant_applicable_chunks", column("chunk_id"))
                    base = base.join(scope_ids, scope_ids.c.chunk_id == Chunk.id)
                candidate_ids = included_ids
                log_rss("document_applicability_filtered", **applicability_metrics)
            log_rss("document_candidates_selected", candidate_chunks=len(candidate_ids))
            lexical = []
            target_lexical = []
            vector = []
            if candidate_ids and match_query:
                candidates = base.cte("candidate_chunks")
                fts = table("chunk_fts", column("rowid"), column("text"))
                lexical_query = (
                    select(
                        ChunkLexicalIndex.chunk_id,
                        func.bm25(literal_column("chunk_fts")).label("score"),
                    )
                    .select_from(
                        fts.join(
                            ChunkLexicalIndex.__table__,
                            literal_column("chunk_lexical_index.rowid") == fts.c.rowid,
                        ).join(
                            candidates,
                            candidates.c.chunk_id == ChunkLexicalIndex.chunk_id,
                        )
                    )
                    .where(fts.c.text.match(match_query))
                    .order_by(text("score"), ChunkLexicalIndex.chunk_id)
                    .limit(self.config.retrieval.lexical_top_k)
                )
                lexical = [
                    (cid, float(score), float(score))
                    for cid, score in s.execute(lexical_query)
                ]
                if target_call_ids:
                    target_lexical_query = (
                        select(
                            ChunkLexicalIndex.chunk_id,
                            func.bm25(literal_column("chunk_fts")).label("score"),
                        )
                        .select_from(
                            fts.join(
                                ChunkLexicalIndex.__table__,
                                literal_column("chunk_lexical_index.rowid") == fts.c.rowid,
                            )
                        )
                        .where(
                            fts.c.text.match(match_query),
                            ChunkLexicalIndex.chunk_id.in_(target_call_ids),
                        )
                        .order_by(text("score"), ChunkLexicalIndex.chunk_id)
                        .limit(self.config.retrieval.lexical_top_k)
                    )
                    target_lexical = [
                        (cid, float(score), float(score))
                        for cid, score in s.execute(target_lexical_query)
                    ]
            log_rss(
                "document_lexical_ranked",
                candidate_chunks=len(candidate_ids),
                lexical_top_k=len(lexical),
            )
            if candidate_ids:
                log_rss(
                    "document_vector_ranking_started",
                    candidate_chunks=len(candidate_ids),
                    dimensions=self.config.embedding.dimensions,
                )
                qvec = np.asarray(
                    self.embedding_provider.embed_queries(
                        [self.config.embedding.query_prefix + query]
                    )[0],
                    dtype=np.float32,
                )
                if (
                    qvec.shape != (self.config.embedding.dimensions,)
                    or not np.isfinite(qvec).all()
                ):
                    raise ValueError("Embedding de consulta inválido.")
                qnorm = float(np.linalg.norm(qvec))
                if qnorm <= 1e-12:
                    raise ValueError("Embedding de consulta nulo.")
                qvec = qvec / qnorm
                candidates = base.cte("candidate_chunks")
                vector_query = (
                    select(
                        ChunkEmbedding.chunk_id,
                        ChunkEmbedding.vector_blob,
                        ChunkEmbedding.dimensions,
                        ChunkEmbedding.normalized,
                    )
                    .join(candidates, candidates.c.chunk_id == ChunkEmbedding.chunk_id)
                    .where(ChunkEmbedding.profile_id == profile_id)
                )
                for cid, blob, dimensions, normalized in s.execute(
                    vector_query
                ).yield_per(512):
                    if self._valid_blob(blob, dimensions, normalized):
                        score = float(
                            np.dot(qvec, np.frombuffer(blob, dtype=np.float32))
                        )
                        vector.append((cid, score))
            log_rss(
                "document_vector_ranked",
                candidate_chunks=len(candidate_ids),
                vectors_scored=len(vector),
            )
            connection.exec_driver_sql("DROP TABLE IF EXISTS _grant_applicable_chunks")
        lex_order = sorted(lexical, key=lambda x: (x[1], x[0]))[
            : self.config.retrieval.lexical_top_k
        ]
        vec_order = sorted(vector, key=lambda x: (-x[1], x[0]))[
            : self.config.retrieval.vector_top_k
        ]
        target_lex_order = sorted(target_lexical, key=lambda x: (x[1], x[0]))[
            : self.config.retrieval.lexical_top_k
        ]
        target_call_set = set(target_call_ids)
        target_vec_order = sorted(
            (row for row in vector if row[0] in target_call_set),
            key=lambda x: (-x[1], x[0]),
        )[: self.config.retrieval.vector_top_k]
        lex_rank = {cid: i for i, (cid, _, _) in enumerate(lex_order, 1)}
        vec_rank = {cid: i for i, (cid, _) in enumerate(vec_order, 1)}
        lex_score = {cid: score for cid, _, score in lexical}
        vec_score = dict(vector)
        scores = {}
        for cid, rank in lex_rank.items():
            scores[cid] = scores.get(cid, 0) + self.config.retrieval.lexical_weight / (
                self.config.retrieval.rrf_k + rank
            )
        for cid, rank in vec_rank.items():
            scores[cid] = scores.get(cid, 0) + self.config.retrieval.vector_weight / (
                self.config.retrieval.rrf_k + rank
            )
        target_scope_scores = {}
        for rank, (cid, _, _) in enumerate(target_lex_order, 1):
            target_scope_scores[cid] = target_scope_scores.get(cid, 0) + self.config.retrieval.lexical_weight / (
                self.config.retrieval.rrf_k + rank
            )
        for rank, (cid, _) in enumerate(target_vec_order, 1):
            target_scope_scores[cid] = target_scope_scores.get(cid, 0) + self.config.retrieval.vector_weight / (
                self.config.retrieval.rrf_k + rank
            )
        target_scope_order = sorted(target_scope_scores, key=lambda cid: (-target_scope_scores[cid], cid))
        global_order = sorted(scores, key=lambda cid: (-scores[cid], cid))
        ordered, target_call_prioritized = reserve_target_call_result(
            global_order, target_scope_order, limit
        )
        if target_call_prioritized:
            target_call_id = target_scope_order[0]
            scores.setdefault(target_call_id, target_scope_scores[target_call_id])
        applicability_metrics["target_call_prioritized_in_results"] = int(target_call_prioritized)
        results = []
        selected = {}
        if ordered:
            with self.sessions() as s:
                current_captures = _current_captures()
                conditions = [
                    Chunk.id.in_(ordered),
                    DocumentRepresentation.processor
                    == self.config.processing.processor,
                    DocumentRepresentation.version
                    == str(self.config.processing.version),
                    DocumentRepresentation.config_hash
                    == self._active_processing_hash(),
                    Chunk.chunking_version == self._active_chunking_version(),
                ]
                if grant_id:
                    conditions.append(current_captures.c.grant_id == grant_id)
                if capture_id:
                    conditions.append(current_captures.c.capture_id == capture_id)
                if self.allowed_grant_ids is not None:
                    conditions.append(
                        current_captures.c.grant_id.in_(self.allowed_grant_ids or {"__none__"})
                    )
                if representation_ids is not None:
                    conditions.append(
                        DocumentRepresentation.id.in_(
                            representation_ids or {"__none__"}
                        )
                    )
                selected_rows = (
                    select(
                        Chunk.id,
                        Chunk.text,
                        Chunk.locator,
                        Chunk.section_hierarchy,
                        current_captures.c.grant_id,
                        current_captures.c.capture_id,
                        ChunkOccurrence.reference_id,
                        ChunkOccurrence.relation,
                        ChunkOccurrence.provenance,
                        DocumentRepresentation.id,
                        DocumentRepresentation.content_sha256,
                        DocumentReference.url,
                        DocumentReference.label,
                        DocumentObject.id,
                        DocumentObject.sha256,
                        DocumentObject.original_path,
                    )
                    .select_from(Chunk)
                    .join(ChunkOccurrence, ChunkOccurrence.chunk_id == Chunk.id)
                    .join(
                        current_captures,
                        current_captures.c.capture_id == ChunkOccurrence.capture_id,
                    )
                    .join(
                        IndexedDocument, IndexedDocument.id == Chunk.indexed_document_id
                    )
                    .join(
                        DocumentRepresentation,
                        DocumentRepresentation.id == IndexedDocument.representation_id,
                    )
                    .join(DocumentReference, DocumentReference.id == ChunkOccurrence.reference_id)
                    .outerjoin(DocumentObject, DocumentObject.id == DocumentReference.object_id)
                    .where(*conditions)
                    .order_by(Chunk.id, ChunkOccurrence.id)
                )
                for (
                    cid,
                    text_value,
                    locator,
                    section_hierarchy,
                    gid,
                    cap_id,
                    ref_id,
                    relation,
                    provenance,
                    rep_id,
                    representation_sha256,
                    document_url,
                    document_label,
                    object_id,
                    document_sha256,
                    original_path,
                ) in s.execute(selected_rows):
                    item = selected.setdefault(
                        cid,
                        {
                            "chunk_id": cid,
                            "grant_id": gid,
                            "capture_id": cap_id,
                            "reference_id": ref_id,
                            "representation_id": rep_id,
                            "representation_sha256": representation_sha256,
                            "document_url": document_url,
                            "document_label": document_label,
                            "object_id": object_id,
                            "document_sha256": document_sha256,
                            "original_path": original_path,
                            "text": text_value,
                            "locator": locator,
                            "section_hierarchy": section_hierarchy,
                            "occurrences": [],
                        },
                    )
                    item["occurrences"].append(
                        {
                            "grant_id": gid,
                            "capture_id": cap_id,
                            "reference_id": ref_id,
                            "relation": relation,
                            "provenance": provenance,
                        }
                    )
        for pos, cid in enumerate(ordered, 1):
            item = selected.get(cid)
            if item is None:
                continue
            if cid in applicability_by_chunk:
                item["applicability"] = applicability_by_chunk[cid]
            results.append(
                {
                    **item,
                    "score": scores[cid],
                    "position": pos,
                    "ranking_priority": "target_call_reserved" if target_call_prioritized and cid in target_call_set and cid not in global_order[:limit] else None,
                    "lexical_position": lex_rank.get(cid),
                    "vector_position": vec_rank.get(cid),
                    "lexical_score": lex_score.get(cid),
                    "vector_score": vec_score.get(cid),
                }
            )
        log_rss(
            "document_evidence_loaded",
            selected_chunks=len(results),
            selected_occurrences=sum(len(x["occurrences"]) for x in results),
        )
        with self.sessions.begin() as s:
            run = SearchRun(
                id=str(uuid.uuid4()),
                kind="document",
                query=query,
                filters={
                    "grant_id": grant_id,
                    "capture_id": capture_id,
                    "representation_ids": list(representation_ids)
                    if representation_ids is not None
                    else None,
                    "applicability": applicability_metrics,
                },
                profile_id=profile_id,
            )
            s.add(run)
            s.flush()
            for item in results:
                s.add(
                    SearchResult(
                        id=str(uuid.uuid4()),
                        run_id=run.id,
                        grant_id=item["grant_id"],
                        chunk_id=item["chunk_id"],
                        document_representation_id=item["representation_id"],
                        capture_id=item["capture_id"],
                        reference_id=item["reference_id"],
                        final_position=item["position"],
                        lexical_position=item["lexical_position"],
                        vector_position=item["vector_position"],
                        lexical_score=item["lexical_score"],
                        vector_score=item["vector_score"],
                        rrf_score=item["score"],
                    )
                )
        return results

    def _fuse(self, grants, lex, vec, limit):
        maps = []
        lexical = sorted(lex, key=lambda x: x[1])[: self.config.retrieval.lexical_top_k]
        vector = sorted(vec, key=lambda x: x[1], reverse=True)[
            : self.config.retrieval.vector_top_k
        ]
        for rows in (lexical, vector):
            maps.append({row[0]: rank for rank, row in enumerate(rows, 1)})
        scores = {}
        k = self.config.retrieval.rrf_k
        for weight, m in zip(
            (self.config.retrieval.lexical_weight, self.config.retrieval.vector_weight),
            maps,
        ):
            for gid, rank in m.items():
                scores[gid] = scores.get(gid, 0) + weight / (k + rank)
        positions = []
        lex_scores = {gid: score for gid, score in lexical}
        vec_scores = {gid: score for gid, score in vector}
        for rank, (gid, score) in enumerate(
            sorted(scores.items(), key=lambda x: (-x[1], x[0])), 1
        ):
            positions.append((gid, score, rank, maps[0].get(gid), maps[1].get(gid)))
        by_id = {g.id: g for g in grants}
        return [
            {
                "grant": by_id[gid],
                "score": score,
                "position": rank,
                "lexical_position": lr,
                "vector_position": vr,
                "lexical_score": lex_scores.get(gid),
                "vector_score": vec_scores.get(gid),
                "temporal_state": temporal_status(by_id[gid]),
                "official_cancellation": officially_cancelled(by_id[gid]),
            }
            for gid, score, rank, lr, vr in positions[:limit]
        ]
