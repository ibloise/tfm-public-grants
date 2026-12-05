import json
from pathlib import Path

import scripts.exp_002_lite as exp2

from public_grants.experiment_results import resolve_experiment_result


def _run(*, status='completed_with_issues', sample='s1', context='rag', config='cfg', response='{}'):
    return {'experiment_id':'EXP-001-LITE','sample_id':sample,'model':'qwen3.5:9b',
        'context':context,'field_id':'topic_budget','bundle_fingerprint':'bundle',
        'configuration_fingerprint':config,'status':status,
        'outputs':[{'provider':{'response':response},'validation':{'valid':False}}]}


def test_terminal_model_response_wins_over_historical_schema_rejection(tmp_path):
    rejected={'sample_id':'s1','model':'qwen3.5:9b','context':'rag','field_id':'topic_budget',
        'status':'failed','configuration_fingerprint':'cfg',
        'outputs':[{'provider':{'response':'','error':{'type':'provider_schema_incompatible'}}}]}
    terminal=_run()
    error=tmp_path/'rejected.json';error.write_text(json.dumps(rejected))
    done=tmp_path/'terminal.json';done.write_text(json.dumps(terminal))
    result=resolve_experiment_result([error,done],context='rag',expected={'sample_id':'s1','field_id':'topic_budget'})
    assert result.status=='resolved'
    assert result.artifact==str(done)
    assert result.has_response


def test_incompatible_terminal_results_report_identity_conflict_not_arbitrary_choice(tmp_path):
    first=tmp_path/'a.json';first.write_text(json.dumps(_run(config='old',response='{"v":1}')))
    second=tmp_path/'z.json';second.write_text(json.dumps(_run(config='new',response='{"v":2}')))
    result=resolve_experiment_result([second,first],context='rag',expected={'sample_id':'s1'})
    assert result.status=='identity_conflict'
    assert result.record is None
    assert result.incident['code']=='multiple_terminal_results'


def test_context_resolution_never_mixes_rag_and_oracle():
    rag=_run(context='rag')
    oracle=_run(context='oracle',response='{"oracle":true}')
    result=resolve_experiment_result([rag,oracle],context='rag',expected={'sample_id':'s1'})
    assert result.status=='resolved'
    assert result.record['context']=='rag'


def test_exp002_baseline_resolution_selects_generated_result_not_old_rejection(tmp_path,monkeypatch):
    source=tmp_path/'reports/exp-001-lite';folder=source/'runs/extract'/'s1';folder.mkdir(parents=True)
    rejected=folder/'rag-qwen-a.json'
    rejected.write_text(json.dumps({'sample_id':'s1','field_id':'topic_budget','model':'qwen3.5:9b',
        'status':'failed','configuration_fingerprint':'cfg',
        'outputs':[{'provider':{'response':'','error':{'type':'provider_schema_incompatible'}}}]}))
    generated=folder/'rag-qwen-z.json'
    generated.write_text(json.dumps({'sample_id':'s1','field_id':'topic_budget','model':'qwen3.5:9b',
        'status':'completed_with_issues','configuration_fingerprint':'cfg',
        'outputs':[{'provider':{'response':'not json'}}]}))
    monkeypatch.setattr(exp2,'SOURCE',source)
    assert exp2.baseline_path('s1','qwen')==generated
