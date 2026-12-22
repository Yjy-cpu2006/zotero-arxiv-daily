from datetime import date, datetime, timedelta
import ipaddress
import socket
from urllib.parse import urlparse

import requests
from .base import BaseRetriever, register_retriever
from ._state import load_seen, keys_for
from ..protocol import Paper
from loguru import logger
from typing import Any
from time import sleep

# 按日期区间取最近若干天，而不是只取「最新一天」：
# 定时任务在 00:18~00:51 UTC 跑，此时当天基本没有新帖子，只取最新一天会得到空结果。
DEFAULT_LOOKBACK_DAYS = 5
# 单个来源的候选上限：再多也没有意义，排序名额有限，只会拖慢运行
MAX_PER_SOURCE = 150


def valid_url(url: str) -> str:
    """只允许 http/https，且主机必须解析到公网地址；防止拼接出的地址被引向内网。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Unsupported URL: {url!r}")
    for info in socket.getaddrinfo(parsed.hostname, None):
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f"Refusing non-public host: {parsed.hostname}")
    return url


@register_retriever("biorxiv")
class BiorxivRetriever(BaseRetriever):
    server = "biorxiv"

    def __init__(self, config):
        super().__init__(config)
        if self.retriever_config.category is None:
            raise ValueError(f"category must be specified for {self.name}")

    def _window(self) -> tuple[date, date]:
        days = int(self.retriever_config.get("days", DEFAULT_LOOKBACK_DAYS))
        today = date.today()
        return today - timedelta(days=days), today

    def _fetch_pages(self, start: date, end: date) -> list[dict[str, Any]]:
        """按日期区间翻页取全部记录，用接口返回的 cursor 前进，避免自己算偏移量出错。"""
        base = f"https://api.biorxiv.org/details/{self.server}/{start}/{end}"
        collection: list[dict[str, Any]] = []
        cursor: Any = 0
        used: set[str] = set()
        for _ in range(60):
            url = valid_url(f"{base}/{cursor}")
            result = None
            for attempt in range(5):
                try:
                    response = requests.get(url, timeout=(10, 60))
                    response.raise_for_status()
                    result = response.json()
                    break
                except Exception as exc:
                    if attempt == 4:
                        raise
                    logger.warning(f"Failed to retrieve {self.server} papers: {exc}. Retry in 10s.")
                    sleep(10)
            page = (result or {}).get("collection") or []
            if not page:
                if not collection:
                    logger.warning(f"No {self.server} paper found. API message: {(result or {}).get('messages')}")
                break
            collection.extend(page)
            if len(collection) >= MAX_PER_SOURCE:
                break
            messages = (result or {}).get("messages") or [{}]
            next_cursor = messages[0].get("cursor")
            if next_cursor in (None, "", "0") or str(next_cursor) in used:
                break
            used.add(str(next_cursor))
            cursor = next_cursor
        return collection

    def _retrieve_raw_papers(self) -> list[dict[str, Any]]:
        start, end = self._window()
        collection = self._fetch_pages(start, end)
        categories = [c.lower() for c in self.retriever_config.category]
        collection = [c for c in collection if c.get("category") in categories]
        # 同一 DOI 只留最新版本
        by_doi: dict[str, dict[str, Any]] = {}
        for item in collection:
            by_doi[item.get("doi", "")] = item
        collection = sorted(by_doi.values(), key=lambda c: c.get("date", ""), reverse=True)
        # 跨运行去重：已经推送过的论文不再出现
        seen = load_seen()
        fresh = [
            c for c in collection
            if not any(k in seen for k in keys_for(c.get("doi"), c.get("title")))
        ]
        dropped = len(collection) - len(fresh)
        if dropped:
            logger.info(f"Skipped {dropped} {self.server} papers already sent in the last days")
        collection = fresh[:MAX_PER_SOURCE]
        if self.config.executor.debug:
            collection = collection[:10]
        return collection

    def convert_to_paper(self, raw_paper: dict[str, Any]) -> Paper | None:
        title = raw_paper["title"]
        authors = [a.strip() for a in raw_paper["authors"].split(";")]
        abstract = raw_paper["abstract"]
        pdf_url = f"https://www.{self.server}.org/content/{raw_paper['doi']}v{raw_paper['version']}.full.pdf"
        full_text = None  # biorxiv forbids scraping its pdf
        return Paper(
            source=self.name,
            title=title,
            authors=authors,
            abstract=abstract,
            url=f"https://doi.org/{raw_paper['doi']}",
            pdf_url=pdf_url,
            full_text=full_text,
        )
