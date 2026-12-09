"""Clasificación determinista del ámbito de aplicación de secciones documentales."""
from __future__ import annotations

import re

POLICY_VERSION='call-section-applicability-v1'
_CALL_KEY=re.compile(r'(?<![A-Z0-9])([A-Z][A-Z0-9]{2,})-(\d{2})(?:-[A-Z0-9]+)*(?![A-Z0-9])',re.IGNORECASE)
_GENERAL=re.compile(r'\b(general conditions?|general provisions?|general requirements?|general annex(?:es)?|'
    r'common rules?|conditions applicable to all calls|applicable to all topics|'
    r'condiciones generales|disposiciones generales|requisitos generales|anexos generales|'
    r'normas comunes|aplicables a todas las convocatorias|aplicables a todos los temas)\b',re.IGNORECASE)


def classify_call_applicability(identifier,section_hierarchy=None,locator=None):
    """Devuelve target_call, general_conditions, other_call o unknown con su fundamento."""
    hierarchy=' > '.join(str(item) for item in (section_hierarchy or []) if item)
    context=(locator or {}).get('context_text','') if isinstance(locator,dict) else ''
    target_keys=_call_keys(identifier)
    hierarchy_keys=_call_keys(hierarchy)
    context_keys=_call_keys(context)
    if target_keys and target_keys.intersection(hierarchy_keys):
        return _classification('target_call','target_identifier_in_section_hierarchy',True)
    if hierarchy_keys:
        return _classification('other_call','different_call_identifier_in_section_hierarchy',False)
    if _GENERAL.search(hierarchy):
        return _classification('general_conditions','general_scope_in_section_hierarchy',True)
    if target_keys and target_keys.intersection(context_keys):
        return _classification('target_call','target_identifier_in_context',True)
    if context_keys:
        return _classification('other_call','different_call_identifier_in_context',False)
    if _GENERAL.search(context):
        return _classification('general_conditions','general_scope_in_context',True)
    return _classification('unknown','no_explicit_call_scope_in_section_or_context',None)


def _classification(name,basis,directly_applicable):
    return {'classification':name,'basis':basis,'directly_applicable':directly_applicable}


def _call_keys(value):
    if not value:return set()
    return {f'{match.group(1).upper()}-{match.group(2)}' for match in _CALL_KEY.finditer(str(value))}
