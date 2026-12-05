#!/usr/bin/env python3
"""Adaptador conservador de anotaciones Astra para comparación EXP-001-LITE."""
from __future__ import annotations

import argparse
import csv
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
import unicodedata

FIELDS = {
    'total_budget', 'topic_budget', 'min_grant', 'max_grant', 'expected_grants',
    'funding_model', 'project_duration', 'eligible_countries',
    'eligible_entity_types', 'entity_size_requirements',
}
NEGATIVE = {'not_stated', 'not_found', 'insufficient_evidence', 'not_applicable', 'not_assessed'}
MONEY = {'total_budget', 'topic_budget', 'min_grant', 'max_grant'}
LIST_FIELDS = {'eligible_countries', 'eligible_entity_types'}
NUM = re.compile(r'(?<![\w])(?:\d{1,3}(?:[ .\u00a0]\d{3})+|\d+)(?:[,.]\d+)?')


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def unpack(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            pass
    return value


def clean(value):
    return ' '.join(unicodedata.normalize('NFC', str(value)).split())


def decimal_number(text):
    text = text.replace('\u00a0', '').replace(' ', '')
    if ',' in text and '.' in text:
        text = text.replace('.', '').replace(',', '.') if text.rfind(',') > text.rfind('.') else text.replace(',', '')
    elif ',' in text:
        text = text.replace(',', '.')
    try:
        value = Decimal(text).normalize()
        return format(value, 'f')
    except InvalidOperation:
        return None


def normalize(field, value, row):
    raw = unpack(value)
    if raw is None:
        raw = []
    values = raw if isinstance(raw, list) else [raw]
    texts = [clean(v) for v in values if v is not None and clean(v)]
    details = []
    if field in MONEY:
        for text in texts:
            nums = [decimal_number(m.group()) for m in NUM.finditer(text)]
            nums = [n for n in nums if n is not None]
            currency = row.get('candidate_currency') or ('EUR' if re.search(r'\bEUR\b|€|\bEURO', text, re.I) else None)
            scope = row.get('candidate_scope')
            details.append({'text': text, 'amounts': nums, 'currency': currency,
                'concept': field, 'scope': scope, 'operator': row.get('candidate_operator'),
                'year': (re.findall(r'\b20\d{2}\b', text)),
                'conditions': row.get('candidate_conditions'),
                'ambiguous_scope': len(nums) > 1 or scope is None})
        usable = bool(details) and all(d['amounts'] for d in details)
        return {'value': details or None, 'transformation': 'Decimal numérico y moneda explícita; ámbito no inferido',
            'comparability': 'normalized_comparable' if usable and all(not d['ambiguous_scope'] for d in details) else ('partially_comparable' if usable else 'semantic_adjudication_required'),
            'limitations': ['No se suman años ni ámbitos', 'Presupuesto orientativo no equivale a límite vinculante']}
    if field == 'expected_grants':
        details = []
        for text in texts:
            nums = [decimal_number(m.group()) for m in NUM.finditer(text)]
            nums = [n for n in nums if n is not None]
            details.append({'text': text, 'numbers': nums,
                'operator': row.get('candidate_operator') or ('approximate' if re.search(r'about|approximately|around|aprox', text, re.I) else None),
                'conditions': row.get('candidate_conditions')})
        return {'value': details or None, 'transformation': 'Extracción de numerales; rango/condición conservados en texto',
            'comparability': 'normalized_comparable' if details and all(len(d['numbers']) == 1 for d in details) else 'partially_comparable',
            'limitations': ['Un numeral en texto no prueba por sí solo número de ayudas']}
    if field == 'funding_model':
        cats = []
        for text in texts:
            low = text.casefold()
            cat = 'lump_sum' if ('lump sum' in low or 'suma global' in low) else None
            cats.append({'text': text, 'category': cat})
        same = bool(cats) and all(x['category'] == 'lump_sum' for x in cats)
        return {'value': cats or None, 'transformation': 'Equivalencia léxica inequívoca de lump sum',
            'comparability': 'normalized_comparable' if same else ('semantic_adjudication_required' if cats else 'not_evaluable'),
            'limitations': ['Otros modelos se dejan sin equivalencia']}
    if field == 'project_duration':
        units = []
        for text in texts:
            unit = 'months' if re.search(r'\bmonths?\b|\bmes(?:es)?\b', text, re.I) else ('years' if re.search(r'\byears?\b|\baños?\b', text, re.I) else None)
            units.append({'text': text, 'values': [n for n in (decimal_number(m.group()) for m in NUM.finditer(text)) if n],
                'unit': unit, 'operator': row.get('candidate_operator'), 'conditions': row.get('candidate_conditions')})
        ok = bool(units) and all(x['values'] and x['unit'] for x in units)
        return {'value': units or None, 'transformation': 'Valor, unidad y operador disponibles conservados',
            'comparability': 'normalized_comparable' if ok else ('partially_comparable' if units else 'not_evaluable'),
            'limitations': ['No se infiere carácter obligatorio/orientativo si no está anotado']}
    if field in LIST_FIELDS:
        normalized = sorted({clean(v).casefold() for v in values if v is not None and clean(v)})
        simple = bool(normalized) and not any(re.search(r'\b(except|unless|excepto|salvo|if|whereas)\b', x) for x in normalized)
        return {'value': normalized or None, 'transformation': 'Normalización Unicode, espacios y minúsculas; no se aplica ontología',
            'comparability': 'normalized_comparable' if simple else ('semantic_adjudication_required' if normalized else 'not_evaluable'),
            'limitations': ['Excepciones y categorías jurídicas requieren adjudicación']}
    if field == 'entity_size_requirements':
        return {'value': texts or None, 'transformation': 'Texto y condiciones conservados sin equivalencia semántica',
            'comparability': 'semantic_adjudication_required' if texts else 'not_evaluable',
            'limitations': ['Operadores, ámbito y condiciones no se colapsan']}
    return {'value': texts or None, 'transformation': 'Sin transformación', 'comparability': 'not_evaluable', 'limitations': []}


def adapt(row):
    status = row.get('original_annotation_status')
    val = normalize(row.get('current_field_id'), row.get('candidate_value'), row)
    state = row.get('candidate_state')
    if status in NEGATIVE or state in NEGATIVE:
        comp = 'negative_reference_uncertain' if status == 'not_stated' else ('not_evaluable' if status in {'not_assessed', 'not_applicable'} else 'semantic_adjudication_required')
        val['comparability'] = comp
    elif not val['value']:
        val['comparability'] = 'not_evaluable'
    elif row.get('catalog_compatibility') in {'partial', 'incompatible', 'undetermined'}:
        val['comparability'] = 'semantic_adjudication_required'
    return {'schema_version':'lite-normalized-reference-v1','annotation_id':row.get('annotation_id'),
        'call_id':row.get('call_id'),'field_id':row.get('current_field_id'),
        'original_value':row.get('original_value'),'original_structured_value':row.get('original_structured_value'),
        'original_state':status,'candidate_state':state,'original_evidence_ids':row.get('original_evidence_ids',[]),
        'evidence_applicabilities_original':row.get('evidence_applicabilities_original',[]),
        'normalized_candidate':val['value'],'transformation':val['transformation'],
        'comparability':val['comparability'],'limitations':val['limitations'],
        'fit_for_comparison':val['comparability'] in {'directly_comparable','normalized_comparable','partially_comparable'},
        'field_compatibility':row.get('catalog_compatibility')}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--silver',type=Path,default=Path('reports/exp-001-lite/silver_standard.jsonl'))
    p.add_argument('--sample',type=Path,default=Path('reports/exp-001-lite/sample.jsonl'))
    p.add_argument('--output',type=Path,default=Path('reports/exp-001-lite'))
    a=p.parse_args(); sample={x['annotation_id'] for x in read_jsonl(a.sample) if x.get('sample_role')=='primary'}
    rows=[adapt(x) for x in read_jsonl(a.silver) if x.get('annotation_id') in sample]
    a.output.mkdir(parents=True,exist_ok=True)
    (a.output/'normalized_reference.jsonl').write_text(''.join(json.dumps(x,ensure_ascii=False,sort_keys=True)+'\n' for x in rows),encoding='utf-8')
    with (a.output/'reference_comparability.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=['annotation_id','call_id','field_id','original_state','comparability','fit_for_comparison','field_compatibility']);w.writeheader();w.writerows([{k:r.get(k) for k in w.fieldnames} for r in rows])
    summary={k:sum(r['comparability']==k for r in rows) for k in sorted({r['comparability'] for r in rows})}
    by_field={field:{k:sum(r['field_id']==field and r['comparability']==k for r in rows) for k in summary} for field in sorted({r['field_id'] for r in rows})}
    print(json.dumps({'rows':len(rows),'comparability':summary,'by_field':by_field},ensure_ascii=False,indent=2))

if __name__=='__main__': main()
