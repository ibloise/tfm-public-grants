"""Ámbito y recuperación ante vectores de consulta inválidos."""

import numpy as np
import pytest
from sqlalchemy import select

from corpus_fixture import build
from public_grants.persistence.models import SearchRun


@pytest.fixture
def retrieval(tmp_path):
    pipeline, engine = build(tmp_path)
    try:
        pipeline.acquire()
        pipeline.sync()
        yield pipeline.retrieval
    finally:
        engine.dispose()


def test_document_search_preserves_capture_and_representation_scope(retrieval):
    query = "memoria técnica"
    shared = retrieval.search_documents(query)
    chunk = next(row for row in shared if len(row["occurrences"]) > 1)
    capture = chunk["occurrences"][-1]
    result = retrieval.search_documents(
        query,
        capture_id=capture["capture_id"],
        representation_ids=[chunk["representation_id"]],
    )

    assert chunk["chunk_id"] in {row["chunk_id"] for row in result}
    for row in result:
        assert row["representation_id"] == chunk["representation_id"]
        assert row["capture_id"] == capture["capture_id"]
        assert {item["grant_id"] for item in row["occurrences"]} == {capture["grant_id"]}
    assert retrieval.search_documents(query, representation_ids=[]) == []

    retrieval.allowed_grant_ids = {capture["grant_id"]}
    other = next(item for item in chunk["occurrences"] if item["grant_id"] != capture["grant_id"])
    with pytest.raises(KeyError, match="fuera del ámbito experimental"):
        retrieval.search_documents(query, grant_id=other["grant_id"])
    with pytest.raises(KeyError, match="fuera del ámbito experimental"):
        retrieval.search_documents(query, capture_id=other["capture_id"])
    allowed = retrieval.search_documents(query, capture_id=capture["capture_id"])
    assert {row["grant_id"] for row in allowed} == {capture["grant_id"]}


@pytest.mark.parametrize(
    ("vector", "error"),
    [
        ([1.0], "inválido"),
        ([float("nan")] * 8, "inválido"),
        ([0.0] * 8, "nulo"),
    ],
    ids=["dimensiones", "no-finito", "nulo"],
)
def test_failed_query_vector_can_be_retried_without_stale_search_run(retrieval, monkeypatch, vector, error):
    reference = retrieval.search_documents("memoria técnica")
    assert reference
    with retrieval.sessions() as session:
        original_runs = set(session.scalars(select(SearchRun.id)))

    with monkeypatch.context() as patch:
        patch.setattr(retrieval.embedding_provider, "embed_queries", lambda texts: np.array([vector]))
        with pytest.raises(ValueError, match=f"Embedding de consulta {error}"):
            retrieval.search_documents("memoria técnica")

    with retrieval.sessions() as session:
        assert set(session.scalars(select(SearchRun.id))) == original_runs
    retried = retrieval.search_documents("memoria técnica")
    assert [(row["chunk_id"], row["score"]) for row in retried] == [
        (row["chunk_id"], row["score"]) for row in reference
    ]
