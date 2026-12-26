"""检索器内部的并发工具（FR-35）。

Europe PMC 与 OpenAlex 都是「多条检索式 × 分页」的串行循环，一条慢检索式就能把整次
运行拖到工作流上限。检索式之间互不依赖，可以并发；同一条检索式的分页依赖 cursorMark，
必须保持串行。
"""
from concurrent.futures import ThreadPoolExecutor

QUERY_WORKERS = 6


def run_queries(tasks, fetch_one, workers: int = QUERY_WORKERS):
    """并发执行 (topic, query) 任务，按任务顺序返回 [(topic, items), ...]。

    fetch_one 只负责抓取，不得修改共享状态；合并、去重由调用方在线程外串行完成。
    """
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(tasks)))) as pool:
        return list(pool.map(lambda task: (task[0], fetch_one(task)), tasks))
