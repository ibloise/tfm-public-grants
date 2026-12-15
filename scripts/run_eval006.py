"""EVAL-006: invocación por componentes de los servicios operativos existentes."""
from __future__ import annotations

import argparse, fcntl, hashlib, json, os, shutil, subprocess, time
from datetime import datetime, timezone
from pathlib import Path

import yaml
from sqlalchemy import select, text

from public_grants.application import ApplicationService
from public_grants.eligibility.service import EligibilityService
from public_grants.investigation.service import investigate
from public_grants.llm.runtime import ModelRuntime
from public_grants.llm import OllamaProvider
from public_grants.persistence.config import ApplicationConfig, CorpusManifest
from public_grants.persistence.database import make_engine, session_factory
from public_grants.persistence.models import Grant
from run_conversation_benchmark import activate_experimental_corpus, load_json, read_lines, write_json, write_lines

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/eval-006'
INPUT=ROOT/'reports/eval-005b'
RUNNER_VERSION='eval006-runner-v2'

def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def fp(x): return hashlib.sha256(json.dumps(x,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
def append_jsonl(path,row):
    with path.open('a',encoding='utf-8') as f: f.write(json.dumps(row,ensure_ascii=False,default=str,separators=(',',':'))+'\n')

def failure_category(error):
    value = str(error).casefold()
    if any(token in value for token in (
        'connecterror', 'connection refused', 'connectionerror', 'readtimeout',
        'connecttimeout', 'timeout', 'cuda', 'ollama', 'gpu', 'nvidia-smi',
        'database is locked', 'sqlite', 'no auth.json', 'no se encuentra la cli codex',
        'provider unavailable', 'service unavailable', 'no hay proveedor de embeddings',
    )):
        return 'infrastructure'
    if any(token in value for token in (
        'jsondecodeerror', 'schema', 'contract', 'actionvalidationerror',
        'categoría inválida', 'categoría de verificación inválida',
    )):
        return 'contract'
    return 'provider'

def run_fingerprint(*, input_dir, blocks, configs, scenarios, frozen_files, config_path):
    inputs = {}
    for name in ('scenarios.jsonl','reference-answers.jsonl','experiment-configurations.json','characterization-manifest.json'):
        path = input_dir / name
        inputs[name] = sha(path) if path.is_file() else None
    source_paths = (
        ROOT/'scripts/run_eval006.py', ROOT/'src/public_grants/eligibility/service.py',
        ROOT/'src/public_grants/eligibility/contracts.py', ROOT/'src/public_grants/eligibility/decision.py',
        ROOT/'src/public_grants/assistant/controller.py', ROOT/'src/public_grants/assistant/context.py',
        ROOT/'src/public_grants/assistant/tools.py', ROOT/'src/public_grants/investigation/controller.py',
        ROOT/'src/public_grants/investigation/tools.py', ROOT/'src/public_grants/llm/runtime.py',
        ROOT/'scripts/run_conversation_benchmark.py',
    )
    source_hashes = {str(path.relative_to(ROOT)): sha(path) for path in source_paths if path.is_file()}
    return fp({
        'runner_version': RUNNER_VERSION,
        'input_dir': str(input_dir.resolve()),
        'input_sha256': inputs,
        'frozen_files': frozen_files,
        # A phase is only a subset of the frozen run. Keep one stable identity
        # so A and C can be executed sequentially in the same output directory.
        'planned_blocks': ['R', 'E', 'M'],
        'planned_configurations': ['A', 'C'],
        'scenarios': sorted(scenarios),
        'application_config_sha256': sha(config_path),
        'source_sha256': source_hashes,
    })

def validate_resume(status, expected_fingerprint):
    if not status or not status.get('run_fingerprint'):
        raise ValueError('No existe fingerprint compatible; se rechaza la reanudación.')
    if status['run_fingerprint'] != expected_fingerprint:
        raise ValueError('Fingerprint incompatible: cambió la entrada, configuración, código o selección experimental.')

def validate_output_directory(output_dir, status_path, *, resume):
    if status_path.exists():
        if not resume:
            raise ValueError('Existe ejecución; utiliza --resume.')
    elif resume:
        raise ValueError('No existe una ejecución que pueda reanudarse en este directorio.')
    elif output_dir.exists() and any(path.name != '.runner.lock' for path in output_dir.iterdir()):
        raise ValueError('El directorio de salida no está vacío y no contiene estado compatible; elige otro directorio.')

def suspend_execution(status, *, block, error, configuration_id=None, scenario_id=None, category='infrastructure'):
    status['state']='suspended'
    status['updated_at_utc']=datetime.now(timezone.utc).isoformat()
    status['suspension']={'block':block,'configuration_id':configuration_id,
        'scenario_id':scenario_id,'failure_category':category,'error':str(error)}
    return status

def preflight_runtime(runtime, config, roles, *, sqlite_engine):
    with sqlite_engine.connect() as connection:
        connection.execute(text('SELECT 1')).scalar_one()
    models = {}
    needs_local_gpu = config.embedding.device == 'cuda'
    for role in roles:
        selected = runtime.select(role)
        model = selected['model']
        models[role] = model
        if model.startswith(('gpt-', 'luna')):
            provider = runtime.provider_for_model(model)
            command = getattr(provider, 'codex_command', None) or shutil.which('codex')
            if not command:
                raise RuntimeError(f'No está disponible el proveedor Codex requerido por {role}.')
            auth = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))/'auth.json'
            if not auth.is_file() and not os.environ.get('OPENAI_API_KEY'):
                raise RuntimeError(f'No hay credenciales locales para el proveedor {role}.')
        else:
            needs_local_gpu = True
            provider = runtime.ollama_factory()
            installed = {item.get('name') or item.get('model') for item in provider.list_models()}
            if model not in installed:
                raise RuntimeError(f'El modelo local {model} no está instalado; no se descargará.')
    if needs_local_gpu:
        nvidia = shutil.which('nvidia-smi')
        if not nvidia:
            raise RuntimeError('No está disponible nvidia-smi para confirmar CUDA/GPU.')
        check = subprocess.run([nvidia, '-L'], capture_output=True, text=True, timeout=10)
        if check.returncode or 'GPU' not in check.stdout:
            raise RuntimeError(f'No se confirma una GPU CUDA disponible: {check.stderr or check.stdout}')
    return {'sqlite': 'available', 'roles': models, 'local_gpu_required': needs_local_gpu}

def conversation_failures(sessions, conversation_id):
    from public_grants.persistence.models import ModelInference
    with sessions() as session:
        rows=list(session.scalars(select(ModelInference).where(
            ModelInference.conversation_id==conversation_id,
            ModelInference.status=='failed',
        )))
    return [
        {'inference_id':row.id,'requested_model':row.requested_model,
         'effective_model':row.effective_model,'error':row.error,
         'failure_category':failure_category(row.error or 'provider error')}
        for row in rows
    ]

def export_reports():
    import csv
    raw={name:(read_lines(OUT/name) if (OUT/name).exists() else []) for name in ('discovery-results.jsonl','research-results.jsonl','eligibility-inventories.jsonl','eligibility-results.jsonl','conversation-results.jsonl')}
    def effective(rows,key_fields,valid):
        chosen={}
        for row in rows:
            key=tuple(row.get(k) for k in key_fields)
            if valid(row): chosen[key]=row
        return list(chosen.values())
    # A later failed retry must not erase a compatible completed result.
    rankings=effective(raw['discovery-results.jsonl'],('scenario_id',),lambda r:r.get('status')=='completed' and 'results' in r)
    # Keep useful document-limited partial investigations; technical
    # interruptions and provider/contract failures are attempts, not answers.
    research=effective(raw['research-results.jsonl'],('scenario_id','configuration_id'),lambda r:r.get('status') in {'completed','partial'} and isinstance(r.get('result'),dict) and r['result'].get('status') in {'completed','partial'})
    inventories=effective(raw['eligibility-inventories.jsonl'],('scenario_id','configuration_id'),lambda r:r.get('status') in {'completed','partial'} and isinstance(r.get('result'),dict) and r['result'].get('status') in {'completed','partial'})
    eligibility=effective(raw['eligibility-results.jsonl'],('scenario_id','configuration_id'),lambda r:isinstance(r.get('result'),dict) and r['result'].get('status') in {'completed','partial'} and not r['result'].get('error'))
    status_doc=load_json(OUT/'execution-status.json') if (OUT/'execution-status.json').exists() else {'entries':{}}
    status_entries=status_doc.get('entries',{})
    conversations=effective(raw['conversation-results.jsonl'],('scenario_id','configuration_id'),lambda r:r.get('state')=='completed' and status_entries.get(f"M:{r.get('configuration_id')}:{r.get('scenario_id')}",{}).get('state')=='completed' and status_entries[f"M:{r.get('configuration_id')}:{r.get('scenario_id')}"] .get('conversation_id')==r.get('conversation_id'))
    effective_conversation_ids={x.get('conversation_id') for x in conversations}
    turns=[x for x in read_lines(OUT/'turn-results.jsonl') if x.get('conversation_id') in effective_conversation_ids]
    write_lines(OUT/'turn-results-effective.jsonl',turns)
    evidence_rows=[]
    for row in research:
        result=row.get('result',{})
        for finding in result.get('findings',[]):
            for ref in finding.get('references',[]):
                for docref in ref.get('document_references',[]):
                    evidence_rows.append({'scenario_id':row.get('scenario_id'),'configuration_id':row.get('configuration_id'),'conversation_id':row.get('conversation_id'),'investigation_id':result.get('evaluation_id'),'finding_id':finding.get('id'),'finding':finding.get('statement'),'evidence_id':ref.get('evidence_id'),'source':docref.get('source'),'official_id':docref.get('source_id'),'capture_id':docref.get('capture_id'),'reference_id':docref.get('reference_id'),'document':docref.get('file_name'),'document_url':docref.get('reference'),'locator':ref.get('locator'),'page_start':ref.get('page_start'),'page_end':ref.get('page_end'),'document_sha256':(docref.get('provenance') or {}).get('object_sha256')})
    write_lines(OUT/'research-evidence.jsonl',evidence_rows)
    with (OUT/'discovery-rankings.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=['scenario_id','rank','source','official_id','title','score','lexical_rank','semantic_rank','lexical_score','semantic_score'],lineterminator='\n'); w.writeheader()
        for row in rankings:
            for item in row.get('results',[]): w.writerow({'scenario_id':row['scenario_id'],'rank':item.get('rank'),'source':item.get('source'),'official_id':item.get('official_id'),'title':' '.join((item.get('title') or '').split()),'score':item.get('score'),'lexical_rank':item.get('lexical_rank'),'semantic_rank':item.get('semantic_rank'),'lexical_score':item.get('lexical_score'),'semantic_score':item.get('semantic_score')})
    summary={}; from collections import Counter
    for cfg in ('A','C'):
        rr=[x for x in research if x.get('configuration_id')==cfg]; inv=[x for x in inventories if x.get('configuration_id')==cfg]
        er=[x.get('result',{}) for x in eligibility if x.get('configuration_id')==cfg]
        summary[cfg]={'R':{'results':len(rr),'statuses':dict(Counter(x.get('status') for x in rr)),'effective_latency_ms':sum(x.get('elapsed_ms',0) for x in rr),'iterations':sum(x.get('metrics',{}).get('iterations',0) for x in (v.get('result',{}) for v in rr)),'input_tokens':sum(x.get('metrics',{}).get('input_tokens',0) for x in (v.get('result',{}) for v in rr)),'output_tokens':sum(x.get('metrics',{}).get('output_tokens',0) for x in (v.get('result',{}) for v in rr)),'evidence_ids':sum(len(x.get('evidence_ids',[])) for x in (v.get('result',{}) for v in rr))},'E':{'profile_scenarios':len(inv),'inventories':len({x.get('result',{}).get('evaluation_id') for x in inv if x.get('result',{}).get('evaluation_id')}),'inventory_reuses':sum(bool(x.get('reused_for_profile_pair')) for x in inv)},'eligibility_totals':{'evaluations':len(er),'requirements_identified':sum(x.get('requirements_identified',0) for x in er),'requirements_evaluated':sum(x.get('requirements_evaluated',0) for x in er),'verifications':sum(len(x.get('verifications',[])) for x in er),'compliance':sum(sum(1 for q in x.get('requirements',[]) if q.get('outcome',{}).get('technical_status')=='completed') for x in er),'decisions':dict(Counter((x.get('conclusion') or {}).get('status') for x in er))}}
    write_json(OUT/'technical-metrics.json',{'effective_by_configuration':summary,'effective_discovery_queries':len(rankings),'effective_discovery_results':sum(len(x.get('results',[])) for x in rankings),'attempts':{k:len(v) for k,v in raw.items()},'effective':{'discovery':len(rankings),'research':len(research),'eligibility_inventories':len(inventories),'eligibility_evaluations':len(eligibility),'conversations':len(conversations),'turns':len(effective_turns)},'status_entries':len(status_doc.get('entries',{})),'metric_note':'Métricas técnicas descriptivas. No se calcula calidad semántica ni puntuación global; corresponde a EVAL-007.'})
    errors=[]
    for name,rows in raw.items():
        for row in rows:
            if row.get('status') in {'failed','interrupted','infrastructure_error','contract_error','provider_error'} or row.get('error'):
                errors.append({'artifact':name,'scenario_id':row.get('scenario_id'),'configuration_id':row.get('configuration_id'),'status':row.get('status'),'category':row.get('failure_category'),'error':row.get('error') or row.get('result',{}).get('error'),'attempt':row.get('attempt')})
    write_json(OUT/'error-analysis.json',{'failed_attempts':errors,'counts_by_artifact':dict(Counter(x['artifact'] for x in errors)),'effective_partial_or_interrupted_research':dict(Counter(x.get('status') for x in research if x.get('status') in {'partial','interrupted'})),'note':'Los intentos fallidos se conservan; las métricas efectivas eligen el último resultado con resultado estructurado por unidad y configuración.'})
    # Read operational tool traces for only the conversations in this experiment.
    conv_scope={}
    for row in research: conv_scope[row.get('conversation_id')]=('R',row.get('configuration_id'))
    for row in inventories: conv_scope[row.get('conversation_id')]=('E',row.get('configuration_id'))
    for row in eligibility: conv_scope[row.get('conversation_id')]=('E',row.get('configuration_id'))
    for row in conversations: conv_scope[row.get('conversation_id')]=('M',row.get('configuration_id'))
    tool_groups={}; inference_groups={}; runtime_versions=set(); gpu_processors=set(); provider_names=set(); action_rows=[]
    if conv_scope:
        from public_grants.persistence.models import ActionExecution, ModelInference, ToolExecution
        cfg_db=ApplicationConfig.load(ROOT/'config/application.yaml'); db_engine=make_engine(cfg_db.database); db_sessions=session_factory(db_engine)
        with db_sessions() as session:
            executions=session.scalars(select(ToolExecution).where(ToolExecution.conversation_id.in_(list(conv_scope)))).all()
            for event in executions:
                block,cfg=conv_scope[event.conversation_id]; key=f'{cfg}:{block}'; bucket=tool_groups.setdefault(key,{'total':0,'by_tool_status':{}}); bucket['total']+=1
                name=event.name.removeprefix('event:'); k=f'{name}:{event.status}'; bucket['by_tool_status'][k]=bucket['by_tool_status'].get(k,0)+1
                if event.status in {'error','failed','recoverable_error','blocked','invalid','partial'}:
                    errors.append({'artifact':'operational-tool-trace','scenario_id':None,'configuration_id':cfg,'block':block,'status':event.status,'error':event.error,'tool':name,'conversation_id':event.conversation_id})
            inferences=session.scalars(select(ModelInference).where(ModelInference.conversation_id.in_(list(conv_scope)))).all()
            for inference in inferences:
                block,cfg=conv_scope[inference.conversation_id]; key=f'{cfg}:{block}'; bucket=inference_groups.setdefault(key,{'calls':0,'input_tokens':0,'output_tokens':0,'latency_ms':0.0,'statuses':{},'effective_models':{},'providers':{},'contexts':{},'outputs':{}}); bucket['calls']+=1
                bucket['input_tokens']+=inference.tokens_input or 0; bucket['output_tokens']+=inference.tokens_output or 0; bucket['latency_ms']+=inference.latency_ms or 0.0
                bucket['statuses'][inference.status]=bucket['statuses'].get(inference.status,0)+1
                model=inference.effective_model or inference.requested_model; bucket['effective_models'][model]=bucket['effective_models'].get(model,0)+1
                for attempt in inference.attempts or []:
                    provider=attempt.get('provider'); context=attempt.get('selected_context'); output=attempt.get('selected_output')
                    if provider: bucket['providers'][provider]=bucket['providers'].get(provider,0)+1; provider_names.add(provider)
                    if context is not None: bucket['contexts'][str(context)]=bucket['contexts'].get(str(context),0)+1
                    if output is not None: bucket['outputs'][str(output)]=bucket['outputs'].get(str(output),0)+1
                    model_info=attempt.get('effective_model') or {}; model_info=model_info if isinstance(model_info,dict) else {}
                    if model_info.get('provider_version'): runtime_versions.add(str(model_info['provider_version']))
                    gpu=(model_info.get('gpu_execution') or {}).get('processor')
                    if gpu: gpu_processors.add(str(gpu))
            investigation_rows=research+inventories
            investigation_ids={x.get('result',{}).get('evaluation_id') for x in investigation_rows if x.get('result',{}).get('evaluation_id')}
            action_records=session.scalars(select(ActionExecution).where(ActionExecution.input['investigation_id'].as_string().in_(list(investigation_ids)))).all() if investigation_ids else []
            for record in action_records:
                attempt=(record.attempts or [{}])[0]; conv=record.conversation_id; block,cfg=conv_scope.get(conv,('R','unknown')); key=f'{cfg}:{block}'; bucket=tool_groups.setdefault(key,{'total':0,'by_tool_status':{}}); bucket['total']+=1
                name=record.name.removeprefix('investigation:'); k=f'{name}:{record.status}'; bucket['by_tool_status'][k]=bucket['by_tool_status'].get(k,0)+1
                action_rows.append({'scenario_id':next((r.get('scenario_id') for r in investigation_rows if r.get('result',{}).get('evaluation_id')==record.input.get('investigation_id')),None),'configuration_id':cfg,'conversation_id':conv,'investigation_id':record.input.get('investigation_id'),'iteration':attempt.get('iteration'),'action':name,'arguments':record.input.get('arguments',{}),'status':record.status,'result':record.output,'error':record.error,'elapsed_ms':attempt.get('elapsed_ms'),'loop_prevention':attempt.get('loop_prevention')})
        db_engine.dispose()
    write_lines(OUT/'investigation-actions.jsonl',action_rows)
    write_json(OUT/'tool-usage.json',{'by_configuration_and_block':tool_groups,'conversation_scope':len(conv_scope),'note':'Acciones operativas persistidas limitadas a las conversaciones identificadas por EVAL-006.'})
    write_json(OUT/'inference-usage.json',{'by_configuration_and_block':inference_groups,'provider_names':sorted(provider_names),'local_runtime_versions':sorted(runtime_versions),'gpu_processor_evidence':sorted(gpu_processors),'note':'Trazas ModelInference limitadas a las conversaciones EVAL-006; no se exportan prompts efectivos.'})
    write_json(OUT/'error-analysis.json',{'failed_attempts':errors,'counts_by_artifact':dict(Counter(x['artifact'] for x in errors)),'effective_partial_or_interrupted_research':dict(Counter(x.get('status') for x in research if x.get('status') in {'partial','interrupted'})),'note':'Los intentos fallidos se conservan; las métricas efectivas eligen el último resultado con resultado estructurado por unidad y configuración.'})
    with (OUT/'configuration-comparison.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=['configuration','research_results','research_completed','research_partial','research_interrupted','research_latency_ms','research_input_tokens','research_output_tokens','eligibility_inventories','inventory_reuses','eligibility_evaluations','requirements_identified','requirements_evaluated','verifications','compliance'],lineterminator='\n');w.writeheader()
        for cfg in ('A','C'):
            x=summary.get(cfg,{}); e=x.get('eligibility_totals',{}); r=x.get('R',{}); inv=x.get('E',{}); w.writerow({'configuration':cfg,'research_results':r.get('results',0),'research_completed':r.get('statuses',{}).get('completed',0),'research_partial':r.get('statuses',{}).get('partial',0),'research_interrupted':r.get('statuses',{}).get('interrupted',0),'research_latency_ms':r.get('effective_latency_ms',0),'research_input_tokens':r.get('input_tokens',0),'research_output_tokens':r.get('output_tokens',0),'eligibility_inventories':inv.get('inventories',0),'inventory_reuses':inv.get('inventory_reuses',0),'eligibility_evaluations':e.get('evaluations',0),'requirements_identified':e.get('requirements_identified',0),'requirements_evaluated':e.get('requirements_evaluated',0),'verifications':e.get('verifications',0),'compliance':e.get('compliance',0)})
    write_json(OUT/'evaluation-ready-manifest.json',{'state':'ready_for_eval007' if status_doc.get('state')=='completed' else 'partial_or_suspended','status_path':str((OUT/'execution-status.json').relative_to(ROOT)) if OUT.is_relative_to(ROOT) else str(OUT/'execution-status.json'),'outputs':['discovery-results.jsonl','research-results.jsonl','research-evidence.jsonl','investigation-actions.jsonl','eligibility-inventories.jsonl','eligibility-results.jsonl','eligibility-requirements.jsonl','eligibility-verifications.jsonl','conversation-results.jsonl','turn-results.jsonl','tool-usage.json','inference-usage.json'],'effective_counts':{'discovery':len(rankings),'research':len(research),'eligibility_inventories':len(inventories),'eligibility_evaluations':len(eligibility),'conversations':len(conversations),'turns':len(effective_turns)},'raw_attempt_counts':{k:len(v) for k,v in raw.items()},'quality_scoring_performed':False,'metrics_path':str((OUT/'technical-metrics.json').relative_to(ROOT)) if OUT.is_relative_to(ROOT) else str(OUT/'technical-metrics.json')})
    frozen=load_json(OUT/'frozen-input-verification.json') if (OUT/'frozen-input-verification.json').exists() else {}
    import platform, subprocess
    try: codex_version=subprocess.run(['codex','--version'],capture_output=True,text=True,timeout=5).stdout.strip()
    except Exception: codex_version='not available at export time'
    try: commit=subprocess.run(['git','rev-parse','HEAD'],cwd=ROOT,capture_output=True,text=True,timeout=5).stdout.strip()
    except Exception: commit='unavailable'
    try:
        diff=subprocess.run(['git','diff','--binary'],cwd=ROOT,capture_output=True,timeout=5).stdout
        status_text=subprocess.run(['git','status','--porcelain'],cwd=ROOT,capture_output=True,text=True,timeout=5).stdout
    except Exception: diff=b''; status_text='unavailable'
    tracked_source_paths=['scripts/run_eval006.py','src/public_grants/assistant/tools.py','src/public_grants/eligibility/service.py','src/public_grants/investigation/controller.py']
    tracked_source_hashes={rel:sha(ROOT/rel) for rel in tracked_source_paths if (ROOT/rel).is_file()}
    artifact_hashes={p.name:sha(p) for p in OUT.iterdir() if p.is_file() and p.name not in {'reproducibility.json','README.md'} and p.name!='.runner.lock'}
    run_manifest=load_json(OUT/'execution-manifest.json')
    phase_records=run_manifest.get('phases',[])
    executed_configs=sorted({cfg for phase in phase_records for cfg in phase.get('configurations',[])})
    executed_blocks=sorted({block for phase in phase_records for block in phase.get('blocks',[])})
    write_json(OUT/'reproducibility.json',{'code_commit':commit,'execution_phases':phase_records,'historical_blocks':{'D':{'directory':'reports/eval-006','commit':load_json(ROOT/'reports/eval-006/reproducibility.json').get('code_commit'),'sha256':sha(ROOT/'reports/eval-006/discovery-results.jsonl')}},'worktree':{'dirty':bool(status_text.strip()),'tracked_diff_sha256':hashlib.sha256(diff).hexdigest(),'status_entries':status_text.splitlines(),'source_sha256':tracked_source_hashes},'runtime':{'python':platform.python_version(),'platform':platform.platform(),'codex_cli':codex_version,'provider_names':sorted(provider_names),'local_runtime_versions':sorted(runtime_versions),'gpu_processor_evidence':sorted(gpu_processors)},'frozen_inputs':{'count':frozen.get('count'),'all_match':frozen.get('all_match'),'files':frozen.get('files',[])},'experiment':{'configurations':executed_configs,'new_blocks':executed_blocks,'effective_counts':{'discovery':len(rankings),'research':len(research),'eligibility_inventories':len(inventories),'eligibility_evaluations':len(eligibility),'conversations':len(conversations),'turns':len(effective_turns)},'astra_calls':0,'classifier_inferences':0,'document_embeddings_recomputed':0,'quality_scoring_performed':False},'artifact_sha256':artifact_hashes})
    return summary

def scenario_maps():
    scenarios={x['scenario_id']:x for x in read_lines(INPUT/'scenarios.jsonl')}
    refs={x['scenario_id']:x for x in read_lines(INPUT/'reference-answers.jsonl')}
    return scenarios,refs

def user_profile(sid):
    # Proyección determinista de los hechos ya declarados en los mensajes E01-E08.
    profiles={
      'E01':{'country':'España','entity_type':'entidad jurídica solicitante','application_composition':'individual'},
      'E02':{'country':'España y otros países elegibles','entity_type':'tres entidades jurídicas solicitantes','application_composition':'propuesta conjunta de tres entidades'},
      'E03':{'entity_type':'municipio','region':'Aragón','project':'construcción o rehabilitación de viviendas para alquiler público'},
      'E04':{'entity_type':'entidad privada','region':'Aragón','project':'construcción de viviendas para alquiler público'},
      'E05':{'entity_type':'pyme tecnológica','country':'España','company_age_years':3,'project':'creación o escalado de empresa innovadora'},
      'E06':{'entity_type':'gran empresa tecnológica','country':'España','company_age_years':3,'project':'creación o escalado de empresa innovadora'},
      'E07':{'entity_type':'entidad de investigación','country':'España','project':'investigación colaborativa sobre microbioma de ganado terrestre'},
      'E08':{'entity_type':'entidad de investigación','country':'España','project':'microbioma de fauna silvestre sin ganado terrestre'},
    }
    return {'version':1,'facts':{k:{'value':v,'certainty':'explicit'} for k,v in profiles[sid].items()}}

def main():
    global OUT, INPUT
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--block',choices=['D','R','E','M'],action='append')
    p.add_argument('--config',choices=['A','C'],action='append')
    p.add_argument('--scenario',action='append')
    p.add_argument('--status',action='store_true'); p.add_argument('--resume',action='store_true')
    p.add_argument('--export',action='store_true')
    p.add_argument('--input-dir',type=Path,default=ROOT/'reports/eval-005b')
    p.add_argument('--output-dir',type=Path,default=ROOT/'reports/eval-006')
    a=p.parse_args()
    INPUT=(a.input_dir if a.input_dir.is_absolute() else ROOT/a.input_dir).resolve()
    OUT=(a.output_dir if a.output_dir.is_absolute() else ROOT/a.output_dir).resolve()
    if not a.status and not a.export and (OUT == INPUT or INPUT in OUT.parents):
        raise SystemExit('El directorio de salida debe ser independiente del directorio de entrada.')
    status_path=OUT/'execution-status.json'
    if a.status:
        print(status_path.read_text() if status_path.exists() else '{"state":"not_started"}'); return
    if a.export:
        print(json.dumps(export_reports(),ensure_ascii=False,indent=2)); return
    OUT.mkdir(parents=True,exist_ok=True)
    # Prevent concurrent writers to the operational SQLite database when a
    # long-running terminal session is resumed from another shell.
    lock_handle=(OUT/'.runner.lock').open('a+',encoding='utf-8')
    try: fcntl.flock(lock_handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: raise SystemExit('Ya existe una ejecución EVAL-006 activa; consulta --status y no la dupliques.')
    try: validate_output_directory(OUT,status_path,resume=a.resume)
    except ValueError as exc: raise SystemExit(str(exc)) from exc
    frozen=load_json(ROOT/'reports/eval-005b-fix/frozen-input-verification.json')
    bad=[x['path'] for x in frozen['files'] if not (ROOT/x['path']).is_file() or sha(ROOT/x['path'])!=x['sha256']]
    if bad: raise SystemExit('Entradas congeladas incompatibles: '+', '.join(bad))
    scenarios,refs=scenario_maps(); configs=load_json(INPUT/'experiment-configurations.json')['configurations']
    char=load_json(INPUT/'characterization-manifest.json'); allowed={x['grant_id'] for x in char['entries']}
    selected={x['grant_id']:{'id':x['classification_id'],**{k:x[k] for k in ('context_fingerprint','model_id','prompt_version','classifier_version')}} for x in char['entries']}
    if len(allowed)!=20: raise SystemExit('No hay 20 caracterizaciones congeladas.')
    blocks=a.block or ['R','E','M']; config_ids=a.config or ['A','C']; selected_scenarios=set(a.scenario or [])
    if 'D' in blocks:
        raise SystemExit('Discovery (D) se reutiliza del bloque histórico; no se repite en esta evaluación.')
    identity=run_fingerprint(input_dir=INPUT,blocks=blocks,configs=config_ids,scenarios=selected_scenarios,
        frozen_files={x['path']:x['sha256'] for x in frozen['files']},config_path=ROOT/'config/application.yaml')
    if status_path.exists():
        status=load_json(status_path)
        try: validate_resume(status,identity)
        except ValueError as exc: raise SystemExit(str(exc)) from exc
    else:
        status={'state':'running','entries':{},'run_fingerprint':identity}
    frozen_rows=[{'path':x['path'],'sha256':x['sha256'],'matches':True} for x in frozen['files']]
    write_json(OUT/'frozen-input-verification.json',{'count':len(frozen_rows),'all_match':True,'files':frozen_rows})
    manifest_path=OUT/'execution-manifest.json'
    commit_id=subprocess.run(['git','rev-parse','HEAD'],cwd=ROOT,capture_output=True,text=True,timeout=5).stdout.strip()
    phase={'started_at_utc':datetime.now(timezone.utc).isoformat(),'code_commit':commit_id,'blocks':blocks,'configurations':config_ids,'scenarios':sorted(selected_scenarios) or 'all frozen scenarios'}
    if manifest_path.exists():
        manifest=load_json(manifest_path)
        if manifest.get('run_fingerprint')!=identity:
            raise SystemExit('Manifest incompatible: se rechaza mezclar ejecuciones distintas.')
    else:
        manifest={'source':str(INPUT),'output':str(OUT),'code_commit':commit_id,'run_fingerprint':identity,
            'planned_configurations':['A','C'],'planned_blocks':['R','E','M'],
            'allowed_grant_ids':sorted(allowed),'characterization_ids':{k:v['id'] for k,v in selected.items()},
            'frozen_input_sha256':{x['path']:x['sha256'] for x in frozen['files']},
            'astra_calls':0,'classifier_inferences':0,'document_embeddings_recomputed':0,'phases':[]}
    manifest.setdefault('phases',[]).append(phase)
    manifest['last_phase_at_utc']=phase['started_at_utc']
    write_json(manifest_path,manifest)
    base=ApplicationConfig.load(ROOT/'config/application.yaml'); manifest=CorpusManifest.load(ROOT/'config/corpus.yaml')
    engine=make_engine(base.database); sessions=session_factory(engine)
    status['state']='running'; status['updated_at_utc']=datetime.now(timezone.utc).isoformat(); write_json(status_path,status)
    suspended=False
    for block in blocks:
        ids=([f'D{i:02}' for i in range(1,7)] if block=='D' else [f'R{i:02}' for i in range(1,13)] if block=='R' else [f'E{i:02}' for i in range(1,9)] if block=='E' else [f'M{i:02}' for i in range(1,5)])
        if selected_scenarios: ids=[x for x in ids if x in selected_scenarios]
        if block=='D':
            try:
                check=preflight_runtime(ModelRuntime(base,sessions),base,[],sqlite_engine=engine)
                append_jsonl(OUT/'execution-preflight.jsonl',{'block':block,'configuration_id':'base','status':'passed','checks':check})
            except Exception as exc:
                append_jsonl(OUT/'execution-preflight.jsonl',{'block':block,'configuration_id':'base','status':'suspended','failure_category':failure_category(exc),'error':repr(exc)})
                suspend_execution(status,block=block,error=exc,category=failure_category(exc)); write_json(status_path,status); suspended=True; break
            try:
                app,_,index=activate_experimental_corpus(sessions,base,manifest,allowed,selected)
                app.ensure_embedding_provider()
            except Exception as exc:
                category=failure_category(exc)
                append_jsonl(OUT/'execution-preflight.jsonl',{'block':block,'configuration_id':'base','status':'suspended','failure_category':category,'error':repr(exc)})
                suspend_execution(status,block=block,error=exc,category=category); write_json(status_path,status); suspended=True; break
            for sid in ids:
                key=f'D:{sid}';
                old=status['entries'].get(key)
                if old and old.get('state') in {'completed','partial'}: continue
                if old and old.get('state') in {'suspended','technical_error','provider_error','contract_error'} and not a.resume: continue
                attempt=int(old.get('attempt',0))+1 if old else 1
                q=scenarios[sid]['user_messages'][0]; start=time.perf_counter()
                try:
                    result=app.knowledge.search_grants(q,temporal='active',reference_date=datetime.now(timezone.utc).date().isoformat(),limit=10)
                    row={'scenario_id':sid,'query':q,'filters':{'temporal':'active','reference_date':datetime.now(timezone.utc).date().isoformat()},'results':[{'source':x['grant'].source_id,'official_id':x['grant'].official_id,'title':x['grant'].title,'rank':x['position'],'score':x['score'],'lexical_rank':x.get('lexical_position'),'semantic_rank':x.get('vector_position'),'lexical_score':x.get('lexical_score'),'semantic_score':x.get('vector_score'),'representation_id':x.get('representation_id')} for x in result],'elapsed_ms':(time.perf_counter()-start)*1000,'status':'completed'}
                    row['attempt']=attempt; append_jsonl(OUT/'discovery-results.jsonl',row); status['entries'][key]={'state':'completed','attempt':attempt,'history':([old] if old else [])}
                    append_jsonl(OUT/'execution-attempts.jsonl',{'key':key,'attempt':attempt,'status':'completed','failure_category':None})
                except Exception as e:
                    category=failure_category(e); state='suspended' if category=='infrastructure' else f'{category}_error'
                    append_jsonl(OUT/'discovery-results.jsonl',{'scenario_id':sid,'attempt':attempt,'status':state,'failure_category':category,'error':repr(e)}); status['entries'][key]={'state':state,'attempt':attempt,'history':([old] if old else []),'error':repr(e),'failure_category':category}
                    append_jsonl(OUT/'execution-attempts.jsonl',{'key':key,'attempt':attempt,'status':state,'failure_category':category,'error':repr(e)})
                    if category=='infrastructure': suspended=True
                write_json(status_path,status); print(f'[D] {sid}: {status["entries"][key]["state"]}',flush=True)
                if suspended: break
            if suspended: break
            continue
        for cfgid in (['A'] if block=='M' else config_ids):
            exp=next(x for x in configs if x['id']==cfgid); data=base.model_dump(mode='python')
            for role in ('orchestration','investigation','verification','compliance'): data['models'][role]=exp['roles'][role]
            config=ApplicationConfig.model_validate(data)
            runtime=ModelRuntime(config,sessions)
            role_map={'R':['investigation'],'E':['investigation','verification','compliance'],'M':['orchestration']}
            try:
                check=preflight_runtime(runtime,config,role_map.get(block,[]),sqlite_engine=engine)
                append_jsonl(OUT/'execution-preflight.jsonl',{'block':block,'configuration_id':cfgid,'status':'passed','checks':check})
            except Exception as exc:
                category=failure_category(exc)
                append_jsonl(OUT/'execution-preflight.jsonl',{'block':block,'configuration_id':cfgid,'status':'suspended','failure_category':category,'error':repr(exc)})
                suspend_execution(status,block=block,error=exc,configuration_id=cfgid,category=category)
                write_json(status_path,status); suspended=True; break
            try:
                app,_,_=activate_experimental_corpus(sessions,config,manifest,allowed,selected); app.pipeline.retrieval.selected_characterization_ids=selected
                if block in {'R','E'}: app.ensure_embedding_provider()
            except Exception as exc:
                category=failure_category(exc)
                append_jsonl(OUT/'execution-preflight.jsonl',{'block':block,'configuration_id':cfgid,'status':'suspended','failure_category':category,'error':repr(exc)})
                suspend_execution(status,block=block,error=exc,configuration_id=cfgid,category=category); write_json(status_path,status); suspended=True; break
            if suspended: break
            inventory_cache={}
            if block=='E' and (OUT/'eligibility-inventories.jsonl').exists():
                for saved in read_lines(OUT/'eligibility-inventories.jsonl'):
                    result=saved.get('result')
                    if saved.get('configuration_id')==cfgid and saved.get('grant_id') and isinstance(result,dict) and result.get('status') in {'completed','partial'} and saved.get('status') in {'completed','partial'}:
                        inventory_cache[(cfgid,saved['grant_id'])]=result
            for sid in ids:
                key=f'{block}:{cfgid}:{sid}'
                old=status['entries'].get(key)
                if old and old.get('state') in {'completed','partial'}: continue
                if old and old.get('state') in {'suspended','technical_error','provider_error','contract_error'} and not a.resume: continue
                attempt=int(old.get('attempt',0))+1 if old else 1
                ref=refs[sid]; official=ref.get('reference_official_ids',[None])[0]
                with sessions() as s: grant=s.scalar(select(Grant).where(Grant.official_id==official))
                if grant is None or grant.id not in allowed: raise RuntimeError(f'{sid} convoc. fuera del universo: {official}')
                conversation=app.create_conversation(); cid=conversation['conversation_id']; t0=time.perf_counter()
                try:
                    if block in {'R','E'}:
                        rp,_=runtime.role_provider('investigation',conversation_id=cid)
                        lim=config.inference.per_role.get('investigation',{})
                        objective=scenarios[sid]['user_messages'][0] if block=='R' else 'Investigar requisitos de elegibilidad'
                        cache_key=(cfgid,grant.id)
                        reused_inventory=block=='E' and cache_key in inventory_cache
                        if reused_inventory:
                            inv=inventory_cache[cache_key]
                        else:
                            inv=investigate(knowledge=app.knowledge,source=grant.source_id,identifier=official,objective=objective,provider=rp,model=exp['roles']['investigation'],scope='focused' if block=='R' else 'eligibility',max_iterations=12,context_window=lim.get('context_tokens',config.inference.context_tokens),max_tokens=lim.get('max_output_tokens',config.inference.max_output_tokens),conversation_id=cid)
                            if block=='E': inventory_cache[cache_key]=inv
                        row={'scenario_id':sid,'configuration_id':cfgid,'conversation_id':cid,'attempt':attempt,'grant_id':grant.id,'official_id':official,'objective':objective,'status':inv.get('status'),'result':inv,'elapsed_ms':(time.perf_counter()-t0)*1000}
                        if block=='R': append_jsonl(OUT/'research-results.jsonl',row)
                        else:
                            row['reused_for_profile_pair']=reused_inventory
                            append_jsonl(OUT/'eligibility-inventories.jsonl',row)
                            for finding in inv.get('findings',[]): append_jsonl(OUT/'eligibility-requirements.jsonl',{'scenario_id':sid,'configuration_id':cfgid,'inventory_id':inv.get('evaluation_id'),'requirement':finding})
                            if inv.get('status') in {'completed','partial'}:
                                vp,_=runtime.role_provider('verification',conversation_id=cid); cp,_=runtime.role_provider('compliance',conversation_id=cid)
                                result=EligibilityService(app.knowledge,verifier_provider=vp,compliance_provider=cp).assess(inv['evaluation_id'],user_profile(sid),conversation_id=cid)
                                append_jsonl(OUT/'eligibility-results.jsonl',{'scenario_id':sid,'configuration_id':cfgid,'conversation_id':cid,'attempt':attempt,'inventory_id':inv['evaluation_id'],'result':result})
                                for v in result.get('verifications',[]): append_jsonl(OUT/'eligibility-verifications.jsonl',{'scenario_id':sid,'configuration_id':cfgid,'verification':v})
                        status['entries'][key]={'state':inv.get('status'),'attempt':attempt,'history':([old] if old else []),'conversation_id':cid,'evaluation_id':inv.get('evaluation_id')}
                    else:
                        turns=[]
                        for seq,msg in enumerate(scenarios[sid]['user_messages'],1):
                            print(f'[{cfgid}/{sid}] turno {seq}/{len(scenarios[sid]["user_messages"])}',flush=True)
                            res=app.run_assistant_turn(conversation_id=cid,message=msg)
                            turns.append({'turn':seq,'message':msg,'result':res,'trace':app.conversation_data(cid,debug_turn_id=res.get('turn_id'),include_artifacts=True)})
                            append_jsonl(OUT/'turn-results.jsonl',{'scenario_id':sid,'configuration_id':cfgid,'conversation_id':cid,**turns[-1]})
                        export=OUT/'conversation-exports'/f'{cfgid}-{sid}-{cid}.zip'; export.parent.mkdir(exist_ok=True); export.write_bytes(app.export_conversation(cid))
                        export_path=str(export.relative_to(ROOT)) if export.is_relative_to(ROOT) else str(export)
                        append_jsonl(OUT/'conversation-results.jsonl',{'scenario_id':sid,'configuration_id':cfgid,'conversation_id':cid,'attempt':attempt,'turn_count':len(turns),'export_path':export_path,'state':'completed'})
                        status['entries'][key]={'state':'completed','attempt':attempt,'history':([old] if old else []),'conversation_id':cid}
                    technical_failures=conversation_failures(sessions,cid)
                    infrastructure_failures=[x for x in technical_failures if x['failure_category']=='infrastructure']
                    technical_error=bool(technical_failures)
                    append_jsonl(OUT/'execution-attempts.jsonl',{'key':key,'attempt':attempt,
                        'status':'suspended' if infrastructure_failures else 'technical_error' if technical_error else status['entries'][key]['state'],
                        'technical_failures':technical_failures})
                    if technical_error:
                        status['entries'][key].update(state='suspended' if infrastructure_failures else 'technical_error',
                            failure_category='infrastructure' if infrastructure_failures else 'provider_or_contract',
                            technical_failures=technical_failures)
                    if infrastructure_failures:
                        status['entries'][key].update(state='suspended',failure_category='infrastructure',
                            error=infrastructure_failures[0]['error'])
                        suspend_execution(status,block=block,error=infrastructure_failures[0]['error'],
                            configuration_id=cfgid,scenario_id=sid)
                        suspended=True
                except Exception as e:
                    fname={'R':'research-results.jsonl','E':'eligibility-inventories.jsonl','M':'conversation-results.jsonl'}[block]
                    category=failure_category(e); state='suspended' if category=='infrastructure' else f'{category}_error'
                    append_jsonl(OUT/fname,{'scenario_id':sid,'configuration_id':cfgid,'conversation_id':cid,'status':state,'failure_category':category,'error':repr(e),'attempt':attempt})
                    append_jsonl(OUT/'execution-attempts.jsonl',{'key':key,'attempt':attempt,'status':state,'failure_category':category,'error':repr(e)})
                    status['entries'][key]={'state':state,'attempt':attempt,'history':([old] if old else []),'conversation_id':cid,'error':repr(e),'failure_category':category}
                    if category=='infrastructure': suspended=True
                write_json(status_path,status); print(f'[{cfgid}/{sid}] {status["entries"][key]["state"]}',flush=True)
                if suspended: break
            if suspended: break
        if suspended: break
    has_errors=any(str(row.get('state','')).endswith('_error') or row.get('state')=='technical_error' for row in status.get('entries',{}).values())
    status['state']='suspended' if suspended else 'completed_with_failures' if has_errors else 'completed'
    status['updated_at_utc']=datetime.now(timezone.utc).isoformat(); write_json(status_path,status)
    metrics=export_reports()
    status_ref=str(status_path.relative_to(ROOT)) if status_path.is_relative_to(ROOT) else str(status_path)
    write_json(OUT/'evaluation-ready-manifest.json',{'state':'ready_for_eval007' if status['state']=='completed' else 'partial_or_suspended','status_path':status_ref,'outputs':['research-results.jsonl','eligibility-inventories.jsonl','eligibility-results.jsonl','eligibility-requirements.jsonl','eligibility-verifications.jsonl','conversation-results.jsonl','turn-results.jsonl','turn-results-effective.jsonl'],'effective_counts':metrics.get('effective',{}),'raw_attempt_counts':metrics.get('attempts',{}),'quality_scoring_performed':False,'metrics':metrics})
    engine.dispose()

if __name__=='__main__': main()
