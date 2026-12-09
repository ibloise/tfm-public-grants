"""Reglas temporales comunes para convocatorias."""

from datetime import date, datetime


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def temporal_status(record, today: date | None = None) -> str:
    """Devuelve open/upcoming/closed/unknown; cancelaciones son oficiales.

    El indicador de plazo indefinido no sustituye al estado temporal. Una sola
    fecha aporta solo esa frontera, salvo que el estado oficial confirme apertura.
    """
    today = today or date.today()
    get = (
        (lambda k: getattr(record, k, None))
        if not isinstance(record, dict)
        else record.get
    )
    official = str(get("official_status") or get("status") or "").strip().casefold()
    if any(
        x in official for x in ("cancel", "anulad", "revocad", "retirad", "desierta")
    ):
        return "closed"
    opening = _as_date(get("opening_at") or get("opening_date"))
    closing = _as_date(get("closing_at") or get("closing_date"))
    if opening and opening > today:
        return "upcoming"
    if closing and closing < today:
        return "closed"
    explicitly_open = official in {
        "open",
        "abierta",
        "abierto",
        "open for submission",
        "active",
        "activo",
    }
    if explicitly_open:
        if opening and opening > today:
            return "upcoming"
        if closing and closing < today:
            return "closed"
        return "open"
    if opening and closing:
        return (
            "open"
            if opening <= today <= closing
            else ("upcoming" if today < opening else "closed")
        )
    return "unknown"


def officially_cancelled(record) -> bool:
    get = (
        (lambda k: getattr(record, k, None))
        if not isinstance(record, dict)
        else record.get
    )
    official = str(get("official_status") or get("status") or "").strip().casefold()
    return any(
        x in official for x in ("cancel", "anulad", "revocad", "retirad", "desierta")
    )
