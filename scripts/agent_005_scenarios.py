#!/usr/bin/env python3
"""Runner secuencial de escenarios AGENT-004/005; no se ejecuta durante el desarrollo."""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from public_grants.agent004.service import chat,conversation
from public_grants.agent004.exports import export_conversation
from public_grants.agent001.search import CallSearchIndex

SCENARIOS=ROOT/'docs/development/agent-004-scenarios.json'
OUT=ROOT/'reports/agent-005/runs'

def _write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(path)

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list',action='store_true')
    parser.add_argument('--scenario')
    parser.add_argument('--resume',help='Identificador de ejecución AGENT-005')
    parser.add_argument('--source',default=os.getenv('AGENT005_SOURCE','sedia'))
    parser.add_argument('--call-id',default=os.getenv('AGENT005_CALL_ID'))
    parser.add_argument('--orchestrator',choices=['qwen','ministral','luna'],default='qwen')
    parser.add_argument('--evaluator',choices=['qwen','ministral'],default='qwen')
    parser.add_argument('--verifier',choices=['qwen','ministral','luna'],default='luna')
    parser.add_argument('--assessor',choices=['qwen','ministral','luna'],default='qwen')
    parser.add_argument('--search-profile',default='enriched:qwen:agent-001-v1')
    parser.add_argument('--max-iterations',type=int,default=10)
    parser.add_argument('--corpus',default=str(ROOT/'corpus_exp001'))
    parser.add_argument('--output',default=str(ROOT/'reports/agent-004'))
    parser.add_argument('--agent002-output',default=str(ROOT/'reports/agent-002'))
    parser.add_argument('--agent003-output',default=str(ROOT/'reports/agent-003'))
    args=parser.parse_args(argv)
    scenario_data=json.loads(SCENARIOS.read_text(encoding='utf-8'))
    scenarios={x['id']:x for x in scenario_data['scenarios']}
    if args.list:
        for key,item in scenarios.items():print(f"{key}\t{item['purpose']}")
        return 0
    if args.resume:
        path=OUT/f'{args.resume}.json'
        if not path.is_file():parser.error(f'No existe la ejecución {args.resume}')
        run=json.loads(path.read_text(encoding='utf-8'));scenario=scenarios[run['scenario_id']]
    else:
        if args.scenario not in scenarios:parser.error('Indica --scenario con uno de los valores de --list.')
        if '<CALL_ID>' in ' '.join(scenarios[args.scenario]['turns']) and not args.call_id:
            parser.error('Este escenario necesita --call-id.')
        run_id=uuid.uuid4().hex[:12];path=OUT/f'{run_id}.json';scenario=scenarios[args.scenario]
        run={'run_id':run_id,'scenario_id':args.scenario,'conversation_id':None,'next_turn':0,
            'status':'running','responses':[],'configuration':{'orchestrator':args.orchestrator,
            'evaluator':args.evaluator,'verifier':args.verifier,'assessor':args.assessor,
            'search_profile':args.search_profile,'max_iterations':args.max_iterations,
            'corpus':args.corpus,'output':args.output,'agent002_output':args.agent002_output,
            'agent003_output':args.agent003_output,'source':args.source,'call_id':args.call_id}}
        _write(path,run)
    if run.get('status')=='completed':
        print(f"Escenario ya completado: {run['run_id']} (conversación {run.get('conversation_id')})");return 0
    c=run['configuration'];args.corpus=c.get('corpus',args.corpus);args.output=c.get('output',args.output)
    args.agent002_output=c.get('agent002_output',args.agent002_output);args.agent003_output=c.get('agent003_output',args.agent003_output)
    args.source=c.get('source',args.source);args.call_id=c.get('call_id',args.call_id);output=Path(args.output)
    try:available_profiles={x['profile'] for x in CallSearchIndex(args.corpus).profiles()}
    except (OSError,ValueError):available_profiles={'baseline'}
    if c['search_profile'] not in available_profiles:
        print(f"Perfil {c['search_profile']} no disponible; fallback a baseline.")
        c['search_profile']='baseline';_write(path,run)
    if run.get('conversation_id'):
        saved=conversation(run['conversation_id'],output=output)
        start=min(len(scenario['turns']),len(saved.get('turns',[])))
        run['next_turn']=max(run.get('next_turn',0),start)
        if saved.get('turn_status') in {'interrupted','partial','failed'}:
            result=chat('',conversation_id=run['conversation_id'],corpus=args.corpus,output=output,
                agent002_output=args.agent002_output,agent003_output=args.agent003_output,
                orchestrator_model=c['orchestrator'],evaluator_model=c['evaluator'],verifier_model=c['verifier'],
                assessment_model=c['assessor'],search_profiles=available_profiles,
                max_iterations=c['max_iterations'],retry=True)
            run['responses'].append({'turn_index':max(0,start-1),'status':result['status'],'answer':result['answer'],'retried':True})
            if result['status'] in {'interrupted','partial','failed'}:
                _write(path,run);print(f"Turno incompleto. Reanuda con --resume {run['run_id']}");return 2
    for index in range(run['next_turn'],len(scenario['turns'])):
        message=scenario['turns'][index].replace('<CALL_ID>',args.call_id or '<CALL_ID>').replace('<SOURCE>',args.source)
        result=chat(message,conversation_id=run.get('conversation_id'),corpus=args.corpus,output=output,
            agent002_output=args.agent002_output,agent003_output=args.agent003_output,
            orchestrator_model=c['orchestrator'],evaluator_model=c['evaluator'],verifier_model=c['verifier'],
            assessment_model=c['assessor'],search_profiles=available_profiles,
            max_iterations=c['max_iterations'])
        run['conversation_id']=result['conversation_id'];run['responses'].append({'turn_index':index,
            'turn_id':result.get('turn_id'),'status':result['status'],'answer':result['answer'],
            'references':result.get('references',[]),'result_ids':result.get('result_ids',[])})
        run['next_turn']=index+1;_write(path,run)
        print(f"[{index+1}/{len(scenario['turns'])}] {result['status']} · {result['answer']}")
        if result['status'] in {'interrupted','partial','failed'}:
            print(f"Reanudación: python scripts/agent_005_scenarios.py --resume {run['run_id']}");return 2
    run['status']='completed';run['export']=str(export_conversation(run['conversation_id'],output=output,
        agent002_output=args.agent002_output));_write(path,run)
    print(f"Escenario {run['run_id']} completado. Conversación: {run['conversation_id']}. Exportación: {run['export']}")
    return 0

if __name__=='__main__':raise SystemExit(main())
