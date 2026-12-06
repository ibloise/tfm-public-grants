"""Exportación compacta y legible de evaluaciones AGENT-003."""
from __future__ import annotations
import csv,json,zipfile
from pathlib import Path
from .persistence import Agent003Store
from ..agent002.persistence import EvaluationStore

def export_assessment(assessment_id,*,output='reports/agent-003',agent002_output='reports/agent-002',destination=None):
    store=Agent003Store(output);row=store.assessment(assessment_id)
    if not row:raise KeyError(f'No existe assessment {assessment_id}')
    a2=EvaluationStore(agent002_output);evidences={x['evidence_id']:x for x in a2.evidences(row['evaluation_id'])}
    folder=store.assessment_path(assessment_id)/'export';folder.mkdir(parents=True,exist_ok=True)
    _csv(folder/'requirements.csv',row.get('requirements',[]),'requirement')
    _csv(folder/'verification.csv',row.get('requirements',[]),'verification')
    _csv(folder/'eligibility.csv',row.get('requirements',[]),'outcome')
    (folder/'applicant.json').write_text(json.dumps(row.get('applicant_profile'),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    ids=list(dict.fromkeys(eid for item in row.get('requirements',[]) for eid in item.get('requirement',{}).get('evidence_ids',[])))
    (folder/'evidence.jsonl').write_text(''.join(json.dumps({'evidence_id':eid,'text':evidences.get(eid,{}).get('text'),
        'context_text':evidences.get(eid,{}).get('context_text'),'locator':evidences.get(eid,{}).get('locator')},ensure_ascii=False)+'\n' for eid in ids),encoding='utf-8')
    technical=[v.get('technical',{}) for v in row.get('requirements',[])]
    technical += [v.get('verification',{}).get('technical',{}) for v in row.get('requirements',[])]
    (folder/'metrics.json').write_text(json.dumps({'requirements':len(row.get('requirements',[])),
        'verified':sum(bool(x.get('verification',{}).get('policy_accepted')) for x in row.get('requirements',[])),
        'technical_errors':sum(x.get('outcome',{}).get('technical_status')=='error' for x in row.get('requirements',[])),
        'input_tokens':sum(x.get('input_tokens') or 0 for x in technical),
        'output_tokens':sum(x.get('output_tokens') or 0 for x in technical),
        'latency_ms':round(sum(x.get('latency_ms') or 0 for x in technical),2),
        'incidents':[x.get('outcome',{}).get('justification') for x in row.get('requirements',[])
            if x.get('outcome',{}).get('technical_status')=='error']},ensure_ascii=False,indent=2)+'\n')
    report=['# Evaluación de elegibilidad','',f"Convocatoria: {row.get('call',{}).get('title') or row.get('call',{}).get('identifier')}",
        f"Estado: **{row.get('conclusion',{}).get('status','en curso')}**",'',row.get('conclusion',{}).get('qualification',''),'',
        '## Perfil del solicitante','',json.dumps(row.get('applicant_profile'),ensure_ascii=False,indent=2),'','## Requisitos','']
    for item in row.get('requirements',[]):
        req=item.get('requirement',{});ver=item.get('verification') or {};out=item.get('outcome') or {}
        report += [f"### {req.get('id')} · {req.get('statement')}",f"Verificación: {ver.get('global_status','pendiente')} · Cumplimiento: {out.get('status','pendiente')}",
            out.get('justification',''), '']
    report += ['## Limitaciones documentales','', 'La conclusión se condiciona a los requisitos identificados por la investigación AGENT-002 y no demuestra exhaustividad.']
    (folder/'REPORT.md').write_text('\n'.join(report)+'\n',encoding='utf-8')
    dest=Path(destination) if destination else folder/'AGENT-003-review.zip';dest.parent.mkdir(parents=True,exist_ok=True)
    tmp=dest.with_suffix(dest.suffix+'.tmp')
    with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
        for name in ('REPORT.md','requirements.csv','verification.csv','eligibility.csv','applicant.json','evidence.jsonl','metrics.json'):
            z.write(folder/name,name)
    tmp.replace(dest);return dest

def _csv(path,items,key):
    columns=['requirement_id','statement','obligation','conditions','exceptions','evidence_ids','status','justification']
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns);w.writeheader()
        for item in items:
            req=item.get('requirement',{});value=item.get(key) or {}
            w.writerow({'requirement_id':req.get('id'),'statement':req.get('statement'),'obligation':req.get('obligation'),
                'conditions':' | '.join(req.get('conditions',[])),'exceptions':' | '.join(req.get('exceptions',[])),
                'evidence_ids':' | '.join(req.get('evidence_ids',[])),'status':value.get('global_status') or value.get('status'),
                'justification':value.get('explanation') or value.get('justification')})
