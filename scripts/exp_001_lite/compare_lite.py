#!/usr/bin/env python3
"""Compara resultados LITE con Astra sin adjudicar equivalencia semántica."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from public_grants.experiment_results import resolve_experiment_result


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def normalized(value):
    if isinstance(value,str):
        return ' '.join(unicodedata.normalize('NFC',value).split())
    if isinstance(value,list):
        return [normalized(item) for item in value]
    if isinstance(value,dict):
        return {key:normalized(item) for key,item in sorted(value.items())}
    return value


def simple_set_scores(reference, predicted):
    def values(value):
        if isinstance(value,dict) and isinstance(value.get('items'),list): value=value['items']
        if not isinstance(value,list): return None
        return {str(normalized(item)).casefold() for item in value}
    expected,actual=values(reference),values(predicted)
    if expected is None or actual is None: return None
    tp=len(expected&actual); precision=tp/len(actual) if actual else 0.0
    recall=tp/len(expected) if expected else 0.0
    f1=2*precision*recall/(precision+recall) if precision+recall else 0.0
    return {'precision':precision,'recall':recall,'f1':f1,'true_positive':tp,
        'false_positive':len(actual-expected),'false_negative':len(expected-actual)}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',required=True,choices=['qwen','ministral','luna'])
    parser.add_argument('--context',choices=['rag','oracle'],default='rag')
    parser.add_argument('--sample',type=Path,default=Path('reports/exp-001-lite/sample.jsonl'))
    parser.add_argument('--silver',type=Path,default=Path('reports/exp-001-lite/silver_standard.jsonl'))
    parser.add_argument('--normalized-reference',type=Path,default=Path('reports/exp-001-lite/normalized_reference.jsonl'))
    parser.add_argument('--runs',type=Path,default=Path('reports/exp-001-lite/runs/extract'))
    parser.add_argument('--output',type=Path,default=Path('reports/exp-001-lite/comparisons'))
    args=parser.parse_args(argv)
    sample=[row for row in rows(args.sample) if row.get('sample_role')=='primary'
        and (args.context!='oracle' or row.get('subsamples',{}).get('oracle_context'))]
    silver={(row['call_id'],row['current_field_id']):row for row in rows(args.silver)}
    normalized={(row['call_id'],row['field_id']):row for row in rows(args.normalized_reference)} if args.normalized_reference.exists() else {}
    result=[]
    for row in sample:
        reference=silver.get((row['call_id'],row['field_id']))
        adapted=normalized.get((row['call_id'],row['field_id']),{})
        run_dir=args.runs/row['sample_id']
        files=list(run_dir.glob(f'{args.context}-{args.model}-*.json'))
        resolution=resolve_experiment_result(files,context=args.context,
            expected={'sample_id':row['sample_id'],'field_id':row['field_id']})
        model_run=resolution.record if resolution.status=='resolved' else resolution.record
        extraction=(model_run.get('outputs') or [{}])[0] if model_run else {}
        validation=extraction.get('validation') or {}
        parsed=validation.get('parsed') or {}
        predicted=next((item for item in parsed.get('fields',[]) if item.get('field')==row['field_id']),None)
        reasons=[]
        if reference is None:
            status='reference_missing'
        elif resolution.status=='identity_conflict':
            status='result_identity_conflict'
            reasons.append('Existen respuestas terminales incompatibles; no se seleccionó ninguna.')
        elif not model_run or not resolution.has_response:
            if model_run and model_run.get('status') in {'failed','error_recoverable','error_definitive'}:
                status='provider_error'
                reasons.append('El proveedor no generó respuesta; no es una extracción del modelo.')
            else:
                status='not_executed'
        elif model_run.get('status')=='failed':
            status='provider_error'
            reasons.append('Fallo operativo del proveedor; no es una respuesta de extracción.')
        elif not validation.get('valid') or predicted is None:
            status='invalid_response'
            reasons.append('La respuesta no superó validación; se conserva en el denominador técnico.')
        elif adapted.get('comparability')=='negative_reference_uncertain':
            if predicted.get('status')=='extracted': status='positive_value_vs_not_stated_review'
            elif predicted.get('status') in {'not_found','insufficient_evidence'}: status='abstention_vs_not_stated_review'
            else: status='negative_behavior_review'
            reasons.append('not_stated no demuestra ausencia y no se equipara a not_found.')
        elif adapted.get('original_state')=='not_assessed' or adapted.get('comparability')=='not_evaluable':
            status='reference_not_evaluable'
            reasons.append('Astra no evaluó el caso o la referencia carece de valor comparable.')
        elif canonical(predicted.get('value'))==canonical(reference.get('candidate_value')):
            status='exact_agreement'
        elif canonical(normalized(predicted.get('value')))==canonical(normalized(reference.get('candidate_value'))):
            status='normalized_agreement'
        elif adapted.get('comparability') in {'normalized_comparable','directly_comparable'}:
            scores=simple_set_scores(reference.get('candidate_value'),predicted.get('value'))
            if scores and scores['f1']>0 and scores['f1']<1: status='partial_agreement'
            else: status='discordance'
        else:
            status='semantic_review_pending'
            reasons.append('Los valores no coinciden literalmente; no se fuerza una discordancia semántica.')
        set_scores=simple_set_scores(reference.get('candidate_value') if reference else None,
            predicted.get('value') if predicted else None)
        result.append({'schema_version':'lite-comparison-row-v1','sample_id':row['sample_id'],
            'call_id':row['call_id'],'field_id':row['field_id'],'model':args.model,
            'context':args.context,'comparison_status':status,'reference_state_original':
            reference.get('original_annotation_status') if reference else None,
            'reference_comparability':adapted.get('comparability'),
            'reference_fit_for_comparison':adapted.get('fit_for_comparison'),
            'reference_candidate_state':reference.get('candidate_state') if reference else None,
            'reference_value':reference.get('candidate_value') if reference else None,
            'predicted_state':predicted.get('status') if predicted else None,
            'predicted_value':predicted.get('value') if predicted else None,
            'set_metrics':set_scores,'reasons':reasons,
            'predicted_evidence_ids':predicted.get('evidence_ids',[]) if predicted else [],
            'bundle_fingerprint':model_run.get('bundle_fingerprint') if model_run else None,
            'execution_fingerprint':model_run.get('execution_fingerprint') if model_run else None,
            'result_identity_status':resolution.status,
            'candidate_artifacts':list(resolution.candidates) if resolution.status=='identity_conflict' else []})
    args.output.mkdir(parents=True,exist_ok=True)
    target=args.output/f'{args.context}-{args.model}.jsonl'
    target.write_text(''.join(json.dumps(item,ensure_ascii=False,sort_keys=True)+'\n' for item in result),encoding='utf-8')
    counts={status:sum(item['comparison_status']==status for item in result)
        for status in sorted({item['comparison_status'] for item in result})}
    summary={'schema_version':'lite-comparison-summary-v1','model':args.model,'context':args.context,
        'rows':len(result),'statuses':counts,'metric':
        'Concordancia con Astra como referencia silver; no es exactitud frente a gold standard validado.'}
    summary_path=args.output/f'{args.context}-{args.model}-summary.json'
    summary_path.write_text(json.dumps(summary,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__': raise SystemExit(main())
