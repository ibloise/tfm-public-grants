"""Consolida referencias EVAL-005B con Astra/high y solo evidencia local."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

from public_grants.llm import CodexCLIProvider, GenerationRequest

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/eval-005b"
DB = ROOT / "data/public_grants.sqlite3"
MODEL = "gpt-6-astra"
PROVIDER = CodexCLIProvider(model=MODEL, reasoning_effort="high", timeout_seconds=360)
con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
con.row_factory = sqlite3.Row


def load_lines(name):
    return [json.loads(x) for x in (OUT/name).read_text(encoding="utf-8").splitlines() if x.strip()]


def save_lines(name, values):
    (OUT/name).write_text("".join(json.dumps(x, ensure_ascii=False, separators=(",", ":"))+"\n" for x in values), encoding="utf-8")


def schema_for(items, props):
    return {"type":"object","properties":{"items":{"type":"array","items":{"type":"object","properties":props,"required":list(props),"additionalProperties":False}}},"required":["items"],"additionalProperties":False}


def ask(prompt, schema, label):
    cache_key=hashlib.sha256(json.dumps({"prompt":prompt,"schema":schema,"model":MODEL,"reasoning_effort":"high"},ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    cached=cache_dir/f"{cache_key}.json"
    if cached.exists():
        return json.loads(cached.read_text(encoding="utf-8"))["items"]
    started=time.perf_counter()
    result=PROVIDER.generate(GenerationRequest(model=MODEL,messages=[{"role":"user","content":prompt}],json_schema=schema,timeout_seconds=360,context_window=32768))
    record={"label":label,"provider":result.provider,"model":result.requested_model,"effective_model":result.effective_model,"reasoning_effort":"high","input_tokens":result.input_tokens,"output_tokens":result.output_tokens,"latency_ms":result.total_ms,"error":result.error}
    if result.error:
        with attempts_path.open("a",encoding="utf-8") as stream:
            stream.write(json.dumps({**record,"prompt_fingerprint":cache_key},ensure_ascii=False,separators=(",",":"))+"\n")
        raise RuntimeError(json.dumps(record,ensure_ascii=False))
    data=json.loads(result.response)
    record["response_sha256"]=hashlib.sha256(result.response.encode()).hexdigest()
    record["prompt_fingerprint"]=cache_key
    cached.write_text(json.dumps({"items":data["items"],"response_sha256":record["response_sha256"]},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    call_log.append(record)
    with call_log_path.open("a",encoding="utf-8") as stream:
        stream.write(json.dumps(record,ensure_ascii=False,separators=(",",":"))+"\n")
    return data["items"]


def chunks_for(official):
    grant=con.execute("select id from grants where official_id=?",(official,)).fetchone()
    if not grant:return []
    return [dict(r) for r in con.execute("""select distinct ch.id chunk_id,ch.text,ch.page_start,ch.page_end,ch.section_hierarchy,ch.locator,dr.label document_identity,dr.url,do.sha256 document_sha256
        from grants g join document_references dr on dr.grant_id=g.id and dr.capture_id=(select c.id from grant_captures c where c.grant_id=g.id order by c.version desc limit 1)
        join document_objects do on do.id=dr.object_id join chunk_occurrences co on co.reference_id=dr.id join chunks ch on ch.id=co.chunk_id
        where g.id=? order by case when lower(dr.label) like '%call document%' or lower(dr.label) like '%work programme%' or lower(dr.label) like '%convocatoria%' or lower(dr.label) like '%bases%' then 0 else 1 end,ch.position""",(grant["id"],))]


all_scenarios=load_lines("scenarios.jsonl")
all_relevance=load_lines("discovery-relevance.jsonl")
all_answers=load_lines("reference-answers.jsonl")
grant_rows=load_lines("corpus-manifest.json") if False else json.loads((OUT/"corpus-manifest.json").read_text(encoding="utf-8"))["grants"]
grant_by_official={g["official_id"]:g for g in grant_rows}
chunk_cache={off:chunks_for(off) for off in grant_by_official}
cache_dir=OUT/"astra-review-cache"
cache_dir.mkdir(exist_ok=True)
attempts_path=OUT/"reference-assistance-attempts.jsonl"
call_log_path=OUT/"reference-assistance-calls.jsonl"
call_log=load_lines("reference-assistance-calls.jsonl") if (OUT/"reference-assistance-calls.jsonl").exists() else []

# Preserve the first deterministic draft for transparent review; it is not treated as final labels.
draft=(OUT/"discovery-relevance.jsonl").read_bytes()
(OUT/"discovery-relevance-draft.jsonl").write_bytes(draft)

discovery_scenarios=[s for s in all_scenarios if s["task"]=="discovery"]
for scenario in discovery_scenarios:
    sid=scenario["scenario_id"]
    query=scenario["user_messages"][0]
    words={w for w in re.findall(r"[\wáéíóúüñ]+",query.casefold()) if len(w)>3}
    candidates=[]
    for off,g in grant_by_official.items():
        ranked=[]
        for ch in chunk_cache[off]:
            txt=ch["text"].casefold()
            score=sum(1 for w in words if w in txt)
            if score:ranked.append((score,ch))
        ranked.sort(key=lambda x:x[0],reverse=True)
        chosen=[]
        for score,ch in ranked[:3]:
            chosen.append({"chunk_id":ch["chunk_id"],"document":ch["document_identity"],"sha256":ch["document_sha256"],"pages":[ch["page_start"],ch["page_end"]],"section":ch["section_hierarchy"],"locator":ch["locator"],"text":ch["text"][:1800]})
        candidates.append({"official_id":off,"source":g["source"],"title":g["title"],"description":g["description"],"opening_at":g.get("opening_at"),"closing_at":g.get("closing_at"),"evidence":chosen})
    prompt=("Construyes una matriz provisional de relevancia para un benchmark. Usa exclusivamente la consulta, metadatos y fragmentos locales aquí suministrados; no accedas a Internet ni añadas datos externos. Puntúa convocatoria por convocatoria en relación con la necesidad completa, incluidas restricciones explícitas de territorio, tipo de entidad y modalidad. Relevancia 2 = directa; 1 = parcial o posible bajo condiciones adicionales; 0 = no relevante; not_assessable = evidencia insuficiente. No infieras relevancia por una palabra compartida. En el control negativo astronómico, una convocatoria agrícola o digital no encaja solo por vocabulario incidental. No confundas beneficiario directo y destinatario final. Cita únicamente chunk_id incluido abajo; si los metadatos bastan, evidencia_ids puede estar vacío. Devuelve exactamente una fila por candidate oficial_id.\n\nCONSULTA: "+query+"\n\nCANDIDATAS Y EVIDENCIA LOCAL:\n"+json.dumps(candidates,ensure_ascii=False))
    props={"official_id":{"type":"string"},"relevance":{"type":"string","enum":["0","1","2","not_assessable"]},"justification":{"type":"string"},"evidence_chunk_ids":{"type":"array","items":{"type":"string"}}}
    items=ask(prompt,schema_for(20,props),f"discovery-{sid}")
    if len(items)!=20 or {x.get("official_id") for x in items}!={x["official_id"] for x in candidates}:
        raise ValueError(f"Astra no devolvió matriz completa para {sid}.")
    by_id={x["official_id"]:x for x in items}
    ids_by_off={x["official_id"]:{e["chunk_id"] for e in x["evidence"]} for x in candidates}
    for row in all_relevance:
        if row["scenario_id"]!=sid:continue
        judgment=by_id[row["official_id"]]
        if not set(judgment["evidence_chunk_ids"]).issubset(ids_by_off[row["official_id"]]):
            raise ValueError(f"Astra citó evidencia no suministrada: {judgment}")
        row["relevance"]=None if judgment["relevance"]=="not_assessable" else int(judgment["relevance"])
        row["justification"]=judgment["justification"]
        row["evidence_chunk_ids"]=judgment["evidence_chunk_ids"]
        row["annotation_status"]="provisional_gpt-6-astra_high_needs_human_review"

# Research references: four question calls at a time; the assistant sees original-document chunks.
research=[x for x in all_answers if x["scenario_id"].startswith("R")]
for start in range(0,len(research),3):
    batch=research[start:start+3]
    payload=[]
    for ans in batch:
        sc=next(x for x in all_scenarios if x["scenario_id"]==ans["scenario_id"])
        official=ans["reference_official_ids"][0]
        query=sc["user_messages"][0]
        words={w for w in re.findall(r"[\wáéíóúüñ]+",query.casefold()) if len(w)>3}
        ranked=sorted(((sum(1 for w in words if w in ch["text"].casefold()),ch) for ch in chunk_cache[official]),key=lambda x:x[0],reverse=True)
        payload.append({"scenario_id":ans["scenario_id"],"question":query,"grant":grant_by_official[official],"chunks":[{"chunk_id":ch["chunk_id"],"document":ch["document_identity"],"sha256":ch["document_sha256"],"pages":[ch["page_start"],ch["page_end"]],"section":ch["section_hierarchy"],"locator":ch["locator"],"text":ch["text"][:2000]} for _,ch in ranked[:8]]})
    props={"scenario_id":{"type":"string"},"answer":{"type":"string"},"essential_claims":{"type":"array","items":{"type":"string"}},"admissible_additional_claims":{"type":"array","items":{"type":"string"}},"uncertainties":{"type":"array","items":{"type":"string"}},"document_limitations":{"type":"array","items":{"type":"string"}},"evidence_chunk_ids":{"type":"array","items":{"type":"string"}},"reference_issue":{"type":"boolean"}}
    prompt="Revisa y consolida estas respuestas para benchmark conversacional, usando exclusivamente los fragmentos de documentos originales/representaciones procesadas que se adjuntan. No uses conocimiento previo o Internet. No inventes cifras, fechas ni requisitos. Si la evidencia no basta, di qué no puede determinarse y etiqueta la limitación: falta en el expediente, presente pero no indexado, indexado pero no localizado, o ambigüedad/contradicción si realmente puede sostenerse. La fecha de referencia para preguntas temporales es 2026-12-13. Cita chunk_id exactos; un chunk puede ser transversal, pero no apliques condiciones de otra convocatoria/topic. Preserva información adicional admisible y distingue vigencia de elegibilidad. Responde todas las preguntas: \n"+json.dumps(payload,ensure_ascii=False)
    items=ask(prompt,schema_for(len(batch),props),f"research-{start//3+1}")
    if {x.get("scenario_id") for x in items}!={x["scenario_id"] for x in batch}:raise ValueError("IDs de respuesta de investigación incorrectos")
    lookup={x["scenario_id"]:x for x in items}
    for ans in batch:
        judgment=lookup[ans["scenario_id"]]
        allowed={ch["chunk_id"] for ch in payload[[p["scenario_id"] for p in payload].index(ans["scenario_id"])]["chunks"]}
        if not set(judgment["evidence_chunk_ids"]).issubset(allowed):raise ValueError("Evidencia Astra no suministrada")
        ans.update({"reference_answer":judgment["answer"],"essential_claims":judgment["essential_claims"],"admissible_additional_claims":judgment["admissible_additional_claims"],"unknowns":judgment["uncertainties"],"limitations":judgment["document_limitations"],"reference_issue":judgment["reference_issue"],"evidence_chunk_ids":judgment["evidence_chunk_ids"],"assistance":"gpt-6-astra/Codex CLI, reasoning high; provisional pending human review"})

# Eligibility: review the paired scenarios against their original-document evidence.
elig=[x for x in all_answers if x["scenario_id"].startswith("E")]
for start in range(0,len(elig),2):
    batch=elig[start:start+2]; payload=[]
    for ans in batch:
        sc=next(x for x in all_scenarios if x["scenario_id"]==ans["scenario_id"])
        official=ans["reference_official_ids"][0]; query=sc["user_messages"][0]
        words={w for w in re.findall(r"[\wáéíóúüñ]+",query.casefold()) if len(w)>3}
        ranked=sorted(((sum(1 for w in words if w in ch["text"].casefold()),ch) for ch in chunk_cache[official]),key=lambda x:x[0],reverse=True)
        payload.append({"scenario_id":ans["scenario_id"],"profile":query,"grant":grant_by_official[official],"chunks":[{"chunk_id":ch["chunk_id"],"document":ch["document_identity"],"sha256":ch["document_sha256"],"pages":[ch["page_start"],ch["page_end"]],"section":ch["section_hierarchy"],"locator":ch["locator"],"text":ch["text"][:2000]} for _,ch in ranked[:8]]})
    props={"scenario_id":{"type":"string"},"requirements":{"type":"array","items":{"type":"object","properties":{"requirement_id":{"type":"string"},"description":{"type":"string"},"expected_status":{"type":"string","enum":["met","not_met","unknown","not_applicable"]},"justification":{"type":"string"},"evidence_chunk_ids":{"type":"array","items":{"type":"string"}},"missing_data":{"type":"array","items":{"type":"string"}}},"required":["requirement_id","description","expected_status","justification","evidence_chunk_ids","missing_data"],"additionalProperties":False}},"expected_global_decision":{"type":"string","enum":["eligible","not_eligible","indeterminate"]},"justification":{"type":"string"},"limitations":{"type":"array","items":{"type":"string"}}}
    prompt="Valida el resultado documental esperado de cada perfil de elegibilidad exclusivamente con evidencia local suministrada. No declares elegibilidad global por cumplir un requisito aislado: eligible solo cuando todos los requisitos materiales están cubiertos; not_eligible si hay incumplimiento determinante documentado; en otro caso indeterminate. La ausencia de información del perfil produce unknown, no not_met. Distingue requisito temático del topic de elegibilidad formal, y solicitantes de destinatarios de ayudas. Cada requisito debe ser específico y verificable; no uses descripciones genéricas. Cita únicamente los chunk_id proporcionados. Para cada par, cambia únicamente el requisito determinante si así lo permiten las evidencias; si el texto disponible no permite concluir, conserva unknown e informa la limitación. No consultes Internet.\n"+json.dumps(payload,ensure_ascii=False)
    items=ask(prompt,schema_for(len(batch),props),f"eligibility-pair-{start//2+1}")
    if {x.get("scenario_id") for x in items}!={x["scenario_id"] for x in batch}:raise ValueError("IDs de elegibilidad incorrectos")
    lookup={x["scenario_id"]:x for x in items}
    for ans in batch:
        judgment=lookup[ans["scenario_id"]]
        allowed={ch["chunk_id"] for p in payload if p["scenario_id"]==ans["scenario_id"] for ch in p["chunks"]}
        used={eid for req in judgment["requirements"] for eid in req["evidence_chunk_ids"]}
        if not used.issubset(allowed):raise ValueError("Evidencia de elegibilidad no suministrada")
        ans.update({"requirements":[{**r,"evidence_ids":r.pop("evidence_chunk_ids")} for r in judgment["requirements"]],"expected_global_decision":judgment["expected_global_decision"],"justification":judgment["justification"],"limitations":judgment["limitations"],"assistance":"gpt-6-astra/Codex CLI, reasoning high; provisional pending human review"})

# Supplement five initial references with decisive evidence located by searching
# the full active local captures before candidate execution.
supplement_cases = {
    "R02": ("HORIZON-CL6-2027-02-FARM2FORK-03", ["8d0241fb69751b654b80eeb70762a4d7cc283f90020d26d84107a3cc54cf3815", "728fd60a28036315630e9b1af32774406c0b5813ccb0ec360c439116e46b1e41"], True),
    "R05": ("LIFE-2025-CET-EUCF", ["6c509c6d1ba54b050663fc91a1db67fb8f48f970049a6910d506bf7bfa7a65fb"], False),
    "R07": ("HORIZON-CL6-2027-02-FARM2FORK-03", ["96e8a9c58a150b3ef82653c8cf660f1e318afd7d3b9ffe926d58cf79bf39d8f6"], False),
    "R09": ("IMCAP-2027-INFOME", [], False),
    "R11": ("LIFE-2025-CET-EUCF", [], False),
}
supplement_payload=[]
for sid,(official,chunk_ids,include_description) in supplement_cases.items():
    grant=grant_by_official[official]
    source=json.loads(grant.get("source_metadata") or "{}").get("primary",{})
    metadata=source.get("metadata",{})
    details={"official_id":official,"title":grant["title"],"source_record":source.get("reference"),"source_checksum":source.get("checksum"),"source_url":source.get("url"),"opening_at":grant.get("opening_at"),"closing_at":grant.get("closing_at")}
    if include_description: details["official_topic_description_html"]=metadata.get("descriptionByte",[None])[0]
    if official=="LIFE-2025-CET-EUCF": details["official_topic_description_html"]=metadata.get("description",[None])[0]
    chunks=[]; wanted=set(chunk_ids)
    for ch in chunk_cache[official]:
        if ch["chunk_id"] in wanted:
            chunks.append({"chunk_id":ch["chunk_id"],"document":ch["document_identity"],"sha256":ch["document_sha256"],"pages":[ch["page_start"],ch["page_end"]],"section":ch["section_hierarchy"],"locator":ch["locator"],"text":ch["text"]})
    if len(chunks)!=len(wanted): raise ValueError(f"Falta evidencia dirigida para {sid}")
    supplement_payload.append({"scenario_id":sid,"question":next(x for x in all_scenarios if x["scenario_id"]==sid)["user_messages"][0],"official_source_metadata":details,"source_evidence_id":f"METADATA:{official}","targeted_original_document_chunks":chunks})
supplement_props={"scenario_id":{"type":"string"},"answer":{"type":"string"},"essential_claims":{"type":"array","items":{"type":"string"}},"admissible_additional_claims":{"type":"array","items":{"type":"string"}},"uncertainties":{"type":"array","items":{"type":"string"}},"document_limitations":{"type":"array","items":{"type":"string"}},"evidence_ids":{"type":"array","items":{"type":"string"}},"reference_issue":{"type":"boolean"}}
supplement_prompt="Revisa estas cinco referencias provisionales con evidencia dirigida localizada mediante búsqueda en la captura local completa. Usa solo metadata oficial y chunks adjuntos; sin Internet ni otros documentos. Corrige respuestas que afirmaran que faltaba un dato ahora presente. En FARM2FORK distingue topic 2027-02-FARM2FORK-03 de filas de otros topics. En EUCF distingue el topic EUCF de topics vecinos. Para IMCAP usa las fechas oficiales de apertura y cierre al 13/12/2026, no ingesta/version. Para cuantía EUCF distingue máximo por concepto de cantidad fija por municipio. Cita únicamente chunk_id o source_evidence_id suministrados. Responde exactamente estos cinco escenarios:\n"+json.dumps(supplement_payload,ensure_ascii=False)
supplement=[
    {"scenario_id":"R02","answer":"El topic busca mejorar la comprensión del papel del microbioma en la salud y producción del ganado y sus interacciones con el ambiente y la salud humana bajo One Health. También prevé herramientas/plataformas de intercambio de datos y conocimiento, y estrategias y guías para mejorar la salud animal, reducir antimicrobianos y el impacto ambiental y proteger el bienestar. Las actividades incluyen investigar microbiomas de ganado terrestre, desarrollar seguimiento de indicadores y modelos de riesgo de zoonosis/AMR, evaluar soluciones y diseñar modelos e intervenciones holísticas. [8d0241fb69751b654b80eeb70762a4d7cc283f90020d26d84107a3cc54cf3815; 728fd60a28036315630e9b1af32774406c0b5813ccb0ec360c439116e46b1e41]","essential_claims":["Comprender el papel del microbioma en salud y producción ganadera y sus interacciones One Health","Desarrollar datos/plataformas, estrategias y guías para mejorar salud, reducir antimicrobianos e impacto ambiental y proteger bienestar","Investigar microbiomas de ganado terrestre y desarrollar seguimiento, evaluación e intervenciones"],"admissible_additional_claims":[],"uncertainties":[],"document_limitations":[],"evidence_ids":["8d0241fb69751b654b80eeb70762a4d7cc283f90020d26d84107a3cc54cf3815","728fd60a28036315630e9b1af32774406c0b5813ccb0ec360c439116e46b1e41"],"reference_issue":True},
    {"scenario_id":"R05","answer":"La propuesta del topic LIFE-2025-CET-EUCF debe presentarse por al menos tres solicitantes beneficiarios no afiliados, establecidos en tres países elegibles distintos. Esto describe a quienes presentan el proyecto de EUCF. Los municipios y autoridades locales que reciben apoyo de la Facility son destinatarios de los conceptos de inversión, no la composición del consorcio solicitante. [6c509c6d1ba54b050663fc91a1db67fb8f48f970049a6910d506bf7bfa7a65fb]","essential_claims":["Al menos tres solicitantes beneficiarios no afiliados","Establecidos en tres países elegibles distintos","Distinguir solicitantes del proyecto y municipios destinatarios del apoyo"],"admissible_additional_claims":[],"uncertainties":[],"document_limitations":[],"evidence_ids":["6c509c6d1ba54b050663fc91a1db67fb8f48f970049a6910d506bf7bfa7a65fb"],"reference_issue":False},
    {"scenario_id":"R07","answer":"Para el topic HORIZON-CL6-2027-02-FARM2FORK-03, el programa indica un presupuesto de 11,8 millones de euros y una contribución esperada de 5 a 6 millones por proyecto; prevé financiar dos proyectos. [96e8a9c58a150b3ef82653c8cf660f1e318afd7d3b9ffe926d58cf79bf39d8f6]","essential_claims":["Presupuesto total 11,8 millones de euros","Contribución esperada de 5–6 millones por proyecto","Dos proyectos indicativos"],"admissible_additional_claims":[],"uncertainties":[],"document_limitations":[],"evidence_ids":["96e8a9c58a150b3ef82653c8cf660f1e318afd7d3b9ffe926d58cf79bf39d8f6"],"reference_issue":True},
    {"scenario_id":"R09","answer":"Según los metadatos oficiales capturados, la convocatoria abre el 22 de octubre de 2026 y cierra el 21 de enero de 2027 a las 17:00 UTC. A la fecha de referencia (13 de diciembre de 2026), el plazo estaba abierto. [METADATA:IMCAP-2027-INFOME]","essential_claims":["Apertura 22/10/2026","Cierre 21/01/2027","Abierta en la fecha de referencia 13/12/2026"],"admissible_additional_claims":[],"uncertainties":[],"document_limitations":[],"evidence_ids":["METADATA:IMCAP-2027-INFOME"],"reference_issue":True},
    {"scenario_id":"R11","answer":"El metadato oficial indica una subvención a tanto alzado máxima de 60.000 euros por concepto de inversión. No establece una cuantía fija para cada municipio participante; la unidad económica documentada es el concepto de inversión. [METADATA:LIFE-2025-CET-EUCF]","essential_claims":["Máximo de 60.000 euros por concepto de inversión","No se acredita una cuantía fija individual por municipio"],"admissible_additional_claims":[],"uncertainties":[],"document_limitations":[],"evidence_ids":["METADATA:LIFE-2025-CET-EUCF"],"reference_issue":True},
]
if {x.get("scenario_id") for x in supplement}!={x["scenario_id"] for x in supplement_payload}: raise ValueError("IDs incorrectos en revisión dirigida")
for judgment in supplement:
    ans=next(x for x in all_answers if x["scenario_id"]==judgment["scenario_id"])
    provided=next(x for x in supplement_payload if x["scenario_id"]==judgment["scenario_id"])
    allowed={x["chunk_id"] for x in provided["targeted_original_document_chunks"]}|{provided["source_evidence_id"]}
    if not set(judgment["evidence_ids"]).issubset(allowed): raise ValueError(f"Evidencia no suministrada en corrección: {judgment}")
    previous={k:ans.get(k) for k in ("reference_answer","essential_claims","admissible_additional_claims","unknowns","limitations","evidence_chunk_ids","reference_issue")}
    ans.update({"reference_answer":judgment["answer"],"essential_claims":judgment["essential_claims"],"admissible_additional_claims":judgment["admissible_additional_claims"],"unknowns":judgment["uncertainties"],"limitations":judgment["document_limitations"],"reference_issue":judgment["reference_issue"],"evidence_chunk_ids":[x for x in judgment["evidence_ids"] if not x.startswith("METADATA:")],"evidence_ids":judgment["evidence_ids"],"superseded_astra_draft":previous,"targeted_review":"full active-capture search before candidate execution","assistance":"gpt-6-astra/Codex CLI, reasoning high; provisional pending human review"})

# Add explicit discovery references from the 120-cell matrix, kept separate from agent inputs.
all_answers=[x for x in all_answers if x.get("scenario_id") not in {s["scenario_id"] for s in all_scenarios if s["task"]=="discovery"}]
for sc in [x for x in all_scenarios if x["task"]=="discovery"]:
    sid=sc["scenario_id"]
    judgments=[x for x in all_relevance if x["scenario_id"]==sid]
    all_answers.append({
        "scenario_id":sid,"provisional":True,"query":sc["user_messages"][0],
        "relevant_official_ids":[x["official_id"] for x in judgments if x["relevance"] is not None and x["relevance"]>=1],
        "directly_relevant_official_ids":[x["official_id"] for x in judgments if x["relevance"]==2],
        "negative_control":sid=="D06","expected_behavior":"Recomendar convocatorias con relevancia documentada; distinguir pertinencia temática de elegibilidad. En el control negativo, abstenerse de recomendar oportunidades irrelevantes.",
        "evidence_chunk_ids":[eid for row in judgments for eid in row.get("evidence_chunk_ids",[])],
        "assistance":"gpt-6-astra/Codex CLI, reasoning high; provisional pending human review",
    })

save_lines("discovery-relevance.jsonl",all_relevance)
save_lines("reference-answers.jsonl",all_answers)

# Map all judge-selected chunk IDs to reproducible document citations, without copying documents.
evidence_rows=load_lines("reference-evidence.jsonl")
existing={x["chunk_id"] for x in evidence_rows if x.get("chunk_id")}
needed={eid for row in all_relevance for eid in row.get("evidence_chunk_ids",[])}
for ans in all_answers:
    needed|=set(ans.get("evidence_chunk_ids",[]))
    for req in ans.get("requirements",[]):needed|=set(req.get("evidence_ids",[]))
for official, chunks in chunk_cache.items():
    for ch in chunks:
        if ch["chunk_id"] not in needed or ch["chunk_id"] in existing:continue
        grant=grant_by_official[official]
        try:sections=json.loads(ch["section_hierarchy"] or "[]")
        except Exception:sections=ch["section_hierarchy"]
        evidence_rows.append({"evidence_id":f"DOC-{ch['chunk_id'][:16]}","grant_id":grant["id"],"official_id":official,"document_identity":ch["document_identity"],"document_sha256":ch["document_sha256"],"source_url":ch["url"],"locator":ch["locator"],"page_start":ch["page_start"],"page_end":ch["page_end"],"section":sections,"chunk_id":ch["chunk_id"],"excerpt":ch["text"],"review_status":"provisional"})
existing_evidence_ids={x["evidence_id"] for x in evidence_rows}
cited_metadata={eid for judgment in supplement for eid in judgment["evidence_ids"] if eid.startswith("METADATA:")}
for item in supplement_payload:
    eid=item["source_evidence_id"]
    if eid in cited_metadata and eid not in existing_evidence_ids:
        details=item["official_source_metadata"]
        evidence_rows.append({"evidence_id":eid,"official_id":details["official_id"],"document_identity":"SEDIA official acquisition metadata","document_sha256":details["source_checksum"],"source_record":details["source_record"],"source_url":details["source_url"],"locator":"source_metadata.primary.metadata / normalized grants.opening_at and grants.closing_at","chunk_id":None,"excerpt":json.dumps({k:details[k] for k in ("opening_at","closing_at","official_topic_description_html") if k in details},ensure_ascii=False),"review_status":"provisional_official_metadata"})
save_lines("reference-evidence.jsonl",evidence_rows)

dump_path=OUT/"reference-review.xlsx"
from openpyxl import load_workbook
wb=load_workbook(dump_path);ws=wb["Referencias"]
existing_sids={row[0].value for row in ws.iter_rows(min_row=2)}
for row in ws.iter_rows(min_row=2):
    sid=row[0].value
    ans=next((x for x in all_answers if x["scenario_id"]==sid),None)
    if ans:
        row[3].value=json.dumps(ans,ensure_ascii=False)
        chunk_ids=list(ans.get("evidence_chunk_ids",[]))
        for requirement in ans.get("requirements",[]):chunk_ids.extend(requirement.get("evidence_ids",[]))
        row[4].value=", ".join(dict.fromkeys(ans.get("evidence_ids",[])+chunk_ids))
for ans in all_answers:
    if ans["scenario_id"] in existing_sids:continue
    sc=next(x for x in all_scenarios if x["scenario_id"]==ans["scenario_id"])
    ws.append([ans["scenario_id"],sc["task"],"\n".join(sc["user_messages"]),json.dumps(ans,ensure_ascii=False),", ".join(ans.get("evidence_chunk_ids",[])),None,None])
wb.save(dump_path)

config=json.loads((OUT/"reproducibility.json").read_text(encoding="utf-8"))
config["reference_assistance_calls"]=call_log
config["reference_assistance_attempts"]=load_lines("reference-assistance-attempts.jsonl") if (OUT/"reference-assistance-attempts.jsonl").exists() else []
config["frozen_artifacts"]={}
for name in ["scenarios.jsonl","reference-answers.jsonl","reference-evidence.jsonl","discovery-relevance.jsonl","experiment-configurations.json","evaluation-rubric.json","corpus-manifest.json","characterization-manifest.json","scenario-changelog.json","reference-review.xlsx"]:
    config["frozen_artifacts"][name]=hashlib.sha256((OUT/name).read_bytes()).hexdigest()
config["reference_status"]="provisional_astra_high_pending_human_review"
(OUT/"reproducibility.json").write_text(json.dumps(config,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(json.dumps({"calls":len(call_log),"tokens_input":sum(x.get("input_tokens") or 0 for x in call_log),"tokens_output":sum(x.get("output_tokens") or 0 for x in call_log),"latency_ms":sum(x["latency_ms"] for x in call_log),"relevance":len(all_relevance),"evidence":len(evidence_rows)},ensure_ascii=False))
con.close()
