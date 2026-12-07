"""Integraciones pequeñas, explícitas y opcionales; no crean archivos."""
import json
import os
from pathlib import Path

import pytest

from public_grants.acquisition import EUClient

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(os.getenv('TFM_INTEGRATION') != '1',
                                 reason='Requiere TFM_INTEGRATION=1')]


def test_identifier_language_and_filters():
    with EUClient(max_retries=0, requests_per_second=1) as client:
        response = client.search_topic_by_identifier(
            'ICT-26-2018-2020', language='en', page=1, page_size=2,
            statuses=['31094503'], programmes=['31045243'],
            start_date={'gte': 1509321600000, 'lte': 1509494400000})
    assert response['results']
    for topic in response['results']:
        assert topic['metadata']['identifier'] == ['ICT-26-2018-2020']
        assert topic['metadata']['DATASOURCE'] == ['SEDIA']
        assert topic['language'] == 'en'


def test_official_document():
    fixture = Path(__file__).resolve().parents[1] / 'fixtures/eu/search.json'
    topic = json.loads(fixture.read_text())['results'][0]
    with EUClient(max_retries=0) as client:
        reference, = [r for r in client.get_document_references(topic) if r['relation'] == 'topic']
        data = client.download_document(reference['url'], max_bytes=1024 * 1024,
            expected_size=reference['size'], expected_content_type=reference['format'],
            expected_crc32=reference['crc32'])
    assert data.startswith(b'%PDF-')
