"""Consolidación conservadora de resultados estructurados del evaluador."""

from __future__ import annotations


def consolidate(
    rows,
    *,
    coverage_open=False,
    scope="eligibility",
    inventory_sufficient=True,
    contradictions=None,
):
    blockers = []
    unresolved = []
    potential_requirements = 0
    contradictions = list(contradictions or [])
    if scope != "eligibility":
        return {
            "status": "indeterminate",
            "blocking_requirement_ids": [],
            "open_requirement_ids": [],
            "qualification": "La investigación es focalizada y no permite concluir elegibilidad global.",
        }
    for row in rows:
        req = row.get("requirement", {})
        out = row.get("outcome") or {}
        obligation = req.get("obligation", "unknown")
        outcome = out.get("status")
        applicability = out.get("applicability", "unknown")
        condition = out.get("condition_status")
        # Optional requirements cannot deny eligibility. Their unresolved status is still
        # visible in the requirement table, but does not affect the legal minimum.
        if obligation == "optional":
            continue
        potential_requirements += 1
        if obligation == "unknown":
            unresolved.append(req.get("id"))
            continue
        if obligation not in {"mandatory", "conditional"}:
            unresolved.append(req.get("id"))
            continue
        if out.get("technical_status") == "error" or not row.get(
            "verification", {}
        ).get("policy_accepted"):
            unresolved.append(req.get("id"))
            continue
        if applicability == "not_applicable" or outcome == "not_applicable":
            continue
        if applicability != "applicable":
            if obligation == "mandatory" and applicability == "unknown":
                unresolved.append(req.get("id"))
            elif obligation in {"conditional", "unknown"}:
                unresolved.append(req.get("id"))
            continue
        if obligation == "conditional" and condition != "satisfied":
            if condition == "not_satisfied":
                continue
            unresolved.append(req.get("id"))
            continue
        if (
            out.get("condition_unresolved")
            or out.get("unresolved_alternatives")
            or out.get("exceptions_unresolved")
        ):
            unresolved.append(req.get("id"))
            continue
        if outcome == "not_met":
            blockers.append(req.get("id"))
        elif outcome != "met":
            unresolved.append(req.get("id"))
    if contradictions:
        return {
            "status": "indeterminate",
            "blocking_requirement_ids": [],
            "open_requirement_ids": list(dict.fromkeys(unresolved)),
            "qualification": "La evaluación es indeterminada porque existen contradicciones documentales relevantes pendientes de resolución.",
        }
    if blockers:
        return {
            "status": "not_eligible",
            "blocking_requirement_ids": blockers,
            "open_requirement_ids": list(dict.fromkeys(unresolved)),
            "qualification": "Existe al menos un incumplimiento confirmado de un requisito obligatorio aplicable, sin alternativas o excepciones pendientes.",
        }
    if (
        unresolved
        or contradictions
        or coverage_open
        or not inventory_sufficient
        or not rows
        or potential_requirements == 0
    ):
        return {
            "status": "indeterminate",
            "blocking_requirement_ids": [],
            "open_requirement_ids": list(dict.fromkeys(unresolved)),
            "qualification": "La elegibilidad es indeterminada: quedan requisitos, condiciones, contradicciones o cobertura documental pendientes.",
        }
    return {
        "status": "eligible",
        "blocking_requirement_ids": [],
        "open_requirement_ids": [],
        "qualification": "Cumple los requisitos obligatorios aplicables identificados y evaluados; conclusión condicionada a la documentación y al perfil suministrados.",
    }
