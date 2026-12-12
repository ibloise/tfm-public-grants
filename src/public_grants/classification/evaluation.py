"""Ejecución experimental aislada de la caracterización operativa."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path

import yaml
import httpx
from sqlalchemy import func, select

from ..llm import CodexCLIProvider, OllamaProvider
from ..persistence.models import (
    Chunk,
    ChunkOccurrence,
    DocumentReference,
    Grant,
    GrantClassification,
    ModelConfiguration,
    ModelInference,
)
from .service import CLASSIFIER_VERSION, classify_context


def _fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


class ClassificationEvaluation:
    def __init__(self, app, manifest_path="config/evaluation.yaml"):
        self.app = app
        self.manifest_path = Path(manifest_path)
        self.manifest = yaml.safe_load(self.manifest_path.read_text(encoding="utf-8"))

    def _selection(self):
        selection = self.manifest["selection"]
        return [("sedia", "sedia", x) for x in selection["sedia"]] + [
            ("bdns", group, str(x))
            for group, ids in selection["bdns"].items()
            for x in ids
        ]

    def inspect(self):
        rows = []
        with self.app.sessions() as session:
            for source, group, identifier in self._selection():
                grant = session.scalar(select(Grant).where(
                    Grant.source_id == source, Grant.official_id == identifier
                ))
                if grant is None:
                    rows.append({"source": source, "stratum": group, "identifier": identifier, "available": False, "reason": "not_in_database"})
                    continue
                refs = session.scalars(select(DocumentReference).where(DocumentReference.grant_id == grant.id)).all()
                indexed = sum(
                    session.scalar(select(func.count()).select_from(ChunkOccurrence).where(ChunkOccurrence.reference_id == ref.id)) or 0
                    for ref in refs
                )
                rows.append({"source": source, "stratum": group, "identifier": identifier, "grant_id": grant.id, "title": grant.title, "available": True, "has_description": bool(grant.description), "indexed_chunks": indexed, "prepared": indexed > 0})
        return {"experiment": self.manifest["id"], "total": len(rows), "available": sum(x["available"] for x in rows), "items": rows}

    def run(self, *, model, grant_ids=None, identifier=None, reasoning_effort=None, max_tokens=1200, context_window=8192, retry_failed=False, run_id="eval-001"):
        selected = self._selection()
        if identifier:
            selected = [item for item in selected if item[2] == str(identifier)]
        if grant_ids:
            wanted = set(grant_ids)
            selected = [item for item in selected if item[2] in wanted]
        provider_name = "codex_cli" if model.startswith(("gpt-", "astra")) else "ollama"
        provider = CodexCLIProvider(model=model, reasoning_effort=reasoning_effort or "high") if provider_name == "codex_cli" else OllamaProvider()
        outputs = []
        for source, stratum, official_id in selected:
            with self.app.sessions() as session:
                grant = session.scalar(select(Grant).where(Grant.source_id == source, Grant.official_id == official_id))
                if grant is None:
                    outputs.append({"identifier": official_id, "status": "missing"})
                    continue
                from .context import bounded_classification_context

                context = bounded_classification_context(grant, context_window=context_window, max_tokens=max_tokens)
                context_fp = _fingerprint(context)
                config = {"experiment": self.manifest["id"], "model": model, "provider": provider_name, "reasoning_effort": reasoning_effort or ("high" if provider_name == "codex_cli" else None), "context_window": context_window, "max_tokens": max_tokens}
                config_fp = _fingerprint(config)
                prompt_fp = _fingerprint({"version": CLASSIFIER_VERSION, "schema": __import__('public_grants.classification.service', fromlist=['OUTPUT_SCHEMA']).OUTPUT_SCHEMA})
                existing = session.scalar(select(GrantClassification).where(
                    GrantClassification.grant_id == grant.id,
                    GrantClassification.context_fingerprint == context_fp,
                    GrantClassification.configuration_fingerprint == config_fp,
                    GrantClassification.prompt_version == prompt_fp,
                ).order_by(GrantClassification.created_at.desc()))
                if existing and existing.status == "complete":
                    outputs.append({"identifier": official_id, "status": "reused", "classification_id": existing.id, "inference_id": existing.inference_id})
                    continue
                if existing and existing.status == "failed" and not retry_failed:
                    outputs.append({"identifier": official_id, "status": "failed_retry_requires_flag", "classification_id": existing.id})
                    continue
                config_id = "eval-" + config_fp[:32]
                grant_id = grant.id
            with self.app.sessions.begin() as session:
                if session.get(ModelConfiguration, config_id) is None:
                    session.add(ModelConfiguration(id=config_id, purpose="classification_experiment", model=model, config=config, prompt_version=prompt_fp, contract_version=CLASSIFIER_VERSION, active=False))
            started = time.perf_counter()
            try:
                if provider_name == "ollama":
                    self._prepare_local_model(provider, model, context_window)
                outcome = classify_context(context, model, provider, max_tokens=max_tokens, context_window=context_window)
            except Exception as exc:
                outcome = {"status": "failed", "characterization": None, "error": {"type": type(exc).__name__, "message": str(exc)}}
            latency = outcome.get("latency_ms") or (time.perf_counter() - started) * 1000
            inference_id, classification_id = str(uuid.uuid4()), str(uuid.uuid4())
            effective = outcome.get("effective_model") or {}
            effective_name = effective.get("name") or effective.get("model") if isinstance(effective, dict) else str(effective or model)
            status = "complete" if outcome["status"] == "completed" else "failed"
            with self.app.sessions.begin() as session:
                session.add(ModelInference(id=inference_id, configuration_id=config_id, requested_model=model, effective_model=effective_name, tokens_input=outcome.get("input_tokens"), tokens_output=outcome.get("output_tokens"), latency_ms=latency, status=status, error=json.dumps(outcome.get("error"), ensure_ascii=False) if outcome.get("error") else None, attempts=[{"experiment": self.manifest["id"], "run_id": run_id, "provider": provider_name, "reasoning_effort": config["reasoning_effort"], "prompt_fingerprint": prompt_fp, "context_fingerprint": context_fp, "configuration": config, "raw_response": outcome.get("raw_response"), "reasoning_tokens": outcome.get("reasoning_tokens")}]))
                session.flush()
                session.add(GrantClassification(id=classification_id, grant_id=grant_id, model_id=effective_name or model, prompt_version=prompt_fp, classifier_version=CLASSIFIER_VERSION, configuration_fingerprint=config_fp, context_fingerprint=context_fp, status=status, inference_id=inference_id, result=outcome.get("characterization") or {}))
            outputs.append({"identifier": official_id, "status": status, "classification_id": classification_id, "inference_id": inference_id, "effective_model": effective_name, "latency_ms": latency, "error": outcome.get("error")})
        return {"experiment": self.manifest["id"], "run_id": run_id, "model": model, "results": outputs}

    @staticmethod
    def _prepare_local_model(provider, model, context_window):
        if not any(item.get("name") == model or item.get("model") == model for item in provider.list_models()):
            raise RuntimeError(f"El modelo {model} no está instalado; no se descargará automáticamente.")
        status = provider._loaded_model_status(model)
        if not status or status.get("processor") != "100% GPU" or status.get("context_length") != context_window:
            response = httpx.post(f"{provider.base_url}/api/generate", json={"model": model, "prompt": "", "stream": False, "keep_alive": "5m", "options": {"num_predict": 0, "num_ctx": context_window}}, timeout=300)
            response.raise_for_status()
            status = provider._loaded_model_status(model)
        if not status or status.get("processor") != "100% GPU" or status.get("context_length") != context_window:
            raise RuntimeError(f"No se confirma ejecución íntegra en GPU y contexto {context_window}: {status!r}")

    def status(self, *, model=None):
        with self.app.sessions() as session:
            query = select(GrantClassification).where(GrantClassification.prompt_version.like("%"))
            rows = list(session.scalars(query.order_by(GrantClassification.created_at.desc())))
            result = []
            for row in rows:
                inference = session.get(ModelInference, row.inference_id) if row.inference_id else None
                if not inference or not inference.configuration_id or not inference.configuration_id.startswith("eval-"):
                    continue
                if model and inference.requested_model != model:
                    continue
                grant = session.get(Grant, row.grant_id)
                result.append({"classification_id": row.id, "inference_id": row.inference_id, "grant_id": row.grant_id, "source": grant.source_id, "identifier": grant.official_id, "model": inference.requested_model, "effective_model": inference.effective_model, "status": row.status, "created_at": row.created_at.isoformat()})
            return result

    def export(self, path):
        from .service import FIELDS
        rows = []
        status = self.status()
        with self.app.sessions() as session:
            for item in status:
                classification = session.get(GrantClassification, item["classification_id"])
                if classification.status != "complete":
                    continue
                rows.append({**item, "result": {key: classification.result.get(key) for key in FIELDS}})
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"exported": len(rows), "path": str(path)}
