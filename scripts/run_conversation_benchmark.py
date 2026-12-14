"""Ejecutor serial EVAL-005B sobre ApplicationService y el corpus operativo."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import yaml
from sqlalchemy import select

from public_grants.application import ApplicationService
from public_grants.persistence.config import ApplicationConfig, CorpusManifest
from public_grants.persistence.database import make_engine, session_factory
from public_grants.persistence.models import (
    ChunkEmbedding, DocumentObject, DocumentRepresentation, Grant,
    GrantClassification, GrantEmbedding, GrantLexicalIndex, GrantSearchRepresentation,
)

ROOT=Path(__file__).resolve().parents[1]
DEFAULT_INPUT=ROOT/"reports/eval-005b"
OUT=DEFAULT_INPUT
INPUT=DEFAULT_INPUT
EXPORTS=OUT/"conversation-exports"


def load_json(path): return json.loads(path.read_text(encoding="utf-8"))
def read_lines(path): return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
def write_json(path,value): path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
def write_lines(path,rows): path.write_text("".join(json.dumps(x,ensure_ascii=False,separators=(",",":"))+"\n" for x in rows),encoding="utf-8")
def fingerprint(value): return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(",",":"),default=str).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def retryable_provider_failure(conversation_id, turn_rows):
    transient = {"ReadTimeout", "ConnectTimeout", "Timeout", "ConnectionError", "ProviderUnavailable"}
    for turn in turn_rows:
        if turn.get("conversation_id") != conversation_id:
            continue
        for inference in ((turn.get("trace") or {}).get("inferences") or []):
            error = inference.get("error")
            if isinstance(error, str):
                try: error = json.loads(error)
                except ValueError: error = {"message": error}
            if isinstance(error, dict) and error.get("type") in transient:
                return True
    return False


def db_fingerprint(sessions):
    from public_grants.persistence.models import Chunk, GrantCapture, IndexedDocument, GrantEmbedding
    tables=(Grant,GrantCapture,DocumentObject,DocumentRepresentation,IndexedDocument,Chunk,ChunkEmbedding,GrantClassification,GrantSearchRepresentation,GrantEmbedding,GrantLexicalIndex)
    payload={}
    with sessions() as s:
        for model in tables:
            payload[model.__tablename__]=s.scalar(select(__import__("sqlalchemy").func.count()).select_from(model))
        payload["chunk_ids_sha256"]=fingerprint(sorted(s.scalars(select(Chunk.id))))
        payload["chunk_embedding_ids_sha256"]=fingerprint(sorted(s.scalars(select(ChunkEmbedding.id))))
        payload["document_object_hashes_sha256"]=fingerprint(sorted(s.scalars(select(DocumentObject.sha256))))
    return payload


def activate_experimental_corpus(sessions, base_config, manifest, selected_ids, selected_characterizations):
    config_data=base_config.model_dump(mode="python")
    config_data["classification_context"]["mode"]="rag"
    config=ApplicationConfig.model_validate(config_data)
    app=ApplicationService(config,manifest,sessions,allowed_grant_ids=selected_ids,conversation_scoped_investigation_reuse=True)
    app.pipeline.retrieval.selected_characterization_ids=selected_characterizations
    # Resolución exacta antes de indexar: se verifica en cada llamada la clave y huella congeladas.
    with sessions() as s:
        for grant_id,expected in selected_characterizations.items():
            grant=s.get(Grant,grant_id)
            if app.pipeline.retrieval.current_characterization(s,grant).id!=expected["id"]:
                raise RuntimeError(f"El resolver no selecciona la caracterización congelada para {grant.official_id}.")
    before=db_fingerprint(sessions)
    # EVAL-005B ya activó las representaciones RAG congeladas. Aquí solo
    # verificamos su identidad; no se cargan modelos ni se recalculan vectores.
    active_representations=verify_search_representations(app,sessions,selected_characterizations)
    after=db_fingerprint(sessions)
    if before!=after:
        raise RuntimeError("La verificación experimental modificó el corpus o alguna representación congelada.")
    state={"before":before,"after":after,"database_unchanged_dimensions":["document_objects","document_representations","indexed_documents","chunks","chunk_embeddings","grant_classifications","grant_search_representations","grant_embeddings","grant_lexical_index"],"embedding_generation":"not invoked; frozen active representations verified","representations":active_representations}
    return app,config,state


def verify_search_representations(app,sessions,selected_characterizations):
    from public_grants.classification.context import bounded_classification_context,grant_representation
    output=[]
    with sessions() as s:
        for grant_id,expected in selected_characterizations.items():
            grant=s.get(Grant,grant_id)
            char=app.pipeline.retrieval.current_characterization(s,grant)
            context=bounded_classification_context(grant,context_window=8192,max_tokens=1200)
            body,fp=grant_representation(grant,char,context=context)
            rep=s.scalar(select(GrantSearchRepresentation).where(GrantSearchRepresentation.grant_id==grant_id,GrantSearchRepresentation.fingerprint==fp))
            if rep is None or rep.text!=body: raise RuntimeError(f"Representación semántica desactualizada: {grant.official_id}")
            lexical=s.scalar(select(GrantLexicalIndex).where(GrantLexicalIndex.grant_id==grant_id,GrantLexicalIndex.representation_id==rep.id))
            vector=s.scalar(select(GrantEmbedding).where(GrantEmbedding.grant_id==grant_id,GrantEmbedding.representation_id==rep.id))
            if not lexical or not vector or vector.representation_hash!=fp: raise RuntimeError(f"Índice léxico/vectorial incompleto: {grant.official_id}")
            output.append({"official_id":grant.official_id,"grant_id":grant_id,"characterization_id":char.id,"characterization_fingerprint":char.context_fingerprint,"representation_id":rep.id,"representation_fingerprint":fp,"lexical_index_id":lexical.id,"embedding_id":vector.id,"embedding_profile_id":vector.profile_id,"embedding_representation_hash":vector.representation_hash})
    return output


def object_data(value):
    if value is None or isinstance(value,(str,int,float,bool)):return value
    if isinstance(value,dict):return {str(k):object_data(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [object_data(v) for v in value]
    if hasattr(value,"model_dump"):return object_data(value.model_dump(mode="json"))
    if hasattr(value,"__dict__"):return {k:object_data(v) for k,v in vars(value).items() if not k.startswith("_")}
    return str(value)


def embedding_execution_mode(index_state):
    """Indica si el ejecutor calculó embeddings de índice o solo los verificó."""
    return index_state.get("embedding_device") or "not_computed"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--pilot",action="store_true",help="4 escenarios, 3 configuraciones")
    group.add_argument("--full",action="store_true",help="30 escenarios, 3 configuraciones; reutiliza el piloto compatible")
    group.add_argument("--status",action="store_true",help="Muestra estado persistido de ejecución")
    parser.add_argument("--input-dir",default=str(DEFAULT_INPUT),help="Directorio de artefactos congelados EVAL-005B")
    parser.add_argument("--output-dir",default=None,help="Directorio de resultados; permite conservar intactos los artefactos fuente")
    parser.add_argument("--config",choices=["A","B","C"],action="append")
    parser.add_argument("--scenario",action="append")
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--export",action="store_true")
    args=parser.parse_args()
    global OUT, INPUT, EXPORTS
    INPUT=Path(args.input_dir).resolve()
    OUT=Path(args.output_dir).resolve() if args.output_dir else INPUT
    EXPORTS=OUT/"conversation-exports"
    OUT.mkdir(parents=True,exist_ok=True)
    frozen_path=ROOT/"reports/eval-005b-fix/frozen-input-verification.json"
    frozen=None
    if INPUT==DEFAULT_INPUT and frozen_path.exists():
        frozen=load_json(frozen_path)
        mismatches=[]
        for item in frozen.get("files",[]):
            path=ROOT/item["path"]
            if not path.is_file() or file_hash(path)!=item["sha256"]:
                mismatches.append(item["path"])
        if mismatches:
            raise RuntimeError("Las entradas congeladas EVAL-005B no coinciden: "+", ".join(mismatches))
    status_path=OUT/"execution-status.json"
    if args.status:
        print(status_path.read_text(encoding="utf-8") if status_path.exists() else '{"state":"not_started"}')
        return
    if not args.resume and status_path.exists():
        raise SystemExit("Ya existe una ejecución. Utiliza --resume para continuar sin duplicar conversaciones.")
    scenarios=read_lines(INPUT/"scenarios.jsonl")
    char_manifest=load_json(INPUT/"characterization-manifest.json")
    configs=load_json(INPUT/"experiment-configurations.json")
    allowed={x["grant_id"] for x in char_manifest["entries"]}
    selected_chars={x["grant_id"]:{"id":x["classification_id"],**{k:x[k] for k in ("context_fingerprint","model_id","prompt_version","classifier_version")}} for x in char_manifest["entries"]}
    if len(allowed)!=20 or len(selected_chars)!=20:raise RuntimeError("El universo experimental no tiene exactamente 20 caracterizaciones.")
    selected_scenarios=set(args.scenario or [])
    if args.pilot:
        pilot_ids={"D01","R01","E01","M01"}
        scenarios=[x for x in scenarios if x["scenario_id"] in pilot_ids]
    elif selected_scenarios:
        scenarios=[x for x in scenarios if x["scenario_id"] in selected_scenarios]
    if not scenarios:raise SystemExit("No hay escenarios seleccionados.")
    config_ids=args.config or ["A","B","C"]
    configs={x["id"]:x for x in configs["configurations"]}
    base=ApplicationConfig.load(ROOT/"config/application.yaml")
    manifest=CorpusManifest.load(ROOT/"config/corpus.yaml")
    engine=make_engine(base.database);sessions=session_factory(engine)
    all_scenarios=read_lines(INPUT/"scenarios.jsonl")
    report=load_json(INPUT/"reproducibility.json")
    corpus_app,rag_config,index_state=activate_experimental_corpus(sessions,base,manifest,allowed,selected_chars)
    representation_manifest=verify_search_representations(corpus_app,sessions,selected_chars)
    report["characterization_index_activation"]={**index_state,"representations":representation_manifest}
    write_json(OUT/"reproducibility.json",report)
    # Adapt normal runtime models only in this process/configuration; config/application.yaml remains unchanged.
    db_before=report.get("inputs",{}).get("database")
    frozen_inputs=(
        {item["path"]:item["sha256"] for item in frozen["files"]}
        if frozen is not None
        else {name:file_hash(INPUT/name) for name in (
            "scenarios.jsonl", "reference-answers.jsonl", "reference-evidence.jsonl",
            "discovery-relevance.jsonl", "evaluation-rubric.json", "experiment-configurations.json",
            "corpus-manifest.json", "characterization-manifest.json",
        )}
    )
    execution_config={"id":f"eval005b-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}","started_at_utc":datetime.now(timezone.utc).isoformat(),"pilot_included_first":True,"scenario_ids":[x["scenario_id"] for x in all_scenarios],"configuration_ids":config_ids,"serial":True,"allowed_grant_ids":sorted(allowed),"corpus_fingerprint":fingerprint(representation_manifest),"frozen_input_sha256":frozen_inputs,"input_fingerprint":fingerprint({"frozen_input_sha256":frozen_inputs,"scenarios":all_scenarios,"configurations":config_ids,"representations":representation_manifest})}
    exec_manifest_path=OUT/"execution-manifest.json"
    if exec_manifest_path.exists() and args.resume:
        old=load_json(exec_manifest_path)
        if old.get("input_fingerprint")!=execution_config["input_fingerprint"]:
            old_hashes=old.get("frozen_input_sha256",{})
            current_hashes=execution_config.get("frozen_input_sha256",{})
            stable_names=set(old_hashes)|set(current_hashes)
            stable_names.discard("characterization-manifest.json")
            core_matches=all(old_hashes.get(name)==current_hashes.get(name) for name in stable_names)
            same_active_index=old.get("corpus_fingerprint")==execution_config.get("corpus_fingerprint")
            if not core_matches or not same_active_index:
                raise RuntimeError("La ejecución existente no coincide con los fingerprints congelados o la representación activa.")
            validations=list(old.get("resume_validations",[]))
            validations.append({"at_utc":datetime.now(timezone.utc).isoformat(),"changed_artifact":"characterization-manifest.json","reason":"El estado before/after de indexación se actualiza al verificar una activación idempotente; los 20 IDs de caracterización y fingerprints de representación activa siguen coincidiendo.","previous_sha256":old_hashes.get("characterization-manifest.json"),"current_sha256":current_hashes.get("characterization-manifest.json"),"active_representation_fingerprint":execution_config["corpus_fingerprint"]})
            old["resume_validations"]=validations
            write_json(exec_manifest_path,old)
        execution_config=old
    else:write_json(exec_manifest_path,execution_config)
    status=load_json(status_path) if status_path.exists() and args.resume else {"execution_id":execution_config["id"],"state":"running","entries":{}}
    conv_rows=read_lines(OUT/"conversation-results.jsonl") if (OUT/"conversation-results.jsonl").exists() else []
    turn_rows=read_lines(OUT/"turn-results.jsonl") if (OUT/"turn-results.jsonl").exists() else []
    EXPORTS.mkdir(exist_ok=True)
    base_model_data=base.model_dump(mode="python")
    planned=0;completed=0;failed=0
    for config_id in config_ids:
        if config_id not in configs:raise ValueError(config_id)
        exp=configs[config_id]
        model_data=dict(base_model_data["models"])
        for role in ("orchestration","investigation","verification","compliance"):
            model_data[role]=exp["roles"][role]
        runtime_data=dict(base_model_data);runtime_data["models"]=model_data;runtime_data["classification_context"]={**base_model_data["classification_context"],"mode":"rag"}
        runtime_config=ApplicationConfig.model_validate(runtime_data)
        app=ApplicationService(runtime_config,manifest,sessions,allowed_grant_ids=allowed,conversation_scoped_investigation_reuse=True)
        app.pipeline.retrieval.selected_characterization_ids=selected_chars
        for scenario in scenarios:
            key=f"{config_id}:{scenario['scenario_id']}"; planned+=1
            old=status["entries"].get(key)
            if old and old.get("state") in {"completed","partial"}:
                completed+=1;continue
            if old and args.resume and old.get("state") in {"failed","running"}:
                interrupted=old.get("state")=="running"
                may_retry=interrupted or retryable_provider_failure(old.get("conversation_id"),turn_rows)
                if interrupted:
                    old={**old,"state":"failed","finished_at_utc":datetime.now(timezone.utc).isoformat(),"error":{"type":"interrupted_execution","message":"El proceso terminó antes de cerrar esta conversación."}}
                    status["entries"][key]=old;write_json(status_path,status)
                    try:
                        prior_export=EXPORTS/f"{config_id}-{scenario['scenario_id']}-{old['conversation_id']}-interrupted.zip"
                        prior_export.write_bytes(app.export_conversation(old["conversation_id"]))
                        prior_path=str(prior_export.relative_to(ROOT))
                    except Exception:
                        prior_path=None
                    conv_rows.append({"configuration_id":config_id,"scenario_id":scenario["scenario_id"],"conversation_id":old["conversation_id"],"state":"failed","turn_count":len(old.get("turn_ids",[])),"turn_ids":old.get("turn_ids",[]),"metrics":None,"export_path":prior_path,"error":old["error"],"reuse_scope":"conversation_id"})
                    write_lines(OUT/"conversation-results.jsonl",conv_rows)
                if old.get("retry_count",0)>=1 or not may_retry:
                    failed+=1;continue
            attempt=(old or {}).get("retry_count",0)+(1 if old else 0)
            state=app.create_conversation();cid=state["conversation_id"]
            history=list((old or {}).get("attempt_history",[]))
            if old:history.append({k:v for k,v in old.items() if k!="attempt_history"})
            entry={"configuration_id":config_id,"scenario_id":scenario["scenario_id"],"conversation_id":cid,"state":"running","retry_count":attempt,"attempt_history":history,"started_at_utc":datetime.now(timezone.utc).isoformat()}
            status["entries"][key]=entry;write_json(status_path,status)
            turn_ids=[];technical_error=None;partial_turn=False
            for sequence,message in enumerate(scenario["user_messages"],1):
                started=time.perf_counter();utc=datetime.now(timezone.utc).isoformat()
                try:
                    result=app.run_assistant_turn(conversation_id=cid,message=message)
                    elapsed=(time.perf_counter()-started)*1000
                    turn_id=result.get("turn_id")
                    if turn_id:turn_ids.append(turn_id)
                    details=app.conversation_data(cid,debug_turn_id=turn_id,include_artifacts=True) if turn_id else app.conversation_data(cid,include_artifacts=True)
                    status_turn=result.get("status","unknown")
                    partial_turn = partial_turn or status_turn == "partial"
                    turn_rows.append({"configuration_id":config_id,"scenario_id":scenario["scenario_id"],"conversation_id":cid,"turn_number":sequence,"turn_id":turn_id,"user_message":message,"response":result.get("answer") or result.get("final_answer") or result.get("response"),"turn_status":status_turn,"elapsed_ms":elapsed,"run_started_at_utc":utc,"assistant_result":object_data(result),"trace":object_data(details),"fingerprints":{"corpus":execution_config["corpus_fingerprint"],"inputs":execution_config["input_fingerprint"]}})
                    write_lines(OUT/"turn-results.jsonl",turn_rows)
                    if status_turn not in {"completed","partial"}:
                        technical_error={"type":"agent_turn_failed","message":result.get("error") or status_turn}
                except Exception as exc:
                    elapsed=(time.perf_counter()-started)*1000
                    technical_error={"type":"execution_exception","message":str(exc)}
                    turn_rows.append({"configuration_id":config_id,"scenario_id":scenario["scenario_id"],"conversation_id":cid,"turn_number":sequence,"turn_id":None,"user_message":message,"response":None,"turn_status":"failed","elapsed_ms":elapsed,"run_started_at_utc":utc,"error":technical_error})
                    write_lines(OUT/"turn-results.jsonl",turn_rows)
                if technical_error:break
            export_path=EXPORTS/f"{config_id}-{scenario['scenario_id']}-{cid}.zip"
            try:export_path.write_bytes(app.export_conversation(cid))
            except Exception as exc:technical_error=technical_error or {"type":"export_error","message":str(exc)}
            conversation_state="failed" if technical_error else ("partial" if partial_turn else "completed")
            entry.update({"state":conversation_state,"finished_at_utc":datetime.now(timezone.utc).isoformat(),"turn_ids":turn_ids,"export_path":str(export_path.relative_to(ROOT)),"error":technical_error})
            conversation=app.conversation_data(cid,include_artifacts=True)
            conv_rows.append({"configuration_id":config_id,"scenario_id":scenario["scenario_id"],"conversation_id":cid,"state":entry["state"],"turn_count":len(scenario["user_messages"]),"turn_ids":turn_ids,"status":object_data(conversation.get("state")),"metrics":object_data(conversation.get("conversation_metrics")),"export_path":entry["export_path"],"error":technical_error,"reuse_scope":"conversation_id"})
            status["entries"][key]=entry;status["updated_at_utc"]=datetime.now(timezone.utc).isoformat();write_json(status_path,status)
            write_lines(OUT/"conversation-results.jsonl",conv_rows)
            if technical_error:failed+=1
            else:completed+=1
    status["state"]="completed" if not failed else "completed_with_failures"
    status["finished_at_utc"]=datetime.now(timezone.utc).isoformat();write_json(status_path,status)
    write_json(OUT/"pilot-results.json" if args.pilot else OUT/"full-run-results.json",{"execution_id":execution_config["id"],"state":status["state"],"planned_conversations":planned,"completed_or_reused":completed,"failed":failed,"turns_planned":sum(len(s["user_messages"]) for s in scenarios)*len(config_ids),"local_embedding_device":embedding_execution_mode(index_state),"index_state":index_state,"configuration_ids":config_ids,"scenario_ids":[x["scenario_id"] for x in scenarios],"status_path":str(status_path.relative_to(ROOT))})
    if not args.pilot and not selected_scenarios and len(scenarios)==30 and set(config_ids)=={"A","B","C"}:
        effective_ids={x["conversation_id"] for x in status["entries"].values() if x.get("conversation_id")}
        write_json(OUT/"technical-metrics.json",aggregate_metrics(conv_rows,turn_rows,effective_conversation_ids=effective_ids))
        write_config_comparison(OUT/"configuration-comparison.csv",conv_rows,turn_rows,effective_conversation_ids=effective_ids)
    engine.dispose()


def aggregate_metrics(conversations,turns,*,effective_conversation_ids=None):
    effective_conversation_ids=set(effective_conversation_ids or {x["conversation_id"] for x in conversations})
    rows=[]
    for cfg in sorted({x["configuration_id"] for x in conversations}):
        all_cs=[x for x in conversations if x["configuration_id"]==cfg]
        all_ts=[x for x in turns if x["configuration_id"]==cfg]
        cs=[x for x in all_cs if x["conversation_id"] in effective_conversation_ids]
        ts=[x for x in all_ts if x["conversation_id"] in effective_conversation_ids]
        def summarize(conv_rows,turn_rows):
            calls={};tools={};statuses={};tokens_in=tokens_out=latency=0
            for turn in turn_rows:
                for inf in ((turn.get("trace") or {}).get("inferences") or []):
                    config_id=str(inf.get("configuration_id") or "")
                    role=config_id.split("-",1)[0] or "unknown"
                    item=calls.setdefault(role,{"calls":0,"tokens_input":0,"tokens_output":0,"latency_ms":0,"failures":0})
                    item["calls"]+=1;item["tokens_input"]+=inf.get("tokens_input") or 0;item["tokens_output"]+=inf.get("tokens_output") or 0;item["latency_ms"]+=inf.get("latency_ms") or 0;item["failures"]+=int(inf.get("status") in {"failed","error"})
                    tokens_in+=inf.get("tokens_input") or 0;tokens_out+=inf.get("tokens_output") or 0;latency+=inf.get("latency_ms") or 0
                for action in ((turn.get("trace") or {}).get("actions") or []):
                    tools[action.get("name","unknown")]=tools.get(action.get("name","unknown"),0)+1
                statuses[turn.get("turn_status","unknown")]=statuses.get(turn.get("turn_status","unknown"),0)+1
            return {"conversations":len(conv_rows),"completed":sum(x["state"]=="completed" for x in conv_rows),"failed":sum(x["state"]!="completed" for x in conv_rows),"turns":len(turn_rows),"turn_statuses":statuses,"total_turn_elapsed_ms":sum(x.get("elapsed_ms",0) for x in turn_rows),"mean_turn_elapsed_ms":sum(x.get("elapsed_ms",0) for x in turn_rows)/max(1,len(turn_rows)),"llm_latency_ms":latency,"tokens_input":tokens_in,"tokens_output":tokens_out,"llm_calls_by_role":calls,"tool_calls":tools}
        rows.append({"configuration_id":cfg,"effective":summarize(cs,ts),"all_attempts_cumulative":summarize(all_cs,all_ts),"failed_or_superseded_conversations":max(0,len(all_cs)-len(cs))})
    return {"metric_resolution":"effective results use one latest conversation_id per configuration/scenario from execution-status.json; all_attempts_cumulative retains failed and replaced conversations","reasoning_tokens":"not exposed by installed ApplicationService ModelInference persistence; provider limitation","by_configuration":rows}


def write_config_comparison(path,conversations,turns,*,effective_conversation_ids=None):
    import csv
    metrics=[]
    for item in aggregate_metrics(conversations,turns,effective_conversation_ids=effective_conversation_ids)["by_configuration"]:
        effective=item["effective"]
        metrics.append({"configuration_id":item["configuration_id"],"effective_conversations":effective["conversations"],"completed":effective["completed"],"failed":effective["failed"],"effective_turns":effective["turns"],"turn_statuses":json.dumps(effective["turn_statuses"],ensure_ascii=False),"total_turn_elapsed_ms":effective["total_turn_elapsed_ms"],"mean_turn_elapsed_ms":effective["mean_turn_elapsed_ms"],"llm_latency_ms":effective["llm_latency_ms"],"tokens_input":effective["tokens_input"],"tokens_output":effective["tokens_output"],"llm_calls_by_role":json.dumps(effective["llm_calls_by_role"],ensure_ascii=False),"tool_calls":json.dumps(effective["tool_calls"],ensure_ascii=False),"all_attempt_conversations":item["all_attempts_cumulative"]["conversations"],"failed_or_superseded_conversations":item["failed_or_superseded_conversations"]})
    with path.open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(metrics[0]) if metrics else ["configuration_id"],lineterminator="\n");writer.writeheader();writer.writerows(metrics)


if __name__=="__main__":main()
