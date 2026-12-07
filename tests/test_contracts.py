"""Coherencia de catálogos documentales con la fuente y las peticiones reales."""
import json
from pathlib import Path

import httpx
import pytest

from public_grants.acquisition import BDNSClient, EUClient
from public_grants.acquisition.bdns import SEARCH_FILTERS

API_DOCS = Path(__file__).resolve().parents[1] / 'docs' / 'api'


def read_contract(api, filename):
    # Los catálogos usan el subconjunto JSON de YAML 1.2: sin dependencia YAML.
    return json.loads((API_DOCS / api / filename).read_text())


BDNS_SPEC = read_contract('bdns', 'openapi.json')
BDNS_OPERATIONS = read_contract('bdns', 'operations.yaml')['operations']
EU_OPERATIONS = read_contract('eu', 'operations.yaml')['operations']


@pytest.mark.parametrize('operation', BDNS_OPERATIONS, ids=lambda o: o['name'])
def test_bdns_catalog_matches_openapi(operation):
    official = BDNS_SPEC['paths'][operation['endpoint']][operation['method'].lower()]
    assert official['operationId'] == operation['operation_id']
    assert list(official['responses']['200']['content']) == operation['response']
    assert [p['name'] for p in official.get('parameters', []) if p.get('required')] == operation['required_parameters']
    expected_pointer = 'openapi.json#/paths/' + operation['endpoint'].replace('/', '~1') + '/' + operation['method'].lower()
    assert operation['source'] == expected_pointer


def test_catalog_covers_bdns_scope_and_methods():
    expected = {p for p in BDNS_SPEC['paths']
                if p.startswith(('/convocatorias', '/organos'))}
    assert {o['endpoint'] for o in BDNS_OPERATIONS} == expected
    implemented = {o['client_method'] for o in BDNS_OPERATIONS
                   if o['implementation'] == 'implemented'}
    public_methods = {name for name, value in vars(BDNSClient).items()
                      if callable(value) and not name.startswith('_')}
    assert implemented == public_methods
    assert len({o['name'] for o in BDNS_OPERATIONS}) == len(BDNS_OPERATIONS)
    official_filters = {p['name'] for p in BDNS_SPEC['paths']['/convocatorias/busqueda']['get']['parameters']}
    assert SEARCH_FILTERS | {'page', 'pageSize'} == official_filters


BDNS_CALLS = {
    'search_calls': ((), {'page': 0, 'page_size': 1, 'organos': ['713', '4730'], 'tipoAdministracion': 'C'}),
    'search_latest_calls': ((), {'page': 0, 'page_size': 1, 'order': 'fechaRecepcion', 'direccion': 'desc'}),
    'get_organs': (('C',), {'vpd': 'GE'}),
    'iter_calls': ((), {'max_pages': 1}),
    'get_call': (('406718',), {}),
    'get_documents': (('406718',), {}),
    'download_document': ((36605,), {}),
    'download_documents': (('406718',), {'vpd': 'GE'}),
    'download_call_pdf': ((608268,), {'vpd': 'GE'}),
}


@pytest.mark.parametrize('operation', [o for o in BDNS_OPERATIONS if o['client_method']], ids=lambda o: o['name'])
def test_bdns_methods_send_documented_parameters(operation):
    requests = []
    def handle(request):
        requests.append(request)
        if request.url.path.endswith('/pdf'):
            return httpx.Response(200, content=b'%PDF-1.4 mock')
        return httpx.Response(200, json={'documentos': [], 'content': []})
    with BDNSClient(transport=httpx.MockTransport(handle)) as client:
        args, kwargs = BDNS_CALLS[operation['client_method']]
        result = getattr(client, operation['client_method'])(*args, **kwargs)
        if operation['client_method'] == 'iter_calls':
            list(result)
    request, = requests
    assert request.method == operation['method']
    assert request.url.path.endswith(operation['endpoint'])
    official = BDNS_SPEC['paths'][operation['endpoint']]['get']
    allowed = {p['name'] for p in official.get('parameters', [])}
    assert set(request.url.params) <= allowed
    assert set(operation['required_parameters']) <= set(request.url.params)
    if operation['client_method'] == 'search_calls':
        assert request.url.params.get_list('organos') == ['713', '4730']
        assert request.url.params['tipoAdministracion'] == 'C'


@pytest.mark.parametrize('operation', [o for o in EU_OPERATIONS if o['client_method']], ids=lambda o: o['name'])
def test_eu_catalog_matches_requests_without_claiming_uniqueness(operation):
    original = {'totalResults': 2, 'results': [{'unknown': 1}, {'unknown': 2}],
                'pageNumber': 1, 'pageSize': 10, 'warnings': ['ejemplo simulado']}
    def handle(request):
        assert request.method == operation['method']
        assert str(request.url).split('?')[0] == operation['endpoint']
        return httpx.Response(200, json=original)
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        if operation['client_method'] == 'get_topic':
            result = client.get_topic('IDENTIFICADOR-DE-EJEMPLO')
        else:
            result = client.search_topics()
    assert result == original


def test_eu_pending_operation_has_no_client_method():
    operation, = [o for o in EU_OPERATIONS if o['implementation'] == 'pending']
    assert operation['client_method'] is None
    assert not operation['live_verified']
