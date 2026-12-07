"""Políticas HTTP con reloj y red simulados."""
from email.utils import formatdate

import httpx
import pytest

from public_grants.acquisition import BDNSClient, HTTPClient, HTTPError, NetworkError
from public_grants.acquisition.http import DownloadTooLarge, RateLimiter


class Clock:
    def __init__(self):
        self.now = 0
        self.waits = []

    def sleep(self, delay):
        self.waits.append(delay)
        self.now += delay


def test_limiter_shared_across_instances_downloads_and_redirects(monkeypatch):
    import public_grants.acquisition.bdns as bdns
    clock = Clock()
    limiter = RateLimiter(2, clock=lambda: clock.now, sleep=clock.sleep)
    monkeypatch.setattr(bdns, '_SHARED_LIMITER', limiter)
    timestamps = []
    def handle(request):
        timestamps.append(clock.now)
        if request.url.path.endswith('/start'):
            return httpx.Response(302, headers={'Location': '/end'})
        return httpx.Response(200, content=b'data')
    with BDNSClient(transport=httpx.MockTransport(handle), follow_redirects=True) as a, \
            BDNSClient(transport=httpx.MockTransport(handle)) as b:
        assert a.get_bytes('start') == b'data'
        assert b.get_bytes('end') == b'data'
    assert timestamps == [0, .5, 1]


@pytest.mark.parametrize('retry_after', ['3', formatdate(103, usegmt=True)])
def test_retry_after_and_rate_limit(retry_after):
    clock = Clock()
    attempts = []
    def handle(request):
        attempts.append(clock.now)
        return (httpx.Response(429, headers={'Retry-After': retry_after})
                if len(attempts) == 1 else httpx.Response(200, json={'ok': True}))
    with HTTPClient('https://example.test', sleep=clock.sleep, wall_clock=lambda: 100,
                    transport=httpx.MockTransport(handle)) as client:
        assert client.get_json('/') == {'ok': True}
    assert attempts == [0, 3]


@pytest.mark.parametrize('method,idempotent,count', [('GET', False, 3), ('POST', False, 1), ('POST', True, 3)])
def test_bounded_retries(method, idempotent, count):
    attempts = []
    def handle(request):
        attempts.append(request)
        return httpx.Response(503)
    with HTTPClient('https://example.test', sleep=lambda _: None,
                    transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(HTTPError):
            client.request(method, '/', json={'original': True}, idempotent=idempotent)
    assert len(attempts) == count


@pytest.mark.parametrize('status,retry_after', [(400, None), (500, None), (429, '999'), (503, '999')])
def test_no_retry_permanent_or_excessive_wait(status, retry_after):
    attempts = []
    def handle(request):
        attempts.append(request)
        return httpx.Response(status, headers={'Retry-After': retry_after} if retry_after else {})
    with HTTPClient('https://example.test', sleep=lambda _: pytest.fail('No esperar'),
                    transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(HTTPError):
            client.get_json('/')
    assert len(attempts) == 1


def test_network_retries_and_user_agent():
    attempts = []
    def handle(request):
        attempts.append(request)
        assert request.headers['User-Agent'] == 'TFM/contacto'
        raise httpx.ConnectError('simulado', request=request)
    with HTTPClient('https://example.test', user_agent='TFM/contacto', sleep=lambda _: None,
                    transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(NetworkError):
            client.get_json('/')
    assert len(attempts) == 3


class BinaryStream(httpx.SyncByteStream):
    def __init__(self):
        self.closed = False

    def __iter__(self):
        yield b'abc'
        yield b'def'

    def close(self):
        self.closed = True


@pytest.mark.parametrize('limit,too_large', [(5, True), (6, False)])
def test_stream_limit_without_content_length_and_close(limit, too_large):
    stream = BinaryStream()
    with HTTPClient('https://example.test', max_download_bytes=limit,
                    transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=stream))) as client:
        if too_large:
            with pytest.raises(DownloadTooLarge):
                client.get_bytes('/')
        else:
            assert client.get_bytes('/') == b'abcdef'
    assert stream.closed


def test_stream_failure_not_retried():
    class BrokenStream(BinaryStream):
        def __iter__(self):
            yield b'abc'
            raise httpx.ReadError('simulado')
    stream = BrokenStream()
    attempts = []
    def handle(request):
        attempts.append(request)
        return httpx.Response(200, stream=stream)
    with HTTPClient('https://example.test', transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(NetworkError):
            client.get_bytes('/')
    assert stream.closed
    assert len(attempts) == 1
