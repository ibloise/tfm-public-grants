from email import policy
from email.parser import BytesParser

import httpx
import pytest

from public_grants.acquisition import EUClient
from public_grants.acquisition.serialization import loads


def test_search_form_and_original_response():
    query = {'bool': {'must': [{'terms': {'status': ['31094502']}}]}}
    original = {'results': [], 'unknown': {'value': None}}
    def handle(request):
        assert request.method == 'POST'
        assert str(request.url).startswith('https://api.tech.ec.europa.eu/search-api/prod/rest/search?')
        assert request.url.params['apiKey'] == 'SEDIA'
        assert request.url.params['language'] == 'en'
        message = BytesParser(policy=policy.default).parsebytes(
            ('Content-Type: ' + request.headers['Content-Type'] + '\r\n\r\n').encode()
            + request.content)
        part, languages = message.iter_parts()
        assert part.get_param('name', header='Content-Disposition') == 'query'
        assert part.get_content_type() == 'application/json'
        assert loads(part.get_payload(decode=True)) == {'bool': {'must': [
            {'terms': {'type': ['1', '2', '8']}},
            {'terms': {'DATASOURCE': ['SEDIA']}}, query]}}
        assert loads(languages.get_payload(decode=True)) == ['en']
        return httpx.Response(200, json=original)
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        assert client.search_topics(query=query, language='en') == original


def test_topic_identifier_and_default_types():
    def handle(request):
        assert request.url.params['text'] == '"HORIZON-CL3-2022-BM-01-01"'
        assert b'"type": ["1", "2", "8"]' in request.content
        return httpx.Response(200, json={'results': [{'extra': 42}]})
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        assert client.get_topic('HORIZON-CL3-2022-BM-01-01')['results'][0]['extra'] == 42
        with pytest.raises(ValueError):
            client.get_topic('')


def test_pagination_filters_and_projection():
    def handle(request):
        assert request.url.params['pageNumber'] == '2'
        assert request.url.params['pageSize'] == '3'
        message = BytesParser(policy=policy.default).parsebytes(
            ('Content-Type: ' + request.headers['Content-Type'] + '\r\n\r\n').encode() + request.content)
        parts = {p.get_param('name', header='Content-Disposition'): loads(p.get_payload(decode=True)) for p in message.iter_parts()}
        assert parts['languages'] == ['en']
        assert parts['displayFields'] == ['identifier', 'title']
        filters = parts['query']['bool']['must']
        assert {'terms': {'DATASOURCE': ['SEDIA']}} in filters
        assert {'terms': {'status': ['31094502']}} in filters
        assert {'terms': {'frameworkProgramme': ['43108390']}} in filters
        assert {'range': {'startDate': {'gte': 123}}} in filters
        assert {'range': {'deadlineDate': {'lte': 456}}} in filters
        return httpx.Response(200, json={'results': [], 'unknown': True})
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        assert client.search_topics(page=2, page_size=3, language='en',
            statuses=['31094502'], programmes=['43108390'], start_date={'gte': 123},
            deadline_date={'lte': 456}, display_fields=['identifier', 'title'])['unknown']


@pytest.mark.parametrize('kwargs', [
    {'page': 0}, {'page': True}, {'page_size': -1}, {'language': ''},
    {'statuses': 'open'}, {'programmes': []}, {'start_date': {'gt': 1}},
    {'start_date': {'gte': '2020-01-01'}}, {'deadline_date': {'gte': 2, 'lte': 1}},
    {'display_fields': 'title'},
])
def test_search_rejects_invalid_inputs_without_network(kwargs):
    with EUClient(transport=httpx.MockTransport(lambda r: pytest.fail('No debe consultar'))) as client:
        with pytest.raises(ValueError):
            client.search_topics(**kwargs)


def test_identifier_keeps_all_matches_and_original_envelope():
    response = {'totalResults': 2, 'results': [{'reference': 'one'}, {'reference': 'two'}]}
    def handle(request):
        assert b'"term": {"identifier": "ICT-26-2018-2020"}' in request.content
        return httpx.Response(200, json=response)
    with EUClient(transport=httpx.MockTransport(handle)) as client:
        assert client.search_topic_by_identifier('ICT-26-2018-2020') == response
        assert client.get_topic('ICT-26-2018-2020') == response
