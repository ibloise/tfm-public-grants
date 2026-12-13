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
SCHEMA_VERSION = "semantic-judge-v2-full-context-completeness"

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

Valora fundamentación documental, aplicabilidad a esta convocatoria concreta y completitud suficiente para búsqueda y descubrimiento. No se busca extraer exhaustivamente todos los requisitos o conceptos subvencionables. No exijas enumerar todos los elementos de la referencia: acepta agrupaciones conceptuales razonables y resúmenes representativos. No penalices la ausencia de detalles secundarios si la respuesta identifica suficientemente la oportunidad; penaliza omisiones que afecten sustancialmente su identificación, recuperación o interpretación. Por ejemplo, una caracterización de ayudas al emprendimiento puede representar gastos de puesta en marcha, equipamiento, formación y asesoramiento sin enumerar gastos secundarios como notaría, seguros o cuotas.

Distingue información específica del topic, condiciones generales aplicables, otros topics, ejemplos ilustrativos y documentación transversal de aplicabilidad incierta. Un texto literal puede ser inaplicable si pertenece a otro topic. Distingue solicitantes, beneficiarios directos, destinatarios finales y colaboradores. Las categorías de entidades potencialmente solicitantes o beneficiarias son distintas de las modalidades de participación: la obligación de participar en consorcio no identifica por sí sola qué tipos de organizaciones pueden participar. No consideres incorrecta una referencia vacía de target_entities solo porque haya evidencia de consorcio.

Acepta equivalencias, idiomas y granularidades distintas. La referencia es auxiliar, no verdad absoluta: contrasta discrepancias con el contexto y marca reference_issue si parece incorrecta; no la modifiques. Acepta información adicional válida aunque no aparezca en Gold o Silver. Abstención ante ausencia de evidencia es correcto. Abstención ante evidencia relevante y aplicable es incorrecto o parcialmente_correcto según su efecto. Una afirmación material sin respaldo contextual es un error de fundamentación; información de otra convocatoria es un error de aplicabilidad. No uses indeterminado automáticamente ante afirmaciones no sustentadas; reserva indeterminado para ambigüedad real que impida valorar fiablemente. No inventes chunk IDs.

Rating: correcto (aplicable, sustentado y suficientemente representativo); parcialmente_correcto (útil con errores u omisiones sustanciales); incorrecto (predominantemente no sustentado, inaplicable o incumple); indeterminado (no valorable con fiabilidad). Incluye relación semántica candidato-referencia separada del rating contextual. Errores permitidos: omission, unsupported_claim, wrong_applicability, contradiction, role_confusion, field_mismatch, unjustified_abstention, instruction_failure. Justificación breve y específica."""


def fingerprint(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def validate_judgments(payload: dict[str, Any], requested_fields: list[str], valid_chunk_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(requested_fields, list) or not requested_fields or any(not isinstance(value, str) for value in requested_fields) or len(requested_fields) != len(set(requested_fields)):
        raise ValueError("La lista de campos solicitados debe ser no vacía, válida y sin duplicados.")
    if not set(requested_fields) <= set(OPEN_FIELDS):
        raise ValueError("Se solicitó un campo fuera del contrato semántico.")
    if not isinstance(payload, dict) or set(payload) != {"judgments"}:
        raise ValueError("La salida debe contener exclusivamente el atributo judgments.")
    judgments = payload["judgments"]
    if not isinstance(judgments, list):
        raise ValueError("judgments debe ser una lista.")
    required = {"field", "rating", "reference_relation", "error_types", "reference_issue", "justification", "evidence_chunk_ids"}
    by_field = {}
    for row in judgments:
        if not isinstance(row, dict) or set(row) != required:
            raise ValueError("El juicio debe incluir todos y únicamente los atributos obligatorios.")
        field = row["field"]
        if not isinstance(field, str) or field in by_field:
            raise ValueError("Campo de juicio inválido o duplicado.")
        if not isinstance(row["rating"], str) or row["rating"] not in CATEGORIES:
            raise ValueError("rating fuera del contrato.")
        if not isinstance(row["reference_relation"], str) or row["reference_relation"] not in RELATIONS:
            raise ValueError("reference_relation fuera del contrato.")
        if field not in OPEN_FIELDS:
            raise ValueError("Campo, rating o relación fuera del contrato.")
        if not isinstance(row["reference_issue"], bool):
            raise ValueError("reference_issue debe ser booleano.")
        if not isinstance(row["justification"], str) or not row["justification"].strip():
            raise ValueError("La justificación debe ser texto no vacío.")
        errors, evidence = row["error_types"], row["evidence_chunk_ids"]
        if not isinstance(errors, list) or any(not isinstance(value, str) for value in errors):
            raise ValueError("error_types debe ser una lista de textos.")
        if not set(errors) <= set(ERROR_TYPES) or len(errors) != len(set(errors)):
            raise ValueError("Tipologías de error inválidas o duplicadas.")
        if not isinstance(evidence, list) or any(not isinstance(value, str) for value in evidence):
            raise ValueError("evidence_chunk_ids debe ser una lista de textos.")
        if len(evidence) != len(set(evidence)) or not set(evidence) <= valid_chunk_ids:
            raise ValueError("Identificadores de evidencia duplicados o no suministrados.")
        clean = dict(row)
        clean["score"] = SCORES[clean["rating"]]
        by_field[field] = clean
    if set(by_field) != set(requested_fields):
        raise ValueError(f"Campos devueltos {sorted(by_field)} distintos de solicitados {sorted(requested_fields)}.")
    return [by_field[field] for field in requested_fields]


def judge_messages(*, identifier: str, title: str, context: dict, reference: dict, candidate: dict, fields: list[str]) -> list[dict[str, str]]:
    if not set(fields) <= set(OPEN_FIELDS) or len(fields) != len(set(fields)):
        raise ValueError("Los campos de judge_messages deben ser abiertos, únicos y solicitados.")
    # Pass through the frozen classifier context verbatim: provenance, page data,
    # source references and all chunk metadata are material to applicability.
    user = {"grant_identifier": identifier, "grant_title": title, "field_definitions": {f: FIELD_DEFINITIONS[f] for f in fields}, "documentary_context": context, "reference_values": {f: reference.get(f) for f in fields}, "candidate_values": {f: candidate.get(f) for f in fields}, "requested_fields": fields}
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]
