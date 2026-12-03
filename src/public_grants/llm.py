"""Proveedores de generación desacoplados del flujo de extracción."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import time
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
    effective_model: dict[str, Any] = field(default_factory=dict)
    effective_parameters: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    load_ms: float | None = None
    prompt_eval_ms: float | None = None
    generation_ms: float | None = None
    total_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)
    error: dict[str, Any] | None = None


class LLMProvider(Protocol):
    def generate(self, request: GenerationRequest | dict[str, Any]) -> GenerationResult: ...


def generation_preflight(request: GenerationRequest, *, safety_margin: int = 512) -> dict[str, Any]:
    """Estimación conservadora compartida; no es tokenización exacta del modelo."""
    from .rag.evidence import TokenEstimator
    estimator = TokenEstimator()
    messages = sum(estimator.count(str(message.get('content', ''))) for message in request.messages)
    schema = estimator.count(json.dumps(request.json_schema, ensure_ascii=False)) if request.json_schema else 0
    margin = max(safety_margin, (messages + 4) // 5)
    context = request.context_window
    fits = context is None or messages + margin + (request.max_tokens or 0) <= context
    return {'fits': fits, 'context_requested': context, 'context_effective': None,
        'message_tokens_estimated': messages, 'schema_tokens_estimated_separately': schema,
        'safety_margin_tokens': margin, 'generation_reserved_tokens': request.max_tokens or 0,
        'estimator': estimator.version, 'exact_tokenization': False}


def _request(value):
    return value if isinstance(value, GenerationRequest) else GenerationRequest(**value)


class OllamaProvider:
    def __init__(self, base_url='http://127.0.0.1:11434', *, timeout_seconds=120.0):
        self.base_url = base_url.rstrip('/')
        self.timeout_seconds = timeout_seconds
        self._identity_cache: dict[tuple[str, str | None], dict[str, Any]] = {}

    def list_models(self):
        response = httpx.get(f'{self.base_url}/api/tags', timeout=self.timeout_seconds)
        response.raise_for_status()
        return response.json().get('models', [])

    def model_info(self, name):
        response = httpx.post(f'{self.base_url}/api/show', json={'name': name},
                              timeout=self.timeout_seconds)
        response.raise_for_status()
        return response.json()

    def _loaded_model_status(self, name):
        response = httpx.get(f'{self.base_url}/api/ps', timeout=self.timeout_seconds)
        response.raise_for_status()
        models = response.json().get('models', [])
        model = next((item for item in models
                      if item.get('name') == name or item.get('model') == name), None)
        if not model:
            return None
        size, size_vram = model.get('size'), model.get('size_vram')
        if isinstance(size, int) and size > 0 and isinstance(size_vram, int):
            fraction = size_vram / size
            processor = '100% GPU' if fraction >= 0.999 else 'partial GPU' if fraction > 0 else 'CPU'
            method = 'ollama_api_ps_size_vram_over_size'
        else:
            processor, method = 'unknown', 'ollama_api_ps_insufficient_memory_fields'
        return {'processor': processor, 'method': method, 'size': size,
                'size_vram': size_vram, 'digest': model.get('digest'),
                'name': model.get('name') or model.get('model'),
                'context_length': model.get('context_length'), 'runner': model.get('runner')}

    def generate(self, request):
        request = _request(request)
        started = time.perf_counter()
        options = dict(request.parameters)
        think = options.pop('think', None)
        if request.seed is not None:
            options['seed'] = request.seed
        if request.max_tokens is not None:
            options['num_predict'] = request.max_tokens
        if request.context_window is not None:
            options['num_ctx'] = request.context_window
        try:
            gpu_before = self._loaded_model_status(request.model)
        except (httpx.HTTPError, ValueError) as exc:
            return GenerationResult(response='', provider='ollama', requested_model=request.model,
                total_ms=(time.perf_counter()-started)*1000,
                error={'type': 'gpu_check_failed', 'message': str(exc)})
        processor = gpu_before.get('processor') if gpu_before else None
        loaded_context = gpu_before.get('context_length') if gpu_before else None
        if processor != '100% GPU':
            return GenerationResult(response='', provider='ollama', requested_model=request.model,
                total_ms=(time.perf_counter()-started)*1000,
                effective_model={'gpu_check': gpu_before or {}},
                error={'type': 'gpu_not_confirmed', 'message':
                    f"Se exige GPU íntegra; estado observado={processor!r}, datos={gpu_before!r}. "
                    'La inferencia no se ha enviado.'})
        if request.context_window is not None and loaded_context != request.context_window:
            return GenerationResult(response='', provider='ollama', requested_model=request.model,
                total_ms=(time.perf_counter()-started)*1000,
                error={'type': 'gpu_context_mismatch', 'message':
                    f'El modelo está cargado con contexto {loaded_context}, pero la tarea solicita '
                    f'{request.context_window}; cárguelo con el contexto solicitado antes de inferir.'})
        body = {'model': request.model, 'messages': request.messages, 'stream': False,
                'options': options}
        if think is not None:
            body['think'] = think
        if request.json_schema:
            body['format'] = request.json_schema
        try:
            response = httpx.post(f'{self.base_url}/api/chat', json=body,
                                  timeout=request.timeout_seconds or self.timeout_seconds)
            response.raise_for_status()
            data = response.json()
            gpu_after = self._loaded_model_status(request.model)
            if not gpu_after or gpu_after.get('processor') != '100% GPU':
                return GenerationResult(response=data.get('message', {}).get('content', ''),
                    provider='ollama', requested_model=request.model,
                    effective_model={'name': data.get('model'), 'gpu_before': gpu_before,
                                     'gpu_after': gpu_after or {}},
                    effective_parameters=options, finish_reason=data.get('done_reason'),
                    input_tokens=data.get('prompt_eval_count'), output_tokens=data.get('eval_count'),
                    total_ms=(time.perf_counter()-started)*1000,
                    error={'type': 'gpu_postcheck_failed', 'message':
                           'La inferencia finalizó, pero Ollama no confirma GPU íntegra al terminar.'})
            if request.context_window is not None and gpu_after.get('context_length') != request.context_window:
                return GenerationResult(response=data.get('message', {}).get('content', ''),
                    provider='ollama', requested_model=request.model,
                    effective_model={'name': data.get('model'), 'gpu_before': gpu_before,
                                     'gpu_after': gpu_after},
                    effective_parameters=options, finish_reason=data.get('done_reason'),
                    input_tokens=data.get('prompt_eval_count'), output_tokens=data.get('eval_count'),
                    total_ms=(time.perf_counter()-started)*1000,
                    error={'type': 'gpu_context_postcheck_failed', 'message':
                           'El contexto efectivo posterior no coincide con el solicitado.'})
            timings = {name: data.get(name) for name in ('load_duration', 'prompt_eval_duration', 'eval_duration')}
            to_ms = lambda value: value / 1_000_000 if isinstance(value, (int, float)) else None
            return GenerationResult(
                response=data.get('message', {}).get('content', ''), provider='ollama',
                requested_model=request.model,
                effective_model={'name': data.get('model'), **self._model_identity(data.get('model')),
                                 'gpu_execution': gpu_after},
                effective_parameters={**options, **({'think': think} if think is not None else {})},
                finish_reason=data.get('done_reason'),
                input_tokens=data.get('prompt_eval_count'), output_tokens=data.get('eval_count'),
                load_ms=to_ms(timings['load_duration']), prompt_eval_ms=to_ms(timings['prompt_eval_duration']),
                generation_ms=to_ms(timings['eval_duration']),
                total_ms=(time.perf_counter()-started)*1000,
                warnings=[] if data.get('done', True) else ['La respuesta Ollama no indica finalización normal'])
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            return GenerationResult(response='', provider='ollama', requested_model=request.model,
                effective_parameters={**options, **({'think': think} if think is not None else {})},
                total_ms=(time.perf_counter()-started)*1000,
                error={'type': type(exc).__name__, 'message': str(exc)})

    def _model_identity(self, actual_name):
        if not actual_name:
            return {}
        try:
            info = self.model_info(actual_name)
            details = info.get('details', {})
            tags = self.list_models()
            tag = next((item for item in tags if item.get('name') == actual_name), {})
            digest = tag.get('digest') or info.get('digest')
            cache_key = (actual_name, digest)
            if cache_key in self._identity_cache:
                return self._identity_cache[cache_key]
            identity = {'digest': tag.get('digest') or info.get('digest'), 'family': details.get('family'),
                    'families': details.get('families'), 'parameter_size': details.get('parameter_size'),
                    'quantization': details.get('quantization_level'), 'context_length': info.get('model_info', {}).get('llama.context_length'),
                    'provider_version': httpx.get(f'{self.base_url}/api/version', timeout=3).json().get('version')}
            self._identity_cache[cache_key] = identity
            return identity
        except Exception as exc:
            return {'identity_warning': str(exc)}


class SyntheticProvider:
    """Fixture inyectable que permite probar respuestas y errores sin red."""
    def __init__(self, response: str | dict[str, Any] = '{}', *, error=None, delay_seconds=0):
        self.response = response
        self.error = error
        self.delay_seconds = delay_seconds
        self.requests: list[GenerationRequest] = []

    def generate(self, request):
        request = _request(request)
        self.requests.append(request)
        if self.error:
            return GenerationResult(response=self.response if isinstance(self.response, str) else json.dumps(self.response),
                provider='synthetic', requested_model=request.model, error=self.error)
        raw = self.response if isinstance(self.response, str) else json.dumps(self.response, ensure_ascii=False)
        return GenerationResult(response=raw, provider='synthetic', requested_model=request.model,
            effective_model={'name': request.model, 'identity': 'fixture'},
            effective_parameters=request.parameters, finish_reason='stop', total_ms=self.delay_seconds*1000)
