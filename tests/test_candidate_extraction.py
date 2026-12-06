import json
from pathlib import Path

from public_grants.call_context import CallContext
from public_grants.candidate_extraction import (CANDIDATE_SCHEMA, build_candidate_prompt,
    normalize_candidate, to_verification_candidate, validate_candidate_response)
from public_grants.rag.evidence import EvidenceBundle
from public_grants.llm import GenerationResult
from public_grants.llm import OllamaProvider
import scripts.exp_004_lite as exp004


ROOT = Path(__file__).parents[1]
BUNDLE_PATH = ROOT / 'reports/rag-005-close/examples/sedia-exceptions.json'
BUNDLE = EvidenceBundle.load(BUNDLE_PATH)


def test_v3_prompt_includes_full_call_context_field_definition_and_evidence_in_request_messages():
    context = CallContext('sedia', 'TOPIC-1', topic_id='TOPIC-1',
        parent_call_id='CALL-1', title='Título objetivo', programme='Horizon Europe')
    prompt = build_candidate_prompt('expected_grants', BUNDLE,
        call_context=context, call_title='Título objetivo')
    user_message = json.loads(prompt['messages'][1]['content'])
    context_json = json.loads(json.dumps(context.to_dict()))
    assert prompt['json_schema'] == CANDIDATE_SCHEMA
    assert user_message['target_call'] == context_json
    assert user_message['topic_id'] == 'TOPIC-1'
    assert user_message['topic_title'] == 'Título objetivo'
    assert user_message['parent_call_id'] == 'CALL-1'
    assert user_message['field_definition']['semantics']
    assert user_message['evidence']
    assert 'busca activamente' in prompt['messages'][0]['content']
    assert 'Ejemplos sintéticos' in prompt['messages'][0]['content']


def test_integer_candidate_is_preserved_and_normalized_with_valid_evidence():
    evidence_id = BUNDLE.data['evidence'][0]['evidence_id']
    result = validate_candidate_response(json.dumps({'candidates': [
        {'value': '1', 'evidence_ids': [evidence_id]}]}), 'expected_grants', BUNDLE)
    candidate = result['candidates'][0]
    assert result['valid_json'] and result['schema_valid']
    assert candidate['value_original'] == '1'
    assert candidate['citation_valid'] and candidate['structurally_valid']
    assert candidate['normalization']['normalized_value']['value'] == 1
    assert candidate['normalization']['domain_valid'] is True


def test_money_normalization_preserves_scale_and_ambiguous_values_stay_textual():
    normalized = normalize_candidate('EUR 6 million', 'topic_budget')
    assert normalized['normalized_value']['amount'] == '6'
    assert normalized['normalized_value']['currency'] == 'EUR'
    assert normalized['normalized_value']['unit'] == 'million'
    assert normalize_candidate('EUR 800.000', 'topic_budget')['normalization_status'] == 'not_normalizable'


def test_duration_ranges_and_recognized_funding_categories_normalize_losslessly():
    duration = normalize_candidate('de 12 a 24 meses', 'project_duration')
    assert duration['normalized_value']['minimum'] == '12'
    assert duration['normalized_value']['maximum'] == '24'
    assert duration['normalized_value']['unit'] == 'months'
    funding = normalize_candidate('Horizon Europe lump sum grant', 'funding_model')
    assert funding['normalized_value'][0]['code'] == 'lump_sum'
    assert funding['normalized_value'][0]['original'] == 'Horizon Europe lump sum grant'


def test_textual_eligibility_candidate_survives_without_lossy_normalization():
    candidate = {'value_text': 'Universities may apply if established in an EU Member State.',
        'normalization': {'normalization_status': 'not_normalizable', 'normalized_value': None},
        'valid_evidence_ids': ['E001']}
    result = normalize_candidate(candidate['value_text'], 'eligible_entity_types')
    assert result['normalized_value'] is None
    assert result['original_value'] == candidate['value_text']
    adapted = to_verification_candidate('eligible_entity_types', {
        **candidate, 'normalization': result})
    assert adapted['value'] == candidate['value_text']
    assert adapted['candidate_text'] == candidate['value_text']


def test_schema_and_citation_failures_keep_candidates_and_empty_is_not_absence():
    output = validate_candidate_response(json.dumps({'candidates': [
        {'value': '1', 'evidence_ids': ['E-FOREIGN'], 'extra': True}]}),
        'expected_grants', BUNDLE)
    assert output['candidate_count'] == 1
    assert output['schema_valid'] is False
    assert output['candidates'][0]['citation_valid'] is False
    assert output['candidates'][0]['structurally_valid'] is False
    assert output['candidates'][0]['raw_candidate']['value'] == '1'
    empty = validate_candidate_response('{"candidates":[]}', 'expected_grants', BUNDLE)
    assert empty['candidates_empty'] is True
    assert empty['empty_is_not_documentary_absence'] is True


def test_runner_sends_context_definition_and_bundle_in_effective_generation_request(monkeypatch, tmp_path):
    context = CallContext('sedia', 'TOPIC-1', topic_id='TOPIC-1',
        parent_call_id='CALL-1', title='Título objetivo', programme='Horizon Europe')
    evidence_id = BUNDLE.data['evidence'][0]['evidence_id']
    sent = {}
    def fake_generate(self, request):
        sent['request'] = request
        return GenerationResult(response=json.dumps({'candidates': [
            {'value': '1', 'evidence_ids': [evidence_id]}]}), provider='ollama',
            requested_model='qwen3.5:9b', effective_schema=request.json_schema,
            effective_model={'gpu_execution': {'processor': '100% GPU', 'context_length': 8192}},
            input_tokens=100, output_tokens=20, finish_reason='stop')
    monkeypatch.setattr(exp004, 'OUT', tmp_path)
    monkeypatch.setattr(exp004.exp2, '_ensure_local_model_loaded', lambda model, provider: {
        'provider': 'ollama', 'model': model, 'digest': 'fixture',
        'processor': '100% GPU', 'context_length': 8192})
    monkeypatch.setattr(OllamaProvider, 'generate', fake_generate)
    row = {'sample_id': 'synthetic-case', 'call_id': 'TOPIC-1', 'call_title': 'Título objetivo',
        'field_id': 'expected_grants', 'bundle_path': str(BUNDLE_PATH.relative_to(ROOT)),
        'bundle_fingerprint': BUNDLE.data['identity']['content_fingerprint'],
        'call_context': context.to_dict()}
    assert exp004.run_case(row, 'qwen') == 'completed'
    request = sent['request']
    assert request.messages[0]['content']
    user = json.loads(request.messages[1]['content'])
    assert user['target_call'] == json.loads(json.dumps(context.to_dict()))
    assert user['topic_title'] == 'Título objetivo'
    assert user['parent_call_id'] == 'CALL-1'
    assert user['field_definition']['semantics']
    assert user['evidence']
    log = json.loads((tmp_path / 'runs/qwen/synthetic-case/attempt-001.json').read_text())
    assert log['messages'] == request.messages
    assert log['original_schema'] == request.json_schema
    assert log['gpu_confirmed'] is True
