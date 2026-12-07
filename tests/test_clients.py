import httpx
import pytest
from public_grants.acquisition import BDNSClient, HTTPClient, HTTPError, NetworkError
from public_grants.acquisition.serialization import dumps, loads


def test_bdns():
    requests = []
    def handle(request):
        requests.append(request)
        if request.url.path.endswith(('/zip', '/documentos', '/pdf')):
            return httpx.Response(200, content=b'original')
        return httpx.Response(200, json={'documentos': [{'id': 1}], 'extra': None})
    with BDNSClient(transport=httpx.MockTransport(handle)) as client:
        assert client.search_calls(page_size=1)['extra'] is None
        assert requests[-1].url.params['pageSize'] == '1'
        assert client.get_documents('123') == [{'id': 1}]
        assert requests[-1].url.params['numConv'] == '123'
        assert client.download_document(1) == b'original'
        assert client.download_documents('123', vpd='GE') == b'original'
        assert dict(requests[-1].url.params) == {'id': '123', 'vpd': 'GE'}
        assert client.download_call_pdf(123, vpd='GE') == b'original'
        assert requests[-1].url.path.endswith('/convocatorias/pdf')
        assert dict(requests[-1].url.params) == {'id': '123', 'vpd': 'GE'}
        with pytest.raises(ValueError):
            client.download_call_pdf(123, vpd=None)
        with pytest.raises(ValueError):
            client.search_calls(inventado=True)


def test_post_and_serialization():
    value = {'extra': [None, 'España', 1]}
    def handle(request):
        assert request.method == 'POST'
        assert request.headers['X-Test'] == 'ok'
        assert loads(request.content) == value
        return httpx.Response(200, json=value)
    with HTTPClient('https://example.test', headers={'X-Test': 'ok'},
                    transport=httpx.MockTransport(handle)) as client:
        assert client.post_json('/', json=value) == value
    assert loads(dumps(value)) == value


@pytest.mark.parametrize('status', [302, 400, 500])
def test_http_error(status):
    with HTTPClient('https://example.test', transport=httpx.MockTransport(
            lambda r: httpx.Response(status))) as client:
        with pytest.raises(HTTPError) as exc:
            client.get_json('/')
        assert exc.value.response.status_code == status


def test_network_error():
    def handle(request):
        raise httpx.ReadTimeout('timeout', request=request)
    with HTTPClient('https://example.test', transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(NetworkError):
            client.get_json('/')


@pytest.mark.parametrize('follow_redirects', [False, True])
def test_redirects_are_configurable(follow_redirects):
    visited = []
    def handle(request):
        visited.append(request.url.path)
        if request.url.path == '/start':
            return httpx.Response(302, headers={'Location': '/target'})
        return httpx.Response(200, json={'original': True})
    with HTTPClient('https://example.test', follow_redirects=follow_redirects,
                    transport=httpx.MockTransport(handle)) as client:
        if follow_redirects:
            assert client.get_json('/start') == {'original': True}
            assert visited == ['/start', '/target']
        else:
            with pytest.raises(HTTPError) as error:
                client.get_json('/start')
            assert error.value.response.status_code == 302
            assert visited == ['/start']
