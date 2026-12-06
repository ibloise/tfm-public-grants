"""Exportaciones compactas para revisión documental humana."""
from __future__ import annotations
import csv,json,zipfile
from pathlib import Path


def export_evaluations(store,evaluation_ids,output_zip=None):
    ids=list(dict.fromkeys(evaluation_ids))
    if not ids:raise ValueError('Indique al menos una evaluación para exportar.')
    destination=Path(output_zip) if output_zip else store.root/'exports'/'agent-002-review.zip'
    destination.parent.mkdir(parents=True,exist_ok=True)
    files=[]
    for evaluation_id in ids:
        manifest=store.manifest(evaluation_id);result=store.result(evaluation_id) or {}
        base=store.path(evaluation_id);folder=base/'export'
        folder.mkdir(parents=True,exist_ok=True)
        evidence={item['evidence_id']:item for item in store.evidences(evaluation_id)}
        actions=store.actions(evaluation_id)
        _report(folder/'REPORT.md',manifest,result,evidence)
        _findings(folder/'findings.csv',result.get('findings',[]))
        _write_jsonl(folder/'evidence.jsonl',[{key:item.get(key) for key in (
            'evidence_id','text','context_text','section_hierarchy','locator','page_start','page_end',
            'chunk_ids','document_id','representation_type','representation_sha256',
            'document_references','occurrences')} for item in evidence.values()])
        _actions(folder/'actions.csv',actions)
        metrics=_metrics(manifest,result,actions,base/'logs')
        (folder/'metrics.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        files.extend((folder/name,evaluation_id+'/'+name) for name in
            ('REPORT.md','findings.csv','evidence.jsonl','actions.csv','metrics.json'))
    temp=destination.with_suffix(destination.suffix+'.tmp')
    try:
        with zipfile.ZipFile(temp,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for path,member in files:archive.write(path,member)
        temp.replace(destination)
    finally:
        if temp.exists():temp.unlink()
    return destination


def _report(path,manifest,result,evidence):
    call=manifest.get('call',{});lines=['# Evaluación documental AGENT-002','',
        f"- Convocatoria: **{call.get('title') or call.get('identifier')}**",
        f"- Identificador: `{call.get('identifier')}` · {call.get('source')}",
        f"- Objetivo: {manifest.get('objective')}",f"- Modelo: {manifest.get('model')}",
        f"- Estado: **{result.get('status','sin resultado')}**",'',
        '## Conclusión documental','',result.get('conclusion') or 'No hay conclusión registrada.','',
        '## Hallazgos','']
    findings=result.get('findings',[])
    if not findings:lines.append('No se han registrado hallazgos.')
    for item in findings:
        lines += [f"### {item.get('id')} · {item.get('statement')}",
            f"Tipo: {item.get('kind','—')} · Naturaleza: {item.get('obligation','unknown')} · Verificación: {item.get('verification_status','unverified')}"]
        for key,label in (('conditions','Condiciones'),('exceptions','Excepciones')):
            values=item.get(key,[])
            if values:lines.append(f"{label}: {'; '.join(values)}")
        refs=item.get('references',[])
        if refs:lines.append('Evidencias: '+', '.join(ref.get('evidence_id','') for ref in refs))
        lines.append('')
    for key,label in (('pending_questions','Cuestiones pendientes'),('contradictions','Contradicciones'),
                      ('coverage_limitations','Limitaciones de cobertura')):
        lines += [f'## {label}','']
        values=result.get(key,[])
        lines.extend([f'- {value}' for value in values] or ['Sin elementos registrados.']);lines.append('')
    lines += ['## Referencias documentales','']
    cited={eid for finding in findings for eid in finding.get('evidence_ids',[])}
    if not cited:lines.append('No hay citas asociadas a hallazgos.')
    for evidence_id in sorted(cited):
        item=evidence.get(evidence_id,{})
        location=item.get('locator') or {};pages=item.get('page_start')
        page_label=f"p. {pages}" if pages else 'página no disponible'
        lines.append(f"- **{evidence_id}** · {', '.join(item.get('section_hierarchy') or []) or location.get('label') or location.get('section') or 'sección no indicada'} · {page_label}")
        lines.append(f"  > {str(item.get('text') or '').replace(chr(10),' ')}")
    path.write_text('\n'.join(lines)+'\n',encoding='utf-8')


def _findings(path,findings):
    columns=['finding_id','statement','kind','obligation','conditions','exceptions','evidence_ids','verification_status']
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for item in findings:writer.writerow({'finding_id':item.get('id'),'statement':item.get('statement'),
            'kind':item.get('kind'),'obligation':item.get('obligation'),
            'conditions':' | '.join(item.get('conditions',[])),'exceptions':' | '.join(item.get('exceptions',[])),
            'evidence_ids':' | '.join(item.get('evidence_ids',[])),
            'verification_status':item.get('verification_status','unverified')})


def _actions(path,actions):
    columns=['iteration','action','arguments','status','result','error','elapsed_ms','at']
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for item in actions:writer.writerow({key:(json.dumps(item.get(key),ensure_ascii=False,sort_keys=True)
            if isinstance(item.get(key),(dict,list)) else item.get(key)) for key in columns})


def _write_jsonl(path,rows):
    with path.open('w',encoding='utf-8') as stream:
        for row in rows:stream.write(json.dumps(row,ensure_ascii=False,sort_keys=True)+'\n')


def _metrics(manifest,result,actions,log_dir):
    logs=[]
    if log_dir.is_dir():
        for path in sorted(log_dir.glob('iteration-*.json')):
            try:logs.append(json.loads(path.read_text(encoding='utf-8')))
            except (OSError,ValueError):continue
    counts={}
    for row in actions:counts[row.get('action','unknown')]=counts.get(row.get('action','unknown'),0)+1
    return {'evaluation_id':manifest.get('evaluation_id'),'status':result.get('status'),
        'iterations':len(logs),'actions':counts,
        'searches':sum(item.get('action')=='search_evidence' and item.get('status')=='completed' for item in actions),
        'expansions':counts.get('expand_evidence',0),
        'repeated_searches':sum(item.get('action')=='search_evidence' and item.get('status')=='repeated' for item in actions),
        'input_tokens':sum(item.get('input_tokens') or 0 for item in logs),
        'output_tokens':sum(item.get('output_tokens') or 0 for item in logs),
        'latency_ms':round(sum(item.get('latency_ms') or 0 for item in logs),2),
        'incidents':[item.get('error') for item in logs if item.get('error')]}
