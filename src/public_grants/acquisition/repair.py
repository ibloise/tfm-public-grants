"""Reparaciones explícitas e idempotentes del catálogo BDNS."""

from sqlalchemy import select

from ..persistence.models import Grant

BDNS_IDENTIFIER_REPAIRS = {
    "1078288": "876727",
    "1098560": "896999",
    "1127290": "925729",
}


def repair_bdns_identifiers(sessions):
    """Corrige códigos internos conocidos usando codigoBDNS del payload original.

    Una sola transacción actualiza las mismas filas Grant, por lo que conserva
    UUID, capturas y todas las relaciones. Cualquier discrepancia o colisión
    aborta el lote completo.
    """
    repaired = []
    with sessions.begin() as session:
        rows = list(
            session.scalars(
                select(Grant).where(
                    Grant.source_id == "bdns",
                    Grant.official_id.in_(BDNS_IDENTIFIER_REPAIRS),
                )
            )
        )
        changes = []
        for grant in rows:
            expected = BDNS_IDENTIFIER_REPAIRS[grant.official_id]
            metadata = grant.source_metadata or {}
            official_code = metadata.get("codigoBDNS")
            if str(official_code or "") != expected:
                raise ValueError(
                    f"El payload de {grant.official_id} no confirma codigoBDNS={expected}"
                )
            changes.append((grant, expected))

        for grant, official_code in changes:
            conflict = session.scalar(
                select(Grant.id).where(
                    Grant.source_id == "bdns",
                    Grant.official_id == official_code,
                    Grant.id != grant.id,
                )
            )
            if conflict:
                raise ValueError(
                    f"Conflicto de unicidad para el codigoBDNS {official_code}"
                )

        for grant, official_code in changes:
            previous = grant.official_id
            grant.official_id = official_code
            repaired.append(
                {"grant_id": grant.id, "from": previous, "to": official_code}
            )
    return {"status": "complete", "repaired": repaired, "count": len(repaired)}
