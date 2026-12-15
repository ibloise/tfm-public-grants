"""Contrato limitado de acciones del agente conversacional."""

from __future__ import annotations

ACTION_NAMES = (
    "search_calls",
    "get_call",
    "select_call",
    "investigate_call",
    "assess_call",
    "read_profile",
    "update_profile",
    "read_previous_result",
    "respond",
)
ACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "action": {"type": "string", "enum": list(ACTION_NAMES)},
        "arguments": {"type": "object", "additionalProperties": True},
    },
    "required": ["action", "arguments"],
}


class ActionValidationError(ValueError):
    pass


def validate_action(value):
    if not isinstance(value, dict) or value.get("action") not in ACTION_NAMES:
        raise ActionValidationError(
            "La respuesta debe seleccionar una herramienta admitida."
        )
    action = value["action"]
    args = value.get("arguments", {})
    if not isinstance(args, dict):
        raise ActionValidationError("arguments debe ser un objeto JSON.")
    if action == "search_calls":
        has_search_purpose = "search_purpose" in args
        query = args.get("query")
        top = args.get("top_k", 5)
        filters = args.get("filters", {})
        purpose = args.get("search_purpose", "discovery")
        if filters is None:
            filters = {}
        profile = args.get("index_profile")
        if not isinstance(query, str) or not query.strip():
            raise ActionValidationError("search_calls requiere query.")
        if not isinstance(top, int) or isinstance(top, bool) or not 1 <= top <= 10:
            raise ActionValidationError("top_k debe estar entre 1 y 10.")
        if not isinstance(filters, dict):
            raise ActionValidationError("filters debe ser un objeto.")
        if purpose not in {"discovery", "known_call"}:
            raise ActionValidationError(
                "search_purpose debe ser discovery o known_call."
            )
        filters = dict(filters)
        identifier = filters.get("identifier")
        if isinstance(identifier, str) and not identifier.strip():
            # Un filtro opcional vacío equivale a omitirlo; los valores no
            # vacíos conservan la ruta de búsqueda exacta del identificador.
            filters.pop("identifier")
            identifier = None
        if identifier is not None:
            if not isinstance(identifier, str) or not identifier.strip():
                raise ActionValidationError(
                    "filters.identifier debe ser un identificador oficial no vacío."
                )
            filters["identifier"] = identifier.strip()
        if profile is not None and (
            not isinstance(profile, str) or not profile.strip()
        ):
            raise ActionValidationError("index_profile debe ser texto.")
        args = {"query": query.strip(), "top_k": top, "filters": filters}
        if has_search_purpose:
            args["search_purpose"] = purpose
        if profile is not None:
            args["index_profile"] = profile.strip()
    elif action in {"get_call", "select_call", "assess_call"}:
        call_ref = args.get("call_ref")
        if isinstance(call_ref, str) and call_ref.startswith("C"):
            args = {"call_ref": call_ref}
        else:
            source = args.get("source")
            call_id = args.get("call_id")
            if (
                not isinstance(source, str)
                or not source
                or not isinstance(call_id, str)
                or not call_id
            ):
                raise ActionValidationError(f"{action} requiere call_ref.")
            args = {"source": source, "call_id": call_id}
        if action == "assess_call":
            scope = args.get("scope", "eligibility")
            objective = args.get("objective")
            if scope not in {"eligibility", "focused"}:
                raise ActionValidationError("scope debe ser eligibility o focused.")
            if objective is not None and (not isinstance(objective, str) or not objective.strip()):
                raise ActionValidationError("objective debe ser texto no vacío.")
            if "scope" in args:
                args["scope"] = scope
            if objective is not None:
                args["objective"] = objective.strip()
    elif action == "investigate_call":
        call_ref = args.get("call_ref")
        objective = args.get("objective")
        if (
            isinstance(call_ref, str)
            and call_ref.startswith("C")
            and isinstance(objective, str)
            and objective.strip()
        ):
            args = {"call_ref": call_ref, "objective": objective.strip()}
        else:
            source = args.get("source")
            call_id = args.get("call_id")
            if not all(
                isinstance(x, str) and x.strip() for x in (source, call_id, objective)
            ):
                raise ActionValidationError(
                    "investigate_call requiere call_ref y objective."
                )
            args = {
                "source": source,
                "call_id": call_id,
                "objective": objective.strip(),
            }
    elif action == "update_profile":
        changes = args.get("changes")
        if not isinstance(changes, list):
            raise ActionValidationError(
                "update_profile requiere changes como lista."
            )
        # La procedencia se fija en ejecución; no se acepta un ID producido por el modelo.
        fields = ("field", "value", "certainty", "operation")
        args = {
            "changes": [
                {key: item[key] for key in fields if key in item}
                if isinstance(item, dict)
                else item
                for item in changes
            ]
        }
    elif action == "read_previous_result":
        ref_id = args.get("reference") or args.get("ref_id")
        result_id = args.get("result_id")
        if isinstance(ref_id, str) and ref_id:
            args = {"reference": ref_id}
        elif isinstance(result_id, str) and result_id:
            args = {"result_id": result_id}
        else:
            raise ActionValidationError("read_previous_result requiere reference.")
        for key in ("requirement_id", "evidence_id", "evaluation_id"):
            value = args.get(key)
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise ActionValidationError(f"{key} debe ser texto no vacío.")
                args[key] = value
    elif action == "respond":
        answer = args.get("answer")
        refs = args.get("references", [])
        questions = args.get("pending_questions", [])
        if not isinstance(answer, str) or not answer.strip():
            raise ActionValidationError("respond requiere answer.")
        if not isinstance(refs, list) or any(
            not isinstance(x, (dict, str)) for x in refs
        ):
            raise ActionValidationError(
                "references debe ser una lista de IDs conversacionales."
            )
        if not isinstance(questions, list) or any(
            not isinstance(x, str) for x in questions
        ):
            raise ActionValidationError(
                "pending_questions debe ser una lista de textos."
            )
        recs = args.get("recommended_refs", [])
        if not isinstance(recs, list) or any(
            not isinstance(x, str) or not x.startswith("C") for x in recs
        ):
            raise ActionValidationError("recommended_refs debe contener IDs C...")
        args = {
            "answer": answer.strip(),
            "references": refs,
            "pending_questions": questions,
            "recommended_refs": recs,
        }
    else:
        if args:
            raise ActionValidationError(f"{action} no acepta argumentos.")
        args = {}
    return {"action": action, "arguments": args}
