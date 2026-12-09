"""Contratos compartidos de verificación documental y cumplimiento."""

from __future__ import annotations

import copy
import json

from ..llm import GenerationRequest, generation_preflight

VERIFY_VERSION = "eligibility-verification-v1"
ASSESS_VERSION = "eligibility-assessment-v1"
RATING = {"supported", "partial", "unsupported", "uncertain"}
VERIFY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "grounding": {"type": "string", "enum": sorted(RATING)},
        "interpretation": {"type": "string", "enum": sorted(RATING)},
        "applicability": {"type": "string", "enum": sorted(RATING)},
        "explanation": {"type": "string"},
    },
    "required": ["grounding", "interpretation", "applicability", "explanation"],
}
ASSESS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "status": {
            "type": "string",
            "enum": ["met", "not_met", "unknown", "not_applicable"],
        },
        "applicability": {
            "type": "string",
            "enum": ["applicable", "not_applicable", "unknown"],
        },
        "condition_status": {
            "type": "string",
            "enum": ["satisfied", "not_satisfied", "unresolved", "not_applicable"],
        },
        "justification": {"type": "string"},
        "profile_facts_used": {"type": "array", "items": {"type": "string"}},
        "additional_information_needed": {"type": "array", "items": {"type": "string"}},
        "condition_unresolved": {"type": "boolean"},
        "unresolved_alternatives": {"type": "boolean"},
        "exceptions_unresolved": {"type": "boolean"},
    },
    "required": [
        "status",
        "applicability",
        "condition_status",
        "justification",
        "profile_facts_used",
        "additional_information_needed",
        "condition_unresolved",
        "unresolved_alternatives",
        "exceptions_unresolved",
    ],
}


def global_status(result):
    values = [result["grounding"], result["interpretation"], result["applicability"]]
    if "unsupported" in values:
        return "unsupported"
    if "uncertain" in values:
        return "indeterminate"
    if "partial" in values:
        return "partially_supported"
    return "supported"


def generate_json(
    provider,
    model,
    prompt,
    schema,
    *,
    context_window=8192,
    max_tokens=500,
    system="",
    prompt_id="eligibility-v1",
):
    # La proyección de esta llamada es efímera: los registros de investigación/perfil no se mutan.
    context = copy.deepcopy(prompt)

    def request_for_context():
        return GenerationRequest(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            json_schema=schema,
            parameters={"temperature": 0, "seed": 42, "think": False},
            prompt_id=prompt_id,
            context_window=context_window,
            max_tokens=max_tokens,
        )

    def refresh():
        from ..documents.tokens import TokenEstimator

        estimator = TokenEstimator()
        components = (
            {
                key: estimator.count(json.dumps(value, ensure_ascii=False))
                for key, value in context.items()
            }
            if isinstance(context, dict)
            else {"prompt": estimator.count(json.dumps(context, ensure_ascii=False))}
        )
        components.update(
            system_prompt=estimator.count(system),
            schema=estimator.count(json.dumps(schema, ensure_ascii=False)),
        )
        request = request_for_context()
        check = generation_preflight(request)
        return request, check, components

    request, preflight, components = refresh()
    while not preflight["fits"] and _shrink_prompt(context):
        request, preflight, components = refresh()
    if not preflight["fits"]:
        used = (
            preflight["effective_input_tokens_estimated"]
            + preflight["safety_margin_tokens"]
            + preflight["generation_reserved_tokens"]
        )
        largest = ", ".join(
            f"{key}={value}"
            for key, value in sorted(
                components.items(), key=lambda item: item[1], reverse=True
            )[:4]
        )
        reason = (
            f"Preflight rechazado: entrada {preflight['effective_input_tokens_estimated']} + margen "
            f"{preflight['safety_margin_tokens']} + generación reservada {preflight['generation_reserved_tokens']} "
            f"= {used} tokens, ventana {context_window}. Componentes mayores: {largest}."
        )
        raise ValueError(
            json.dumps(
                {
                    "type": "ContextBudgetExceeded",
                    "message": reason,
                    "preflight": preflight,
                    "component_estimates": components,
                },
                ensure_ascii=False,
            )
        )
    result = provider.generate(request)
    if result.error:
        raise RuntimeError(f"{result.error.get('type')}: {result.error.get('message')}")
    try:
        payload = json.loads(result.response)
    except ValueError as exc:
        raise ValueError("Respuesta del modelo no es JSON válido.") from exc
    return payload, {
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.total_ms,
        "finish_reason": result.finish_reason,
        "effective_model": result.effective_model,
        "effective_parameters": result.effective_parameters,
        "preflight": preflight,
        "component_estimates": components,
    }


def _shrink_prompt(value):
    """Recorta texto descriptivo largo o retira evidencia secundaria preservando IDs."""
    text_fields = {
        "text",
        "context_text",
        "statement",
        "summary",
        "description",
        "justification",
        "explanation",
        "conditions",
        "exceptions",
        "objective",
        "conclusion",
        "document_text",
        "excerpt",
    }
    if isinstance(value, dict):
        for key, item in value.items():
            if key in text_fields and isinstance(item, str) and len(item) > 180:
                value[key] = (
                    item[: max(100, len(item) // 2)].rsplit(" ", 1)[0] + " [recortado]"
                )
                return True
            if isinstance(item, (dict, list)) and _shrink_prompt(item):
                return True
        for key, item in value.items():
            if (
                key in {"evidence", "evidences", "chunks"}
                and isinstance(item, list)
                and len(item) > 1
            ):
                item.pop()
                value["omitted_" + key] = value.get("omitted_" + key, 0) + 1
                return True
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)) and _shrink_prompt(item):
                return True
    return False
