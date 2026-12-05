import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts/exp_001_lite'))
import lite_cli as cli
import compare_lite


def _config(tmp_path):
    return ROOT/'reports/exp-001-lite/experiment_config.json'


def _sample_file(tmp_path, count=1):
    sample=ROOT/'reports/exp-001-lite/sample.jsonl'
    rows=[json.loads(line) for line in sample.read_text().splitlines() if line][:count]
    path=tmp_path/'sample.jsonl'
    path.write_text(''.join(json.dumps(row)+'\n' for row in rows))
    return path,rows


def _args(tmp_path, *, retry=False):
    sample,_=_sample_file(tmp_path)
    return SimpleNamespace(config=_config(tmp_path),sample=sample,output=tmp_path/'out',
        corpus=tmp_path/'corpus',retry_errors=retry,limit=None,dry_run=False,verbose=False)


def test_cli_exposes_commands_and_parses_choices():
    parser=cli.make_parser()
    args=parser.parse_args(['retrieval','--retriever','e5','--limit','5'])
    assert args.command=='retrieval' and args.retriever=='e5' and args.limit==5
    args=parser.parse_args(['extraction','--model','ministral'])
    assert args.model=='ministral'
    args=parser.parse_args(['verification','--extractor','qwen','--verifier','luna'])
    assert (args.extractor,args.verifier)==('qwen','luna')


def test_status_is_read_only(tmp_path,capsys):
    args=_args(tmp_path)
    args.output.mkdir()
    before=set(args.output.iterdir())
    assert cli.print_status(args)==0
    assert set(args.output.iterdir())==before
    assert 'retrieval:bm25' in capsys.readouterr().out


def test_dry_run_limit_does_not_create_results(tmp_path,capsys):
    args=_args(tmp_path);args.sample,_=_sample_file(tmp_path,10);args.limit=5;args.dry_run=True
    assert cli.run_extraction(args,'qwen','rag')==0
    result=json.loads(capsys.readouterr().out)
    assert result['this_invocation']==5
    assert not args.output.exists()


def test_pending_extraction_skips_invalid_completed_results_but_retries_provider_errors(tmp_path):
    args=_args(tmp_path)
    row=json.loads(args.sample.read_text().splitlines()[0])
    folder=args.output/'runs/extract'/row['sample_id'];folder.mkdir(parents=True)
    path=folder/f"rag-qwen-{row['sample_id']}.json"
    path.write_text(json.dumps({'status':'completed_with_issues','sample_id':row['sample_id'],
        'field_id':row['field_id'],'model':'qwen3.5:9b','bundle_fingerprint':'fixture',
        'configuration_fingerprint':'fixture-config','outputs':[{'validation':{'valid':False},
            'provider':{'response':'malformed but generated'}}]}))
    rows,pending=cli._pending_extractions(args,'qwen','rag')
    assert len(rows)==1 and pending==[]
    path.write_text(json.dumps({'status':'failed','sample_id':row['sample_id'],'field_id':row['field_id'],
        'context':'rag','model':'qwen3.5:9b','outputs':[]}))
    args.retry_errors=False
    assert cli._pending_extractions(args,'qwen','rag')[1]==[]
    args.retry_errors=True
    assert cli._pending_extractions(args,'qwen','rag')[1]==rows


def test_check_components_are_independent(tmp_path,monkeypatch):
    args=_args(tmp_path)
    args.gpu=False;args.ollama=True;args.codex=False;args.indexes=False;args.smoke=False
    calls=[]
    monkeypatch.setattr(cli,'_check_ollama',lambda *_:(calls.append('ollama') or {'service':True,'models':{}}))
    monkeypatch.setattr(cli,'_gpu_check',lambda:(calls.append('gpu') or {'cuda_available':False}))
    monkeypatch.setattr(cli,'_check_codex',lambda *_:(calls.append('codex') or {}))
    monkeypatch.setattr(cli,'_check_indexes',lambda *_:(calls.append('indexes') or {}))
    result=cli.check_environment(args)
    assert calls==['ollama'] and result['ollama']['service']


def test_codex_check_validates_pinned_version_and_isolation_without_printing_credentials(tmp_path,monkeypatch):
    args=_args(tmp_path)
    home=tmp_path/'codex-home';home.mkdir();(home/'auth.json').write_text('{"token":"private"}')
    monkeypatch.setenv('CODEX_HOME',str(home))
    monkeypatch.setattr(cli.shutil,'which',lambda name:'/usr/bin/codex')
    monkeypatch.setattr(cli.subprocess,'run',lambda *a,**k:SimpleNamespace(stdout='codex-cli 0.174.0\n',stderr=''))
    result=cli._check_codex(args)
    assert result['authenticated'] is True
    assert result['version_matches'] is True
    assert result['isolation_configured'] is True
    assert 'private' not in json.dumps(result)


def test_runner_continues_after_luna_error_without_real_calls(tmp_path,monkeypatch,capsys):
    sample,_=_sample_file(tmp_path,3)
    args=cli.make_parser().parse_args(['run','--models','qwen,ministral,luna','--stages','extraction',
        '--sample',str(sample),'--config',str(_config(tmp_path)),'--output',str(tmp_path/'out'),
        '--corpus',str(tmp_path/'corpus')])
    monkeypatch.setattr(cli,'check_environment',lambda *_:{'general':{'ok':True}})
    calls=[]
    def fake_extract(_,model,context):
        calls.append(model)
        if model=='luna':raise RuntimeError('synthetic unavailable')
        return 0
    monkeypatch.setattr(cli,'run_extraction',fake_extract)
    assert cli.orchestrate(args)==2
    assert calls==['qwen','ministral','luna']
    assert (args.output/'execution_checkpoints.jsonl').is_file()
    assert 'synthetic unavailable' in capsys.readouterr().err


def test_runner_lock_prevents_parallel_writer(tmp_path):
    with cli._runner_lock(tmp_path):
        with pytest.raises(RuntimeError,match='otra instancia'):
            with cli._runner_lock(tmp_path):pass


def test_provider_error_classification_is_narrow():
    assert cli._error_category(RuntimeError('workspace routing discovery failed'))=='error_recoverable'
    assert cli._error_category(RuntimeError('bad schema contract'))=='error_definitive'


def test_retrieval_metrics_compute_recall_at_k_and_complete_fragment_recall():
    records=[{'field_id':'topic_budget','latency_ms':20,'hits':[
        {'chunk_id':'a1','rank':4},{'chunk_id':'a2','rank':8},{'chunk_id':'b','rank':12},
        {'chunk_id':'c1','rank':2},{'chunk_id':'c2','rank':9},{'chunk_id':'d','rank':20}],
        'references':{'strict':[{'evidence_id':'s1','chunk_ids':['a1','a2'],'mode':'alternative'},
            {'evidence_id':'s2','chunk_ids':['b'],'mode':'alternative'}],
            'extended':[{'evidence_id':'x1','chunk_ids':['c1','c2'],'mode':'complementary'},
                {'evidence_id':'x2','chunk_ids':['d'],'mode':'alternative'}]}}]
    strict=cli._metric_rows(records,'strict')[0]
    extended=cli._metric_rows(records,'extended')[0]
    assert strict['recall5_mean']==0.5 and strict['recall10_mean']==0.5 and strict['recall30_mean']==1
    assert strict['hit5_mean']==1 and strict['rr_mean']==0.25
    assert extended['complete_recall5_mean']==0 and extended['complete_recall10_mean']==0.5


def test_candidate_hit_uses_alternatives_and_tracks_partial_complements():
    refs={'strict':[{'evidence_id':'s','chunk_ids':['a','b'],'mode':'alternative'}],
        'extended':[{'evidence_id':'x','chunk_ids':['c','d'],'mode':'complementary'}]}
    result=cli._reference_hits_by_level(refs,['b','c'])
    assert result['strict']['present']==['s']
    assert result['extended']['partial']==['x']


def test_positive_extraction_against_not_stated_is_review_not_hallucination(tmp_path):
    sample_path,rows=_sample_file(tmp_path,1);row=rows[0];out=tmp_path/'compare'
    silver={'call_id':row['call_id'],'current_field_id':row['field_id'],'original_annotation_status':'not_stated',
        'candidate_state':'not_evaluated','candidate_value':None,'structural_validation':{'valid':False},
        'catalog_compatibility':'compatible','original_evidence_ids':[]}
    normalized={'call_id':row['call_id'],'field_id':row['field_id'],'comparability':'negative_reference_uncertain',
        'original_state':'not_stated','fit_for_comparison':False,'normalized_candidate':None}
    (tmp_path/'silver.jsonl').write_text(json.dumps(silver)+'\n')
    (tmp_path/'normalized.jsonl').write_text(json.dumps(normalized)+'\n')
    run_dir=tmp_path/'runs'/row['sample_id'];run_dir.mkdir(parents=True)
    run={'status':'completed','sample_id':row['sample_id'],'field_id':row['field_id'],
        'context':'rag','bundle_fingerprint':'bundle','configuration_fingerprint':'cfg',
        'model':'qwen3.5:9b','outputs':[{'validation':{'valid':True,'parsed':{'fields':[
        {'field':row['field_id'],'status':'extracted','value':'5','evidence_ids':['e1']}] }},
        'provider':{'response':'{"fields":[]}'}}]}
    (run_dir/'rag-qwen-fp.json').write_text(json.dumps(run))
    compare_lite.main(['--model','qwen','--context','rag','--sample',str(sample_path),'--silver',str(tmp_path/'silver.jsonl'),
        '--normalized-reference',str(tmp_path/'normalized.jsonl'),'--runs',str(tmp_path/'runs'),'--output',str(out)])
    result=json.loads((out/'rag-qwen.jsonl').read_text().splitlines()[0])
    assert result['comparison_status']=='positive_value_vs_not_stated_review'
    assert 'not_stated' in result['reasons'][0]


def test_compare_writes_semantic_queue_with_both_evidence_sides(tmp_path,monkeypatch):
    sample_path,rows=_sample_file(tmp_path,1);row=rows[0];out=tmp_path/'out';out.mkdir()
    (out/'silver_standard.jsonl').write_text(json.dumps({'call_id':row['call_id'],'current_field_id':row['field_id'],
        'original_value':'Astra original','original_structured_value':['original'],'original_annotation_status':'document_general',
        'original_evidence_ids':['ev-ref']})+'\n')
    (out/'normalized_reference.jsonl').write_text(json.dumps({'call_id':row['call_id'],'field_id':row['field_id'],
        'comparability':'semantic_adjudication_required'})+'\n')
    (out/'evidence_mapping.jsonl').write_text(json.dumps({'evidence_id':'ev-ref','original_text':'reference quote',
        'localized_text':'reference quote','original_locator':'p. 1','match_type':'ambiguous_match','document_sha256':'abc'})+'\n')
    run_dir=out/'runs/extract'/row['sample_id'];run_dir.mkdir(parents=True)
    (run_dir/'rag-qwen-fp.json').write_text(json.dumps({'status':'completed','sample_id':row['sample_id'],
        'field_id':row['field_id'],'context':'rag','model':'qwen3.5:9b',
        'execution_fingerprint':'fp','bundle_fingerprint':'bundle','outputs':[{'validation':{'parsed':{'fields':[
            {'field':row['field_id'],'status':'extracted','value':'5','original_value':'five','evidence_ids':['ev-cited']}] }},
            'provider':{'response':'generated'}}]}))
    def fake_compare(argv):
        parsed=compare_lite.argparse.ArgumentParser();parsed.add_argument('--model');parsed.add_argument('--context')
        a,_=parsed.parse_known_args(argv);target=out/'comparisons'/f'{a.context}-{a.model}.jsonl';target.parent.mkdir(exist_ok=True)
        records=[]
        if a.model=='qwen' and a.context=='rag':records=[{'sample_id':row['sample_id'],'call_id':row['call_id'],
            'field_id':row['field_id'],'model':'qwen','context':'rag','comparison_status':'semantic_review_pending',
            'reference_comparability':'semantic_adjudication_required','execution_fingerprint':'fp','predicted_state':'extracted',
            'predicted_value':'5','predicted_evidence_ids':['ev-cited'],'reasons':['No literalmente comparable.']}]
        target.write_text(''.join(json.dumps(x)+'\n' for x in records))
    monkeypatch.setattr(compare_lite,'main',fake_compare)
    assert cli.run_compare(SimpleNamespace(dry_run=False,sample=sample_path,output=out))==0
    case=json.loads((out/'semantic_adjudication_queue.jsonl').read_text().splitlines()[0])
    assert case['field_definition'].get('field_id')==row['field_id'] or 'name' in case['field_definition']
    assert case['astra_original']['evidence'][0]['original_text']=='reference quote'
    assert case['extraction']['evidence_ids']==['ev-cited']
    assert case['reason']==['No literalmente comparable.']


def test_status_counts_effective_verification_once_and_ignores_missing_extraction_history(tmp_path):
    sample_path,_=_sample_file(tmp_path,1)
    row=json.loads(sample_path.read_text().splitlines()[0])
    row['subsamples']={'verification':True}
    sample_path.write_text(json.dumps(row)+'\n')
    args=_args(tmp_path);args.sample=sample_path;args.output.mkdir()
    folder=args.output/'runs/verify'/row['sample_id'];folder.mkdir(parents=True)
    effective={'status':'completed','sample_id':row['sample_id'],'extractor':'qwen','verifier':'ministral',
        'candidate_fingerprint':'candidate-1','source_result_fingerprint':'result-1','result':{'provider':{'total_ms':5}}}
    (folder/'qwen-by-ministral-aa.json').write_text(json.dumps(effective))
    (folder/'qwen-by-ministral-zz.json').write_text(json.dumps(effective))
    (folder/'qwen-by-ministral-missing-extraction.json').write_text(json.dumps({
        'status':'no_evaluable','reason':'extractor_result_missing','sample_id':row['sample_id'],
        'extractor':'qwen','verifier':'ministral'}))
    stage=cli.status_report(args)['stages']['verification:qwen->ministral']
    assert stage['expected']==1 and stage['completed']==1 and stage['valid']==1 and stage['pending']==0


def test_verification_history_flags_incompatible_terminal_results_for_same_candidate():
    base={'sample_id':'s1','extractor':'qwen','verifier':'ministral',
        'candidate_fingerprint':'candidate','status':'completed','verification_status':'supported',
        'consolidation_status':'accepted'}
    records=cli._unique_verification_records([base,{**base,'verification_status':'contradicted',
        'consolidation_status':'rejected'}])
    assert len(records)==1
    assert next(iter(records.values()))['status']=='identity_conflict'


def test_comparison_uses_generated_terminal_response_instead_of_filename_order(tmp_path):
    sample_path,rows=_sample_file(tmp_path,1);row=rows[0];runs=tmp_path/'runs';folder=runs/row['sample_id']
    folder.mkdir(parents=True)
    (folder/'rag-qwen-a.json').write_text(json.dumps({'status':'failed','sample_id':row['sample_id'],
        'field_id':row['field_id'],'model':'qwen3.5:9b','provider':'ollama','execution_fingerprint':'fp',
        'outputs':[{'provider':{'response':'','error':{'type':'provider_schema_incompatible'}}}]}))
    (folder/'rag-qwen-z.json').write_text(json.dumps({'status':'completed_with_issues','sample_id':row['sample_id'],
        'field_id':row['field_id'],'model':'qwen3.5:9b','provider':'ollama','context':'rag',
        'execution_fingerprint':'fp','bundle_fingerprint':'bundle','outputs':[{'validation':{
            'valid':False,'parsed':None,'errors':[{'code':'invalid_json'}]},'provider':{'response':'not json'}}]}))
    silver=tmp_path/'silver.jsonl';silver.write_text(json.dumps({'call_id':row['call_id'],
        'current_field_id':row['field_id'],'candidate_value':'20','candidate_state':'extracted'})+'\n')
    normalized=tmp_path/'normalized.jsonl';normalized.write_text(json.dumps({'call_id':row['call_id'],
        'field_id':row['field_id'],'comparability':'directly_comparable','fit_for_comparison':True})+'\n')
    out=tmp_path/'comparisons'
    compare_lite.main(['--model','qwen','--context','rag','--sample',str(sample_path),'--silver',str(silver),
        '--normalized-reference',str(normalized),'--runs',str(runs),'--output',str(out)])
    result=json.loads((out/'rag-qwen.jsonl').read_text().splitlines()[0])
    assert result['comparison_status']=='invalid_response'
    assert result['execution_fingerprint']=='fp'
