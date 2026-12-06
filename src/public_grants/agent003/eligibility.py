"""Política determinista de consolidación; no interpreta texto jurídico."""
from __future__ import annotations

def consolidate(rows, *, coverage_open=False):
    blockers=[]; unresolved=[]
    for row in rows:
        requirement=row.get('requirement',{}); outcome=row.get('outcome',{})
        if requirement.get('obligation')!='mandatory': continue
        if outcome.get('status')=='not_met' and not outcome.get('unresolved_alternatives'):
            blockers.append(requirement.get('id'))
        elif outcome.get('status')=='not_applicable' and not outcome.get('condition_unresolved'):
            continue
        elif outcome.get('status')=='unknown' or outcome.get('status') is None or outcome.get('condition_unresolved'):
            unresolved.append(requirement.get('id'))
        elif outcome.get('status')!='met': unresolved.append(requirement.get('id'))
    if blockers:return {'status':'not_eligible','blocking_requirement_ids':blockers,'open_requirement_ids':unresolved,
        'qualification':'Existe al menos un incumplimiento de requisito obligatorio aplicable en los datos evaluados.'}
    if unresolved or coverage_open:
        return {'status':'indeterminate','blocking_requirement_ids':[],'open_requirement_ids':unresolved,
            'qualification':'La evaluación es indeterminada: faltan datos, verificación o cobertura documental.'}
    return {'status':'eligible','blocking_requirement_ids':[],'open_requirement_ids':[],
        'qualification':'Cumple los requisitos obligatorios identificados y evaluados, condicionado a la documentación y al perfil suministrados.'}
