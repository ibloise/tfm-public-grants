import os
import pytest
from public_grants.acquisition import BDNSClient, EUClient

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(os.getenv('TFM_INTEGRATION') != '1',
                                 reason='Requiere TFM_INTEGRATION=1')]


def test_bdns_search():
    with BDNSClient() as client:
        assert 'content' in client.search_calls(page_size=1)


def test_eu_search():
    with EUClient() as client:
        result = client.get_topic('HORIZON-CL3-2022-BM-01-01', language='en')
        assert isinstance(result, dict)
        assert isinstance(result['results'], list)
