from scripts.exp_001_lite.normalize_reference import adapt, normalize


def test_money_uses_decimal_and_keeps_scope_unresolved():
    result = normalize('topic_budget', ['20,00 million EUR'], {})
    assert result['value'][0]['amounts'] == ['20']
    assert result['value'][0]['currency'] == 'EUR'
    assert result['comparability'] == 'partially_comparable'


def test_lump_sum_equivalence_is_narrow():
    assert normalize('funding_model', ['HORIZON Lump Sum Grant'], {})['comparability'] == 'normalized_comparable'
    assert normalize('funding_model', ['eligible actual costs'], {})['comparability'] == 'semantic_adjudication_required'


def test_not_stated_remains_uncertain_negative():
    result = adapt({'original_annotation_status':'not_stated','candidate_state':'not_evaluated',
        'current_field_id':'total_budget','candidate_value':None,'original_evidence_ids':[]})
    assert result['comparability'] == 'negative_reference_uncertain'

