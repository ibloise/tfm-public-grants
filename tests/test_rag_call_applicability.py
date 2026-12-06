from dataclasses import replace
from types import SimpleNamespace

from public_grants.call_context import CallContext
from public_grants.rag.applicability import classify_applicability
from public_grants.rag.evidence import EvidenceSelector
from public_grants.rag.retrieval import RetrievalHit, RetrievalQuery, RetrievalResult, RetrievalScope


TARGET='HORIZON-HLTH-2027-03-TOOL-08'
OTHER='HORIZON-HLTH-2026-01-ENVHLTH-04'


def _context():
    return CallContext('sedia',TARGET,topic_id=TARGET,
        parent_call_id='HORIZON-HLTH-2027-03',title='Target topic')


def _hit(chunk_id,text,context='',block='paragraph',rank=1,details=None,locator=None):
    return RetrievalHit(chunk_id,'doc-'+chunk_id,text,context,block,rank,1.0,
        'higher_is_better','fixture',locator or {'section_hierarchy':context.split(' > ') if context else []},
        None,None,'normalized_json','a'*64,None,1,False,
        ({'source':'sedia','source_id':TARGET,'capture_id':'capture','occurrence_id':'occ-'+chunk_id,
          'provenance':{}},),details or {})


def test_target_table_row_isolated_as_literal_and_does_not_inherit_sibling_values():
    text=(f'budgetTopicActionMap: [{{"action":"{OTHER}","expectedGrants":6}},'
          f'{{"action":"{TARGET}","expectedGrants":1}}]')
    result=classify_applicability(_hit('table',text,block='field'),_context())
    assert result['classification']=='target_specific'
    assert result['excerpt_applied'] is True
    assert f'"action":"{TARGET}"' in result['excerpt']
    assert '"expectedGrants":1' in result['excerpt']
    assert '"expectedGrants":6' not in result['excerpt']


def test_other_topic_heading_propagates_to_subordinate_paragraphs():
    result=classify_applicability(_hit('other','Expected grants: 6',
        f'{OTHER} > Expected grants'),_context())
    assert result['classification']=='other_topic_specific'
    assert result['directly_applicable'] is False


def test_target_topic_heading_propagates_without_requiring_identifier_in_paragraph():
    result=classify_applicability(_hit('child','One project is expected.',
        f'{TARGET} > Expected grants'),_context())
    assert result['classification']=='target_specific'


def test_general_conditions_and_unknown_scope_are_retained_conservatively():
    general=classify_applicability(_hit('general','Applicants must comply.',
        'General conditions > Eligibility'),_context())
    unknown=classify_applicability(_hit('unknown','Some eligible organisations.'),_context())
    assert general['classification']=='general_conditions'
    assert unknown['classification']=='unknown'


def test_provenance_identity_alone_is_not_content_applicability():
    result=classify_applicability(_hit('source-ref','Source reference only',
        locator={'source_refs':[TARGET]}),_context())
    assert result['classification']=='unknown'
    assert result['directly_applicable'] is False


def test_selector_prioritizes_target_scope_and_excludes_explicit_other_topic():
    target=classify_applicability(_hit('target',f'Expected grants: 1 for {TARGET}'),_context())
    other=classify_applicability(_hit('other',f'Expected grants: 6 for {OTHER}',
        f'{OTHER} > Topic expected grants'),_context())
    hits=(replace(_hit('other',f'Expected grants: 6 for {OTHER}',
        f'{OTHER} > Topic expected grants'),retrieval_details={'call_applicability':other}),
        replace(_hit('target',f'Expected grants: 1 for {TARGET}'),
            retrieval_details={'call_applicability':target}))
    result=RetrievalResult('expected grants','expected grants',RetrievalScope(
        calls=(('sedia',TARGET),)),'fixture',{'call_context':_context().to_dict()},hits,0)
    bundle=EvidenceSelector().select(result,purpose='field:expected_grants')
    assert [item['chunk_ids'] for item in bundle.data['evidence']]==[['target']]
    assert bundle.data['evidence'][0]['applicability']['classification']=='target_specific'
    assert any(item['decision']=='excluded_other_topic'
        for item in bundle.data['selection']['decisions'])


def test_call_context_keeps_topic_parent_and_bdns_identity_distinct():
    sedia=_context()
    bdns=CallContext('bdns','945390')
    assert sedia.topic_id==TARGET and sedia.parent_call_id=='HORIZON-HLTH-2027-03'
    assert bdns.identifier=='945390' and bdns.topic_id is None and bdns.parent_call_id is None
