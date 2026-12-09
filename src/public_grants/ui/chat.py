"""Conversación, resultados por turno y acciones sobre convocatorias."""

from pathlib import Path

import streamlit as st

from public_grants.observability import log_rss


def _contextual_action(app, source, call_id, action, *, conversation_id=None):
    """Continúa una acción contextual como un turno normal del orquestador."""
    cid = conversation_id or st.session_state.get("conversation_id")
    if not cid:
        cid = app.create_conversation()["conversation_id"]
    app.select_call_context(cid, source, call_id)
    st.session_state["conversation_id"] = cid
    st.session_state["section"] = "Asistente"
    label = (
        "Investiga documentalmente"
        if action == "investigate"
        else "Evalúa elegibilidad"
    )
    _run_assistant_turn(app, cid, _contextual_prompt(source, call_id, label))


def _contextual_prompt(source, call_id, action):
    return f"{action} la convocatoria {source}/{call_id}. Usa esa convocatoria como contexto y responde en esta conversación."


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
                    _render_turn_results(
                        app,
                        current,
                        msg,
                        results_by_turn.get(turn_id, []),
                        actions_by_turn.get(turn_id, []),
                    )
                    turn = next(
                        (
                            x
                            for x in state.get("turns", [])
                            if x.get("turn_id") == turn_id
                        ),
                        None,
                    )
                    if turn:
                        status = turn.get("status", "unknown")
                        with st.status(
                            f"Turno {status}",
                            state="error"
                            if status in {"failed", "partial", "interrupted"}
                            else "complete",
                            expanded=False,
                        ):
                            st.caption(f"Intento {turn.get('attempt', 1)}")
                            if st.session_state.get("debug_mode", False):
                                debug_key = f"debug_details:{current}:{turn_id}"
                                if st.button(
                                    "Cargar detalles de depuración", key=debug_key
                                ):
                                    st.session_state[debug_key + ":open"] = True
                                if st.session_state.get(debug_key + ":open"):
                                    _render_turn_debug(
                                        app.conversation_data(
                                            current,
                                            debug_turn_id=turn_id,
                                            include_artifacts=True,
                                        ),
                                        turn_id,
                                    )
                        if status in {
                            "failed",
                            "partial",
                            "interrupted",
                            "running",
                        } and st.button(
                            "Reintentar este turno", key=f"retry:{turn_id}"
                        ):
                            _run_assistant_turn(
                                app, current, None, retry_turn_id=turn_id
                            )
        profile = state.get("profile") or {"version": 0, "facts": {}}
        with st.popover(f"Perfil · v{profile.get('version', 0)}"):
            st.caption("Hechos y certeza usados al evaluar elegibilidad.")
            if state.get("selected_calls"):
                st.caption(
                    "Contexto seleccionado: "
                    + ", ".join(
                        f"{item.get('source')}/{item.get('call_id')}"
                        for item in state["selected_calls"]
                    )
                )
            for name, fact in profile.get("facts", {}).items():
                st.write(
                    f"**{name}** · {fact.get('value')} · {fact.get('certainty', 'unknown')}"
                )
            with st.expander("Versiones anteriores", expanded=False):
                for version in reversed(state.get("profile_history", [])):
                    st.caption(f"Versión {version.get('version', 0)}")
                    st.json(version.get("facts", {}))
            with st.form(f"profile-edit:{current}"):
                field = st.text_input("Hecho")
                value = st.text_input("Valor")
                operation = st.selectbox("Operación", ["Guardar", "Eliminar"])
                certainty = st.selectbox(
                    "Certeza", ["explicit", "inferred", "unknown", "hypothetical"]
                )
                save = st.form_submit_button("Guardar nueva versión")
            if save and field.strip():
                app.edit_profile(
                    current, field, value, certainty, remove=operation == "Eliminar"
                )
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
    st.caption(
        f"{source}/{call_id} · {grant.get('program') or 'Programa no indicado'} · Cierre: {grant.get('closing_at') or 'sin fecha'}"
    )
    if recommended and grant.get("characterization"):
        st.write(grant["characterization"]["result"].get("summary", ""))
    elif grant.get("description"):
        st.write(
            grant["description"][:420]
            + ("…" if len(grant["description"]) > 420 else "")
        )
    if grant.get("official_url"):
        st.link_button("Fuente oficial", grant["official_url"])
    a, b, c = st.columns(3)
    if a.button("Ficha", key=f"card-detail:{source}:{call_id}:{key_suffix}"):
        st.session_state["grant_open"] = (source, str(call_id))
        st.session_state["section"] = "Convocatorias"
        st.rerun()
    if b.button(
        "Usar como contexto", key=f"card-select:{source}:{call_id}:{key_suffix}"
    ):
        app.select_call_context(cid, source, call_id, title)
        st.success("Convocatoria añadida al contexto de esta conversación.")
    if c.button("Investigar", key=f"card-investigate:{source}:{call_id}:{key_suffix}"):
        _contextual_action(app, source, call_id, "investigate", conversation_id=cid)
    if st.button(
        "Evaluar elegibilidad", key=f"card-assess:{source}:{call_id}:{key_suffix}"
    ):
        _contextual_action(app, source, call_id, "assess", conversation_id=cid)


def _render_turn_results(app, cid, message, results, actions):
    result_key = f"turn_artifacts:{cid}:{message.get('turn_id')}"
    if results and not st.session_state.get(result_key):
        if st.button(f"Ver resultados estructurados ({len(results)})", key=result_key):
            st.session_state[result_key] = True
        return
    if results:
        results = app.conversation_results(cid, message.get("turn_id"))
        log_rss(
            "streamlit_results_render_started",
            turn_id=message.get("turn_id"),
            artifacts=len(results),
        )
    recommended_refs = set()
    for action in actions:
        output = action.output or {}
        if action.name == "respond" and isinstance(output, dict):
            recommended_refs.update(output.get("recommended_refs", []))
    state = app.conversation_state(cid)
    registry = state.get("reference_registry", {}).get("calls", {})
    recommended = {
        (registry[ref].get("source"), str(registry[ref].get("call_id")))
        for ref in recommended_refs
        if ref in registry
    }
    recovered = []
    for result in results:
        artifact = result.artifact or {}
        if result.kind == "search":
            recovered.extend(artifact.get("candidates", []))
        elif result.kind == "call":
            official = artifact.get("official") or {}
            if official.get("source") and official.get("official_id"):
                _render_call_card(
                    app,
                    cid,
                    official["source"],
                    official["official_id"],
                    key_suffix=result.id,
                )
        elif result.kind == "investigation":
            st.markdown("**Investigación documental**")
            st.write(artifact.get("conclusion") or artifact.get("status"))
            for finding in artifact.get("findings", []):
                with st.expander(finding.get("text", "Hallazgo")[:120]):
                    st.write(finding.get("text"))
                    st.caption(
                        "Evidencias: "
                        + ", ".join(finding.get("evidence_references", []))
                    )
        elif result.kind == "assessment":
            st.markdown("**Evaluación de elegibilidad**")
            st.write(artifact.get("conclusion") or artifact.get("status"))
            for requirement in artifact.get("requirements", []):
                requirement_text = (
                    requirement.get("requirement")
                    if isinstance(requirement, dict)
                    else None
                )
                title = (
                    requirement_text.get("text", "Requisito")
                    if isinstance(requirement_text, dict)
                    else str(requirement_text or "Requisito")
                )
                with st.expander(title):
                    st.json(requirement)
    unique = {}
    for row in recovered:
        unique[(row.get("source"), str(row.get("identifier")))] = row
    if recommended:
        st.markdown("**Convocatorias recomendadas**")
        for source, call_id in sorted(recommended):
            _render_call_card(
                app,
                cid,
                source,
                call_id,
                recommended=True,
                key_suffix=message.get("turn_id", ""),
            )
    others = [
        (identity, row)
        for identity, row in unique.items()
        if identity not in recommended
    ]
    if others:
        with st.expander(f"{len(others)} candidatas recuperadas no recomendadas"):
            for (source, call_id), row in others:
                with st.container(border=True):
                    st.markdown(f"**{row.get('title') or source + '/' + call_id}**")
                    st.caption(
                        f"{source}/{call_id} · posición {row.get('position', '—')} · score {row.get('score', '—')}"
                    )
                    if row.get("summary") or row.get("description"):
                        st.write((row.get("summary") or row.get("description"))[:400])
                    _render_call_card(
                        app,
                        cid,
                        source,
                        call_id,
                        key_suffix=f"candidate:{message.get('turn_id')}:{call_id}",
                    )
    for reference in message.get("references", []):
        if not isinstance(reference, dict):
            continue
        if reference.get("source") and reference.get("call_id"):
            label = (
                reference.get("conversation_ref")
                or f"{reference['source']}/{reference['call_id']}"
            )
            try:
                grant = app.grant_detail(reference["source"], reference["call_id"])
                st.caption(
                    f"Referencia {label} · {grant.get('title') or reference['call_id']}"
                )
                if grant.get("official_url"):
                    st.link_button(
                        "Abrir fuente oficial",
                        grant["official_url"],
                        key=f"turn-reference:{message.get('turn_id')}:{label}",
                    )
            except Exception as exc:
                st.warning(f"No se pudo resolver {label}: {exc}")
        if reference.get("evidence_ids"):
            for evidence_id in reference["evidence_ids"]:
                try:
                    evidence = app.evidence_detail(
                        reference.get("evaluation_id"), evidence_id
                    )
                    _render_evidence(app, evidence, evidence_id)
                except Exception as exc:
                    st.warning(f"No se pudo resolver la evidencia {evidence_id}: {exc}")
    if results:
        log_rss(
            "streamlit_results_render_finished",
            turn_id=message.get("turn_id"),
            artifacts=len(results),
        )


def _render_evidence(app, evidence, label):
    st.markdown(
        f"**Evidencia {label} · {evidence.get('document_label') or 'Documento'}**"
    )
    st.write(evidence.get("text", ""))
    pages = (
        f"páginas {evidence.get('page_start')}–{evidence.get('page_end')}"
        if evidence.get("page_start") is not None
        or evidence.get("page_end") is not None
        else "página no identificada en el original"
    )
    st.caption(
        f"{evidence.get('locator')} · {pages} · {evidence.get('section_hierarchy')} · captura v{evidence.get('capture_version')}"
    )
    if evidence.get("document_url"):
        st.link_button("Documento de origen", evidence["document_url"])
    if evidence.get("official_url"):
        st.link_button("Convocatoria oficial", evidence["official_url"])
    if evidence.get("original_path"):
        st.download_button(
            "Descargar original local",
            app.open_original(evidence["original_path"]),
            file_name=Path(evidence["original_path"]).name,
            key=f"evidence-file:{label}",
        )


def _render_turn_debug(data, turn_id):
    for heading, records in (
        ("Acciones / herramientas", data.get("actions", [])),
        ("Eventos", data.get("events", [])),
        ("Inferencias", data.get("inferences", [])),
    ):
        matching = [x for x in records if x.turn_id == turn_id]
        with st.expander(f"{heading} ({len(matching)})", expanded=False):
            for row in matching:
                st.json(
                    {
                        key: value
                        for key, value in getattr(row, "__dict__", {}).items()
                        if not key.startswith("_")
                    }
                )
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
        result = app.run_assistant_turn(
            conversation_id=cid,
            message=message,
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
                state = app.conversation_state(cid)
                retryable = next(
                    (
                        turn
                        for turn in reversed(state.get("turns", []))
                        if turn.get("status")
                        in {"failed", "partial", "interrupted", "running"}
                    ),
                    None,
                )
                if retryable and st.button(
                    "Reintentar turno fallido",
                    key=f"retry-after-error:{retryable['turn_id']}",
                ):
                    _run_assistant_turn(
                        app, cid, None, retry_turn_id=retryable["turn_id"]
                    )
            except Exception as retry_error:
                st.caption(
                    f"No se pudo consultar el estado para reintentar: {retry_error}"
                )
