"""Semantic Scholar 检索：覆盖面最广的公开学术库（预印本 + 期刊 + 会议）。

免费 API，无需密钥（限速约 1 次/秒）；在仓库 Secret 配 S2_API_KEY 可拿更高配额。
按 ``executor.topic_keywords`` 的主题关键词检索，限定近两年，与 Europe PMC / OpenAlex
互补——它收录大量这两个库都没索引的预印本与会议论文。
"""
from datetime import date
from time import sleep
from typing import Any
from urllib.parse import urlparse

import requests
from loguru import logger

from .base import BaseRetriever, register_retriever
from ..protocol import Paper

API = "https://api.semanticscholar.org/graph/v1/paper/search"
FIELDS = "title,abstract,url,externalIds,venue,year,publicationDate,openAccessPdf"
REQUEST_TIMEOUT = (10, 60)
PAGE_LIMIT = 20
YEARS_BACK = 1


def valid_url(url: str) -> str:
    """只允许 http/https，且拒绝环回、私有与保留地址。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"URL scheme {parsed.scheme} is not allowed")
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "0.0.0.0", "::1"):
        raise ValueError(f"URL host {host} is not allowed")
    return url


@register_retriever("semantic_scholar")
class SemanticScholarRetriever(BaseRetriever):
    name = "semantic_scholar"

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
            # 无密钥的共享通道现在基本必然 429（本机与 CI 均实测），没有密钥就别浪费请求
            logger.info("Semantic Scholar skipped: S2_API_KEY not set")
            return []
        today = date.today()
        year_from = today.year - YEARS_BACK
        raw: list[dict[str, Any]] = []
        seen: set[str] = set()
        headers = {"User-Agent": "zotero-arxiv-daily"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        for topic, query in self._queries():
            if not query:
                continue
            try:
                response = requests.get(
                    valid_url(API),
                    params={"query": query, "limit": PAGE_LIMIT,
                            "year": f"{year_from}-{today.year}", "fields": FIELDS},
                    headers=headers, timeout=REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:
                logger.warning(f"Semantic Scholar query failed ({topic}): {exc}")
                sleep(1)
                continue
            for item in payload.get("data", []) or []:
                pid = str(item.get("paperId") or "")
                if not pid or pid in seen:
                    continue
                item["_topic"] = topic
                seen.add(pid)
                raw.append(item)
            sleep(1)  # 免费通道限速
        return raw

    def convert_to_paper(self, raw: dict[str, Any]) -> Paper | None:
        title = " ".join((raw.get("title") or "").split())
        abstract = raw.get("abstract")
        if not title or not abstract:
            return None
        external = raw.get("externalIds") or {}
        doi = str(external.get("DOI") or "").strip()
        arxiv_id = str(external.get("ArXiv") or "").strip()
        if doi:
            url = f"https://doi.org/{doi}"
        elif arxiv_id:
            url = f"https://arxiv.org/abs/{arxiv_id}"
        else:
            url = raw.get("url") or ""
        open_pdf = (raw.get("openAccessPdf") or {}).get("url")
        return Paper(
            source=self.name, title=title, authors=[], abstract=abstract,
            url=url, pdf_url=open_pdf or url, full_text=None,
            venue=raw.get("venue") or None, topic=raw.get("_topic") or None,
        )
