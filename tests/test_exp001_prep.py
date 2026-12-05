from scripts.exp_001_prep.prepare_reference import (
    build_status_mapping,
    candidate_structural_check,
    literal_match,
    matching_chunks,
    partial_chunk_candidates,
    normalize_text,
    parse_json_cell,
    stable_id,
)


def make_chunk(chunk_id, text, position, *, sha='a' * 64, document='doc-1'):
    return {'chunk_id': chunk_id, 'text': text, 'position': position,
        'source_document_sha256': sha, 'indexed_document_id': document,
        'occurrences': [{'occurrence_id': 'occ-' + chunk_id, 'capture_id': 'capture-1'}]}


def test_json_cell_decode_preserves_unparseable_original_as_text():
    decoded, issue = parse_json_cell('["12", "13"]')
    assert decoded == ['12', '13']
    assert issue is None
    original = '12 EUR (estimado)'
    decoded, issue = parse_json_cell(original)
    assert decoded == original
    assert issue


def test_conservative_text_normalization_only_normalizes_unicode_entities_and_spaces():
    assert normalize_text('A&nbsp;  B') == 'A B'
    assert literal_match('Café\u00a0EU', 'Café EU') == 'normalized_match'
    assert literal_match('EUR', 'eur') is None
    assert literal_match('one, two', 'one two') is None


def test_literal_chunk_match_is_document_hash_scoped():
    chunks = [make_chunk('c1', 'A quoted sentence.', 1),
              make_chunk('c2', 'A quoted sentence.', 1, sha='b' * 64)]
    matches, method, relation = matching_chunks('A quoted sentence.', chunks, 'a' * 64)
    assert [item['chunk_id'] for item in matches] == ['c1']
    assert (method, relation) == ('exact', 'single_chunk')
    matches, method, _ = matching_chunks('A quoted sentence.', chunks, 'c' * 64)
    assert not matches and method is None


def test_evidence_distributed_across_adjacent_chunks_is_complementary():
    chunks = [make_chunk('c1', 'The funding amount is EUR', 1),
              make_chunk('c2', '12 million for the topic.', 2)]
    matches, method, relation = matching_chunks('The funding amount is EUR 12 million for the topic.',
        chunks, 'a' * 64)
    assert {item['chunk_id'] for item in matches} == {'c1', 'c2'}
    assert method == 'normalized'
    assert relation == 'complementary_chunks'


def test_partial_locator_match_is_a_candidate_and_not_full_literal_proof():
    quote='The minimum contribution expected for each project will be EUR 5 million. Additional note applies.'
    chunk=make_chunk('c1','The minimum contribution expected for each project will be EUR 5 million. A different note applies.',1)
    chunk['page_start']=7; chunk['page_end']=7
    found,coverage,kind=partial_chunk_candidates(quote,[chunk],'a'*64,'7')
    assert found==[chunk]
    assert 0.75 <= coverage < 1
    assert kind=='partial'
    found,coverage,kind=partial_chunk_candidates(quote,[chunk],'b'*64,'7')
    assert found==[] and kind is None


def test_status_correspondence_does_not_conflate_negative_or_unassessed_states():
    mapping = build_status_mapping([
        {'status': 'not_stated'}, {'status': 'not_assessed'},
        {'status': 'ambiguous|document_general'}, {'status': 'json_nested'},
    ])
    rows = {item['original_status']: item for item in mapping['rows']}
    assert rows['not_stated']['candidate_system_state'] is None
    assert rows['not_assessed']['candidate_system_state'] == 'not_evaluated'
    assert rows['ambiguous']['candidate_system_state'] == 'ambiguous'
    assert rows['document_general']['candidate_system_state'] is None
    assert mapping['explicit_non_equivalences']['not_stated'] == [
        'not_found', 'insufficient_evidence', 'not_applicable', 'not_assessed']


def test_structural_validation_does_not_coerce_audit_text_to_catalog_value():
    valid, issue = candidate_structural_check(['11 800 000 EUR'], 'monetary_amount')
    assert not valid and issue


def test_annotation_identifiers_are_stable_and_identity_sensitive():
    assert stable_id('call-1', 'total_budget') == stable_id('call-1', 'total_budget')
    assert stable_id('call-1', 'total_budget') != stable_id('call-1', 'topic_budget')
