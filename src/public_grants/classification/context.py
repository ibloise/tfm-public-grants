"""Proyecciones compactas compartidas por caracterización e índice de convocatorias."""

from __future__ import annotations

import json
import hashlib
import time

from ..documents.tokens import TokenEstimator

CLASSIFICATION_RAG_VERSION = "classification-rag-v1"
CLASSIFICATION_QUERY_SET_VERSION = "classification-query-set-v1"
CLASSIFICATION_QUERIES = {
    "sedia": (
        ("purpose_activities", "objectives scope funded activities expected outcomes"),
        ("beneficiaries_topics", "eligible applicants beneficiaries target entities thematic sectors"),
        ("geography_participation", "geographic scope consortium participation individual eligibility"),
        ("funding", "funding rate grant financing instrument budget"),
    ),
    "bdns": (
        ("purpose_activities", "objeto finalidad objetivos actividades financiables"),
        ("beneficiaries_topics", "beneficiarios entidades destinatarias sectores temáticos"),
        ("geography_participation", "ámbito geográfico participación individual agrupación entidades"),
        ("funding", "subvención financiación cuantía instrumento modalidad de ayuda"),
    ),
}

_FIELDS = (
    "title",
    "description",
    "program",
    "awarding_body",
    "objectives",
    "topic",
    "scope",
)
_ALIASES = {
    "title": ("title", "title_en", "name"),
    "description": ("description", "description_en", "summary", "descriptionByte"),
    "program": ("frameworkProgramme", "programme", "programa"),
    "awarding_body": ("author", "organisation", "organo"),
    "objectives": ("objectives", "objective", "expectedImpact", "expected_impact"),
    "topic": ("topic", "topicName", "callIdentifier"),
    "scope": ("scope", "topicDescription", "topic_description"),
}
_MAX_FIELD_CHARS = {
    "title": 300,
    "description": 9000,
    "program": 300,
    "awarding_body": 300,
    "objectives": 2500,
    "topic": 1000,
    "scope": 2500,
}


def _text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "\n".join(x for item in value if (x := _text(item)))
    return ""


def _first(mapping, aliases):
    for key in aliases:
        value = _text(mapping.get(key))
        if value:
            return value
    return ""


def compact_context(grant):
    """Selecciona texto oficial descriptivo; ignora respuestas API y variantes."""
    meta = grant.source_metadata if isinstance(grant.source_metadata, dict) else {}
    primary = meta.get("primary") if isinstance(meta.get("primary"), dict) else {}
    nested = (
        primary.get("metadata") if isinstance(primary.get("metadata"), dict) else {}
    )
    candidates = {**meta, **primary, **nested}
    result = {}
    for field in _FIELDS:
        value = _text(getattr(grant, field, None)) if hasattr(grant, field) else ""
        value = value or _first(candidates, _ALIASES[field])
        if value:
            limit = _MAX_FIELD_CHARS[field]
            result[field] = (
                (value[:limit].rsplit(" ", 1)[0] + " [recortado]")
                if len(value) > limit
                else value
            )
    return result


def bounded_classification_context(
    grant, *, context_window, max_tokens, safety_factor=1.0, safety_margin_tokens=None
):
    """Recorta descripción de forma determinista hasta cumplir preflight y reserva."""
    from ..llm import GenerationRequest, generation_preflight
    from .service import OUTPUT_SCHEMA, classification_prompt

    context = compact_context(grant)
    estimator = TokenEstimator()
    while True:
        system, user = classification_prompt(context)
        request = GenerationRequest(
            model="",
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            json_schema=OUTPUT_SCHEMA,
            context_window=context_window,
            max_tokens=max_tokens,
        )
        check = generation_preflight(
            request,
            safety_factor=safety_factor,
            safety_margin=safety_margin_tokens,
        )
        if check["fits"]:
            return context
        key = next(
            (
                name
                for name in ("description", "scope", "objectives")
                if context.get(name)
            ),
            None,
        )
        if key is None:
            raise ValueError(
                f"El contexto fijo de caracterización excede la ventana: {check}"
            )
        value = context[key]
        current = estimator.count(value)
        # Mantiene texto inicial legible y garantiza progreso incluso con tokens indivisibles.
        new_size = max(0, int(len(value) * 0.7))
        if current <= 1 or new_size >= len(value):
            context.pop(key)
        elif new_size:
            context[key] = value[:new_size].rsplit(" ", 1)[0] + " [recortado]"
        else:
            context.pop(key)


def build_classification_context(
    grant,
    *,
    mode,
    retrieval,
    context_window,
    max_tokens,
    documents_per_query=3,
    safety_factor=1.0,
    safety_margin_tokens=None,
):
    """Construye metadata o metadata enriquecida con resultados del buscador común."""
    if mode not in {"metadata", "rag"}:
        raise ValueError(f"Modalidad de contexto desconocida: {mode}")
    if mode == "metadata":
        context = bounded_classification_context(
            grant,
            context_window=context_window,
            max_tokens=max_tokens,
            safety_factor=safety_factor,
            safety_margin_tokens=safety_margin_tokens,
        )
        return context, {
            "mode": "metadata",
            "strategy_version": "classification-metadata-v1",
            "query_set_version": None,
            "queries": [],
            "retrieval_config": None,
            "retrieval_policy_version": None,
            "groups": [],
            "selected_chunks": [],
            "document_state": [],
            "retrieval_latency_ms": 0.0,
            "document_tokens": 0,
            "excluded_by_budget": [],
            "safety_factor": safety_factor,
            "safety_margin_tokens": safety_margin_tokens,
            "estimation_strategy_version": "estimated-input-scale-v1",
        }
    if retrieval is None:
        raise ValueError("El modo rag requiere CorpusRetrieval preparado.")
    query_groups = CLASSIFICATION_QUERIES.get(grant.source_id)
    if query_groups is None:
        raise ValueError(f"No hay consultas documentales para {grant.source_id}.")

    # Reserva aproximadamente el 58 % al contexto de metadatos y el resto a
    # fragmentos; los límites efectivos siguen verificándose sobre el prompt completo.
    metadata_window = min(
        context_window,
        max(max_tokens + 1800, int(context_window * 0.58)),
    )
    metadata = bounded_classification_context(
        grant,
        context_window=metadata_window,
        max_tokens=max_tokens,
        safety_factor=safety_factor,
        safety_margin_tokens=safety_margin_tokens,
    )
    started = time.perf_counter()
    groups = []
    candidates = {}
    for group_name, query in query_groups:
        results = retrieval.search_documents(
            query, grant_id=grant.id, limit=documents_per_query
        )
        chunk_ids = []
        for result in results:
            chunk_id = result["chunk_id"]
            chunk_ids.append(chunk_id)
            occurrence = next(
                (
                    item
                    for item in result.get("occurrences", [])
                    if item.get("grant_id") == grant.id
                ),
                {},
            )
            candidate = candidates.get(chunk_id)
            if candidate is None:
                candidate = {
                    "chunk_id": chunk_id,
                    "text": result["text"],
                    "locator": result.get("locator") or {},
                    "page_start": result.get("page_start"),
                    "page_end": result.get("page_end"),
                    "sections": result.get("section_hierarchy") or [],
                    "reference": {
                        "reference_id": occurrence.get("reference_id")
                        or result.get("reference_id"),
                        "capture_id": occurrence.get("capture_id")
                        or result.get("capture_id"),
                        "object_id": result.get("object_id"),
                        "document_label": result.get("document_label"),
                        "document_url": result.get("document_url"),
                        "original_path": result.get("original_path"),
                        "document_sha256": result.get("document_sha256"),
                        "representation_id": result.get("representation_id"),
                        "representation_sha256": result.get("representation_sha256"),
                        "relation": occurrence.get("relation")
                        or result.get("relation"),
                    },
                    "groups": [],
                }
                candidates[chunk_id] = candidate
            if group_name not in candidate["groups"]:
                candidate["groups"].append(group_name)
        groups.append(
            {
                "name": group_name,
                "query": query,
                "ranked_chunk_ids": chunk_ids,
                "result_count": len(results),
            }
        )
    retrieval_latency = (time.perf_counter() - started) * 1000

    context = {"metadata": metadata, "documents": []}
    positions = [0] * len(groups)
    selected = {}
    excluded = []
    while True:
        added = False
        for group_index, group in enumerate(groups):
            ranked = group["ranked_chunk_ids"]
            while positions[group_index] < len(ranked):
                chunk_id = ranked[positions[group_index]]
                positions[group_index] += 1
                if chunk_id in selected:
                    continue
                candidate = candidates[chunk_id]
                trial = dict(selected)
                trial[chunk_id] = candidate
                trial_context = {
                    "metadata": metadata,
                    "documents": list(trial.values()),
                }
                if _classification_context_fits(
                    trial_context,
                    context_window=context_window,
                    max_tokens=max_tokens,
                    safety_factor=safety_factor,
                    safety_margin_tokens=safety_margin_tokens,
                ):
                    selected[chunk_id] = candidate
                    added = True
                    break
                excluded.append({"chunk_id": chunk_id, "reason": "context_budget"})
        if not added:
            break
    context["documents"] = list(selected.values())
    estimator = TokenEstimator()
    trace = {
        "mode": "rag",
        "strategy_version": CLASSIFICATION_RAG_VERSION,
        "query_set_version": CLASSIFICATION_QUERY_SET_VERSION,
        "queries": [{"group": item["name"], "query": item["query"]} for item in groups],
        "retrieval_config": _retrieval_fingerprint_config(retrieval, documents_per_query),
        "retrieval_policy_version": _applicability_policy_version(),
        "groups": groups,
        "selected_chunks": list(selected),
        "document_state": [
            {
                "chunk_id": item["chunk_id"],
                "groups": item["groups"],
                "reference": item["reference"],
                "locator": item["locator"],
                "page_start": item["page_start"],
                "page_end": item["page_end"],
                "content_sha256": hashlib.sha256(item["text"].encode()).hexdigest(),
            }
            for item in selected.values()
        ],
        "retrieval_latency_ms": retrieval_latency,
        "document_tokens": sum(estimator.count(item["text"]) for item in selected.values()),
        "selected_count": len(selected),
        "excluded_by_budget": excluded,
        "safety_factor": safety_factor,
        "safety_margin_tokens": safety_margin_tokens,
        "estimation_strategy_version": "estimated-input-scale-v1",
    }
    return context, trace


def _classification_context_fits(
    context, *, context_window, max_tokens, safety_factor=1.0, safety_margin_tokens=None
):
    from ..llm import GenerationRequest, generation_preflight
    from .service import OUTPUT_SCHEMA, classification_prompt

    system, user = classification_prompt(context)
    request = GenerationRequest(
        model="",
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        json_schema=OUTPUT_SCHEMA,
        context_window=context_window,
        max_tokens=max_tokens,
    )
    return generation_preflight(
        request,
        safety_factor=safety_factor,
        safety_margin=safety_margin_tokens,
    )["fits"]


def _retrieval_fingerprint_config(retrieval, documents_per_query):
    config = retrieval.config
    return {
        "documents_per_query": documents_per_query,
        "lexical_top_k": config.retrieval.lexical_top_k,
        "vector_top_k": config.retrieval.vector_top_k,
        "final_top_k": config.retrieval.final_top_k,
        "rrf_k": config.retrieval.rrf_k,
        "lexical_weight": config.retrieval.lexical_weight,
        "vector_weight": config.retrieval.vector_weight,
        "embedding_model": config.embedding.model,
        "embedding_revision": config.embedding.revision,
        "embedding_dimensions": config.embedding.dimensions,
        "processing_version": config.processing.version,
        "processing_fingerprint": retrieval._active_processing_hash(),
        "chunking_version": retrieval._active_chunking_version(),
    }


def _applicability_policy_version():
    from ..retrieval.applicability import POLICY_VERSION

    return POLICY_VERSION


def classification_context_fingerprint(context, trace):
    """Fingerprint estable del contexto y de las identidades documentales efectivas."""
    value = {
        "mode": trace["mode"],
        "strategy_version": trace["strategy_version"],
        "query_set_version": trace.get("query_set_version"),
        "queries": trace.get("queries", []),
        "retrieval_config": trace.get("retrieval_config"),
        "retrieval_policy_version": trace.get("retrieval_policy_version"),
        "safety_factor": trace.get("safety_factor", 1.0),
        "safety_margin_tokens": trace.get("safety_margin_tokens", 512),
        "estimation_strategy_version": trace.get("estimation_strategy_version", "estimated-input-scale-v1"),
        "document_state": trace.get("document_state", []),
        "context": context,
    }
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def grant_representation(grant, characterization=None, *, context=None):
    """Texto y fingerprint únicos para indexación y recuperación."""
    context = context if context is not None else compact_context(grant)
    official = {"source": grant.source_id, "identifier": grant.official_id, **context}
    if characterization:
        official["characterization"] = characterization.result
    text = "\n".join(f"{key}: {value}" for key, value in official.items())
    from hashlib import sha256

    fingerprint = sha256(
        json.dumps(
            official,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode()
    ).hexdigest()
    return text, fingerprint
