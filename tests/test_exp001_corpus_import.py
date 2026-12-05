import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'exp_001_corpus'))
import import_astra_corpus as importer


def make_source(root: Path) -> None:
    (root / 'topics').mkdir(parents=True)
    selected = []
    coverage = {}
    for number in range(60):
        call_id = f'TOPIC-{number:02}'
        selected.append({'identifier': call_id})
        coverage[call_id] = {'topic_status': 'ok', 'errors': None}
        folder = root / 'topics' / call_id
        folder.mkdir()
        (folder / 'topic_record.json').write_text(json.dumps({
            'identifier': call_id, 'metadata': {'identifier': [call_id], 'language': ['en']}
        }), encoding='utf-8')
        (folder / 'search_response.json').write_text(json.dumps({'results': []}), encoding='utf-8')
    (root / 'selection.json').write_text(json.dumps(selected), encoding='utf-8')
    (root / 'report.json').write_text(json.dumps({
        'generated_at_utc': '2026-01-01T00:00:00Z', 'pdf_urls_unique': 0,
        'pdf_urls_verified': 0, 'topic_coverage': coverage,
    }), encoding='utf-8')
    (root / 'document_manifest.json').write_text('{}', encoding='utf-8')
    (root / 'document_relations.json').write_text('{}', encoding='utf-8')
    (root / 'references_non_pdf.json').write_text('[]', encoding='utf-8')


def test_import_records_retrospective_provenance_without_inventing_capture_date(tmp_path):
    source = tmp_path / 'source'
    corpus = tmp_path / 'corpus_exp001'
    source.mkdir()
    make_source(source)
    before = importer.inventory(source)

    result = importer.import_corpus(source, corpus, audit_zip_sha256='a' * 64,
                                    imported_at='2026-02-01T00:00:00+00:00')

    assert result['corpus_status']['calls'] == 60
    assert result['corpus_status']['captures'] == 60
    assert result['import_manifest']['calls_with_topic_record'] == 60
    assert result['import_manifest']['source_capture_time_recorded'] is False
    assert importer.inventory(source) == before
    with importer.CorpusIndex(corpus).connect() as db:
        rows = db.execute('SELECT captured_at,status,manifest_json FROM captures').fetchall()
    assert {row['captured_at'] for row in rows} == {'unknown'}
    assert {row['status'] for row in rows} == {'completed_technically'}
    manifest = json.loads(rows[0]['manifest_json'])
    assert manifest['source_capture_at'] is None
    assert manifest['source_dataset_generated_at_utc'] == '2026-01-01T00:00:00Z'


def test_topic_directory_mapping_resolves_full_ids_and_rejects_missing_rows(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    make_source(source)
    selected = json.loads((source / 'selection.json').read_text())
    assert len(importer.topic_directories(source, selected)) == 60
    shutil.rmtree(source / 'topics' / 'TOPIC-59')
    with pytest.raises(ValueError, match='faltantes'):
        importer.topic_directories(source, selected)


def test_object_import_requires_content_hash_and_size_to_match(tmp_path):
    source = tmp_path / 'source'
    content = b'PDF fixture bytes'
    digest = __import__('hashlib').sha256(content).hexdigest()
    object_dir = source / 'objects' / digest[:2]
    object_dir.mkdir(parents=True)
    path = object_dir / f'{digest}.pdf'
    path.write_bytes(content)
    row = {'sha256': digest, 'size_bytes': len(content)}
    assert importer._verified_object(source, row) == path
    with pytest.raises(ValueError, match='no válido'):
        importer._verified_object(source, {**row, 'size_bytes': len(content) + 1})
