"""Smoke checks mínimos de Qwen y Luna con los contratos reales de herramientas."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from public_grants.assistant.contracts import ACTION_SCHEMA as ASSISTANT_SCHEMA
from public_grants.assistant.contracts import validate_action as validate_assistant
from public_grants.investigation.contracts import ACTION_SCHEMA as INVESTIGATION_SCHEMA
from public_grants.investigation.contracts import validate_action as validate_investigation
from public_grants.llm import CodexCLIProvider, GenerationRequest, OllamaProvider
from public_grants.llm.runtime import ModelRuntime
from public_grants.persistence.config import ApplicationConfig

ROOT = Path(__file__).resolve().parents[1]


def sha256(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def check(role, model, schema, validator, provider, runtime=None):
    context_tokens = 8192
    output_tokens = 384
    request = GenerationRequest(
        model=model,
        messages=[
            {"role": "system", "content": "Devuelve una sola acción JSON según el contrato, sin texto externo."},
            {
                "role": "user",
                "content": (
                    "Comprobación sintética de integración. Para el orquestador devuelve "
                    'search_calls con query "ayudas para investigación científica", top_k 3 y filters {}. '
                    "Para el investigador devuelve search_evidence con query "
                    '"requisitos de participación y beneficiarios", top_k 3. '
                    "Incluye argumentos completos como objeto JSON."
                ),
            },
        ],
        json_schema=schema,
        parameters={"temperature": 0, "seed": 42, "think": False},
        prompt_id=f"smoke-{role}-action",
        context_window=context_tokens,
        max_tokens=output_tokens,
    )
    preparation = None
    if runtime is not None:
        preparation = runtime.prepare_model(provider, model, context_tokens=context_tokens)
    result = provider.generate(request)
    if result.error:
        raise RuntimeError(f"{role}/{model}: {result.error}")
    payload = json.loads(result.response)
    validated = validator(payload)
    if not validated["arguments"]:
        raise RuntimeError(f"{role}/{model}: argumentos vacíos después de restauración")
    expected_action = "search_calls" if role == "orchestration" else "search_evidence"
    if validated["action"] != expected_action:
        raise RuntimeError(f"{role}/{model}: acción {validated['action']!r}, se esperaba {expected_action!r}")
    if role == "orchestration" and not validated["arguments"].get("query", "").strip():
        raise RuntimeError("El argumento query del orquestador quedó vacío.")
    if role == "investigation" and not validated["arguments"].get("query", "").strip():
        raise RuntimeError("El argumento query del investigador quedó vacío.")
    return {
        "role": role,
        "model": model,
        "provider": result.provider,
        "effective_model": result.effective_model,
        "action": validated["action"],
        "arguments": validated["arguments"],
        "raw_transport_response": result.transport_response,
        "restored_response": result.response,
        "effective_parameters": result.effective_parameters,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "reasoning_tokens": result.reasoning_tokens,
        "latency_ms": result.total_ms,
        "schema_sha256": sha256(schema),
        "gpu_preparation": preparation,
        "status": "passed",
    }


def main():
    config = ApplicationConfig.load(ROOT / "config/application.yaml")
    runtime = ModelRuntime(config, None)
    local = OllamaProvider(timeout_seconds=config.inference.timeout_seconds)
    luna = CodexCLIProvider(model="gpt-6-luna", reasoning_effort="medium", timeout_seconds=300)
    rows = []
    for role, schema, validator in (
        ("orchestration", ASSISTANT_SCHEMA, validate_assistant),
        ("investigation", INVESTIGATION_SCHEMA, validate_investigation),
    ):
        rows.append(check(role, "qwen3.5:9b", schema, validator, local, runtime))
        rows.append(check(role, "gpt-6-luna", schema, validator, luna))
    output = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "astra_calls": 0,
        "benchmark_references_used": False,
        "checks": rows,
    }
    target = ROOT / "reports/eval-005b-fix/smoke-test-results.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
