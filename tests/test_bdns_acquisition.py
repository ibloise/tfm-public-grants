"""Adquisición BDNS reproducible: pruebas locales sin red."""
import hashlib
import io
import json
import zipfile

import httpx
import pytest

from public_grants import BDNSAcquirer, BDNSClient


PDF = b"%PDF-1.7\ncontenido original\n"


@pytest.fixture
def setup_client(monkeypatch, tmp_path):
    import public_grants.bdns as bdns
    from public_grants.http import RateLimiter
    monkeypatch.setattr(bdns, "_SHARED_LIMITER", RateLimiter(2, clock=lambda: 0, sleep=lambda _: None))
    calls = []
    detail = {"codigoBDNS": "123", "documentos": [{"id": 10, "nombreFic": "misma.pdf", "descripcion": "uno", "long": len(PDF), "datMod": "x"}, {"id": 11, "nombreFic": "misma.pdf", "descripcion": "dos", "long": len(PDF), "datPublicacion": "y"}], "anuncios": [{"numAnuncio": 7, "url": "https://example.test/extracto"}], "descripcionBasesReguladoras": "Orden X", "urlBasesReguladoras": "https://example.test/bases"}
    def handle(request):
        calls.append(request)
        if request.url.path.endswith("/convocatorias"):
            return httpx.Response(200, json=detail)
        if request.url.path.endswith("/zip"):
            return httpx.Response(200, content=make_zip())
        if request.url.path.endswith("/documentos"):
            return httpx.Response(200, content=PDF)
        return httpx.Response(404)
    client = BDNSClient(transport=httpx.MockTransport(handle), max_retries=0)
    yield BDNSAcquirer(client, directory=tmp_path / "corpus"), calls, detail
    client.close()


def make_zip(names=("uno.pdf", "dos.pdf")):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name in names: z.writestr(name, PDF)
    return buf.getvalue()


def test_multiple_documents_dedup_and_originals(setup_client):
    acq, calls, detail = setup_client
    result = acq.acquire("123")
    assert result["documents_declared"] == detail["documentos"]
    assert [d["status"] for d in result["documents"]] == ["downloaded", "downloaded"]
    assert result["documents"][0]["sha256"] == result["documents"][1]["sha256"]
    assert (acq.directory / result["documents"][0]["path"]).read_bytes() == PDF
    assert result["announcements"] == detail["anuncios"]
    assert result["coverage"]["normative_references"]["resolved"] is False
    assert len([r for r in calls if r.url.path.endswith("/documentos")]) == 2


def test_repeat_reuses_verified_cache_and_writes_new_capture(setup_client):
    acq, calls, _ = setup_client
    first = acq.acquire("123")
    before = len(calls)
    second = acq.acquire("123")
    assert all(d["status"] == "reused" for d in second["documents"])
    assert len(calls) == before + 1  # solo detalle; no binarios repetidos
    assert first["capture_id"] != second["capture_id"]
    assert len(list((acq.directory / "calls" / "123").glob("*.detail.json"))) == 2


def test_corrupt_cache_is_repaired(setup_client):
    acq, calls, _ = setup_client
    first = acq.acquire("123")
    path = acq.directory / first["documents"][0]["path"]
    path.write_bytes(b"corrupto")
    start = len(calls)
    second = acq.acquire("123")
    assert second["documents"][0]["status"] == "downloaded"
    assert path.read_bytes() == PDF
    assert len(calls) == start + 2  # detalle; ID 10 repuesto e ID 11 reutilizado tras reparar el objeto compartido


def test_no_documents(setup_client):
    acq, _, detail = setup_client
    detail["documentos"] = []
    result = acq.acquire("123")
    assert result["documents"] == []
    assert result["coverage"]["declared_count"] == 0


def test_duplicate_reference_is_preserved(setup_client):
    acq, calls, detail = setup_client
    detail["documentos"].append(dict(detail["documentos"][0], descripcion="referencia duplicada"))
    result = acq.acquire("123")
    assert len(result["documents"]) == 3
    assert result["documents"][2]["status"] == "reused"
    assert len([r for r in calls if r.url.path.endswith("/documentos")]) == 2


@pytest.mark.parametrize("kind", ["http", "too_large", "interrupted", "wrong_size"])
def test_document_errors_are_recorded_and_continue(setup_client, kind):
    acq, calls, detail = setup_client
    detail["documentos"] = [dict(detail["documentos"][0]), dict(detail["documentos"][1])]
    if kind == "wrong_size": detail["documentos"][0]["long"] += 1
    if kind == "too_large": detail["documentos"][1]["long"] = 4
    original = acq.client._client._transport
    def handler(request):
        if request.url.path.endswith("/convocatorias/documentos") and request.url.params["idDocumento"] == "10":
            if kind == "http": return httpx.Response(404)
            if kind == "too_large": return httpx.Response(200, content=PDF)
            if kind == "interrupted":
                class Broken(httpx.SyncByteStream):
                    def __iter__(self):
                        yield b"partial"
                        raise httpx.ReadError("corte", request=request)
                    def close(self): pass
                return httpx.Response(200, stream=Broken())
        if kind == "too_large" and request.url.path.endswith("/convocatorias/documentos"):
            return httpx.Response(200, content=b"tiny")
        return original.handle_request(request)
    acq.client._client._transport = httpx.MockTransport(handler)
    if kind == "too_large": acq.client.max_download_bytes = 5
    if kind == "wrong_size":
        # Simulate a server whose body contradicts the reliable declared long.
        pass
    result = acq.acquire("123")
    assert result["documents"][0]["status"] == "failed"
    assert result["documents"][1]["status"] == "downloaded"
    assert not list((acq.directory / "objects").glob(".partial-*"))


def test_changed_content_creates_new_object_and_capture(setup_client):
    acq, _, detail = setup_client
    first = acq.acquire("123")
    content = b"%PDF-1.7\nversion 2"
    detail["documentos"] = [dict(detail["documentos"][0], long=len(content))]
    original = acq.client._client._transport
    def handler(request):
        if request.url.path.endswith("/convocatorias/documentos"): return httpx.Response(200, content=content)
        return original.handle_request(request)
    acq.client._client._transport = httpx.MockTransport(handler)
    second = acq.acquire("123")
    assert first["documents"][0]["sha256"] != second["documents"][0]["sha256"]
    assert (acq.directory / first["documents"][0]["path"]).read_bytes() == PDF


def test_zip_is_validated_preserved_and_not_equated(setup_client):
    acq, _, _ = setup_client
    result = acq.acquire("123", vpd="GE", download_zip=True)
    assert result["zip"]["status"] == "downloaded"
    assert len(result["zip"]["entries"]) == 2
    assert result["coverage"]["zip_equivalence"] == "unresolved"
    assert result["zip"]["matching_declared_documents"] is None


def test_zip_rejects_traversal(setup_client):
    acq, _, _ = setup_client
    data = make_zip(("../escape.pdf",))
    original = acq.client._client._transport
    acq.client._client._transport = httpx.MockTransport(lambda r: httpx.Response(200, content=data) if r.url.path.endswith("/zip") else original.handle_request(r))
    result = acq.acquire("123", vpd="GE", download_zip=True)
    assert result["zip"]["status"] == "failed"
    assert "sospechosa" in result["zip"]["error"]


def test_sha256_and_size_are_real(setup_client):
    acq, _, _ = setup_client
    result = acq.acquire("123")
    doc = result["documents"][0]
    assert doc["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert doc["size_bytes"] == len(PDF)
    manifest = json.loads((acq.directory / "corpus.json").read_text())
    assert "123" in manifest["calls"]
