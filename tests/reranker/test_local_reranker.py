"""Tests for LocalReranker — requires sentence-transformers, marked slow."""

import pytest

from zotero_arxiv_daily.reranker.local import LocalReranker


@pytest.mark.slow
def test_local_reranker(config):
    reranker = LocalReranker(config)
    score = reranker.get_similarity_score(["hello", "world"], ["ping"])
    assert score.shape == (2, 1)



def test_corpus_embedding_cache_hits(tmp_path, monkeypatch):
    # AC-42：同一批语料第二次编码应命中缓存，且结果一致
    import numpy as np
    from types import SimpleNamespace

    from zotero_arxiv_daily.reranker.local import LocalReranker

    monkeypatch.chdir(tmp_path)
    calls = []

    class _Encoder:
        def encode(self, texts, **kwargs):
            calls.append(list(texts))
            return np.arange(len(texts) * 3, dtype="float32").reshape(len(texts), 3)

    encoder = _Encoder()
    first = LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["a", "b"], {})
    second = LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["a", "b"], {})

    assert len(calls) == 1, calls
    assert np.allclose(first, second)
