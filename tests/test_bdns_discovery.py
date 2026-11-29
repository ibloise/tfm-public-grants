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


def latest_item(code, received):
    return {'numeroConvocatoria': str(code), 'fechaRecepcion': received, 'other': code}


def latest_page(page, items, *, total_pages=2, total_elements=4, last=None):
    if last is None:
        last = page == total_pages - 1
    return {'content': items, 'number': page, 'pageable': {'pageNumber': page},
            'pageSize': 2, 'numberOfElements': len(items), 'totalPages': total_pages,
            'totalElements': total_elements, 'last': last}


def test_latest_descending_and_duplicate_across_pages(client_factory):
    one, two, three = latest_item('1', '2026-10-03'), latest_item('2', '2026-10-02'), latest_item('3', '2026-10-01')
    pages = [latest_page(0, [one, two]), latest_page(1, [two, three])]
    client, calls = paged_client(client_factory, pages)
    assert list(client._iter_latest_calls(max_records=3, page_size=2, max_pages=2)) == [one, two, three]
    assert [r.url.params['direccion'] for r in calls] == ['desc', 'desc']
    assert [r.url.params['order'] for r in calls] == ['fechaRecepcion', 'fechaRecepcion']


def test_latest_equal_dates_keep_api_order(client_factory):
    first = latest_item('one', '2026-10-03')
    second = latest_item('two', '2026-10-03')
    client, _ = paged_client(client_factory, [latest_page(0, [first, second], total_pages=1, last=True)])
    assert list(client._iter_latest_calls(max_records=2, page_size=2, max_pages=1)) == [first, second]


@pytest.mark.parametrize('items,error', [
    ([latest_item('1', '2026-10-01'), latest_item('2', '2026-10-02')], 'no monótono'),
    ([latest_item('1', '2026-10-01'), {'numeroConvocatoria': '2'}], 'ausente'),
    ([latest_item('1', '2026-10-01'), latest_item('2', 'not-a-date')], 'inválida'),
])
def test_latest_rejects_unorderable_records(client_factory, items, error):
    page = latest_page(0, items, total_pages=1, last=True)
    client, _ = paged_client(client_factory, [page])
    with pytest.raises(ValueError, match=error):
        list(client._iter_latest_calls(max_records=2, page_size=2, max_pages=1))


def test_latest_rejects_early_end_and_inconsistent_page_metadata(client_factory):
    short = latest_page(0, [latest_item('1', '2026-10-03')], total_pages=1, total_elements=1, last=True)
    client, _ = paged_client(client_factory, [short])
    with pytest.raises(ValueError, match='devolvió'):
        list(client._iter_latest_calls(max_records=2, page_size=2, max_pages=1))
    bad = latest_page(0, [latest_item('1', '2026-10-03'), latest_item('2', '2026-10-02')])
    bad['numberOfElements'] = 1
    client, _ = paged_client(client_factory, [bad])
    with pytest.raises(ValueError, match='numberOfElements'):
        list(client._iter_latest_calls(max_records=2, page_size=2, max_pages=1))
