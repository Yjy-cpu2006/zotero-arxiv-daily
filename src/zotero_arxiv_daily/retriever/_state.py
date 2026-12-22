"""跨运行去重清单。

工作流里用 actions/cache 把 `.state/` 目录在两次运行之间保留下来（见 .github/workflows/*.yml）。
期刊来源把推送过的论文编号记进这里：第二天再跑时跳过它们，这样既能把收录窗口放宽到几天
（解决晚收录被漏掉的问题），又不会重复推送同一篇论文。

清单是纯文本，一行一条：`编号<TAB>记录日期`，只保留最近 14 天，避免无限增长。
"""
import os
import re
from datetime import date, timedelta
from pathlib import Path

from loguru import logger

KEEP_DAYS = 14
STATE_FILE = Path(os.environ.get("SEEN_STATE_FILE", ".state/seen_ids.txt"))


def _fresh(line: str, cutoff: str) -> bool:
    parts = line.split("\t")
    return len(parts) == 2 and parts[1] >= cutoff


def load_seen() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    seen: set[str] = set()
    for line in STATE_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        if _fresh(line, cutoff):
            seen.add(line.split("\t")[0])
    logger.info(f"Loaded {len(seen)} already-sent paper ids from {STATE_FILE}")
    return seen


def mark_seen(ids) -> None:
    if not ids:
        return
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    kept: dict[str, str] = {}
    if STATE_FILE.exists():
        for line in STATE_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            if _fresh(line, cutoff):
                paper_id, day = line.split("\t")
                kept[paper_id] = day
    today = date.today().isoformat()
    for paper_id in ids:
        kept[str(paper_id)] = today
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text("".join(f"{k}\t{v}\n" for k, v in kept.items()), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except OSError as exc:
        # 缓存目录不可写时不影响本次运行，只是下次会重复推送
        logger.warning(f"Failed to persist seen ids to {STATE_FILE}: {exc}")


# ---- 2026-12-22 追加：统一的论文标识、以及「只标记真正推送过的论文」 ----
DOI_KEY_PATTERN = re.compile(r"10\.\d{4,9}/\S+")
_TITLE_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def keys_for(doi: str | None = None, title: str | None = None, extra: str | None = None) -> list[str]:
    """一篇论文的标识集合：DOI、规范化标题、（可选）平台编号。

    各来源能拿到的字段不同，用「任一命中即视为同一篇」，避免不同平台写法差异导致漏去重。
    """
    keys: list[str] = []
    d = (doi or "").strip().lower()
    d = d.removeprefix("https://doi.org/").removeprefix("http://doi.org/")
    if d:
        keys.append("doi:" + d)
    t = _TITLE_NON_ALNUM.sub(" ", (title or "").lower()).strip()
    if t:
        keys.append("title:" + t)
    if extra:
        keys.append("id:" + str(extra))
    return keys


def doi_of(url: str | None) -> str | None:
    match = DOI_KEY_PATTERN.search(url or "")
    return match.group(0).rstrip(".") if match else None


def mark_pushed(papers) -> None:
    """记录本次真正进入邮件的论文，避免明天重复推送。"""
    keys: list[str] = []
    for paper in papers:
        doi = doi_of(getattr(paper, "url", None)) or doi_of(getattr(paper, "pdf_url", None))
        keys.extend(keys_for(doi, getattr(paper, "title", None)))
    mark_seen(keys)
