"""跨运行去重清单。

工作流里用 actions/cache 把 `.state/` 目录在两次运行之间保留下来（见 .github/workflows/*.yml）。
期刊来源把推送过的论文编号记进这里：第二天再跑时跳过它们，这样既能把收录窗口放宽到几天
（解决晚收录被漏掉的问题），又不会重复推送同一篇论文。

清单是纯文本，一行一条：`编号<TAB>记录日期`，只保留最近 14 天，避免无限增长。
"""
import os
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
