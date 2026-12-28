"""Tests for zotero_arxiv_daily.executor: normalize_path_patterns, filter_corpus, fetch_zotero_corpus, E2E."""

from datetime import datetime

import pytest
from omegaconf import OmegaConf

from zotero_arxiv_daily.executor import Executor, normalize_path_patterns
from zotero_arxiv_daily.protocol import CorpusPaper


# ---------------------------------------------------------------------------
# normalize_path_patterns — migrated from test_include_path.py
# ---------------------------------------------------------------------------


def test_normalize_path_patterns_rejects_single_string_for_include_path():
    with pytest.raises(TypeError, match="config.zotero.include_path must be a list"):
        normalize_path_patterns("2026/survey/**", "include_path")


def test_normalize_path_patterns_accepts_list_config_for_include_path():
    include_path = OmegaConf.create(["2026/survey/**", "2026/reading-group/**"])
    assert normalize_path_patterns(include_path, "include_path") == [
        "2026/survey/**",
        "2026/reading-group/**",
    ]


def test_normalize_path_patterns_rejects_single_string_for_ignore_path():
    with pytest.raises(TypeError, match="config.zotero.ignore_path must be a list"):
        normalize_path_patterns("archive/**", "ignore_path")


def test_normalize_path_patterns_accepts_list_config_for_ignore_path():
    ignore_path = OmegaConf.create(["archive/**", "2025/**"])
    assert normalize_path_patterns(ignore_path, "ignore_path") == ["archive/**", "2025/**"]


def test_normalize_path_patterns_accepts_empty_list():
    assert normalize_path_patterns([], "ignore_path") == []


def test_normalize_path_patterns_accepts_none():
    assert normalize_path_patterns(None, "include_path") is None


# ---------------------------------------------------------------------------
# filter_corpus — migrated from test_include_path.py
# ---------------------------------------------------------------------------


def _make_executor(include_patterns=None, ignore_patterns=None):
    executor = Executor.__new__(Executor)
    executor.include_path_patterns = normalize_path_patterns(include_patterns, "include_path") if include_patterns else None
    executor.ignore_path_patterns = normalize_path_patterns(ignore_patterns, "ignore_path") if ignore_patterns else None
    return executor


def test_filter_corpus_matches_any_path_against_any_pattern():
    executor = _make_executor(include_patterns=["2026/survey/**", "2026/reading-group/**"])
    corpus = [
        CorpusPaper(title="Survey Paper", abstract="", added_date=datetime(2026, 1, 1), paths=["2026/survey/topic-a", "archive/misc"]),
        CorpusPaper(title="Reading Group Paper", abstract="", added_date=datetime(2026, 1, 2), paths=["notes/inbox", "2026/reading-group/week-1"]),
        CorpusPaper(title="Excluded Paper", abstract="", added_date=datetime(2026, 1, 3), paths=["2025/other/topic"]),
    ]
    filtered = executor.filter_corpus(corpus)
    assert [p.title for p in filtered] == ["Survey Paper", "Reading Group Paper"]


def test_filter_corpus_excludes_papers_matching_ignore_path():
    executor = _make_executor(ignore_patterns=["archive/**", "2025/**"])
    corpus = [
        CorpusPaper(title="Active Paper", abstract="", added_date=datetime(2026, 1, 1), paths=["2026/survey/topic-a"]),
        CorpusPaper(title="Archived Paper", abstract="", added_date=datetime(2026, 1, 2), paths=["archive/misc"]),
        CorpusPaper(title="Old Paper", abstract="", added_date=datetime(2026, 1, 3), paths=["2025/other/topic"]),
    ]
    filtered = executor.filter_corpus(corpus)
    assert [p.title for p in filtered] == ["Active Paper"]


def test_filter_corpus_ignore_path_takes_precedence_over_include_path():
    executor = _make_executor(include_patterns=["2026/**"], ignore_patterns=["2026/ignore/**"])
    corpus = [
        CorpusPaper(title="Included Paper", abstract="", added_date=datetime(2026, 1, 1), paths=["2026/survey/topic-a"]),
        CorpusPaper(title="Ignored Paper", abstract="", added_date=datetime(2026, 1, 2), paths=["2026/ignore/topic-b"]),
    ]
    filtered = executor.filter_corpus(corpus)
    assert [p.title for p in filtered] == ["Included Paper"]


def test_filter_corpus_no_filters_returns_all():
    executor = _make_executor()
    corpus = [
        CorpusPaper(title="Paper A", abstract="", added_date=datetime(2026, 1, 1), paths=["foo"]),
        CorpusPaper(title="Paper B", abstract="", added_date=datetime(2026, 1, 2), paths=["bar"]),
    ]
    filtered = executor.filter_corpus(corpus)
    assert filtered == corpus


# ---------------------------------------------------------------------------
# fetch_zotero_corpus
# ---------------------------------------------------------------------------


def test_fetch_zotero_corpus(config, monkeypatch):
    from tests.canned_responses import make_stub_zotero_client

    stub_zot = make_stub_zotero_client()
    monkeypatch.setattr("zotero_arxiv_daily.executor.zotero.Zotero", lambda *a, **kw: stub_zot)

    executor = Executor.__new__(Executor)
    executor.config = config
    corpus = executor.fetch_zotero_corpus()

    assert len(corpus) == 2
    assert corpus[0].title == "Stub Paper 1"
    assert "survey/topic-a" in corpus[0].paths[0]


def test_fetch_zotero_corpus_paper_with_zero_collections(config, monkeypatch):
    from tests.canned_responses import make_stub_zotero_client

    items = [
        {
            "data": {
                "title": "No Collection Paper",
                "abstractNote": "Abstract.",
                "dateAdded": "2026-03-01T00:00:00Z",
                "collections": [],
            }
        }
    ]
    stub_zot = make_stub_zotero_client(items=items)
    monkeypatch.setattr("zotero_arxiv_daily.executor.zotero.Zotero", lambda *a, **kw: stub_zot)

    executor = Executor.__new__(Executor)
    executor.config = config
    corpus = executor.fetch_zotero_corpus()

    assert len(corpus) == 1
    assert corpus[0].paths == []


# ---------------------------------------------------------------------------
# E2E: Executor.run()
# ---------------------------------------------------------------------------


def test_run_end_to_end(config, monkeypatch):
    """Full pipeline: Zotero fetch -> filter -> retrieve -> rerank -> TLDR -> email."""
    import smtplib

    from omegaconf import open_dict

    from tests.canned_responses import (
        make_sample_corpus,
        make_sample_paper,
        make_stub_openai_client,
        make_stub_smtp,
        make_stub_zotero_client,
    )

    # Config: source=["arxiv"], reranker="api", send_empty=false
    with open_dict(config):
        config.executor.source = ["arxiv"]
        config.executor.reranker = "api"
        config.executor.send_empty = False

    # 1. Stub pyzotero
    stub_zot = make_stub_zotero_client()
    monkeypatch.setattr("zotero_arxiv_daily.executor.zotero.Zotero", lambda *a, **kw: stub_zot)

    # 2. Stub OpenAI (for reranker + TLDR/affiliations)
    stub_client = make_stub_openai_client()
    monkeypatch.setattr("zotero_arxiv_daily.executor.OpenAI", lambda **kw: stub_client)
    monkeypatch.setattr("zotero_arxiv_daily.reranker.api.OpenAI", lambda **kw: stub_client)
    retrieved = [
        make_sample_paper(title="E2E Paper 1", score=None),
        make_sample_paper(title="E2E Paper 2", score=None),
    ]

    # Import to register the arxiv retriever
    import zotero_arxiv_daily.retriever.arxiv_retriever  # noqa: F401

    from zotero_arxiv_daily.retriever.base import registered_retrievers

    monkeypatch.setattr(
        registered_retrievers["arxiv"],
        "retrieve_papers",
        lambda self: retrieved,
    )

    # 4. Stub SMTP
    sent = []
    monkeypatch.setattr(smtplib, "SMTP", make_stub_smtp(sent))

    # 5. Stub sleep (reranker/retriever)
    monkeypatch.setattr("zotero_arxiv_daily.retriever.base.sleep", lambda _: None)

    # 6. Run
    executor = Executor(config)
    executor.run()

    # Assertions
    assert len(sent) == 1, "Email should have been sent"
    _, _, email_body = sent[0]
    assert "text/html" in email_body


def test_run_no_papers_send_empty_false(config, monkeypatch):
    """When no papers are found and send_empty=false, no email is sent."""
    import smtplib

    from omegaconf import open_dict

    from tests.canned_responses import make_stub_openai_client, make_stub_smtp, make_stub_zotero_client

    with open_dict(config):
        config.executor.source = ["arxiv"]
        config.executor.reranker = "api"
        config.executor.send_empty = False

    stub_zot = make_stub_zotero_client()
    monkeypatch.setattr("zotero_arxiv_daily.executor.zotero.Zotero", lambda *a, **kw: stub_zot)

    stub_client = make_stub_openai_client()
    monkeypatch.setattr("zotero_arxiv_daily.executor.OpenAI", lambda **kw: stub_client)
    monkeypatch.setattr("zotero_arxiv_daily.reranker.api.OpenAI", lambda **kw: stub_client)

    import zotero_arxiv_daily.retriever.arxiv_retriever  # noqa: F401

    from zotero_arxiv_daily.retriever.base import registered_retrievers

    monkeypatch.setattr(registered_retrievers["arxiv"], "retrieve_papers", lambda self: [])

    sent = []
    monkeypatch.setattr(smtplib, "SMTP", make_stub_smtp(sent))
    monkeypatch.setattr("zotero_arxiv_daily.retriever.base.sleep", lambda _: None)

    executor = Executor(config)
    executor.run()

    assert len(sent) == 0, "No email should be sent when no papers and send_empty=false"


def test_run_no_papers_send_empty_true(config, monkeypatch):
    """When no papers are found and send_empty=true, empty email is sent."""
    import smtplib

    from omegaconf import open_dict

    from tests.canned_responses import make_stub_openai_client, make_stub_smtp, make_stub_zotero_client

    with open_dict(config):
        config.executor.source = ["arxiv"]
        config.executor.reranker = "api"
        config.executor.send_empty = True

    stub_zot = make_stub_zotero_client()
    monkeypatch.setattr("zotero_arxiv_daily.executor.zotero.Zotero", lambda *a, **kw: stub_zot)

    stub_client = make_stub_openai_client()
    monkeypatch.setattr("zotero_arxiv_daily.executor.OpenAI", lambda **kw: stub_client)
    monkeypatch.setattr("zotero_arxiv_daily.reranker.api.OpenAI", lambda **kw: stub_client)

    import zotero_arxiv_daily.retriever.arxiv_retriever  # noqa: F401

    from zotero_arxiv_daily.retriever.base import registered_retrievers

    monkeypatch.setattr(registered_retrievers["arxiv"], "retrieve_papers", lambda self: [])

    sent = []
    monkeypatch.setattr(smtplib, "SMTP", make_stub_smtp(sent))
    monkeypatch.setattr("zotero_arxiv_daily.retriever.base.sleep", lambda _: None)

    executor = Executor(config)
    executor.run()

    assert len(sent) == 1, "Email should be sent even with no papers when send_empty=true"
    _, _, body = sent[0]
    assert "text/html" in body


def test_tldr_breaker_trips_after_consecutive_failures():
    # AC-31：6 篇全部失败时只调用 3 次，其余直接按降级处理
    from zotero_arxiv_daily.executor import generate_tldrs_with_breaker
    from tests.canned_responses import make_sample_paper

    papers = [make_sample_paper(score=7.0) for _ in range(6)]
    calls = []

    def failing(p):
        calls.append(p)
        p.tldr_failed = True
        p.tldr = p.abstract

    skipped = generate_tldrs_with_breaker(papers, failing, 60, threshold=3)
    assert len(calls) == 3
    assert skipped == 3
    assert all(p.tldr for p in papers)


def test_tldr_breaker_resets_after_success():
    # 成功一次就把连续失败计数清零，不能因为零星失败就熔断
    from zotero_arxiv_daily.executor import generate_tldrs_with_breaker
    from tests.canned_responses import make_sample_paper

    papers = [make_sample_paper(score=7.0) for _ in range(6)]
    outcomes = [True, True, False, True, True, True]
    calls = []

    def flaky(p):
        calls.append(p)
        p.tldr_failed = outcomes[len(calls) - 1]
        p.tldr = p.abstract if p.tldr_failed else "ok"

    skipped = generate_tldrs_with_breaker(papers, flaky, 60, threshold=3)
    assert len(calls) == 6
    assert skipped == 0


def test_model_rotation_on_quota_error():
    # AC-33：主模型额度耗尽时自动换下一个模型
    from types import SimpleNamespace

    from zotero_arxiv_daily.executor import ModelRotatingClient

    seen = []

    class _Completions:
        def create(self, **kwargs):
            seen.append(kwargs["model"])
            if kwargs["model"] == "primary":
                raise RuntimeError("429 quota exceeded")
            return f"ok:{kwargs['model']}"

    base = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    client = ModelRotatingClient(base, "primary", ["backup1", "backup2"])
    assert client.chat.completions.create(messages=[]) == "ok:backup1"
    assert seen == ["primary", "backup1"]


def test_model_rotation_does_not_switch_on_other_errors():
    # 非额度错误不轮换：换模型只会放大请求量
    from types import SimpleNamespace

    from zotero_arxiv_daily.executor import ModelRotatingClient

    seen = []

    class _Completions:
        def create(self, **kwargs):
            seen.append(kwargs["model"])
            raise RuntimeError("500 server error")

    base = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    client = ModelRotatingClient(base, "primary", ["backup1"])
    with pytest.raises(RuntimeError):
        client.chat.completions.create(messages=[])
    assert seen == ["primary"]


def test_fetch_sources_runs_in_parallel_and_isolates_failures(config):
    # AC-34：来源并发抓取；单来源异常只影响自己
    import time as _time

    ex = Executor(config)

    class _Slow:
        def retrieve_papers(self):
            _time.sleep(0.5)
            return ["paper-a"]

    class _Boom:
        def retrieve_papers(self):
            raise RuntimeError("boom")

    ex.retrievers = {"slow": _Slow(), "boom": _Boom()}
    started = _time.monotonic()
    papers, counts = ex._fetch_sources()
    elapsed = _time.monotonic() - started

    assert counts == {"slow": 1, "boom": 0}
    assert papers == ["paper-a"]
    assert elapsed < 0.8, elapsed



def test_prerank_cap_prefers_topic_matches(config):
    # AC-37：命中主题的优先保留，稳定顺序
    from zotero_arxiv_daily.executor import Executor
    from zotero_arxiv_daily.protocol import Paper

    from omegaconf import open_dict

    ex = Executor(config)
    with open_dict(config.executor):
        config.executor.topic_keywords = {"生物制药": ["mRNA", "vaccine"]}

    def mk(title, abstract):
        return Paper(source="test", title=title, authors=[], abstract=abstract, url="u")

    papers = [
        mk("无关一", "nothing relevant"),
        mk("mRNA 研究", "about mRNA vaccine"),
        mk("无关二", "also nothing"),
        mk("疫苗论文", "vaccine and therapy"),
    ]
    capped = ex._prerank_cap(papers, 3)
    assert len(capped) == 3
    assert [p.title for p in capped] == ["mRNA 研究", "疫苗论文", "无关一"]


def test_feedback_adjusts_quotas(config):
    # AC-39：净支持度差距 ≥2 时挪 1 个名额，最低保底 1
    from zotero_arxiv_daily.executor import Executor
    from zotero_arxiv_daily.protocol import Paper

    ex = Executor(config)
    topics = ["生物制药", "微生物", "小球藻与微藻", "合成生物学", "微生物与生化药学", "生物学"]
    from omegaconf import open_dict

    with open_dict(config.executor):
        config.executor.max_paper_num = 18

    papers = []
    for topic in topics:
        for i in range(4):
            papers.append(Paper(source="t", title=f"{topic}-{i}", authors=[],
                                abstract="a", url="u", topic=topic))

    scores = {"生物制药": 3, "生物学": -1}
    selected = ex._select(papers, topics, scores)
    counts = {}
    for p in selected:
        counts[p.topic] = counts.get(p.topic, 0) + 1

    assert len(selected) == 18
    assert counts["生物制药"] == 4
    assert counts["生物学"] == 2
    assert counts["微生物"] == 3


def test_retrievers_match_source_config(config):
    # AC-44：只按 executor.source 实例化检索器；core 不在列表里就不出现
    from zotero_arxiv_daily.executor import Executor

    ex = Executor(config)
    assert set(ex.retrievers.keys()) == set(config.executor.source)
    assert "core" not in ex.retrievers
