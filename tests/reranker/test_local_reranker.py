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


def test_corpus_embedding_cache_incremental(tmp_path, monkeypatch):
    # AC-45：语料新增一条时只编码新增文本，不重算旧文本
    import numpy as np
    from types import SimpleNamespace

    from zotero_arxiv_daily.reranker.local import LocalReranker

    monkeypatch.chdir(tmp_path)
    calls = []

    class _Encoder:
        def encode(self, texts, **kwargs):
            calls.append(list(texts))
            return np.full((len(texts), 2), float(len(calls)), dtype="float32")

    encoder = _Encoder()
    LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["a", "b"], {})
    out = LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["a", "b", "c"], {})

    assert calls == [["a", "b"], ["c"]]
    assert out.shape == (3, 2)


def test_corpus_embedding_cache_prunes_to_limit(tmp_path, monkeypatch):
    # AC-46：超过上限裁剪保留最近条目；命中缓存不再编码
    import numpy as np
    from types import SimpleNamespace

    from zotero_arxiv_daily.reranker import local as local_mod
    from zotero_arxiv_daily.reranker.local import LocalReranker

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(local_mod, "MAX_CACHE_ENTRIES", 3)
    calls = []

    class _Encoder:
        def encode(self, texts, **kwargs):
            calls.append(list(texts))
            return np.ones((len(texts), 2), dtype="float32")

    encoder = _Encoder()
    LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["a", "b"], {})
    LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["c", "d"], {})
    with np.load(".state/corpus_emb.npz", allow_pickle=False) as data:
        assert len(data["keys"]) == 3

    calls.clear()
    LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["b", "c"], {})
    assert calls == []
    LocalReranker._encode_corpus_cached(SimpleNamespace(), encoder, ["a"], {})
    assert calls == [["a"]]
