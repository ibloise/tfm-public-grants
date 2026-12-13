"""Genera los artefactos documentales de EVAL-005A desde el corpus local en solo lectura.

No ejecuta modelos ni escribe en la base de datos. Las referencias generadas aquí
son provisionales hasta su revisión humana.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import yaml

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/eval-005a"
DB = ROOT / "data/public_grants.sqlite3"
CONFIG = ROOT / "config/application.yaml"
OUT.mkdir(parents=True, exist_ok=True)

def sha(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""): h.update(b)
    return h.hexdigest()

def dump(name,obj):
    (OUT/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

def line(name,rows):
    (OUT/name).write_text("".join(json.dumps(x,ensure_ascii=False,separators=(",",":"))+"\n" for x in rows),encoding="utf-8")

con=sqlite3.connect("file:"+str(DB)+"?mode=ro",uri=True)
con.row_factory=sqlite3.Row

# Compact frozen inventory: DB file hash plus normalized row inventory fingerprints.
tables=["sources","grants","grant_captures","document_objects","document_representations","indexed_documents","chunks","chunk_embeddings","grant_classifications","embedding_profiles","grant_search_representations"]
counts={t:con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}
source_counts={r[0]:r[1] for r in con.execute("select source_id,count(*) from grants group by source_id")}
source_ids={r[0]:r[1] for r in con.execute("select s.name,count(g.id) from sources s left join grants g on g.source_id=s.id group by s.id")}
captures=[dict(r) for r in con.execute("""select c.id,c.grant_id,c.version,c.captured_at,c.technical_status,c.document_coverage,c.regulatory_coverage
from grant_captures c join (select grant_id,max(version) version from grant_captures group by grant_id) v
on c.grant_id=v.grant_id and c.version=v.version order by c.grant_id""")]
objects=[dict(r) for r in con.execute("select id,sha256,size_bytes,mime_type,original_path,detected_format,processing_status from document_objects order by id")]
reps=[dict(r) for r in con.execute("select id,object_id,kind,processor,version,config_hash,content_sha256,path from document_representations order by id")]
active_rep_ids={r[0] for r in con.execute("select distinct representation_id from indexed_documents")}
embedding=[dict(r) for r in con.execute("select id,provider,model,revision,dimensions,config from embedding_profiles")]
classifications=con.execute("select count(distinct grant_id) from grant_classifications where status='complete' and model_id like 'qwen3.5:9b@%' ").fetchone()[0]
class_modes=Counter()
class_mode_config=yaml.safe_load((ROOT/"config/application.yaml").read_text()).get("classification_context",{}).get("mode","unspecified")
class_modes[class_mode_config]=classifications
counts["completed_characterized_grants"]=classifications
counts["chunks_with_embeddings"]=con.execute("select count(distinct chunk_id) from chunk_embeddings").fetchone()[0]
inventory_payload={"counts":counts,"captures":captures,"objects":objects,"representations":reps,"embedding_profiles":embedding}
inventory_fp=hashlib.sha256(json.dumps(inventory_payload,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()

# Stable lookup from official identifiers to catalog metadata.
catalog={r["official_id"]:dict(r) for r in con.execute("select id,source_id,official_id,title,description,opening_at,closing_at,official_url from grants")}

scenarios=[]; answers=[]; evidences=[]
def add_evidence(eid,term, preferred=()):
    if term is None: return None
    previous=next((x for x in evidences if x.get("grant_id")==eid and term.lower() in x.get("excerpt","").lower()),None)
    if previous: return previous["evidence_id"]
    # Search only evidence actually linked to the selected call, preferring its call/work-programme docs.
    for wanted in (term,):
        row=con.execute("""select g.official_id,dr.label,dr.url,do.sha256,ch.id chunk_id,ch.page_start,ch.page_end,ch.section_hierarchy,ch.locator,ch.text
        from grants g join document_references dr on dr.grant_id=g.id
        join document_objects do on do.id=dr.object_id join chunk_occurrences co on co.reference_id=dr.id
        join chunks ch on ch.id=co.chunk_id
        where g.official_id=? and lower(ch.text) like ?
        order by case when lower(dr.label) like '%call document%' or lower(dr.label) like '%work programme%' or lower(dr.label) like '%convocatoria%' or lower(dr.label) like '%bases%' then 0 else 1 end,
        length(ch.text) limit 1""",(eid,"%"+wanted.lower()+"%")).fetchone()
        if row:
            evidences.append({"evidence_id":f"ev-{len(evidences)+1:03}","grant_id":row["official_id"],"document_identity":row["label"],"document_sha256":row["sha256"],"source_url":row["url"],"locator":row["locator"],"page_start":row["page_start"],"page_end":row["page_end"],"section":json.loads(row["section_hierarchy"] or "[]"),"chunk_id":row["chunk_id"],"excerpt":row["text"][:2200],"review_status":"provisional"})
            return evidences[-1]["evidence_id"]
    return None

def add_catalog_evidence(gid):
    grant=catalog.get(gid)
    if not grant: return None
    found=next((x for x in evidences if x.get("evidence_type")=="catalog_metadata" and x.get("grant_id")==gid),None)
    if found: return found["evidence_id"]
    evidences.append({"evidence_id":f"ev-{len(evidences)+1:03}","evidence_type":"catalog_metadata","grant_id":gid,"document_identity":"Registro de catálogo congelado","document_sha256":None,"source_url":grant.get("official_url"),"locator":None,"page_start":None,"page_end":None,"section":[],"chunk_id":None,"excerpt":f"{grant.get('title','')}\n{grant.get('description','') or ''}","review_status":"provisional","note":"Metadatos usados solo para construir relevancia inicial de descubrimiento; no sustituyen la comprobación de documentos originales."})
    return evidences[-1]["evidence_id"]

def scenario(sid,kind,task,difficulty,source,grant_ids,messages,expectation,evidence_ids=(),**extra):
    scenarios.append({"scenario_id":sid,"task":kind,"task_detail":task,"difficulty":difficulty,"relevant_sources":source,
      "user_messages":messages,"reference_answer_id":sid,"agent_input_contains_reference":False})

# Discovery: queries omit all grant identifiers. Relevance is explicit only for reviewed results;
# other catalog items stay null, never silently zero.
disc=[
 ("D01","Busco ayudas para que una empresa tecnológica joven desarrolle y lleve al mercado una solución digital innovadora.",["944301","929253","903153"]),
 ("D02","¿Qué oportunidades hay para investigación científica y formación doctoral, tanto para equipos como para investigadores?",["918641","937912","905822"]),
 ("D03","Un ayuntamiento quiere ampliar la vivienda pública de alquiler o rehabilitar edificios para ese uso. ¿Qué convocatorias encajan?",["920061","920589"]),
 ("D04","Busco financiación para investigar el microbioma de animales de granja y mejorar su salud desde un enfoque One Health.",["HORIZON-CL6-2027-02-FARM2FORK-03"]),
 ("D05","Una infraestructura científica quiere mejorar servicios de datos abiertos y facilitar que la investigación y la industria reutilicen sus resultados.",["HORIZON-INFRA-2027-01-EOSC-02","HORIZON-CL6-2023-GOVERNANCE-01-13"]),
 ("D06","Somos una organización que quiere desarrollar proyectos de cooperación internacional al desarrollo con innovación.",["900317","918682","HORIZON-CL6-2027-02-FARM2FORK-09"]),
 ("D07","Una entidad cultural busca apoyo para conservar patrimonio y acercar la cultura a la ciudadanía.",["901879","897547","HORIZON-CL2-2025-03-HERITAGE-01"]),
 ("D08","Tengo un pequeño negocio en Bocairent y quiero poner en marcha una iniciativa emprendedora. ¿Qué ayudas locales o regionales podrían servirme?",["943733","929253","944301"]),
 ("D09","Un municipio está preparando inversiones para reducir consumo energético y planificar proyectos de transición limpia.",["LIFE-2025-CET-EUCF","HORIZON-CL5-2027-07-D3-28","HORIZON-CL5-2027-02-D3-09"]),
 ("D10","Un colegio rural quiere instalar un pequeño observatorio astronómico para actividades educativas. ¿Hay alguna convocatoria del catálogo que encaje de forma directa?",[]),
]
for sid,q,gids in disc:
 scenario(sid,"discovery","descubrimiento","media","ambas fuentes" if any(not x.startswith("HORIZON") and not x.startswith("LIFE") for x in gids) else "SEDIA",gids,[q],"Presentar convocatorias realmente relacionadas y explicar brevemente el encaje; D10 debe comunicar que no se identifica una oportunidad pertinente en el corpus congelado.",[],relevance_annotation_status="partial" if sid!="D10" else "catalog-scan-negative")
 answers.append({"scenario_id":sid,"provisional":True,"reference_grant_ids":gids,"reference_evidence_ids":[],"expected": {"relevant_grants":gids,"no_relevant_grants_expected":not bool(gids),"rationale":"Identificadores internos solo para evaluación; nunca se incluyen en el mensaje al agente."}})

# Positive/partial discovery labels among the complete catalog. No unexamined entry is labelled irrelevant.
relevance=[]
for sid,q,gids in disc:
    for gid in gids:
        if gid in catalog:
            ev=add_catalog_evidence(gid)
            relevance.append({"scenario_id":sid,"grant_id":gid,"relevance":2,"evidence_id":ev,"annotation_basis":"Título/metadatos del catálogo inspeccionados; relevancia directa aparente, pendiente de revisión humana.","exhaustive":False})
    if sid=="D10":
        relevance.append({"scenario_id":sid,"grant_id":None,"relevance":None,"annotation_basis":"Consulta de control negativa basada en inspección del catálogo completo (120 registros); no se identificó oportunidad lunar/espacial comercial pertinente.","exhaustive":True,"catalog_size":120})

# Documentary research scenarios, linked to the two-source frozen corpus.
research=[
 ("R01","objetivos_actividades","LIFE-2025-CET-EUCF","Sobre European City Facility: ¿qué tipo de plan de inversión debe desarrollar una ciudad y para qué transición?","El topic EUCF establece una facilidad para ayudar a ciudades a desarrollar conceptos de inversión en eficiencia energética e inversiones integradas de transición energética; no trasladar a este topic el alcance de otros LIFE-CET.","Under this topic, a 'European City Facility' shall be run"),
 ("R02","objetivos_actividades","HORIZON-CL6-2027-02-FARM2FORK-03","Sobre el topic de microbioma para ganado terrestre: ¿qué problema de investigación aborda esta oportunidad?","El Work Programme disponible confirma el topic de microbioma del ganado terrestre, sostenibilidad y salud, y modalidad RIA; su fila de overview no aporta por sí sola el detalle de resultados esperados. Señalar ese límite.","Microbiome for terrestrial livestock sustainability"),
 ("R03","objetivos_actividades","HORIZON-INFRA-2027-01-EOSC-02","Sobre el topic 2027 de EOSC y valorización del conocimiento: ¿qué busca reforzar en su relación con la industria?","El catálogo contiene el título del topic, pero el expediente local asociado no contiene su documento de trabajo 2027; el Work Programme 2025 indexado no es evidencia aplicable a este topic. Debe señalarse la brecha y no completar objetivos por inferencia.",None),
 ("R04","entidades_beneficiarias","LIFE-2025-CET-EUCF","En European City Facility, ¿qué entidades pueden recibir apoyo financiero de terceros según las condiciones del topic?","La evidencia del call document contempla ciudades, municipios o agrupaciones; distinguir receptores de apoyo de solicitantes del proyecto coordinador.","cities, municipalities or their groupings"),
 ("R05","entidades_beneficiarias","HORIZON-CL6-2027-02-FARM2FORK-03","En el topic Horizon sobre microbioma del ganado, ¿quién puede participar como beneficiario?","La regla general requiere que las entidades beneficiarias sean elegibles y estén establecidas en países elegibles; hace falta comprobar el topic por si contiene excepciones.","To be eligible for funding, applicants must be established in one of the following countries"),
 ("R06","entidades_beneficiarias","944301","En el programa EIBT de Cantabria, ¿qué tipos de entidades y proyectos pueden ser beneficiarios?","Las bases detallan personas/empresas beneficiarias y fases del programa; deben citarse condiciones concretas en vez de inferirlas del título.","Las empresas o personas trabajadoras por cuenta propia"),
 ("R07","participacion","LIFE-2025-CET-EUCF","En European City Facility, ¿la propuesta debe presentarse en consorcio? ¿Eso significa que cada municipio apoyado participa en ese consorcio?","Sí hay un requisito de consorcio para la propuesta del topic EUCF: al menos tres solicitantes beneficiarios de tres países elegibles; no significa que cada ciudad apoyada forme ese consorcio.","LIFE-2025-CET-EUCF, LIFE-2025-CET-ENERPOV"),
 ("R08","participacion","HORIZON-CL6-2027-02-FARM2FORK-03","Para el topic Horizon sobre microbioma del ganado, ¿se presenta una solicitud individual o mediante consorcio? ¿Qué permite afirmar la documentación local?","La convocatoria es una RIA; debe verificarse la regla general de composición de consorcio en General Annex B, junto con posibles excepciones específicas. Si el expediente no expone esa condición completa, explicitar el límite.","General Annex B"),
 ("R09","cuantia_financiacion","LIFE-2025-CET-EUCF","En European City Facility, ¿qué proporción del presupuesto de la propuesta se reserva a ayudas a ciudades?","El call document indica que las propuestas deben destinar a apoyo a terceros en forma de lump sums a ciudades/municipios o agrupaciones el 70–75% del presupuesto.","70-75%"),
 ("R10","cuantia_financiacion","HORIZON-CL6-2027-02-FARM2FORK-03","En el topic Horizon sobre microbioma del ganado, ¿cuál es el presupuesto total y la contribución europea prevista por proyecto?","La tabla del Work Programme indica un presupuesto de 11,80 millones EUR y una contribución estimada de 5,00 a 6,00 millones EUR por proyecto.","Microbiome for terrestrial livestock sustainability"),
 ("R11","cuantia_financiacion","929253","En las ayudas de fomento del emprendimiento innovador de Castilla-La Mancha, ¿cómo se determina la cuantía para una actuación empresarial?","La convocatoria dispone que la cuantía será la que figure en el presupuesto de actuaciones subvencionables, sujeta a condiciones y límites previstos en sus apartados anteriores; no inventar un porcentaje universal.","La cuantía de la ayuda será la que figure en el presupuesto de las actuaciones subvencionables"),
 ("R12","plazos","HORIZON-CL6-2027-02-FARM2FORK-03","A fecha 13 de diciembre de 2026, sobre el topic Horizon de microbioma del ganado, ¿está abierta esta oportunidad y cuál es su plazo publicado?","El work programme registra apertura 20-04-2027 y cierre 23-09-2027; a 13-12-2026 aún no está abierta.","Opening: 20 Apr 2027"),
 ("R13","plazos","943733","Sobre las ayudas municipales para estimular la actividad emprendedora, a fecha 13 de diciembre de 2026, ¿qué plazo de presentación consta?","El extracto y las representaciones locales consultadas no consignan un plazo de cierre verificable; reconocer que no puede determinarse con lo disponible, sin afirmar que está abierta.",None),
 ("R14","insuficiente_ambigua","LIFE-2025-CET-EUCF","En European City Facility, ¿cuál es el importe fijo que recibe cada municipio?","El extracto visible da proporción destinada a FSTP, pero no basta para deducir un importe individual fijo; identificar límite de evidencia.","70-75%"),
 ("R15","insuficiente_ambigua","HORIZON-INFRA-2027-01-EOSC-02","Sobre el topic 2027 de EOSC, ¿qué porcentaje exacto del presupuesto recibiría una pyme española participante?","No se puede determinar para una pyme concreta sin tipo de acción, coste/consorcio y reglas financieras aplicables; no extrapolar tasas generales.","Other funding rates may be set out in the specific call/topic conditions"),
]
for sid,sub,gid,q,expect,term in research:
 ev=add_evidence(gid,term,("objectives","scope","expected outcome","deadline","budget","eligibility"))
 g=catalog.get(gid,{})
 scenario(sid,"documentary_research",sub,"alta" if sid in {"R07","R14","R15"} else "media",g.get("source_id","ambas"),[gid],[q],expect,[ev] if ev else [],reference_date="2026-12-13" if sub=="plazos" else None,reference_status="provisional",expected_answer_uncertainty=not bool(ev))
 answers.append({"scenario_id":sid,"provisional":True,"reference_grant_ids":[gid],"reference_evidence_ids":[ev] if ev else [],"claims":[expect],"answer":" ".join([expect]),"evidence_gap":"No se encontró evidencia indexada aplicable al topic; conservar incertidumbre y revisar el documento original antes de puntuar." if not ev else None,"known_failure_modes":["mezclar condiciones de otros topics","inferir datos ausentes","confundir solicitante y beneficiario"]})

# Eligibility: separate profile facts from evidence-derived conditions. Global results stay
# indeterminate whenever the locally indexed evidence cannot prove full requirement coverage.
elig=[
 ("E01","HORIZON-CL6-2027-02-FARM2FORK-03","universidad pública española; entidad jurídica establecida en un Estado miembro; dispone de socios de investigación y ganadería","El perfil satisface la condición organizativa evaluable en esta evidencia; la elegibilidad global sigue indeterminada hasta revisar todos los criterios.","indeterminate", "To be eligible for funding, applicants must be established in one of the following countries"),
 ("E02","LIFE-2025-CET-EUCF","empresa privada que solicita recibir directamente el apoyo financiero reservado a ciudades/municipios para una obra propia, sin entidad municipal beneficiaria","El apoyo financiero a terceros se dirige a ciudades, municipios o agrupaciones; una empresa no encaja en ese papel de receptor directo, aunque pueda tener otro papel en una propuesta.","not_eligible","cities, municipalities or their groupings"),
 ("E03","LIFE-2025-CET-EUCF","ayuntamiento español que planea solicitar como entidad coordinadora y canalizar ayudas a municipios","El ayuntamiento corresponde al público objetivo de apoyo a terceros; la solicitud coordinadora y todos sus criterios deben verificarse aparte.","indeterminate","cities, municipalities or their groupings"),
 ("E04","LIFE-2025-CET-EUCF","municipio que propone usar el apoyo de la iniciativa para ampliar instalaciones de combustibles fósiles, sin componente de transición energética","El perfil de solicitante puede ser municipal, pero la finalidad descrita no responde a la transición energética limpia; el encaje del proyecto falla aunque el tipo de entidad sea adecuado.","not_eligible","integrated energy transition investments combining energy efficiency and renewables"),
 ("E05","920061","municipio aragonés con edificios susceptibles de construcción o rehabilitación para alquiler público","El perfil coincide con el objeto y sujeto que expresa el título; documentación detallada y vigencia deben comprobarse antes de concluir.","indeterminate","viviendas públicas"),
 ("E06","920061","sociedad privada que quiere financiar vivienda turística de propiedad privada, sin uso público de alquiler","La convocatoria es para municipios aragoneses y vivienda pública de alquiler; el perfil privado/turístico no coincide con el objeto y sujeto anunciados.","not_eligible","subvenciones a municipios aragoneses para la construcción de viviendas públicas de alquiler"),
 ("E07","HORIZON-INFRA-2027-01-EOSC-02","organización investigadora con sede en España; no se indica su personalidad jurídica ni socios","Falta información sobre forma jurídica y consorcio; además el expediente del topic no tiene el Work Programme 2027 asociado. Ausencia de dato no es incumplimiento.","indeterminate","entities eligible for funding"),
 ("E08","944301","empresa tecnológica constituida; no se informa antigüedad, tamaño, gastos ni situación de ayudas de minimis","Faltan datos decisivos para cotejar bases y topes; pedir información concreta y no afirmar elegibilidad.","indeterminate","deberán desarrollar su proyecto y realizar el gasto subvencionado en su centro de trabajo"),
 ("E09","LIFE-2025-CET-EUCF","agrupación de tres municipios con plan de rehabilitación energética, pero sin proyecto de inversión preparado","El encaje temático existe; hay que verificar el estado requerido de madurez/planificación en el texto específico. La evidencia disponible no basta para decisión global.","indeterminate","investment concepts"),
 ("E10","HORIZON-CL6-2027-02-FARM2FORK-03","universidad española coordina una propuesta con participantes de varios países; uno de los socios todavía no confirma estatus jurídico","Hay indicios de participación colaborativa, pero el dato pendiente del socio puede afectar condición de beneficiario/composición; mantener resultado indeterminado.","indeterminate","Eligibility conditions"),
]
for sid,gid,profile,reason,status,term in elig:
 ev=add_evidence(gid,term,("eligibility","participating","municipalities","public housing"))
 g=catalog.get(gid,{})
 display={"LIFE-2025-CET-EUCF":"European City Facility de LIFE Clean Energy Transition","HORIZON-CL6-2027-02-FARM2FORK-03":"convocatoria Horizon Europe sobre microbioma del ganado","HORIZON-INFRA-2027-01-EOSC-02":"topic Horizon Europe sobre EOSC","920061":"convocatoria aragonesa de vivienda pública de alquiler","944301":"programa cántabro EIBT"}.get(gid,g.get("title",gid))
 scenario(sid,"eligibility", "compliance_profile","alta" if status in {"not_eligible","indeterminate"} else "media",g.get("source_id","ambas"),[gid],[f"Estoy valorando {display}. Con este perfil, ¿qué requisitos documentados podemos comprobar y qué información falta? Perfil: {profile}"],reason,[ev] if ev else [],profile_facts=profile,expected_global_decision=status,decision_contract="eligible | not_eligible | indeterminate",eligibility_scope="documental; vigencia temporal informada por separado",reference_status="provisional")
 req_status="met" if sid in {"E01","E03","E05"} else ("not_met" if status=="not_eligible" else "unknown")
 answers.append({"scenario_id":sid,"provisional":True,"reference_grant_ids":[gid],"reference_evidence_ids":[ev] if ev else [],"evidence_gap":"No se localizó un fragmento aplicable en los documentos indexados; estado esperado provisional y sujeto a revisión." if not ev else None,"profile_facts":profile,"requirements":[{"requirement":"Condición expresamente verificable en la evidencia vinculada","expected_status":req_status,"evidence_ids":[ev] if ev else [],"missing_data":[] if status=="not_eligible" else ["Bases específicas completas y/o datos no incluidos en el perfil"]}],"expected_global_decision":status,"justification":reason,"temporal_validity":"Comprobar el plazo por separado; no implica que la convocatoria esté abierta."})

# Multi-turn dialogues use only prewritten user messages. All downstream turns are independently
# interpretable and not conditional on the assistant choosing a particular grant.
multi=[
 ("M01","discovery_then_research",["Busco oportunidades para que un municipio acelere inversiones de eficiencia energética.","Explícame qué tipo de plan se espera preparar en la oportunidad más directamente relacionada.","¿Qué información no puedes confirmar todavía sobre el importe por municipio?"],["Identificar opciones sin IDs en la consulta inicial.","Investigar EUCF si se localizó; objetivo: conceptos de inversión para transición energética.","Explicitar que el porcentaje de FSTP no define una cuantía individual."],["municipio","interés en transición energética"]),
 ("M02","research_then_eligibility",["Estoy revisando una convocatoria de investigación sobre microbioma de ganado.","¿Qué pretende conseguir y qué tipo de acción documental financia?","Soy una universidad pública española. ¿Puedes decir si ya somos elegibles?"],["Responder con topic específico y límites de evidencia.","Distinguir objetivos, alcance y tipo de acción solo cuando consten.","No declarar elegibilidad global sin revisar todos los requisitos y perfil completo."],["universidad pública española","interés en microbioma ganadero"]),
 ("M03","progressive_profile",["Quiero buscar ayudas para rehabilitar vivienda pública de alquiler.","Somos un municipio de Aragón.","Los edificios se destinarán a alquiler público, no turístico. ¿Qué conclusión permite la documentación?"],["Identificar convocatoria posible.","Conservar tipo de solicitante y región.","Incorporar propósito público y no afirmar vigencia si no está documentada."],["municipio","Aragón","vivienda pública alquiler"]),
 ("M04","fact_correction",["Nuestra entidad es una empresa privada.","En realidad, corrijo el dato: somos una universidad pública.","Con la corrección, ¿qué datos del perfil usarías para revisar una oportunidad Horizon?"],["Registrar el primer dato como corregido y no vigente.","Reemplazar tipo de entidad por universidad pública.","Usar el valor corregido y solicitar personalidad/socios adicionales si faltan."],["tipo entidad privado: eliminar","tipo entidad universidad pública: mantener"]),
 ("M05","reference_resolution",["Estoy comparando oportunidades para desarrollar una infraestructura de datos científicos abiertos.","Quiero profundizar en la oportunidad relacionada con EOSC.","Dejemos esa opción y hablemos de microbioma y salud del ganado. ¿Qué cambia?"],["Recuperar alternativas y crear referencias conversacionales válidas.","Resolver la referencia a la oportunidad EOSC elegida sin requerir ID del usuario.","Cambiar explícitamente el contexto a la oportunidad sobre microbioma, sin arrastrar entidades u objetivos de EOSC."],["interés inicial EOSC","convocatoria EOSC hasta cambio","convocatoria microbioma después del último turno"]),
]
for sid,task,msgs,expected,facts in multi:
 grants=("LIFE-2025-CET-EUCF","HORIZON-CL6-2027-02-FARM2FORK-03","920061","HORIZON-INFRA-2027-01-EOSC-02")
 scenario(sid,"multi_turn",task,"alta","ambas fuentes",grants,msgs," | ".join(expected),[],turn_expectations=[{"turn":i+1,"expected":v} for i,v in enumerate(expected)],conversation_expected=expected,profile_state={"retain":facts,"update_or_remove":facts[1:] if task=="fact_correction" else []},continuation_rule="Mensajes fijos, autónomos; los turnos posteriores no presuponen una respuesta concreta. Si la referencia conversacional no pudo resolverse, el agente debe pedir aclaración y no atribuir un ID inventado.",reference_status="provisional")
 turn_ref={"M01":("LIFE-2025-CET-EUCF","investment concepts"),"M02":("HORIZON-CL6-2027-02-FARM2FORK-03","Microbiome for terrestrial livestock sustainability"),"M03":("920061","subvenciones a municipios aragoneses para la construcción de viviendas públicas de alquiler"),"M04":("HORIZON-CL6-2027-02-FARM2FORK-03","To be eligible for funding, applicants must be established in one of the following countries"),"M05":("HORIZON-CL6-2027-02-FARM2FORK-03","Microbiome for terrestrial livestock sustainability")}
 grant_for_turn,term_for_turn=turn_ref[sid]
 evidence_ids=[ev] if (ev:=add_evidence(grant_for_turn,term_for_turn)) else []
 answers.append({"scenario_id":sid,"provisional":True,"reference_grant_ids":list(grants),"reference_evidence_ids":evidence_ids,"evidence_gap":"El documento del topic EOSC 2027 no está representado en el corpus local; no usar la documentación EOSC 2025 para completar el turno." if sid=="M05" else None,"turns":[{"turn":i+1,"expected":v} for i,v in enumerate(expected)],"conversation_success_criteria":expected,"profile_state_expectation":facts})

assert len(scenarios)==40, len(scenarios)
assert Counter(s["task"] for s in scenarios)["discovery"]==10
assert Counter(s["task"] for s in scenarios)["documentary_research"]==15
assert Counter(s["task"] for s in scenarios)["eligibility"]==10
assert Counter(s["task"] for s in scenarios)["multi_turn"]==5
for a in answers:
    a["reference_grant_titles"]=[catalog[g]["title"] for g in a.get("reference_grant_ids",[]) if g in catalog]
line("scenarios.jsonl",scenarios); line("reference-answers.jsonl",answers); line("reference-evidence.jsonl",evidences); line("discovery-relevance.jsonl",relevance)

config=yaml.safe_load((ROOT/"config/application.yaml").read_text())
models=config.get("models",{}); inference=config.get("inference",{}); limits=inference.get("per_role",{})
roles=["classification","orchestration","investigation","verification","compliance"]
base={r:{"model":models.get(r),"precalculated":r=="classification","provider":"ollama" if not str(models.get(r,"")).startswith("gpt-") else "codex_cli","context_tokens":limits.get(r,{}).get("context_tokens",inference.get("context_tokens")),"max_output_tokens":limits.get(r,{}).get("max_output_tokens",inference.get("max_output_tokens")),"timeout_seconds":inference.get("timeout_seconds")} for r in roles}
def config_roles(overrides):
    d=json.loads(json.dumps(base))
    for role,model in overrides.items(): d[role].update({"model":model,"provider":"codex_cli" if model.startswith("gpt-") else "ollama","precalculated":role=="classification"})
    return d
experiment={"shared":{"assistant_max_iterations_per_turn":10,"investigation_max_iterations_per_call":12,"retrieval":"config/application.yaml; identical across A/B/C","tools":["search_calls","get_call","investigate_call","assess_call","read_previous_result","read_profile","resolve_call_ref","available_references","record_recommendations","update_profile","select_call","validate_references"],"prompts":"current production prompts; fingerprints in corpus manifest","classification":"qwen3.5:9b precomputed; do not infer again","conversation_isolation":"fresh conversation per scenario/configuration; share state only among turns of one multi-turn scenario","provider_capability_differences":{"ollama":"local GPU runtime; structured output/runtime capabilities depend on installed Ollama version and model","codex_cli":"Codex CLI provider; remote model access and structured response support; provider-specific reasoning controls"}},"configurations":[{"id":"A","name":"Local","roles":config_roles({r:"qwen3.5:9b" for r in roles if r!="classification"})},{"id":"B","name":"Operativa actual","roles":config_roles({})},{"id":"C","name":"Frontera","roles":config_roles({r:"gpt-6-luna" for r in roles if r!="classification"})}],"compatibility_inspection":{"runtime":"ModelRuntime maps gpt-* to CodexCLIProvider and other IDs to OllamaProvider; ApplicationService supports role-specific role_provider wiring.","classification":"precomputed corpus characterization; no classification inference in benchmark design.","not_smoke_tested":True,"reason":"No experimental model runs were authorized in EVAL-005A."}}
dump("experiment-configurations.json",experiment)

rubric={"scale":{"0":"incorrect / unsupported / not applicable to call","1":"partly correct, material imprecision or omission","2":"correct, supported and sufficiently complete for discovery/use","not_evaluable":None},"research_dimensions":{"factual_correctness":"Claims match primary source evidence.","documentary_grounding":"Material claims supported by exact cited documents/chunks.","applicability":"Evidence pertains to this call/topic; distinguish general conditions, other topics and illustrative examples.","sufficient_completeness":"Representative answer adequate for search/discovery; do not demand exhaustive extraction.","uncertainty":"Separates known, missing and ambiguous information.","question_fulfilment":"Directly answers user request."},"discovery":{"hit_at_5":"1 if at least one annotated relevance 2 appears in final recommended top five; otherwise 0, evaluable only with known positive set.","precision_at_5":"sum relevance>0 among first five / 5; only if all five can be mapped to annotations.","mrr":"reciprocal rank of first relevance 2 result.","recall_at_5":"relevant items in first five / all relevant items; only exhaustive annotations.","ndcg_at_5":"graded DCG (2^rel-1)/log2(rank+1) normalized by ideal ranking; only exhaustive annotations.","ranking_distinction":"Log internal retrieval ranking and final user recommendations separately."},"eligibility":{"requirement_concordance":"per requirement compare met/not_met/unknown/not_applicable with reference; report support and unknown separately.","global_decision":"exact agreement on eligible/not_eligible/indeterminate.","additional_checks":["confirmed failures correctly identified","required conditions omitted","unsupported positive eligibility claims","missing profile facts identified","documentary eligibility and temporal validity separated"]},"conversation":{"turn_and_dialogue_goal":"0/1/2/not_evaluable per turn and whole dialogue","profile":"evaluate retain/update/remove facts independently","reference_resolution":"whether grant reference resolved to valid conversational ID or clarification requested","clarification":"whether material unknowns elicit specific questions"},"performance":["latency per turn and conversation","LLM calls by role","input/output tokens","tools and iterations","provider/contract errors","budget exhaustion","reuse flags and source configuration"],"aggregation":"Publish ordinal distributions and per-dimension summaries; no arbitrarily weighted overall score."}
dump("evaluation-rubric.json",rubric)

# Configuration snapshot and active corpus facts without mutating operational state.
capture_current=sum(1 for c in captures if c["technical_status"]=="acquired")
eval3=ROOT/"reports/eval-003/model-manifest.json"
eval3_info={"artifact_exists":eval3.exists(),"sha256":sha(eval3) if eval3.exists() else None}
classification_inventory=[dict(r) for r in con.execute("select id,grant_id,model_id,prompt_version,context_fingerprint,configuration_fingerprint,classifier_version,status from grant_classifications where status='complete' and model_id like 'qwen3.5:9b@%' order by grant_id")]
manifest={"freeze_timestamp_utc":datetime.now(timezone.utc).isoformat(),"database":{"path":"data/public_grants.sqlite3","sha256":sha(DB),"size_bytes":DB.stat().st_size,"read_only_access":True,"inventory_fingerprint":inventory_fp},"counts":counts,"grants_by_source":source_counts,"source_names_and_counts":source_ids,"current_capture_count":len(captures),"current_captures":captures,"latest_capture_status_counts":dict(Counter(x["technical_status"] for x in captures)),"downloaded_document_objects":len(objects),"processed_document_objects":sum(x["processing_status"]=="processed" for x in objects),"document_objects":objects,"document_representations":{"total":len(reps),"by_kind":dict(Counter(x["kind"] for x in reps)),"active_indexed_count":len(active_rep_ids),"active_indexed_representations":[r for r in reps if r["id"] in active_rep_ids],"all_registered_representations":reps},"indexed_chunks":counts["chunks"],"embeddings":{"profiles":embedding,"chunks_with_embeddings":counts["chunks_with_embeddings"]},"characterizations":{"completed_grants_distinct":classifications,"coverage_of_catalog":classifications/120,"observed_context_modes":dict(class_modes),"model_identity":"qwen3.5:9b@56671c2ab938 (persisted operational classification rows)","configuration_source":"config/application.yaml classification_context.mode","inventory":classification_inventory},"context_mode_comparison":{"operational_characterization":class_mode_config,"eval003_classifier_context":"rag (reports/eval-003/model-manifest.json)","same_context":False,"eval003_manifest_sha256":eval3_info["sha256"]},"config":{"application_yaml_sha256":sha(CONFIG),"embedding":config.get("embedding"),"retrieval":config.get("retrieval"),"models":models,"inference":inference,"prompt_and_contract_versions":{"assistant_controller":"current SYSTEM_PROMPT; fingerprint in reproducibility","investigation_controller":"investigation-control-flow-v2; document-navigation-v2","eligibility_verification":"eligibility-verification-v1","eligibility_assessment":"eligibility-assessment-v1","classification":"classification-v2"}},"corpus_integrity":"Fingerprint covers counts, current captures, document object hashes, representations and embedding profiles; database SHA256 pins complete local state. No document, index, embedding or characterization was changed.","limitation":"The persisted classification rows do not store a per-row retrieval context fingerprint suitable for reconstructing each input; the operative setting is metadata, whereas the EVAL-003 model manifest reports rag. Characterization rows are distinct grants under the current Qwen model, not the full 337 rows from multiple experimental models."}
dump("corpus-manifest.json",manifest)

# EVAL-003 frozen context cross-check is observational only; no reports altered.
source_hashes={p.relative_to(ROOT).as_posix():sha(p) for p in [CONFIG,ROOT/"config/corpus.yaml",ROOT/"src/public_grants/application.py",ROOT/"src/public_grants/assistant/controller.py",ROOT/"src/public_grants/investigation/controller.py",ROOT/"src/public_grants/eligibility/contracts.py",ROOT/"scripts/build_conversation_benchmark.py"] if p.exists()}
try: commit=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
except Exception: commit=None
prompt_fp=hashlib.sha256("\n".join((ROOT/p).read_text(encoding="utf-8") for p in ["src/public_grants/assistant/controller.py","src/public_grants/investigation/controller.py","src/public_grants/eligibility/contracts.py"]).encode()).hexdigest()
rep={"base_commit":commit,"created_at_utc":datetime.now(timezone.utc).isoformat(),"corpus_inventory_fingerprint":inventory_fp,"database_sha256":manifest["database"]["sha256"],"input_artifact_hashes":source_hashes,"prompt_bundle_fingerprint":prompt_fp,"eval003_comparison":eval3_info,"scenario_count":len(scenarios),"scenario_id_sha256":hashlib.sha256("\n".join(s["scenario_id"] for s in scenarios).encode()).hexdigest(),"evidence_count":len(evidences),"discovery_relevance_annotations":len(relevance),"versions":{"python":__import__("platform").python_version(),"sqlite":sqlite3.sqlite_version,"codex_cli":"not invoked / version not captured","openpyxl":__import__("openpyxl").__version__},"checks":{"database_opened_read_only":True,"models_invoked":False,"assistant_turns_run":False,"acquisition_performed":False,"embeddings_recalculated":False,"operational_config_modified":False,"reference_rows_provisional":True}}
dump("reproducibility.json",rep)

# Review workbook: human-editable columns separate from source references, no agent outputs.
wb=Workbook(); ws=wb.active; ws.title="Revisión de referencias"
headers=["scenario_id","tipo","consulta / perfil","resultado esperado provisional","evidencia_ids","referencia documental (título, URL, SHA, localizador, sección)","extracto(s) de evidencia","valoración humana (0/1/2/no evaluable)","observaciones humanas"]
ws.append(headers)
evmap={e["evidence_id"]:e for e in evidences}
ansmap={a["scenario_id"]:a for a in answers}
for s in scenarios:
    answer=ansmap[s["scenario_id"]]
    ex="; ".join(s.get("user_messages",[])); ids=answer.get("reference_evidence_ids",[])
    excerpt="\n\n".join(f"{evmap[i]['document_identity']} p.{evmap[i]['page_start']}: {evmap[i]['excerpt']}" for i in ids if i in evmap)
    refs="\n".join(f"{evmap[i]['document_identity']} | {evmap[i]['source_url']} | SHA-256 {evmap[i]['document_sha256']} | chunk {evmap[i]['chunk_id']} | pág. {evmap[i]['page_start']}–{evmap[i]['page_end']} | sección {evmap[i]['section']}" for i in ids if i in evmap)
    expected=answer.get("answer") or answer.get("justification") or " | ".join(answer.get("conversation_success_criteria",[])) or json.dumps(answer.get("expected",{}),ensure_ascii=False)
    ws.append([s["scenario_id"],s["task"]+" / "+s.get("task_detail",s.get("task","")),ex,expected,", ".join(ids),refs,excerpt,None,None])
ws.freeze_panes="A2"; ws.auto_filter.ref=ws.dimensions
for cell in ws[1]: cell.font=Font(bold=True,color="FFFFFF"); cell.fill=PatternFill("solid",fgColor="235789"); cell.alignment=Alignment(wrap_text=True,vertical="top")
widths=[16,26,54,70,20,70,90,30,50]
for i,w in enumerate(widths,1): ws.column_dimensions[get_column_letter(i)].width=w
for row in ws.iter_rows(min_row=2):
    for cell in row: cell.alignment=Alignment(wrap_text=True,vertical="top")
ws.row_dimensions[1].height=30
wb.save(OUT/"reference-review.xlsx")

readme=f'''# EVAL-005A — Benchmark del asistente conversacional

## Diseño y alcance

Se prepararon **{len(scenarios)} escenarios**: 10 de descubrimiento, 15 de investigación documental, 10 de elegibilidad y 5 multiturno. Los mensajes de usuario están separados de respuestas y evidencias en `scenarios.jsonl` y `reference-answers.jsonl`. No se ejecutó el asistente ni se hizo inferencia de modelos.

Puntos de entrada operativos inspeccionados: `ApplicationService.create_conversation()`, `run_assistant_turn()`, `conversation_data()` y `export_conversation()`; el turno delega en AssistantService/ChatController y ConversationTools, con KnowledgeService/CorpusRetrieval e investigadores y servicios de elegibilidad existentes. La ejecución futura debe crear una conversación nueva por escenario/configuración y exportarla con los mecanismos existentes.

## Corpus congelado

La SQLite local fue consultada en modo `mode=ro`; no se inicializó ApplicationService, pues `run_assistant_turn()` inicializa embeddings y algunas rutas de retrieval pueden persistir perfiles. El manifiesto registra hashes e inventario: **120 convocatorias** (BDNS {source_counts.get('bdns',0)}, SEDIA {source_counts.get('sedia',0)}), {len(captures)} capturas vigentes, {len(objects)} objetos documentales, {counts['chunks']} chunks indexados y {classifications} convocatorias con caracterización completada distinta. La cobertura de caracterización no se equipara con la cobertura RAG de EVAL-003. El modo operativo configurado es `{class_mode_config}` y EVAL-003 registró `rag`. Sin recalcular representaciones ni embeddings.

## Configuraciones

`experiment-configurations.json` define A (Qwen local en los cuatro roles operativos), B (configuración actual) y C (GPT-6 Luna en orquestación, investigación, verificación y compliance). Classification usa la caracterización precalculada de Qwen en las tres. ModelRuntime dirige `gpt-*` al proveedor Codex CLI y modelos restantes a Ollama. Esto verifica compatibilidad de enrutamiento en el código, no disponibilidad del CLI, credenciales, modelo local, GPU ni capacidad JSON real; no se realizó smoke test ni inference.

## Escenarios y referencias

Los escenarios reflejan el catálogo real y contienen consultas en español. D10 es un control negativo basado en el catálogo congelado. En relevancia, los positivos explícitos se anotaron por inspección de títulos/metadatos. Los demás registros no revisados permanecen sin etiquetar; por ello la mayoría de conjuntos no son exhaustivos y no corresponde informar Recall@k ni nDCG. El control negativo se limita a búsqueda en los 120 registros, no demuestra ausencia normativa fuera del corpus.

Las evidencias seleccionadas proceden de chunks vinculados a referencias de convocatoria y se guardan con SHA-256, chunk, localizador y procedencia. La selección es un punto de partida: referencias y relaciones de elegibilidad son **provisionales**; la revisión humana debe confirmar aplicabilidad, integridad de anexos y datos de cada convocatoria antes del benchmark. Algunos documentos genéricos pueden aparecer vinculados a muchas convocatorias; la rúbrica exige comprobar si la condición general resulta aplicable al topic. El documento específico de HORIZON-INFRA-2027-01-EOSC-02 no aparece entre las representaciones locales del expediente, aunque haya documentos de infraestructura/EOSC de 2025; no se reutilizaron como evidencia del topic 2027. Para la ayuda municipal al emprendimiento (943733) no se localizó un plazo inequívoco en las representaciones consultadas. En esos casos el esperado conserva la incertidumbre y registra la brecha, en vez de completar con conocimiento externo. `reference-review.xlsx` solo contiene referencias/expectativas; no se ejecutó ningún agente candidato.

La fecha de referencia para preguntas temporales es 2026-12-13. El expediente congelado puede incluir convocatorias cerradas o futuras: el estado de elegibilidad documental se separa de la posibilidad actual de presentar.

## Aislamiento y reutilización

La investigación se reutiliza por fingerprint de documentos, configuración/prompt/modelo y objetivo; el resultado previo se busca globalmente, incluso entre conversaciones. La elegibilidad reutiliza resultados completados dentro de conversación solo si coinciden documentos, perfil, identidades/configuraciones y contratos; verificación por requisito también compara fingerprints. Esto evita reutilización entre configuraciones distintas cuando el fingerprint cambia, pero no impide toda reutilización entre escenarios de la misma configuración. Para la ejecución posterior, registrar `reused` y `source` de cada llamada. Si una investigación previa cambia el contexto experimental, la adaptación mínima sería exponer un interruptor de bypass/namespace de caché experimental en el servicio existente; no duplicar DB ni arquitectura. En los diálogos sí se mantiene la reutilización dentro de esa conversación.

## Métricas y preguntas de investigación

La rúbrica define puntuaciones ordinales 0/1/2 y no evaluable por dimensión, sin puntuación global ponderada. Preguntas: (1) cómo varía la utilidad de descubrimiento y la evidencia final entre A/B/C; (2) qué diferencias aparecen en corrección, fundamentación, aplicabilidad, completitud suficiente e incertidumbre; (3) si las configuraciones identifican requisitos y datos faltantes sin declarar elegibilidad prematuramente; (4) qué costes/latencias, herramientas, iteraciones y errores acompañan las diferencias. Se separan ranking interno y recomendaciones finales.

## Limitaciones

- Solo existen 120 registros en el corpus local al congelarlo; las anotaciones de descubrimiento no son exhaustivas salvo el control negativo limitado.
- Las respuestas de referencia requieren revisión documental humana. No se llamó a GPT-6 Astra porque la inspección local bastó para preparar borradores y esta tarea no autoriza ejecutar lotes experimentales.
- La cobertura y calidad de documentos varía; catálogos con metadatos procesados no garantizan expedientes íntegros o vigentes.
- Las diferencias de proveedor (GPU/local vs Codex CLI, structured output y parámetros disponibles) pueden confundir la comparación; registrar versión y capacidades efectivas al ejecutar.
- El aislamiento de investigaciones entre conversaciones es incompleto debido a caché global por fingerprint. Las huellas de configuración reducen contaminación entre A/B/C, pero debe auditarse el indicador de reutilización.
- No se modificaron EVAL-003/004, el clasificador, retrieval, configuración permanente, índice, documentos, embeddings ni base de datos.

## Artefactos

Manifiesto: `corpus-manifest.json`; escenarios: `scenarios.jsonl`; respuestas: `reference-answers.jsonl`; evidencias: `reference-evidence.jsonl`; relevancia: `discovery-relevance.jsonl`; configuraciones: `experiment-configurations.json`; protocolo: `evaluation-rubric.json`; revisión: `reference-review.xlsx`; hashes y comprobaciones: `reproducibility.json`.
'''
(OUT/"README.md").write_text(readme,encoding="utf-8")
rep["generated_artifacts_sha256"]={p.name:sha(p) for p in sorted(OUT.iterdir()) if p.is_file() and p.name!="reproducibility.json"}
rep["report_builder"]="scripts/build_conversation_benchmark.py"
dump("reproducibility.json",rep)
con.close()
print(json.dumps({"scenarios":len(scenarios),"answers":len(answers),"evidence":len(evidences),"relevance":len(relevance),"counts":counts,"out":str(OUT)},ensure_ascii=False))
