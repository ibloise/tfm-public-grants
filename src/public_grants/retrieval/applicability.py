"""Clasificación determinista del ámbito de aplicación de secciones documentales."""

from __future__ import annotations

import re

POLICY_VERSION = "call-section-applicability-v3-target-priority"
_CALL_KEY = re.compile(
    r"(?<![A-Z0-9])(?:HORIZON-[A-Z0-9]+-(?P<year>\d{4})-\d{2}-)?(?P<family>[A-Z][A-Z0-9]{2,})-(?P<number>\d{2})(?:-[A-Z0-9]+)*(?![A-Z0-9])",
    re.IGNORECASE,
)
_GENERAL = re.compile(
    r"\b(general conditions?|general provisions?|general requirements?|general annex(?:es)?|"
    r"common rules?|conditions applicable to all calls|applicable to all topics|"
    r"condiciones generales|disposiciones generales|requisitos generales|anexos generales|"
    r"normas comunes|aplicables a todas las convocatorias|aplicables a todos los temas)\b",
    re.IGNORECASE,
)


def classify_call_applicability(identifier, section_hierarchy=None, locator=None):
    """Devuelve target_call, general_conditions, other_call o unknown con su fundamento."""
    hierarchy = " > ".join(str(item) for item in (section_hierarchy or []) if item)
    context = (
        (locator or {}).get("context_text", "") if isinstance(locator, dict) else ""
    )
    target_keys = _call_keys(identifier)
    hierarchy_keys = _call_keys(hierarchy)
    context_keys = _call_keys(context)
    if _matches_target(target_keys, hierarchy_keys):
        return _classification(
            "target_call", "target_identifier_in_section_hierarchy", True
        )
    if hierarchy_keys:
        return _classification(
            "other_call", "different_call_identifier_in_section_hierarchy", False
        )
    if _GENERAL.search(hierarchy):
        return _classification(
            "general_conditions", "general_scope_in_section_hierarchy", True
        )
    if _matches_target(target_keys, context_keys):
        return _classification("target_call", "target_identifier_in_context", True)
    if context_keys:
        return _classification(
            "other_call", "different_call_identifier_in_context", False
        )
    if _GENERAL.search(context):
        return _classification("general_conditions", "general_scope_in_context", True)
    return _classification(
        "unknown", "no_explicit_call_scope_in_section_or_context", None
    )


def reserve_target_call_result(ranked_ids, target_ranked_ids, limit):
    """Keep the best target-call chunk in a bounded result when available."""
    ranked = list(dict.fromkeys(ranked_ids))
    selected = ranked[: max(0, limit)]
    target = next(iter(dict.fromkeys(target_ranked_ids)), None)
    if target is None or target in selected or limit <= 0:
        return selected, False
    if selected:
        selected[-1] = target
    else:
        selected.append(target)
    return selected, True


def filter_other_call_chunks(candidate_ids, applicability_by_chunk):
    """Keep target, general, and unknown chunks; exclude only other calls."""
    return [
        chunk_id for chunk_id in candidate_ids
        if (applicability_by_chunk.get(chunk_id) or {}).get("classification") != "other_call"
    ]


def _classification(name, basis, directly_applicable):
    return {
        "classification": name,
        "basis": basis,
        "directly_applicable": directly_applicable,
    }


def _call_keys(value) -> set[tuple[str, str | None]]:
    if not value:
        return set()
    return {
        (f"{match['family'].upper()}-{match['number']}", match["year"])
        for match in _CALL_KEY.finditer(str(value))
    }


def _matches_target(
    target_keys: set[tuple[str, str | None]],
    section_keys: set[tuple[str, str | None]],
) -> bool:
    return any(
        target == section
        and (not target_year or not section_year or target_year == section_year)
        for target, target_year in target_keys
        for section, section_year in section_keys
    )
