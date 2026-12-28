"""CORE 检索：聚合期刊与机构库的开放获取论文，免费 API（需在 core.ac.uk 申请 key）。

默认不激活：`executor.source` 不含 core。给密钥（Secret CORE_API_KEY → 配置
``core.api_key``）并把 core 加入 ``executor.source`` 后才抓取；没有密钥时不实例化，
避免每天出现「本次无新论文」的噪声告警。
"""
from datetime import date
from time import sleep
from typing import Any
from urllib.parse import urlparse

import requests
from loguru import logger

from .base import BaseRetriever, register_retriever
from ..protocol import Paper

API = "https://api.core.ac.uk/v3/search/works"
REQUEST_TIMEOUT = (10, 60)
PAGE_LIMIT = 20
YEARS_BACK = 1


def valid_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"URL scheme {parsed.scheme} is not allowed")
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "0.0.0.0", "::1"):
        raise ValueError(f"URL host {host} is not allowed")
    return url


@register_retriever("core")
class CoreRetriever(BaseRetriever):
    name = "core"

    def __init__(self, config):
        self.config = config
        self.retriever_config = getattr(config.source, self.name)
        self.api_key = str(self.retriever_config.get("api_key", "") or "")

    def _queries(self) -> list[tuple[str, str]]:
        keywords = self.config.executor.get("topic_keywords", {}) or {}
        return [(topic, " OR ".join(str(k) for k in (kws or [])))
                for topic, kws in keywords.items()]

    def _retrieve_raw_papers(self) -> list[dict[str, Any]]:
        if not self.api_key:
            logger.info("CORE skipped: CORE_API_KEY not set")
            return []
        year_from = date.today().year - YEARS_BACK
        raw: list[dict[str, Any]] = []
        seen: set[str] = set()
        headers = {"User-Agent": "zotero-arxiv-daily",
                   "Authorization": f"Bearer {self.api_key}"}
        for topic, query in self._queries():
            if not query:
                continue
            try:
                response = requests.get(
                    valid_url(API), params={"q": query, "limit": PAGE_LIMIT},
                    headers=headers, timeout=REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:
                logger.warning(f"CORE query failed ({topic}): {exc}")
                sleep(1)
                continue
            for item in payload.get("results", []) or []:
                key = str(item.get("id") or item.get("doi") or "")
                if not key or key in seen:
                    continue
                year = item.get("yearPublished")
                if year and int(year) < year_from:
                    continue
                item["_topic"] = topic
                seen.add(key)
                raw.append(item)
            sleep(1)
        return raw

    def convert_to_paper(self, raw: dict[str, Any]) -> Paper | None:
        title = " ".join((raw.get("title") or "").split())
        abstract = raw.get("abstract")
        if not title or not abstract:
            return None
        doi = str(raw.get("doi") or "").strip()
        url = f"https://doi.org/{doi}" if doi else ""
        return Paper(
            source=self.name, title=title, authors=[], abstract=abstract,
            url=url, pdf_url=raw.get("downloadUrl") or url, full_text=None,
            venue=raw.get("publisherName") or None, topic=raw.get("_topic") or None,
        )
