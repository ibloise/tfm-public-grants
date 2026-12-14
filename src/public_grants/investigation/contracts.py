"""Contratos mínimos para las acciones y resultados del evaluador."""

from __future__ import annotations

ACTION_NAMES = (
    "list_documents",
    "search_evidence",
    "read_document",
    "read_evidence",
    "expand_evidence",
    "read_memory",
    "update_memory",
    "finish_evaluation",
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
OBLIGATIONS = {"mandatory", "optional", "conditional", "unknown"}


class ActionValidationError(ValueError):
    pass


def validate_action(value, allowed_actions=None):
    if not isinstance(value, dict):
        raise ActionValidationError("La acción debe ser un objeto JSON.")
    if value.get("action") not in ACTION_NAMES:
        raise ActionValidationError("Acción desconocida.")
    arguments = value.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ActionValidationError("arguments debe ser un objeto.")
    action = value["action"]
    if allowed_actions is not None and action not in allowed_actions:
        raise ActionValidationError(f"{action} no está disponible en la fase actual.")
    if action == "list_documents":
        offset = arguments.get("offset", 0)
        limit = arguments.get("limit", 10)
        if (not isinstance(offset, int) or isinstance(offset, bool) or offset < 0
                or not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 30):
            raise ActionValidationError("Paginación inválida para list_documents.")
        arguments = {"offset": offset, "limit": limit}
    elif action == "search_evidence":
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ActionValidationError("search_evidence requiere query.")
        top_k = arguments.get("top_k", 5)
        if not isinstance(top_k, int) or isinstance(top_k, bool) or not 1 <= top_k <= 8:
            raise ActionValidationError("top_k debe estar entre 1 y 8.")
        document_ids = arguments.get("document_ids")
        # Es un filtro opcional: [] representa ausencia de acotación.
        # Los elementos de una lista no vacía siguen validándose estrictamente.
        if document_ids == []:
            document_ids = None
        if document_ids is not None and (
            not isinstance(document_ids, list)
            or len(document_ids) > 20
            or any(not isinstance(item, str) or not item.strip() for item in document_ids)
        ):
            raise ActionValidationError("document_ids debe ser una lista de IDs documentales no vacía.")
        arguments = {"query": query.strip(), "top_k": top_k}
        if document_ids is not None:
            arguments["document_ids"] = list(dict.fromkeys(item.strip() for item in document_ids))
    elif action == "read_document":
        document_id = arguments.get("document_id")
        offset = arguments.get("offset", 0)
        limit = arguments.get("limit", 5)
        page_start = arguments.get("page_start")
        page_end = arguments.get("page_end")
        if not isinstance(document_id, str) or not document_id.strip():
            raise ActionValidationError("read_document requiere document_id.")
        if (not isinstance(offset, int) or isinstance(offset, bool) or offset < 0
                or not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20):
            raise ActionValidationError("Paginación inválida para read_document.")
        for field, page in (("page_start", page_start), ("page_end", page_end)):
            if page is not None and (not isinstance(page, int) or isinstance(page, bool) or page < 1):
                raise ActionValidationError(f"{field} debe ser un entero positivo.")
        if page_start is not None and page_end is not None and page_end < page_start:
            raise ActionValidationError("page_end no puede ser anterior a page_start.")
        arguments = {"document_id": document_id.strip(), "offset": offset, "limit": limit}
        if page_start is not None:
            arguments["page_start"] = page_start
        if page_end is not None:
            arguments["page_end"] = page_end
    elif action == "read_evidence":
        ids = arguments.get("evidence_ids")
        if (
            not isinstance(ids, list)
            or not ids
            or any(not isinstance(x, str) or not x for x in ids)
        ):
            raise ActionValidationError(
                "read_evidence requiere una lista evidence_ids no vacía."
            )
        arguments = {"evidence_ids": list(dict.fromkeys(ids))}
    elif action == "expand_evidence":
        evidence_id = arguments.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id:
            raise ActionValidationError("expand_evidence requiere evidence_id.")
        arguments = {"evidence_id": evidence_id}
    elif action == "update_memory":
        changes = arguments.get("changes")
        if not isinstance(changes, dict):
            raise ActionValidationError("update_memory requiere changes como objeto.")
        arguments = {"changes": changes}
    elif action == "finish_evaluation":
        conclusion = arguments.get("conclusion")
        if not isinstance(conclusion, str) or not conclusion.strip():
            raise ActionValidationError("finish_evaluation requiere conclusion.")
        status = arguments.get("status", "completed")
        if status not in {"completed", "partial"}:
            raise ActionValidationError("status debe ser completed o partial.")
        if set(arguments) - {"conclusion", "status"}:
            raise ActionValidationError(
                "finish_evaluation solo acepta conclusion y status."
            )
        arguments = {"conclusion": conclusion.strip(), "status": status}
    elif action == "read_memory":
        ids = arguments.get("finding_ids")
        offset = arguments.get("offset", 0)
        limit = arguments.get("limit", 20)
        if ids is not None and (
            not isinstance(ids, list) or any(not isinstance(x, str) for x in ids)
        ):
            raise ActionValidationError("finding_ids debe ser una lista de IDs.")
        if (
            not isinstance(offset, int)
            or isinstance(offset, bool)
            or offset < 0
            or not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= 50
        ):
            raise ActionValidationError("Paginación inválida para read_memory.")
        arguments = {"finding_ids": ids, "offset": offset, "limit": limit}
    else:
        if arguments:
            raise ActionValidationError("La acción no acepta argumentos.")
        arguments = {}
    return {"action": action, "arguments": arguments}
