import json
from pathlib import Path

import pytest

from public_grants.consolidation import consolidate_call
from public_grants.consolidation import compare_candidates
from public_grants.extraction import ExtractionValidator
from public_grants.extraction import ListValue
from public_grants.llm import GenerationResult, SyntheticProvider
from public_grants.rag.evidence import EvidenceBundle
from public_grants.rag.evidence import _canonical, _sha, _without_runtime_fields
from public_grants.verification import (DeterministicVerifier, SemanticVerifier,
                                        candidate_fingerprint, run_semantic_verification)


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
    result = SemanticVerifier(provider, model='fixture', context_window=8192).verify_candidate(candidate, bundle)
    assert result['verification']['verification_status'] == 'supported'
    assert 'justification' not in json.loads(provider.requests[0].messages[1]['content'])['candidate']
    assert provider.requests[0].json_schema['properties']['verification_status']['enum']


def test_call_scope_blocks_supported_when_all_citations_belong_to_another_topic(bundle):
    data=json.loads(json.dumps(bundle.to_dict()))
    data['query']['call_context']={'source':'sedia','identifier':'HORIZON-HLTH-2027-03-TOOL-08',
        'topic_id':'HORIZON-HLTH-2027-03-TOOL-08','parent_call_id':'HORIZON-HLTH-2027-03',
        'title':'Target topic','version':'call-context-v1'}
    item=data['evidence'][0]
    item['text']='Expected grants: 6 for HORIZON-HLTH-2026-01-ENVHLTH-04'
    item['context_text']='HORIZON-HLTH-2026-01-ENVHLTH-04 > Expected grants'
    stable={key:value for key,value in data.items() if key!='identity'}
    data['identity']['content_fingerprint']=_sha(_canonical(_without_runtime_fields(stable)))
    scoped=EvidenceBundle(data)
    provider=SyntheticProvider({'field':'expected_grants','verification_status':'supported',
        'evidence_ids':['E001'],'checks':{},'issues':[],'explanation':'Supported.'})
    result=SemanticVerifier(provider,model='fixture').verify_candidate({
        'field':'expected_grants','status':'extracted','value':6,'evidence_ids':['E001']},scoped)
    assert result['verification']['verification_status']=='unsupported'
    assert provider.requests==[]
    assert 'otro topic' in result['verification']['issues'][0]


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
    result = SemanticVerifier(provider, model='fixture', context_window=8192).verify_candidate(candidate, bundle)
    assert len(provider.requests) == 2
    assert [json.loads(request.messages[1]['content'])['candidate']['evidence_ids']
            for request in provider.requests] == [['E001'], ['E002']]
    assert result['verification']['verification_status'] == 'indeterminate'


def test_not_found_is_never_promoted_to_document_wide_absence(bundle):
    result = SemanticVerifier(SyntheticProvider({'field': 'project_duration',
        'verification_status': 'supported', 'evidence_ids': ['E001'], 'checks': {},
        'issues': [], 'explanation': 'No duration.'}), model='fixture', context_window=8192).verify_candidate(
            {'field': 'project_duration', 'status': 'not_found', 'evidence_ids': ['E001']}, bundle)
    assert result['verification']['verification_status'] == 'supported'
    assert result['verification_type'] == 'extraction_state'
    assert any('no confirma ausencia' in issue.lower() for issue in result['verification']['issues'])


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
    candidate = extraction['outputs'][0]['validation']['parsed']['fields'][0]
    fp = candidate_fingerprint(candidate, source_run_id='r1', output_index=1,
        bundle_fingerprint='fp', schema_version='historical')
    supported = {'source_run_id': 'r1', 'results': [{'field': 'total_budget',
        'candidate_fingerprint': fp, 'bundle_fingerprint': 'fp',
        'source_run_id': 'r1', 'source_output_index': 1, 'schema_version': 'historical',
        'candidate_snapshot': candidate,
        'verification': {'verification_status': 'supported'}}]}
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
    verification = {'results': []}
    for run in outputs:
        candidate = run['outputs'][0]['validation']['parsed']['fields'][0]
        verification['results'].append({'source_run_id': run['run_id'], 'field': 'total_budget',
            'candidate_fingerprint': candidate_fingerprint(candidate, source_run_id=run['run_id'],
                output_index=1, bundle_fingerprint=run['outputs'][0]['bundle_fingerprint'],
                schema_version='historical'),
            'source_output_index': 1, 'schema_version': 'historical',
            'candidate_snapshot': candidate,
            'bundle_fingerprint': run['outputs'][0]['bundle_fingerprint'],
            'verification': {'verification_status': 'supported'}})
    result = consolidate_call(source='bdns', call_id='1', extractions=outputs,
        verifications=[verification], fields=['total_budget'])
    assert result['fields'][0]['consolidation_status'] == 'conflicting'
    assert result['fields'][0]['selected_candidate'] is None


def test_deterministic_revalidation_preserves_truncation_and_blocks_semantic_use(bundle):
    citation = bundle.data['evidence'][0]['evidence_id']
    raw = json.dumps({'fields': [{'field': 'total_budget', 'status': 'extracted',
        'value': {'amount': '10', 'currency': 'EUR'}, 'original_value': '10 EUR',
        'evidence_ids': [citation], 'justification': 'importe', 'warnings': [],
        'alternatives': [], 'error': None}]})
    extraction = {'run_id': 'truncated', 'task': {'schema_version': 'grant-extraction-v2'},
        'outputs': [{'fields': ['total_budget'], 'bundle_fingerprint':
            bundle.data['identity']['content_fingerprint'], 'provider': {
                'response': raw, 'finish_reason': 'length'},
            'validation': {'valid': False, 'errors': [{'code': 'response_truncated'}],
                           'parsed': json.loads(raw)}}]}
    checked = DeterministicVerifier().verify(extraction, bundle)
    assert checked['fields'][0]['historical_validation']['errors'][0]['code'] == 'response_truncated'
    assert checked['fields'][0]['current_revalidation']['valid']
    assert checked['fields'][0]['candidate_eligibility'] == 'not_evaluable'
    assert not checked['fields'][0]['semantic_eligible']
    assert checked['fields'][0]['candidate_fingerprint']


def test_candidate_is_immutable_and_preflight_failure_does_not_call_provider(bundle):
    candidate = {'field': 'project_duration', 'status': 'extracted', 'value': {'value': '12',
        'unit': 'months'}, 'evidence_ids': ['E001'], 'justification': 'keep me'}
    before = json.loads(json.dumps(candidate))
    provider = SyntheticProvider({'field': 'project_duration', 'verification_status': 'supported',
        'evidence_ids': ['E001'], 'checks': {}, 'issues': [], 'explanation': 'supported'})
    verifier = SemanticVerifier(provider, model='fixture', context_window=256, max_tokens=128)
    result = verifier.verify_candidate(candidate, bundle)
    assert candidate == before
    assert result['verification']['verification_status'] == 'error'
    assert not provider.requests
    assert result['issues'][0]['code'] == 'context_insufficient'


def test_historical_verification_without_candidate_fingerprint_is_not_linked():
    candidate = {'field': 'total_budget', 'status': 'extracted',
        'value': {'amount': '100', 'currency': 'EUR'}, 'evidence_ids': ['E001']}
    extraction = {'run_id': 'historical', 'task': {'source': 'bdns', 'call_id': '945390'},
        'outputs': [{'bundle_fingerprint': 'fp', 'validation': {'valid': True,
            'parsed': {'fields': [candidate]}}}]}
    old_verification = {'source_run_id': 'historical', 'results': [{'field': 'total_budget',
        'bundle_fingerprint': 'fp', 'verification': {'verification_status': 'supported'}}]}
    result = consolidate_call(source='bdns', call_id='945390', extractions=[extraction],
        verifications=[old_verification], fields=['total_budget'])
    assert result['fields'][0]['consolidation_status'] != 'resolved'
    assert result['fields'][0]['candidates'][0]['verification_status'] == 'not_evaluated'


def test_pending_discrepant_candidate_blocks_promotion():
    extractions = []
    for run_id, amount in [('supported', '100'), ('pending', '200')]:
        candidate = {'field': 'total_budget', 'status': 'extracted',
            'value': {'amount': amount, 'currency': 'EUR'}, 'evidence_ids': ['E001']}
        extractions.append({'run_id': run_id, 'task': {'source': 'bdns', 'call_id': '1',
            'schema_version': 'v1'}, 'outputs': [{'bundle_fingerprint': 'fp-' + run_id,
            'validation': {'valid': True, 'parsed': {'fields': [candidate]}}}]})
    first = extractions[0]['outputs'][0]['validation']['parsed']['fields'][0]
    fp = candidate_fingerprint(first, source_run_id='supported', output_index=1,
        bundle_fingerprint='fp-supported', schema_version='v1')
    verification = {'results': [{'candidate_fingerprint': fp,
        'source_run_id': 'supported', 'source_output_index': 1, 'schema_version': 'v1',
        'candidate_snapshot': first,
        'bundle_fingerprint': 'fp-supported',
        'verification': {'verification_status': 'supported'}}]}
    result = consolidate_call(source='bdns', call_id='1', extractions=extractions,
        verifications=[verification], fields=['total_budget'])
    assert result['fields'][0]['consolidation_status'] != 'resolved'


def test_candidate_fingerprint_changes_with_value_scope_evidence_and_alternative():
    base = {'field': 'max_grant', 'status': 'extracted',
        'value': {'amount': '10', 'currency': 'EUR', 'scope': 'project'},
        'evidence_ids': ['E001'], 'alternatives': []}
    args = {'source_run_id': 'r1', 'output_index': 1, 'bundle_fingerprint': 'fp'}
    original = candidate_fingerprint(base, **args)
    for key, changed in [('value', {'amount': '11', 'currency': 'EUR', 'scope': 'project'}),
                         ('evidence_ids', ['E002']), ('status', 'ambiguous'),
                         ('alternatives', [{'value': 'other'}]), ('scope', 'beneficiary'),
                         ('conditions', ['condition'])]:
        candidate = {**base, key: changed}
        assert candidate_fingerprint(candidate, **args) != original
    assert candidate_fingerprint(base, **{**args, 'output_index': 2}) != original
    assert candidate_fingerprint(base, **{**args, 'bundle_fingerprint': 'other'}) != original


@pytest.mark.parametrize(('field', 'left', 'right', 'expected'), [
    ('total_budget', {'amount': '100.0', 'currency': 'EUR', 'operator': 'eq', 'scope': 'call'},
     {'amount': '100.00', 'currency': 'EUR', 'operator': 'eq', 'scope': 'call'}, 'equivalent'),
    ('total_budget', {'amount': '100', 'currency': 'EUR', 'operator': 'eq', 'scope': 'call'},
     {'amount': '100', 'currency': 'USD', 'operator': 'eq', 'scope': 'call'}, 'indeterminate'),
    ('eligible_countries', [{'original': 'ES'}, {'original': 'FR'}],
     [{'original': 'FR'}, {'original': 'ES'}], 'equivalent'),
    ('max_grant', {'amount': '10', 'currency': 'EUR', 'scope': 'project'},
     {'amount': '10', 'currency': 'EUR', 'scope': 'beneficiary'}, 'different_scope'),
    ('max_grant', {'amount': '10', 'currency': 'EUR', 'operator': 'lte', 'scope': 'project'},
     {'amount': '10', 'currency': 'EUR', 'operator': 'eq', 'scope': 'project'}, 'incompatible'),
    ('project_duration', {'minimum': '12', 'unit': 'months'},
     {'maximum': '36', 'unit': 'months'}, 'compatible'),
])
def test_semantic_candidate_comparison(field, left, right, expected):
    assert compare_candidates(field, {'value': left}, {'value': right}) == expected


def test_alternative_verification_persists_every_provider_call(tmp_path, bundle):
    class TwoOutcomes:
        def __init__(self): self.calls = 0
        def generate(self, request):
            self.calls += 1
            if self.calls == 2:
                return GenerationResult(response='partial', provider='fixture',
                    requested_model=request.model, error={'type': 'timeout', 'message': 'timeout'})
            return GenerationResult(response=json.dumps({'field': 'max_grant',
                'verification_status': 'supported', 'evidence_ids': ['E001'],
                'checks': {}, 'issues': [], 'explanation': 'Evidencia citada.'}),
                provider='fixture', requested_model=request.model, finish_reason='stop')
    provider = TwoOutcomes()
    candidate = {'field': 'max_grant', 'status': 'ambiguous', 'evidence_ids': ['E001'],
        'alternatives': [{'value': [{'amount': '10', 'currency': 'EUR'}], 'evidence_ids': ['E001']},
            {'value': [{'amount': '20', 'currency': 'EUR'}], 'evidence_ids': ['E002']} ]}
    fp = candidate_fingerprint(candidate, source_run_id='r-alt', output_index=1,
        bundle_fingerprint=bundle.data['identity']['content_fingerprint'])
    result = run_semantic_verification([{'candidate': candidate, 'candidate_fingerprint': fp,
        'bundle_fingerprint': bundle.data['identity']['content_fingerprint'], 'source_run_id': 'r-alt',
        'source_output_index': 1}], bundle,
        SemanticVerifier(provider, model='fixture', context_window=8192), output_directory=tmp_path,
        source_run_id='r-alt')
    run = tmp_path / result['manifest']['run_id']
    assert result['manifest']['metrics']['provider_calls'] == provider.calls == 2
    assert (run / 'call-001-01.json').exists() and (run / 'call-001-02.json').exists()
    assert sum(1 for path in run.glob('call-001-*.json')) == 2
    assert (run / 'manifest.json').exists()


def test_interrupted_alternative_run_keeps_completed_subcall(tmp_path, bundle):
    class InterruptedSecondCall:
        def __init__(self): self.calls = 0
        def generate(self, request):
            self.calls += 1
            if self.calls == 2:
                raise KeyboardInterrupt()
            return GenerationResult(response=json.dumps({'field': 'max_grant',
                'verification_status': 'supported', 'evidence_ids': ['E001'],
                'checks': {}, 'issues': [], 'explanation': 'Evidencia citada.'}),
                provider='fixture', requested_model=request.model, finish_reason='stop')
    candidate = {'field': 'max_grant', 'status': 'ambiguous', 'evidence_ids': ['E001'],
        'alternatives': [{'value': [{'amount': '10', 'currency': 'EUR'}], 'evidence_ids': ['E001']},
            {'value': [{'amount': '20', 'currency': 'EUR'}], 'evidence_ids': ['E002']}]}
    fp = candidate_fingerprint(candidate, source_run_id='r-int', output_index=1,
        bundle_fingerprint=bundle.data['identity']['content_fingerprint'])
    with pytest.raises(KeyboardInterrupt):
        run_semantic_verification([{'candidate': candidate, 'candidate_fingerprint': fp,
            'bundle_fingerprint': bundle.data['identity']['content_fingerprint'], 'source_run_id': 'r-int',
            'source_output_index': 1}], bundle,
            SemanticVerifier(InterruptedSecondCall(), model='fixture', context_window=8192),
            output_directory=tmp_path, source_run_id='r-int')
    run = next(tmp_path.iterdir())
    manifest = json.loads((run / 'manifest.json').read_text())
    assert manifest['status'] == 'interrupted'
    assert len(manifest['calls']) == 1
    artifact = json.loads((run / 'call-001-01.json').read_text())
    assert artifact['candidate_fingerprint'] == manifest['calls'][0]['candidate_fingerprint']


@pytest.mark.parametrize('status', ['unsupported', 'contradicted', 'indeterminate', 'error', 'not_evaluated'])
def test_not_applicable_requires_positive_semantic_state_verification(status):
    candidate = {'field': 'project_duration', 'status': 'not_applicable',
        'value': None, 'evidence_ids': ['E001']}
    extraction = {'run_id': 'state-run', 'task': {'source': 'bdns', 'call_id': '1',
        'schema_version': 'v1'}, 'outputs': [{'bundle_fingerprint': 'bundle-state',
        'validation': {'valid': True, 'parsed': {'fields': [candidate]}, 'checks': [
            {'field': 'project_duration', 'field_valid': True}]}}]}
    fp = candidate_fingerprint(candidate, source_run_id='state-run', output_index=1,
        bundle_fingerprint='bundle-state', schema_version='v1')
    verification = {'results': [{'candidate_fingerprint': fp,
        'candidate_snapshot': candidate, 'source_run_id': 'state-run', 'source_output_index': 1,
        'schema_version': 'v1', 'bundle_fingerprint': 'bundle-state',
        'verification_type': 'extraction_state',
        'verification': {'verification_status': status}}]}
    result = consolidate_call(source='bdns', call_id='1', extractions=[extraction],
        verifications=[verification], fields=['project_duration'])
    assert result['fields'][0]['candidates'][0]['verification_status'] == status
    assert result['fields'][0]['consolidation_status'] != 'not_applicable'


def test_not_applicable_requires_validity_and_no_operational_blockers():
    candidate = {'field': 'project_duration', 'status': 'not_applicable', 'value': None,
        'evidence_ids': ['E001']}
    def run(*, valid=True, operational_issues=None):
        extraction = {'run_id': 'state-run', 'task': {'source': 'bdns', 'call_id': '1',
            'schema_version': 'v1'}, 'outputs': [{'bundle_fingerprint': 'bundle-state',
            'operational_issues': operational_issues or [], 'validation': {'valid': valid,
            'parsed': {'fields': [candidate]}, 'checks': [{'field': 'project_duration',
            'field_valid': valid}]}}]}
        fp = candidate_fingerprint(candidate, source_run_id='state-run', output_index=1,
            bundle_fingerprint='bundle-state', schema_version='v1')
        verification = {'results': [{'candidate_fingerprint': fp, 'candidate_snapshot': candidate,
            'source_run_id': 'state-run', 'source_output_index': 1, 'schema_version': 'v1',
            'bundle_fingerprint': 'bundle-state', 'verification_type': 'extraction_state',
            'verification': {'verification_status': 'supported'}}]}
        return consolidate_call(source='bdns', call_id='1', extractions=[extraction],
            verifications=[verification], fields=['project_duration'])
    assert run()['fields'][0]['consolidation_status'] == 'not_applicable'
    assert run(valid=False)['fields'][0]['consolidation_status'] != 'not_applicable'
    assert run(operational_issues=[{'code': 'provider_error'}])['fields'][0][
        'consolidation_status'] != 'not_applicable'


def test_listvalue_comparison_preserves_inclusion_exclusion_conditions_and_scope():
    def candidate(value, *, conditions=None, scope=None):
        return {'value': ListValue.model_validate(value).model_dump(mode='json'),
            'conditions': conditions or [], 'scope': scope}
    es, fr = {'original': 'ES'}, {'original': 'FR'}
    assert compare_candidates('eligible_countries', candidate({'items': [es, fr], 'inclusion': 'include'}),
        candidate({'items': [fr, es], 'inclusion': 'include'})) == 'equivalent'
    assert compare_candidates('eligible_countries', candidate({'items': [es], 'exclusions': [fr]}),
        candidate({'items': [es], 'exclusions': []})) == 'indeterminate'
    assert compare_candidates('eligible_countries', candidate({'items': [es]}, conditions=['if SME']),
        candidate({'items': [es]}, conditions=['if research body'])) == 'indeterminate'
    assert compare_candidates('eligible_countries', candidate({'items': [es]}, scope='call'),
        candidate({'items': [es]}, scope='topic')) == 'indeterminate'
    assert compare_candidates('eligible_countries', {'value': [es]}, {'value': [es]}) == 'equivalent'
    assert compare_candidates('eligible_countries', {'value': {'items': 'ES'}},
        {'value': {'items': 'ES'}}) == 'indeterminate'


@pytest.mark.parametrize(('left', 'right', 'expected'), [
    ({'minimum': '9', 'unit': 'months'}, {'maximum': '36', 'unit': 'months'}, 'compatible'),
    ({'minimum': '12', 'unit': 'months'}, {'maximum': '9', 'unit': 'months'}, 'incompatible'),
    ({'value': '12', 'unit': 'months'}, {'value': '12.00', 'unit': 'months'}, 'equivalent'),
    ({'minimum': '1', 'maximum': '4', 'unit': 'months'},
     {'minimum': '5', 'maximum': '9', 'unit': 'months'}, 'incompatible'),
    ({'value': '12', 'unit': 'months'}, {'value': '12', 'unit': 'years'}, 'indeterminate'),
])
def test_duration_comparison_uses_serialized_decimal_bounds(left, right, expected):
    from public_grants.extraction import DurationValue
    left_json = DurationValue.model_validate(left).model_dump(mode='json')
    right_json = DurationValue.model_validate(right).model_dump(mode='json')
    assert compare_candidates('project_duration', {'value': left_json},
        {'value': right_json}) == expected


@pytest.mark.parametrize('bad_value', ['NaN', 'Infinity', 'not-a-number'])
def test_duration_comparison_rejects_non_numeric_serialized_values(bad_value):
    assert compare_candidates('project_duration', {'value': {'value': bad_value, 'unit': 'months'}},
        {'value': {'value': '12', 'unit': 'months'}}) == 'indeterminate'


def test_alternative_identity_is_canonical_across_result_and_persisted_artifacts(tmp_path, bundle):
    candidate = {'field': 'max_grant', 'status': 'ambiguous', 'evidence_ids': ['E001'],
        'alternatives': [{'value': [{'amount': '10', 'currency': 'EUR'}], 'scope': 'project',
            'conditions': ['for action A'], 'evidence_ids': ['E001']},
            {'value': [{'amount': '20', 'currency': 'EUR'}], 'scope': 'beneficiary',
            'conditions': ['for action B'], 'evidence_ids': ['E002']}]}
    class Good:
        def generate(self, request):
            return GenerationResult(response=json.dumps({'field': 'max_grant',
                'verification_status': 'supported', 'evidence_ids': ['E001'], 'checks': {},
                'issues': [], 'explanation': 'Cita.'}), provider='fixture', requested_model=request.model)
    fp_bundle = bundle.data['identity']['content_fingerprint']
    result = run_semantic_verification([{'candidate': candidate, 'bundle_fingerprint': fp_bundle,
        'source_run_id': 'canonical-run', 'source_output_index': 4, 'schema_version': 'v1'}],
        bundle, SemanticVerifier(Good(), model='fixture', context_window=8192), output_directory=tmp_path,
        source_run_id='different-run')
    run = tmp_path / result['manifest']['run_id']
    grouped = result['results'][0]['verification']['alternatives']
    fingerprints = []
    for subcall in grouped:
        fp = subcall['candidate_fingerprint']
        fingerprints.append(fp)
        assert subcall['candidate']['candidate_fingerprint'] == fp
        assert subcall['candidate']['scope'] == subcall['scope']
        assert subcall['candidate']['conditions'] == subcall['conditions']
        assert subcall['verification_run']['candidate_fingerprint'] == fp
        call_artifact = json.loads((run / f"call-001-{subcall['alternative_index']:02}.json").read_text())
        assert call_artifact['candidate_fingerprint'] == fp
        assert result['manifest']['calls'][subcall['alternative_index'] - 1]['candidate_fingerprint'] == fp
    assert fingerprints[0] != fingerprints[1]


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
