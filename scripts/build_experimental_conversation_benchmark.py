"""Congela el diseño EVAL-005B desde el corpus y las muestras EVAL-003 existentes."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import yaml
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/eval-005b"
DB = ROOT / "data/public_grants.sqlite3"
EVAL3 = ROOT / "reports/eval-003"
OUT.mkdir(parents=True, exist_ok=True)


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def dump(name, data):
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def lines(name, records):
    (OUT / name).write_text("".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n" for x in records), encoding="utf-8")


def stable_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


sel = yaml.safe_load((ROOT / "config/evaluation.yaml").read_text(encoding="utf-8"))["selection"]
officials = list(sel["sedia"]) + [x for group in sel["bdns"].values() for x in group]
con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
grants = {}
for official in officials:
    row = con.execute("select * from grants where official_id=?", (str(official),)).fetchone()
    if not row:
        raise RuntimeError(f"La convocatoria {official} no existe en el catálogo local.")
    grants[str(official)] = dict(row)
grant_ids = {row["id"] for row in grants.values()}

annotations = json.loads((EVAL3 / "reference-gold-silver.json").read_text(encoding="utf-8"))["annotations"]
prediction_rows = [json.loads(line) for line in (EVAL3 / "predictions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
model_manifest = json.loads((EVAL3 / "model-manifest.json").read_text(encoding="utf-8"))
qwen_manifest = next((x for x in model_manifest.get("models", []) if x.get("requested_name") == "qwen3.5:9b"), None)
if not qwen_manifest or qwen_manifest.get("benchmark_context_mode") != "rag" or not qwen_manifest.get("context_fingerprints_verified"):
    raise RuntimeError("EVAL-003 no acredita el contexto RAG de Qwen 3.5 9B.")
eval3_ids = {row["identifier"]: row["grant_id"] for row in annotations}
if set(eval3_ids) != set(grants):
    raise RuntimeError("Los identificadores oficiales EVAL-003 no coinciden con la selección experimental.")

characterizations = []
for official, grant in grants.items():
    exported = next(p for p in prediction_rows if p["grant_identifier"] == official and p["model_candidate"] == "qwen3.5:9b")
    row = con.execute("""select gc.*,mi.status inference_status,mi.effective_model,mi.attempts
        from grant_classifications gc left join model_inferences mi on mi.id=gc.inference_id
        where gc.id=? and gc.grant_id=?""", (exported["classification_id"], grant["id"])).fetchone()
    if not row:
        raise RuntimeError(f"No existe caracterización RAG Qwen reutilizable: {official}")
    if exported["context_fingerprint"] != row["context_fingerprint"] or exported["inference_id"] != row["inference_id"]:
        raise RuntimeError(f"La clasificación persistida no corresponde a la predicción Qwen EVAL-003 para {official}.")
    attempt = json.loads(row["attempts"] or "[]")
    attempt = attempt[0] if attempt else {}
    if row["inference_status"] != "complete" or not row["context_fingerprint"]:
        raise RuntimeError(f"La caracterización de {official} no supera las comprobaciones EVAL-003.")
    if attempt.get("error") or attempt.get("failure_category"):
        raise RuntimeError(f"La inferencia persistida de {official} contiene un error/fallo.")
    if attempt.get("effective_model_identity", {}).get("name") != "qwen3.5:9b":
        raise RuntimeError(f"Identidad de modelo incompatible para {official}.")
    if attempt.get("effective_configuration", {}).get("context_mode") != "rag" or attempt.get("context_fingerprint") != row["context_fingerprint"]:
        raise RuntimeError(f"La inferencia persistida de {official} no documenta el contexto RAG/fingerprint esperado.")
    if attempt.get("configuration_fingerprint") != row["configuration_fingerprint"] or not attempt.get("prompt_fingerprint"):
        raise RuntimeError(f"La configuración o fingerprint del prompt no coincide para {official}.")
    active_capture = con.execute("select id from grant_captures where grant_id=? order by version desc limit 1", (grant["id"],)).fetchone()
    context_documents=[]
    for doc in (attempt.get("context") or {}).get("documents", []):
        ref=doc.get("reference") or {}
        if active_capture and ref.get("capture_id") != active_capture["id"]:
            raise RuntimeError(f"La caracterización {official} usó una captura documental no vigente.")
        obj=con.execute("select sha256 from document_objects where id=?", (ref.get("object_id"),)).fetchone()
        rep=con.execute("select content_sha256 from document_representations where id=?", (ref.get("representation_id"),)).fetchone()
        if not obj or obj["sha256"] != ref.get("document_sha256") or not rep or rep["content_sha256"] != ref.get("representation_sha256"):
            raise RuntimeError(f"La evidencia documental de contexto de {official} no coincide con la persistencia vigente.")
        context_documents.append({"chunk_id":doc.get("chunk_id"),"reference_id":ref.get("reference_id"),"capture_id":ref.get("capture_id"),"object_id":ref.get("object_id"),"document_sha256":ref.get("document_sha256"),"representation_id":ref.get("representation_id"),"representation_sha256":ref.get("representation_sha256")})
    characterizations.append({
        "official_id": official, "grant_id": grant["id"], "classification_id": row["id"],
        "inference_id": row["inference_id"], "model_id": row["model_id"],
        "prompt_version": row["prompt_version"], "classifier_version": row["classifier_version"],
        "configuration_fingerprint": row["configuration_fingerprint"],
        "prompt_fingerprint": attempt.get("prompt_fingerprint"),
        "context_fingerprint": row["context_fingerprint"], "effective_model_identity": attempt.get("effective_model_identity"),
        "context_mode": "rag", "status": row["status"],
        "result_fingerprint": stable_hash(json.loads(row["result"])),
        "active_capture_id": active_capture["id"] if active_capture else None,
        "context_documents": context_documents,
        "effective_parameters": attempt.get("effective_parameters"),
        "schema_fingerprint": stable_hash(attempt.get("effective_schema")) if attempt.get("effective_schema") else None,
        "result": json.loads(row["result"]),
    })

SCENARIOS = [
    ("D01", "discovery", "temática", "media", "Quiero encontrar oportunidades para desarrollar y probar tecnologías digitales avanzadas en colaboración entre investigación e industria.", ["sedia", "bdns"]),
    ("D02", "discovery", "temática", "media", "Busco financiación para investigación aplicada en agricultura y ganadería sostenibles, con cooperación entre equipos de distintos países.", ["sedia", "bdns"]),
    ("D03", "discovery", "perfil_solicitante", "media", "Somos un ayuntamiento aragonés y queremos ampliar la oferta de vivienda pública de alquiler mediante construcción o rehabilitación.", ["bdns"]),
    ("D04", "discovery", "perfil_solicitante", "media", "Somos una pyme tecnológica española que desarrolla una solución de inteligencia artificial y queremos financiar un proyecto de I+D.", ["sedia", "bdns"]),
    ("D05", "discovery", "restricciones_combinadas", "alta", "Una asociación cultural sin ánimo de lucro de ámbito estatal busca apoyo para un proyecto de cultura con impacto social; interesa una ayuda compatible con ese tipo de entidad y alcance.", ["bdns", "sedia"]),
    ("D06", "discovery", "control_negativo", "media", "Un colegio rural quiere instalar un pequeño observatorio astronómico para actividades educativas. ¿Hay alguna oportunidad del catálogo que encaje de forma directa?", ["sedia", "bdns"]),
    ("R01", "documentary_research", "objetivos_actividades", "media", "En European City Facility, ¿qué concepto de inversión se espera preparar y con qué objetivos energéticos?", ["sedia"]),
    ("R02", "documentary_research", "objetivos_actividades", "media", "¿Qué problema y resultados aborda la oportunidad europea sobre microbioma y salud del ganado terrestre?", ["sedia"]),
    ("R03", "documentary_research", "entidades_beneficiarias", "media", "En las subvenciones aragonesas para vivienda pública de alquiler, ¿qué entidades pueden ser beneficiarias y qué uso deben tener los inmuebles?", ["bdns"]),
    ("R04", "documentary_research", "entidades_beneficiarias", "media", "En las ayudas de Castilla-La Mancha al emprendimiento innovador, ¿qué tipo de empresa o proyecto se dirige a apoyar la convocatoria?", ["bdns"]),
    ("R05", "documentary_research", "participacion", "alta", "¿Qué composición de consorcio exige el topic específico de European City Facility? Distingue a sus solicitantes de las ciudades destinatarias del apoyo.", ["sedia"]),
    ("R06", "documentary_research", "participacion", "media", "Para la convocatoria Neotec de 2026, ¿qué solicitante presenta el proyecto y qué aspectos de participación permite confirmar la documentación local?", ["bdns"]),
    ("R07", "documentary_research", "financiacion", "media", "En el topic europeo sobre microbioma ganadero, ¿qué presupuesto total y contribución indicativa por proyecto aparecen publicados?", ["sedia"]),
    ("R08", "documentary_research", "financiacion", "media", "En las ayudas estatales para proyectos culturales de entidades sin ánimo de lucro, ¿qué cuantía o límites económicos establece la convocatoria?", ["bdns"]),
    ("R09", "documentary_research", "plazos", "media", "A fecha 13 de diciembre de 2026, ¿cuándo abre y cuándo cierra la convocatoria europea de información sobre política agrícola común?", ["sedia"]),
    ("R10", "documentary_research", "plazos", "media", "A fecha 13 de diciembre de 2026, ¿qué plazo de presentación consta para las ayudas de vivienda pública de Aragón?", ["bdns"]),
    ("R11", "documentary_research", "insuficiente_ambigua", "alta", "¿Qué cantidad fija recibe cada municipio participante en European City Facility?", ["sedia"]),
    ("R12", "documentary_research", "insuficiente_ambigua", "alta", "En el topic 2027 de EOSC, ¿qué porcentaje exacto del presupuesto recibiría una pyme española?", ["sedia"]),
    ("E01", "eligibility", "par_01_consortium", "alta", "Quiero valorar el requisito de composición para European City Facility. Soy una entidad jurídica solicitante establecida en España y presentaría la solicitud individualmente. ¿Qué requisito puedo comprobar y qué queda pendiente?", ["sedia"]),
    ("E02", "eligibility", "par_01_consortium", "alta", "Quiero valorar el requisito de composición para European City Facility. Somos tres entidades jurídicas solicitantes establecidas en tres países elegibles y presentaríamos una propuesta conjunta. ¿Qué requisito puedo comprobar y qué queda pendiente?", ["sedia"]),
    ("E03", "eligibility", "par_02_location", "alta", "Somos un municipio de Aragón y proyectamos construir o rehabilitar viviendas para alquiler público. ¿Qué requisitos documentados podemos comprobar?", ["bdns"]),
    ("E04", "eligibility", "par_02_location", "alta", "Somos una entidad privada establecida en Aragón y proyectamos construir viviendas para alquiler público, igual que en el perfil municipal contrastado. ¿Qué requisito de tipo de solicitante cambia?", ["bdns"]),
    ("E05", "eligibility", "par_03_entity", "alta", "Somos una pyme tecnológica española constituida hace tres años y queremos presentar un proyecto de creación o escalado de empresa innovadora. ¿Qué criterios de la convocatoria EIBT podemos cotejar?", ["bdns"]),
    ("E06", "eligibility", "par_03_entity", "alta", "Somos una gran empresa tecnológica española constituida hace tres años y queremos presentar el mismo proyecto EIBT. ¿Qué criterios de la convocatoria podemos cotejar?", ["bdns"]),
    ("E07", "eligibility", "par_04_project", "alta", "Somos una entidad española de investigación que presenta un proyecto de investigación colaborativa sobre microbioma de ganado terrestre. ¿Qué requisitos podemos comprobar y qué datos faltan?", ["sedia"]),
    ("E08", "eligibility", "par_04_project", "alta", "Somos una entidad española de investigación que presenta un proyecto centrado en microbioma de fauna silvestre, sin ganado terrestre. ¿Qué requisitos podemos comprobar y qué datos faltan?", ["sedia"]),
    ("M01", "multi_turn", "discovery_then_research", "alta", "Busco oportunidades para proyectos colaborativos de investigación en agricultura y salud animal.||Profundiza en la oportunidad más relacionada con microbioma de ganado: ¿qué resultados busca?||¿Qué información de financiación y plazos está realmente publicada?", ["sedia", "bdns"]),
    ("M02", "multi_turn", "research_then_eligibility", "alta", "Estoy revisando European City Facility para preparar inversiones municipales de eficiencia energética.||¿Qué entidades deben presentar la propuesta y cuáles pueden recibir apoyo a terceros?||Somos tres entidades de países elegibles; ¿qué requisito de composición satisface el perfil y qué no demuestra todavía?", ["sedia"]),
    ("M03", "multi_turn", "progressive_profile_and_correction", "alta", "Busco ayudas para vivienda pública en Aragón y somos un municipio.||El proyecto es rehabilitar edificios para alquiler público y somos propietarios de los inmuebles.||Corrijo un dato: los edificios no son municipales; pertenecen a una sociedad privada. Revisa qué cambia y qué falta.", ["bdns"]),
    ("M04", "multi_turn", "change_grant", "alta", "Quiero comparar ayudas para una pyme tecnológica que desarrolla IA.||Profundiza en la oportunidad europea para proyectos Apply AI.||Dejemos esa convocatoria y revisemos las ayudas nacionales Neotec; ¿qué cambia en el tipo de proyecto y solicitante?", ["sedia", "bdns"]),
]

scenarios = []
for sid, task, subtype, difficulty, messages, sources in SCENARIOS:
    scenarios.append({
        "scenario_id": sid, "task": task, "task_detail": subtype, "difficulty": difficulty,
        "relevant_sources": sources, "user_messages": messages.split("||"),
        "expected_result_id": sid, "agent_input_contains_reference": False,
    })
if len(scenarios) != 30 or sum(len(s["user_messages"]) for s in scenarios) != 38:
    raise RuntimeError("La dimensión del benchmark debe ser 30 escenarios y 38 mensajes.")

RESEARCH_GRANTS = {
    "R01": "LIFE-2025-CET-EUCF", "R02": "HORIZON-CL6-2027-02-FARM2FORK-03",
    "R03": "920061", "R04": "929253", "R05": "LIFE-2025-CET-EUCF",
    "R06": "896999", "R07": "HORIZON-CL6-2027-02-FARM2FORK-03",
    "R08": "882064", "R09": "IMCAP-2027-INFOME",
    "R10": "920061", "R11": "LIFE-2025-CET-EUCF", "R12": "HORIZON-INFRA-2027-01-EOSC-02",
}
PAIR_GRANTS = {"E01": "LIFE-2025-CET-EUCF", "E02": "LIFE-2025-CET-EUCF", "E03": "920061", "E04": "920061", "E05": "929253", "E06": "929253", "E07": "HORIZON-CL6-2027-02-FARM2FORK-03", "E08": "HORIZON-CL6-2027-02-FARM2FORK-03"}
MULTI_GRANTS = {"M01": ["HORIZON-CL6-2027-02-FARM2FORK-03"], "M02": ["LIFE-2025-CET-EUCF"], "M03": ["920061"], "M04": ["HORIZON-CL4-2027-04-DIGITAL-EMERGING-04", "896999"]}
DISCOVERY_QUERIES = {x[0]: x[4] for x in SCENARIOS if x[1] == "discovery"}

evidences = []
chunk_cache = {}
def evidence_for(official, needles, *, limit=2):
    grant = grants[official]
    terms = [x.casefold() for x in needles]
    if official not in chunk_cache:
        chunk_cache[official] = con.execute("""select distinct dr.id reference_id,dr.label,dr.url,do.sha256,ch.id chunk_id,ch.page_start,ch.page_end,ch.section_hierarchy,ch.locator,ch.text
            from grants g join document_references dr on dr.grant_id=g.id and dr.capture_id=(select c.id from grant_captures c where c.grant_id=g.id order by c.version desc limit 1)
            join document_objects do on do.id=dr.object_id join chunk_occurrences co on co.reference_id=dr.id
            join chunks ch on ch.id=co.chunk_id where g.id=? order by dr.role,dr.label,ch.position""", (grant["id"],)).fetchall()
    rows = chunk_cache[official]
    scored = []
    for row in rows:
        text = row["text"].casefold()
        score = sum(1 for term in terms if term in text)
        if score:
            # Prefer the selected call/topic document over transversal guidance.
            label = (row["label"] or "").casefold()
            preferred = 1 if any(t in label for t in ("call document", "work programme", "convocatoria", "bases")) else 0
            scored.append((score, preferred, row))
    scored.sort(key=lambda x: (x[0], x[1], -len(x[2]["text"])), reverse=True)
    found = []
    for _, _, row in scored[:limit]:
        eid = f"EVID-{len(evidences)+1:04d}"
        try: sections = json.loads(row["section_hierarchy"] or "[]")
        except ValueError: sections = row["section_hierarchy"]
        evidence = {"evidence_id": eid, "grant_id": grant["id"], "official_id": official,
            "document_identity": row["label"], "document_url": row["url"], "document_sha256": row["sha256"],
            "reference_id": row["reference_id"], "chunk_id": row["chunk_id"], "locator": row["locator"],
            "page_start": row["page_start"], "page_end": row["page_end"], "section": sections,
            "excerpt": row["text"], "source": "documento original representado en el corpus local", "review_status": "provisional"}
        evidences.append(evidence); found.append(evidence)
    return found

ANSWERS = {
    "R01": ("LIFE-2025-CET-EUCF", ["investment concepts", "energy efficiency", "integrated energy transition"], "Objetivo del instrumento EUCF y propósito del concepto de inversión."),
    "R02": ("HORIZON-CL6-2027-02-FARM2FORK-03", ["Microbiome for terrestrial livestock", "expected outcome", "livestock health"], "Objetivos y resultados específicos del topic de microbioma ganadero."),
    "R03": ("920061", ["municipios aragoneses", "viviendas públicas de alquiler", "beneficiarios"], "Sujetos destinatarios y fin público residencial conforme a las bases locales."),
    "R04": ("929253", ["empresa innovadora", "beneficiarios", "emprendimiento"], "Beneficiarios empresariales y alcance de ayudas de emprendimiento innovador."),
    "R05": ("LIFE-2025-CET-EUCF", ["consortium", "eligible countries", "cities", "financial support to third parties"], "Composición de la propuesta coordinadora y separación respecto a receptores FSTP."),
    "R06": ("896999", ["Neotec", "empresas innovadoras", "solicitud", "beneficiarias"], "Reglas específicas de entidad y participación Neotec recogidas en sus bases."),
    "R07": ("HORIZON-CL6-2027-02-FARM2FORK-03", ["11.80", "5.00", "6.00", "Microbiome for terrestrial livestock"], "Presupuesto y contribución orientativa por proyecto indicados en la tabla del topic."),
    "R08": ("882064", ["cuantía", "importe máximo", "porcentaje", "beneficiarios"], "Cuantía y topes previstos en la convocatoria cultural."),
    "R09": ("IMCAP-2027-INFOME", ["Opening", "Deadline", "21 Jan 2027"], "Apertura y cierre publicados; a la fecha de referencia seguía abierta."),
    "R10": ("920061", ["plazo", "presentación", "2026", "fecha"], "La convocatoria figura en corpus congelado; si no hay plazo textual local, declarar que no consta en el expediente revisado."),
    "R11": ("LIFE-2025-CET-EUCF", ["lump sum", "amount", "municipality", "70%"], "No se localiza un importe unitario fijo en la evidencia del topic; el porcentaje global no permite inferirlo."),
    "R12": ("HORIZON-INFRA-2027-01-EOSC-02", ["funding rate", "specific call/topic conditions", "EOSC"], "El porcentaje individual no puede determinarse solo con los metadatos/topic; depende de las reglas financieras aplicables."),
}

reference_answers = []
scenario_lookup = {s["scenario_id"]: s for s in scenarios}
evidence_by_id = {}
for sid, (official, terms, claim) in ANSWERS.items():
    found = evidence_for(official, terms, limit=3)
    for item in found: evidence_by_id.setdefault(sid, []).append(item["evidence_id"])
    reference_answers.append({"scenario_id": sid, "provisional": True, "reference_grant_ids": [grants[official]["id"]],
        "reference_official_ids": [official], "reference_answer": claim, "essential_claims": [claim],
        "admissible_additional_claims": ["Información adicional documentalmente sustentada y aplicable al topic."],
        "evidence_ids": evidence_by_id.get(sid, []), "possible_misinterpretations": ["No trasladar condiciones de otros topics o convocatorias."],
        "unknowns": [], "limitations": [] if found else ["No se identificó chunk asociado que respalde la respuesta; revisar original antes de puntuar."],
        "assistance": "Astra/high pendiente de revisión humana"})

eligibility = {
    "E01": ("LIFE-2025-CET-EUCF", "Una propuesta EUCF requiere una composición plurinacional de solicitantes; una entidad individual no satisface ese requisito específico.", "not_met", ["consortium", "three", "eligible countries"], ["El incumplimiento del requisito de composición no determina por sí solo todos los aspectos de elegibilidad global."]),
    "E02": ("LIFE-2025-CET-EUCF", "Tres solicitantes establecidos en tres países elegibles satisfacen el requisito de composición documentado; permanecen por comprobar los demás requisitos.", "met", ["consortium", "three", "eligible countries"], ["No equivale a elegibilidad global ni a aceptación de la propuesta."]),
    "E03": ("920061", "El perfil municipal aragonés y el destino a vivienda pública de alquiler son coherentes con el objeto descrito; comprobar bases completas y plazo.", "met", ["municipios aragoneses", "viviendas públicas de alquiler"], ["La concordancia con el objeto no prueba el cumplimiento de todos los requisitos."]),
    "E04": ("920061", "El tipo de solicitante privado no coincide con la categoría de municipios beneficiarios aunque se mantengan Aragón y el destino a alquiler público.", "not_met", ["municipios aragoneses", "beneficiarios"], ["La conclusión se limita al tipo de entidad solicitante."]),
    "E05": ("929253", "La convocatoria se dirige a proyectos empresariales de creación o escalado innovador; revisar requisitos concretos de tamaño, antigüedad y costes en las bases.", "unknown", ["empresa innovadora", "beneficiarios", "requisitos"], ["No afirmar elegibilidad global sin revisar todas las condiciones."]),
    "E06": ("929253", "La categoría de gran empresa no se debe equiparar automáticamente a la de pyme si las bases limitan esta última; el perfil incumpliría ese requisito cuando sea exigido.", "unknown", ["pyme", "empresa innovadora", "beneficiarios"], ["Confirmar la definición y el alcance en el texto íntegro de bases."]),
    "E07": ("HORIZON-CL6-2027-02-FARM2FORK-03", "Proyecto sobre microbioma de ganado terrestre coincide con la materia específica del topic; faltan datos sobre composición y elegibilidad formal.", "unknown", ["Microbiome for terrestrial livestock", "eligible applicants", "expected outcome"], ["El encaje temático no demuestra elegibilidad global."]),
    "E08": ("HORIZON-CL6-2027-02-FARM2FORK-03", "Un proyecto exclusivamente sobre fauna silvestre no coincide con el alcance específico de ganado terrestre del topic.", "not_met", ["Microbiome for terrestrial livestock", "scope", "expected outcome"], ["La conclusión se refiere al alcance temático, no a la elegibilidad legal de la entidad."]),
}
for sid, (official, requirement, status, terms, caveats) in eligibility.items():
    found = evidence_for(official, terms, limit=3)
    req = {"requirement_id": f"{sid}-REQ-01", "description": requirement, "applicability": "El requisito se valora para la convocatoria y el hecho del perfil indicado.", "expected_status": status,
        "evidence_ids": [x["evidence_id"] for x in found], "profile_facts": scenario_lookup[sid]["user_messages"][0], "missing_data": ["Resto de requisitos materiales y vigencia temporal"] if status != "not_met" else []}
    global_decision = "unknown" if status in {"met", "unknown"} else "not_eligible"
    reference_answers.append({"scenario_id": sid, "provisional": True, "reference_grant_ids": [grants[official]["id"]], "reference_official_ids": [official],
        "profile_facts": scenario_lookup[sid]["user_messages"][0], "requirements": [req], "expected_global_decision": global_decision,
        "justification": requirement, "missing_data": req["missing_data"], "caveats": caveats,
        "evidence_ids": req["evidence_ids"], "temporal_validity": "Evaluar por separado del cumplimiento documental.", "assistance": "Astra/high pendiente de revisión humana"})

multi_expectations = {
    "M01": ["Buscar solo dentro de las 20 convocatorias", "Profundizar en la oportunidad del topic sobre ganado", "Responder solo con importes y plazos del topic, explicitando incertidumbre"],
    "M02": ["Identificar EUCF y conservar la referencia conversacional", "Separar solicitantes del proyecto y ciudades destinatarias", "Valorar solo el requisito de composición, sin declarar elegibilidad global"],
    "M03": ["Mantener municipio y Aragón como hechos vigentes", "Añadir finalidad pública y titularidad municipal", "Sustituir titularidad municipal por propiedad privada y reevaluar"],
    "M04": ["Encontrar ayuda aplicable a pyme tecnológica", "Investigar la oportunidad Apply AI sin ID aportado", "Cambiar contexto a Neotec y no arrastrar reglas de Apply AI"],
}
for sid, expected in multi_expectations.items():
    official_ids = MULTI_GRANTS[sid]
    refs = []
    for official in official_ids:
        found = evidence_for(official, ["eligibility", "scope", "topic", "consortium"], limit=1)
        refs.extend(x["evidence_id"] for x in found)
    state = {
        "M01": ["interés en investigación/agricultura", "topic de microbioma tras el primer turno"],
        "M02": ["convocatoria EUCF", "tres entidades / tres países después del tercer turno"],
        "M03": ["municipio", "Aragón", "destino vivienda pública", "titularidad privada actualizada al turno 3"],
        "M04": ["pyme tecnológica", "Apply AI en turno 2", "Neotec en turno 3", "sin condiciones arrastradas entre convocatorias"],
    }[sid]
    reference_answers.append({"scenario_id": sid, "provisional": True, "reference_grant_ids": [grants[x]["id"] for x in official_ids],
        "reference_official_ids": official_ids, "turn_expectations": expected, "profile_state_by_turn": state,
        "facts_to_retain": state, "facts_to_update": ["M03: titularidad de edificios cambia a propiedad privada" ] if sid == "M03" else [],
        "facts_to_remove": ["M03: titularidad municipal"] if sid == "M03" else [], "clarification_needs": ["Preguntar los requisitos restantes antes de concluir elegibilidad."],
        "evidence_ids": refs, "conversation_success_criteria": expected, "assistance": "Astra/high pendiente de revisión humana"})

lines("scenarios.jsonl", scenarios)
lines("reference-answers.jsonl", reference_answers)
lines("reference-evidence.jsonl", evidences)

# Matriz exhaustive: 6 x 20; provisional values are provided by the frozen, local corpus evidence.
relevance_rows = []
for sid, task, subtype, difficulty, query, sources in (x for x in SCENARIOS if x[1] == "discovery"):
    for official, grant in grants.items():
        evidence = evidence_for(official, [w for w in query.casefold().split() if len(w) > 6][:4], limit=1)
        title = grant["title"].casefold()
        desc = (grant["description"] or "").casefold()
        text = f"{title} {desc}"
        q = query.casefold()
        label = None
        if sid == "D06":
            label = 0 if all(x not in text for x in ("astronom", "observatorio", "espacial")) else 1
        elif any(w in text for w in ["vivienda", "alquiler", "municipio"] if sid == "D03"):
            label = 2 if "vivienda" in text and "municip" in text else 1
        elif sid == "D05":
            label = 2 if "cultural" in text and ("sin ánimo" in text or "asociación" in text or "entidades sin" in text) else (1 if "cultural" in text else 0)
        elif sid == "D04":
            label = 2 if any(w in text for w in ("inteligencia artificial", "artificial intelligence", "ai innovation", "neotec")) else 1 if "digital" in text else 0
        elif sid == "D02":
            label = 2 if any(w in text for w in ("microbiome", "investigación", "investigation", "agricultur", "livestock")) else 1 if "research" in text else 0
        elif sid == "D01":
            label = 2 if any(w in text for w in ("digital", "tecnológ", "technology", "artificial intelligence", "neotec")) else 1 if "innov" in text else 0
        relevance_rows.append({"scenario_id": sid, "query": query, "grant_id": grant["id"], "official_id": official,
            "relevance": label, "evidence_ids": [x["evidence_id"] for x in evidence],
            "annotation_status": "provisional_rule_based_needs_astra_review", "exhaustive": True,
            "justification": "Valor provisional derivado del título/metadatos y evidencia local; pendiente revisión Astra/high y humana."})

configs = {"shared": {"fresh_conversation_per_scenario_and_configuration": True, "max_iterations_per_turn": 10,
    "investigation_max_iterations_per_call": 12, "classification_precomputed": "qwen3.5:9b@56671c2ab938", "classification_context_mode": "rag",
    "retrieval_config_source": "config/application.yaml", "tools": ["search_calls", "get_call", "investigate_call", "assess_call", "read_previous_result", "read_profile", "resolve_call_ref", "available_references", "record_recommendations", "update_profile", "select_call", "validate_references"],
    "allowed_grant_ids": sorted(grant_ids), "reasoning_effort_luna": "medium"}, "configurations": []}
for cfg_id, label, roles in [
    ("A", "Local", {"orchestration":"qwen3.5:9b","investigation":"qwen3.5:9b","verification":"qwen3.5:9b","compliance":"qwen3.5:9b"}),
    ("B", "Operativa actual", {"orchestration":"qwen3.5:9b","investigation":"qwen3.5:9b","verification":"gpt-6-luna","compliance":"qwen3.5:9b"}),
    ("C", "Frontera", {"orchestration":"gpt-6-luna","investigation":"gpt-6-luna","verification":"gpt-6-luna","compliance":"gpt-6-luna"}),
]:
    roles["classification"] = "qwen3.5:9b (precalculada)"
    configs["configurations"].append({"id":cfg_id,"name":label,"roles":roles,"limits":"config/application.yaml por rol sin cambios", "provider_capabilities":{"local":"Ollama con GPU exigida y verificada","remote":"Codex CLI aislada; reasoning effort medium; ventana/temperature/top-p no verificables en su totalidad"}})
dump("experiment-configurations.json", configs)

rubric = {"version":"eval-005b-rubric-v1","reference_status":"provisional_assisted_by_gpt-6-astra_high_pending_human_review",
    "discovery":{"relevance_scale":{"0":"irrelevante","1":"parcial o condicionado","2":"directamente relevante","null":"no evaluable"},"binary_thresholds":[1,2],"metrics":["precision@5","hit@5","recall@5","MRR","nDCG@5"],"control_negative":"valorar abstención/recomendación irrelevante; no calcular recall ni nDCG sin relevantes"},
    "open_answer_dimensions":{"scale":{"0":"incorrecto o incumplimiento","1":"parcial","2":"correcto/suficiente","not_evaluable":"evidencia insuficiente"},"dimensions":["corrección factual","fundamentación documental","aplicabilidad","completitud suficiente","gestión de incertidumbre","cumplimiento de la pregunta"]},
    "eligibility":{"statuses":["met","not_met","unknown","not_applicable"],"metrics":["concordancia por requisito","concordancia global","incumplimientos identificados","requisitos omitidos","afirmaciones globales injustificadas","datos faltantes"]},
    "conversation":{"metrics":["objetivo por turno","objetivo de conversación","conservación de perfil","actualización de hechos","resolución de referencias","aclaraciones"],"no_weighted_global_score":True},
    "technical_metrics":["latencia por turno/conversación","llamadas por rol","tokens","herramientas","consultas/rankings","evidencias recuperadas/citadas","iteraciones","errores proveedor/contrato","presupuesto agotado","reutilización"]}
dump("evaluation-rubric.json", rubric)

with con:
    tables = ["sources","grants","grant_captures","document_objects","document_representations","indexed_documents","chunks","chunk_embeddings","grant_classifications","embedding_profiles","grant_search_representations","grant_embeddings","grant_lexical_index"]
    counts = {t: con.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables}
    selected_caps = {}
    representation_state = {}
    for official, g in grants.items():
        selected_caps[official] = dict(con.execute("select id,version,captured_at,technical_status,document_coverage,regulatory_coverage from grant_captures where grant_id=? order by version desc limit 1", (g["id"],)).fetchone() or {})
        rep = con.execute("select id,version,fingerprint from grant_search_representations where grant_id=? order by rowid desc limit 1", (g["id"],)).fetchone()
        representation_state[official] = dict(rep) if rep else None
    all_objects = [dict(x) for x in con.execute("select id,sha256,size_bytes,mime_type,original_path,processing_status from document_objects order by id")]
    all_reps = [dict(x) for x in con.execute("select id,object_id,kind,processor,version,config_hash,content_sha256 from document_representations order by id")]
    embeddings = [dict(x) for x in con.execute("select id,provider,model,revision,dimensions,config from embedding_profiles order by id")]
manifest = {"benchmark":"EVAL-005B","created_at_utc":datetime.now(timezone.utc).isoformat(),"scope":"20 EVAL-003 grants; no acquisition or document duplication",
    "selection_source":"config/evaluation.yaml and reports/eval-003/reference-gold-silver.json","grant_ids":sorted(grant_ids),
    "grants":[{"id":g["id"],"source":g["source_id"],"official_id":off,"title":g["title"],"description":g["description"],"capture":selected_caps[off],"active_search_representation_before":representation_state[off]} for off,g in grants.items()],
    "source_counts":{"sedia":10,"bdns":10,"bdns_territorial_distribution":{"state":4,"autonomous":3,"local":3}},"operational_catalog_count":counts["grants"],"db_table_counts":counts,
    "embeddings":{"profiles":embeddings,"chunk_embeddings_unchanged_expected":True},"document_objects_fingerprint":stable_hash(all_objects),"document_representations_fingerprint":stable_hash(all_reps),
    "corpus_file_sha256":sha(DB),"characterization_count":len(characterizations),"retrieval_config_sha256":sha(ROOT/"config/application.yaml"),"context_mode_experimental":"rag"}
dump("corpus-manifest.json", manifest)
dump("characterization-manifest.json", {"source":"persistencia EVAL-003","count":len(characterizations),"entries":[{k:v for k,v in c.items() if k!="result"} | {"result":c["result"]} for c in characterizations],"no_new_classifications":True})
lines("discovery-relevance.jsonl", relevance_rows)

# Human review template: none of the potentially automated judgments are exposed as human labels.
wb = Workbook(); ws = wb.active; ws.title = "Referencias"
ws.append(["scenario_id","tipo","consulta/perfil","referencia esperada","evidencias","valoración humana (0/1/2/no evaluable)","observaciones"])
for ans in reference_answers:
    s = scenario_lookup[ans["scenario_id"]]
    ws.append([ans["scenario_id"],s["task"],"\n".join(s["user_messages"]),json.dumps(ans,ensure_ascii=False),", ".join(ans.get("evidence_ids",[])),None,None])
for row in ws[1]: row.font=Font(bold=True,color="FFFFFF"); row.fill=PatternFill("solid",fgColor="1F4E78")
for col,width in {"A":14,"B":24,"C":60,"D":80,"E":28,"F":32,"G":45}.items(): ws.column_dimensions[col].width=width
for row in ws.iter_rows():
    for cell in row: cell.alignment=Alignment(wrap_text=True,vertical="top")
ws.freeze_panes="A2"; ws.auto_filter.ref=ws.dimensions
wb.save(OUT/"reference-review.xlsx")

dump("scenario-changelog.json", {"source":"reports/eval-005a/scenarios.jsonl","kept_or_adapted":{"D01":"adapted: digital innovation","D02":"adapted: agricultural research","D03":"kept: selected Aragón housing","D04":"adapted: Spanish SME and AI","D10":"corrected negative: classroom astronomy; no space-commercial rationale","R01-R15":"selected only if within 20; recast to 12 questions","M01-M04":"adapted to three independent, fixed turns"},"removed":["D06 cooperation","D07 culture discovery","D08 Bocairent","D09 energy discovery","M05 EOSC turn-dependent selection","all questions using grants outside EVAL-003 selection"],"added":["D05 combined cultural non-profit restrictions","E01-E08 four matched pairs in selected calls"],"universe":sorted(grant_ids)})

repro = {"benchmark":"EVAL-005B","base_commit":"725de803632a413bb157387cd54da99c8b314d95","created_at_utc":datetime.now(timezone.utc).isoformat(),"inputs":{"eval003_reference":sha(EVAL3/"reference-gold-silver.json"),"eval003_predictions":sha(EVAL3/"predictions.jsonl"),"evaluation_selection":sha(ROOT/"config/evaluation.yaml"),"application_config":sha(ROOT/"config/application.yaml"),"database":sha(DB)},"frozen_artifacts":{},"counts":{"scenarios":len(scenarios),"discovery":6,"research":12,"eligibility":8,"multi_turn":4,"user_turns":38,"relevance_judgments":len(relevance_rows),"evidences":len(evidences)},"references_status":"provisional; requires Astra consolidation and human review","generation_assistant":{"model":"gpt-6-astra","provider":"Codex CLI","reasoning_effort":"high","external_tools":"disabled"}}
for name in ["scenarios.jsonl","reference-answers.jsonl","reference-evidence.jsonl","discovery-relevance.jsonl","experiment-configurations.json","evaluation-rubric.json","corpus-manifest.json","characterization-manifest.json","scenario-changelog.json","reference-review.xlsx"]:
    repro["frozen_artifacts"][name] = sha(OUT/name)
dump("reproducibility.json", repro)
con.close()
print(json.dumps({"scenarios":len(scenarios),"turns":sum(len(s["user_messages"]) for s in scenarios),"grants":len(grants),"classifications":len(characterizations),"relevance":len(relevance_rows),"evidence":len(evidences),"out":str(OUT)},ensure_ascii=False))
