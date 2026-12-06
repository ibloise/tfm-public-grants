import itertools
import json
from pathlib import Path

import scripts.exp_005_lite as exp5
from public_grants.exp005_verification import (DIMENSIONS, DIMENSION_STATES,
    JUDGMENT_SCHEMA, build_verification_prompt, compare_assertions,
    derive_global_status, fingerprint, structural_decision, validate_judgment)
from public_grants.llm import GenerationResult
from public_grants.rag.evidence import EvidenceBundle


ROOT = Path(__file__).parents[1]
BUNDLE = EvidenceBundle.load(ROOT / 'reports/rag-005-close/examples/sedia-exceptions.json')
EVIDENCE_ID = BUNDLE.data['evidence'][0]['evidence_id']


def test_call_context_reaches_effective_generation_request_without_extractor_or_reference(monkeypatch, tmp_path):
    sent = {}
    context = {'source': 'sedia', 'identifier': 'TOPIC-1', 'topic_id': 'TOPIC-1',
        'parent_call_id': 'CALL-1', 'title': 'Target title', 'programme': 'Programme',
        'alternate_ids': [], 'version': 'call-context-v1'}
    prompt = build_verification_prompt(call_context=context, field_id='expected_grants',
        candidate={'value': '1', 'normalized_value': {'value': 1}, 'evidence_ids': [EVIDENCE_ID]},
        bundle=BUNDLE)
    class Provider:
        def generate(self, request):
            sent['request'] = request
            response = json.dumps({'grounding': 'supported', 'concept': 'supported',
                'applicability': 'supported', 'explanation': 'La evidencia lo respalda.'})
            return GenerationResult(response=response, provider='ollama', requested_model='qwen3.5:9b',
                effective_schema=request.json_schema, effective_model={'gpu_execution': {
                    'processor': '100% GPU', 'context_length': 8192}}, input_tokens=100,
                output_tokens=20, finish_reason='stop')
    case = {'sample_id': 'case-1', 'call_id': 'TOPIC-1', 'field_id': 'expected_grants',
        'call_context': context, 'bundle_path': str((ROOT / 'reports/rag-005-close/examples/sedia-exceptions.json').relative_to(ROOT)),
        'bundle_fingerprint': BUNDLE.data['identity']['content_fingerprint']}
    candidate = {'candidate_id': 'candidate-1', 'case': case, 'value_original': '1',
        'normalized_value': {'value': 1}, 'normalization_status': 'normalized',
        'evidence_ids': [EVIDENCE_ID], 'bundle_fingerprint': case['bundle_fingerprint'],
        'structural_validation': {'structurally_valid': True, 'issues': []}}
    monkeypatch.setattr(exp5, 'OUT', tmp_path)
    assert exp5._run_one(candidate, 'qwen', Provider(), {'processor': '100% GPU'}) == 'completed'
    request = sent['request']
    assert request.messages == prompt['messages']
    user = json.loads(request.messages[1]['content'])
    assert user['target_call'] == context
    assert user['field_definition']['semantics']
    assert user['candidate']['value'] == '1'
    assert user['candidate']['normalized_value'] == {'value': 1}
    assert user['evidence'][0]['evidence_id'] == EVIDENCE_ID
    serialized = request.messages[1]['content']
    assert 'extractor' not in serialized.lower()
    assert 'reference_astra' not in serialized.lower()
    assert 'adjudication' not in serialized.lower()
    record = json.loads((tmp_path / 'runs/qwen/candidate-1/attempt-001.json').read_text())
    assert record['messages'] == request.messages
    assert record['raw_response'] and record['validation']['schema_valid']


def test_contract_and_global_precedence_for_all_64_dimension_combinations():
    for states in itertools.product(DIMENSION_STATES, repeat=3):
        judgment = dict(zip(DIMENSIONS, states))
        if 'unsupported' in states:
            expected = 'unsupported'
        elif 'uncertain' in states:
            expected = 'indeterminate'
        elif 'partial' in states:
            expected = 'partially_supported'
        else:
            expected = 'supported'
        assert derive_global_status(judgment) == expected
    valid = json.dumps({'grounding': 'supported', 'concept': 'partial',
        'applicability': 'uncertain', 'explanation': 'Breve.'})
    assert validate_judgment(valid)['schema_valid'] is True
    assert validate_judgment('{"grounding":"no"}')['schema_valid'] is False
    assert set(JUDGMENT_SCHEMA['properties']) == {*DIMENSIONS, 'explanation'}


def test_correct_textual_candidate_remains_verifiable_when_normalization_failed():
    candidate = {'value': 'Universities may apply if established in a Member State.',
        'normalized_value': None, 'evidence_ids': [EVIDENCE_ID]}
    prompt = build_verification_prompt(call_context={'source': 'sedia', 'identifier': 'x'},
        field_id='eligible_entity_types', candidate=candidate, bundle=BUNDLE)
    body = json.loads(prompt['messages'][1]['content'])
    assert body['candidate']['value'] == candidate['value']
    assert body['candidate']['normalized_value'] is None


def test_invalid_citations_are_rejected_deterministically_before_inference():
    row = {'sample_id': 's1', 'field_id': 'expected_grants',
        'bundle_fingerprint': BUNDLE.data['identity']['content_fingerprint'], 'call_context': {'identifier': 'x'}}
    candidate = {'value_text': '1', 'evidence_ids': ['E999'], 'valid_evidence_ids': [],
        'structurally_valid': False, 'normalization': {'normalization_status': 'normalized'}}
    result = structural_decision(candidate, expected_sample_id='s1', row=row, bundle=BUNDLE)
    assert result['decision'] == 'excluded_structural'
    assert not result['structurally_valid']


def test_complementary_eligibility_assertions_are_not_called_contradictions():
    assert compare_assertions('eligible_entity_types', {'value': 'Universities', 'normalized_value': None},
        {'value': 'Research centres', 'normalized_value': None}) == 'complementary_or_not_comparable'
    assert compare_assertions('expected_grants', {'value': '1', 'normalized_value': {'value': 1}},
        {'value': '2', 'normalized_value': {'value': 2}}) == 'complementary_or_not_comparable'


def test_strict_identity_includes_normalization_and_cited_evidence_set():
    base = exp5._candidate_identity('s1', 'budget', 'EUR 6 million', {'amount': '6'}, 'bundle', ['E1','E2'])
    reordered = exp5._candidate_identity('s1', 'budget', 'EUR 6 million', {'amount': '6'}, 'bundle', ['E2','E1'])
    changed_value = exp5._candidate_identity('s1', 'budget', 'EUR 6 million', {'amount': '6000000'}, 'bundle', ['E1','E2'])
    assert fingerprint(base) == fingerprint(reordered)
    assert fingerprint(base) != fingerprint(changed_value)


def test_strict_duplicate_preserves_provenance_from_each_extractor():
    record = {'provenance': []}
    first = {'extractor': 'qwen', 'artifact': 'qwen.json', 'candidate_index': 0}
    second = {'extractor': 'ministral', 'artifact': 'ministral.json', 'candidate_index': 2}
    exp5._append_provenance(record, first)
    exp5._append_provenance(record, second)
    exp5._append_provenance(record, first)
    assert record['provenance'] == [first, second]


def test_invalid_provider_response_is_persisted_and_completed_attempt_is_not_repeated(monkeypatch, tmp_path):
    class InvalidProvider:
        calls = 0
        def generate(self, request):
            self.calls += 1
            return GenerationResult(response='not-json', provider='ollama', requested_model='qwen3.5:9b',
                effective_model={'gpu_execution': {'processor': '100% GPU', 'context_length': 8192}})
    case = {'sample_id': 'case-2', 'call_id': 'TOPIC-1', 'field_id': 'expected_grants',
        'call_context': {'source': 'sedia', 'identifier': 'TOPIC-1'},
        'bundle_path': 'reports/rag-005-close/examples/sedia-exceptions.json',
        'bundle_fingerprint': BUNDLE.data['identity']['content_fingerprint']}
    candidate = {'candidate_id': 'candidate-2', 'case': case, 'value_original': '1',
        'normalized_value': None, 'normalization_status': 'not_normalizable',
        'evidence_ids': [EVIDENCE_ID], 'bundle_fingerprint': case['bundle_fingerprint'],
        'structural_validation': {'structurally_valid': True, 'issues': []}}
    monkeypatch.setattr(exp5, 'OUT', tmp_path)
    provider = InvalidProvider()
    assert exp5._run_one(candidate, 'qwen', provider, {'processor': '100% GPU'}) == 'invalid_response'
    saved = json.loads((tmp_path / 'runs/qwen/candidate-2/attempt-001.json').read_text())
    assert saved['raw_response'] == 'not-json'
    assert exp5._run_one(candidate, 'qwen', provider, {'processor': '100% GPU'}) == 'preserved'
    assert provider.calls == 1


def test_structurally_excluded_candidate_is_logged_without_provider_call(monkeypatch, tmp_path):
    case = {'sample_id': 'case-3', 'call_id': 'TOPIC-1', 'field_id': 'expected_grants',
        'call_context': {'source': 'sedia', 'identifier': 'TOPIC-1'},
        'bundle_path': 'reports/rag-005-close/examples/sedia-exceptions.json',
        'bundle_fingerprint': BUNDLE.data['identity']['content_fingerprint']}
    candidate = {'candidate_id': 'candidate-3', 'case': case, 'structural_validation': {
        'structurally_valid': False, 'issues': ['invalid_evidence_ids']}}
    class NeverCall:
        def generate(self, request): raise AssertionError('No debe invocarse el proveedor.')
    monkeypatch.setattr(exp5, 'OUT', tmp_path)
    assert exp5._run_one(candidate, 'qwen', NeverCall(), None) == 'excluded'
    saved = json.loads((tmp_path / 'runs/qwen/candidate-3/attempt-001.json').read_text())
    assert saved['inference_invoked'] is False
    assert saved['deterministic_decision']['issues'] == ['invalid_evidence_ids']


def test_provider_operational_error_is_persisted_without_semantic_status(monkeypatch, tmp_path):
    case = {'sample_id': 'case-4', 'call_id': 'TOPIC-1', 'field_id': 'expected_grants',
        'call_context': {'source': 'sedia', 'identifier': 'TOPIC-1'},
        'bundle_path': 'reports/rag-005-close/examples/sedia-exceptions.json',
        'bundle_fingerprint': BUNDLE.data['identity']['content_fingerprint']}
    candidate = {'candidate_id': 'candidate-4', 'case': case, 'value_original': '1',
        'normalized_value': None, 'normalization_status': 'not_normalizable',
        'evidence_ids': [EVIDENCE_ID], 'bundle_fingerprint': case['bundle_fingerprint'],
        'structural_validation': {'structurally_valid': True, 'issues': []}}
    class FailedProvider:
        def generate(self, request): raise TimeoutError('synthetic timeout')
    monkeypatch.setattr(exp5, 'OUT', tmp_path)
    assert exp5._run_one(candidate, 'qwen', FailedProvider(), {'processor': '100% GPU'}) == 'technical_error'
    saved = json.loads((tmp_path / 'runs/qwen/candidate-4/attempt-001.json').read_text())
    assert saved['status'] == 'technical_error'
    assert saved['error']['type'] == 'TimeoutError'
    assert saved['global_status'] is None


def test_completed_verification_is_reused_on_resume(monkeypatch, tmp_path):
    case = {'sample_id': 'case-5', 'call_id': 'TOPIC-1', 'field_id': 'expected_grants',
        'call_context': {'source': 'sedia', 'identifier': 'TOPIC-1'},
        'bundle_path': 'reports/rag-005-close/examples/sedia-exceptions.json',
        'bundle_fingerprint': BUNDLE.data['identity']['content_fingerprint']}
    candidate = {'candidate_id': 'candidate-5', 'case': case, 'value_original': '1',
        'normalized_value': {'value': 1}, 'normalization_status': 'normalized',
        'evidence_ids': [EVIDENCE_ID], 'bundle_fingerprint': case['bundle_fingerprint'],
        'structural_validation': {'structurally_valid': True, 'issues': []}}
    class GoodProvider:
        calls = 0
        def generate(self, request):
            self.calls += 1
            return GenerationResult(response=json.dumps({'grounding': 'supported', 'concept': 'supported',
                'applicability': 'supported', 'explanation': 'Respaldado.'}), provider='ollama',
                requested_model='qwen3.5:9b', effective_model={'gpu_execution': {
                    'processor': '100% GPU', 'context_length': 8192}})
    monkeypatch.setattr(exp5, 'OUT', tmp_path)
    provider=GoodProvider()
    assert exp5._run_one(candidate, 'qwen', provider, {'processor': '100% GPU'}) == 'completed'
    assert exp5._run_one(candidate, 'qwen', provider, {'processor': '100% GPU'}) == 'preserved'
    assert provider.calls == 1


def test_offline_report_handles_prepared_manifest_without_inference(monkeypatch, tmp_path):
    monkeypatch.setattr(exp5, 'OUT', ROOT / 'reports/exp-005-lite')
    manifest = exp5.load_manifest()
    monkeypatch.setattr(exp5, 'OUT', tmp_path)
    exp5.write_json(tmp_path / 'manifest.json', manifest)
    exp5.report()
    assert (tmp_path / 'metrics.csv').is_file()
    assert (tmp_path / 'paired_comparison.csv').is_file()
    assert (tmp_path / 'agreement.csv').is_file()
    assert (tmp_path / 'REPORT.md').is_file()
    report = (tmp_path / 'REPORT.md').read_text()
    assert 'no se calculan sensibilidad' in report
