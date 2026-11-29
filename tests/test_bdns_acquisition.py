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
    detail = {"id": 123, "codigoBDNS": "123", "documentos": [{"id": 10, "nombreFic": "misma.pdf", "descripcion": "uno", "long": len(PDF), "datMod": "x"}, {"id": 11, "nombreFic": "misma.pdf", "descripcion": "dos", "long": len(PDF), "datPublicacion": "y"}], "anuncios": [{"numAnuncio": 7, "url": "https://example.test/extracto"}], "descripcionBasesReguladoras": "Orden X", "urlBasesReguladoras": "https://example.test/bases"}
    def handle(request):
        calls.append(request)
        if request.url.path.endswith("/convocatorias"):
            return httpx.Response(200, json=detail)
        if request.url.path.endswith("/zip"):
            return httpx.Response(200, content=make_zip())
        if request.url.path.endswith('/pdf'):
            return httpx.Response(200, content=PDF, headers={'Content-Type': 'application/pdf'})
        if request.url.path.endswith("/documentos"):
            return httpx.Response(200, content=PDF)
        return httpx.Response(404)
    client = BDNSClient(transport=httpx.MockTransport(handle), max_retries=0)
    yield BDNSAcquirer(client, directory=tmp_path / "corpus"), calls, detail
    client.close()


def make_zip(names=("uno.pdf", "dos.pdf")):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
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
        # The undocumented `long` is treated as an advisory consistency check.
        pass
    result = acq.acquire("123")
    assert result["documents"][0]["status"] == ("inconsistent" if kind == "wrong_size" else "failed")
    if kind == "wrong_size":
        assert result["documents"][0]["path"] is None
        assert result["documents"][0]["observed_sha256"] == hashlib.sha256(PDF).hexdigest()
    assert result["documents"][1]["status"] == "downloaded"
    assert not list((acq.directory / "objects").glob(".partial-*"))


def test_changed_content_creates_new_object_and_capture(setup_client):
    acq, _, detail = setup_client
    first = acq.acquire("123")
    content = PDF.replace(b'original', b'modified')
    detail["documentos"] = [dict(detail["documentos"][0], long=len(content))]
    original = acq.client._client._transport
    def handler(request):
        if request.url.path.endswith("/convocatorias/documentos"): return httpx.Response(200, content=content)
        return original.handle_request(request)
    acq.client._client._transport = httpx.MockTransport(handler)
    second = acq.acquire("123", refresh=True)
    assert first["documents"][0]["sha256"] != second["documents"][0]["sha256"]
    assert (acq.directory / first["documents"][0]["path"]).read_bytes() == PDF


def test_resume_retries_only_failed_document_without_new_capture(setup_client):
    acq, calls, _ = setup_client
    original = acq.client._client._transport
    failed_once = {'value': True}
    def handler(request):
        if request.url.path.endswith('/convocatorias/documentos') and request.url.params['idDocumento'] == '10' and failed_once['value']:
            return httpx.Response(503)
        return original.handle_request(request)
    acq.client._client._transport = httpx.MockTransport(handler)
    first = acq.acquire('123')
    assert first['coverage']['technical_status'] == 'partial'
    verified_path = acq.directory / first['documents'][1]['path']
    verified_path.write_bytes(b'corrupt local cache')
    before = len(calls)
    failed_once['value'] = False
    resumed = acq.resume_capture('123', first['capture_id'])
    assert resumed['capture_id'] == first['capture_id']
    assert resumed['coverage']['technical_status'] == 'completed'
    assert len(list((acq.directory / 'calls' / '123').glob('*.detail.json'))) == 1
    assert len(calls) == before + 1  # el reintento descarga el hash compartido y repara el objeto
    assert verified_path.read_bytes() == PDF


def test_resume_recovers_detail_left_before_capture_manifest(setup_client):
    acq, calls, detail = setup_client
    folder = acq.directory / 'calls' / '123'
    folder.mkdir(parents=True)
    capture_id = '20261129T120000000000+0000'
    detail_path = folder / f'{capture_id}.detail.json'
    detail_path.write_text(json.dumps(detail))
    (folder / f'{capture_id}.state.json').write_text(json.dumps({
        'version': 1, 'capture_id': capture_id, 'captured_at': '2026-11-29T12:00:00+00:00',
        'parameters': {'vpd': None, 'download_zip': False}}))
    before = len(calls)
    manifest = acq.resume_orphan_detail('123', detail_path)
    assert manifest['capture_id'] == capture_id
    assert manifest['coverage']['technical_status'] == 'completed'
    assert len(calls) == before + 2  # recupera los binarios sin volver a pedir el detalle
    assert (folder / f'{capture_id}.json').exists()
    assert not (folder / f'{capture_id}.state.json').exists()


def test_size_mismatch_is_not_published_and_partial_file_is_removed(tmp_path):
    from public_grants.corpus import ObjectSizeMismatch, ObjectStore
    store = ObjectStore(tmp_path)
    expected_hash = hashlib.sha256(b'wrong length').hexdigest()
    with pytest.raises(ObjectSizeMismatch):
        store.put([b'wrong ', b'length'], expected_size=1)
    assert not store.path_for(expected_hash).exists()
    assert not list((tmp_path / 'objects').glob('.partial-*'))


def test_zip_is_validated_preserved_and_compared_by_hash(setup_client):
    acq, _, _ = setup_client
    result = acq.acquire("123", vpd="GE", download_zip=True)
    assert result['parameters'] == {'numConv': '123', 'vpd': 'GE', 'download_zip': True,
                                   'download_ficha_pdf': False}
    assert result["zip"]["status"] == "downloaded"
    assert len(result["zip"]["entries"]) == 2
    assert all(item['equivalence']['status'] == 'exact_match' for item in result['zip']['entries'])
    assert result["coverage"]["zip_equivalence"] == "checked_exact_hash"
    assert result["zip"]["matching_declared_documents"]
    zip_path = acq.directory / result['zip']['path']
    assert hashlib.sha256(zip_path.read_bytes()).hexdigest() == result['zip']['sha256']


def test_zip_rejects_traversal(setup_client):
    acq, _, _ = setup_client
    data = make_zip(("../escape.pdf",))
    original = acq.client._client._transport
    acq.client._client._transport = httpx.MockTransport(lambda r: httpx.Response(200, content=data) if r.url.path.endswith("/zip") else original.handle_request(r))
    result = acq.acquire("123", vpd="GE", download_zip=True)
    assert result["zip"]["status"] == "failed"
    assert "sospechosa" in result["zip"]["error"]


def test_zip_records_unmatched_hash_without_using_names(setup_client):
    acq, _, _ = setup_client
    new_bytes = b'%PDF-1.7\ncontenido distinto\n'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_STORED) as archive:
        archive.writestr('misma.pdf', new_bytes)
    original = acq.client._client._transport
    acq.client._client._transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=buffer.getvalue())
        if request.url.path.endswith('/zip') else original.handle_request(request))
    result = acq.acquire('123', vpd='GE', download_zip=True)
    entry = result['zip']['entries'][0]
    assert entry['name'] == 'misma.pdf'
    assert entry['equivalence']['status'] == 'no_exact_match_found'
    assert result['zip']['equivalence']['unmatched_entry_count'] == 1


def test_zip_reports_crc_failure_and_keeps_other_documents(setup_client):
    acq, _, _ = setup_client
    corrupted = bytearray(make_zip(('one.pdf',)))
    offset = corrupted.find(PDF)
    assert offset >= 0
    corrupted[offset] ^= 1
    original = acq.client._client._transport
    acq.client._client._transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=bytes(corrupted))
        if request.url.path.endswith('/zip') else original.handle_request(request))
    result = acq.acquire('123', vpd='GE', download_zip=True)
    assert result['zip']['status'] == 'failed'
    assert 'CRC ZIP incorrecto' in result['zip']['error']
    assert result['zip']['entries'][0]['name'] == 'one.pdf'
    assert result['zip']['entries'][0]['sha256'] is None
    assert all(doc['status'] == 'downloaded' for doc in result['documents'])
    assert result['zip']['sha256']


def test_ficha_pdf_uses_internal_detail_id_and_is_stored(setup_client):
    acq, calls, _ = setup_client
    result = acq.acquire('123', vpd='GE', download_ficha_pdf=True)
    assert result['ficha_pdf']['status'] == 'downloaded'
    assert result['ficha_pdf']['resource_type'] == 'convocatoria_ficha_pdf'
    assert result['ficha_pdf']['origin']['parameters'] == {'id': 123, 'vpd': 'GE'}
    assert result['ficha_pdf']['sha256'] == hashlib.sha256(PDF).hexdigest()
    assert (acq.directory / result['ficha_pdf']['path']).read_bytes() == PDF
    request = next(call for call in calls if call.url.path.endswith('/pdf'))
    assert dict(request.url.params) == {'id': '123', 'vpd': 'GE'}


def test_missing_vpd_records_unavailable_without_calling_optional_endpoints(setup_client):
    acq, calls, _ = setup_client
    result = acq.acquire('123', download_zip=True, download_ficha_pdf=True)
    assert result['zip']['status'] == 'unavailable'
    assert result['ficha_pdf']['status'] == 'unavailable'
    assert result['coverage']['technical_status'] == 'partial'
    assert not any(call.url.path.endswith(('/zip', '/pdf')) for call in calls)


def test_sha256_and_size_are_real(setup_client):
    acq, _, _ = setup_client
    result = acq.acquire("123")
    doc = result["documents"][0]
    assert doc["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert doc["size_bytes"] == len(PDF)
    manifest = json.loads((acq.directory / "corpus.json").read_text())
    assert "123" in manifest["calls"]
