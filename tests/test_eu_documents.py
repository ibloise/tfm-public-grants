"""Extracción sin red y política de descarga con transporte simulado."""
import copy
import json
import socket
import zlib
from pathlib import Path

import httpx
import pytest

from public_grants.acquisition import EUClient
from public_grants.acquisition.documents import DocumentReferenceError
from public_grants.acquisition.http import DownloadTooLarge, NetworkError


@pytest.fixture
def topic():
    path = Path(__file__).parent / 'fixtures/eu/search.json'
    return json.loads(path.read_text())['results'][0]


def test_real_fixture_references_without_mutation(topic):
    original = copy.deepcopy(topic)
    with EUClient(transport=httpx.MockTransport(lambda r: pytest.fail('No debe haber red'))) as client:
        refs = client.get_document_references(topic)
    assert topic == original
    file, = [r for r in refs if r['relation'] == 'topic']
    assert file['size'] == 328901
    assert file['crc32'] == 604832990
    assert file['document_id'] == 1835104
    assert file['title'] == 'Flash Call Info'
    assert file['name'] == '20180723_H2020-ICT-2018-2_Flash-Call-Info_EN.pdf'
    assert file['language'] == 'en'
    assert file['format'] == 'application/pdf'
    assert file['source'].endswith('translationFiles[0].docPath')
    assert any(r['relation'] == 'work_programme' for r in refs)
    assert any(r.get('title') == 'Annex A' for r in refs)
    assert all('language' not in r for r in refs if r['relation'] == 'regulatory_or_complementary')


@pytest.mark.parametrize('value', ['[{invalid', {'unknown': 'https://example.org/doc'}, 7])
def test_invalid_structure_is_explicit(value):
    with EUClient() as client, pytest.raises(DocumentReferenceError) as error:
        client.get_document_references({'metadata': {'links': [value]}})
    assert error.value.source == 'metadata.links[0]'
    assert error.value.value == value


def test_html_and_serialized_nested_objects():
    with EUClient() as client:
        refs = client.get_document_references({'metadata': {
            'links': ['[{"url":"https://example.org/?a=1&b=2","title":"Original"}]'],
            'topicConditions': ['<a href="../annex?a=1&amp;b=2"><b>Anexo</b> A</a>'],
            'infoPackDossiers': ['[]']}})
    assert refs[1]['url'] == 'https://example.org/?a=1&b=2'
    assert refs[0]['url'] == '../annex?a=1&b=2'
    assert refs[0]['title'] == 'Anexo A'
    assert 'format' not in refs[0]


@pytest.fixture
def public_dns(monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('147.67.1.1', 443))])


URL = 'https://ec.europa.eu/info/document.pdf'


def test_download_pins_ip_preserves_bytes_and_verifies(public_dns):
    data = b'%PDF-1.7\r\n\x00\xff'
    def handle(request):
        assert request.url.host == '147.67.1.1'
        assert request.headers['host'] == 'ec.europa.eu'
        assert request.extensions['sni_hostname'] == 'ec.europa.eu'
        assert request.headers['accept-encoding'] == 'identity'
        return httpx.Response(200, content=data, headers={'Content-Type': 'application/pdf; charset=binary'})
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        assert client.download_document(URL, expected_size=len(data), expected_content_type='application/pdf', expected_crc32=zlib.crc32(data)) == data


@pytest.mark.parametrize('url', ['file:///etc/passwd', 'http://localhost/a', 'https://127.0.0.1/a', 'https://[::1]/', 'https://ec.europa.eu.evil.org/', 'https://x@ec.europa.eu/', 'https://ec.europa.eu:8080/a', 'https://ec.europa.eu/\nfoo'])
def test_download_rejects_untrusted_url_before_request(url):
    with EUClient(transport=httpx.MockTransport(lambda r: pytest.fail('URL insegura enviada'))) as client:
        with pytest.raises(ValueError):
            client.download_document(url)


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.1.2.3', '169.254.169.254', '::1', 'fc00::1'])
def test_private_dns_rejected(monkeypatch, ip):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [(2, 1, 6, '', (ip, 443))])
    with EUClient() as client, pytest.raises(ValueError):
        client.download_document(URL)


def test_redirect_validated_even_when_client_follows_redirects(public_dns):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(302, headers={'Location': 'https://localhost/secret'})
    with EUClient(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
        with pytest.raises(ValueError):
            client.download_document(URL)
    assert len(calls) == 1


def test_relative_redirect_and_retry_share_transport_policies(public_dns):
    calls, sleeps = [], []
    def handle(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(503)
        if len(calls) == 2:
            return httpx.Response(302, headers={'Location': '/final.pdf'})
        return httpx.Response(200, content=b'original')
    with EUClient(transport=httpx.MockTransport(handle), sleep=sleeps.append) as client:
        assert client.download_document(URL) == b'original'
    assert calls == ['/info/document.pdf', '/info/document.pdf', '/final.pdf']
    assert sleeps == [1.0]


@pytest.mark.parametrize('kwargs, headers, expected', [
    ({'max_bytes': 2}, {}, DownloadTooLarge),
    ({'max_bytes': 2}, {'Content-Length': '100'}, DownloadTooLarge),
    ({'expected_size': 99}, {}, ValueError),
    ({'expected_crc32': 0}, {}, ValueError),
    ({'expected_content_type': 'application/pdf'}, {'Content-Type': 'text/html'}, ValueError),
])
def test_download_limits_and_mismatch(public_dns, kwargs, headers, expected):
    response = httpx.Response(200, content=b'document', headers=headers)
    with EUClient(transport=httpx.MockTransport(lambda r: response)) as client:
        with pytest.raises(expected):
            client.download_document(URL, **kwargs)
    assert response.is_closed


class Chunks(httpx.SyncByteStream):
    def __init__(self, fail=False):
        self.closed = False
        self.fail = fail
        self.reads = 0

    def __iter__(self):
        for _ in range(4):
            self.reads += 1
            yield b'x' * 65536
            if self.fail:
                raise httpx.ReadError('stream interrumpido')

    def close(self):
        self.closed = True


def test_unknown_length_stream_stops_and_closes_at_limit(public_dns):
    stream = Chunks()
    with EUClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=stream))) as client:
        with pytest.raises(DownloadTooLarge):
            client.download_document(URL, max_bytes=65536)
    assert stream.reads == 2
    assert stream.closed


def test_failed_stream_closes_without_retry(public_dns):
    stream, calls = Chunks(fail=True), []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, stream=stream)
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(NetworkError):
            client.download_document(URL)
    assert len(calls) == 1
    assert stream.closed


def test_redirect_loop_is_bounded_and_closed(public_dns):
    responses = []
    def handle(request):
        response = httpx.Response(302, headers={'Location': '/again'})
        responses.append(response)
        return response
    with EUClient(transport=httpx.MockTransport(handle)) as client, pytest.raises(ValueError):
        client.download_document(URL)
    assert len(responses) == 6
    assert all(response.is_closed for response in responses)


def test_historic_http_reference_uses_https(public_dns):
    def handle(request):
        assert request.url.scheme == 'https'
        return httpx.Response(200, content=b'original')
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        assert client.download_document('http://ec.europa.eu/legacy.pdf') == b'original'
