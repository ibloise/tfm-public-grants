"""Contrato común y utilidades para eventos de progreso del corpus."""

from __future__ import annotations

from datetime import datetime, timezone


def progress_event(stage: str, status: str, **fields) -> dict:
    """Construye un evento pequeño, serializable e independiente de la interfaz."""
    return {
        "event": "corpus.progress",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "status": status,
        **fields,
    }


def emit_progress(callback, stage: str, status: str, **fields) -> None:
    if callback:
        callback(progress_event(stage, status, **fields))
