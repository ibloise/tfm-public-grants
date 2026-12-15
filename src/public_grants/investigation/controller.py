"""Controlador del ciclo iterativo de investigación documental."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

from ..llm import GenerationRequest, generation_preflight
from .contracts import (
    ACTION_NAMES,
    ACTION_SCHEMA,
    ActionValidationError,
    validate_action,
)

SYSTEM_PROMPT = (
    "Investiga el objetivo sobre la convocatoria indicada utilizando la documentación y herramientas disponibles; no uses conocimiento externo. "
    "Elige autónomamente qué buscar o leer y cuándo hay información suficiente. La ausencia de resultados no demuestra que un requisito no exista. "
    "Distingue alcance focalizado de inventario general de elegibilidad. Registra en memoria los hallazgos útiles y sus evidence_ids persistidos, "
    "incluidas condiciones, excepciones, dudas y contradicciones. Identifica a quién se dirige cada requisito u obligación: solicitante directo, "
    "consorcio, beneficiario final o entidad financiadora; distingue también las características descriptivas de la convocatoria. No atribuyas "
    "al solicitante obligaciones de otro actor ni trates una descripción del programa como requisito de elegibilidad. Los hallazgos no están verificados por el mero hecho de estar registrados. "
    "Al finalizar, conserva una conclusión proporcionada a las evidencias; puedes citar por párrafo o bloque semántico. Las referencias sirven "
    "para trazar la conclusión, no sustituyen su contenido. Comunica qué partes no están verificadas y las limitaciones o cuestiones abiertas. "
    "No emitas un veredicto definitivo de elegibilidad. Devuelve exactamente una acción JSON con action y arguments, sin texto externo."
)


RESEARCH_ACTIONS_BEFORE_CONSOLIDATION = 2
RESERVED_FINISH_ITERATIONS = 3
CONTROLLER_BEHAVIOR_VERSION = "investigation-control-flow-v4"


def _available_actions(
    *, last_iteration: bool, finish_required: bool
) -> list[str]:
    if last_iteration or finish_required:
        return ["finish_evaluation"]
    return list(ACTION_NAMES)


class InvestigationController:
    CONTROLLER_BEHAVIOR_VERSION = CONTROLLER_BEHAVIOR_VERSION

    def __init__(
        self,
        *,
        store,
        evaluation_id,
        manifest,
        memory,
        tools,
        provider,
        model,
        model_identity,
        context_window=8192,
        max_tokens=1200,
        on_event=None,
        turn_iteration_budget=12,
        turn_iterations_used=0,
    ):
        self.store = store
        self.evaluation_id = evaluation_id
        self.manifest = manifest
        self.memory = memory
        self.tools = tools
        self.provider = provider
        self.model = model
        self.model_identity = model_identity
        self.context_window = context_window
        self.max_tokens = max_tokens
        self.on_event = on_event
        self.turn_iteration_budget = turn_iteration_budget
        self.turn_iterations_used = turn_iterations_used
        self.total_tokens_in = 0
        self.total_tokens_out = 0
        self.total_latency_ms = 0.0
        self.invalid_actions = 0
        self.repeated_searches = 0
        self.force_finish = False
        self.recovery_required = False
        self.last_action_signature = None
        self.consecutive_no_progress_actions = 0
        self.action_no_progress_counts = {}
        self.blocked_action_signatures = set()
        self.blocked_action_replays = {}
        self.termination_reason = None
        records = store.logs(evaluation_id)
        for record in records:
            self.total_tokens_in += record.get("input_tokens") or 0
            self.total_tokens_out += record.get("output_tokens") or 0
            self.total_latency_ms += record.get("latency_ms") or 0
        actions = store.actions(evaluation_id)
        self.iterations = len(actions)
        self.tools.restore_actions(actions)
        for action in actions:
            signature = self._action_signature(
                action.get("action"), action.get("arguments", {})
            )
            loop_state = action.get("loop_prevention") or {}
            if loop_state.get("signature_no_progress_count"):
                self.action_no_progress_counts[signature] = loop_state[
                    "signature_no_progress_count"
                ]
            elif action.get("status") == "completed":
                self.action_no_progress_counts.pop(signature, None)
            if loop_state.get("signature_blocked"):
                self.blocked_action_signatures.add(signature)
        if actions:
            last_action = actions[-1]
            self.last_action_signature = self._action_signature(
                last_action.get("action"), last_action.get("arguments", {})
            )
            self.consecutive_no_progress_actions = (
                (last_action.get("loop_prevention") or {}).get("consecutive_no_progress", 0)
            )
        last_update = max(
            (
                x.get("iteration", 0)
                for x in actions
                if x.get("action") == "update_memory" and x.get("status") == "completed"
            ),
            default=0,
        )
        self.repeated_searches = sum(
            x.get("action") == "search_evidence" and x.get("status") == "repeated"
            for x in actions
            if x.get("iteration", 0) > last_update
        )

    def run(self, max_iterations=12):
        if (
            not isinstance(max_iterations, int)
            or isinstance(max_iterations, bool)
            or not 1 <= max_iterations <= 100
        ):
            raise ValueError("max_iterations debe estar entre 1 y 100.")
        self.manifest["status"] = "running"
        self.manifest["updated_at"] = _now()
        self.manifest["model_identity"] = self.model_identity
        self.store.save_manifest(self.evaluation_id, self.manifest)
        recent_result = None
        tool_errors = 0
        turn_limit = self.turn_iteration_budget
        reserve_start = max(
            1,
            turn_limit
            - min(RESERVED_FINISH_ITERATIONS, turn_limit - 1)
            + 1
            - self.turn_iterations_used,
        )
        self.manifest["max_iterations"] = turn_limit
        for run_iteration in range(1, max_iterations + 1):
            iteration = self.iterations + 1
            reserve_phase = run_iteration >= reserve_start
            allowed_actions = _available_actions(
                last_iteration=run_iteration == max_iterations,
                finish_required=self.force_finish,
            )
            action_schema = {
                **ACTION_SCHEMA,
                "properties": {
                    **ACTION_SCHEMA["properties"],
                    "action": {
                        **ACTION_SCHEMA["properties"]["action"],
                        "enum": allowed_actions,
                    },
                },
            }
            context = self._context(
                iteration,
                recent_result,
                consolidation_recommended=(
                    not self.recovery_required
                    and bool(self.tools.evidence_by_id)
                    and self.tools.research_actions_since_update >= RESEARCH_ACTIONS_BEFORE_CONSOLIDATION
                ),
                force_finish=self.force_finish,
                available_actions=allowed_actions,
            )

            def request_for_context():
                return GenerationRequest(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": json.dumps(
                                context, ensure_ascii=False, indent=2
                            ),
                        },
                    ],
                    json_schema=action_schema,
                    parameters={"temperature": 0, "seed": 42, "think": False},
                    prompt_id="investigation-action-v1",
                    context_window=self.context_window,
                    max_tokens=self.max_tokens,
                )

            def refresh_budget():
                from ..documents.tokens import TokenEstimator

                estimator = TokenEstimator()
                context["context_budget"]["component_estimates"] = {
                    key: estimator.count(json.dumps(value, ensure_ascii=False))
                    for key, value in context.items()
                    if key != "context_budget"
                }
                context["context_budget"]["component_estimates"].update(
                    system_prompt=estimator.count(SYSTEM_PROMPT),
                    output_schema=estimator.count(
                        json.dumps(action_schema, ensure_ascii=False)
                    ),
                )
                request = request_for_context()
                check = generation_preflight(request)
                context["context_budget"]["system_prompt_tokens"] = estimator.count(
                    SYSTEM_PROMPT
                )
                context["context_budget"]["schema_tokens"] = check[
                    "schema_tokens_estimated_separately"
                ]
                context["context_budget"]["estimated_context_tokens"] = check[
                    "effective_input_tokens_estimated"
                ]
                context["context_budget"]["safety_margin_tokens"] = check[
                    "safety_margin_tokens"
                ]
                context["context_budget"]["estimated_required_tokens"] = (
                    check["effective_input_tokens_estimated"]
                    + check["safety_margin_tokens"]
                    + check["generation_reserved_tokens"]
                )
                request = request_for_context()
                check = generation_preflight(request)
                context["context_budget"]["estimated_context_tokens"] = check[
                    "effective_input_tokens_estimated"
                ]
                context["context_budget"]["safety_margin_tokens"] = check[
                    "safety_margin_tokens"
                ]
                context["context_budget"]["estimated_required_tokens"] = (
                    check["effective_input_tokens_estimated"]
                    + check["safety_margin_tokens"]
                    + check["generation_reserved_tokens"]
                )
                request = request_for_context()
                check = generation_preflight(request)
                return request, check

            request, preflight = refresh_budget()
            while not preflight["fits"] and _shrink_recent_result(
                context.get("recent_tool_result")
            ):
                context["context_budget"]["omitted_recent_result_details"] = (
                    context["context_budget"].get("omitted_recent_result_details", 0)
                    + 1
                )
                request, preflight = refresh_budget()
            if not preflight["fits"]:
                reason = _preflight_reason(
                    preflight, context["context_budget"]["component_estimates"]
                )
                message = (
                    f"El contexto reconstruido excede la ventana efectiva. {reason}"
                )
                self.memory["coverage_limitations"] = _unique(
                    self.memory.get("coverage_limitations", []) + [message]
                )
                self.store.save_memory(self.evaluation_id, self.memory)
                detail = {
                    "type": "ContextBudgetExceeded",
                    "message": reason,
                    "preflight": preflight,
                    "component_estimates": context["context_budget"][
                        "component_estimates"
                    ],
                }
                self.store.append_log(
                    self.evaluation_id,
                    iteration,
                    {
                        "iteration": iteration,
                        "model": self.model,
                        "error": detail,
                        "preflight": preflight,
                        "component_estimates": context["context_budget"][
                            "component_estimates"
                        ],
                        "request": {
                            "system_prompt": SYSTEM_PROMPT,
                            "user_prompt": context,
                            "schema": action_schema,
                        },
                    },
                )
                self.store.append_action(
                    self.evaluation_id,
                    {
                        "iteration": iteration,
                        "action": "context_preflight_rejected",
                        "arguments": {},
                        "status": "error",
                        "error": detail,
                        "at": _now(),
                    },
                )
                self._record_terminal(
                    "partial", message, "context_preflight_rejected",
                    technical_status="context_budget_exceeded",
                )
                print(f"[{iteration}/{max_iterations}] contexto · límite · {reason}")
                return self.store.result(self.evaluation_id)
            started = time.perf_counter()
            try:
                if hasattr(self.provider, "set_trace_context"):
                    self.provider.set_trace_context(
                        agent="investigation",
                        investigation_id=self.evaluation_id,
                        iteration=iteration,
                    )
                result = self.provider.generate(request)
            except Exception as exc:
                self._record_inference_error(
                    iteration, request, preflight, started, exc
                )
                return self.store.result(self.evaluation_id)
            self.iterations += 1
            latency = result.total_ms or (time.perf_counter() - started) * 1000
            self.total_latency_ms += latency
            self.total_tokens_in += result.input_tokens or 0
            self.total_tokens_out += result.output_tokens or 0
            self.store.append_log(
                self.evaluation_id,
                iteration,
                {
                    "iteration": iteration,
                    "model": self.model,
                    "model_identity": self.model_identity,
                    "request": {
                        "system_prompt": SYSTEM_PROMPT,
                        "user_prompt": context,
                        "schema": action_schema,
                        "parameters": request.parameters,
                        "context_window": request.context_window,
                        "max_tokens": request.max_tokens,
                    },
                    "response": result.response,
                    "error": result.error,
                    "effective_model": result.effective_model,
                    "effective_parameters": result.effective_parameters,
                    "finish_reason": result.finish_reason,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "latency_ms": latency,
                    "preflight": preflight,
                },
            )
            if result.error:
                action = {
                    "action": "model_error",
                    "arguments": {},
                    "status": "error",
                    "error": result.error,
                }
                self.store.append_action(
                    self.evaluation_id, {"iteration": iteration, **action, "at": _now()}
                )
                recovered = bool(self.memory.get("findings") or self.store.evidences(self.evaluation_id))
                self._record_terminal(
                    "partial" if recovered else "interrupted",
                    f"Error operativo del proveedor: {result.error.get('type')}: {result.error.get('message')}",
                    "provider_error",
                    technical_status="error",
                )
                print(
                    f"[{iteration}/{max_iterations}] proveedor · error · {result.error.get('type')}"
                )
                return self.store.result(self.evaluation_id)
            try:
                payload = json.loads(result.response)
                action = validate_action(payload, allowed_actions=allowed_actions)
            except (ValueError, TypeError, ActionValidationError) as exc:
                self.invalid_actions += 1
                message = f"{type(exc).__name__}: {exc}"
                self.store.append_action(
                    self.evaluation_id,
                    {
                        "iteration": iteration,
                        "action": "invalid_action",
                        "arguments": {},
                        "status": "invalid",
                        "error": message,
                        "at": _now(),
                    },
                )
                self.manifest.update(
                    status="running", updated_at=_now(), iterations=self.iterations
                )
                self.store.save_manifest(self.evaluation_id, self.manifest)
                recent_result = {
                    "error": "Acción inválida. Devuelve una acción que cumpla el contrato.",
                    "message": message,
                }
                print(f"[{iteration}/{max_iterations}] acción inválida · {message}")
                if self.invalid_actions >= 3:
                    self.force_finish = True
                    self.termination_reason = "invalid_actions_exhausted"
                    recent_result = {
                        "error": message,
                        "instruction": "La acción no cumplió el contrato. Sintetiza ahora los hallazgos y evidencias ya disponibles.",
                    }
                continue
            self.invalid_actions = 0
            signature = self._action_signature(action["action"], action["arguments"])
            if signature in self.blocked_action_signatures:
                attempts = self.blocked_action_replays.get(signature, 0) + 1
                self.blocked_action_replays[signature] = attempts
                alternatives = (
                    "busca con una consulta distinta o documentos nuevos, lee evidencias nuevas, "
                    "registra hallazgos sustentados con update_memory o finaliza como partial si no hay más evidencia"
                )
                message = (
                    "Esta combinación exacta de acción y argumentos ya se intentó dos veces sin progreso; "
                    f"no se ejecutó otra vez. Alternativas: {alternatives}. No inventes IDs ni hallazgos."
                )
                self.store.append_action(
                    self.evaluation_id,
                    {
                        "iteration": iteration,
                        **action,
                        "status": "blocked",
                        "error": message,
                        "at": _now(),
                        "loop_prevention": {
                            "reason": "repeated_signature_without_progress",
                            "signature_blocked": True,
                            "blocked_replay": attempts,
                        },
                    },
                )
                self.manifest.update(
                    status="running", updated_at=_now(), iterations=self.iterations
                )
                self.store.save_manifest(self.evaluation_id, self.manifest)
                recent_result = {
                    "action_blocked": action["action"],
                    "arguments": action["arguments"],
                    "message": message,
                    "available_alternatives": [
                        "search_evidence con una consulta diferente o IDs documentales nuevos",
                        "read_evidence con evidencias aún no leídas",
                        "update_memory con hallazgos respaldados",
                        "finish_evaluation con status partial si no hay evidencia suficiente",
                    ],
                }
                self.last_action_signature = signature
                if self.on_event:
                    self.on_event(
                        {
                            "event": action["action"],
                            "status": "blocked",
                            "details": {"reason": "repeated_signature_without_progress"},
                        }
                    )
                if attempts >= 2:
                    self.termination_reason = "repeated_blocked_action_without_progress"
                    self.force_finish = True
                continue
            if action["action"] == "finish_evaluation":
                self.store.append_action(
                    self.evaluation_id,
                    {
                        "iteration": iteration,
                        **action,
                        "status": "completed",
                        "at": _now(),
                    },
                )
                terminal_status = action["arguments"].get("status", "completed")
                self._record_terminal(
                    terminal_status,
                    action["arguments"]["conclusion"],
                    self.termination_reason or "finish_evaluation",
                )
                print(
                    f"[{iteration}/{max_iterations}] finish_evaluation · investigación {self.manifest.get('status')}"
                )
                return self.store.result(self.evaluation_id)
            started_tool = time.perf_counter()
            tool_recoverable = False
            try:
                tool_result = self._execute(action)
                status = "repeated" if tool_result.get("repeated") else "completed"
                tool_error = None
            except Exception as exc:
                tool_result = {"error": f"{type(exc).__name__}: {exc}"}
                status = "error"
                tool_error = {"type": type(exc).__name__, "message": str(exc)}
                tool_recoverable = isinstance(exc, (KeyError, ValueError, TypeError))
            material_progress = self._has_material_progress(
                action["action"], tool_result, status
            )
            if signature == self.last_action_signature and not material_progress:
                self.consecutive_no_progress_actions += 1
            else:
                self.consecutive_no_progress_actions = 0
            no_progress_count = (
                0 if material_progress
                else self.action_no_progress_counts.get(signature, 0) + 1
            )
            if material_progress:
                self.action_no_progress_counts.pop(signature, None)
            else:
                self.action_no_progress_counts[signature] = no_progress_count
            self.last_action_signature = signature
            loop_reason = None
            if self.consecutive_no_progress_actions >= 2:
                loop_reason = "equivalent_consecutive_action_without_progress"
                self.memory["coverage_limitations"] = _unique(
                    self.memory.get("coverage_limitations", [])
                    + ["Se detectaron acciones equivalentes consecutivas sin progreso; se requieren estrategias alternativas."]
                )
                self.store.save_memory(self.evaluation_id, self.memory)
            if no_progress_count >= 2:
                self.blocked_action_signatures.add(signature)
                loop_reason = "repeated_signature_without_progress_blocked"
                self.memory["coverage_limitations"] = _unique(
                    self.memory.get("coverage_limitations", [])
                    + ["Se bloqueó una combinación exacta de acción y argumentos tras dos intentos sin progreso; siguen disponibles estrategias alternativas."]
                )
                self.store.save_memory(self.evaluation_id, self.memory)
            action_record = {
                "iteration": iteration,
                "action": action["action"],
                "arguments": action["arguments"],
                "status": status,
                "result": self._action_summary(tool_result),
                "error": tool_error,
                "elapsed_ms": (time.perf_counter() - started_tool) * 1000,
                "at": _now(),
                "loop_prevention": {
                    "consecutive_no_progress": self.consecutive_no_progress_actions,
                    "signature_no_progress_count": no_progress_count,
                    "reason": loop_reason,
                    "signature_blocked": signature in self.blocked_action_signatures,
                },
            }
            self.store.append_action(self.evaluation_id, action_record)
            if self.on_event:
                self.on_event(
                    {
                        "event": action["action"],
                        "status": status,
                        "details": {
                            "evaluation_id": self.evaluation_id,
                            "iteration": iteration,
                            "action": action["action"],
                            "result": self._action_summary(tool_result),
                        },
                    }
                )
            self.store.save_memory(self.evaluation_id, self.memory)
            self.manifest.update(
                status="running", updated_at=_now(), iterations=self.iterations
            )
            self.store.save_manifest(self.evaluation_id, self.manifest)
            recent_result = tool_result
            print(
                f"[{iteration}/{max_iterations}] {action['action']} · {self._progress(action['action'], tool_result)}"
            )
            if status == "error" and tool_recoverable:
                self.recovery_required = True
                tool_errors += 1
                recent_result = {
                    "tool_error": tool_error,
                    "instruction": "Corrige argumentos o IDs y vuelve a intentarlo.",
                }
                if tool_errors >= 3:
                    self.force_finish = True
                    self.termination_reason = "recoverable_tool_errors_exhausted"
                    recent_result["instruction"] = (
                        "No repitas la operación fallida. Sintetiza los hallazgos y evidencias disponibles; identifica lo no resuelto."
                    )
                continue
            else:
                tool_errors = 0
                self.recovery_required = False
            self._update_phase(
                action["action"], status, tool_result, reserve_phase=reserve_phase
            )
            if status == "error":
                self.termination_reason = "nonrecoverable_tool_error"
                self.force_finish = True
                recent_result = {
                    "tool_error": tool_error,
                    "instruction": "La herramienta tuvo un error. No la repitas; sintetiza los resultados persistidos y señala la limitación técnica.",
                }
        if self.manifest.get("status") not in {
            "completed",
            "interrupted",
            "failed",
            "partial",
        }:
            conclusion = _budget_conclusion(self.memory.get("findings", []))
            self._record_terminal(
                "partial",
                conclusion or f"Se alcanzó el límite de {max_iterations} iteraciones; no se pudo resolver el objetivo con las evidencias disponibles.",
                "equivalent_actions_without_progress"
                if self.consecutive_no_progress_actions >= 2
                else (self.termination_reason or "iteration_budget_exhausted"),
                technical_status=(
                    "iteration_budget_exhausted"
                    if not self.termination_reason
                    else "limited"
                ),
            )
        return self.store.result(self.evaluation_id)

    def _update_phase(
        self, name: str, status: str, tool_result: dict, *, reserve_phase: bool
    ) -> None:
        if name == "update_memory" and status != "error":
            if tool_result.get("material_change"):
                self.repeated_searches = 0
                self.force_finish = reserve_phase and any(
                    finding.get("evidence_ids") for finding in self.memory.get("findings", [])
                )
            else:
                self.force_finish = False
        if name in {"search_evidence", "read_evidence", "read_document"}:
            if tool_result.get("new_evidence_ids") or tool_result.get("evidence_ids"):
                self.repeated_searches = 0

    def _context(
        self,
        iteration,
        recent_result,
        *,
        consolidation_recommended=False,
        force_finish=False,
        available_actions=None,
    ):
        findings = self.memory.get("findings", [])
        progress = [
            {
                "id": x.get("id"),
                "statement": x.get("statement"),
                "kind": x.get("kind"),
                "obligation": x.get("obligation"),
                "verification_status": x.get("verification_status"),
                "evidence_count": len(x.get("evidence_ids", [])),
            }
            for x in findings
        ]
        context = {
            "evaluation_id": self.evaluation_id,
            "iteration": iteration,
            "max_iterations": self.manifest["max_iterations"],
            "call": {
                key: self.manifest["call"].get(key)
                for key in ("source", "identifier", "title")
            },
            "call_context": {
                key: self.manifest["call_context"].get(key)
                for key in (
                    "source",
                    "identifier",
                    "topic_id",
                    "parent_call_id",
                    "title",
                    "programme",
                    "alternate_ids",
                    "version",
                )
                if self.manifest["call_context"].get(key) is not None
            },
            "objective": self.manifest["objective"],
            "scope": self.manifest.get("scope", "focused"),
            "memory_progress": {
                "finding_count": len(findings),
                "coverage_status": self.memory.get("coverage_status", "unknown"),
                "recent_findings": progress,
                "pending_questions": [
                    x for x in self.memory.get("pending_questions", [])
                ],
                "contradictions": [
                    x for x in self.memory.get("contradictions", [])
                ],
                "coverage_limitations": [
                    x for x in self.memory.get("coverage_limitations", [])
                ],
            },
            "research_progress": {
                **self.tools.progress_summary(),
                "consecutive_no_progress_actions": self.consecutive_no_progress_actions,
                "termination_reason": self.termination_reason,
                "consolidation_recommended": consolidation_recommended,
                "finish_required_after_memory_update": force_finish,
                "available_actions": available_actions or list(ACTION_NAMES),
                "turn_iteration_budget": {
                    "limit": self.turn_iteration_budget,
                    "used_before_call": self.turn_iterations_used,
                    "remaining_at_call": max(
                        0, self.turn_iteration_budget - self.turn_iterations_used
                    ),
                },
                "instruction": (
                    "La evidencia ya recuperada permite consolidar hallazgos con update_memory; también puedes investigar si queda una cuestión abierta."
                    if consolidation_recommended
                    else "Elige la siguiente acción según la evidencia disponible; cambia de estrategia si no hay progreso."
                ),
            },
            "recent_tool_result": _compact_recent_result(recent_result),
            "context_budget": {
                "window_tokens": self.context_window,
                "generation_reserved_tokens": self.max_tokens,
                "estimated_context_tokens": None,
                "estimated_required_tokens": None,
                "safety_margin_tokens": None,
                "system_prompt_tokens": None,
                "schema_tokens": None,
                "component_estimates": {},
                "policy": "Preflight sobre mensajes, esquema, margen de seguridad y generación reservada; memoria persistida íntegra.",
            },
            "available_tools": {
                "list_documents": {
                    "description": "Consulta una página del inventario como orientación. Recibirás document_id, título, estado y paginación; usa esos IDs para búsquedas focalizadas o lecturas directas. No es necesario completar el inventario antes de buscar y no repitas páginas sin documentos nuevos.",
                    "arguments": {"offset": 0, "limit": "1..30"},
                },
                "search_evidence": {
                    "description": "Busca evidencia en la convocatoria fijada. Opcionalmente limita la recuperación a uno o varios document_id devueltos por list_documents. Si no necesitas filtrar por documentos, omite document_ids; no envíes una lista vacía.",
                    "arguments": {"query": "texto", "top_k": "1..8", "document_ids": ["document_id opcional"]},
                },
                "read_document": {
                    "description": "Lee fragmentos de un documento de la convocatoria por intervalo de páginas o por posición. Devuelve evidencia trazable y señala lo pendiente por paginación o presupuesto de contexto.",
                    "arguments": {"document_id": "ID de list_documents", "page_start": "página opcional", "page_end": "página opcional", "offset": 0, "limit": "1..20"},
                },
                "read_evidence": {
                    "description": "Lee evidencia ya recuperada para interpretarla; no encadenes lecturas sin registrar hallazgos.",
                    "arguments": {"evidence_ids": ["E001"]},
                },
                "expand_evidence": {
                    "description": "Amplía una evidencia solo si hace falta contexto para sustentar un hallazgo.",
                    "arguments": {"evidence_id": "E001"},
                },
                "read_memory": {
                    "description": "Consulta hallazgos seleccionados o una página de la memoria.",
                    "arguments": {"finding_ids": ["F001"], "offset": 0, "limit": 20},
                },
                "update_memory": {
                    "description": "Añade o modifica hallazgos y reemplaza listas de dudas, contradicciones o limitaciones.",
                    "arguments": {
                        "changes": {
                            "findings": [
                                {
                                    "id": "F001 opcional para actualizar",
                                    "statement": "texto",
                                    "kind": "requirement/condition/exception/other",
                                    "obligation": "mandatory/optional/conditional/unknown",
                                    "conditions": ["texto"],
                                    "exceptions": ["texto"],
                                    "evidence_ids": ["E001"],
                                }
                            ],
                            "retire_findings": ["F001"],
                            "pending_questions": ["texto"],
                            "contradictions": ["texto"],
                            "coverage_limitations": ["texto"],
                            "coverage_status": "sufficient/insufficient/unknown",
                        }
                    },
                },
                "finish_evaluation": {
                    "description": "Finaliza citando hallazgos F... respaldados por evidencias E.... Usa status partial si el objetivo queda sin resolver y enumera solo lo sustentado.",
                    "arguments": {
                        "conclusion": "cada frase factual cita F001",
                        "status": "completed/partial",
                    },
                },
            },
        }
        if available_actions is not None:
            context["available_tools"] = {
                name: tool
                for name, tool in context["available_tools"].items()
                if name in available_actions
            }
        return context

    def _execute(self, action):
        name = action["action"]
        args = action["arguments"]
        if name == "list_documents":
            return self.tools.list_documents(**args)
        if name == "search_evidence":
            return self.tools.search_evidence(**args)
        if name == "read_document":
            return self.tools.read_document(**args)
        if name == "read_evidence":
            return self.tools.read_evidence(**args)
        if name == "expand_evidence":
            return self.tools.expand_evidence(**args)
        if name == "read_memory":
            return self.tools.read_memory(**args)
        if name == "update_memory":
            result = self.tools.update_memory(**args)
            self.store.save_memory(self.evaluation_id, self.memory)
            return result
        raise ValueError(f"Herramienta no ejecutable: {name}")

    @staticmethod
    def _action_signature(name, arguments):
        normalized = dict(arguments or {})
        if name == "search_evidence":
            normalized["query"] = " ".join(normalized.get("query", "").casefold().split())
            if normalized.get("document_ids") is not None:
                normalized["document_ids"] = sorted(set(normalized["document_ids"]))
        return (name, json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")))

    @staticmethod
    def _has_material_progress(name, result, status):
        if status == "error":
            return False
        if name == "list_documents":
            return bool(result.get("new_document_ids"))
        if name == "search_evidence":
            return bool(result.get("new_evidence_ids"))
        if name == "read_document":
            return bool(result.get("evidence_ids")) and not result.get("repeated")
        if name == "read_evidence":
            return bool(result.get("evidence")) and not result.get("repeated")
        if name == "expand_evidence":
            return bool(result.get("expanded_evidence"))
        if name == "update_memory":
            return bool(result.get("material_change"))
        return False

    @staticmethod
    def _action_summary(result):
        if "documents" in result and "total" in result:
            return {key: result[key] for key in (
                "documents", "total", "offset", "next_offset", "new_document_ids",
                "inventory_seen_count", "inventory_complete",
            ) if key in result}
        if "selected_chunk_ids" in result:
            return {key: result[key] for key in (
                "document_id", "title", "capture_id", "evidence_ids", "selected_chunk_ids",
                "omitted_chunk_ids", "total_chunks_matching", "offset", "next_offset",
                "pending_chunk_count", "token_estimate", "page_filter_unavailable", "repeated", "message"
            ) if key in result}
        if "evidence" in result:
            return {
                k: result[k]
                for k in (
                    "evidence_ids",
                    "selected_evidence_ids",
                    "omitted_evidence_ids",
                    "document_ids",
                    "new_evidence_ids",
                    "overlap_ratio",
                    "repeated",
                    "candidate_count",
                    "empty_reason",
                    "limitations",
                    "instruction",
                    "message",
                )
                if k in result
            }
        if "expanded_evidence" in result:
            return {
                "evidence_id": result.get("evidence_id"),
                "expanded_evidence_ids": [
                    x["evidence_id"] for x in result["expanded_evidence"]
                ],
            }
        return {k: v for k, v in result.items() if k not in {"memory"}}

    @staticmethod
    def _progress(name, result):
        if name == "list_documents":
            return f"{len(result.get('new_document_ids', []))} documentos nuevos inventariados"
        if name == "read_document":
            return f"{len(result.get('evidence_ids', []))} fragmentos leídos"
        if name == "search_evidence":
            return f"{len(result.get('evidence_ids', []))} evidencias"
        if name == "update_memory":
            return f"{result.get('finding_count', 0)} hallazgos registrados"
        if name == "expand_evidence":
            return f"{len(result.get('expanded_evidence', []))} fragmentos ampliados"
        if name == "read_evidence":
            return (
                "evidencias ya leídas"
                if result.get("repeated")
                else f"{len(result.get('evidence', []))} evidencias leídas"
            )
        return "memoria consultada" if name == "read_memory" else "acción registrada"

    def _record_inference_error(self, iteration, request, preflight, started, exc):
        self.iterations += 1
        elapsed = (time.perf_counter() - started) * 1000
        self.total_latency_ms += elapsed
        message = {"type": type(exc).__name__, "message": str(exc)}
        self.store.append_log(
            self.evaluation_id,
            iteration,
            {
                "iteration": iteration,
                "model": self.model,
                "model_identity": self.model_identity,
                "request": {
                    "system_prompt": SYSTEM_PROMPT,
                    "messages": request.messages,
                    "schema": request.json_schema,
                    "parameters": request.parameters,
                },
                "error": message,
                "latency_ms": elapsed,
                "preflight": preflight,
            },
        )
        self.store.append_action(
            self.evaluation_id,
            {
                "iteration": iteration,
                "action": "model_error",
                "status": "error",
                "error": message,
                "at": _now(),
            },
        )
        recovered = bool(self.memory.get("findings") or self.store.evidences(self.evaluation_id))
        self._record_terminal(
            "partial" if recovered else "interrupted",
            f"Error operativo del proveedor: {message['type']}: {message['message']}",
        )
        print(
            f"[{iteration}/{self.manifest['max_iterations']}] proveedor · error · {message['type']}"
        )

    def _record_terminal(
        self, status, conclusion, reason=None, *, technical_status=None
    ):
        evidence = {
            item["evidence_id"]: item
            for item in self.store.evidences(self.evaluation_id)
        }
        findings = []
        for item in self.memory.get("findings", []):
            evidence_ids = list(dict.fromkeys(item.get("evidence_ids", [])))
            valid_evidence_ids = [eid for eid in evidence_ids if eid in evidence]
            invalid_evidence_ids = [eid for eid in evidence_ids if eid not in evidence]
            refs = [
                {
                    "evidence_id": eid,
                    "document_references": evidence.get(eid, {}).get(
                        "document_references", []
                    ),
                    "locator": evidence.get(eid, {}).get("locator", {}),
                    "page_start": evidence.get(eid, {}).get("page_start"),
                    "page_end": evidence.get(eid, {}).get("page_end"),
                }
                for eid in valid_evidence_ids
            ]
            findings.append(
                {
                    **item,
                    "valid_evidence_ids": valid_evidence_ids,
                    "invalid_evidence_ids": invalid_evidence_ids,
                    "references": refs,
                    "grounding_status": "traceable" if refs else "unverified",
                }
            )
        original_conclusion = str(conclusion or "").strip()
        valid_findings = {
            item["id"]: item for item in findings if item.get("valid_evidence_ids")
        }
        blocks = [
            block.strip()
            for block in re.split(r"\n\s*\n", original_conclusion)
            if block.strip()
        ]
        grounding_issues = []
        for index, block in enumerate(blocks, 1):
            cited = set(re.findall(r"\bF\d{3,}\b", block))
            unknown = sorted(cited - set(valid_findings))
            if unknown:
                grounding_issues.append(
                    {"block": index, "type": "invalid_or_untraceable_finding_reference", "references": unknown}
                )
            if not cited:
                grounding_issues.append(
                    {"block": index, "type": "no_explicit_finding_reference", "references": []}
                )
        for finding in findings:
            if finding["invalid_evidence_ids"]:
                grounding_issues.append(
                    {
                        "finding_id": finding.get("id"),
                        "type": "missing_persisted_evidence",
                        "evidence_ids": finding["invalid_evidence_ids"],
                    }
                )
        presented_conclusion = original_conclusion
        if not presented_conclusion:
            available = [
                f"{item.get('id')}: {item.get('statement')}"
                for item in findings
                if item.get("valid_evidence_ids") and item.get("statement")
            ]
            if available:
                presented_conclusion = (
                    "No se pudo obtener una síntesis final del investigador. Hallazgos registrados: "
                    + " ".join(available)
                )
            elif evidence:
                presented_conclusion = (
                    "No se pudo obtener una síntesis final. Se recuperaron evidencias documentales "
                    "persistidas, pero no se registraron hallazgos que las interpreten."
                )
            else:
                presented_conclusion = "No se recuperaron hallazgos ni evidencias documentales utilizables."
        if grounding_issues:
            issue_note = (
                "Algunos bloques o referencias no se pudieron vincular a hallazgos y evidencias persistidos; "
                "esas afirmaciones quedan sin verificar. La conclusión original se conserva íntegra."
            )
            presented_conclusion += "\n\n" + issue_note
        if status in {"completed", "partial"}:
            if grounding_issues:
                status = "partial"
            if status == "completed" and (
                self.memory.get("pending_questions")
                or self.memory.get("contradictions")
                or (
                    self.manifest.get("scope") == "eligibility"
                    and self.memory.get("coverage_status") != "sufficient"
                )
            ):
                status = "partial"
        limitation_notes = []
        if self.memory.get("pending_questions"):
            limitation_notes.append("Cuestiones pendientes: " + "; ".join(self.memory["pending_questions"]))
        if self.memory.get("contradictions"):
            limitation_notes.append("Contradicciones pendientes: " + "; ".join(self.memory["contradictions"]))
        if self.memory.get("coverage_limitations"):
            limitation_notes.append("Limitaciones documentales: " + "; ".join(self.memory["coverage_limitations"]))
        if status == "partial" and limitation_notes:
            presented_conclusion += "\n\n" + "\n".join(limitation_notes)
        reason = reason or status
        technical_status = technical_status or (
            "error" if status in {"failed", "interrupted"} else "completed"
        )
        self.manifest.update(
            status=status,
            updated_at=_now(),
            iterations=self.iterations,
            termination_reason=reason,
        )
        result = {
            "evaluation_id": self.evaluation_id,
            "call": self.manifest["call"],
            "objective": self.manifest["objective"],
            "scope": self.manifest.get("scope", "focused"),
            "model": self.manifest["model"],
            "status": status,
            "conclusion": presented_conclusion,
            "original_conclusion": original_conclusion,
            "presented_conclusion": presented_conclusion,
            "grounding_status": "issues_detected" if grounding_issues else "no_syntactic_issues_detected",
            "grounding_issues": grounding_issues,
            "technical_status": technical_status,
            "completion_status": "partial" if status == "partial" else "complete",
            "findings": findings,
            "coverage_status": self.memory.get("coverage_status", "unknown"),
            "pending_questions": self.memory.get("pending_questions", []),
            "contradictions": self.memory.get("contradictions", []),
            "coverage_limitations": self.memory.get("coverage_limitations", []),
            "termination_reason": reason,
            "termination_detail": reason if technical_status != "completed" else None,
            "evidence_ids": list(evidence),
            "metrics": {
                "iterations": self.iterations,
                "searches": sum(
                    x.get("action") == "search_evidence"
                    and x.get("status") == "completed"
                    for x in self.store.actions(self.evaluation_id)
                ),
                "repeated_searches": sum(
                    x.get("action") == "search_evidence"
                    and x.get("status") == "repeated"
                    for x in self.store.actions(self.evaluation_id)
                ),
                "input_tokens": self.total_tokens_in,
                "output_tokens": self.total_tokens_out,
                "latency_ms": round(self.total_latency_ms, 2),
            },
            "updated_at": _now(),
        }
        self.store.save_result(self.evaluation_id, result)
        self.store.save_manifest(self.evaluation_id, self.manifest)
        return result


def _now():
    return datetime.now(timezone.utc).isoformat()


def _budget_conclusion(findings):
    if not findings:
        return None
    references = ", ".join(item["id"] for item in findings if item.get("evidence_ids"))
    if not references:
        return None
    return (
        "La investigación queda parcial por agotamiento del presupuesto; "
        f"se conservan los hallazgos sustentados {references}."
    )


def _unique(values):
    return list(dict.fromkeys(x for x in values if isinstance(x, str) and x.strip()))


def _short(value, limit):
    text = str(value or "")
    return (
        text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " [recortado]"
    )


def _compact_recent_result(value):
    """Proyecta resultados de herramientas a datos útiles para el siguiente paso LLM."""
    if not isinstance(value, dict):
        return value
    result = {
        key: value[key]
        for key in (
            "action_blocked",
            "arguments",
            "available_alternatives",
            "query",
            "evidence_ids",
            "new_evidence_ids",
            "overlap_ratio",
            "repeated",
            "candidate_count",
            "empty_reason",
            "limitations",
            "instruction",
            "evidence_id",
            "finding_count",
            "error",
            "message",
            "tool_error",
            "instruction",
        )
        if key in value
    }
    if "documents" in value and "total" in value:
        result["document_inventory"] = {
            key: value[key]
            for key in (
                "total", "offset", "next_offset", "new_document_ids",
                "inventory_seen_count", "inventory_complete",
            )
            if key in value
        }
        result["documents"] = [
            {
                key: item.get(key)
                for key in (
                    "document_id", "title", "type", "role", "chunk_count",
                    "page_start", "page_end", "processing_status",
                )
                if item.get(key) is not None
            }
            for item in value.get("documents", [])[:12]
            if isinstance(item, dict)
        ]
    for collection in ("evidence", "expanded_evidence"):
        rows = value.get(collection)
        if not isinstance(rows, list):
            continue
        compact = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            row = {
                key: item[key]
                for key in ("evidence_id", "page_start", "page_end")
                if item.get(key) is not None
            }
            row["text"] = item.get("text") or item.get("context_text") or ""
            locator = item.get("locator")
            if isinstance(locator, dict):
                row["locator"] = {
                    key: locator[key]
                    for key in ("page_start", "page_end", "section", "label")
                    if locator.get(key) is not None
                }
            docs = item.get("document_references") or []
            row["document_references"] = (
                [
                    {
                        key: doc[key]
                        for key in (
                            "source",
                            "source_id",
                            "reference",
                            "file_name",
                            "document_label",
                        )
                        if doc.get(key)
                    }
                    for doc in docs[:2]
                    if isinstance(doc, dict)
                ]
                if isinstance(docs, list)
                else []
            )
            compact.append(row)
        result[collection] = compact
        if len(rows) > len(compact):
            result["omitted_" + collection] = len(rows) - len(compact)
            result["omitted_" + collection + "_ids"] = [
                x.get("evidence_id") for x in rows[len(compact):]
                if isinstance(x, dict) and x.get("evidence_id")
            ]
    if "evidence_ids" in result:
        result["evidence_ids"] = result["evidence_ids"]
    return result


def _shrink_recent_result(value):
    if not isinstance(value, dict):
        return False
    for key in (
        "text",
        "query",
        "empty_reason",
        "limitations",
        "error",
        "message",
        "instruction",
    ):
        text = value.get(key)
    for collection in ("evidence", "expanded_evidence"):
        rows = value.get(collection)
        if isinstance(rows, list) and rows:
            removed = rows.pop()
            value["omitted_" + collection] = value.get("omitted_" + collection, 0) + 1
            if isinstance(removed, dict) and removed.get("evidence_id"):
                value.setdefault("omitted_" + collection + "_ids", []).append(removed["evidence_id"])
            return True
    for item in value.values():
        if isinstance(item, dict) and _shrink_recent_result(item):
            return True
        if isinstance(item, list):
            for child in item:
                if isinstance(child, dict) and _shrink_recent_result(child):
                    return True
    return False


def _preflight_reason(check, components):
    used = (
        check["effective_input_tokens_estimated"]
        + check["safety_margin_tokens"]
        + check["generation_reserved_tokens"]
    )
    largest = ", ".join(
        f"{key}={value}"
        for key, value in sorted(
            components.items(), key=lambda item: item[1], reverse=True
        )[:4]
    )
    return (
        f"Preflight rechazado: entrada {check['effective_input_tokens_estimated']} + margen "
        f"{check['safety_margin_tokens']} + generación reservada {check['generation_reserved_tokens']} "
        f"= {used} tokens, ventana {check['context_requested']}. Componentes mayores: {largest}."
    )
