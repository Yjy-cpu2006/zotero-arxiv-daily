"""Tests for retriever._concurrency: 检索式并发（FR-35）。"""

import time

from zotero_arxiv_daily.retriever._concurrency import run_queries


def test_run_queries_preserves_order_and_runs_concurrently():
    # AC-35：结果顺序与任务顺序一致，总耗时≈最慢任务而非累加
    tasks = [("t1", "q1"), ("t2", "q2"), ("t3", "q3")]

    def fetch_one(task):
        time.sleep(0.3)
        return [task[1]]

    started = time.monotonic()
    results = run_queries(tasks, fetch_one, workers=3)
    elapsed = time.monotonic() - started

    assert results == [("t1", ["q1"]), ("t2", ["q2"]), ("t3", ["q3"])]
    assert elapsed < 0.6, elapsed


def test_run_queries_empty():
    assert run_queries([], lambda task: []) == []
