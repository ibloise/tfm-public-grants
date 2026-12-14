"""Proveedores de generación desacoplados del flujo de extracción."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx


@dataclass(frozen=True)
class GenerationRequest:
    model: str
    messages: list[dict[str, str]]
    json_schema: dict[str, Any] | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    prompt_id: str | None = None
    timeout_seconds: float = 120.0
    context_window: int | None = None
    seed: int | None = None
    max_tokens: int | None = None


@dataclass
class GenerationResult:
    response: str
    provider: str
    requested_model: str
    transport_response: str | None = None
    restoration_error: dict[str, Any] | None = None
    effective_model: dict[str, Any] = field(default_factory=dict)
    effective_parameters: dict[str, Any] = field(default_factory=dict)
    effective_schema: dict[str, Any] | None = None
    finish_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_input_tokens: int | None = None
    load_ms: float | None = None
    prompt_eval_ms: float | None = None
    generation_ms: float | None = None
    total_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)
    error: dict[str, Any] | None = None


class LLMProvider(Protocol):
    def generate(
        self, request: GenerationRequest | dict[str, Any]
    ) -> GenerationResult: ...


class SchemaRestorationError(ValueError):
    def __init__(self, path: str, message: str):
        super().__init__(message)
        self.path = path


def generation_preflight(
    request: GenerationRequest, *, safety_margin: int | None = None, safety_factor: float = 1.0
) -> dict[str, Any]:
    """Estimación conservadora compartida; no es tokenización exacta del modelo."""
    from ..documents.tokens import TokenEstimator

    estimator = TokenEstimator()
    if not isinstance(safety_factor, (int, float)) or safety_factor < 1:
        raise ValueError("safety_factor debe ser un número mayor o igual que 1.")
    if safety_margin is not None and safety_margin < 0:
        raise ValueError("safety_margin debe ser no negativo.")
    messages = sum(
        estimator.count(str(message.get("content", ""))) for message in request.messages
    )
    schema = (
        estimator.count(json.dumps(request.json_schema, ensure_ascii=False))
        if request.json_schema
        else 0
    )
    effective_input = messages + schema
    corrected_input = math.ceil(effective_input * safety_factor)
    # Sin override conserva la reserva dinámica histórica para otros roles.
    margin = max(512, (effective_input + 4) // 5) if safety_margin is None else safety_margin
    context = request.context_window
    fits = (
        context is None
        or corrected_input + margin + (request.max_tokens or 0) <= context
    )
    return {
        "fits": fits,
        "context_requested": context,
        "context_effective": None,
        "message_tokens_estimated": messages,
        "schema_tokens_estimated_separately": schema,
        "effective_input_tokens_estimated": effective_input,
        "safety_factor": float(safety_factor),
        "corrected_input_tokens_estimated": corrected_input,
        "safety_margin_tokens": margin,
        "generation_reserved_tokens": request.max_tokens or 0,
        "estimator": estimator.version,
        "estimation_strategy_version": "estimated-input-scale-v1",
        "exact_tokenization": False,
    }


def _request(value):
    return value if isinstance(value, GenerationRequest) else GenerationRequest(**value)


class OllamaProvider:
    def __init__(self, base_url="http://127.0.0.1:11434", *, timeout_seconds=120.0):
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._identity_cache: dict[tuple[str, str | None], dict[str, Any]] = {}

    def list_models(self):
        response = httpx.get(f"{self.base_url}/api/tags", timeout=self.timeout_seconds)
        response.raise_for_status()
        return response.json().get("models", [])

    def model_info(self, name):
        response = httpx.post(
            f"{self.base_url}/api/show",
            json={"name": name},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def _loaded_model_status(self, name):
        response = httpx.get(f"{self.base_url}/api/ps", timeout=self.timeout_seconds)
        response.raise_for_status()
        models = response.json().get("models", [])
        model = next(
            (
                item
                for item in models
                if item.get("name") == name or item.get("model") == name
            ),
            None,
        )
        if not model:
            return None
        size, size_vram = model.get("size"), model.get("size_vram")
        if isinstance(size, int) and size > 0 and isinstance(size_vram, int):
            fraction = size_vram / size
            processor = (
                "100% GPU"
                if fraction >= 0.999
                else "partial GPU"
                if fraction > 0
                else "CPU"
            )
            method = "ollama_api_ps_size_vram_over_size"
        else:
            processor, method = "unknown", "ollama_api_ps_insufficient_memory_fields"
        return {
            "processor": processor,
            "method": method,
            "size": size,
            "size_vram": size_vram,
            "digest": model.get("digest"),
            "name": model.get("name") or model.get("model"),
            "context_length": model.get("context_length"),
            "runner": model.get("runner"),
        }

    def loaded_models(self):
        response = httpx.get(f"{self.base_url}/api/ps", timeout=self.timeout_seconds)
        response.raise_for_status()
        return response.json().get("models", [])

    def unload(self, name):
        """Descarga un modelo Ollama sin generar contenido y confirma su salida de /api/ps."""
        response = httpx.post(
            f"{self.base_url}/api/generate",
            json={
                "model": name,
                "prompt": "",
                "stream": False,
                "keep_alive": 0,
                "options": {"num_predict": 0},
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        remaining = self.loaded_models()
        if any(x.get("name") == name or x.get("model") == name for x in remaining):
            raise RuntimeError(f"Ollama no confirmó la descarga de {name}.")

    def unload_other_models(self, keep_model):
        """Libera modelos residentes incompatibles antes de cambiar de etapa."""
        models = self.loaded_models()
        for item in models:
            name = item.get("name") or item.get("model")
            if name and name != keep_model:
                self.unload(name)
        remaining = self.loaded_models()
        unexpected = [
            x.get("name") or x.get("model")
            for x in remaining
            if (x.get("name") or x.get("model")) != keep_model
        ]
        if unexpected:
            raise RuntimeError(
                f"Permanecen modelos incompatibles en Ollama: {unexpected}"
            )

    def generate(self, request):
        request = _request(request)
        started = time.perf_counter()
        options = dict(request.parameters)
        think = options.pop("think", None)
        if request.seed is not None:
            options["seed"] = request.seed
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        if request.context_window is not None:
            options["num_ctx"] = request.context_window
        try:
            gpu_before = self._loaded_model_status(request.model)
        except (httpx.HTTPError, ValueError) as exc:
            return GenerationResult(
                response="",
                provider="ollama",
                requested_model=request.model,
                total_ms=(time.perf_counter() - started) * 1000,
                error={"type": "gpu_check_failed", "message": str(exc)},
            )
        processor = gpu_before.get("processor") if gpu_before else None
        loaded_context = gpu_before.get("context_length") if gpu_before else None
        if processor != "100% GPU":
            return GenerationResult(
                response="",
                provider="ollama",
                requested_model=request.model,
                total_ms=(time.perf_counter() - started) * 1000,
                effective_model={"gpu_check": gpu_before or {}},
                error={
                    "type": "gpu_not_confirmed",
                    "message": f"Se exige GPU íntegra; estado observado={processor!r}, datos={gpu_before!r}. "
                    "La inferencia no se ha enviado.",
                },
            )
        if (
            request.context_window is not None
            and loaded_context != request.context_window
        ):
            return GenerationResult(
                response="",
                provider="ollama",
                requested_model=request.model,
                total_ms=(time.perf_counter() - started) * 1000,
                error={
                    "type": "gpu_context_mismatch",
                    "message": f"El modelo está cargado con contexto {loaded_context}, pero la tarea solicita "
                    f"{request.context_window}; cárguelo con el contexto solicitado antes de inferir.",
                },
            )
        body = {
            "model": request.model,
            "messages": request.messages,
            "stream": False,
            "options": options,
        }
        if think is not None:
            body["think"] = think
        if request.json_schema:
            body["format"] = request.json_schema
        schema_fingerprint = (
            hashlib.sha256(
                json.dumps(
                    request.json_schema,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            if request.json_schema
            else None
        )
        try:
            response = httpx.post(
                f"{self.base_url}/api/chat",
                json=body,
                timeout=request.timeout_seconds or self.timeout_seconds,
            )
            response.raise_for_status()
            data = response.json()
            gpu_after = self._loaded_model_status(request.model)
            if not gpu_after or gpu_after.get("processor") != "100% GPU":
                return GenerationResult(
                    response=data.get("message", {}).get("content", ""),
                    provider="ollama",
                    requested_model=request.model,
                    effective_model={
                        "name": data.get("model"),
                        "gpu_before": gpu_before,
                        "gpu_after": gpu_after or {},
                    },
                    effective_parameters={
                        **options,
                        "format": "json_schema" if request.json_schema else None,
                        "schema_sha256": schema_fingerprint,
                    },
                    effective_schema=request.json_schema,
                    finish_reason=data.get("done_reason"),
                    input_tokens=data.get("prompt_eval_count"),
                    output_tokens=data.get("eval_count"),
                    total_ms=(time.perf_counter() - started) * 1000,
                    error={
                        "type": "gpu_postcheck_failed",
                        "message": "La inferencia finalizó, pero Ollama no confirma GPU íntegra al terminar.",
                    },
                )
            if (
                request.context_window is not None
                and gpu_after.get("context_length") != request.context_window
            ):
                return GenerationResult(
                    response=data.get("message", {}).get("content", ""),
                    provider="ollama",
                    requested_model=request.model,
                    effective_model={
                        "name": data.get("model"),
                        "gpu_before": gpu_before,
                        "gpu_after": gpu_after,
                    },
                    effective_parameters={
                        **options,
                        "format": "json_schema" if request.json_schema else None,
                        "schema_sha256": schema_fingerprint,
                    },
                    finish_reason=data.get("done_reason"),
                    effective_schema=request.json_schema,
                    input_tokens=data.get("prompt_eval_count"),
                    output_tokens=data.get("eval_count"),
                    total_ms=(time.perf_counter() - started) * 1000,
                    error={
                        "type": "gpu_context_postcheck_failed",
                        "message": "El contexto efectivo posterior no coincide con el solicitado.",
                    },
                )
            timings = {
                name: data.get(name)
                for name in ("load_duration", "prompt_eval_duration", "eval_duration")
            }
            to_ms = (
                lambda value: value / 1_000_000
                if isinstance(value, (int, float))
                else None
            )
            return GenerationResult(
                response=data.get("message", {}).get("content", ""),
                provider="ollama",
                requested_model=request.model,
                effective_model={
                    "name": data.get("model"),
                    **self._model_identity(data.get("model")),
                    "gpu_execution": gpu_after,
                },
                effective_parameters={
                    **options,
                    **({"think": think} if think is not None else {}),
                    "format": "json_schema" if request.json_schema else None,
                    "schema_sha256": schema_fingerprint,
                },
                effective_schema=request.json_schema,
                finish_reason=data.get("done_reason"),
                input_tokens=data.get("prompt_eval_count"),
                output_tokens=data.get("eval_count"),
                load_ms=to_ms(timings["load_duration"]),
                prompt_eval_ms=to_ms(timings["prompt_eval_duration"]),
                generation_ms=to_ms(timings["eval_duration"]),
                total_ms=(time.perf_counter() - started) * 1000,
                warnings=[]
                if data.get("done", True)
                else ["La respuesta Ollama no indica finalización normal"],
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            return GenerationResult(
                response="",
                provider="ollama",
                requested_model=request.model,
                effective_parameters={
                    **options,
                    **({"think": think} if think is not None else {}),
                    "format": "json_schema" if request.json_schema else None,
                    "schema_sha256": schema_fingerprint,
                },
                effective_schema=request.json_schema,
                total_ms=(time.perf_counter() - started) * 1000,
                error={"type": type(exc).__name__, "message": str(exc)},
            )

    def _model_identity(self, actual_name):
        if not actual_name:
            return {}
        try:
            info = self.model_info(actual_name)
            details = info.get("details", {})
            tags = self.list_models()
            tag = next((item for item in tags if item.get("name") == actual_name), {})
            digest = tag.get("digest") or info.get("digest")
            cache_key = (actual_name, digest)
            if cache_key in self._identity_cache:
                return self._identity_cache[cache_key]
            identity = {
                "digest": tag.get("digest") or info.get("digest"),
                "family": details.get("family"),
                "families": details.get("families"),
                "parameter_size": details.get("parameter_size"),
                "quantization": details.get("quantization_level"),
                "context_length": info.get("model_info", {}).get(
                    "llama.context_length"
                ),
                "provider_version": httpx.get(f"{self.base_url}/api/version", timeout=3)
                .json()
                .get("version"),
            }
            self._identity_cache[cache_key] = identity
            return identity
        except Exception as exc:
            return {"identity_warning": str(exc)}


class CodexCLIProvider:
    """Proveedor aislado para Codex CLI; no habilita búsqueda ni herramientas."""

    ADAPTER_VERSION = "codex-json-schema-v3"

    def __init__(
        self,
        model="gpt-6-luna",
        *,
        timeout_seconds=300.0,
        codex_command=None,
        bwrap_command=None,
        reasoning_effort="medium",
    ):
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.codex_command = codex_command or shutil.which("codex")
        self.bwrap_command = bwrap_command or shutil.which("bwrap")
        self.reasoning_effort = reasoning_effort

    @staticmethod
    def _events(stdout: str) -> tuple[list[dict], list[dict]]:
        events, tool_events = [], []
        ordinary_item_types = {
            "agent_message",
            "reasoning",
            "summary",
            "plan_update",
            "error",
        }
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            events.append(event)
            item = event.get("item")
            if isinstance(item, dict):
                item_type = item.get("type")
                if item_type and item_type not in ordinary_item_types:
                    tool_events.append(
                        {
                            "event_type": event.get("type"),
                            "item_type": item_type,
                            "item_id": item.get("id"),
                        }
                    )
            event_type = str(event.get("type", "")).lower()
            if any(
                token in event_type
                for token in ("tool", "mcp", "web_search", "command_execution")
            ):
                tool_events.append(
                    {"event_type": event_type, "item_id": event.get("item_id")}
                )
        return events, tool_events

    @staticmethod
    def _transport_schema(
        schema: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, str]]]:
        """Adapta sintaxis al subconjunto estricto; la respuesta se restaura al contrato original."""
        definitions = schema.get("$defs", {})
        adaptations: list[dict[str, str]] = []

        def flexible_json(path):
            # Codex exige tipo en cada nodo. Any de Pydantic genera {}, así que
            # se codifica en un envoltorio inequívoco y se restaura antes de validar.
            adaptations.append({"path": path, "change": "flexible_json_to_text"})
            return {
                "type": "object",
                "properties": {"$json": {"type": "string"}},
                "required": ["$json"],
                "additionalProperties": False,
                "description": "Valor JSON original serializado en $json.",
            }

        def adapt(node, path="$"):
            if isinstance(node, list):
                return [adapt(item, path) for item in node]
            if not isinstance(node, dict):
                return node
            if not node:
                return flexible_json(path)
            if "$ref" in node:
                ref = node["$ref"]
                name = ref.rsplit("/", 1)[-1]
                if ref.startswith("#/$defs/") and name in definitions:
                    return adapt(copy.deepcopy(definitions[name]), path)
            result = {}
            for key, value in node.items():
                if key in {"title", "default", "$defs"}:
                    continue
                if key == "oneOf":
                    result["anyOf"] = [adapt(item, path) for item in value]
                    adaptations.append({"path": path, "change": "oneOf_to_anyOf"})
                    continue
                if key == "anyOf":
                    result[key] = [adapt(item, path) for item in value]
                    continue
                if key == "type" and isinstance(value, list):
                    result["anyOf"] = [adapt({"type": item}, path) for item in value]
                    adaptations.append({"path": path, "change": "type_union_to_anyOf"})
                    continue
                if key == "const":
                    result["enum"] = [value]
                    adaptations.append({"path": path, "change": "const_to_enum"})
                    continue
                if key == "properties" and isinstance(value, dict):
                    result[key] = {
                        name: adapt(child, f"{path}.{name}")
                        for name, child in value.items()
                    }
                elif key == "items":
                    result[key] = adapt(value, f"{path}.*")
                elif key == "additionalProperties":
                    result[key] = adapt(value, path)
                else:
                    result[key] = adapt(value, path)
            if node.get("type") == "object":
                # JSON Schema deja abierto un objeto si additionalProperties se
                # omite. Codex exige cerrar los objetos, por lo que debemos
                # transportar también esa forma como JSON serializado.
                extra = node.get("additionalProperties", True)
                if isinstance(extra, dict):
                    # Representa mapas como pares y se reconstruyen tras la respuesta.
                    result = {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "key": {"type": "string"},
                                "value": adapt(extra, f"{path}.*.value"),
                            },
                            "required": ["key", "value"],
                            "additionalProperties": False,
                        },
                    }
                    adaptations.append(
                        {"path": path, "change": "map_to_key_value_array"}
                    )
                elif extra is True:
                    result = {
                        "type": "string",
                        "description": (
                            "Objeto JSON completo serializado como texto. Devuelve "
                            "una cadena JSON que contenga el objeto y sus argumentos; "
                            'por ejemplo: "{\\"query\\":\\"texto\\"}". '
                            "Incluye todos los argumentos requeridos; usa {} solo si la acción no requiere parámetros."
                        ),
                    }
                    adaptations.append(
                        {"path": path, "change": "open_object_to_json_text"}
                    )
                else:
                    props = result.get("properties", {})
                    result["properties"] = props
                    result["required"] = sorted(props)
                    result["additionalProperties"] = False
            return result

        transport = adapt(copy.deepcopy(schema))
        return transport, adaptations

    @staticmethod
    def _restore_transport_response(
        response: str, adaptations: list[dict[str, str]]
    ) -> str:
        if not adaptations:
            return response
        data = json.loads(response)
        for adaptation in adaptations:
            parts = adaptation["path"].removeprefix("$.").split(".")
            change = adaptation["change"]

            def restore(parent, index):
                # Un subárbol nulo se conserva tal cual; la validación posterior
                # contra el esquema original decide si el null era admisible.
                if parent is None:
                    return None
                if index == len(parts):
                    if change == "flexible_json_to_text":
                        if (
                            not isinstance(parent, dict)
                            or set(parent) != {"$json"}
                            or not isinstance(parent.get("$json"), str)
                        ):
                            raise SchemaRestorationError(
                                adaptation["path"],
                                f"Envoltorio flexible JSON malformado en {adaptation['path']}.",
                            )
                        try:
                            return json.loads(parent["$json"])
                        except (TypeError, ValueError) as exc:
                            raise SchemaRestorationError(
                                adaptation["path"],
                                f"Restauración JSON inválida en {adaptation['path']}: {exc}",
                            ) from exc
                    if change == "open_object_to_json_text" and isinstance(parent, str):
                        try:
                            restored = json.loads(parent)
                        except (TypeError, ValueError) as exc:
                            raise SchemaRestorationError(
                                adaptation["path"],
                                f"Restauración de objeto inválida en {adaptation['path']}: {exc}",
                            ) from exc
                        if not isinstance(restored, dict):
                            raise SchemaRestorationError(
                                adaptation["path"],
                                f"El valor restaurado debe ser un objeto JSON en {adaptation['path']}.",
                            )
                        return restored
                    if change == "map_to_key_value_array" and isinstance(parent, list):
                        try:
                            keys = [item["key"] for item in parent]
                            if len(keys) != len(set(keys)):
                                raise ValueError("claves duplicadas")
                            return {item["key"]: item["value"] for item in parent}
                        except (KeyError, TypeError, ValueError) as exc:
                            raise SchemaRestorationError(
                                adaptation["path"],
                                f"Restauración de mapa inválida en {adaptation['path']}: {exc}",
                            ) from exc
                    if change == "map_to_key_value_array":
                        raise SchemaRestorationError(
                            adaptation["path"],
                            f"Respuesta de mapa no es una lista en {adaptation['path']}.",
                        )
                    return parent
                key = parts[index]
                if key == "*":
                    if isinstance(parent, list):
                        return [restore(item, index + 1) for item in parent]
                    raise SchemaRestorationError(
                        adaptation["path"],
                        f"Respuesta no es lista en el nodo {adaptation['path']}.",
                    )
                if isinstance(parent, dict) and key in parent:
                    parent[key] = restore(parent[key], index + 1)
                    return parent
                raise SchemaRestorationError(
                    adaptation["path"],
                    f"Falta el nodo de transporte {adaptation['path']}.",
                )

            data = restore(data, 0)
        return json.dumps(data, ensure_ascii=False)

    def _isolated_command(
        self, sandbox_root: Path, schema_path: Path, response_path: Path
    ) -> tuple[list[str], dict[str, str]]:
        if not self.codex_command:
            raise FileNotFoundError("No se encuentra la CLI codex")
        codex_home = Path(
            os.environ.get("CODEX_HOME", Path.home() / ".codex")
        ).expanduser()
        auth_source = codex_home / "auth.json"
        if not auth_source.is_file() and not os.environ.get("OPENAI_API_KEY"):
            raise FileNotFoundError("No hay auth.json ni OPENAI_API_KEY para Codex CLI")
        # La CLI usa el estado local de autenticación/catálogo. No se monta el
        # repositorio ni se abre una sesión previa; --ignore-user-config y
        # --ephemeral evitan cargar configuración o historial de usuario.
        work = sandbox_root / "workspace"
        work.mkdir(parents=True, exist_ok=True)
        (work / "tmp").mkdir(exist_ok=True)
        temporary_home = sandbox_root / "home"
        temporary_home.mkdir(exist_ok=True)
        temporary_codex_home = sandbox_root / "codex-home"
        temporary_codex_home.mkdir(exist_ok=True)
        if auth_source.is_file():
            shutil.copy2(auth_source, temporary_codex_home / "auth.json")
        command = [
            str(Path(self.codex_command).resolve()),
            "exec",
            "--model",
            self.model,
            "--sandbox",
            "read-only",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--ephemeral",
            "--json",
            "--disable",
            "shell_tool",
            "--disable",
            "apps",
            "-c",
            'web_search="disabled"',
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(response_path),
            "-c",
            'approval_policy="never"',
            "-c",
            f'model_reasoning_effort="{self.reasoning_effort}"',
            "-",
        ]
        environment = {
            "HOME": str(temporary_home),
            "CODEX_HOME": str(temporary_codex_home),
            "TMPDIR": str(work / "tmp"),
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        }
        for key in (
            "OPENAI_API_KEY",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
        ):
            if key in os.environ:
                environment[key] = os.environ[key]
        return command, environment

    def generate(self, request):
        request = _request(request)
        started = time.perf_counter()
        if not request.json_schema:
            return GenerationResult(
                response="",
                provider="codex-cli",
                requested_model=request.model,
                error={
                    "type": "schema_required",
                    "message": "Codex requiere JSON Schema para esta ejecución.",
                },
            )
        if request.model != self.model:
            return GenerationResult(
                response="",
                provider="codex-cli",
                requested_model=request.model,
                error={
                    "type": "model_mismatch",
                    "message": f"Proveedor configurado para {self.model}.",
                },
            )
        try:
            with tempfile.TemporaryDirectory(prefix="public-grants-luna-") as temporary:
                root = Path(temporary)
                schema_path = root / "workspace" / "schema.json"
                schema_path.parent.mkdir(parents=True, exist_ok=True)
                transport_schema, schema_adaptations = self._transport_schema(
                    request.json_schema
                )
                schema_path.write_text(
                    json.dumps(transport_schema, ensure_ascii=False), encoding="utf-8"
                )
                command, environment = self._isolated_command(
                    root, schema_path, root / "workspace" / "response.json"
                )
                environment["CODEX_MODEL_REASONING_EFFORT"] = self.reasoning_effort
                if "OPENAI_API_KEY" in os.environ:
                    environment["OPENAI_API_KEY"] = os.environ["OPENAI_API_KEY"]
                prompt = "\n\n".join(
                    f"{message['role'].upper()}:\n{message['content']}"
                    for message in request.messages
                )
                # The renderer may add source filenames or URLs. Luna only needs
                # the quoted text and structural locator, not local/source IDs.
                prompt = re.sub(
                    r"(?m)^Documento:.*$", "Documento: fuente documental", prompt
                )
                completed = subprocess.run(
                    command,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    cwd=root / "workspace",
                    env=environment,
                    timeout=request.timeout_seconds or self.timeout_seconds,
                    shell=False,
                    check=False,
                )
                events, tool_events = self._events(completed.stdout)
                agent_messages = [
                    event.get("item", {}).get("text")
                    for event in events
                    if event.get("type") == "item.completed"
                    and (event.get("item") or {}).get("type") == "agent_message"
                    and isinstance((event.get("item") or {}).get("text"), str)
                ]
                cli_errors = []
                for event in events:
                    item = event.get("item") or {}
                    if (
                        event.get("type") in {"error", "turn.failed"}
                        or item.get("type") == "error"
                    ):
                        cli_errors.append(
                            {
                                "event_type": event.get("type"),
                                "code": item.get("code")
                                or self._nested_error_code(
                                    item.get("message")
                                    or item.get("error")
                                    or event.get("message")
                                    or event.get("error")
                                ),
                                "message": item.get("message")
                                or item.get("error")
                                or event.get("message")
                                or event.get("error"),
                            }
                        )
                if tool_events:
                    return GenerationResult(
                        response="",
                        provider="codex-cli",
                        requested_model=self.model,
                        effective_model={"name": self.model},
                        effective_parameters={
                            "reasoning_effort": self.reasoning_effort
                        },
                        total_ms=(time.perf_counter() - started) * 1000,
                        error={
                            "type": "codex_tool_use",
                            "message": "La sesión emitió un evento de herramienta y se invalida.",
                            "events": tool_events,
                        },
                    )
                response_path = root / "workspace" / "response.json"
                if completed.returncode != 0:
                    schema_rejection = any(
                        str(item.get("code", "")).lower() == "invalid_json_schema"
                        or "invalid_json_schema" in str(item.get("message", "")).lower()
                        for item in cli_errors
                    )
                    return GenerationResult(
                        response="",
                        provider="codex-cli",
                        requested_model=self.model,
                        effective_model={"name": self.model},
                        effective_parameters={
                            "reasoning_effort": self.reasoning_effort
                        },
                        total_ms=(time.perf_counter() - started) * 1000,
                        error={
                            "type": "provider_schema_incompatible"
                            if schema_rejection
                            else "codex_cli_failed",
                            "classification": "provider_schema_compatibility"
                            if schema_rejection
                            else None,
                            "message": completed.stderr[-2000:],
                            "events": cli_errors,
                            "returncode": completed.returncode,
                        },
                    )
                usage = next(
                    (
                        event.get("usage") or (event.get("turn") or {}).get("usage")
                        for event in reversed(events)
                        if event.get("usage") or (event.get("turn") or {}).get("usage")
                    ),
                    {},
                )
                response = (
                    response_path.read_text(encoding="utf-8")
                    if response_path.is_file()
                    else (agent_messages[-1] if agent_messages else "")
                )
                transport_response = response
                if not response:
                    return GenerationResult(
                        response="",
                        provider="codex-cli",
                        requested_model=self.model,
                        total_ms=(time.perf_counter() - started) * 1000,
                        error={
                            "type": "codex_response_missing",
                            "message": "No se recibió respuesta estructurada.",
                            "events": cli_errors,
                            "stderr_tail": completed.stderr[-2000:],
                        },
                    )
                try:
                    response = self._restore_transport_response(
                        response, schema_adaptations
                    )
                except (TypeError, ValueError, json.JSONDecodeError) as exc:
                    return GenerationResult(
                        response="",
                        transport_response=transport_response,
                        restoration_error={
                            "adapter_version": self.ADAPTER_VERSION,
                            "node": getattr(exc, "path", "$transport_response"),
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        },
                        provider="codex-cli",
                        requested_model=self.model,
                        effective_model={
                            "name": self.model,
                            "cli_version": self._cli_version(),
                        },
                        effective_schema=transport_schema,
                        effective_parameters={
                            "reasoning_effort": self.reasoning_effort,
                            "schema_adaptations": schema_adaptations,
                            "schema_adapter_version": self.ADAPTER_VERSION,
                        },
                        total_ms=(time.perf_counter() - started) * 1000,
                        error={
                            "type": "schema_restoration_failed",
                            "message": str(exc),
                            "adapter_version": self.ADAPTER_VERSION,
                        },
                    )
                cli_version = self._cli_version()
                return GenerationResult(
                    response=response,
                    transport_response=transport_response,
                    provider="codex-cli",
                    requested_model=self.model,
                    effective_model={"name": self.model, "cli_version": cli_version},
                    effective_schema=transport_schema,
                    effective_parameters={
                        "reasoning_effort": self.reasoning_effort,
                        "sandbox": "read-only",
                        "shell_tool": False,
                        "apps": False,
                        "web_search": False,
                        "mcp": False,
                        "temporary_working_directory": True,
                        "ignore_rules": True,
                        "ignore_user_config": True,
                        "ephemeral": True,
                        "approval_policy": "never",
                        "schema_sha256": hashlib.sha256(
                            json.dumps(
                                request.json_schema, ensure_ascii=False, sort_keys=True
                            ).encode()
                        ).hexdigest(),
                        "transport_schema_sha256": hashlib.sha256(
                            json.dumps(
                                transport_schema, ensure_ascii=False, sort_keys=True
                            ).encode()
                        ).hexdigest(),
                        "schema_adaptations": schema_adaptations,
                        "schema_adapter_version": self.ADAPTER_VERSION,
                        "events": [event.get("type") for event in events],
                        "tool_events": tool_events,
                    },
                    input_tokens=usage.get("input_tokens"),
                    output_tokens=usage.get("output_tokens"),
                    reasoning_tokens=usage.get("reasoning_output_tokens"),
                    cached_input_tokens=usage.get("cached_input_tokens"),
                    cache_write_input_tokens=usage.get("cache_write_input_tokens"),
                    total_ms=(time.perf_counter() - started) * 1000,
                    finish_reason="completed",
                    warnings=[],
                )
        except subprocess.TimeoutExpired as exc:
            return GenerationResult(
                response="",
                provider="codex-cli",
                requested_model=self.model,
                total_ms=(time.perf_counter() - started) * 1000,
                error={
                    "type": "timeout",
                    "message": f"Timeout tras {exc.timeout} segundos.",
                },
            )
        except (OSError, ValueError, RuntimeError) as exc:
            return GenerationResult(
                response="",
                provider="codex-cli",
                requested_model=self.model,
                total_ms=(time.perf_counter() - started) * 1000,
                error={
                    "type": "codex_isolation_or_execution_error",
                    "message": str(exc),
                },
            )

    def _cli_version(self):
        try:
            result = subprocess.run(
                [self.codex_command, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                shell=False,
                check=False,
            )
            return (result.stdout or result.stderr).strip().splitlines()[-1]
        except (OSError, subprocess.SubprocessError, IndexError):
            return "unknown"

    @staticmethod
    def _nested_error_code(value):
        if isinstance(value, dict):
            nested = value.get("error", value)
            return nested.get("code") if isinstance(nested, dict) else None
        if isinstance(value, str):
            try:
                return CodexCLIProvider._nested_error_code(json.loads(value))
            except ValueError:
                return None
        return None


class SyntheticProvider:
    """Fixture inyectable que permite probar respuestas y errores sin red."""

    def __init__(
        self, response: str | dict[str, Any] = "{}", *, error=None, delay_seconds=0
    ):
        self.response = response
        self.error = error
        self.delay_seconds = delay_seconds
        self.requests: list[GenerationRequest] = []

    def generate(self, request):
        request = _request(request)
        self.requests.append(request)
        if self.error:
            return GenerationResult(
                response=self.response
                if isinstance(self.response, str)
                else json.dumps(self.response),
                provider="synthetic",
                requested_model=request.model,
                error=self.error,
            )
        raw = (
            self.response
            if isinstance(self.response, str)
            else json.dumps(self.response, ensure_ascii=False)
        )
        return GenerationResult(
            response=raw,
            provider="synthetic",
            requested_model=request.model,
            effective_model={"name": request.model, "identity": "fixture"},
            effective_parameters=request.parameters,
            finish_reason="stop",
            total_ms=self.delay_seconds * 1000,
        )
