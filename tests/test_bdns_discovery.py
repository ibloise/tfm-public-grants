"""Descubrimiento BDNS con respuestas simuladas y sin red."""
import httpx
import pytest
from public_grants import BDNSClient, HTTPError


@pytest.fixture
def client_factory(monkeypatch):
    import public_grants.bdns as module
    from public_grants.http import RateLimiter
    monkeypatch.setattr(module, '_SHARED_LIMITER', RateLimiter(2, clock=lambda: 0, sleep=lambda _: None))
    clients = []
    def factory(handle):
        client = BDNSClient(transport=httpx.MockTransport(handle), max_retries=0)
        clients.append(client)
        return client
    yield factory
    for client in clients:
        client.close()


def item(code):
    return {'numeroConvocatoria': code, 'original': {'unknown': None}}


def paged_client(factory, pages):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=pages[len(calls)-1])
    return factory(handle), calls


def test_filters(client_factory):
    def handle(request):
        params = request.url.params
        assert params['fechaDesde'] == '01/01/2026'
        assert params['fechaHasta'] == '31/01/2026'
        assert params['tipoAdministracion'] == 'C'
        assert params.get_list('organos') == ['1', '2']
        assert params['descripcion'] == 'innovación'
        assert params['descripcionTipoBusqueda'] == '1'
        assert params['numeroConvocatoria'] == '406718'
        assert params['page'] == '2' and params['pageSize'] == '3'
        return httpx.Response(200, json={'content': []})
    client_factory(handle).search_calls(page=2, page_size=3, fechaDesde='01/01/2026',
        fechaHasta='31/01/2026', tipoAdministracion='C', organos=['1','2'],
        descripcion='innovación', descripcionTipoBusqueda=1, numeroConvocatoria='406718')


def test_organs(client_factory):
    original = [{'id': 1, 'descripcion': 'Órgano', 'children': [{'id': 2, 'descripcion': 'CDTI'}]}]
    def handle(request):
        assert request.url.path.endswith('/organos')
        assert dict(request.url.params) == {'idAdmon': 'C', 'vpd': 'GE'}
        return httpx.Response(200, json=original)
    client = client_factory(handle)
    assert client.get_organs('C', vpd='GE') == original
    with pytest.raises(ValueError):
        client.get_organs('inventado')
    assert client_factory(lambda r: httpx.Response(204)).get_organs('A') is None


def test_pages_dedup_and_original(client_factory):
    pages = [{'content': [item('1'), item('2')], 'number': 0, 'last': False, 'totalPages': 2},
             {'content': [item('2'), item('3')], 'number': 1, 'last': True, 'totalPages': 2}]
    client, calls = paged_client(client_factory, pages)
    assert list(client.iter_calls(page_size=2)) == [item('1'), item('2'), item('3')]
    assert [r.url.params['page'] for r in calls] == ['0', '1']


@pytest.mark.parametrize('pages,expected', [
    ([{'content': [item('1'),item('2')]}, {'content': [item('3')]}], ['1','2','3']),
    ([{'content': []}], []),
    ([{'content': [item('1')], 'last': True}], ['1']),
])
def test_endings(client_factory, pages, expected):
    client, calls = paged_client(client_factory, pages)
    assert [x['numeroConvocatoria'] for x in client.iter_calls(page_size=2)] == expected
    assert len(calls) == len(pages)


@pytest.mark.parametrize('bad', [
    {'content': [item('1')], 'number': 0},
    {'content': [item('2')], 'number': 99},
    {'content': [], 'last': False},
    {'content': [item('2')], 'last': False, 'totalPages': 2},
    {'content': [{}]}, {'content': 'invalid'},
])
def test_inconsistent_or_repeated(client_factory, bad):
    client, calls = paged_client(client_factory, [{'content': [item('1')], 'last': False}, bad])
    with pytest.raises(ValueError):
        list(client.iter_calls(page_size=1, max_pages=3))
    assert len(calls) == 2


@pytest.mark.parametrize('limits,count,requests', [
    ({'max_records': 1}, 1, 1), ({'max_pages': 1}, 2, 1),
    ({'max_pages': 0}, 0, 0), ({'max_records': 0}, 0, 0),
])
def test_limits(client_factory, limits, count, requests):
    client, calls = paged_client(client_factory, [{'content': [item('1'),item('2')], 'last': False}])
    assert len(list(client.iter_calls(page_size=2, **limits))) == count
    assert len(calls) == requests


def test_http_error_propagates(client_factory):
    client = client_factory(lambda r: httpx.Response(403))
    with pytest.raises(HTTPError):
        list(client.iter_calls(max_pages=2))
    with pytest.raises(HTTPError):
        client.get_organs('C')
