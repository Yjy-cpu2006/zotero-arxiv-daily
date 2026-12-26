"""期刊论文来源：Europe PMC。

上游只覆盖 arXiv / bioRxiv / medRxiv / chemRxiv 四个预印本平台，期刊上的新文章完全看不到。
Europe PMC 收录生物医药类期刊、不需要密钥，这里按主题检索最近出版的期刊文章，交给同一套 reranker 排序。

去重策略：按出版日向前查若干天，再只保留「单个 UTC 收录日」的记录（firstIndexDate）。
每日任务固定在 22:00 UTC 运行，取「运行日减一天」这一整天的收录，相邻两次运行的收录日不同，不会重复推送。
"""
from datetime import date, timedelta

import re
import socket
import ipaddress
from urllib.parse import urlparse

import requests
from loguru import logger

from .base import BaseRetriever, register_retriever
from ._concurrency import run_queries
from ._state import load_seen, mark_seen
from ..protocol import Paper

EUROPE_PMC_API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
USER_AGENT = "zotero-arxiv-daily (https://github.com/TideDra/zotero-arxiv-daily)"
REQUEST_TIMEOUT = (10, 90)
PAGE_SIZE = 50
# 每条检索式最多翻几页（Europe PMC 用 cursorMark 翻页，不占额外配额）
MAX_PAGES = 3
# 向前查多少天的出版记录；收录通常滞后出版 1～3 天
PUBLICATION_LOOKBACK_DAYS = 10
# 调试模式下取最近几天的收录，保证有样本
DEBUG_INDEX_DAYS = 7
# 正式运行取近几天的收录日；重复由 .state 去重清单挡掉
INDEX_DAYS = 3

TAG_PATTERN = re.compile(r"<[^>]+>")


def valid_url(url: str) -> str:
    """只允许 http/https，且主机必须解析到公网地址。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Unsupported URL: {url!r}")
    for info in socket.getaddrinfo(parsed.hostname, None):
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f"Refusing non-public host: {parsed.hostname}")
    return url


def _clean(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(TAG_PATTERN.sub(" ", text).split())


def _rebuild_abstract(raw: dict) -> str:
    return _clean(raw.get("abstractText"))


def _pick_pdf_url(raw: dict) -> str | None:
    for item in (raw.get("fullTextUrlList") or {}).get("fullTextUrl", []) or []:
        if item.get("documentStyle") == "pdf" and item.get("url"):
            return item["url"]
    return None


@register_retriever("journal")
class JournalRetriever(BaseRetriever):
    def __init__(self, config):
        super().__init__(config)
        # 主题块：[{topic: 主题名, queries: [检索式]}]，程序按主题给论文打标签
        topic_blocks = self.retriever_config.get("topics", None)
        if not topic_blocks:
            raise ValueError("topics must be specified for journal, e.g. [{topic: '生物制药', queries: ['TITLE_ABS:\"drug delivery\"']}]")
        self.topic_blocks = [(str(block.get("topic", "")), list(block.get("queries") or [])) for block in topic_blocks]
        if not any(queries for _, queries in self.topic_blocks):
            raise ValueError("topics must contain at least one query")

    def _index_window(self) -> tuple[date, date]:
        today = date.today()
        if self.config.executor.debug:
            return today - timedelta(days=DEBUG_INDEX_DAYS), today - timedelta(days=1)
        # 放宽到近 3 天的收录日：晚收录的论文不再被漏掉，重复由 .state 去重清单挡掉
        return today - timedelta(days=INDEX_DAYS), today - timedelta(days=1)

    def _retrieve_raw_papers(self) -> list[dict]:
        today = date.today()
        window_start, window_end = self._index_window()
        publish_from = today - timedelta(days=PUBLICATION_LOOKBACK_DAYS)
        already_sent = load_seen()
        window_start_s, window_end_s = window_start.isoformat(), window_end.isoformat()

        # FR-35：检索式之间互不依赖，并发执行；同一条检索式的分页依赖 cursorMark，保持串行
        tasks = [(topic, query) for topic, queries in self.topic_blocks for query in queries]

        def _fetch(task: tuple[str, str]) -> list[dict]:
            _topic, query = task
            full_query = (
                f"({query}) AND SRC:med "
                f"AND FIRST_PDATE:[{publish_from.isoformat()} TO {today.isoformat()}]"
            )
            items: list[dict] = []
            cursor = "*"
            for page in range(1, MAX_PAGES + 1):
                try:
                    response = requests.get(
                        valid_url(EUROPE_PMC_API),
                        params={
                            "query": full_query,
                            "format": "json",
                            "pageSize": PAGE_SIZE,
                            "resultType": "core",
                            "cursorMark": cursor,
                        },
                        headers={"User-Agent": USER_AGENT},
                        timeout=REQUEST_TIMEOUT,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    results = payload.get("resultList", {}).get("result", []) or []
                except Exception as exc:
                    logger.warning(f"Europe PMC query failed ({query}, page {page}): {exc}")
                    break
                logger.info(f"Journal query '{query}' page {page} returned {len(results)} results")
                items.extend(results)
                in_window = sum(
                    1
                    for item in results
                    if window_start_s <= (item.get("firstIndexDate") or "")[:10] <= window_end_s
                )
                next_cursor = payload.get("nextCursorMark")
                # 整页都不在窗口内说明已按收录时间翻过界，不必继续翻页
                if len(results) < PAGE_SIZE or not next_cursor or next_cursor == cursor or in_window == 0:
                    break
                cursor = next_cursor
            return items

        fetched = run_queries(tasks, _fetch)

        # 合并与去重放在线程外串行做：seen_ids / already_sent 是共享状态
        seen_ids: set[str] = set()
        skipped = 0
        raw_papers: list[dict] = []
        for topic, results in fetched:
            for item in results:
                item_id = str(item.get("id") or item.get("doi") or "")
                if not item_id or item_id in seen_ids:
                    continue
                index_date = (item.get("firstIndexDate") or "")[:10]
                if not (window_start_s <= index_date <= window_end_s):
                    continue
                if item_id in already_sent:
                    skipped += 1
                    continue
                item["_topic"] = topic
                seen_ids.add(item_id)
                raw_papers.append(item)
        if skipped:
            logger.info(f"Skipped {skipped} already-sent journal papers")
        if self.config.executor.debug:
            raw_papers = raw_papers[:10]
        return raw_papers

    def convert_to_paper(self, raw_paper: dict) -> Paper | None:
        title = _clean(raw_paper.get("title"))
        abstract = _rebuild_abstract(raw_paper)
        # 没有摘要的条目无法参与相似度排序
        if not title or not abstract:
            return None
        doi = (raw_paper.get("doi") or "").strip()
        authors = [a.strip() for a in (raw_paper.get("authorString") or "").rstrip(".").split(",") if a.strip()]
        # url 始终是 DOI 落地页，用于跨来源按 DOI 去重；pdf_url 有开放 PDF 就指向 PDF，否则也指向落地页
        if doi:
            landing = f"https://doi.org/{doi}"
        else:
            landing = f"https://europepmc.org/article/MED/{raw_paper.get('pmid') or raw_paper.get('id')}"
        pdf_url = _pick_pdf_url(raw_paper) or landing
        journal = ((raw_paper.get("journalInfo") or {}).get("journal") or {}).get("title") or ""
        return Paper(
            source=self.name,
            title=title,
            authors=authors,
            abstract=abstract,
            url=landing,
            pdf_url=pdf_url,
            full_text=None,
            venue=journal,
            topic=raw_paper.get("_topic") or None,
        )
