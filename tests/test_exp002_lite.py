import json
from pathlib import Path
import sys
from types import SimpleNamespace

from public_grants.extraction import ExtractionTask, ExtractionValidator, load_field_catalog
from public_grants.experimental_extraction import (ADAPTER_VERSION, CONTRACT_VERSION,
    adapt_compact, build_compact_prompt, build_compact_schema, validate_compact)
from public_grants.llm import (CodexCLIProvider, GenerationRequest, GenerationResult,
    OllamaProvider, SchemaRestorationError)
from public_grants.rag.evidence import EvidenceBundle
from public_grants.verification import SemanticVerifier
import scripts.exp_002_lite as runner


ROOT = Path(__file__).parents[1]
BUNDLE_PATH = ROOT / 'reports/rag-005-close/examples/sedia-exceptions.json'


def _task(bundle, field):
    scope = bundle.data['query']['scope']
    source, call_id = scope['calls'][0]
    return ExtractionTask(source=source, call_id=call_id, fields=[field], model='qwen3.5:9b',
        strategy='fieldwise', bundle_fingerprints=[bundle.data['identity']['content_fingerprint']],
        shared_bundle_fingerprint=bundle.data['identity']['content_fingerprint'])


def test_ollama_sends_requested_field_schema_and_persists_effective_schema(monkeypatch):
    schema = {'type': 'object', 'properties': {'target_budget': {'type': 'string'}},
        'required': ['target_budget'], 'additionalProperties': False}
    sent = {}
    monkeypatch.setattr(OllamaProvider, '_loaded_model_status', lambda self, name: {
        'processor': '100% GPU', 'context_length': 8192, 'size': 100, 'size_vram': 100,
        'name': name})
    monkeypatch.setattr(OllamaProvider, '_model_identity', lambda self, name: {})
    def fake_post(url, *, json, timeout):
        sent.update(url=url, body=json)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            'model': 'qwen3.5:9b', 'message': {'content': '{"target_budget":"20"}'},
            'done': True, 'done_reason': 'stop', 'prompt_eval_count': 10, 'eval_count': 3})
    monkeypatch.setattr('public_grants.llm.httpx.post', fake_post)
    request = GenerationRequest(model='qwen3.5:9b', messages=[{'role': 'user', 'content': 'fixture'}],
        json_schema=schema, context_window=8192, max_tokens=2048)
    result = OllamaProvider().generate(request)
    assert sent['body']['format'] == schema
    assert sent['body']['model'] == request.model
    assert result.effective_schema == schema
    assert result.effective_parameters['format'] == 'json_schema'
    assert result.effective_parameters['schema_sha256']


def test_compact_schema_covers_catalog_types_without_domain_metadata():
    catalog = load_field_catalog()
    assert len(catalog) == 10
    for field_id in catalog:
        schema = build_compact_schema(field_id)
        assert schema['type'] == 'object'
        assert set(schema['properties']) == {'status', 'value', 'evidence_ids', 'quote', 'alternatives'}
        assert schema['properties']['alternatives']['maxItems'] == 2
    assert CONTRACT_VERSION == 'grant-field-extraction-compact-v1'
    assert ADAPTER_VERSION == 'compact-to-domain-v1'


def test_compact_prompt_names_target_and_applicability_rules_and_keeps_injection_boundary():
    bundle = EvidenceBundle.load(BUNDLE_PATH)
    prompt = build_compact_prompt('eligible_entity_types', bundle,
        call_id=bundle.data['query']['scope']['calls'][0][1], call_title='Target topic')
    combined = '\n'.join(message['content'] for message in prompt['messages'])
    assert 'Target topic' in combined
    assert 'otros topics' in combined
    assert 'dato no confiable' in combined
    assert 'justificación narrativa' in combined


def test_compact_positive_requires_bundle_citation_literal_quote_and_adapts_domain():
    bundle = EvidenceBundle.load(BUNDLE_PATH)
    evidence = bundle.data['evidence'][0]
    field = 'eligible_entity_types'
    item = {'status': 'extracted', 'value': {'items': [{'original': 'University'}],
        'inclusion': 'include', 'exclusions': []}, 'evidence_ids': [evidence['evidence_id']],
        'quote': evidence['text'], 'alternatives': []}
    valid = validate_compact(json.dumps(item), field, bundle)
    assert valid['valid'], valid['errors']
    task = _task(bundle, field)
    domain, adapted = adapt_compact(valid['parsed'], field_id=field, call_id=task.call_id,
        bundle=bundle, task=task, execution_metadata={'sample_id': 'synthetic', 'model': task.model})
    assert adapted['valid']
    assert domain['fields'][0]['field'] == field
    assert domain['fields'][0]['original_value'] == item['quote']
    assert domain['fields'][0]['justification'] == ''
    assert adapted['execution_metadata']['sample_id'] == 'synthetic'
    invalid = dict(item, evidence_ids=['E999'])
    assert not validate_compact(json.dumps(invalid), field, bundle)['valid']


def test_uncited_insufficient_evidence_is_preserved_as_uncertainty_not_absence():
    bundle = EvidenceBundle.load(BUNDLE_PATH)
    field = 'eligible_entity_types'
    task = _task(bundle, field)
    item = {'status': 'insufficient_evidence', 'value': None, 'evidence_ids': [],
        'quote': '', 'alternatives': []}
    compact = validate_compact(json.dumps(item), field, bundle)
    assert compact['valid']
    domain, adaptation = adapt_compact(compact['parsed'], field_id=field, call_id=task.call_id,
        bundle=bundle, task=task)
    assert adaptation['valid']
    assert domain['fields'][0]['status'] == 'insufficient_evidence'
    original = ExtractionValidator().validate(json.dumps(domain), [field], bundle, task=task)
    assert not original['valid']
    assert any(error['code'] == 'insufficient_evidence_requires_citations' for error in original['errors'])


def test_supported_alternatives_preserve_separate_scope_and_conditions():
    bundle = EvidenceBundle.load(BUNDLE_PATH)
    field = 'eligible_entity_types'
    evidence_id = bundle.data['evidence'][0]['evidence_id']
    quote = bundle.data['evidence'][0]['text']
    value = {'items': [{'original': 'University'}], 'inclusion': 'include', 'exclusions': []}
    item = {'status': 'ambiguous', 'value': None, 'evidence_ids': [], 'quote': '',
        'alternatives': [{'value': value, 'evidence_ids': [evidence_id], 'quote': quote,
            'scope': 'coordinator', 'conditions': ['established in the EU']},
            {'value': value, 'evidence_ids': [evidence_id], 'quote': quote,
             'scope': 'participant', 'conditions': ['established in an associated country']}]}
    validated = validate_compact(json.dumps(item), field, bundle)
    assert validated['valid'], validated['errors']
    task = _task(bundle, field)
    domain, adapted = adapt_compact(validated['parsed'], field_id=field, call_id=task.call_id,
        bundle=bundle, task=task)
    assert adapted['valid']
    alternatives = domain['fields'][0]['alternatives']
    assert [item['scope'] for item in alternatives] == ['coordinator', 'participant']
    assert [item['conditions'] for item in alternatives] == [
        ['established in the EU'], ['established in an associated country']]


def test_diagnostic_verifier_accepts_adapted_candidate_and_names_target():
    bundle = EvidenceBundle.load(BUNDLE_PATH)
    evidence_id = bundle.data['evidence'][0]['evidence_id']
    candidate = {'field': 'eligible_entity_types', 'status': 'extracted',
        'value': {'items': [{'original': 'University'}], 'inclusion': 'include', 'exclusions': []},
        'original_value': bundle.data['evidence'][0]['text'], 'evidence_ids': [evidence_id],
        'justification': '', 'warnings': [], 'alternatives': [], 'error': None}
    class FixtureProvider:
        def generate(self, request):
            assert request.json_schema
            assert 'Target topic' in request.messages[1]['content']
            return GenerationResult(response=json.dumps({'field': candidate['field'],
                'verification_status': 'supported', 'evidence_ids': [evidence_id], 'checks': {},
                'issues': [], 'explanation': 'La evidencia respalda la afirmación.'}),
                provider='fixture', requested_model=request.model, finish_reason='stop')
    verifier = SemanticVerifier(FixtureProvider(), context_window=8192, max_tokens=384,
        applicability_profile='applicability-diagnostic-v1',
        target_call={'call_id': bundle.data['query']['scope']['calls'][0][1], 'title': 'Target topic'})
    result = verifier.verify_candidate(candidate, bundle)
    assert result['verification']['verification_status'] == 'supported'
    assert result['schema_version'] == 'semantic-verification-applicability-v1'


def test_v2_run_persists_raw_response_schemas_and_resumes_without_reinfer(monkeypatch, tmp_path):
    bundle = EvidenceBundle.load(BUNDLE_PATH)
    scope = bundle.data['query']['scope']
    source, call_id = scope['calls'][0]
    row = {'sample_id': 'synthetic-sample', 'call_id': call_id, 'call_title': 'Synthetic target',
        'field_id': 'eligible_entity_types', 'bundle_path': str(BUNDLE_PATH.relative_to(ROOT)),
        'bundle_fingerprint': bundle.data['identity']['content_fingerprint']}
    monkeypatch.setattr(runner, 'OUT', tmp_path)
    calls = []
    class FixtureProvider:
        def __init__(self): pass
        def generate(self, request):
            calls.append(request)
            return GenerationResult(response=json.dumps({'status': 'insufficient_evidence',
                'value': None, 'evidence_ids': [], 'quote': '', 'alternatives': []}),
                provider='fixture', requested_model=request.model, effective_schema=request.json_schema,
                finish_reason='stop', input_tokens=20, output_tokens=10, total_ms=5)
    monkeypatch.setattr(runner, 'OllamaProvider', FixtureProvider)
    monkeypatch.setattr(runner, '_ensure_local_model_loaded', lambda *_:{'provider':'ollama',
        'model':'qwen3.5:9b','digest':'fixture','processor':'100% GPU','context_length':8192})
    assert runner.run_case(row, 'qwen', 'V2') == 'completed'
    artifacts = list(tmp_path.glob('runs/v2/qwen/synthetic-sample/attempt-*.json'))
    saved = json.loads(artifacts[0].read_text())
    assert saved['raw_response']
    assert saved['schema'] == saved['provider_result']['effective_schema']
    assert saved['effective_schema_matches_requested'] is True
    assert saved['compact_schema_validation']['valid']
    assert saved['domain_validation']['valid']
    assert saved['adaptation']['version'] == ADAPTER_VERSION
    assert runner.run_case(row, 'qwen', 'V2') == 'skipped'
    assert len(calls) == 1


def test_prepare_selects_two_per_field_and_preserves_baseline_artifacts(monkeypatch, tmp_path, capsys):
    root = tmp_path
    source = root / 'reports/exp-001-lite'
    bundle_source = root / 'reports/rag-005-close/examples/sedia-exceptions.json'
    bundle_source.parent.mkdir(parents=True)
    bundle_data = json.loads(BUNDLE_PATH.read_text())
    bundle_source.write_text(json.dumps(bundle_data))
    bundle = EvidenceBundle(bundle_data)
    (source / 'bundles').mkdir(parents=True)
    (source / 'runs/extract').mkdir(parents=True)
    rows = []
    baseline_paths = []
    call_id = bundle.data['query']['scope']['calls'][0][1]
    for field in load_field_catalog():
        for ix in range(2):
            sample_id = f'{field}-{ix}'
            annotation_id = f'ann-{field}-{ix}'
            rows.append({'sample_role': 'primary', 'sample_id': sample_id,
                'annotation_id': annotation_id, 'call_id': call_id, 'title': 'Fixture topic',
                'field_id': field, 'family': 'fixture', 'original_status': 'document_explicit',
                'original_value': 'fixture value', 'evidence_ids': []})
            bundle.save(source / 'bundles' / f'{sample_id}.json')
            for model in runner.MODELS:
                result_path = source / 'runs/extract' / sample_id / f'rag-{model}-fixture.json'
                result_path.parent.mkdir(parents=True, exist_ok=True)
                result_path.write_text(json.dumps({'status': 'completed_with_issues',
                    'sample_id':sample_id,'field_id':field,
                    'outputs': [{'fields': [field], 'validation': {'valid': False},
                                 'provider': {'response': 'fixture', 'output_tokens': 1024,
                                              'finish_reason': 'length'}}]}))
                baseline_paths.append((result_path, result_path.read_bytes()))
    (source / 'sample.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
    with (source / 'reference_comparability.csv').open('w') as stream:
        stream.write('annotation_id,comparability,fit_for_comparison\n')
        for row in rows: stream.write(f"{row['annotation_id']},partially_comparable,True\n")
    (source / 'normalized_reference.jsonl').write_text(''.join(json.dumps({
        'annotation_id': row['annotation_id'], 'candidate_state': 'not_evaluated'}) + '\n' for row in rows))
    monkeypatch.setattr(runner, 'ROOT', root)
    monkeypatch.setattr(runner, 'SOURCE', source)
    monkeypatch.setattr(runner, 'SAMPLE', source / 'sample.jsonl')
    monkeypatch.setattr(runner, 'OUT', root / 'reports/exp-002-lite')
    runner.prepare()
    manifest = json.loads((runner.OUT / 'manifest.json').read_text())
    counts = {field: sum(row['field_id'] == field for row in manifest['rows']) for field in runner.FIELDS}
    assert len(manifest['rows']) == 20
    assert set(counts.values()) == {2}
    assert all(len(row['baseline']) == 2 for row in manifest['rows'])
    assert all(path.read_bytes() == before for path, before in baseline_paths)
    manifest_hash=__import__('hashlib').sha256((runner.OUT/'manifest.json').read_bytes()).hexdigest()
    runner.prepare()
    assert __import__('hashlib').sha256((runner.OUT/'manifest.json').read_bytes()).hexdigest()==manifest_hash
    runner.main(['status'])
    assert 'baseline_reused' in capsys.readouterr().out
    runner.main(['report'])
    assert (runner.OUT / 'paired_comparison.csv').exists()
    assert (runner.OUT / 'adjudication_queue.jsonl').exists()


def test_luna_v2_uses_codex_without_ollama_generation_limits_and_keeps_transport(monkeypatch,tmp_path):
    bundle=EvidenceBundle.load(BUNDLE_PATH);scope=bundle.data['query']['scope']
    row={'sample_id':'luna-fixture','call_id':scope['calls'][0][1],'call_title':'Synthetic topic',
        'field_id':'eligible_entity_types','bundle_path':str(BUNDLE_PATH.relative_to(ROOT)),
        'bundle_fingerprint':bundle.data['identity']['content_fingerprint']}
    monkeypatch.setattr(runner,'OUT',tmp_path)
    requests=[]
    class FixtureCodex:
        ADAPTER_VERSION='fixture-codex-adapter'
        def __init__(self,model,reasoning_effort):
            assert model=='gpt-6-luna' and reasoning_effort=='medium'
        def _cli_version(self):return 'codex-cli 0.174.0'
        def generate(self,request):
            requests.append(request)
            raw=json.dumps({'status':'insufficient_evidence','value':None,'evidence_ids':[],
                'quote':'','alternatives':[]})
            return GenerationResult(response=raw,transport_response=raw,provider='codex-cli',
                requested_model=request.model,effective_schema=request.json_schema,finish_reason='completed',
                input_tokens=100,output_tokens=20,total_ms=12)
    monkeypatch.setattr(runner,'CodexCLIProvider',FixtureCodex)
    assert runner.run_case(row,'luna','V2')=='completed'
    assert len(requests)==1
    request=requests[0]
    assert request.model=='gpt-6-luna' and request.parameters=={'reasoning_effort':'medium'}
    assert request.context_window is None and request.max_tokens is None and request.seed is None
    saved=json.loads(next((tmp_path/'runs/v2/luna/luna-fixture').glob('attempt-*.json')).read_text())
    assert saved['provider']=='codex-cli' and saved['provider_identity']['reasoning_effort']=='medium'
    assert saved['raw_response']==saved['transport_response']
    assert saved['original_schema']==saved['schema']


def test_luna_v1_is_rejected_and_v0_pending_is_explicit(monkeypatch,tmp_path,capsys):
    monkeypatch.setattr(runner,'OUT',tmp_path)
    with __import__('pytest').raises(SystemExit):
        runner.main(['run','--variant','v1','--model','luna'])
    left={'execution_status':'baseline_pending','response_generated':False}
    right={'execution_status':'completed_with_issues','response_generated':True,
        'truncated':False,'parse_status':'valid','schema_conformance_status':'valid',
        'domain_validity_status':'valid','state':'extracted','abstention':False,
        'positive_coverage':True}
    paired=runner._pair_record('s1','luna','topic_budget','V0','V2',left,right)
    assert paired['comparison_status']=='baseline_pending'


def test_compact_validation_returns_structured_failures_for_malformed_values():
    bundle=EvidenceBundle.load(BUNDLE_PATH)
    malformed=[None,'not json','[]',json.dumps({'status':[],'value':[],'evidence_ids':[{}],
        'quote':{},'alternatives':[{'value':[],'evidence_ids':{},'quote':3,'scope':[], 'conditions':{}}]})]
    for raw in malformed:
        result=validate_compact(raw,'eligible_entity_types',bundle)
        assert isinstance(result,dict) and result.get('valid') is False
        assert isinstance(result.get('errors'),list)


def test_flexible_transport_restoration_rejects_malformed_json_with_node():
    adaptation=[{'path':'$.payload','change':'flexible_json_to_text'}]
    try:
        CodexCLIProvider._restore_transport_response('{"payload":{"$json":"{broken"}}',adaptation)
    except SchemaRestorationError as exc:
        assert exc.path=='$.payload'
    else:raise AssertionError('La restauración inválida no debe degradarse silenciosamente a texto.')


def test_abstention_contract_is_shared_and_parse_errors_are_not_abstentions():
    field={'status':'not_found','value':None,'evidence_ids':[],'quote':'','alternatives':[]}
    v0=runner._output_metrics({'variant':'V0','field_id':'topic_budget','raw_response':'{}',
        'provider_result':{'response':'{}'},'validation':{'valid':True,'parsed':{'fields':[field]},'errors':[]}})
    v1=runner._output_metrics({'variant':'V1','field_id':'topic_budget','raw_response':'{}',
        'provider_result':{'response':'{}'},'domain_validation':{'valid':True,'parsed':{'fields':[field]},'errors':[]}})
    v2=runner._output_metrics({'variant':'V2','field_id':'topic_budget','raw_response':'{}',
        'provider_result':{'response':'{}'},'compact_schema_validation':{'valid':True,
            'parsed':field,'errors':[],'layers':{'schema':'valid'}}})
    assert v0['abstention'] is v1['abstention'] is v2['abstention'] is True
    invalid=runner._output_metrics({'variant':'V2','field_id':'topic_budget','raw_response':'{broken',
        'provider_result':{'response':'{broken'},'compact_schema_validation':{'valid':False,
            'parsed':None,'errors':[{'code':'invalid_json'}]}})
    assert invalid['parse_status']=='invalid' and invalid['abstention'] is None
    assert invalid['state']=='error'
    assert invalid['grounding_status']=='not_evaluable'


def test_local_gpu_model_is_not_warmed_when_already_loaded_and_is_warmed_when_missing(monkeypatch):
    full={'processor':'100% GPU','context_length':8192,'digest':'fixture-digest','name':'qwen3.5:9b'}
    class Provider:
        def __init__(self,statuses):self.statuses=iter(statuses);self.calls=0
        def _loaded_model_status(self,model):self.calls+=1;return next(self.statuses)
        def _model_identity(self,model):return {'digest':'fixture-digest'}
    warmed=[]
    monkeypatch.setitem(sys.modules,'run_lite',SimpleNamespace(warm_local_model=lambda model:warmed.append(model)))
    already=Provider([full])
    runner._ensure_local_model_loaded('qwen3.5:9b',already)
    assert warmed==[] and already.calls==1
    missing=Provider([None,full])
    runner._ensure_local_model_loaded('qwen3.5:9b',missing)
    assert warmed==['qwen3.5:9b'] and missing.calls==2


def test_exp002_writer_lock_rejects_a_second_writer(monkeypatch,tmp_path):
    monkeypatch.setattr(runner,'OUT',tmp_path)
    with runner.writer_lock():
        with __import__('pytest').raises(RuntimeError,match='otro escritor'):
            with runner.writer_lock():pass
