import pytest

from public_grants.assistant.contracts import ActionValidationError, validate_action
from public_grants.assistant.tools import ConversationTools


@pytest.mark.parametrize("identifier", ["", "   "])
def test_empty_optional_identifier_is_omitted_for_thematic_search(identifier):
    action = validate_action({
        "action": "search_calls",
        "arguments": {"query": "ayudas para investigación", "filters": {"identifier": identifier}},
    })
    assert action["arguments"]["filters"] == {}
    assert action["arguments"]["query"] == "ayudas para investigación"


def test_null_optional_identifier_is_absent_and_exact_ids_are_still_normalized():
    action = validate_action({
        "action": "search_calls",
        "arguments": {"query": "HORIZON-CL4-2027-01", "filters": {"identifier": None}},
    })
    normalized = ConversationTools.normalize_search_arguments(action["arguments"])
    assert normalized["filters"]["identifier"] == "HORIZON-CL4-2027-01"
    assert normalized["filters"]["source"] == "sedia"


def test_nonempty_unknown_identifier_remains_an_exact_filter():
    action = validate_action({
        "action": "search_calls",
        "arguments": {"query": "ayudas de investigación", "filters": {"identifier": "ID-UNKNOWN"}},
    })
    normalized = ConversationTools.normalize_search_arguments(action["arguments"])
    assert normalized["filters"]["identifier"] == "ID-UNKNOWN"


@pytest.mark.parametrize("query", ["", "   ", None])
def test_required_search_query_is_not_invented_or_normalized_away(query):
    with pytest.raises(ActionValidationError, match="requiere query"):
        validate_action({"action": "search_calls", "arguments": {"query": query, "filters": {}}})


def test_search_filters_keep_their_object_type():
    with pytest.raises(ActionValidationError, match="filters debe ser un objeto"):
        validate_action({"action": "search_calls", "arguments": {"query": "tema", "filters": " "}})
