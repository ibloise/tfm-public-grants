"""Conversaciones persistentes sobre la base unificada."""

from __future__ import annotations

import uuid

from .controller import ChatController
from .store import ConversationStore
from .tools import ConversationTools


def run_turn(
    *,
    knowledge,
    conversation_id,
    message=None,
    provider=None,
    model=None,
    investigator_provider=None,
    verifier_provider=None,
    compliance_provider=None,
    model_service=None,
    max_iterations=10,
    context_window=None,
    max_tokens=None,
    retry_turn_id=None,
    on_event=None,
):
    """Inicia un turno o reintenta un intento incompleto conservando su mensaje."""
    store = ConversationStore(
        knowledge.sessions, model_service_traced=model_service is not None
    )
    if conversation_id is None:
        if retry_turn_id:
            raise ValueError("retry_turn_id requiere conversation_id.")
        state = store.create()
        conversation_id = state["conversation_id"]
    with store.lock(conversation_id):
        data = store.load(conversation_id)
        turn_id = str(uuid.uuid4())
        store.active_turn_id = turn_id
        if model_service is not None:
            provider, selected = model_service.role_provider(
                "orchestration", conversation_id=conversation_id, turn_id=turn_id
            )
            model = selected["model"]
            investigator_provider, _ = model_service.role_provider(
                "investigation", conversation_id=conversation_id, turn_id=turn_id
            )
            verifier_provider, _ = model_service.role_provider(
                "verification", conversation_id=conversation_id, turn_id=turn_id
            )
            compliance_provider, _ = model_service.role_provider(
                "compliance", conversation_id=conversation_id, turn_id=turn_id
            )
        if any(
            value is None
            for value in (
                provider,
                model,
                investigator_provider,
                verifier_provider,
                compliance_provider,
            )
        ):
            raise ValueError(
                "Proporcione los proveedores requeridos o model_service centralizado."
            )
        if retry_turn_id:
            prior = next(
                (x for x in data.get("turns", []) if x.get("turn_id") == retry_turn_id),
                None,
            )
            if prior is None:
                raise KeyError(f"No existe el turno {retry_turn_id}.")
            if prior.get("status") not in {
                "failed",
                "interrupted",
                "partial",
                "running",
            }:
                raise ValueError(
                    f"El turno {retry_turn_id} no está en un estado reintentable: {prior.get('status')}."
                )
            prior_root = (
                prior.get("logical_turn_id")
                or prior.get("retry_of_turn_id")
                or prior["turn_id"]
            )
            if any(
                (x.get("logical_turn_id") or x.get("retry_of_turn_id") or x["turn_id"])
                == prior_root
                and x.get("status") == "completed"
                for x in data.get("turns", [])
            ):
                raise ValueError(
                    "Este turno ya tiene un intento completado y no debe duplicarse."
                )
            message_id = prior["user_message_id"]
            original = next(
                (
                    x
                    for x in data.get("messages", [])
                    if x.get("message_id") == message_id and x.get("role") == "user"
                ),
                None,
            )
            if original is None:
                raise RuntimeError("No se encuentra el mensaje original del turno.")
            if message is not None and message != original.get("content"):
                raise ValueError("El reintento debe usar el mensaje original.")
            message = original["content"]
            root = prior_root
            attempts = [
                x.get("attempt", 1)
                for x in data.get("turns", [])
                if x.get("logical_turn_id") == root
            ]
            data["turns"].append(
                {
                    "turn_id": turn_id,
                    "user_message_id": message_id,
                    "status": "pending",
                    "attempt": max(attempts, default=1) + 1,
                    "retry_of_turn_id": retry_turn_id,
                    "logical_turn_id": root,
                    "reused_operations": [],
                }
            )
        else:
            if not isinstance(message, str) or not message.strip():
                raise ValueError("message no puede estar vacío.")
            message_id = None
            data["turns"].append(
                {
                    "turn_id": turn_id,
                    "user_message_id": "pending",
                    "status": "pending",
                    "attempt": 1,
                    "retry_of_turn_id": None,
                    "logical_turn_id": turn_id,
                    "reused_operations": [],
                }
            )
            store.save(conversation_id, data)
            user = store.append_message(
                conversation_id, "user", message, turn_id=turn_id
            )
            message_id = user["message_id"]
            data = store.load(conversation_id)
            data["turns"][-1]["user_message_id"] = message_id
            store.save(conversation_id, data)
        store.save(conversation_id, data)
        app = knowledge.config
        role_limits = app.inference.per_role.get("orchestration", {})
        effective_context = context_window or role_limits.get(
            "context_tokens", app.inference.context_tokens
        )
        effective_output = max_tokens or role_limits.get(
            "max_output_tokens", app.inference.max_output_tokens
        )
        if effective_output >= effective_context:
            raise ValueError(
                "La reserva de salida debe ser inferior al contexto operativo."
            )
        data = store.load(conversation_id)
        data["turns"][-1]["inference_limits"] = {
            "context_tokens": effective_context,
            "max_output_tokens": effective_output,
            "source": "explicit_override"
            if context_window or max_tokens
            else "application.yaml",
        }
        store.save(conversation_id, data)
        tools = ConversationTools(
            knowledge=knowledge,
            store=store,
            conversation_id=conversation_id,
            investigator_provider=investigator_provider,
            verifier_provider=verifier_provider,
            compliance_provider=compliance_provider,
            on_event=on_event,
        )
        controller = ChatController(
            store=store,
            conversation_id=conversation_id,
            provider=provider,
            model=model,
            model_identity=getattr(provider, "model_identity", {"model": model}),
            tools=tools,
            context_window=effective_context,
            max_tokens=effective_output,
            max_iterations=max_iterations,
            turn_id=turn_id,
        )
        return controller.run(message, message_id)
