import json
from pathlib import Path

import pytest

from public_grants.consolidation import consolidate_call
from public_grants.extraction import ExtractionValidator
from public_grants.llm import GenerationResult, SyntheticProvider
from public_grants.rag.evidence import EvidenceBundle
from public_grants.verification import SemanticVerifier


@pytest.fixture
def bundle():
    return EvidenceBundle.load(Path(__file__).parents[1] /
        'reports/rag-005-close/examples/sedia-exceptions.json')


def test_semantic_verifier_uses_only_declared_evidence_and_excludes_justification(bundle):
    answer = {'field': 'total_budget', 'verification_status': 'supported',
        'evidence_ids': ['E001'], 'checks': {'value': 'supported'}, 'issues': [],
        'explanation': 'El importe aparece en la cita.'}
    provider = SyntheticProvider(answer)
    candidate = {'field': 'total_budget', 'status': 'extracted',
        'value': {'amount': '10', 'currency': 'EUR'}, 'evidence_ids': ['E001'],
        'justification': 'E001 lo confirma'}
    result = SemanticVerifier(provider, model='fixture').verify_candidate(candidate, bundle)
    assert result['verification']['verification_status'] == 'supported'
    assert 'justification' not in json.loads(provider.requests[0].messages[1]['content'])['candidate']
    assert provider.requests[0].json_schema['properties']['verification_status']['enum']


def test_semantic_verifier_rejects_citation_outside_input_bundle(bundle):
    provider = SyntheticProvider({'field': 'total_budget', 'verification_status': 'supported',
        'evidence_ids': ['E999'], 'checks': {}, 'issues': [], 'explanation': 'ok'})
    result = SemanticVerifier(provider, model='fixture').verify_candidate(
        {'field': 'total_budget', 'status': 'extracted', 'evidence_ids': ['E001']}, bundle)
    assert result['verification']['verification_status'] == 'error'


def test_semantic_verifier_rejects_unlisted_explanation_reference(bundle):
    provider = SyntheticProvider({'field': 'total_budget', 'verification_status': 'supported',
        'evidence_ids': ['E001'], 'checks': {}, 'issues': [],
        'explanation': 'La evidencia E002 confirma la cifra.'})
    result = SemanticVerifier(provider, model='fixture').verify_candidate(
        {'field': 'total_budget', 'status': 'extracted', 'evidence_ids': ['E001']}, bundle)
    assert result['verification']['verification_status'] == 'error'


def test_ambiguous_alternatives_are_verified_with_individual_citations(bundle):
    response = {'field': 'max_grant', 'verification_status': 'supported',
        'evidence_ids': ['E001'], 'checks': {'value': 'supported'}, 'issues': [],
        'explanation': 'La evidencia lo respalda.'}
    provider = SyntheticProvider(response)
    candidate = {'field': 'max_grant', 'status': 'ambiguous', 'evidence_ids': ['E001'],
        'alternatives': [
            {'value': [{'amount': '10', 'currency': 'EUR'}], 'evidence_ids': ['E001'], 'scope': 'project'},
            {'value': [{'amount': '20', 'currency': 'EUR'}], 'evidence_ids': ['E002'], 'scope': 'beneficiary'}]}
    result = SemanticVerifier(provider, model='fixture').verify_candidate(candidate, bundle)
    assert len(provider.requests) == 2
    assert [json.loads(request.messages[1]['content'])['candidate']['evidence_ids']
            for request in provider.requests] == [['E001'], ['E002']]
    assert result['verification']['verification_status'] == 'indeterminate'


def test_not_found_is_never_promoted_to_document_wide_absence(bundle):
    result = SemanticVerifier(SyntheticProvider({'field': 'project_duration',
        'verification_status': 'supported', 'evidence_ids': ['E001'], 'checks': {},
        'issues': [], 'explanation': 'No duration.'}), model='fixture').verify_candidate(
            {'field': 'project_duration', 'status': 'not_found', 'evidence_ids': ['E001']}, bundle)
    assert result['verification']['verification_status'] == 'indeterminate'
    assert any('no se confirma ausencia' in issue.lower() for issue in result['verification']['issues'])


@pytest.mark.parametrize('error,finish_reason', [({'type': 'timeout', 'message': 'timeout'}, None),
                                                  (None, 'length')])
def test_semantic_provider_errors_and_truncation_are_operational_not_contradictions(bundle,
                                                                                    error, finish_reason):
    class FailedProvider:
        def generate(self, request):
            return GenerationResult(response='{"partial":', provider='fixture',
                requested_model=request.model, finish_reason=finish_reason, error=error)
    result = SemanticVerifier(FailedProvider(), model='fixture').verify_candidate(
        {'field': 'total_budget', 'status': 'extracted', 'evidence_ids': ['E001']}, bundle)
    assert result['verification']['verification_status'] == 'error'
    assert result['issues']
    assert result['verification']['verification_status'] != 'contradicted'
    assert result['raw_response'] == '{"partial":'


def test_consolidation_resolves_only_supported_valid_candidates():
    extraction = {'run_id': 'r1', 'task': {'source': 'bdns', 'call_id': '945390'}, 'outputs': [
        {'bundle_fingerprint': 'fp', 'validation': {'valid': True, 'parsed': {'fields': [
            {'field': 'total_budget', 'status': 'extracted',
             'value': {'amount': '100', 'currency': 'EUR'}, 'scope': 'call',
             'evidence_ids': ['E001']} ]}}}]}
    supported = {'source_run_id': 'r1', 'results': [{'field': 'total_budget',
        'bundle_fingerprint': 'fp', 'verification': {'verification_status': 'supported'}}]}
    result = consolidate_call(source='bdns', call_id='945390', extractions=[extraction],
                              verifications=[supported], fields=['total_budget'])
    assert result['fields'][0]['consolidation_status'] == 'resolved'
    unverified = consolidate_call(source='bdns', call_id='945390', extractions=[extraction],
                                  fields=['total_budget'])
    assert unverified['fields'][0]['consolidation_status'] != 'resolved'
    mismatched_bundle = {'results': [{'source_run_id': 'r1', 'field': 'total_budget',
        'bundle_fingerprint': 'other-bundle', 'verification': {'verification_status': 'supported'}}]}
    mismatch = consolidate_call(source='bdns', call_id='945390', extractions=[extraction],
        verifications=[mismatched_bundle], fields=['total_budget'])
    assert mismatch['fields'][0]['consolidation_status'] != 'resolved'


def test_consolidation_requires_explicit_capture_membership():
    extraction = {'run_id': 'historical', 'task': {'source': 'bdns', 'call_id': '945390'}, 'outputs': []}
    with pytest.raises(ValueError, match='captura'):
        consolidate_call(source='bdns', call_id='945390', extractions=[extraction],
            capture_ids=['2026-current'], fields=['total_budget'])


def test_consolidation_preserves_supported_conflict_instead_of_majority():
    outputs = []
    for run_id, amount in [('a', '100'), ('b', '200'), ('c', '100')]:
        outputs.append({'run_id': run_id, 'task': {'source': 'bdns', 'call_id': '1'}, 'outputs': [
          {'bundle_fingerprint': f'fp-{run_id}', 'validation': {'valid': True, 'parsed': {'fields': [
            {'field': 'total_budget', 'status': 'extracted', 'value': {'amount': amount,
             'currency': 'EUR'}, 'scope': 'call', 'evidence_ids': ['E001']} ]}}}]})
    verification = {'results': [{'source_run_id': run['run_id'], 'field': 'total_budget',
        'bundle_fingerprint': run['outputs'][0]['bundle_fingerprint'],
        'verification': {'verification_status': 'supported'}} for run in outputs]}
    result = consolidate_call(source='bdns', call_id='1', extractions=outputs,
        verifications=[verification], fields=['total_budget'])
    assert result['fields'][0]['consolidation_status'] == 'conflicting'
    assert result['fields'][0]['selected_candidate'] is None


def test_deterministic_only_cli_persists_inspection_artifact(tmp_path):
    from public_grants.cli import main
    source = Path(__file__).parents[1] / 'reports/rag-006/runs/run-969e7e27b523440fb22fb53385ec6f80'
    assert main(['verify', 'run', '--input', str(source), '--deterministic-only',
                 '--output-directory', str(tmp_path)]) == 0
    run = tmp_path / 'deterministic-run-969e7e27b523440fb22fb53385ec6f80'
    manifest = json.loads((run / 'manifest.json').read_text())
    artifact = json.loads((run / 'deterministic.json').read_text())
    assert manifest['status'] == 'completed'
    assert artifact['fields'][0]['checks']['citations_resolvable']


def test_extraction_value_catalog_rejects_empty_money_wrong_duration_and_empty_lists(bundle):
    validator = ExtractionValidator()
    citation = bundle.data['evidence'][0]['evidence_id']
    for value in ({}, {'amount': 'NaN', 'currency': 'EUR'}):
        response = json.dumps({'fields': [{'field': 'total_budget', 'status': 'extracted',
            'value': value, 'original_value': 'amount', 'evidence_ids': [citation]}]})
        checked = validator.validate(response, ['total_budget'], bundle)
        assert not checked['valid']


def test_extraction_value_catalog_rejects_wrong_types_cardinality_and_empty_lists(bundle):
    validator = ExtractionValidator()
    citation = bundle.data['evidence'][0]['evidence_id']
    cases = [
        ('project_duration', '24 months'),
        ('expected_grants', {'value': 2.0}),
        ('eligible_countries', {'items': [], 'inclusion': 'include', 'exclusions': []}),
        ('max_grant', {'amount': '10', 'currency': 'EUR'}),
    ]
    for field, value in cases:
        response = json.dumps({'fields': [{'field': field, 'status': 'extracted', 'value': value,
            'original_value': 'literal', 'evidence_ids': [citation]}]})
        assert not validator.validate(response, [field], bundle)['valid']


def test_ambiguous_alternatives_require_distinct_typed_values_with_own_citations(bundle):
    citation = bundle.data['evidence'][0]['evidence_id']
    response = {'fields': [{'field': 'max_grant', 'status': 'ambiguous', 'evidence_ids': [citation],
        'alternatives': [
            {'value': [{'amount': '10', 'currency': 'EUR', 'scope': 'project'}],
             'evidence_ids': [citation], 'scope': 'project'},
            {'value': [{'amount': '10.0', 'currency': 'EUR', 'scope': 'project'}],
             'evidence_ids': [citation], 'scope': 'project'}]}]}
    result = ExtractionValidator().validate(json.dumps(response), ['max_grant'], bundle)
    assert any(item['code'] == 'duplicate_alternative' for item in result['errors'])
