"""Normalización de metadatos oficiales de las fuentes admitidas."""

from datetime import date, datetime, timezone


def _date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time(), tzinfo=timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(
            value / 1000 if value > 10**11 else value, timezone.utc
        )
    if isinstance(value, str):
        value = value.strip()
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            try:
                return datetime.combine(
                    date.fromisoformat(value[:10]),
                    datetime.min.time(),
                    tzinfo=timezone.utc,
                )
            except ValueError:
                return None
    return None


def _safe_num(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _records(value):
    if not isinstance(value, dict):
        return []
    records = value.get("content") or value.get("results") or []
    return records if isinstance(records, list) else []


def normalize_bdns(raw):
    """Mapea el detalle BDNS conservando el payload recibido íntegro."""
    raw = _mapping(raw)
    organo = _mapping(raw.get("organo"))
    awarding_body = raw.get("organo")
    if isinstance(awarding_body, dict):
        awarding_body = next(
            (
                organo[key]
                for key in ("nivel3", "nivel2", "nivel1")
                if isinstance(organo.get(key), str) and organo[key].strip()
            ),
            None,
        )

    programa = raw.get("programa")
    if isinstance(programa, dict):
        programa = programa.get("descripcion")
    if isinstance(programa, list):
        descriptions = [
            item["descripcion"].strip()
            for item in programa
            if isinstance(item, dict)
            and isinstance(item.get("descripcion"), str)
            and item["descripcion"].strip()
        ]
        programa = "; ".join(descriptions) or None
    if not isinstance(programa, str):
        instrumentos = raw.get("instrumentos")
        if isinstance(instrumentos, list):
            descriptions = [
                item["descripcion"].strip()
                for item in instrumentos
                if isinstance(item, dict)
                and isinstance(item.get("descripcion"), str)
                and item["descripcion"].strip()
            ]
            programa = "; ".join(descriptions) or None

    return {
        "official_id": str(raw.get("codigoBDNS") or ""),
        "title": raw.get("descripcion"),
        "description": raw.get("descripcion"),
        "program": programa if isinstance(programa, str) else None,
        "awarding_body": awarding_body if isinstance(awarding_body, str) else None,
        "opening_at": _date(raw.get("fechaInicioSolicitud")),
        "closing_at": _date(raw.get("fechaFinSolicitud")),
        # ``abierto`` describe disponibilidad continuada, no necesariamente
        # la semántica del plazo para la evaluación del sistema.
        "indefinite_deadline": None,
        "deadline_original": {
            "textInicio": raw.get("textInicio"),
            "textFin": raw.get("textFin"),
            "fechaInicioSolicitud": raw.get("fechaInicioSolicitud"),
            "fechaFinSolicitud": raw.get("fechaFinSolicitud"),
            "abierto": raw.get("abierto"),
        },
        "official_status": raw.get("estado"),
        "budget_amount": _safe_num(raw.get("presupuestoTotal")),
        "currency": raw.get("moneda"),
        "official_url": raw.get("url"),
        "source_metadata": raw,
    }


def normalize_sedia(identifier, variants):
    """Normaliza campos disponibles sin descartar documentos, idioma ni variantes."""
    first = _mapping(variants[0]) if variants else {}
    metadata = _mapping(first.get("metadata"))

    def pick(*keys):
        for key in keys:
            value = metadata.get(key, first.get(key))
            if isinstance(value, list):
                value = value[0] if value else None
            if value not in (None, ""):
                return value
        return None

    opening = pick("startDate", "openingDate", "start_date")
    closing = pick("deadlineDate", "deadline", "deadlineDateText")
    return {
        "official_id": str(identifier),
        "title": pick("title", "title_en", "name"),
        "description": pick("description", "description_en", "summary"),
        "program": pick("frameworkProgramme", "programme"),
        "awarding_body": pick("author", "organisation", "callIdentifier"),
        "opening_at": _date(opening),
        "closing_at": _date(closing),
        "indefinite_deadline": None,
        "deadline_original": {"startDate": opening, "deadlineDate": closing},
        "official_status": pick("status"),
        "budget_amount": _safe_num(pick("budget", "budgetAmount")),
        "currency": pick("currency"),
        "official_url": pick("url", "link"),
        "source_metadata": {"primary": first, "variants": variants},
    }
