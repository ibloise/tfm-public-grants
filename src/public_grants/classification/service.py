"""Caracterización de convocatorias mediante contratos estructurados."""

from __future__ import annotations

import json
import time

from ..llm import GenerationRequest, generation_preflight

CLASSIFIER_VERSION = "classification-v2"
FIELDS = (
    "summary",
    "topics",
    "sectors",
    "activities",
    "target_entities",
    "geographic_scope",
    "participation_mode",
    "funding_type",
)
CATEGORIES = {
    "participation_mode": ("individual", "consortium", "both", "unknown"),
    "funding_type": ("grant", "loan", "mixed", "other", "unknown"),
}
OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "summary": {"type": "string"},
        **{key: {"type": "array", "items": {"type": "string"}} for key in FIELDS[1:6]},
        "participation_mode": {
            "type": "string",
            "enum": list(CATEGORIES["participation_mode"]),
        },
        "funding_type": {"type": "string", "enum": list(CATEGORIES["funding_type"])},
    },
    "required": list(FIELDS),
}


class ClassificationSchemaError(ValueError):
    pass


def classification_prompt(context):
    system = (
        "Caracteriza la convocatoria para ayudar a encontrar oportunidades relevantes. "
        "Usa únicamente la información recibida. Mantén temas, sectores, actividades y entidades en etiquetas abiertas y breves. "
        "Los tipos de entidad son orientativos y no determinan elegibilidad jurídica. "
        "Si no hay información suficiente, usa listas vacías o unknown. Responde solo con el objeto JSON solicitado."
    )
    user = (
        "Caracteriza esta convocatoria en una sola respuesta agrupada. No evalúes elegibilidad ni enumeres requisitos. "
        "summary: resumen corto; topics: temas; sectors: sectores; activities: proyectos/actividades que financia; "
        "target_entities: organizaciones potenciales; geographic_scope: ámbitos indicados; "
        "participation_mode: individual solo si la documentación establece la participación individual como única modalidad; "
        "consortium si exige participar mediante consorcio; both solo si permite explícitamente ambas modalidades; "
        "unknown si la información disponible no permite determinarlo. Mencionar colaboraciones o consorcios no implica obligatoriedad; "
        "la ausencia de una prohibición expresa no demuestra que ambas modalidades estén admitidas. No completes información ausente "
        "con conocimiento externo. funding_type: grant, loan, mixed, other o unknown.\n\n"
        "CONTEXTO:\n" + json.dumps(context, ensure_ascii=False, indent=2)
    )
    return system, user


def validate_characterization(value):
    if not isinstance(value, dict):
        raise ClassificationSchemaError("La respuesta debe ser un objeto JSON.")
    if set(value) != set(FIELDS):
        raise ClassificationSchemaError(
            f"Campos recibidos {sorted(value)}; esperados {sorted(FIELDS)}."
        )
    result = {}
    if not isinstance(value["summary"], str):
        raise ClassificationSchemaError("summary debe ser texto.")
    result["summary"] = value["summary"].strip()
    for key in FIELDS[1:6]:
        items = value[key]
        if not isinstance(items, list) or any(not isinstance(x, str) for x in items):
            raise ClassificationSchemaError(f"{key} debe ser una lista de textos.")
        result[key] = list(dict.fromkeys(x.strip() for x in items if x.strip()))
    for key in CATEGORIES:
        if value[key] not in CATEGORIES[key]:
            raise ClassificationSchemaError(f"{key} fuera de categorías permitidas.")
        result[key] = value[key]
    return result


def classify_context(
    context,
    model,
    provider,
    *,
    classifier_version=CLASSIFIER_VERSION,
    max_tokens=1200,
    context_window=8192,
    safety_factor=1.0,
    safety_margin_tokens=None,
):
    system, user = classification_prompt(context)
    request = GenerationRequest(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        json_schema=OUTPUT_SCHEMA,
        parameters={"temperature": 0, "think": False},
        prompt_id=f"{classifier_version}-grouped",
        timeout_seconds=300,
        context_window=context_window,
        seed=42,
        max_tokens=max_tokens,
    )
    preflight = generation_preflight(
        request,
        safety_factor=safety_factor,
        safety_margin=safety_margin_tokens,
    )
    if not preflight["fits"]:
        raise ValueError(f"Contexto excede la ventana configurada: {preflight}")
    started = time.perf_counter()
    result = provider.generate(request)
    elapsed = (time.perf_counter() - started) * 1000
    outcome = {
        "status": "failed",
        "characterization": None,
        "error": result.error,
        "raw_response": result.response,
        "latency_ms": result.total_ms or elapsed,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "reasoning_tokens": result.reasoning_tokens,
        "cached_input_tokens": result.cached_input_tokens,
        "cache_write_input_tokens": result.cache_write_input_tokens,
        "load_ms": result.load_ms,
        "prompt_eval_ms": result.prompt_eval_ms,
        "generation_ms": result.generation_ms,
        "warnings": result.warnings,
        "provider": result.provider,
        "requested_model": result.requested_model,
        "effective_model": result.effective_model,
        "effective_parameters": result.effective_parameters,
        "effective_schema": result.effective_schema,
        "finish_reason": result.finish_reason,
        "preflight": preflight,
        "system_prompt": system,
        "user_prompt": user,
    }
    if result.error:
        return outcome
    try:
        parsed = json.loads(result.response)
        outcome["characterization"] = validate_characterization(parsed)
        outcome["status"] = "completed"
    except (ValueError, TypeError, ClassificationSchemaError) as exc:
        outcome["error"] = {"type": "invalid_classification", "message": str(exc)}
    return outcome
