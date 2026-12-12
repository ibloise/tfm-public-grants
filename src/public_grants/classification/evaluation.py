"""Ejecución experimental aislada de la caracterización operativa."""

from __future__ import annotations

import hashlib
import json
import random
import statistics
import subprocess
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml
from sqlalchemy import func, select

from ..llm.runtime import ModelRuntime
from ..persistence.models import (
    ChunkOccurrence,
    DocumentReference,
    Grant,
    GrantClassification,
    ModelConfiguration,
    ModelInference,
)
from .context import build_classification_context, classification_context_fingerprint
from .service import CLASSIFIER_VERSION, FIELDS, OUTPUT_SCHEMA, classification_prompt, classify_context


def _fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        ).encode()
    ).hexdigest()


def _jsonable(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


class ClassificationEvaluation:
    def __init__(self, app, manifest_path="config/evaluation.yaml"):
        self.app = app
        self.manifest_path = Path(manifest_path)
        self.manifest = yaml.safe_load(self.manifest_path.read_text(encoding="utf-8"))
        budget = self.manifest.get("context_budget", {})
        self.safety_factor = float(budget.get("safety_factor", 1.0))
        self.safety_margin_tokens = int(budget.get("safety_margin_tokens", 512))
        self.estimation_strategy_version = budget.get(
            "estimation_strategy_version", "estimated-input-scale-v1"
        )
        if self.safety_factor < 1 or self.safety_margin_tokens < 0:
            raise ValueError("La configuración del presupuesto de contexto no es válida.")
        if self.estimation_strategy_version != "estimated-input-scale-v1":
            raise ValueError("Versión de estrategia de estimación no soportada.")

    def _selection(self):
        selection = self.manifest["selection"]
        return [("sedia", "sedia", x) for x in selection["sedia"]] + [
            ("bdns", group, str(x))
            for group, ids in selection["bdns"].items()
            for x in ids
        ]

    def _load_context_reference(self, path):
        """Carga y valida contextos RAG persistidos sin volver a recuperar documentos."""
        source = Path(path)
        raw = source.read_bytes()
        payload = json.loads(raw)
        if payload.get("context_mode") not in (None, "rag"):
            raise ValueError("La referencia congelada no contiene contextos RAG.")
        if payload.get("issues") and any(payload["issues"].get(key) for key in ("missing", "incomplete", "ambiguous", "errors")):
            raise ValueError("La referencia congelada contiene resultados incompletos o ambiguos.")
        items = {}
        for row in payload.get("items", []):
            key = (row.get("source"), str(row.get("identifier")))
            if key in items:
                raise ValueError(f"Convocatoria duplicada en referencia congelada: {key}.")
            context = row.get("context")
            trace = row.get("context_trace")
            if row.get("status") != "complete" or not isinstance(context, dict) or not isinstance(trace, dict):
                raise ValueError(f"Contexto o caracterización incompletos en referencia: {key}.")
            if trace.get("mode") != "rag":
                raise ValueError(f"Modalidad contextual inesperada en referencia: {key}.")
            context_fp = classification_context_fingerprint(context, trace)
            if context_fp != row.get("context_fingerprint"):
                raise ValueError(f"Fingerprint de contexto no coincide en referencia: {key}.")
            selected = trace.get("selected_chunks", [])
            embedded = [item.get("chunk_id") for item in context.get("documents", [])]
            if selected != embedded:
                raise ValueError(f"Chunks del contexto no coinciden con la traza: {key}.")
            system_prompt, user_prompt = classification_prompt(context)
            prompt_fp = _fingerprint({
                "classifier_version": CLASSIFIER_VERSION,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "output_schema": OUTPUT_SCHEMA,
            })
            if prompt_fp != row.get("prompt_fingerprint"):
                raise ValueError(f"Fingerprint de prompt no coincide en referencia: {key}.")
            items[key] = row
        return {
            "run_id": payload.get("run_id"),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "items": items,
        }

    def inspect(self):
        rows = []
        with self.app.sessions() as session:
            for source, group, identifier in self._selection():
                grant = session.scalar(
                    select(Grant).where(
                        Grant.source_id == source, Grant.official_id == identifier
                    )
                )
                if grant is None:
                    rows.append(
                        {
                            "source": source,
                            "stratum": group,
                            "identifier": identifier,
                            "available": False,
                            "reason": "not_in_database",
                        }
                    )
                    continue
                refs = session.scalars(
                    select(DocumentReference).where(DocumentReference.grant_id == grant.id)
                ).all()
                indexed = sum(
                    session.scalar(
                        select(func.count())
                        .select_from(ChunkOccurrence)
                        .where(ChunkOccurrence.reference_id == ref.id)
                    )
                    or 0
                    for ref in refs
                )
                rows.append(
                    {
                        "source": source,
                        "stratum": group,
                        "identifier": identifier,
                        "grant_id": grant.id,
                        "title": grant.title,
                        "available": True,
                        "has_description": bool(grant.description),
                        "indexed_chunks": indexed,
                        "prepared": indexed > 0,
                    }
                )
        return {
            "experiment": self.manifest["id"],
            "total": len(rows),
            "available": sum(x["available"] for x in rows),
            "items": rows,
        }

    def _filtered(self, *, experiment_id=None, model=None, configuration_fingerprint=None, run_id=None, context_mode=None):
        rows = self.status()
        return [
            row
            for row in rows
            if (experiment_id is None or row["experiment_id"] == experiment_id)
            and (model is None or row["model"] == model)
            and (
                configuration_fingerprint is None
                or row["configuration_fingerprint"] == configuration_fingerprint
            )
            and (run_id is None or run_id in row["run_ids"])
            and (context_mode is None or row.get("context_mode") == context_mode)
        ]

    @staticmethod
    def _run_ids(attempts):
        ids = set()
        for attempt in attempts or []:
            if attempt.get("run_id"):
                ids.add(attempt["run_id"])
            ids.update(
                event.get("run_id")
                for event in attempt.get("reuse_events", [])
                if event.get("run_id")
            )
        return sorted(ids)

    def run(
        self,
        *,
        model,
        grant_ids=None,
        identifier=None,
        reasoning_effort=None,
        max_tokens=None,
        context_window=None,
        retry_failed=False,
        run_id="eval-001",
        context_mode="metadata",
        context_reference=None,
    ):
        limits = self.app.config.inference.per_role.get("classification", {})
        max_tokens = max_tokens or limits.get(
            "max_output_tokens", self.app.config.inference.max_output_tokens
        )
        context_window = context_window or limits.get(
            "context_tokens", self.app.config.inference.context_tokens
        )
        selected = self._selection()
        if identifier:
            selected = [item for item in selected if item[2] == str(identifier)]
        if grant_ids:
            wanted = set(grant_ids)
            selected = [item for item in selected if item[2] in wanted]

        frozen_reference = None
        if context_reference:
            if context_mode != "rag":
                raise ValueError("Los contextos congelados solo pueden utilizarse en modalidad rag.")
            frozen_reference = self._load_context_reference(context_reference)
            missing = [
                (source, identifier) for source, _stratum, identifier in selected
                if (source, str(identifier)) not in frozen_reference["items"]
            ]
            if missing:
                raise ValueError(f"La referencia congelada no contiene las convocatorias seleccionadas: {missing}.")

        runtime = ModelRuntime(self.app.config, self.app.sessions)
        retrieval = None
        if context_mode == "rag" and frozen_reference is None:
            from ..retrieval.service import CorpusRetrieval

            retrieval = CorpusRetrieval(
                self.app.config, self.app.sessions, self.app.ensure_embedding_provider()
            )
        provider_name = "codex_cli" if model.startswith(("gpt-", "astra")) else "ollama"
        provider = runtime.provider_for_model(
            model, reasoning_effort=reasoning_effort or ("high" if provider_name == "codex_cli" else None)
        )
        effective_limits = self.app.config.inference.timeout_seconds
        try:
            preflight_identity = self._preflight_identity(provider, provider_name, model)
            preflight_identity_error = None
        except Exception as exc:
            preflight_identity = None
            preflight_identity_error = {"type": type(exc).__name__, "message": str(exc)}
        preparation = None
        preparation_error = None
        if provider_name == "ollama" and preflight_identity_error is None:
            try:
                preparation = runtime.prepare_model(
                    provider,
                    model,
                    context_tokens=context_window,
                    timeout_seconds=effective_limits,
                )
            except Exception as exc:
                preparation_error = {"type": type(exc).__name__, "message": str(exc)}

        outputs = []
        for source, stratum, official_id in selected:
            with self.app.sessions() as session:
                grant = session.scalar(
                    select(Grant).where(
                        Grant.source_id == source, Grant.official_id == official_id
                    )
                )
                if grant is None:
                    outputs.append({"identifier": official_id, "status": "missing"})
                    continue
                reference_row = (
                    frozen_reference["items"].get((source, str(official_id)))
                    if frozen_reference else None
                )
                if frozen_reference and reference_row.get("grant_id") != grant.id:
                    raise ValueError(f"La convocatoria {official_id} ya no corresponde al grant de la referencia congelada.")
                if reference_row:
                    context = reference_row["context"]
                    context_trace = reference_row["context_trace"]
                else:
                    context, context_trace = build_classification_context(
                        grant,
                        mode=context_mode,
                        retrieval=retrieval,
                        context_window=context_window,
                        max_tokens=max_tokens,
                        documents_per_query=self.app.config.classification_context.documents_per_query,
                        safety_factor=self.safety_factor,
                        safety_margin_tokens=self.safety_margin_tokens,
                    )
                system_prompt, user_prompt = classification_prompt(context)
                prompt_fp = _fingerprint(
                    {
                        "classifier_version": CLASSIFIER_VERSION,
                        "system_prompt": system_prompt,
                        "user_prompt": user_prompt,
                        "output_schema": OUTPUT_SCHEMA,
                    }
                )
                if reference_row and prompt_fp != reference_row.get("prompt_fingerprint"):
                    raise ValueError(f"El prompt efectivo no coincide con la referencia congelada para {official_id}.")
                context_fp = (
                    _fingerprint(context)
                    if context_mode == "metadata"
                    else classification_context_fingerprint(context, context_trace)
                )
                effective_config = {
                    "experiment_id": self.manifest["id"],
                    "model": model,
                    "provider": provider_name,
                    "model_identity": preflight_identity,
                    "reasoning_effort": getattr(provider, "reasoning_effort", None),
                    "context_window": context_window,
                    "max_output_tokens": max_tokens,
                    "timeout_seconds": effective_limits,
                    "safety_factor": self.safety_factor,
                    "safety_margin_tokens": self.safety_margin_tokens,
                    "estimation_strategy_version": self.estimation_strategy_version,
                }
                if context_mode == "rag":
                    effective_config["context_mode"] = "rag"
                    effective_config["context_strategy"] = {
                        key: context_trace.get(key)
                        for key in (
                            "strategy_version", "query_set_version", "queries",
                            "retrieval_config", "retrieval_policy_version",
                        )
                    }
                config_fp = _fingerprint(effective_config)
                candidates = list(
                    session.scalars(
                        select(GrantClassification).where(
                            GrantClassification.grant_id == grant.id,
                            GrantClassification.context_fingerprint == context_fp,
                            GrantClassification.configuration_fingerprint == config_fp,
                            GrantClassification.prompt_version == prompt_fp,
                            GrantClassification.classifier_version == CLASSIFIER_VERSION,
                        )
                    )
                )
                completed = [row for row in candidates if row.status == "complete"]
                if len(completed) > 1:
                    outputs.append(
                        {
                            "identifier": official_id,
                            "status": "ambiguous_existing_results",
                            "classification_ids": [row.id for row in completed],
                        }
                    )
                    continue
                if completed:
                    previous = completed[0]
                    inference = session.get(ModelInference, previous.inference_id)
                    if inference and inference.attempts:
                        attempts = list(inference.attempts)
                        attempts[0] = dict(attempts[0])
                        events = list(attempts[0].get("reuse_events", []))
                        if not any(event.get("run_id") == run_id for event in events):
                            events.append(
                                {
                                    "experiment_id": self.manifest["id"],
                                    "run_id": run_id,
                                    "context_reference": {
                                        "run_id": frozen_reference["run_id"],
                                        "sha256": frozen_reference["sha256"],
                                        "context_fingerprint": context_fp,
                                    } if frozen_reference else None,
                                }
                            )
                        attempts[0]["reuse_events"] = events
                        inference.attempts = attempts
                        session.commit()
                    outputs.append(
                        {
                            "identifier": official_id,
                            "status": "reused",
                            "classification_id": previous.id,
                            "inference_id": previous.inference_id,
                            "configuration_fingerprint": config_fp,
                            "prompt_fingerprint": prompt_fp,
                        }
                    )
                    continue
                failed_rows = [row for row in candidates if row.status == "failed"]
                if failed_rows and not retry_failed:
                    outputs.append(
                        {
                            "identifier": official_id,
                            "status": "failed_retry_requires_flag",
                            "classification_id": failed_rows[-1].id,
                        }
                    )
                    continue
                config_id = "eval-" + config_fp[:32]
                grant_id = grant.id

            with self.app.sessions.begin() as session:
                if session.get(ModelConfiguration, config_id) is None:
                    session.add(
                        ModelConfiguration(
                            id=config_id,
                            purpose="classification_experiment",
                            model=model,
                            config=effective_config,
                            prompt_version=CLASSIFIER_VERSION,
                            contract_version=CLASSIFIER_VERSION,
                            active=False,
                        )
                    )

            started = time.perf_counter()
            try:
                if preflight_identity_error:
                    raise RuntimeError(f"No se pudo comprobar identidad del modelo: {preflight_identity_error}")
                if preparation_error:
                    raise RuntimeError(
                        f"Preparación del modelo fallida: {preparation_error}"
                    )
                outcome = classify_context(
                    context,
                    model,
                    provider,
                    max_tokens=max_tokens,
                    context_window=context_window,
                    safety_factor=self.safety_factor,
                    safety_margin_tokens=self.safety_margin_tokens,
                )
            except Exception as exc:
                outcome = {
                    "status": "failed",
                    "characterization": None,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                }
            latency = outcome.get("latency_ms") or (
                time.perf_counter() - started
            ) * 1000
            inference_id, classification_id = str(uuid.uuid4()), str(uuid.uuid4())
            effective_identity = outcome.get("effective_model") or {}
            effective_name = (
                effective_identity.get("name") or effective_identity.get("model")
                if isinstance(effective_identity, dict)
                else str(effective_identity or model)
            )
            if not effective_name and preparation_error is None:
                effective_name = model
            error = outcome.get("error")
            if outcome.get("status") == "completed" and not self._identity_matches(
                preflight_identity, effective_identity
            ):
                error = {
                    "type": "model_identity_changed",
                    "message": "La identidad efectiva del modelo difiere de la comprobada antes de inferir.",
                    "expected": preflight_identity,
                    "actual": effective_identity,
                }
            status = "complete" if outcome.get("status") == "completed" and not error else "failed"
            attempt = {
                "experiment_id": self.manifest["id"],
                "run_id": run_id,
                "provider": outcome.get("provider") or provider_name,
                "requested_model_identity": preflight_identity,
                "effective_model_identity": effective_identity,
                "provider_version": effective_identity.get("cli_version")
                if isinstance(effective_identity, dict)
                else None,
                "reasoning_effort": effective_config["reasoning_effort"],
                "prompt_fingerprint": prompt_fp,
                "context_fingerprint": context_fp,
                "configuration_fingerprint": config_fp,
                "effective_configuration": effective_config,
                "preparation": preparation,
                "preflight_identity_error": preflight_identity_error,
                "context": context,
                "context_mode": context_mode,
                "context_trace": context_trace,
                "frozen_context_reference": {
                    "run_id": frozen_reference["run_id"],
                    "sha256": frozen_reference["sha256"],
                    "classification_id": reference_row["classification_id"],
                    "inference_id": reference_row["inference_id"],
                    "context_fingerprint": context_fp,
                } if reference_row else None,
                "effective_prompt": {
                    "system": outcome.get("system_prompt", system_prompt),
                    "user": outcome.get("user_prompt", user_prompt),
                },
                "effective_parameters": outcome.get("effective_parameters"),
                "effective_schema": outcome.get("effective_schema"),
                "preflight": outcome.get("preflight"),
                "finish_reason": outcome.get("finish_reason"),
                "input_tokens": outcome.get("input_tokens"),
                "output_tokens": outcome.get("output_tokens"),
                "reasoning_tokens": outcome.get("reasoning_tokens"),
                "cached_input_tokens": outcome.get("cached_input_tokens"),
                "cache_write_input_tokens": outcome.get("cache_write_input_tokens"),
                "latency_ms": latency,
                "load_ms": outcome.get("load_ms"),
                "prompt_eval_ms": outcome.get("prompt_eval_ms"),
                "generation_ms": outcome.get("generation_ms"),
                "warnings": outcome.get("warnings", []),
                "error": error,
                "failure_category": (
                    "infrastructure" if preflight_identity_error
                    else "infrastructure" if preparation_error and isinstance(preparation_error.get("type"), str) and preparation_error["type"].startswith(("Connect", "ReadTimeout", "ConnectTimeout"))
                    else "technical_incompatibility" if preparation_error
                    else "technical_incompatibility" if error and error.get("type") in {
                        "model_identity_changed", "gpu_not_confirmed", "gpu_context_mismatch",
                        "gpu_postcheck_failed", "gpu_context_postcheck_failed",
                        "provider_schema_incompatible",
                    }
                    else "inference_failure" if error
                    else None
                ),
                "raw_response": outcome.get("raw_response"),
            }
            with self.app.sessions.begin() as session:
                session.add(
                    ModelInference(
                        id=inference_id,
                        configuration_id=config_id,
                        requested_model=model,
                        effective_model=effective_name,
                        tokens_input=outcome.get("input_tokens"),
                        tokens_output=outcome.get("output_tokens"),
                        latency_ms=latency,
                        status=status,
                        error=json.dumps(error, ensure_ascii=False) if error else None,
                        attempts=[attempt],
                    )
                )
                session.flush()
                session.add(
                    GrantClassification(
                        id=classification_id,
                        grant_id=grant_id,
                        model_id=effective_name or model,
                        prompt_version=prompt_fp,
                        classifier_version=CLASSIFIER_VERSION,
                        configuration_fingerprint=config_fp,
                        context_fingerprint=context_fp,
                        status=status,
                        inference_id=inference_id,
                        result=outcome.get("characterization") or {},
                    )
                )
            outputs.append(
                {
                    "identifier": official_id,
                    "status": status,
                    "classification_id": classification_id,
                    "inference_id": inference_id,
                    "effective_model": effective_name,
                    "configuration_fingerprint": config_fp,
                    "prompt_fingerprint": prompt_fp,
                    "prompt_fingerprint": prompt_fp,
                    "context_fingerprint": context_fp,
                    "latency_ms": latency,
                    "error": error,
                }
            )
        return {
            "experiment_id": self.manifest["id"],
            "run_id": run_id,
            "model": model,
            "results": outputs,
        }

    @staticmethod
    def _preflight_identity(provider, provider_name, model):
        if provider_name == "ollama":
            installed = next(
                (
                    item
                    for item in provider.list_models()
                    if item.get("name") == model or item.get("model") == model
                ),
                None,
            )
            if installed is None:
                raise RuntimeError(
                    f"El modelo {model} no está instalado; no se descargará automáticamente."
                )
            return {
                "name": installed.get("name") or installed.get("model"),
                "digest": installed.get("digest"),
            }
        return {
            "name": model,
            "cli_version": provider._cli_version(),
        }

    @staticmethod
    def _identity_matches(expected, actual):
        if not isinstance(expected, dict) or not isinstance(actual, dict):
            return False
        for key in ("name", "digest", "cli_version"):
            if expected.get(key) is not None and actual.get(key) != expected[key]:
                return False
        return True

    def status(
        self,
        *,
        experiment_id=None,
        model=None,
        configuration_fingerprint=None,
        run_id=None,
        context_mode=None,
    ):
        with self.app.sessions() as session:
            pairs = session.execute(
                select(GrantClassification, ModelInference, ModelConfiguration, Grant)
                .join(ModelInference, ModelInference.id == GrantClassification.inference_id)
                .join(ModelConfiguration, ModelConfiguration.id == ModelInference.configuration_id)
                .join(Grant, Grant.id == GrantClassification.grant_id)
                .where(ModelConfiguration.purpose == "classification_experiment")
                .order_by(GrantClassification.created_at)
            ).all()
            result = []
            for classification, inference, configuration, grant in pairs:
                experiment = configuration.config.get("experiment_id") or configuration.config.get("experiment")
                attempts = inference.attempts or []
                run_ids = self._run_ids(attempts)
                if experiment_id and experiment != experiment_id:
                    continue
                if model and inference.requested_model != model:
                    continue
                if configuration_fingerprint and classification.configuration_fingerprint != configuration_fingerprint:
                    continue
                if run_id and run_id not in run_ids:
                    continue
                attempt = attempts[0] if attempts else {}
                if context_mode and attempt.get("context_mode", "metadata") != context_mode:
                    continue
                result.append(
                    {
                        "classification_id": classification.id,
                        "inference_id": inference.id,
                        "grant_id": grant.id,
                        "source": grant.source_id,
                        "identifier": grant.official_id,
                        "title": grant.title,
                        "experiment_id": experiment,
                        "model": inference.requested_model,
                        "effective_model": inference.effective_model,
                        "effective_model_identity": attempt.get("effective_model_identity"),
                        "provider": attempt.get("provider"),
                        "status": classification.status,
                        "configuration_fingerprint": classification.configuration_fingerprint,
                        "prompt_fingerprint": classification.prompt_version,
                        "context_fingerprint": classification.context_fingerprint,
                        "run_ids": run_ids,
                        "latency_ms": inference.latency_ms,
                        "tokens_input": inference.tokens_input,
                        "tokens_output": inference.tokens_output,
                        "tokens_reasoning": attempt.get("reasoning_tokens"),
                        "attempt": attempt,
                        "context_mode": attempt.get("context_mode", "metadata"),
                        "result": classification.result,
                    }
                )
            return result

    def export(
        self,
        path,
        *,
        experiment_id=None,
        model=None,
        configuration_fingerprint=None,
        run_id=None,
        context_mode=None,
        identifiers=None,
        strict=True,
        review_xlsx=None,
        report_path=None,
        seed=20261212,
    ):
        rows = self._filtered(
            experiment_id=experiment_id,
            model=model,
            configuration_fingerprint=configuration_fingerprint,
            run_id=run_id,
            context_mode=context_mode,
        )
        expected = {
            (source, identifier)
            for source, _stratum, identifier in self._selection()
            if identifiers is None or identifier in {str(x) for x in identifiers}
        }
        if identifiers is not None:
            rows = [row for row in rows if row["identifier"] in {str(x) for x in identifiers}]
        complete_rows = [row for row in rows if row["status"] == "complete"]
        issues = {"missing": [], "incomplete": [], "ambiguous": [], "errors": []}
        grouped = defaultdict(list)
        for row in rows:
            grouped[(row["grant_id"], row["configuration_fingerprint"])].append(row)
            if row["status"] != "complete":
                issues["errors"].append(
                    {"identifier": row["identifier"], "status": row["status"], "classification_id": row["classification_id"]}
                )
        for group in grouped.values():
            successful = [row for row in group if row["status"] == "complete"]
            if not successful:
                issues["incomplete"].append(
                    {"identifier": group[0]["identifier"], "configuration_fingerprint": group[0]["configuration_fingerprint"]}
                )
            if len(successful) > 1:
                issues["ambiguous"].append(
                    {
                        "identifier": group[0]["identifier"],
                        "configuration_fingerprint": group[0]["configuration_fingerprint"],
                        "classification_ids": [row["classification_id"] for row in group],
                    }
                )
        represented = {(row["source"], row["identifier"]) for row in complete_rows}
        issues["missing"] = [
            {"source": source, "identifier": identifier}
            for source, identifier in sorted(expected - represented)
        ]
        allowed = {
            (row["grant_id"], row["configuration_fingerprint"])
            for group in grouped.values()
            for row in group
            if row["status"] == "complete"
            and sum(item["status"] == "complete" for item in group) == 1
        }
        exported = [
            {
                key: value
                for key, value in row.items()
                if key not in {"attempt", "result"}
            }
            | {
                "context_mode": row.get("context_mode", "metadata"),
                "context": row["attempt"].get("context"),
                "context_trace": row["attempt"].get("context_trace"),
                    "inference_trace": {
                        key: row["attempt"].get(key)
                        for key in (
                            "provider", "provider_version", "requested_model_identity",
                            "effective_configuration",
                            "effective_model_identity", "reasoning_effort", "effective_parameters",
                            "effective_schema", "effective_prompt", "preflight", "input_tokens", "output_tokens",
                            "finish_reason",
                            "reasoning_tokens", "cached_input_tokens", "cache_write_input_tokens",
                            "latency_ms", "load_ms", "prompt_eval_ms", "generation_ms",
                            "warnings", "error", "prompt_fingerprint", "context_fingerprint",
                            "failure_category", "frozen_context_reference",
                        )
                    },
                "result": {field: row["result"].get(field) for field in FIELDS},
            }
            for row in complete_rows
            if (row["grant_id"], row["configuration_fingerprint"]) in allowed
        ]
        if strict and any(issues[key] for key in ("missing", "incomplete", "ambiguous")):
            raise ValueError(
                "Exportación incompleta o ambigua: "
                + json.dumps(issues, ensure_ascii=False)
            )
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        quality = self._quality_summary(exported, issues)
        try:
            revision = subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5
            ).stdout.strip()
            patch_bytes = subprocess.run(
                ["git", "diff", "HEAD"], capture_output=True, timeout=5
            ).stdout
            dirty = bool(
                subprocess.run(
                    ["git", "status", "--porcelain"], capture_output=True, text=True, timeout=5
                ).stdout.strip()
            )
        except (OSError, subprocess.SubprocessError):
            revision = None
            patch_bytes = b""
            dirty = None
        reproducibility = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "code_revision": revision,
            "working_tree_dirty": dirty,
            "source_patch_sha256": hashlib.sha256(patch_bytes).hexdigest(),
            "execution_sources_sha256": _source_fingerprint(
                [
                    "src/public_grants/classification/evaluation.py",
                    "src/public_grants/classification/service.py",
                    "src/public_grants/llm/runtime.py",
                    "src/public_grants/llm/providers.py",
                    "src/public_grants/cli.py",
                ]
            ),
            "selection_file": str(self.manifest_path),
            "selection_sha256": hashlib.sha256(self.manifest_path.read_bytes()).hexdigest(),
            "selection_count": len(expected),
            "experiment_id": experiment_id,
            "model": model,
            "configuration_fingerprint": configuration_fingerprint,
            "run_id": run_id,
            "seed": seed,
            "prompt_fingerprints": sorted({row["prompt_fingerprint"] for row in exported}),
            "context_fingerprints": sorted({row["context_fingerprint"] for row in exported}),
            "configuration_fingerprints": sorted({row["configuration_fingerprint"] for row in exported}),
            "effective_models": sorted(
                {json.dumps(row["effective_model_identity"], sort_keys=True) for row in exported}
            ),
            "reference_status": "provisional_pending_human_review",
        }
        payload = {
            "experiment_id": experiment_id,
            "model": model,
            "configuration_fingerprint": configuration_fingerprint,
            "run_id": run_id,
            "count": len(exported),
            "issues": issues,
            "quality": quality,
            "reproducibility": reproducibility,
            "items": exported,
        }
        destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if report_path:
            report = Path(report_path)
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({"quality": quality, "issues": issues, "reproducibility": reproducibility}, ensure_ascii=False, indent=2), encoding="utf-8")
        review = self._export_review_xlsx(exported, review_xlsx, seed) if review_xlsx else None
        return {
            "exported": len(exported),
            "path": str(path),
            "issues": issues,
            "quality": quality,
            "reproducibility": reproducibility,
            "report_path": str(report_path) if report_path else None,
            "review": review,
        }

    @staticmethod
    def _quality_summary(rows, issues):
        by_field = {}
        for field in FIELDS:
            values = [row["result"].get(field) for row in rows]
            by_field[field] = {
                "informados": sum(not _is_abstention(value) for value in values),
                "listas_vacias": sum(value == [] for value in values),
                "unknown": sum(value == "unknown" for value in values),
                "total": len(values),
            }
        latencies = [row["latency_ms"] for row in rows if isinstance(row["latency_ms"], (int, float))]
        input_tokens = [row["tokens_input"] for row in rows if isinstance(row["tokens_input"], int)]
        output_tokens = [row["tokens_output"] for row in rows if isinstance(row["tokens_output"], int)]
        reasoning_tokens = [row["tokens_reasoning"] for row in rows if isinstance(row["tokens_reasoning"], int)]
        mean = lambda values: sum(values) / len(values) if values else None
        return {
            "characterizations": len(rows),
            "annotations": len(rows) * len(FIELDS),
            "fields": by_field,
            "inference_errors": len(issues["errors"]),
            "latency_ms": {"count": len(latencies), "mean": mean(latencies), "median": statistics.median(latencies) if latencies else None, "total": sum(latencies)},
            "input_tokens": {"count": len(input_tokens), "mean": mean(input_tokens), "total": sum(input_tokens)},
            "output_tokens": {"count": len(output_tokens), "mean": mean(output_tokens), "total": sum(output_tokens)},
            "reasoning_tokens": {"count": len(reasoning_tokens), "mean": mean(reasoning_tokens), "total": sum(reasoning_tokens)},
        }

    @staticmethod
    def _export_review_xlsx(rows, path, seed):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
        from openpyxl.worksheet.datavalidation import DataValidation

        if not path:
            return None
        rng = random.Random(seed)
        chosen = []
        source_targets = {"sedia": 0, "bdns": 0}
        for field_index, field in enumerate(FIELDS):
            quotas = {"sedia": 2 if field_index < 4 else 3, "bdns": 3 if field_index < 4 else 2}
            field_rows = [row for row in rows if field in row["result"]]
            by_source = {
                source: [row for row in field_rows if row["source"] == source]
                for source in quotas
            }
            picked = []
            for source, quota in quotas.items():
                pool = by_source[source][:]
                rng.shuffle(pool)
                abstains = [row for row in pool if _is_abstention(row["result"][field])]
                informed = [row for row in pool if not _is_abstention(row["result"][field])]
                if quota >= 2 and abstains and informed:
                    picked.extend([abstains.pop(), informed.pop()])
                    pool = [row for row in pool if row not in picked]
                remaining = [row for row in pool if row not in picked]
                picked.extend(remaining[: max(0, quota - sum(1 for row in picked if row["source"] == source))])
                if sum(1 for row in picked if row["source"] == source) < quota:
                    raise ValueError(f"No hay suficientes anotaciones {source} para {field}.")
            picked = picked[:5]
            rng.shuffle(picked)
            for row in picked:
                source_targets[row["source"]] += 1
                attempt = row.get("context")
                chosen.append(
                    {
                        "anotacion_id": f"{row['classification_id']}:{field}",
                        "source": row["source"],
                        "identifier": row["identifier"],
                        "title": row["title"],
                        "field": field,
                        "value": json.dumps(row["result"][field], ensure_ascii=False),
                        "context": json.dumps(attempt, ensure_ascii=False),
                        "classification_id": row["classification_id"],
                        "inference_id": row["inference_id"],
                    }
                )
        book = Workbook()
        sheet = book.active
        sheet.title = "Revisión humana"
        headers = [
            "Identificador de anotación", "Fuente", "ID convocatoria", "Título",
            "Campo", "Valor Astra", "Contexto exacto", "ID caracterización",
            "ID inferencia", "Valoración humana", "Valor corregido", "Observaciones",
        ]
        sheet.append(headers)
        for item in chosen:
            sheet.append(
                [
                    item["anotacion_id"], item["source"], item["identifier"], item["title"],
                    item["field"], item["value"], item["context"], item["classification_id"],
                    item["inference_id"], "pendiente", "", "",
                ]
            )
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E78")
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        widths = [38, 12, 42, 48, 24, 55, 80, 38, 38, 24, 55, 60]
        for index, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        validation = DataValidation(
            type="list",
            formula1='"pendiente,correcto,parcialmente correcto,incorrecto,indeterminado"',
            allow_blank=False,
        )
        sheet.add_data_validation(validation)
        validation.add(f"J2:J{sheet.max_row}")
        for row_cells in sheet.iter_rows(min_row=2):
            for cell in row_cells:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        metadata = book.create_sheet("Metadatos")
        metadata.append(["seed", seed])
        metadata.append(["anotaciones", len(chosen)])
        metadata.append(["SEDIA", source_targets["sedia"]])
        metadata.append(["BDNS", source_targets["bdns"]])
        metadata.append(["experimento", rows[0]["experiment_id"] if rows else ""])
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        book.save(path)
        return {
            "path": str(path),
            "annotations": len(chosen),
            "seed": seed,
            "by_source": dict(source_targets),
            "by_field": dict(Counter(item["field"] for item in chosen)),
        }


def _is_abstention(value):
    return value == "unknown" or value == [] or value is None or value == ""


def _source_fingerprint(paths):
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.encode())
        digest.update(b"\0")
        digest.update(Path(path).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()
