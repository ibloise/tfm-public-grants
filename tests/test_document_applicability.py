import pytest

from public_grants.retrieval.applicability import classify_call_applicability


@pytest.mark.parametrize("use_context", [False, True])
def test_explicit_topic_from_different_year_is_excluded(use_context):
    target = "HORIZON-CL6-2027-02-FARM2FORK-03"
    other = "HORIZON-CL6-2026-02-FARM2FORK-03"
    fields = (
        {"locator": {"context_text": f"Table 7 — {other}: conditions"}}
        if use_context
        else {"section_hierarchy": [f"{other}: conditions"]}
    )
    assert classify_call_applicability(target, **fields)["classification"] == "other_call"


def test_abbreviated_topic_still_matches_full_identifier():
    result = classify_call_applicability(
        "HORIZON-CL6-2027-02-FARM2FORK-03", ["FARM2FORK-03: conditions"]
    )
    assert result["classification"] == "target_call"
