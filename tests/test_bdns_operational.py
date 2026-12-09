from sqlalchemy import select

from corpus_fixture import build
from public_grants.acquisition.repair import repair_bdns_identifiers
from public_grants.catalog.normalization import normalize_bdns
from public_grants.persistence.models import (
    DocumentObject,
    DocumentReference,
    Grant,
    GrantCapture,
    Source,
)


def _detail(identifier="876727"):
    return {
        "id": 1078288,
        "codigoBDNS": identifier,
        "descripcion": "Texto API breve, no bases completas",
        "organo": {
            "nivel1": "ESTADO",
            "nivel2": "MINISTERIO DE CIENCIA",
            "nivel3": "DIRECCIÓN GENERAL DE INVESTIGACIÓN",
        },
        "abierto": True,
        "documentos": [
            {
                "id": 1511117,
                "descripcion": "Texto en castellano de la convocatoria",
                "nombreFic": "convocatoria.pdf",
                "long": 15,
                "datMod": "2026-08-20",
                "datPublicacion": "2026-08-19",
            },
            {
                "id": 1511118,
                "descripcion": "Anexo",
                "nombreFic": "anexo.pdf",
                "long": 15,
                "datMod": "2026-08-21",
                "datPublicacion": "2026-08-20",
            },
        ],
        "anuncios": [
            {
                "numAnuncio": 7231,
                "titulo": "Extracto oficial",
                "tituloLeng": "Extracto cooficial",
                "texto": "<p>Texto español.</p>",
                "textoLeng": "<p>Texto cooficial.</p>",
                "url": "https://example.invalid/extracto",
                "desDiarioOficial": "BOE",
                "datPublicacion": "2026-08-20",
            }
        ],
        "descripcionBasesReguladoras": "Orden reguladora",
        "urlBasesReguladoras": "https://example.invalid/bases.pdf",
    }


def _select_identifier(pipe, identifier):
    pipe.manifest.sources["bdns"].selection["identifiers"] = [identifier]


def test_normalization_uses_public_code_and_does_not_infer_indefinite_deadline():
    raw = _detail()
    normalized = normalize_bdns(raw)
    assert normalized["official_id"] == "876727"
    assert normalized["awarding_body"] == "DIRECCIÓN GENERAL DE INVESTIGACIÓN"
    assert normalized["indefinite_deadline"] is None
    assert normalized["deadline_original"]["abierto"] is True
    assert normalized["source_metadata"] is raw
    assert normalize_bdns({"id": 123})["official_id"] == ""
    assert (
        normalize_bdns({"numeroConvocatoria": "876727", "id": 1078288})["official_id"]
        == ""
    )


def test_detail_downloads_each_integer_document_and_keeps_extracts_and_bases(tmp_path):
    pipe, engine = build(tmp_path)
    _select_identifier(pipe, "876727")
    raw = _detail()
    client = pipe.clients["bdns"]
    client.get_call = lambda identifier: raw
    downloaded = []

    def download(document_id):
        downloaded.append(document_id)
        return b"%PDF-1.7\n123456"

    client.download_document = download
    result = pipe.acquire(source="bdns", identifier="876727")
    assert downloaded == [1511117, 1511118]
    assert result["status"] == "partial"
    with pipe.sessions() as session:
        grant = session.scalar(select(Grant).where(Grant.official_id == "876727"))
        capture = session.scalar(
            select(GrantCapture).where(GrantCapture.grant_id == grant.id)
        )
        refs = list(
            session.scalars(
                select(DocumentReference).where(
                    DocumentReference.capture_id == capture.id
                )
            )
        )
        by_role = {}
        for ref in refs:
            by_role.setdefault(ref.role, []).append(ref)
        assert capture.document_coverage == "complete"
        assert capture.regulatory_coverage == "partial"
        assert all(ref.object_id for ref in by_role["official_document"])
        assert {ref.metadata_json["id"] for ref in by_role["official_document"]} == {
            1511117,
            1511118,
        }
        first_attachment = by_role["official_document"][0]
        assert first_attachment.metadata_json["nombreFic"] == "convocatoria.pdf"
        assert first_attachment.metadata_json["publication_date"] == "2026-08-19"
        assert len(by_role["official_announcement"]) == 2
        spanish = next(
            ref
            for ref in by_role["official_announcement"]
            if ref.metadata_json["source_field"] == "texto"
        )
        coofficial = next(
            ref
            for ref in by_role["official_announcement"]
            if ref.metadata_json["source_field"] == "textoLeng"
        )
        assert spanish.metadata_json["original_text"] == "<p>Texto español.</p>"
        assert spanish.metadata_json["numAnuncio"] == 7231
        assert coofficial.metadata_json["language"] == "lengua_cooficial"
        bases = by_role["regulatory_reference"][0]
        assert bases.object_id is None
        assert bases.url == "https://example.invalid/bases.pdf"
        assert "security_policy" in bases.metadata_json["exclusion_reason"]
        assert session.get(DocumentObject, spanish.object_id) is not None
    engine.dispose()


def test_code_mismatch_is_rejected_without_using_internal_id(tmp_path):
    pipe, engine = build(tmp_path)
    _select_identifier(pipe, "876727")
    pipe.clients["bdns"].get_call = lambda identifier: _detail("999999")
    result = pipe.acquire(source="bdns", identifier="876727")
    assert result["status"] == "partial"
    assert "no coincide" in result["errors"][0]["error"]
    with pipe.sessions() as session:
        assert (
            session.scalar(select(Grant).where(Grant.official_id == "1078288")) is None
        )
        assert (
            session.scalar(select(Grant).where(Grant.official_id == "999999")) is None
        )
    engine.dispose()


def test_size_mismatch_is_traced_and_keeps_attachment_coverage_partial(tmp_path):
    pipe, engine = build(tmp_path)
    _select_identifier(pipe, "876727")
    raw = _detail()
    raw["documentos"] = [raw["documentos"][0]]
    pipe.clients["bdns"].get_call = lambda identifier: raw
    pipe.clients["bdns"].download_document = lambda document_id: b"%PDF-1.7\nshort"
    result = pipe.acquire(source="bdns", identifier="876727")
    assert result["status"] == "partial"
    with pipe.sessions() as session:
        capture = session.scalar(select(GrantCapture))
        ref = session.scalar(
            select(DocumentReference).where(
                DocumentReference.role == "official_document"
            )
        )
        assert capture.document_coverage == "partial"
        assert ref.object_id is None
        assert "size_mismatch" in ref.metadata_json["discrepancy"]
    engine.dispose()


def test_format_mismatch_is_recorded_without_publishing_attachment(tmp_path):
    pipe, engine = build(tmp_path)
    _select_identifier(pipe, "876727")
    raw = _detail()
    raw["documentos"] = [raw["documentos"][0]]
    raw["documentos"][0]["long"] = 14
    pipe.clients["bdns"].get_call = lambda identifier: raw
    pipe.clients["bdns"].download_document = lambda document_id: b"plain text 1234"
    pipe.acquire(source="bdns", identifier="876727")
    with pipe.sessions() as session:
        ref = session.scalar(
            select(DocumentReference).where(
                DocumentReference.role == "official_document"
            )
        )
        assert ref.object_id is None
        assert "format_mismatch" in ref.metadata_json["discrepancy"]
        assert "size_mismatch" in ref.metadata_json["discrepancy"]
        assert ref.metadata_json["acquisition_status"] == "inconsistent"
    engine.dispose()


def test_allowlisted_regulatory_url_uses_existing_safe_downloader(
    tmp_path, monkeypatch
):
    pipe, engine = build(tmp_path)
    _select_identifier(pipe, "876727")
    raw = _detail()
    raw["documentos"] = []
    raw["urlBasesReguladoras"] = "https://ec.europa.eu/bases.pdf"
    pipe.clients["bdns"].get_call = lambda identifier: raw
    calls = []

    def safe_download(client, url, *, include_metadata=False, **kwargs):
        calls.append(url)
        return (b"%PDF-1.7\nbase", "application/pdf")

    monkeypatch.setattr(
        "public_grants.acquisition.documents.download_document", safe_download
    )
    result = pipe.acquire(source="bdns", identifier="876727")
    assert result["status"] == "complete"
    assert calls == ["https://ec.europa.eu/bases.pdf"]
    with pipe.sessions() as session:
        bases = session.scalar(
            select(DocumentReference).where(
                DocumentReference.role == "regulatory_reference"
            )
        )
        capture = session.scalar(select(GrantCapture))
        assert bases.object_id is not None
        assert capture.regulatory_coverage == "documented"
    engine.dispose()


def test_changed_official_detail_creates_new_capture_with_new_document_revision(
    tmp_path,
):
    pipe, engine = build(tmp_path)
    _select_identifier(pipe, "876727")
    client = pipe.clients["bdns"]
    raw = _detail()
    client.get_call = lambda identifier: raw
    client.download_document = lambda document_id: b"%PDF-1.7\n123456"
    assert pipe.acquire(source="bdns", identifier="876727")["acquired"] == 1

    revised = _detail()
    revised["documentos"][0]["datMod"] = "2026-09-01"
    revised["documentos"][0]["long"] = 16
    revised["descripcion"] = "Descripción revisada"
    client.get_call = lambda identifier: revised
    client.download_document = lambda document_id: b"%PDF-1.7\n1234567"
    result = pipe.acquire(source="bdns", identifier="876727")
    assert result["acquired"] == 1
    with pipe.sessions() as session:
        captures = list(
            session.scalars(select(GrantCapture).order_by(GrantCapture.version))
        )
        assert [capture.version for capture in captures] == [1, 2]
        assert captures[1].raw_payload["descripcion"] == "Descripción revisada"
        revised_ref = session.scalar(
            select(DocumentReference).where(
                DocumentReference.capture_id == captures[1].id,
                DocumentReference.role == "official_document",
            )
        )
        assert revised_ref.metadata_json["datMod"] == "2026-09-01"
    engine.dispose()


def test_identifier_repair_is_idempotent_and_preserves_capture_identity(tmp_path):
    pipe, engine = build(tmp_path)
    with pipe.sessions.begin() as session:
        session.add_all(
            [
                Source(id="bdns", name="BDNS", enabled=True, metadata_json={}),
                Source(id="sedia", name="SEDIA", enabled=True, metadata_json={}),
            ]
        )
        session.flush()
        grants = [
            Grant(
                id=f"grant-{wrong}",
                source_id="bdns",
                official_id=wrong,
                source_metadata={"codigoBDNS": correct, "id": int(wrong)},
            )
            for wrong, correct in (
                ("1078288", "876727"),
                ("1098560", "896999"),
                ("1127290", "925729"),
            )
        ]
        grant = grants[0]
        session.add_all(grants)
        session.add(
            Grant(
                id="european-grant",
                source_id="sedia",
                official_id="1078288",
                source_metadata={},
            )
        )
        session.add(
            GrantCapture(
                id="preserved-capture",
                grant_id=grant.id,
                version=1,
                technical_status="acquired",
                document_coverage="unknown",
                regulatory_coverage="unknown",
                raw_payload={"codigoBDNS": "876727"},
            )
        )
    first = repair_bdns_identifiers(pipe.sessions)
    second = repair_bdns_identifiers(pipe.sessions)
    assert first["count"] == 3
    assert second["count"] == 0
    with pipe.sessions() as session:
        grant = session.get(Grant, "grant-1078288")
        capture = session.get(GrantCapture, "preserved-capture")
        assert grant.official_id == "876727"
        assert capture.grant_id == grant.id
        assert session.get(Grant, "grant-1098560").official_id == "896999"
        assert session.get(Grant, "grant-1127290").official_id == "925729"
        assert session.get(Grant, "european-grant").official_id == "1078288"
    engine.dispose()


def test_identifier_repair_aborts_on_unique_conflict(tmp_path):
    pipe, engine = build(tmp_path)
    with pipe.sessions.begin() as session:
        session.add(Source(id="bdns", name="BDNS", enabled=True, metadata_json={}))
        session.flush()
        session.add_all(
            [
                Grant(
                    id="incorrect",
                    source_id="bdns",
                    official_id="1078288",
                    source_metadata={"codigoBDNS": "876727"},
                ),
                Grant(
                    id="already-correct",
                    source_id="bdns",
                    official_id="876727",
                    source_metadata={"codigoBDNS": "876727"},
                ),
            ]
        )
    try:
        repair_bdns_identifiers(pipe.sessions)
    except ValueError as exc:
        assert "Conflicto de unicidad" in str(exc)
    else:
        raise AssertionError("Se esperaba abortar ante conflicto de identidad")
    with pipe.sessions() as session:
        assert session.get(Grant, "incorrect").official_id == "1078288"
    engine.dispose()
