"""Resolución de caracterizaciones compatibles con la configuración activa."""

import json
from hashlib import sha256

from sqlalchemy import select

from ..persistence.models import GrantClassification, ModelInference


def _fingerprint(value):
    return sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode()
    ).hexdigest()


def resolve_characterization(session, grant, application=None, *, context_fingerprint=None, configuration_fingerprint=None):
    """Devuelve solo el resultado de clasificación vigente y compatible."""
    from .context import bounded_classification_context

    limits = (
        application.inference.per_role.get("classification", {}) if application else {}
    )
    if application and application.classification_context.mode == "rag":
        # El catálogo puede reutilizar la última caracterización RAG compatible
        # sin efectuar búsquedas documentales para reconstruir su contexto.
        query = select(GrantClassification).where(
            GrantClassification.grant_id == grant.id,
            GrantClassification.prompt_version == "classification-v2",
            GrantClassification.classifier_version == "classification-v2",
            GrantClassification.status == "complete",
        )
        if context_fingerprint is not None:
            query = query.where(GrantClassification.context_fingerprint == context_fingerprint)
            if configuration_fingerprint is not None:
                query = query.where(
                    GrantClassification.configuration_fingerprint == configuration_fingerprint
                )
        model = application.models.classification
        for row in session.scalars(query.order_by(GrantClassification.created_at.desc())):
            if row.model_id != model and not row.model_id.startswith(model + "@"):
                continue
            inference = session.get(ModelInference, row.inference_id) if row.inference_id else None
            if (
                inference
                and inference.status == "complete"
                and inference.effective_model == row.model_id
                and (inference.attempts or [{}])[0].get("context_mode") == "rag"
            ):
                return row
        return None

    context = bounded_classification_context(
        grant,
        context_window=limits.get(
            "context_tokens",
            application.inference.context_tokens if application else 8192,
        ),
        max_tokens=limits.get(
            "max_output_tokens",
            application.inference.max_output_tokens if application else 1200,
        ),
    )
    config_fp = ""
    if application:
        limits = application.inference.per_role.get("classification", {})
        config_fp = _fingerprint(
            {
                "model": application.models.classification,
                "prompt": "classification-v2",
                "context_tokens": limits.get(
                    "context_tokens", application.inference.context_tokens
                ),
                "max_output_tokens": limits.get(
                    "max_output_tokens", application.inference.max_output_tokens
                ),
            }
        )
    query = select(GrantClassification).where(
        GrantClassification.grant_id == grant.id,
        GrantClassification.context_fingerprint == _fingerprint(context),
        GrantClassification.prompt_version == "classification-v2",
        GrantClassification.classifier_version == "classification-v2",
        GrantClassification.status == "complete",
        GrantClassification.configuration_fingerprint == config_fp,
    )
    rows = list(session.scalars(query.order_by(GrantClassification.created_at.desc())))
    if application:
        model = application.models.classification
        for row in rows:
            inference = (
                session.get(ModelInference, row.inference_id)
                if row.inference_id
                else None
            )
            if (
                (row.model_id == model or row.model_id.startswith(model + "@"))
                and inference
                and inference.status == "complete"
                and inference.effective_model == row.model_id
            ):
                return row
        return None
    return rows[0] if rows else None
