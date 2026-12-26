"""OpenAlex 期刊论文来源。

与 Europe PMC 并行，用来补上生物医学之外的期刊（工程、环境、农业、化工等）。
OpenAlex 的下载体验更好：大部分记录带开放获取的 PDF 直链。

免费账号的限制：不能按收录日期筛选或排序（那是付费的「每日同步」），只能按出版日期。
去重做法：按出版日向前查若干天、每条检索式取最近出版的 200 条，再在本地只保留
「单个 UTC 收录日」（created_date）的记录。每日任务固定 22:00 UTC 运行，
取「运行日减一天」这一天的收录，相邻两次运行不会重复。
"""
import os
import re
import socket
import ipaddress
from datetime import date, timedelta
from urllib.parse import urlparse

import requests
from loguru import logger

from .base import BaseRetriever, register_retriever
from ._concurrency import run_queries
from ._state import load_seen, mark_seen
from ..protocol import Paper

OPENALEX_API = "https://api.openalex.org/works"
USER_AGENT = "zotero-arxiv-daily (https://github.com/TideDra/zotero-arxiv-daily)"
REQUEST_TIMEOUT = (10, 90)
PER_PAGE = 200
# 向前查多少天的出版记录：出版日越近，越可能落在取回的 200 条之内
PUBLICATION_LOOKBACK_DAYS = 10
# 调试模式下取最近几天的收录，保证有样本
DEBUG_INDEX_DAYS = 7
# 正式运行取近几天的收录日；重复由 .state 去重清单挡掉
INDEX_DAYS = 3
# 每条检索式最多翻几页
MAX_PAGES = 2

NON_ALNUM = re.compile(r"[^a-z0-9]+")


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


def rebuild_abstract(inverted: dict | None) -> str:
    """OpenAlex 把摘要存成「词 → 位置列表」的倒排结构，这里还原成正文。"""
    if not inverted:
        return ""
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted.items():
        for idx in idxs or []:
            positions.append((int(idx), word))
    positions.sort()
    return " ".join(word for _, word in positions)


def pick_pdf_url(raw: dict) -> str | None:
    best = raw.get("best_oa_location") or {}
    if best.get("pdf_url"):
        return best["pdf_url"]
    oa = raw.get("open_access") or {}
    if oa.get("oa_url"):
        return oa["oa_url"]
    return None


@register_retriever("openalex")
class OpenAlexRetriever(BaseRetriever):
    def __init__(self, config):
        super().__init__(config)
        # 主题块：[{topic: 主题名, queries: [检索式]}]，程序按主题给论文打标签
        topic_blocks = self.retriever_config.get("topics", None)
        if not topic_blocks:
            raise ValueError("topics must be specified for openalex, e.g. [{topic: '生物制药', queries: ['monoclonal antibody']}]")
        self.topic_blocks = [(str(block.get("topic", "")), list(block.get("queries") or [])) for block in topic_blocks]
        if not any(queries for _, queries in self.topic_blocks):
            raise ValueError("topics must contain at least one query")
        self.api_key = os.environ.get("OPENALEX_API_KEY", "")
        if not self.api_key:
            raise ValueError(
                "OPENALEX_API_KEY is not set. Add it to the workflow env from Secrets."
            )

    def _index_window(self) -> tuple[date, date]:
        today = date.today()
        if self.config.executor.debug:
            return today - timedelta(days=DEBUG_INDEX_DAYS), today - timedelta(days=1)
        return today - timedelta(days=INDEX_DAYS), today - timedelta(days=1)

    def _retrieve_raw_papers(self) -> list[dict]:
        today = date.today()
        window_start, window_end = self._index_window()
        publish_from = today - timedelta(days=PUBLICATION_LOOKBACK_DAYS)
        already_sent = load_seen()
        window_start_s, window_end_s = window_start.isoformat(), window_end.isoformat()

        # FR-35：检索式之间互不依赖，并发执行；同一条检索式的分页依赖 next_cursor，保持串行
        tasks = [(topic, query) for topic, queries in self.topic_blocks for query in queries]

        def _fetch(task: tuple[str, str]) -> list[dict]:
            _topic, query = task
            items: list[dict] = []
            cursor = "*"
            for page in range(1, MAX_PAGES + 1):
                params = {
                    "search": query,
                    # type:article 已排除预印本（OpenAlex 把预印本单独归为 preprint）
                    "filter": f"type:article,from_publication_date:{publish_from.isoformat()}",
                    "sort": "publication_date:desc",
                    "per_page": PER_PAGE,
                    "select": (
                        "id,doi,title,created_date,publication_date,"
                        "primary_location,open_access,best_oa_location,"
                        "abstract_inverted_index,authorships"
                    ),
                    "api_key": self.api_key,
                }
                if cursor != "*":
                    params["cursor"] = cursor
                try:
                    response = requests.get(
                        valid_url(OPENALEX_API),
                        params=params,
                        headers={"User-Agent": USER_AGENT},
                        timeout=REQUEST_TIMEOUT,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    results = payload.get("results", []) or []
                except Exception as exc:
                    logger.warning(f"OpenAlex query failed ({query}, page {page}): {exc}")
                    break
                logger.info(f"OpenAlex query '{query}' page {page} returned {len(results)} results")
                items.extend(results)
                in_window = sum(
                    1
                    for item in results
                    if window_start_s <= (item.get("created_date") or "")[:10] <= window_end_s
                )
                next_cursor = (payload.get("meta") or {}).get("next_cursor")
                if len(results) < PER_PAGE or not next_cursor or next_cursor == cursor or in_window == 0:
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
                created = (item.get("created_date") or "")[:10]
                if not (window_start_s <= created <= window_end_s):
                    continue
                if item_id in already_sent:
                    skipped += 1
                    continue
                item["_topic"] = topic
                seen_ids.add(item_id)
                raw_papers.append(item)
        if skipped:
            logger.info(f"Skipped {skipped} already-sent OpenAlex papers")
        if self.config.executor.debug:
            raw_papers = raw_papers[:10]
        return raw_papers

    def convert_to_paper(self, raw_paper: dict) -> Paper | None:
        title = " ".join((raw_paper.get("title") or "").split())
        abstract = rebuild_abstract(raw_paper.get("abstract_inverted_index"))
        # 没有摘要的条目无法参与相似度排序
        if not title or not abstract:
            return None
        doi = (raw_paper.get("doi") or "").removeprefix("https://doi.org/").strip()
        landing = f"https://doi.org/{doi}" if doi else (raw_paper.get("id") or "")
        pdf_url = pick_pdf_url(raw_paper) or landing
        authors = [
            (a.get("author") or {}).get("display_name")
            for a in (raw_paper.get("authorships") or [])
        ]
        authors = [a for a in authors if a]
        venue = ((raw_paper.get("primary_location") or {}).get("source") or {}).get("display_name") or ""
        return Paper(
            # 与 Europe PMC 同属期刊论文，邮件里统一显示为 journal
            source="journal",
            title=title,
            authors=authors,
            abstract=abstract,
            url=landing,
            pdf_url=pdf_url,
            full_text=None,
            venue=venue,
            topic=raw_paper.get("_topic") or None,
        )
