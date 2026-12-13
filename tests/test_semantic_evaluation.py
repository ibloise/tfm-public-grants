import pytest

from public_grants.classification.semantic_evaluation import (
    CATEGORIES, OPEN_FIELDS, SCORES, validate_judgments,
)


def judgment(field="summary", **overrides):
    row = {
        "field": field,
        "rating": "correcto",
        "reference_relation": "equivalent",
        "error_types": [],
        "reference_issue": False,
        "justification": "Sustentado en el fragmento citado.",
        "evidence_chunk_ids": ["chunk-1"],
    }
    row.update(overrides)
    return row


def test_score_is_derived_deterministically_from_rating():
    for rating, expected in SCORES.items():
        result = validate_judgments({"judgments": [judgment(rating=rating)]}, ["summary"], {"chunk-1"})
        assert result[0]["score"] == expected


def test_requested_fields_must_match_exactly_and_evidence_must_be_supplied():
    with pytest.raises(ValueError, match="distintos de solicitados"):
        validate_judgments({"judgments": [judgment()]}, ["summary", "topics"], {"chunk-1"})
    with pytest.raises(ValueError, match="chunks que no recibió"):
        validate_judgments({"judgments": [judgment(evidence_chunk_ids=["invented"])]}, ["summary"], {"chunk-1"})


def test_duplicate_fields_and_invalid_rating_are_rejected():
    with pytest.raises(ValueError, match="duplicado"):
        validate_judgments({"judgments": [judgment(), judgment()]}, ["summary"], {"chunk-1"})
    with pytest.raises(ValueError, match="rating"):
        validate_judgments({"judgments": [judgment(rating="almost") ]}, ["summary"], {"chunk-1"})


def test_contract_has_six_open_fields_and_four_categories():
    assert len(OPEN_FIELDS) == 6
    assert CATEGORIES == ("correcto", "parcialmente_correcto", "incorrecto", "indeterminado")
