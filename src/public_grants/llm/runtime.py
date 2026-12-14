"""Selección explícita de proveedores y trazabilidad conforme a application.yaml."""

from __future__ import annotations

import json
import time
import uuid

import httpx

from ..llm import CodexCLIProvider, GenerationRequest, OllamaProvider
from ..persistence.models import ModelConfiguration, ModelInference


class ModelRuntime:
    ROLE_TO_CONFIG = {
        "classification": "classification",
        "orchestration": "orchestration",
        "investigation": "investigation",
        "verification": "verification",
        "compliance": "compliance",
    }

    def __init__(
        self,
        config,
        sessions,
        *,
        ollama_factory=OllamaProvider,
        codex_factory=CodexCLIProvider,
    ):
        self.config = config
        self.sessions = sessions
        self.ollama_factory = ollama_factory
        self.codex_factory = codex_factory

    def select(self, role):
        if role not in self.ROLE_TO_CONFIG:
            raise ValueError(f"Rol de modelo desconocido: {role}")
        purpose = self.ROLE_TO_CONFIG[role]
        model = getattr(self.config.models, purpose)
        limits = self.config.inference.per_role.get(role, {})
        spec = {
            "role": role,
            "context_tokens": limits.get(
                "context_tokens", self.config.inference.context_tokens
            ),
            "max_output_tokens": limits.get(
                "max_output_tokens", self.config.inference.max_output_tokens
            ),
            "timeout_seconds": self.config.inference.timeout_seconds,
        }
        fingerprint = json.dumps(spec, sort_keys=True, separators=(",", ":"))
        config_id = f"{role}-{__import__('hashlib').sha256((model + fingerprint).encode()).hexdigest()[:24]}"
        with self.sessions.begin() as s:
            row = s.get(ModelConfiguration, config_id)
            if row is None:
                # La selección viene del rol explícito de application.yaml, no de la creación más reciente.
                row = ModelConfiguration(
                    id=config_id,
                    purpose=role,
                    model=model,
                    config=spec,
                    prompt_version=None,
                    contract_version=None,
                    active=True,
                )
                s.add(row)
            for other in (
                s.query(ModelConfiguration)
                .filter(
                    ModelConfiguration.purpose == role,
                    ModelConfiguration.active.is_(True),
                )
                .all()
            ):
                if other.id != config_id:
                    other.active = False
        return {"id": config_id, "purpose": role, "model": model, "limits": spec}

    def provider(self, role):
        selected = self.select(role)
        name = selected["model"]
        provider = self.provider_for_model(name)
        return provider, selected

    def provider_for_model(self, model, *, reasoning_effort=None):
        """Construye un proveedor sin seleccionar ni activar una configuración de rol."""
        if model.startswith("gpt-") or model == "luna":
            options = {"model": model}
            if reasoning_effort is not None:
                options["reasoning_effort"] = reasoning_effort
            return self.codex_factory(**options)
        return self.ollama_factory()

    def prepare_model(
        self, provider, model, *, context_tokens, timeout_seconds=None
    ):
        """Preparación común de proveedor local; no modifica configuraciones guardadas."""
        if not isinstance(provider, OllamaProvider):
            return {
                "provider": type(provider).__name__,
                "model": model,
                "prepared": True,
            }
        timeout = timeout_seconds or provider.timeout_seconds
        known = provider.list_models()
        if not any(x.get("name") == model or x.get("model") == model for x in known):
            raise RuntimeError(
                f"El modelo {model} no está instalado localmente; no se descargará automáticamente."
            )
        provider.unload_other_models(model)
        status = provider._loaded_model_status(model)
        if (
            not status
            or status.get("processor") != "100% GPU"
            or status.get("context_length") != context_tokens
        ):
            if status:
                provider.unload(model)
            response = httpx.post(
                f"{provider.base_url}/api/generate",
                json={
                    "model": model,
                    "prompt": "",
                    "stream": False,
                    "keep_alive": "5m",
                    "options": {"num_predict": 0, "num_ctx": context_tokens},
                },
                timeout=timeout,
            )
            response.raise_for_status()
            status = provider._loaded_model_status(model)
        if not status or status.get("processor") != "100% GPU":
            raise RuntimeError(
                f"Ollama no confirma GPU íntegra para {model}; no se iniciará la inferencia: {status!r}."
            )
        if status.get("context_length") != context_tokens:
            raise RuntimeError(
                f"Ollama confirma contexto {status.get('context_length')}, requerido {context_tokens}."
            )
        return status

    def prepare(self, role, *, context_tokens=None):
        """Carga un modelo Ollama local y verifica VRAM/contexto antes de usarlo."""
        provider, selected = self.provider(role)
        name = selected["model"]
        limits = selected["limits"]
        context_tokens = context_tokens or limits["context_tokens"]
        return self.prepare_model(
            provider,
            name,
            context_tokens=context_tokens,
            timeout_seconds=limits["timeout_seconds"],
        )

    def role_provider(self, role, *, conversation_id=None, turn_id=None, record=True):
        runtime = self
        provider, selected = self.provider(role)

        class BoundProvider:
            model = selected["model"]
            model_identity = {"model": selected["model"]}
            model_service_traced = True
            trace_context = {}

            def set_trace_context(self, **value):
                self.trace_context = dict(value)

            def generate(self, request):
                return runtime.generate(
                    role,
                    request,
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    prompt_version=request.prompt_id,
                    contract_version=request.prompt_id,
                    record=record,
                    trace_context=self.trace_context,
                )

        return BoundProvider(), selected

    def generate(
        self,
        role,
        request,
        *,
        conversation_id=None,
        turn_id=None,
        prompt_version=None,
        contract_version=None,
        record=True,
        trace_context=None,
    ):
        provider, selected = self.provider(role)
        limits = selected["limits"]
        model = selected["model"]
        started = time.perf_counter()
        context = request.context_window or limits["context_tokens"]
        output = request.max_tokens or limits["max_output_tokens"]
        preflight = None
        try:
            if request.model != model:
                raise ValueError(
                    f"El modelo solicitado {request.model} no coincide con {role} configurado ({model})."
                )
            if context <= output:
                raise ValueError(
                    "La reserva de salida debe ser inferior al contexto activo."
                )
            bounded = GenerationRequest(
                model=model,
                messages=request.messages,
                json_schema=request.json_schema,
                parameters=request.parameters,
                prompt_id=request.prompt_id,
                timeout_seconds=limits["timeout_seconds"],
                context_window=context,
                seed=request.seed,
                max_tokens=output,
            )
            from ..llm import generation_preflight

            preflight = generation_preflight(bounded)
            if not preflight["fits"]:
                raise ValueError(
                    f"Preflight de contexto fallido: {preflight['message_tokens_estimated']} tokens estimados."
                )
            self.prepare(role, context_tokens=context)
            result = provider.generate(bounded)
            status = "failed" if result.error else "complete"
            error = result.error
        except Exception as exc:
            result = None
            status = "failed"
            error = {"type": type(exc).__name__, "message": str(exc)}
        latency = (time.perf_counter() - started) * 1000
        effective = result.effective_model if result else {}
        if isinstance(effective, dict):
            effective = effective.get("name") or effective.get("model")
        if record:
            with self.sessions.begin() as s:
                attempt = {
                    "prompt_version": prompt_version,
                    "contract_version": contract_version,
                    "prompt_id": request.prompt_id,
                    "selected_context": context,
                    "selected_output": output,
                    "configured_context": limits["context_tokens"],
                    "configured_output": limits["max_output_tokens"],
                    "provider": type(provider).__name__,
                    "effective_prompt": request.messages,
                    "preflight": preflight,
                    "trace_context": trace_context or {},
                    "preflight_or_prepare_error": error if result is None else None,
                }
                if result is not None:
                    attempt.update(
                        effective_model=result.effective_model,
                        effective_parameters=result.effective_parameters,
                        effective_schema=result.effective_schema,
                        response=result.response,
                        transport_response=result.transport_response,
                        restoration_error=result.restoration_error,
                        finish_reason=result.finish_reason,
                        reasoning_tokens=result.reasoning_tokens,
                        cached_input_tokens=result.cached_input_tokens,
                        cache_write_input_tokens=result.cache_write_input_tokens,
                    )
                s.add(
                    ModelInference(
                        id=str(uuid.uuid4()),
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        configuration_id=selected["id"],
                        requested_model=model,
                        effective_model=effective,
                        tokens_input=result.input_tokens if result else None,
                        tokens_output=result.output_tokens if result else None,
                        latency_ms=result.total_ms if result else latency,
                        status=status,
                        error=json.dumps(error, ensure_ascii=False) if error else None,
                        attempts=[attempt],
                    )
                )
        if result is None:
            from ..llm import GenerationResult

            return GenerationResult(
                response="",
                provider=type(provider).__name__,
                requested_model=model,
                error=error,
                total_ms=latency,
            )
        return result
