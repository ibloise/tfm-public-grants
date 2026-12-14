import pytest

from public_grants.investigation.contracts import (
    ActionValidationError,
    validate_action,
)


def test_search_evidence_empty_document_filter_means_unrestricted_search():
    action = validate_action(
        {
            "action": "search_evidence",
            "arguments": {"query": "requisitos", "document_ids": []},
        }
    )

    assert action == {
        "action": "search_evidence",
        "arguments": {"query": "requisitos", "top_k": 5},
    }


def test_search_evidence_validates_nonempty_document_filters_strictly():
    action = validate_action(
        {
            "action": "search_evidence",
            "arguments": {
                "query": "requisitos",
                "document_ids": [" doc-1 ", "doc-1"],
            },
        }
    )
    assert action["arguments"]["document_ids"] == ["doc-1"]

    with pytest.raises(ActionValidationError, match="IDs documentales"):
        validate_action(
            {
                "action": "search_evidence",
                "arguments": {"query": "requisitos", "document_ids": [""]},
            }
        )


@pytest.mark.parametrize("value", [None, "not-a-list", ["doc-1"] * 21])
def test_search_evidence_optional_filter_keeps_type_and_size_validation(value):
    if value is None or value == ["doc-1"]:
        action = validate_action(
            {
                "action": "search_evidence",
                "arguments": {"query": "requisitos", "document_ids": value},
            }
        )
        assert action["arguments"].get("document_ids") == value
    else:
        with pytest.raises(ActionValidationError):
            validate_action(
                {
                    "action": "search_evidence",
                    "arguments": {"query": "requisitos", "document_ids": value},
                }
            )
