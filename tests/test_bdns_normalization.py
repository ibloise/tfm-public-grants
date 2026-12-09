from sqlalchemy import select

from corpus_fixture import build
from public_grants.catalog.normalization import normalize_bdns
from public_grants.persistence.models import AcquisitionError, Grant


def test_normalize_bdns_detail_response_extracts_scalars_and_keeps_raw_payload():
    raw = {
        "id": 608268,
        "codigoBDNS": "406718",
        "descripcion": "Ayudas de I+D",
        "organo": {
            "nivel1": "CASTILLA Y LEÓN",
            "nivel2": "Instituto de Competitividad",
            "nivel3": "Dirección de Innovación",
        },
        "instrumentos": [{"descripcion": "Subvención"}, {"descripcion": "Préstamo"}],
        "presupuestoTotal": 350000,
    }

    normalized = normalize_bdns(raw)

    assert normalized["awarding_body"] == "Dirección de Innovación"
    assert normalized["program"] == "Subvención; Préstamo"
    assert normalized["source_metadata"] == raw


def test_failed_new_grant_persistence_records_error_without_foreign_key(tmp_path):
    pipe, engine = build(tmp_path)
    pipe.clients["bdns"].get_call = lambda identifier: {
        "codigoBDNS": identifier,
        "descripcion": "Convocatoria estructurada",
        "organo": {"nivel1": "Estado", "nivel2": "Ministerio"},
        "instrumentos": [{"descripcion": "Subvención"}],
        "documentos": [],
    }

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    def fail_new_grant_flush(session, flush_context, instances):
        if any(
            isinstance(item, Grant) and item.official_id == "B-1"
            for item in session.new
        ):
            raise RuntimeError("fallo sintético de persistencia")

    event.listen(Session, "before_flush", fail_new_grant_flush)

    try:
        result = pipe.acquire(source="bdns", identifier="B-1")
    finally:
        event.remove(Session, "before_flush", fail_new_grant_flush)

    original = pipe.sessions

    assert result["acquired"] == 0
    assert len(result["errors"]) == 1
    with original() as session:
        assert (
            session.scalar(select(Grant.id).where(Grant.official_id == "B-1")) is None
        )
        error = session.scalar(select(AcquisitionError))
        assert error.grant_id is None
        assert "source=bdns" in error.detail and "official_id=B-1" in error.detail
        assert "fallo sintético" in error.detail
    engine.dispose()
