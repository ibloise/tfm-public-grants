#!/usr/bin/env python3
"""CLI local para evaluaciones documentales iterativas AGENT-002."""
from __future__ import annotations
import argparse,os,sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from public_grants.agent001.classification import CallRepository
from public_grants.agent002.exports import export_evaluations
from public_grants.agent002.persistence import EvaluationStore
from public_grants.agent002.service import DEFAULT_CORPUS,DEFAULT_OUTPUT,evaluate_call,resume_evaluation


def parser():
    root=argparse.ArgumentParser(description=__doc__)
    sub=root.add_subparsers(dest='command',required=True)
    evaluate=sub.add_parser('evaluate',help='Inicia una investigación documental.')
    evaluate.add_argument('--call-id',required=True);evaluate.add_argument('--source')
    evaluate.add_argument('--objective',required=True);evaluate.add_argument('--model',default='qwen',
        help='Clave qwen/ministral o nombre de un modelo Ollama local disponible.')
    evaluate.add_argument('--max-iterations',type=int,default=12);evaluate.add_argument('--evaluation-id')
    evaluate.add_argument('--scope',choices=['focused','eligibility'],default='focused')
    evaluate.add_argument('--dry-run',action='store_true')
    resume=sub.add_parser('resume',help='Reanuda una evaluación interrumpida.')
    resume.add_argument('--evaluation-id',required=True);resume.add_argument('--max-iterations',type=int)
    status=sub.add_parser('status',help='Enumera evaluaciones guardadas.')
    export=sub.add_parser('export',help='Exporta una o varias evaluaciones en un ZIP compacto.')
    export.add_argument('--evaluation-id',nargs='*');export.add_argument('--output-zip')
    for command in (evaluate,resume,status,export):
        command.add_argument('--corpus',default=os.getenv('PUBLIC_GRANTS_CORPUS',str(DEFAULT_CORPUS)))
        command.add_argument('--output',default=os.getenv('AGENT002_OUTPUT',str(DEFAULT_OUTPUT)))
    return root


def _show_result(result):
    print(f"Evaluación: {result.get('evaluation_id')} · {result.get('status')}")
    print(f"Convocatoria: {result.get('call',{}).get('title')} · {result.get('call',{}).get('identifier')}")
    print(f"Conclusión: {result.get('conclusion')}")
    print(f"Hallazgos: {len(result.get('findings',[]))} · Evidencias: {len(result.get('evidence_ids',[]))}")
    return 0 if result.get('status')=='completed' else 1


def main(argv=None):
    args=parser().parse_args(argv);store=EvaluationStore(args.output)
    if args.command=='status':
        rows=store.list()
        if not rows:print('No hay evaluaciones guardadas.');return 0
        for item in rows:
            print(f"{item.get('evaluation_id')} · {item.get('status')} · {item.get('call',{}).get('identifier')} · "
                  f"{item.get('model')} · {item.get('iterations',0)}/{item.get('max_iterations',12)} · {item.get('objective')}")
        return 0
    if args.command=='export':
        ids=args.evaluation_id or [row['evaluation_id'] for row in store.list()]
        path=export_evaluations(store,ids,args.output_zip)
        print(f'Paquete exportado: {path}');return 0
    if args.command=='evaluate':
        if args.dry_run:
            call=CallRepository(args.corpus).get(args.source,args.call_id) if args.source else None
            if not args.source:
                matches=[item for item in CallRepository(args.corpus).calls() if item['identifier']==str(args.call_id)]
                if len(matches)!=1:raise ValueError('call_id inexistente o ambiguo; indique --source.')
                call=CallRepository(args.corpus).get(matches[0]['source'],args.call_id)
            if not call:raise KeyError(f"No existe la convocatoria {args.source}/{args.call_id}.")
            if not args.objective.strip() or not 1<=args.max_iterations<=12:raise ValueError('Objetivo o límite de iteraciones inválido.')
            print(f"Dry-run: {call['source']}/{call['identifier']} · {call['title']} · modelo={args.model} "
                  f"· alcance={args.scope} · iteraciones={args.max_iterations}. Sin inicializar modelos ni escribir evaluación.")
            return 0
        result=evaluate_call(args.call_id,args.objective,source=args.source,model=args.model,
            max_iterations=args.max_iterations,evaluation_id=args.evaluation_id,corpus=args.corpus,output=args.output,scope=args.scope)
        return _show_result(result)
    if args.command=='resume':
        result=resume_evaluation(args.evaluation_id,max_iterations=args.max_iterations,
            corpus=args.corpus,output=args.output)
        return _show_result(result)
    return 2


if __name__=='__main__':raise SystemExit(main())
