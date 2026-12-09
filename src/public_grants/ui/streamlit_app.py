"""Interfaz operativa única de Public Grants."""

from __future__ import annotations

from pathlib import Path
from datetime import date
import json, os

import streamlit as st

from public_grants.application import ApplicationService
from public_grants.llm.runtime import ModelRuntime
from public_grants.assistant.service import ConversationStore, run_turn
from public_grants.observability import log_rss


@st.cache_resource(show_spinner=False)
def _service(config_path=None, manifest_path=None):
    # La inicialización crea únicamente el esquema y los directorios vacíos.
    return ApplicationService.open(
        config_path or os.environ.get("PUBLIC_GRANTS_CONFIG_PATH", "config/application.yaml"),
        manifest_path or os.environ.get("PUBLIC_GRANTS_MANIFEST_PATH", "config/corpus.yaml"),
        initialize=True,
    )


def _money(value, currency):
    if value is None:
        return "No informado"
    return f"{value:,.2f} {currency or ''}".strip()


def _preparation_text(status):
    prep = status.get("preparation") or {}
    return (
        f"Adquisición: {prep.get('acquisition', '?')} · Documentación: {prep.get('document_coverage', '?')} · "
        f"Procesamiento: {prep.get('processing', '?')} · Fragmentos: {prep.get('chunks', 0)} "
        f"(léxicos {prep.get('lexical_chunks', 0)}, vectoriales {prep.get('vector_chunks', 0)}) · "
        f"Descubrimiento: {prep.get('discovery', '?')} · Investigación: {prep.get('documentary_investigation', '?')}"
    )


def _contextual_action(app, source, call_id, action, *, conversation_id=None):
    """Continúa una acción contextual como un turno normal del orquestador."""
    from public_grants.assistant.service import ConversationStore
    cid = conversation_id or st.session_state.get("conversation_id")
    store = ConversationStore(app.sessions)
    if not cid:
        cid = store.create()["conversation_id"]
    _select_call_context(store, cid, source, call_id)
    st.session_state["conversation_id"] = cid
    st.session_state["section"] = "Asistente"
    label = "Investiga documentalmente" if action == "investigate" else "Evalúa elegibilidad"
    _run_assistant_turn(app, cid, _contextual_prompt(source, call_id, label))


def _select_call_context(store, conversation_id, source, call_id, title=None):
    state = store.load(conversation_id)
    selected = {"source": source, "call_id": str(call_id)}
    if title:
        selected["title"] = title
    if not any(x.get("source") == source and str(x.get("call_id")) == str(call_id)
               for x in state.setdefault("selected_calls", [])):
        state["selected_calls"].append(selected)
        store.save(conversation_id, state)


def _contextual_prompt(source, call_id, action):
    return f"{action} la convocatoria {source}/{call_id}. Usa esa convocatoria como contexto y responde en esta conversación."


def _catalog_page(app):
    st.header("Convocatorias")
    filters = app.catalog_filters()
    sources = ["Todas", *filters["sources"]]
    programs = ["Todos", *filters["programs"]]
    with st.form("grant-search"):
        text = st.text_input("Búsqueda textual o híbrida")
        a, b, c = st.columns(3)
        source = a.selectbox("Fuente", sources)
        program = b.selectbox("Programa", programs)
        temporal = c.selectbox(
            "Vigencia",
            [
                "open, upcoming y unknown",
                "Cualquier estado",
                "open",
                "upcoming",
                "closed",
                "unknown",
            ],
        )
        identifier = st.text_input(
            "Identificador oficial (acceso directo, también histórico)"
        )
        d, e, f = st.columns(3)
        opening_from = d.date_input("Apertura desde", value=None)
        opening_to = e.date_input("Apertura hasta", value=None)
        closing_from = d.date_input("Cierre desde", value=None)
        closing_to = e.date_input("Cierre hasta", value=None)
        include_history = st.checkbox("Incluir convocatorias históricas")
        page_size = f.selectbox("Resultados por página", [20, 50, 100], index=1)
        page = st.number_input("Página", min_value=1, value=1, step=1)
        query = st.form_submit_button("Buscar / listar")
    grants = []
    if query:
        mapped = {}
        states = {
            "open, upcoming y unknown": {"open", "upcoming", "unknown"},
            "Cualquier estado": None,
            "open": {"open"},
            "upcoming": {"upcoming"},
            "closed": {"closed"},
            "unknown": {"unknown"},
        }[temporal]
        if states and not (
            temporal == "open, upcoming y unknown"
            and (identifier.strip() or include_history)
        ):
            mapped["temporal_states"] = states
        if include_history or temporal == "Cualquier estado":
            mapped["include_historical"] = True
        for key, value in (
            ("opening_from", opening_from),
            ("opening_to", opening_to),
            ("closing_from", closing_from),
            ("closing_to", closing_to),
        ):
            if value:
                mapped[key] = value.isoformat()
        try:
            if text.strip():
                grants = app.catalog(
                    source=None if source == "Todas" else source,
                    identifier=identifier or None,
                    program=None if program == "Todos" else program,
                    query=text,
                    filters=mapped,
                    limit=page_size,
                    offset=(page - 1) * page_size,
                )
            else:
                grants = app.catalog(
                    source=None if source == "Todas" else source,
                    identifier=identifier or None,
                    program=None if program == "Todos" else program,
                    filters={
                        **mapped,
                        "include_historical": include_history
                        or temporal == "Cualquier estado"
                        or bool(identifier.strip()),
                    },
                    limit=page_size,
                    offset=(page - 1) * page_size,
                )
        except Exception as exc:
            st.error(f"No se pudo consultar el catálogo: {exc}")
    st.caption(
        "El catálogo enumera todas las convocatorias operativas. La búsqueda utiliza el recuperador híbrido común."
    )
    for grant in grants:
        with st.expander(
            f"{grant.get('title') or 'Sin título'} · {grant['source_id']}/{grant['official_id']}"
        ):
            st.write(
                f"Programa: {grant.get('program') or '—'} · Organismo: {grant.get('awarding_body') or '—'}"
            )
            st.write(
                f"Apertura: {grant.get('opening_at') or '—'} · Cierre: {grant.get('closing_at') or '—'} · Presupuesto: {_money(grant.get('budget_amount'), grant.get('currency'))}"
            )
            characterization = grant.get("characterization")
            st.write(
                f"Vigencia: {grant.get('preparation', {}).get('temporal_state', 'unknown')} · Preparación: {_preparation_text(grant)}"
            )
            if characterization:
                st.caption(
                    characterization["result"].get("summary")
                    or "Caracterizada, sin resumen."
                )
            else:
                st.caption(
                    "Sin caracterización LLM compatible; disponible por metadatos oficiales."
                )
            if grant.get("description"):
                st.write(grant["description"])
            if grant.get("official_url"):
                st.link_button("Fuente oficial", grant["official_url"], key=f"catalog-source:{grant['id']}")
            x, y, z, w = st.columns(4)
            if x.button(
                "Abrir ficha", key=f"grant:{grant['source_id']}:{grant['official_id']}"
            ):
                st.session_state["grant_open"] = (
                    grant["source_id"],
                    grant["official_id"],
                )
            if y.button("Usar en el asistente", key=f"select-grant:{grant['id']}"):
                cid = st.session_state.get("conversation_id")
                if not cid:
                    cid = ConversationStore(app.sessions).create()["conversation_id"]
                store = ConversationStore(app.sessions)
                _select_call_context(store, cid, grant["source_id"], grant["official_id"], grant.get("title"))
                st.session_state["conversation_id"] = cid
                st.session_state["section"] = "Asistente"
                st.success("Convocatoria seleccionada para la conversación.")
            if z.button("Investigar", key=f"investigate-grant:{grant['id']}"):
                _contextual_action(app, grant["source_id"], grant["official_id"], "investigate")
            if w.button("Evaluar", key=f"assess-grant:{grant['id']}"):
                _contextual_action(app, grant["source_id"], grant["official_id"], "assess")
    opened = st.session_state.get("grant_open")
    if opened:
        st.divider()
        _grant_detail(app, *opened)


def _grant_detail(app, source, identifier):
    try:
        detail = app.grant_detail(source, identifier)
    except Exception as exc:
        st.error(str(exc))
        return
    st.subheader(f"Ficha: {detail.get('title') or identifier}")
    st.json(
        {
            k: detail.get(k)
            for k in (
                "source_id",
                "official_id",
                "program",
                "awarding_body",
                "opening_at",
                "closing_at",
                "indefinite_deadline",
                "deadline_original",
                "official_status",
                "budget_amount",
                "currency",
                "official_url",
                "source_metadata",
            )
        }
    )
    characterization = detail.get("characterization")
    if characterization:
        st.markdown("**Caracterización vigente**")
        st.json(characterization["result"])
    else:
        st.info(
            "Sin caracterización compatible; la convocatoria permanece disponible por sus metadatos oficiales."
        )
    st.markdown("**Preparación**")
    st.write(_preparation_text(detail))
    if detail.get("preparation", {}).get("limitations"):
        st.warning("Limitaciones: " + "; ".join(detail["preparation"]["limitations"]))
    st.markdown("**Capturas y documentos**")
    for capture in detail["captures"]:
        st.markdown(
            f"Captura v{capture['version']} · {capture['captured_at']} · {capture['technical_status']} · cobertura documental {capture['document_coverage']} / normativa {capture['regulatory_coverage']}"
        )
        for doc in capture["documents"]:
            with st.expander(
                f"{doc.get('label') or doc.get('role') or 'Documento'} · {doc.get('sha256') or 'pendiente'}"
            ):
                st.write(
                    {
                        "referencia": doc["reference_id"],
                        "url": doc["url"],
                        "metadata": doc["metadata"],
                        "representations": [
                            {
                                k: r.get(k)
                                for k in (
                                    "id",
                                    "kind",
                                    "processor",
                                    "version",
                                    "sha256",
                                    "chunks",
                                )
                            }
                            for r in doc["representations"]
                        ],
                    }
                )
                if doc.get("original_path"):
                    try:
                        payload = app.open_original(doc["original_path"])
                        st.download_button(
                            "Descargar original local",
                            payload,
                            file_name=Path(doc["original_path"]).name,
                            key=f"original:{doc['reference_id']}",
                        )
                    except (OSError, ValueError) as exc:
                        st.error(f"Original no disponible: {exc}")
                for rep in doc["representations"]:
                    if rep["kind"] in {"markdown", "normalized_json"}:
                        with st.expander(f"Ver representación {rep['kind']}"):
                            try:
                                st.code(
                                    (app.storage.root / rep["path"]).read_text(
                                        encoding="utf-8"
                                    ),
                                    language="markdown",
                                )
                            except OSError:
                                st.error(
                                    "Representación derivada no disponible en disco."
                                )
                    for chunk in rep["chunks"]:
                        st.caption(
                            f"Chunk {chunk['position']} · páginas {chunk['page_start']}–{chunk['page_end']} · {chunk['section_hierarchy']}"
                        )
                        st.text(chunk["text"])
    with st.form(f"docsearch:{detail['id']}"):
        query = st.text_input("Buscar en los documentos de esta convocatoria")
        limit = st.slider("Fragmentos", 1, 20, 5)
        submitted = st.form_submit_button("Buscar fragmentos")
    if submitted and query.strip():
        try:
            rows = app.search_chunks(query, grant_id=detail["id"], limit=limit)
            if not rows:
                st.info(
                    "No se recuperaron fragmentos; consulta arriba la cobertura documental e indexación."
                )
            for row in rows:
                chunk = app.knowledge.get_chunk(row["chunk_id"], grant_id=detail["id"])
                st.markdown(
                    f"**Posición {row.get('position')} · score {row.get('score')}**"
                )
                st.write(chunk["text"])
                st.caption(
                    f"{chunk['provenance']} · {chunk['locator']} · páginas {chunk['page_start']}–{chunk['page_end']}"
                )
        except Exception as exc:
            st.error(f"Error en recuperación documental: {exc}")
    if detail["investigations"]:
        st.markdown("**Investigaciones existentes**")
        for item in detail["investigations"]:
            st.write(
                {
                    "id": item["id"],
                    "status": item["status"],
                    "objective": item["objective"],
                    "scope": item["scope"],
                    "fingerprint": item["document_fingerprint"],
                }
            )


def _assistant_page(app):
    st.header("Asistente")
    conversations = app.list_conversations()
    current = st.session_state.get("conversation_id")
    ids = [x["id"] for x in conversations]
    if current not in ids:
        current = ids[0] if ids else None
    st.session_state["conversation_id"] = current
    if not ids:
        st.caption("Escribe para iniciar una conversación.")
    else:
        data = app.conversation_data(current)
        state = data["state"]
        results_by_turn = {}
        for result in data["results"]:
            results_by_turn.setdefault(result.turn_id, []).append(result)
        actions_by_turn = {}
        for action in data["actions"]:
            actions_by_turn.setdefault(action.turn_id, []).append(action)
        for msg in state.get("messages", []):
            with st.chat_message("assistant" if msg["role"] == "assistant" else "user"):
                st.markdown(msg.get("content", ""))
                turn_id = msg.get("turn_id")
                if msg["role"] == "assistant" and turn_id:
                    _render_turn_results(app, current, msg, results_by_turn.get(turn_id, []),
                        actions_by_turn.get(turn_id, []))
                    turn = next((x for x in state.get("turns", []) if x.get("turn_id") == turn_id), None)
                    if turn:
                        status = turn.get("status", "unknown")
                        with st.status(f"Turno {status}", state="error" if status in {"failed", "partial", "interrupted"} else "complete", expanded=False):
                            st.caption(f"Intento {turn.get('attempt', 1)}")
                            if st.session_state.get("debug_mode", False):
                                debug_key=f"debug_details:{current}:{turn_id}"
                                if st.button("Cargar detalles de depuración",key=debug_key):
                                    st.session_state[debug_key+":open"]=True
                                if st.session_state.get(debug_key+":open"):
                                    _render_turn_debug(app.conversation_data(current,debug_turn_id=turn_id,
                                        include_artifacts=True), turn_id)
                        if status in {"failed", "partial", "interrupted", "running"} and st.button(
                            "Reintentar este turno", key=f"retry:{turn_id}"):
                            _run_assistant_turn(app, current, None, retry_turn_id=turn_id)
        profile = state.get("profile") or {"version": 0, "facts": {}}
        with st.popover(f"Perfil · v{profile.get('version', 0)}"):
            st.caption("Hechos y certeza usados al evaluar elegibilidad.")
            if state.get("selected_calls"):
                st.caption("Contexto seleccionado: " + ", ".join(
                    f"{item.get('source')}/{item.get('call_id')}" for item in state["selected_calls"]))
            for name, fact in profile.get("facts", {}).items():
                st.write(f"**{name}** · {fact.get('value')} · {fact.get('certainty', 'unknown')}")
            with st.expander("Versiones anteriores", expanded=False):
                for version in reversed(state.get("profile_history", [])):
                    st.caption(f"Versión {version.get('version', 0)}")
                    st.json(version.get("facts", {}))
            with st.form(f"profile-edit:{current}"):
                field = st.text_input("Hecho")
                value = st.text_input("Valor")
                operation = st.selectbox("Operación", ["Guardar", "Eliminar"])
                certainty = st.selectbox("Certeza", ["explicit", "inferred", "unknown", "hypothetical"])
                save = st.form_submit_button("Guardar nueva versión")
            if save and field.strip():
                store = ConversationStore(app.sessions)
                fresh = store.load(current)
                old = fresh.get("profile", {"version": 0, "facts": {}})
                fresh.setdefault("profile_history", []).append({"version": old.get("version", 0), "facts": old.get("facts", {})})
                facts = dict(old.get("facts", {}))
                if operation == "Eliminar":
                    facts.pop(field, None)
                else:
                    facts[field] = {"value": value, "certainty": certainty}
                fresh["profile"] = {"version": old.get("version", 0) + 1, "facts": facts}
                store.save(current, fresh)
                st.rerun()

    prompt = st.chat_input("Pregunta sobre convocatorias, requisitos o elegibilidad")
    if prompt:
        _run_assistant_turn(app, current, prompt)


def _render_call_card(app, cid, source, call_id, *, recommended=False, key_suffix=""):
    try:
        grant = app.grant_detail(source, call_id)
    except Exception as exc:
        st.error(f"No se pudo cargar {source}/{call_id}: {exc}")
        return
    title = grant.get("title") or f"{source}/{call_id}"
    st.markdown(f"**{title}**" + (" · Recomendada" if recommended else ""))
    st.caption(f"{source}/{call_id} · {grant.get('program') or 'Programa no indicado'} · Cierre: {grant.get('closing_at') or 'sin fecha'}")
    if recommended and grant.get("characterization"):
        st.write(grant["characterization"]["result"].get("summary", ""))
    elif grant.get("description"):
        st.write(grant["description"][:420] + ("…" if len(grant["description"]) > 420 else ""))
    if grant.get("official_url"):
        st.link_button("Fuente oficial", grant["official_url"])
    a, b, c = st.columns(3)
    if a.button("Ficha", key=f"card-detail:{source}:{call_id}:{key_suffix}"):
        st.session_state["grant_open"] = (source, str(call_id))
        st.session_state["section"] = "Convocatorias"
        st.rerun()
    if b.button("Usar como contexto", key=f"card-select:{source}:{call_id}:{key_suffix}"):
        store = ConversationStore(app.sessions)
        _select_call_context(store, cid, source, call_id, title)
        st.success("Convocatoria añadida al contexto de esta conversación.")
    if c.button("Investigar", key=f"card-investigate:{source}:{call_id}:{key_suffix}"):
        _contextual_action(app, source, call_id, "investigate", conversation_id=cid)
    if st.button("Evaluar elegibilidad", key=f"card-assess:{source}:{call_id}:{key_suffix}"):
        _contextual_action(app, source, call_id, "assess", conversation_id=cid)


def _render_turn_results(app, cid, message, results, actions):
    result_key=f"turn_artifacts:{cid}:{message.get('turn_id')}"
    if results and not st.session_state.get(result_key):
        if st.button(f"Ver resultados estructurados ({len(results)})",key=result_key):
            st.session_state[result_key]=True
        return
    if results:
        results=app.conversation_results(cid,message.get('turn_id'))
        log_rss('streamlit_results_render_started',turn_id=message.get('turn_id'),artifacts=len(results))
    recommended_refs = set()
    for action in actions:
        output = action.output or {}
        if action.name == "respond" and isinstance(output, dict):
            recommended_refs.update(output.get("recommended_refs", []))
    state = ConversationStore(app.sessions).load(cid)
    registry = state.get("reference_registry", {}).get("calls", {})
    recommended = {(registry[ref].get("source"), str(registry[ref].get("call_id")))
                   for ref in recommended_refs if ref in registry}
    recovered = []
    for result in results:
        artifact = result.artifact or {}
        if result.kind == "search":
            recovered.extend(artifact.get("candidates", []))
        elif result.kind == "call":
            official = artifact.get("official") or {}
            if official.get("source") and official.get("official_id"):
                _render_call_card(app, cid, official["source"], official["official_id"], key_suffix=result.id)
        elif result.kind == "investigation":
            st.markdown("**Investigación documental**")
            st.write(artifact.get("conclusion") or artifact.get("status"))
            for finding in artifact.get("findings", []):
                with st.expander(finding.get("text", "Hallazgo")[:120]):
                    st.write(finding.get("text"))
                    st.caption("Evidencias: " + ", ".join(finding.get("evidence_references", [])))
        elif result.kind == "assessment":
            st.markdown("**Evaluación de elegibilidad**")
            st.write(artifact.get("conclusion") or artifact.get("status"))
            for requirement in artifact.get("requirements", []):
                requirement_text = requirement.get("requirement") if isinstance(requirement, dict) else None
                title = requirement_text.get("text", "Requisito") if isinstance(requirement_text, dict) else str(requirement_text or "Requisito")
                with st.expander(title):
                    st.json(requirement)
    unique = {}
    for row in recovered:
        unique[(row.get("source"), str(row.get("identifier")))] = row
    if recommended:
        st.markdown("**Convocatorias recomendadas**")
        for source, call_id in sorted(recommended):
            _render_call_card(app, cid, source, call_id, recommended=True, key_suffix=message.get("turn_id", ""))
    others = [(identity, row) for identity, row in unique.items() if identity not in recommended]
    if others:
        with st.expander(f"{len(others)} candidatas recuperadas no recomendadas"):
            for (source, call_id), row in others:
                with st.container(border=True):
                    st.markdown(f"**{row.get('title') or source + '/' + call_id}**")
                    st.caption(f"{source}/{call_id} · posición {row.get('position', '—')} · score {row.get('score', '—')}")
                    if row.get("summary") or row.get("description"):
                        st.write((row.get("summary") or row.get("description"))[:400])
                    _render_call_card(app, cid, source, call_id, key_suffix=f"candidate:{message.get('turn_id')}:{call_id}")
    for reference in message.get("references", []):
        if not isinstance(reference, dict):
            continue
        if reference.get("source") and reference.get("call_id"):
            label = reference.get("conversation_ref") or f"{reference['source']}/{reference['call_id']}"
            try:
                grant = app.grant_detail(reference["source"], reference["call_id"])
                st.caption(f"Referencia {label} · {grant.get('title') or reference['call_id']}")
                if grant.get("official_url"):
                    st.link_button("Abrir fuente oficial", grant["official_url"], key=f"turn-reference:{message.get('turn_id')}:{label}")
            except Exception as exc:
                st.warning(f"No se pudo resolver {label}: {exc}")
        if reference.get("evidence_ids"):
            for evidence_id in reference["evidence_ids"]:
                try:
                    evidence = app.evidence_detail(reference.get("evaluation_id"), evidence_id)
                    _render_evidence(app, evidence, evidence_id)
                except Exception as exc:
                    st.warning(f"No se pudo resolver la evidencia {evidence_id}: {exc}")
    if results:
        log_rss('streamlit_results_render_finished',turn_id=message.get('turn_id'),artifacts=len(results))
def _render_evidence(app, evidence, label):
    st.markdown(f"**Evidencia {label} · {evidence.get('document_label') or 'Documento'}**")
    st.write(evidence.get("text", ""))
    pages = (f"páginas {evidence.get('page_start')}–{evidence.get('page_end')}"
             if evidence.get("page_start") is not None or evidence.get("page_end") is not None
             else "página no identificada en el original")
    st.caption(f"{evidence.get('locator')} · {pages} · {evidence.get('section_hierarchy')} · captura v{evidence.get('capture_version')}")
    if evidence.get("document_url"):
        st.link_button("Documento de origen", evidence["document_url"])
    if evidence.get("official_url"):
        st.link_button("Convocatoria oficial", evidence["official_url"])
    if evidence.get("original_path"):
        st.download_button("Descargar original local", app.open_original(evidence["original_path"]),
            file_name=Path(evidence["original_path"]).name, key=f"evidence-file:{label}")


def _render_turn_debug(data, turn_id):
    for heading, records in (("Acciones / herramientas", data.get("actions", [])),
                             ("Eventos", data.get("events", [])),
                             ("Inferencias", data.get("inferences", []))):
        matching = [x for x in records if x.turn_id == turn_id]
        with st.expander(f"{heading} ({len(matching)})", expanded=False):
            for row in matching:
                st.json({key: value for key, value in getattr(row, "__dict__", {}).items() if not key.startswith("_")})
    for result in data.get("results", []):
        if result.turn_id == turn_id:
            with st.expander(f"Artefacto JSON · {result.kind}", expanded=False):
                st.json(result.artifact or {})


def _run_assistant_turn(app, cid, message, *, retry_turn_id=None):
    progress = st.status("Ejecutando turno…", expanded=False)

    def event(value):
        progress.write(
            f"{value.get('event')} · {value.get('status')} · {value.get('details', {})}"
        )

    try:
        app.ensure_embedding_provider()
        runtime = ModelRuntime(app.config, app.sessions)
        result = run_turn(
            knowledge=app.knowledge,
            conversation_id=cid,
            message=message,
            model_service=runtime,
            retry_turn_id=retry_turn_id,
            on_event=event,
        )
        st.session_state["conversation_id"] = result["conversation_id"]
        progress.update(
            label=f"Turno {result['status']}",
            state="complete" if result["status"] == "completed" else "error",
        )
        st.rerun()
    except Exception as exc:
        progress.update(label=f"Error: {exc}", state="error")
        st.error(f"No se pudo completar el turno: {exc}")
        if st.session_state.get("debug_mode", False):
            with st.expander("Detalle técnico del error"):
                st.exception(exc)
        if cid:
            try:
                state = ConversationStore(app.sessions).load(cid)
                retryable = next((turn for turn in reversed(state.get("turns", []))
                    if turn.get("status") in {"failed", "partial", "interrupted", "running"}), None)
                if retryable and st.button("Reintentar turno fallido", key=f"retry-after-error:{retryable['turn_id']}"):
                    _run_assistant_turn(app, cid, None, retry_turn_id=retryable["turn_id"])
            except Exception as retry_error:
                st.caption(f"No se pudo consultar el estado para reintentar: {retry_error}")


def _corpus_page(app):
    st.header("Gestión del corpus")
    overview = app.corpus_overview()
    a, b, c, d = st.columns(4)
    a.metric("Convocatorias", overview["grant_count"])
    b.metric("Recuperables", overview["recoverable"])
    c.metric("Pendientes de preparación", overview["pending"])
    d.metric("Objetos originales", overview["counts"]["objects"])
    st.caption(
        f"SQLite: {overview['database']} · Almacén: {overview['storage']} · Embeddings: {app.config.embedding.model} ({app.config.embedding.revision})"
    )
    st.json(
        {
            "fragmentos": overview["counts"]["chunks"],
            "representaciones": overview["counts"]["representations"],
            "caracterizaciones": overview["counts"]["characterizations"],
            "referencias": overview["counts"]["references"],
            "investigaciones": overview["counts"]["investigations"],
            "errores registrados": len(overview["errors"]),
        }
    )
    st.json(
        {
            key: overview["coverage"].get(key, 0)
            for key in (
                "processable_documents",
                "processed_documents",
                "pending_documents",
                "failed_conversions",
                "unsupported_documents",
                "excluded_web_pages",
                "excluded_policy_references",
            )
        }
    )
    st.dataframe(
        [
            {"fuente": source, **values}
            for source, values in overview["by_source"].items()
        ],
        use_container_width=True,
        hide_index=True,
    )
    st.json(overview["coverage"])
    st.subheader("Preparación por convocatoria")
    st.dataframe(
        [
            {
                "fuente": x.get("source_id"),
                "identificador": x.get("official_id"),
                "adquisición": x.get("acquisition"),
                "documentos": x.get("document_coverage"),
                "investigación": x.get("documentary_investigation"),
                "descubrimiento": x.get("discovery"),
                "limitaciones": "; ".join(x.get("limitations", [])),
            }
            for x in overview["statuses"]
        ],
        use_container_width=True,
        hide_index=True,
    )
    st.subheader("Manifiesto de adquisición (solo alcance del pipeline)")
    st.code(
        json.dumps(app.manifest_preview(), ensure_ascii=False, indent=2),
        language="json",
    )
    st.write(
        f"Convocatorias seleccionadas: {sum(len(x['identifiers']) for x in app.manifest_preview().values() if x['enabled'])}"
    )
    with st.expander(
        "Adquirir manifiesto: consulta y descarga fuentes externas tras confirmación"
    ):
        dry = app.pipeline.acquire(dry_run=True)
        st.write(dry)
        confirm = st.checkbox(
            "Confirmo adquirir los identificadores explícitos del manifiesto"
        )
        if st.button("Adquirir ahora", disabled=not confirm):
            with st.spinner("Adquiriendo convocatorias seleccionadas…"):
                try:
                    status = st.status("Adquisición en curso…", expanded=True)
                    result = app.acquire(
                        progress=lambda event: _show_pipeline_progress(status, event)
                    )
                    final_state = (
                        "complete" if result.get("status") == "complete" else "error"
                    )
                    status.update(
                        label=f"Adquisición {result.get('status', 'finalizada')}",
                        state=final_state,
                    )
                    st.json(result)
                except KeyboardInterrupt:
                    status.update(label="Adquisición interrumpida", state="error")
                    st.warning(
                        "Adquisición interrumpida. El estado registrado se puede consultar con check."
                    )
                except Exception as exc:
                    st.error(str(exc))
            st.rerun()
    with st.expander("Sincronizar etapas locales; no consulta APIs"):
        stages = st.multiselect(
            "Etapas",
            ["process", "chunk", "lexical", "embed", "classify", "grant-index"],
            default=["process", "chunk", "lexical", "embed", "classify", "grant-index"],
        )
        source = st.selectbox(
            "Limitar fuente",
            ["Todas", *app.catalog_filters()["sources"]],
            key="sync-source",
        )
        identifier = st.text_input(
            "Limitar identificador (opcional)", key="sync-identifier"
        )
        dry = app.pipeline.sync(
            source=None if source == "Todas" else source,
            identifier=identifier or None,
            dry_run=True,
            stages=stages,
        )
        st.write(dry)
        confirm = st.checkbox("Confirmo ejecutar las etapas locales seleccionadas")
        if st.button("Sincronizar corpus local", disabled=not confirm):
            try:
                status = st.status("Sincronización local en curso…", expanded=True)
                result = app.sync(
                    source=None if source == "Todas" else source,
                    identifier=identifier or None,
                    stages=stages,
                    progress=lambda event: _show_pipeline_progress(status, event),
                )
                final_state = result.get("status_summary", {}).get(
                    "final_status", "complete"
                )
                status.update(
                    label=f"Sincronización {final_state}",
                    state="complete" if final_state == "complete" else "error",
                )
                st.json(result)
            except KeyboardInterrupt:
                status.update(label="Sincronización interrumpida", state="error")
                st.warning(
                    "Sincronización interrumpida. El último progreso conocido quedó registrado."
                )
            except Exception as exc:
                st.error(f"La sincronización terminó con error: {exc}")
            st.rerun()
    if st.button("Comprobar integridad y cobertura"):
        try:
            st.json(app.check())
        except Exception as exc:
            st.error(str(exc))
    if overview["errors"]:
        st.subheader("Errores y tareas pendientes")
        st.dataframe(overview["errors"], use_container_width=True, hide_index=True)


def _show_pipeline_progress(status, event):
    """Presenta el contrato común de eventos del pipeline en Streamlit."""
    label = f"{event.get('stage', '')} · {event.get('status', '')}"
    focus = (
        event.get("identifier")
        or event.get("object_id")
        or event.get("indexed_document_id")
    )
    if focus:
        label += f" · {focus}"
    counts = " · ".join(
        f"{key}: {event[key]}"
        for key in ("processed", "total", "reused", "pending", "failed")
        if key in event
    )
    status.write(f"{label}{' · ' + counts if counts else ''}")
    total = event.get("total")
    processed = event.get("processed")
    if isinstance(total, int) and total > 0 and isinstance(processed, int):
        status.progress(min(1.0, processed / total), text=f"{processed}/{total}")


def _activity_page(app):
    st.header("Actividad y evaluación")
    conversations = app.list_conversations()
    options = {x["id"]: x for x in conversations}
    if not options:
        st.info("Todavía no hay conversaciones.")
        return
    cid = st.selectbox("Conversación para revisar", list(options))
    data = app.conversation_data(cid)
    st.json(data["conversation_metrics"])
    st.subheader("Turnos")
    st.dataframe(
        [
            {
                "turno": x.id,
                "secuencia": x.sequence,
                "intento": x.attempt,
                "reintenta": x.retry_of_turn_id,
                "estado": x.status,
                "inicio": x.started_at,
                "fin": x.finished_at,
            }
            for x in data["turns"]
        ],
        use_container_width=True,
        hide_index=True,
    )
    st.dataframe(data["turn_metrics"], use_container_width=True, hide_index=True)
    selected_turn=st.selectbox("Detalle de ejecución",[x.id for x in data["turns"]],
        format_func=lambda value: next((f"{x.sequence} · {x.status} · intento {x.attempt}" for x in data["turns"] if x.id==value),value))
    if selected_turn and st.button("Cargar trazas y artefactos de este turno",key=f"activity-load:{cid}:{selected_turn}"):
        st.session_state[f"activity-loaded:{cid}"]=selected_turn
    if st.session_state.get(f"activity-loaded:{cid}")==selected_turn:
        data=app.conversation_data(cid,debug_turn_id=selected_turn,include_artifacts=True)
    st.subheader("Acciones")
    st.dataframe(
        [
            {
                "turno": x.turn_id,
                "acción": x.name,
                "estado": x.status,
                "argumentos": x.input,
                "resultado": x.output,
                "error": x.error,
                "latencia_ms": x.latency_ms,
            }
            for x in data["actions"]
        ],
        use_container_width=True,
        hide_index=True,
    )
    st.subheader("Inferencias")
    st.dataframe(
        [
            {
                "turno": x.turn_id,
                "modelo_solicitado": x.requested_model,
                "modelo_efectivo": x.effective_model,
                "estado": x.status,
                "tokens_entrada": x.tokens_input,
                "tokens_salida": x.tokens_output,
                "latencia_ms": x.latency_ms,
                "error": x.error,
                "intentos": x.attempts,
            }
            for x in data["inferences"]
        ],
        use_container_width=True,
        hide_index=True,
    )
    st.subheader("Métricas por investigación")
    st.dataframe(
        data["investigation_metrics"], use_container_width=True, hide_index=True
    )
    for result in data["results"]:
        st.write(f"{result.kind} · {result.summary} · perfil v{result.profile_version}")
    if st.button("Preparar exportación de resultados", key=f"export-review:{cid}"):
        try:
            payload = app.export_conversation(cid)
            st.download_button("Descargar revisión ZIP", payload,
                file_name=f"conversation-{cid}.zip", mime="application/zip", key=f"download-review:{cid}")
        except Exception as exc:
            st.error(f"No se pudo exportar la conversación: {exc}")


def _settings_page(app):
    st.header("Configuración operativa")
    st.write(
        {
            "configuración": "config/application.yaml",
            "manifiesto": "config/corpus.yaml",
            "base de datos": str(Path(app.config.database).resolve()),
            "almacén": str(Path(app.config.storage).resolve()),
            "modelo embeddings": {
                "model": app.config.embedding.model,
                "revision": app.config.embedding.revision,
                "device": app.config.embedding.device,
            },
        }
    )
    with st.form("model-settings"):
        models = {
            name: st.text_input(name, value=getattr(app.config.models, name))
            for name in (
                "classification",
                "orchestration",
                "investigation",
                "verification",
                "compliance",
            )
        }
        st.json(app.config.inference.model_dump())
        save = st.form_submit_button("Guardar modelos en application.yaml")
    if save:
        try:
            app.update_models(models)
            st.success(
                "Configuración operativa actualizada; la selección queda registrada al inicializar cada rol."
            )
        except Exception as exc:
            st.error(str(exc))


def main():
    st.set_page_config(page_title="Public Grants", page_icon="📑", layout="wide")
    st.title("Public Grants")
    try:
        app = _service(os.environ.get("PUBLIC_GRANTS_CONFIG_PATH", "config/application.yaml"),
            os.environ.get("PUBLIC_GRANTS_MANIFEST_PATH", "config/corpus.yaml"))
    except Exception as exc:
        st.error(f"No se pudo abrir la aplicación operativa: {exc}")
        st.stop()
    page = st.sidebar.radio(
        "Sección",
        [
            "Asistente",
            "Convocatorias",
            "Gestión del corpus",
            "Actividad y evaluación",
            "Configuración",
        ], key="section",
    )
    st.session_state["debug_mode"] = st.sidebar.checkbox(
        "Modo debugging", value=st.session_state.get("debug_mode", False), key="debug-toggle")
    if page == "Asistente":
        conversations = app.list_conversations()
        ids = [row["id"] for row in conversations]
        current = st.session_state.get("conversation_id")
        if st.sidebar.button("＋ Nueva conversación", key="create-conversation"):
            state = ConversationStore(app.sessions).create()
            current = state["conversation_id"]
            st.session_state["conversation_id"] = current
            st.session_state["conversation-picker"] = current
            st.rerun()
        if ids:
            selected = st.sidebar.selectbox("Conversación", ids,
                index=ids.index(current) if current in ids else 0, key="conversation-picker")
            st.session_state["conversation_id"] = selected
        else:
            st.session_state["conversation_id"] = None
    if page == "Asistente":
        _assistant_page(app)
    elif page == "Convocatorias":
        _catalog_page(app)
    elif page == "Gestión del corpus":
        _corpus_page(app)
    elif page == "Actividad y evaluación":
        _activity_page(app)
    else:
        _settings_page(app)


if __name__ == "__main__":
    main()
