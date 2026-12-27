"""Contrato del adaptador de embeddings con un modelo y tokenizador simulados."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from public_grants.retrieval.embeddings import SentenceTransformerProvider


class WordTokenizer:
    def encode(self, text, *, add_special_tokens):
        words = text.split()
        return ["<s>", *words, "</s>"] if add_special_tokens else words

    def decode(self, tokens, *, skip_special_tokens, **options):
        return " ".join(token for token in tokens if token not in {"<s>", "</s>"})

    def num_special_tokens_to_add(self, *, pair):
        return 2


class SyntheticModel:
    max_seq_length = 5

    def __init__(self, model, **options):
        self.options = options
        self.tokenizer = WordTokenizer()
        self.batches = []
        self.vectors = {
            "passage: a b": [3, 0],
            "passage: c d": [0, 4],
            "passage: e": [0, 0],
            "query: a": [0, 2],
        }

    def _first_module(self):
        return SimpleNamespace(auto_model=SimpleNamespace(config=SimpleNamespace(
            _commit_hash="0123456789abcdef",
        )))

    def get_embedding_dimension(self):
        return 2

    def encode(self, texts, **options):
        self.batches.append(texts)
        assert all(len(self.tokenizer.encode(text, add_special_tokens=True)) <= 5 for text in texts)
        return [self.vectors[text] for text in texts]


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=SyntheticModel)
    )

    def build(**options):
        return SentenceTransformerProvider("synthetic/model", device="cuda", **options)

    return build


def test_windowed_embedding_keeps_tail_and_normalizes_after_aggregation(adapter):
    provider = adapter(revision="0123456789ab", batch_size=3)
    document, = provider.embed_documents(["a b c d e"])
    query, = provider.embed_queries(["a"])

    assert provider.model.options["local_files_only"] is True
    assert provider.model.options["trust_remote_code"] is False
    assert provider.describe().effective_revision == "0123456789abcdef"
    assert provider.model.batches == [["passage: a b", "passage: c d", "passage: e"], ["query: a"]]
    np.testing.assert_allclose(document, [0.6, 0.8])
    np.testing.assert_allclose(query, [0, 1])
    assert provider.last_document_stats[0]["window_count"] == 3
    assert provider.last_document_stats[0]["truncated"] == 0
    assert provider.last_query_stats[0]["token_count"] == 4


def test_truncation_is_reported_and_changes_the_embedding_profile(adapter):
    provider = adapter(length_policy="truncate")
    vector, = provider.embed_documents(["a b c d e"])

    assert provider.model.batches == [["passage: a b"]]
    np.testing.assert_allclose(vector, [1, 0])
    assert provider.last_document_stats[0] == {
        "token_count": 8, "window_count": 1, "effective_token_count": 5, "truncated": 1,
    }
    assert provider.describe().profile_id != adapter().describe().profile_id
    assert provider.describe().profile_id == adapter(length_policy="truncate", batch_size=1).describe().profile_id


def test_reject_policy_never_calls_encoder_for_oversized_input(adapter):
    provider = adapter(length_policy="reject")

    with pytest.raises(ValueError, match="8 tokens"):
        provider.embed_documents(["a b c d e"])

    assert provider.model.batches == []
    np.testing.assert_allclose(provider.embed_queries(["a"]), [[0, 1]])


@pytest.mark.parametrize(("output", "message"), [
    ([[1]], "forma inválida"),
    ([[0, 0]], "no normalizable"),
    ([[float("nan"), 1]], "no normalizable"),
])
def test_bad_encoder_output_does_not_replace_stats_for_successful_query(adapter, monkeypatch, output, message):
    provider = adapter()
    provider.embed_queries(["a"])
    previous = provider.last_query_stats.copy()
    with monkeypatch.context() as patch:
        patch.setattr(provider.model, "encode", lambda *_args, **_kwargs: output)
        with pytest.raises(ValueError, match=message):
            provider.embed_queries(["a"])
    assert provider.last_query_stats == previous
    empty = provider.embed_queries([])
    assert empty.shape == (0, 2)
    assert provider.last_query_stats == []


def test_mismatched_model_revision_stops_adapter_initialization(adapter):
    with pytest.raises(RuntimeError, match="no coincide con la solicitada"):
        adapter(revision="aaaaaaaaaaaa")
