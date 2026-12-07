"""Pruebas reales acotadas: activación explícita mediante TFM_INTEGRATION=1."""
import os
import pytest
from public_grants.acquisition import BDNSClient

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.getenv('TFM_INTEGRATION') != '1', reason='Requiere TFM_INTEGRATION=1')]


def walk(tree):
    if isinstance(tree, dict):
        yield tree
        yield from walk(tree.get('children', []))
    elif isinstance(tree, list):
        for node in tree:
            yield from walk(node)


def test_known_call():
    with BDNSClient(max_retries=0) as client:
        assert client.get_call('406718')['codigoBDNS'] == '406718'


@pytest.mark.parametrize('admin,name', [
    ('C', 'CENTRO PARA EL DESARROLLO TECNOLÓGICO Y LA INNOVACIÓN E.P.E'),
    ('A', 'AGENCIA VASCA DE DESARROLLO EMPRESARIAL'),
])
def test_organ_search_two_pages(admin, name):
    with BDNSClient(max_retries=0) as client:
        matches = [node for node in walk(client.get_organs(admin, vpd='GE'))
                   if node.get('descripcion') == name]
        assert len(matches) == 1
        items = list(client.iter_calls(page_size=1, max_pages=2, max_records=2,
            tipoAdministracion=admin, organos=[str(matches[0]['id'])], vpd='GE',
            order='numeroConvocatoria', direccion='asc'))
        assert len(items) == 2
        assert len({item['numeroConvocatoria'] for item in items}) == 2
        assert all(item['nivel3'] == name for item in items)
