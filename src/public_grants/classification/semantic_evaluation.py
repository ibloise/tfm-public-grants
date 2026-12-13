"""Contratos y cálculo determinista para la evaluación semántica experimental."""

from __future__ import annotations

import hashlib
import json
from typing import Any

OPEN_FIELDS = ("summary", "topics", "sectors", "activities", "target_entities", "geographic_scope")
CATEGORIES = ("correcto", "parcialmente_correcto", "incorrecto", "indeterminado")
RELATIONS = ("equivalent", "candidate_more_informative", "candidate_less_informative", "partial_overlap", "different", "not_assessable")
ERROR_TYPES = ("omission", "unsupported_claim", "wrong_applicability", "contradiction", "role_confusion", "field_mismatch", "unjustified_abstention", "instruction_failure")
SCORES = {"correcto": 1.0, "parcialmente_correcto": 0.5, "incorrecto": 0.0, "indeterminado": None}
SCHEMA_VERSION = "semantic-judge-v1"

JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["judgments"],
    "properties": {"judgments": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["field", "rating", "reference_relation", "error_types", "reference_issue", "justification", "evidence_chunk_ids"],
        "properties": {
            "field": {"type": "string", "enum": list(OPEN_FIELDS)},
            "rating": {"type": "string", "enum": list(CATEGORIES)},
            "reference_relation": {"type": "string", "enum": list(RELATIONS)},
            "error_types": {"type": "array", "items": {"type": "string", "enum": list(ERROR_TYPES)}},
            "reference_issue": {"type": "boolean"}, "justification": {"type": "string"},
            "evidence_chunk_ids": {"type": "array", "items": {"type": "string"}}
        }
    }}}
}

FIELD_DEFINITIONS = {
    "summary": "resumen corto",
    "topics": "temas",
    "sectors": "sectores",
    "activities": "proyectos/actividades que financia",
    "target_entities": "organizaciones potenciales",
    "geographic_scope": "ámbitos indicados",
}

SYSTEM_PROMPT = """Evalúas caracterizaciones de convocatorias públicas con evidencia documental congelada. No uses conocimiento externo ni herramientas. El contexto proporcionado es la única evidencia admisible. Emite un juicio independiente para cada campo solicitado; no permitas que la valoración de uno condicione los demás.

Valora fundamentación documental, aplicabilidad a esta convocatoria concreta y completitud útil para búsqueda. Distingue información específica del topic, condiciones generales aplicables, otros topics, ejemplos ilustrativos y documentación transversal de aplicabilidad incierta. Un texto literal puede ser inaplicable si pertenece a otro topic. Distingue solicitantes, beneficiarios directos, destinatarios finales y colaboradores. Acepta equivalencias, idiomas y granularidades distintas; no exijas copiar la referencia. La referencia ayuda a comparar, pero no es verdad absoluta: contrasta discrepancias con el contexto y marca reference_issue si parece incorrecta. Información adicional válida no se penaliza. Abstención vacía justificada es correcto; abstención con evidencia relevante es omisión. Si faltan evidencias para juzgar, usa indeterminado. No inventes chunk IDs.

Rating: correcto (aplicable, sustentado y suficiente); parcialmente_correcto (útil con errores u omisiones relevantes); incorrecto (predominantemente no sustentado, inaplicable o incumple); indeterminado (no valorable con fiabilidad). Incluye relación semántica candidato-referencia separada del rating contextual. Errores permitidos: omission, unsupported_claim, wrong_applicability, contradiction, role_confusion, field_mismatch, unjustified_abstention, instruction_failure. Justificación breve y específica."""


def fingerprint(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def validate_judgments(payload: dict[str, Any], requested_fields: list[str], valid_chunk_ids: set[str]) -> list[dict[str, Any]]:
    judgments = payload.get("judgments") if isinstance(payload, dict) else None
    if not isinstance(judgments, list):
        raise ValueError("El resultado debe contener judgments como lista.")
    by_field = {}
    for row in judgments:
        if not isinstance(row, dict) or row.get("field") in by_field:
            raise ValueError("Juicio inválido o campo duplicado.")
        if row.get("field") not in OPEN_FIELDS or row.get("rating") not in CATEGORIES or row.get("reference_relation") not in RELATIONS:
            raise ValueError("Campo, rating o relación fuera del contrato.")
        if not set(row.get("error_types", [])) <= set(ERROR_TYPES):
            raise ValueError("Tipología de error fuera del contrato.")
        if len(row.get("error_types", [])) != len(set(row.get("error_types", []))):
            raise ValueError("Tipologías de error duplicadas.")
        if len(row.get("evidence_chunk_ids", [])) != len(set(row.get("evidence_chunk_ids", []))):
            raise ValueError("Identificadores de evidencia duplicados.")
        if not set(row.get("evidence_chunk_ids", [])) <= valid_chunk_ids:
            raise ValueError("El juez citó chunks que no recibió.")
        row["score"] = SCORES[row["rating"]]
        by_field[row["field"]] = row
    if set(by_field) != set(requested_fields):
        raise ValueError(f"Campos devueltos {sorted(by_field)} distintos de solicitados {sorted(requested_fields)}.")
    return [by_field[field] for field in requested_fields]


def judge_messages(*, identifier: str, title: str, context: dict, reference: dict, candidate: dict, fields: list[str]) -> list[dict[str, str]]:
    docs = []
    for chunk in context.get("documents", []):
        loc = chunk.get("locator") or {}
        docs.append({"chunk_id": chunk["chunk_id"], "text": chunk.get("text", ""), "sections": chunk.get("sections", []), "locator": loc})
    user = {"grant_identifier": identifier, "grant_title": title, "field_definitions": {f: FIELD_DEFINITIONS[f] for f in fields}, "documentary_context": {"metadata": context.get("metadata", {}), "chunks": docs}, "reference_values": {f: reference.get(f) for f in fields}, "candidate_values": {f: candidate.get(f) for f in fields}, "requested_fields": fields}
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]
