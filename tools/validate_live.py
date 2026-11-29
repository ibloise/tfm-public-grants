"""Validación puntual; no almacena documentos ni JSON de convocatorias."""
import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
from public_grants import BDNSClient, EUClient

records = []

def observe(response):
    record = dict(method=response.request.method, url=str(response.request.url),
                  status=response.status_code, content_type=response.headers.get('content-type'),
                  location=response.headers.get('location'))
    records.append(record)


def attempt(name, action):
    try:
        result = action()
        print(name, json.dumps(result, ensure_ascii=False))
        return result
    except Exception as exc:
        records.append(dict(operation=name, error=type(exc).__name__, detail=str(exc)))
        print(name, type(exc).__name__, str(exc))


def bdns():
    with BDNSClient(follow_redirects=True) as client:
        client._client.event_hooks['response'] = [observe]
        result = client.search_calls(page=0, page_size=1, numeroConvocatoria='406718')
        records[-1]['json_keys'] = list(result)
        detail = client.get_call('406718')
        records[-1]['json_keys'] = list(detail)
        documents = detail.get('documentos', [])
        records[-1]['documents'] = documents
        if documents:
            document = documents[0]
            print('document_metadata', document)
            document_id = document.get('id')
            if document_id is not None:
                binary = client.download_document(document_id)
                records[-1].update(size=len(binary), signature_hex=binary[:16].hex(),
                                   pdf_signature=binary.startswith(b'%PDF-'))
        binary = client.download_documents('406718', vpd='GE')
        valid = zipfile.is_zipfile(io.BytesIO(binary))
        records[-1].update(size=len(binary), signature_hex=binary[:16].hex(), valid_zip=valid)
        if valid:
            with zipfile.ZipFile(io.BytesIO(binary)) as archive:
                records[-1]['zip_entries'] = archive.namelist()
                records[-1]['bad_crc_entry'] = archive.testzip()
        return {'completed': True}


def eu():
    identifier = 'HORIZON-CL3-2022-BM-01-01'
    with EUClient(follow_redirects=True) as client:
        client._client.event_hooks['response'] = [observe]
        result = client.get_topic(identifier, language='en')
        records[-1].update(json_keys=list(result), totalResults=result.get('totalResults'),
                           pageNumber=result.get('pageNumber'), pageSize=result.get('pageSize'))
        records[-1]['identities'] = [
            {'reference': item.get('reference'), 'url': item.get('url'),
             'identifier': item.get('metadata', {}).get('identifier'),
             'language': item.get('metadata', {}).get('language')}
            for item in result.get('results', [])]
        urls = {item.get('url') for item in result.get('results', [])}
        if len(urls) == 1:
            url = urls.pop()
            # Seguir únicamente el enlace devuelto por la API, sin construir rutas.
            if url and url.startswith('https://ec.europa.eu/info/funding-tenders/opportunities/data/topicDetails/'):
                response = client.request('GET', url)
                topic = response.json()
                records[-1]['json_keys'] = list(topic) if isinstance(topic, dict) else None
                records[-1]['identity_fields'] = {k:v for k,v in topic.items()
                    if 'identifier' in k.lower() or k.lower() in ('id', 'code')}
        return {'results': len(result.get('results', []))}


if __name__ == '__main__':
    attempt('bdns', bdns)
    attempt('eu', eu)
    Path('docs/api/integration-results.json').write_text(json.dumps(
        {'checked_at': datetime.now(timezone.utc).isoformat(), 'requests': records},
        ensure_ascii=False, indent=2) + '\n')
