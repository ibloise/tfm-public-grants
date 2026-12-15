"""Proyección de un turno y preparación de una solicitud dentro del presupuesto."""

import json
import re
from datetime import datetime

from ..llm import GenerationRequest, generation_preflight
from .contracts import ACTION_SCHEMA
from .tools import profile_fingerprint


def build_context(
    message: str,
    recent,
    *,
    store,
    tools,
    conversation_id: str,
    turn_id: str,
    model: str,
    max_iterations: int,
    context_window: int,
    max_tokens: int,
    system_prompt: str,
    allowed_actions=None,
):
    data = store.load(conversation_id)
    profile = data["profile"]
    profile_fp = profile_fingerprint(profile)
    functional_profile = {
        "version": profile.get("version", 0),
        "facts": {
            key: {
                "value": _compact_profile_value(item.get("value")),
                "certainty": item.get("certainty", "explicit"),
            }
            for key, item in sorted(profile.get("facts", {}).items())
            if isinstance(item, dict)
        },
    }
    all_results = data.get("results", [])
    results = [
        {
            "kind": x["kind"],
            "summary": str(x.get("summary", ""))[:160],
            "summary_truncated": len(str(x.get("summary", ""))) > 300,
            "profile_version": x.get("profile_version"),
            "turn_id": x.get("turn_id"),
            "profile_compatible": x.get("profile_fingerprint") in (None, profile_fp),
        }
        for x in all_results[-4:]
    ]
    current_message_id = tools.turn.user_message_id
    history = [
        {
            "message_id": x.get("message_id"),
            "role": x.get("role"),
            "content": x.get("content", ""),
        }
        for x in data.get("messages", [])
        if x.get("role") in {"user", "assistant"}
        and x.get("message_id") != current_message_id
    ][-6:]

    def compact_call_refs(rows, limit):
        compact = []
        for row in rows[-limit:]:
            try:
                ref = store.call_reference(
                    conversation_id, row.get("source"), row.get("call_id")
                )
            except (KeyError, TypeError, ValueError):
                continue
            compact.append({"call_ref": ref})
        return compact

    selected = compact_call_refs(data.get("selected_calls", []), 3)
    recommended = compact_call_refs(data.get("recommended_calls", []), 5)
    available_references = tools.available_references()
    mentioned = set(re.findall(r"\b[CE]\d{3,}\b", message or ""))
    preserve = mentioned | {x["call_ref"] for x in selected + recommended}
    keep = preserve | set(list(available_references)[-16:])
    reference_ids = {
        key: value for key, value in available_references.items() if key in keep
    }
    context = {
        "conversation_id": conversation_id,
        "turn_id": turn_id,
        "iteration_limit": max_iterations,
        "context_budget": {
            "window_tokens": context_window,
            "generation_reserve_tokens": max_tokens,
            "estimated_context_tokens": None,
            "component_estimates": {},
            "omitted_history_messages": 0,
            "omitted_result_references": max(0, len(all_results) - len(results)),
            "policy": "Contexto medido con TokenEstimator y reserva de salida; memoria persistente íntegra. Hay resultados anteriores consultables por result_id.",
        },
        "reference_ids": reference_ids,
        "current_date": datetime.now().astimezone().date().isoformat(),
        "iteration_history": history,
        "current_message": message,
        "applicant_profile": functional_profile,
        "selected_calls": selected,
        "recommended_calls": recommended,
        "evaluated_results": [
            {
                "kind": x["kind"],
                "profile_version": x.get("profile_version"),
                "profile_compatible": x.get("profile_fingerprint")
                in (None, profile_fp),
            }
            for x in data.get("results", [])
            if x.get("kind") == "assessment"
        ][-4:],
        "recent_results": results,
        "pending_questions": data.get("pending_questions", [])[-8:],
        "recent_tool_result": _context_tool_result(recent),
        "available_tools": {
            "search_calls": {
                "description": "Recupera candidatos; no los selecciona ni recomienda. Cada convocatoria recibe una referencia C... estable. Para BDNS usa el número oficial; para SEDIA/Horizon conserva el identificador completo. Incluye filters.identifier solo si tienes un ID exacto. Si el usuario nombra una convocatoria concreta por título, denominación o acrónimo, usa search_purpose='known_call'; esto localiza la identidad aunque esté cerrada y no la sustituye por otra similar. Para necesidades temáticas o descubrimiento usa search_purpose='discovery' o déjalo omitido; prioriza convocatorias abiertas, próximas o de estado desconocido. Los filtros temporales explícitos del usuario siempre se respetan. Si la identidad conocida es ambigua o no existe, devuelve la ambigüedad/no encontrada y pide aclaración; no uses resultados temáticamente parecidos como sustituto.",
                "available_profiles": sorted(tools.search_profiles or []),
                "default_profile": tools.default_search_profile,
                "profile_fixed": tools.lock_search_profile,
                "requested_profile": tools.requested_search_profile,
                "arguments": {
                    "query": "texto",
                    "search_purpose": "discovery por defecto o known_call para una convocatoria nombrada explícitamente",
                    "filters": {
                        "identifier": "identificador oficial exacto opcional",
                        "temporal": "active por defecto; any para histórico",
                        "opening_from": "AAAA-MM-DD opcional",
                        "opening_to": "AAAA-MM-DD opcional",
                        "closing_from": "AAAA-MM-DD opcional",
                        "closing_to": "AAAA-MM-DD opcional",
                        "application_period_start": "AAAA-MM-DD opcional",
                        "application_period_end": "AAAA-MM-DD opcional",
                    },
                    "top_k": "1..10",
                    "index_profile": "opcional; omítelo para usar el perfil seleccionado",
                },
            },
            "get_call": {
                "arguments": {"call_ref": "C001"},
                "description": "Consulta la ficha; no sustituye investigate_call ni assess_call. Evita repetirla si ya tienes su resultado.",
            },
            "select_call": {
                "arguments": {"call_ref": "C001"},
                "description": "Marca una convocatoria recuperada como seleccionada por el usuario.",
            },
            "investigate_call": {
                "arguments": {
                    "call_ref": "C001",
                    "objective": "pregunta documental focalizada",
                }
            },
            "assess_call": {
                "arguments": {"call_ref": "C001", "scope": "focused|eligibility", "objective": "opcional"},
                    "description": "Evalúa requisitos con el perfil actual y la evidencia disponible. Para una pregunta concreta usa scope='focused' y un objective específico; para una decisión global usa scope='eligibility'. La identidad oficial basta; select_call es opcional. Conserva incertidumbre y no infieras elegibilidad global de un requisito focalizado.",
            },
            "read_profile": {"arguments": {}},
            "update_profile": {
                "arguments": {
                    "changes": [
                        {
                            "field": "country",
                            "value": "España",
                            "certainty": "explicit/inferred/unknown/hypothetical",
                            "operation": "set/remove",
                        }
                    ]
                }
            },
            "read_previous_result": {
                "description": "Consulta una convocatoria o evidencia mediante su referencia conversacional.",
                "arguments": {
                    "reference": "C001 o E001",
                    "requirement_id": "ID de requisito opcional",
                },
            },
            "respond": {
                "arguments": {
                    "answer": "respuesta natural",
                    "references": ["C001", "E001"],
                    "recommended_refs": ["C001 solo si se recomienda expresamente"],
                    "pending_questions": ["pregunta opcional"],
                }
            },
        },
    }
    if allowed_actions is not None:
        context["available_tools"] = {
            name: value for name, value in context["available_tools"].items()
            if name in allowed_actions
        }

    def request_for_context():
        return GenerationRequest(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            json_schema=ACTION_SCHEMA,
            context_window=context_window,
            max_tokens=max_tokens,
        )

    def refresh_budget():
        from ..documents.tokens import TokenEstimator

        estimator = TokenEstimator()
        context["context_budget"]["component_estimates"] = {
            key: estimator.count(json.dumps(value, ensure_ascii=False))
            for key, value in context.items()
            if key != "context_budget"
        }
        context["context_budget"]["component_estimates"].update(
            system_prompt=estimator.count(system_prompt),
            output_schema=estimator.count(
                json.dumps(ACTION_SCHEMA, ensure_ascii=False)
            ),
        )
        request = request_for_context()
        check = generation_preflight(request)
        context["context_budget"]["system_prompt_tokens"] = estimator.count(
            system_prompt
        )
        context["context_budget"]["schema_tokens"] = check[
            "schema_tokens_estimated_separately"
        ]
        context["context_budget"]["estimated_context_tokens"] = check[
            "effective_input_tokens_estimated"
        ]
        context["context_budget"]["safety_margin_tokens"] = check[
            "safety_margin_tokens"
        ]
        context["context_budget"]["estimated_required_tokens"] = (
            check["effective_input_tokens_estimated"]
            + check["safety_margin_tokens"]
            + check["generation_reserved_tokens"]
        )
        request = request_for_context()
        check = generation_preflight(request)
        context["context_budget"]["estimated_context_tokens"] = check[
            "effective_input_tokens_estimated"
        ]
        context["context_budget"]["safety_margin_tokens"] = check[
            "safety_margin_tokens"
        ]
        context["context_budget"]["estimated_required_tokens"] = (
            check["effective_input_tokens_estimated"]
            + check["safety_margin_tokens"]
            + check["generation_reserved_tokens"]
        )
        request = request_for_context()
        check = generation_preflight(request)
        return request, check

    request, check = refresh_budget()
    while not check["fits"] and context["iteration_history"]:
        context["iteration_history"].pop(0)
        context["context_budget"]["omitted_history_messages"] += 1
        request, check = refresh_budget()
    while not check["fits"] and context["recent_results"]:
        context["recent_results"].pop(0)
        context["context_budget"]["omitted_result_references"] += 1
        request, check = refresh_budget()
    while not check["fits"] and _shrink_context_tool_result(
        context.get("recent_tool_result")
    ):
        request, check = refresh_budget()
    while not check["fits"] and len(context["reference_ids"]) > len(preserve):
        removable = next(
            (key for key in context["reference_ids"] if key not in preserve), None
        )
        if removable is None:
            break
        context["reference_ids"].pop(removable)
        context["context_budget"]["omitted_reference_ids"] = (
            context["context_budget"].get("omitted_reference_ids", 0) + 1
        )
        request, check = refresh_budget()
    while not check["fits"] and context["pending_questions"]:
        context["pending_questions"].pop(0)
        context["context_budget"]["omitted_pending_questions"] = (
            context["context_budget"].get("omitted_pending_questions", 0) + 1
        )
        request, check = refresh_budget()
    if (
        context["context_budget"]["omitted_history_messages"]
        or context["context_budget"]["omitted_result_references"]
    ):
        context["context_budget"]["additional_information"] = (
            "Se omitieron referencias antiguas del contexto por presupuesto; la memoria sigue persistida. "
            "Solicita read_previous_result con result_id para recuperar convocatorias, requisitos o evidencias concretas."
        )
    request, check = refresh_budget()
    while not check["fits"] and _shrink_context_tool_result(
        context.get("recent_tool_result")
    ):
        request, check = refresh_budget()
    while not check["fits"] and context["iteration_history"]:
        context["iteration_history"].pop(0)
        context["context_budget"]["omitted_history_messages"] += 1
        request, check = refresh_budget()
    while not check["fits"] and context["recent_results"]:
        context["recent_results"].pop(0)
        context["context_budget"]["omitted_result_references"] += 1
        request, check = refresh_budget()
    return context


def _compact_profile_value(value, limit=240):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return [_compact_profile_value(item, limit) for item in value]
    if isinstance(value, dict):
        return {
            str(key): _compact_profile_value(item, limit)
            for key, item in value.items()
        }
    return value


def _preflight_reason(check, components):
    used = (
        check["effective_input_tokens_estimated"]
        + check["safety_margin_tokens"]
        + check["generation_reserved_tokens"]
    )
    largest = ", ".join(
        f"{key}={value}"
        for key, value in sorted(
            components.items(), key=lambda item: item[1], reverse=True
        )[:4]
    )
    return (
        f"Preflight rechazado: entrada {check['effective_input_tokens_estimated']} + margen "
        f"{check['safety_margin_tokens']} + generación reservada {check['generation_reserved_tokens']} "
        f"= {used} tokens, ventana {check['context_requested']}. Componentes mayores: {largest}."
    )


def _safe_context_value(value, depth=0):
    """Proyección genérica para herramientas sin exponer payloads ni metadatos técnicos."""
    allowed = {
        "kind",
        "summary",
        "result_id",
        "evaluation_id",
        "assessment_id",
        "call_ref",
        "evidence_ref",
        "source",
        "call_id",
        "identifier",
        "official_id",
        "title",
        "description",
        "program",
        "programme",
        "awarding_body",
        "opening_date",
        "closing_date",
        "opening_at",
        "closing_at",
        "status",
        "temporal_state",
        "budget",
        "currency",
        "url",
        "official_url",
        "query",
        "objective",
        "conclusion",
        "findings",
        "requirements",
        "evidence",
        "evidence_ids",
        "evidence_id",
        "evidence_references",
        "evidence_refs",
        "technical_status",
        "completion_status",
        "grounding_status",
        "grounding_issues",
        "omitted_finding_ids",
        "investigation_status",
        "requirements_identified",
        "verification_count",
        "compliance_count",
        "references",
        "document_references",
        "locator",
        "page_start",
        "page_end",
        "section_hierarchy",
        "text",
        "statement",
        "kind",
        "obligation",
        "conditions",
        "exceptions",
        "topics",
        "sectors",
        "activities",
        "target_entities",
        "geographic_scope",
        "participation_mode",
        "funding_type",
        "profile",
        "facts",
        "version",
        "certainty",
        "value",
        "updated_fields",
        "status",
        "error",
        "message",
        "instruction",
        "count",
        "candidate_count",
        "finding_count",
        "requirement_count",
        "coverage_status",
        "coverage_limitations",
        "pending_questions",
        "contradictions",
        "omitted_details",
        "omitted_candidates",
        "omitted_evidence_ids",
        "additional_information_available",
        "result",
        "artifact",
        "official",
        "characterization",
        "preparation",
        "already_completed",
        "position",
        "score",
        "call",
        "scope",
        "profile_version",
        "call_context",
        "evaluation_id",
        "description_truncated",
        "technical_status",
        "completion_status",
        "grounding_status",
        "provisional",
        "verification",
        "outcome",
        "policy_accepted",
        "verification_usable",
        "interpretation",
        "applicability",
        "grounding",
        "condition_status",
        "condition_unresolved",
        "unresolved_alternatives",
        "exceptions_unresolved",
        "justification",
        "profile_facts_used",
        "additional_information_needed",
        "blocking_requirement_ids",
        "open_requirement_ids",
        "qualification",
        "inventory_sufficient",
        "requirements_evaluated",
    }
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return [_safe_context_value(item, depth + 1) for item in value] if depth < 8 else []
    if isinstance(value, dict):
        if depth >= 8:
            return {}
        return {
            key: _safe_context_value(item, depth + 1)
            for key, item in value.items()
            if key in allowed
        }
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)


def _context_tool_result(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        return _safe_context_value(value)
    kind = value.get("kind")
    if kind == "call":
        source = value.get("official") or {}
        fields = (
            "source",
            "source_id",
            "identifier",
            "official_id",
            "title",
            "description",
            "program",
            "awarding_body",
            "opening_at",
            "closing_at",
            "official_status",
            "budget_amount",
            "currency",
            "official_url",
        )
        official = {
            key: source[key] for key in fields if source.get(key) not in (None, "")
        }
        compact = {
            "kind": "call",
            "result_id": value.get("result_id"),
            "call_ref": value.get("call_ref"),
            "official": _safe_context_value(official),
        }
        for key in ("already_completed", "instruction"):
            if value.get(key) is not None:
                compact[key] = _safe_context_value(value[key])
        characterization = (
            value.get("characterization") or value.get("characterizations") or []
        )
        if isinstance(characterization, dict):
            characterization = [characterization]
        if characterization:
            compact["characterization"] = [
                _safe_context_value(
                    {
                        key: item.get(key)
                        for key in (
                            "summary",
                            "topics",
                            "sectors",
                            "activities",
                            "target_entities",
                            "geographic_scope",
                            "participation_mode",
                            "funding_type",
                        )
                        if key in item
                    }
                )
                for item in characterization[:1]
                if isinstance(item, dict)
            ]
        compact["note"] = (
            "La ficha completa sigue persistida y se puede recuperar mediante call_ref."
        )
        return compact
    if kind == "search":
        rows = value.get("candidates", [])
        candidates = []
        for item in rows[:8]:
            candidates.append(
                {
                    key: _safe_context_value(item[key])
                    for key in (
                        "call_ref",
                        "source",
                        "call_id",
                        "identifier",
                        "title",
                        "temporal_state",
                        "closing_date",
                        "status",
                        "summary",
                        "topics",
                        "position",
                        "score",
                    )
                    if item.get(key) is not None
                }
            )
        return {
            "kind": "search",
            "result_id": value.get("result_id"),
            "query": value.get("query"),
            "candidate_count": value.get("candidate_count", len(rows)),
            "candidates": candidates,
            "omitted_candidates": max(0, len(rows) - len(candidates)),
            **{
                key: _safe_context_value(value[key])
                for key in ("already_completed", "instruction")
                if key in value
            },
        }
    if kind in {"investigation", "assessment"}:
        keys = (
            "kind",
            "result_id",
            "evaluation_id",
            "assessment_id",
            "call_ref",
            "source",
            "call_id",
            "status",
            "conclusion",
            "summary",
            "objective",
            "evidence_ids",
            "evidence_references",
            "findings",
            "requirements",
            "coverage_status",
            "coverage_limitations",
            "pending_questions",
            "already_completed",
            "reused",
            "instruction",
        )
        return _safe_context_value({key: value[key] for key in keys if key in value})
    return _safe_context_value(value)


def _shrink_context_tool_result(value):
    if not isinstance(value, dict):
        return False
    text_keys = {
        "description",
        "summary",
        "text",
        "statement",
        "conclusion",
        "justification",
        "query",
        "objective",
        "message",
    }
    identity_keys = {
        "call_ref",
        "evidence_ref",
        "evidence_id",
        "evidence_ids",
        "result_id",
        "evaluation_id",
        "assessment_id",
        "source",
        "source_id",
        "call_id",
        "identifier",
        "official_id",
        "kind",
        "status",
        "position",
        "page_start",
        "page_end",
    }

    def shrink(node):
        if isinstance(node, dict):
            for key, item in node.items():
                if key not in identity_keys and shrink(item):
                    return True
            for key in (
                "candidates",
                "findings",
                "requirements",
                "evidence",
                "characterization",
                "characterizations",
                "topics",
                "sectors",
            ):
                items = node.get(key)
                if isinstance(items, list) and items:
                    removed = items.pop()
                    counter = f"omitted_{key}"
                    node[counter] = node.get(counter, 0) + 1
                    omitted_id = (removed.get("id") or removed.get("evidence_id") or removed.get("requirement", {}).get("id")) if isinstance(removed, dict) else None
                    if omitted_id:
                        ids_key = f"omitted_{key}_ids"
                        node.setdefault(ids_key, []).append(omitted_id)
                    return True
        elif isinstance(node, list):
            for item in node:
                if shrink(item):
                    return True
        return False

    if shrink(value):
        return True
    return False
