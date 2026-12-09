"""Proyecciones compactas compartidas por caracterización e índice de convocatorias."""

from __future__ import annotations

import json

from ..documents.tokens import TokenEstimator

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


def bounded_classification_context(grant, *, context_window, max_tokens):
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
        check = generation_preflight(request)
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
