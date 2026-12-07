#!/usr/bin/env python3
"""Runner secuencial reproducible de escenarios AGENT-004/005; no ejecuta modelos al importar."""
from __future__ import annotations
import argparse,json,os,sys,uuid
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from public_grants.agent004.service import chat,available_search_profiles
from public_grants.agent004.persistence import ConversationStore
from public_grants.agent004.exports import export_conversation

SCENARIOS=ROOT/'docs/development/agent-004-scenarios.json';OUT=ROOT/'reports/agent-005/runs'

def _write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(path)

def _freeze_scenario(value,source,call_id):
    raw=json.dumps(value,ensure_ascii=False)
    if '<CALL_ID>' in raw and not call_id:raise ValueError('Este escenario necesita --call-id.')
    return json.loads(raw.replace('<CALL_ID>',call_id or '<CALL_ID>').replace('<SOURCE>',source))

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--list',action='store_true');p.add_argument('--check',action='store_true')
    p.add_argument('--scenario');p.add_argument('--resume');p.add_argument('--export-conversation')
    p.add_argument('--source',default=os.getenv('AGENT005_SOURCE','sedia'));p.add_argument('--call-id',default=os.getenv('AGENT005_CALL_ID'))
    p.add_argument('--orchestrator',choices=['qwen','ministral','luna'],default='qwen');p.add_argument('--evaluator',choices=['qwen','ministral'],default='qwen')
    p.add_argument('--verifier',choices=['qwen','ministral','luna'],default='luna');p.add_argument('--assessor',choices=['qwen','ministral','luna'],default='qwen')
    p.add_argument('--search-profile');p.add_argument('--allow-search-profile-fallback',action='store_true')
    p.add_argument('--fallback-search-profile');p.add_argument('--max-iterations',type=int,default=10);p.add_argument('--max-tokens',type=int,default=800)
    p.add_argument('--context-window',type=int,default=8192);p.add_argument('--corpus',default=str(ROOT/'corpus_exp001'))
    p.add_argument('--output',default=str(ROOT/'reports/agent-004'));p.add_argument('--agent002-output',default=str(ROOT/'reports/agent-002'))
    p.add_argument('--agent003-output',default=str(ROOT/'reports/agent-003'));a=p.parse_args(argv)
    if a.export_conversation:
        result=export_conversation(a.export_conversation,output=a.output,agent002_output=a.agent002_output)
        print(result);return 0
    scenario_doc=json.loads(SCENARIOS.read_text(encoding='utf-8'));scenarios={x['id']:x for x in scenario_doc['scenarios']}
    if a.list:
        for key,item in scenarios.items():print(f"{key}\t{item['purpose']}")
        return 0
    if a.check:
        profiles=available_search_profiles(a.corpus)
        a.search_profile=a.search_profile or ('enriched:qwen:operational-v1' if 'enriched:qwen:operational-v1' in profiles else
            sorted((x for x in profiles if x.startswith('enriched:qwen:')),reverse=True)[0] if any(x.startswith('enriched:qwen:') for x in profiles) else 'baseline')
        from public_grants.agent001.classification import CallRepository
        calls=CallRepository(a.corpus).calls()
        rag=Path(a.corpus)/'rag'/'rag.sqlite3'
        if not rag.exists():raise SystemExit(f'Índice RAG no disponible: {rag}')
        import sqlite3
        with sqlite3.connect(f'file:{rag}?mode=ro',uri=True) as db:
            tables={x[0] for x in db.execute("select name from sqlite_master where type='table'")}
        print(json.dumps({'corpus':a.corpus,'calls':len(calls),'search_profiles':sorted(profiles),'rag_index':str(rag),'rag_tables':sorted(tables),'models_loaded':False},ensure_ascii=False,indent=2));return 0
    if a.resume:
        path=OUT/f'{a.resume}.json'
        if not path.is_file():p.error(f'No existe la ejecución {a.resume}')
        run=json.loads(path.read_text(encoding='utf-8'))
        if run.get('schema_version')!=2 or not run.get('scenario_snapshot'):
            p.error('La ejecución no contiene escenario/configuración congelados; no se puede reanudar con seguridad.')
    else:
        if a.scenario not in scenarios:p.error('Indica --scenario con uno de los valores de --list.')
        try:snapshot=_freeze_scenario(scenarios[a.scenario],a.source,a.call_id)
        except ValueError as exc:p.error(str(exc))
        profiles=available_search_profiles(a.corpus)
        if not a.search_profile:
            a.search_profile=('enriched:qwen:operational-v1' if 'enriched:qwen:operational-v1' in profiles else
                sorted((x for x in profiles if x.startswith('enriched:qwen:')),reverse=True)[0]
                if any(x.startswith('enriched:qwen:') for x in profiles) else 'baseline')
        config={'orchestrator':a.orchestrator,'evaluator':a.evaluator,'verifier':a.verifier,'assessor':a.assessor,
            'search_profile':a.search_profile,'allow_search_profile_fallback':a.allow_search_profile_fallback,
            'fallback_search_profile':a.fallback_search_profile,'max_iterations':a.max_iterations,'max_tokens':a.max_tokens,
            'context_window':a.context_window,'corpus':a.corpus,'output':a.output,'agent002_output':a.agent002_output,
            'agent003_output':a.agent003_output}
        run_id=uuid.uuid4().hex[:12];path=OUT/f'{run_id}.json'
        # Verificar índice antes de crear conversación o inicializar un proveedor.
        profiles=available_search_profiles(a.corpus)
        if config['search_profile'] not in profiles:
            if a.allow_search_profile_fallback and a.fallback_search_profile in profiles:
                config['effective_search_profile']=a.fallback_search_profile
            else:p.error(f"Perfil solicitado {a.search_profile!r} no disponible; disponibles={sorted(profiles)}. No se inicia modelo.")
        else:config['effective_search_profile']=a.search_profile
        store=ConversationStore(a.output);conversation=store.create();run={'schema_version':2,'run_id':run_id,
            'scenario_id':a.scenario,'scenario_snapshot':snapshot,'configuration':config,'conversation_id':conversation['conversation_id'],
            'messages':[{'scenario_index':i,'content':text,'message_id':None,'state':'pending','attempts':[]}
                for i,text in enumerate(snapshot['turns'])],'status':'running'}
        _write(path,run)
    c=run['configuration'];store=ConversationStore(c['output']);profiles=available_search_profiles(c['corpus'])
    if c.get('effective_search_profile') not in profiles:
        if c.get('allow_search_profile_fallback') and c.get('fallback_search_profile') in profiles:
            c['effective_search_profile']=c['fallback_search_profile'];_write(path,run)
        else:p.error(f"El perfil congelado {c.get('search_profile')!r} ya no está disponible; no se inicia modelo.")
    for msg in run['messages']:
        if msg['state']=='completed':continue
        if not msg.get('message_id'):
            persisted=store.append_message(run['conversation_id'],'user',msg['content']);msg['message_id']=persisted['message_id'];_write(path,run)
        prior=msg['attempts'][-1] if msg['attempts'] else None
        retry_turn=prior.get('turn_id') if prior and prior.get('turn_id') and prior.get('status') in {'failed','partial','interrupted','running','pending'} else None
        attempt={'turn_id':uuid.uuid4().hex[:12],'retry_turn_id':retry_turn,'status':'pending'}
        msg['attempts'].append(attempt);_write(path,run)
        kwargs=dict(conversation_id=run['conversation_id'],corpus=c['corpus'],output=c['output'],
            agent002_output=c['agent002_output'],agent003_output=c['agent003_output'],orchestrator_model=c['orchestrator'],
            evaluator_model=c['evaluator'],verifier_model=c['verifier'],assessment_model=c['assessor'],
            search_profiles=profiles,default_search_profile=c['effective_search_profile'],lock_search_profile=True,
            requested_search_profile=c['search_profile'],
            max_iterations=c['max_iterations'],max_tokens=c['max_tokens'],context_window=c['context_window'])
        try:
            result=chat('' if retry_turn else msg['content'],existing_user_message_id=msg['message_id'],
                retry=bool(retry_turn),retry_turn_id=retry_turn,turn_id=attempt['turn_id'],**kwargs)
            attempt.update({'turn_id':result.get('turn_id',attempt['turn_id']),'status':result['status'],'answer':result['answer'],
                'references':result.get('references',[]),'result_ids':result.get('result_ids',[])})
        except Exception as exc:
            attempt.update({'status':'failed','error':{'type':type(exc).__name__,'message':str(exc)}})
            # Capture turn ID if service persisted the operation before failing.
            convo=store.load(run['conversation_id']);found=next((x for x in reversed(convo.get('turns',[])) if x.get('user_message_id')==msg['message_id'] and x.get('status') in {'failed','running','pending'}),None)
            if found:attempt['turn_id']=found['turn_id']
            else:attempt['turn_id']=None
        msg['state']='completed' if attempt['status']=='completed' else 'pending'
        run['status']='running';_write(path,run)
        print(f"[{msg['scenario_index']+1}/{len(run['messages'])}] {attempt['status']} · {attempt.get('answer',attempt.get('error',{}).get('message',''))}")
        if msg['state']!='completed':print(f"Ejecución interrumpida. Reanuda: python scripts/agent_005_scenarios.py --resume {run['run_id']}");return 2
    run['status']='completed';run['export']=str(export_conversation(run['conversation_id'],output=c['output'],agent002_output=c['agent002_output']))
    _write(path,run);print(f"Escenario {run['run_id']} completado. Conversación: {run['conversation_id']}. Exportación: {run['export']}");return 0

if __name__=='__main__':raise SystemExit(main())
