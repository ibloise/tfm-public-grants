from __future__ import annotations

import csv, json, random, sys, time, uuid, hashlib, subprocess
from collections import Counter, defaultdict
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from public_grants.classification.semantic_evaluation import (
    OPEN_FIELDS, JUDGE_SCHEMA, SCHEMA_VERSION, SYSTEM_PROMPT, FIELD_DEFINITIONS, judge_messages,
    validate_judgments, fingerprint,
)
from public_grants.classification.context import classification_context_fingerprint

BASE = ROOT / "reports/eval-003"
OUT = ROOT / "reports/eval-004a"
OUT.mkdir(parents=True, exist_ok=True)
MODELS = [json.loads(p.read_text())["model"] for p in (BASE / "runs").glob("*.json")]
CAT_FIELDS = ("participation_mode", "funding_type")
ECFC = "LIFE-2025-CET-EUCF"
SEED = 20261213

def load():
    refs = json.loads((BASE / "reference-gold-silver.json").read_text())
    model_manifest=json.loads((BASE/'model-manifest.json').read_text())
    technical=json.loads((BASE/'technical-metrics.json').read_text())
    source_repro=json.loads((BASE/'reproducibility.json').read_text())
    annotations = {(x["identifier"], x["field"]): x for x in refs["annotations"]}
    predictions = [json.loads(x) for x in (BASE / "predictions.jsonl").read_text().splitlines() if x.strip()]
    runs = {}
    for path in (BASE / "runs").glob("*.json"):
        run = json.loads(path.read_text())
        if run.get("count") != 20 or run.get("issues", {}).get("missing") or run.get("issues", {}).get("incomplete") or run.get("issues", {}).get("ambiguous"):
            raise ValueError(f"Export incompleta: {path}")
        for item in run["items"]:
            runs[(run["model"], item["identifier"])] = item
    run_models={model for model,_identifier in runs}
    declared_models={x.get('requested_name') or x.get('effective_name') for x in model_manifest.get('models',[])}
    if run_models!=declared_models or run_models!=set(technical.get('by_model',{})) or run_models!=set(source_repro.get('models',[])):
        raise ValueError("La identidad de modelos no coincide entre manifest, métricas, reproducibilidad y runs.")
    if technical.get('planned_models')!=8 or technical.get('planned_convocations_per_model')!=20 or technical.get('planned_annotations')!=1280:
        raise ValueError("Dimensiones de technical-metrics.json incompatibles con EVAL-004A.")
    for model,metrics in technical['by_model'].items():
        if metrics.get('planned')!=20 or metrics.get('complete')!=20 or metrics.get('failed')!=0:
            raise ValueError(f"technical-metrics.json no confirma 20 predicciones completas para {model}.")
    for model in run_models:
        run_fps={item['context_fingerprint'] for (candidate,_),item in runs.items() if candidate==model}
        declared_fps=set(source_repro.get('context_fingerprint_sets',{}).get(model,[]))
        if run_fps!=declared_fps:
            raise ValueError(f"Fingerprint de contexto no coincide con reproducibility.json para {model}.")
    rows=[]
    for p in predictions:
        a=annotations[(p["grant_identifier"],p["field"])]
        run=runs[(p["model_candidate"],p["grant_identifier"])]
        if p["context_fingerprint"] != a["context_fingerprint"] or p["context_fingerprint"] != run["context_fingerprint"]:
            raise ValueError(f"Context fingerprint mismatch: {p['grant_identifier']}")
        if a["reference_value"] != p["reference_value"] or run["result"][p["field"]] != p["generated_value"]:
            raise ValueError(f"Prediction/reference mismatch: {p['grant_identifier']} {p['field']}")
        ctx=run["context"]
        if classification_context_fingerprint(ctx, run.get("context_trace")) != p["context_fingerprint"]:
            raise ValueError(f"Frozen context fingerprint invalid: {p['grant_identifier']}")
        rows.append({"pair_id": hashlib.sha256(f"{p['model_candidate']}|{p['grant_identifier']}|{p['field']}".encode()).hexdigest()[:20],
          "model":p["model_candidate"],"identifier":p["grant_identifier"],"source":p["source"],"title":p["title"],"field":p["field"],
          "reference":p["reference_value"],"level":p["reference_level"],"candidate":p["generated_value"],"status":p["inference_status"],
          "context":ctx,"context_fingerprint":p["context_fingerprint"],"chunks":[d["chunk_id"] for d in ctx.get("documents",[])],
          "evidence_references":p.get("evidence_references",[]),"annotation_id":a["annotation_id"]})
    if len(rows)!=1280: raise ValueError(f"Expected 1280 prediction pairs, got {len(rows)}")
    input_hashes={name:hashlib.sha256((BASE/name).read_bytes()).hexdigest() for name in ('reference-gold-silver.json','predictions.jsonl','model-manifest.json','technical-metrics.json','reproducibility.json')}
    return refs, rows, input_hashes

def abstain(v): return v is None or v=="unknown" or v=="" or v==[]

def categorical(rows):
    cats=defaultdict(lambda: Counter()); exact=[]
    grouped=defaultdict(list)
    for r in rows:
        if r['field'] not in CAT_FIELDS: continue
        key=(r['model'],r['field'],r['source'],r['level'])
        truth,pred=r['reference'],r['candidate']; hit=truth==pred
        ab=abstain(pred); refab=abstain(truth)
        entry={k:r[k] for k in ('pair_id','model','identifier','source','title','field','reference','level','candidate','status','context_fingerprint')}
        entry.update(exact_match=hit,prediction_abstention=ab,reference_abstention=refab,matching_abstention=ab and refab,
          informed_prediction_vs_unknown_reference=(not ab and refab),unknown_prediction_vs_informed_reference=(ab and not refab))
        exact.append(entry); grouped[key].append((truth,pred,entry))
    metrics=[]; matrices={}
    for key, vals in grouped.items():
        labels=sorted({str(x) for t,p,_ in vals for x in (t,p)})
        matrix={t:{p:0 for p in labels} for t in labels}
        for t,p,_ in vals: matrix[str(t)][str(p)]+=1
        per={}
        f1s=[]
        for c in labels:
            tp=matrix[c][c]; support=sum(matrix[c].values()); predicted=sum(matrix[t][c] for t in labels)
            prec=tp/predicted if predicted else 0; rec=tp/support if support else 0; f=2*prec*rec/(prec+rec) if prec+rec else 0
            per[c]={"precision":prec,"recall":rec,"f1":f,"support":support,"predicted":predicted}
            if support: f1s.append(f)
        n=len(vals); eq=sum(t==p for t,p,_ in vals)
        m={"model":key[0],"field":key[1],"source":key[2],"reference_level":key[3],"observations":n,"exact_matches":eq,"exact_agreement":eq/n if n else None,
           "confusion_matrix":matrix,"per_category":per,"macro_f1_supported_categories_only":sum(f1s)/len(f1s) if f1s else None,
           "macro_f1_policy":"average categories with reference support > 0; unsupported categories excluded",
           "prediction_abstentions":sum(e['prediction_abstention'] for _,_,e in vals),"matching_abstentions":sum(e['matching_abstention'] for _,_,e in vals),
           "informed_prediction_vs_unknown_reference":sum(e['informed_prediction_vs_unknown_reference'] for _,_,e in vals),"unknown_prediction_vs_informed_reference":sum(e['unknown_prediction_vs_informed_reference'] for _,_,e in vals)}
        metrics.append(m); matrices["|".join(key)]=matrix
    return exact,metrics,matrices

def write_json(path,obj): path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n")

def sample(rows, count, seed, excluded_grants=None, calibration=False):
    rng=random.Random(seed); pool=[r for r in rows if r['field'] in OPEN_FIELDS and (not excluded_grants or r['identifier'] not in excluded_grants)]
    # Greedy max-coverage stratification. Calibration favors inclusion of ECFC and abstentions.
    chosen=[]; remaining=pool[:]; covered=Counter()
    if calibration:
        ecfc=[r for r in remaining if r['identifier']==ECFC and r['field']=='funding_type']
        if ecfc: chosen.append(ecfc[0]); remaining.remove(ecfc[0])
    rng.shuffle(remaining)
    field_quota=count//len(OPEN_FIELDS)
    model_quota=count//8
    while len(chosen)<count:
        field_counts=Counter(x['field'] for x in chosen)
        model_counts=Counter(x['model'] for x in chosen)
        grant_counts=Counter(x['identifier'] for x in chosen)
        eligible=[r for r in remaining if field_counts[r['field']]<field_quota and model_counts[r['model']]<model_quota and (not calibration or grant_counts[r['identifier']]<6)]
        if not eligible:
            raise ValueError(f"No quedan filas que satisfagan cuotas de muestra: {count}, {len(chosen)}")
        def score(r):
            return (sum(covered[k]==0 for k in [("field",r['field']),("model",r['model']),("source",r['source']),("level",r['level'])])
              + (2 if calibration and abstain(r['candidate']) and covered[("abstain",True)]==0 else 0)
              + (2 if calibration and r['candidate']!=r['reference'] and covered[("discrepancy",True)]<8 else 0)
              + (2 if calibration and r['identifier']==ECFC else 0)
              + (4 if calibration and grant_counts[r['identifier']] else 0) + rng.random()*.01)
        best=max(eligible,key=score); chosen.append(best); remaining.remove(best)
        for k in [("field",best['field']),("model",best['model']),("source",best['source']),("level",best['level'])]: covered[k]+=1
        covered[("abstain",abstain(best['candidate']))]+=1
        covered[("discrepancy",best['candidate']!=best['reference'])]+=1
    return chosen

def export_xlsx(sample_rows,path):
    wb=Workbook(); ws=wb.active; ws.title="Revisión humana"
    headers=["Identificador estable del par","ID convocatoria","Fuente","Título","Campo","Referencia","Predicción candidata","Contexto documental exacto","Fragmentos y referencias","Valoración humana","Tipos de error","Observaciones"]
    ws.append(headers)
    for r in sample_rows:
        context={"metadata":r['context'].get('metadata'),"chunks":r['context'].get('documents',[])}
        ws.append([r['pair_id'],r['identifier'],r['source'],r['title'],r['field'],json.dumps(r['reference'],ensure_ascii=False),json.dumps(r['candidate'],ensure_ascii=False),json.dumps(context,ensure_ascii=False),json.dumps(r['evidence_references'],ensure_ascii=False),"pendiente","",""])
    for c in ws[1]: c.font=Font(bold=True,color="FFFFFF"); c.fill=PatternFill("solid",fgColor="1F4E78"); c.alignment=Alignment(wrap_text=True,vertical="top")
    for i,w in enumerate([25,34,12,44,22,44,44,90,70,25,40,50],1): ws.column_dimensions[get_column_letter(i)].width=w
    ws.freeze_panes="A2"; ws.auto_filter.ref=ws.dimensions
    dv=DataValidation(type="list",formula1='"pendiente,correcto,parcialmente_correcto,incorrecto,indeterminado"'); ws.add_data_validation(dv); dv.add(f"J2:J{ws.max_row}")
    for row in ws.iter_rows(min_row=2):
        for c in row: c.alignment=Alignment(wrap_text=True,vertical="top")
    wb.save(path)

def main():
    # Keep the already-reviewed samples and workbooks immutable. Once frozen
    # artifacts exist, validate them through the FIX loader and require the
    # checkpointed runner, which never regenerates them.
    frozen = [OUT / name for name in (
        "calibration-sample.json", "validation-sample.json", "sample-id-manifest.json",
        "calibration-human-review.xlsx", "validation-human-review.xlsx",
    )]
    existing = [path.exists() for path in frozen]
    if any(existing):
        if not all(existing):
            raise RuntimeError("Conjunto de muestras/XLSX congelados parcial; se aborta sin sobrescribir.")
        import importlib.util

        fix_script = ROOT / "reports/eval-004a-fix/run_eval_004a_fix.py"
        spec = importlib.util.spec_from_file_location("eval004a_fix_validator", fix_script)
        module = importlib.util.module_from_spec(spec)
        if spec is None or spec.loader is None:
            raise RuntimeError("No se pudo cargar el validador de artefactos congelados EVAL-004A-FIX.")
        spec.loader.exec_module(module)
        module.load_frozen_inputs()
        raise RuntimeError("Muestras y XLSX existentes validados y preservados; utilice run_eval_004a_fix.py para reanudar el juez.")
    refs,rows,input_hashes=load()
    cat,metrics,matrices=categorical(rows)
    if len(cat)!=320 or sum(x['level']=='gold' for x in cat)!=80 or sum(x['level']=='silver' for x in cat)!=240:
        raise ValueError("El conjunto categórico no coincide con las dimensiones declaradas.")
    (OUT/'categorical-predictions.jsonl').write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in cat))
    write_json(OUT/'categorical-metrics.json',{"n":len(cat),"metrics":metrics})
    write_json(OUT/'confusion-matrices.json',matrices)
    comp=[]
    for model in MODELS:
        for field in CAT_FIELDS:
            vals=[x for x in cat if x['model']==model and x['field']==field]
            comp.append({"model":model,"field":field,"n":len(vals),"exact_matches":sum(x['exact_match'] for x in vals),"exact_agreement":sum(x['exact_match'] for x in vals)/len(vals) if vals else None})
    with (OUT/'categorical-model-comparison.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=comp[0].keys()); w.writeheader(); w.writerows(comp)
    # Sensitivity is isolated to the single preregistered ECFC funding_type item.
    sens=[]
    for r in cat:
        if r['identifier']==ECFC and r['field']=='funding_type':
            sens.append({**r,"primary_exact_match":r['exact_match'],"sensitivity_accepted_values":["unknown","grant"],"sensitivity_match":r['candidate'] in ("unknown","grant"),"note":"Gold original remains unknown; exception applies only to this preidentified case."})
    write_json(OUT/'sensitivity-analysis.json',{"case":ECFC,"field":"funding_type","original_reference":"unknown","sensitivity_accepted_values":["unknown","grant"],"items":sens})
    sem=[r for r in rows if r['field'] in OPEN_FIELDS]
    if len(sem)!=960 or sum(r['level']=='gold' for r in sem)!=240 or sum(r['level']=='silver' for r in sem)!=720:
        raise ValueError("El conjunto semántico no coincide con las dimensiones declaradas.")
    calibration=sample(sem,24,SEED,calibration=True)
    validation=sample(sem,48,SEED+1,excluded_grants={x['identifier'] for x in calibration})
    for name,s in [('calibration-sample.json',calibration),('validation-sample.json',validation)]: write_json(OUT/name,[{k:v for k,v in x.items() if k!='context'}|{"context":x['context']} for x in s])
    export_xlsx(calibration,OUT/'calibration-human-review.xlsx'); export_xlsx(validation,OUT/'validation-human-review.xlsx')
    ids={r['pair_id']: {k:r[k] for k in ('model','identifier','field','source','level')} for r in calibration+validation}
    write_json(OUT/'sample-id-manifest.json',ids)
    prompt_fp=fingerprint({"system":SYSTEM_PROMPT,"field_definitions":FIELD_DEFINITIONS,"schema":JUDGE_SCHEMA,"version":SCHEMA_VERSION})
    write_json(OUT/'judge-configuration.json',{"provider":"codex_cli","model":"gpt-6-astra","reasoning_effort":"high","schema_version":SCHEMA_VERSION,"schema":JUDGE_SCHEMA,"prompt_fingerprint":prompt_fp,"system_prompt":SYSTEM_PROMPT,"original_classifier_field_definitions":FIELD_DEFINITIONS,"tools_disabled":["shell_tool","apps","web_search"],"requested_grouping":"one call per model and grant, jointly judging requested fields"})
    # Run only the frozen 24 calibration pairs, grouping same model/grant.
    from public_grants.llm.providers import CodexCLIProvider, GenerationRequest
    provider=CodexCLIProvider(model='gpt-6-astra',reasoning_effort='high')
    groups=defaultdict(list)
    for r in calibration: groups[(r['model'],r['identifier'])].append(r)
    result_path=OUT/'calibration-judge-results.jsonl'
    outputs=[json.loads(line) for line in result_path.read_text().splitlines() if line.strip()] if result_path.exists() else []
    counts=Counter(x['status'] for x in outputs)
    if not result_path.exists(): result_path.write_text('')
    for (model,identifier),group in groups.items():
        sample_row=group[0]; fields=[r['field'] for r in group]
        ann={a['field']:a['reference_value'] for a in refs['annotations'] if a['identifier']==identifier}
        cand={r['field']:r['candidate'] for r in group}
        messages=judge_messages(identifier=identifier,title=sample_row['title'],context=sample_row['context'],reference=ann,candidate=cand,fields=fields)
        call_prompt_fp=fingerprint({"messages":messages,"schema":JUDGE_SCHEMA,"schema_version":SCHEMA_VERSION})
        pair_ids=[r['pair_id'] for r in group]
        reusable=any(x.get('status')=='complete' and tuple(x.get('pair_ids',[]))==tuple(pair_ids)
          and x.get('context_fingerprint')==sample_row['context_fingerprint']
          and x.get('prompt_fingerprint')==call_prompt_fp
          and x.get('judge_model')=='gpt-6-astra' and x.get('schema_version')==SCHEMA_VERSION
          and x.get('requested_fields')==fields for x in outputs)
        if reusable: continue
        started=time.perf_counter(); result=provider.generate(GenerationRequest(model='gpt-6-astra',messages=messages,json_schema=JUDGE_SCHEMA,timeout_seconds=300,max_tokens=2200,prompt_id=prompt_fp)); elapsed=(time.perf_counter()-started)*1000
        record={"evaluation_run_id":str(uuid.uuid4()),"pair_ids":pair_ids,"model_candidate_hidden_from_prompt":True,"grant_identifier":identifier,"requested_fields":fields,"provider":"codex_cli","judge_model":"gpt-6-astra","reasoning_effort":"high","context_fingerprint":sample_row['context_fingerprint'],"prompt_fingerprint":call_prompt_fp,"schema_version":SCHEMA_VERSION,"latency_ms":elapsed,"input_tokens":result.input_tokens,"output_tokens":result.output_tokens,"reasoning_tokens":result.reasoning_tokens,"status":"error","error":result.error}
        if not result.error:
            try:
                payload=json.loads(result.response)
                judgments=validate_judgments(payload,fields,set(sample_row['chunks']))
                record.update(status="complete",error=None,judgments=judgments)
                counts['valid_fields']+=len(judgments)
            except Exception as e: record['contract_error']={"type":type(e).__name__,"message":str(e)}
        outputs.append(record); counts[record['status']]+=1
        with result_path.open('a') as result_file:
            result_file.write(json.dumps(record,ensure_ascii=False)+'\n')
    latest_attempt={pid:attempt for attempt in outputs for pid in attempt.get('pair_ids',[])}
    for attempt in outputs:
        later={latest_attempt[pid]['evaluation_run_id'] for pid in attempt.get('pair_ids',[]) if pid in latest_attempt and latest_attempt[pid]['evaluation_run_id']!=attempt['evaluation_run_id'] and latest_attempt[pid].get('status')=='complete'}
        if later:
            attempt['superseded_by_evaluation_run_ids']=sorted(later)
    result_path.write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in outputs))
    try: version=subprocess.run(['codex','--version'],capture_output=True,text=True,timeout=10).stdout.strip()
    except Exception: version=None
    final_by_pair={}
    for attempt in outputs:
        for pair_id in attempt.get('pair_ids',[]): final_by_pair[pair_id]=attempt
    successful_pairs=sum(x.get('status')=='complete' for x in final_by_pair.values())
    write_json(OUT/'reproducibility.json',{"source_artifacts_sha256":input_hashes,"context_fingerprints_verified":True,"model_identity_crosschecks_verified":True,"technical_metrics_crosschecks_verified":True,"prediction_pairs":len(rows),"categorical_comparisons":len(cat),"semantic_pairs":len(sem),"calibration_pairs":len(calibration),"validation_pairs":len(validation),"seed":SEED,"validation_disjoint_grants_from_calibration":not bool({x['identifier'] for x in calibration}&{x['identifier'] for x in validation}),"judge_cli_version":version,"pilot_call_attempts":len(outputs),"pilot_final_pairs_complete":successful_pairs,"pilot_final_pairs_pending":len(calibration)-successful_pairs,"pilot_attempt_status_counts":dict(counts),"pilot_latency_ms_total":sum(x.get('latency_ms',0) or 0 for x in outputs),"pilot_input_tokens_total":sum(x.get('input_tokens',0) or 0 for x in outputs),"pilot_output_tokens_total":sum(x.get('output_tokens',0) or 0 for x in outputs),"pilot_reasoning_tokens_total":sum(x.get('reasoning_tokens',0) or 0 for x in outputs),"created_at":time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())})
    print(json.dumps({"categorical":len(cat),"calibration":len(calibration),"validation":len(validation),"calls":len(outputs),"pilot_status":dict(counts),"models":MODELS},ensure_ascii=False))

if __name__=='__main__': main()
