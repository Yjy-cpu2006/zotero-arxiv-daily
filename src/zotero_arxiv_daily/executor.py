from loguru import logger
from pyzotero import zotero
from omegaconf import DictConfig, ListConfig
from .utils import glob_match
from .retriever import get_retriever_cls
from .protocol import CorpusPaper
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timedelta
from .reranker import get_reranker_cls
from .construct_email import render_email
from .utils import send_email
from openai import OpenAI
from tqdm import tqdm
from .protocol import Paper
from .retriever._state import mark_pushed
import re


DOI_PATTERN = re.compile(r"10\.\d{4,9}/\S+")
TITLE_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _has_direct_pdf(paper: Paper) -> bool:
    return bool(paper.pdf_url) and not paper.pdf_url.startswith("https://doi.org/")


def _dedupe_keys(paper: Paper) -> list[str]:
    """同一篇论文的两种身份：DOI（优先取落地页）与规范化标题。"""
    doi = ""
    for candidate in (paper.url, paper.pdf_url):
        m = DOI_PATTERN.search(candidate or "")
        if m:
            doi = m.group(0).lower().rstrip(".")
            break
    title = TITLE_NON_ALNUM.sub(" ", (paper.title or "").lower()).strip()
    keys = []
    if doi:
        keys.append("doi:" + doi)
    if title:
        keys.append("title:" + title)
    return keys


def dedupe_papers(papers: list[Paper]) -> list[Paper]:
    """多个来源会返回同一篇论文：按 DOI 或标题去重，优先保留带 PDF 直链的那条。

    一篇论文可能同时有 DOI 和标题两个键，另一个来源的同篇论文可能只命中其中一个，
    所以任一键已存在就算重复，并把新论文登记到它的全部键上，保证链式也能对上。
    """
    by_key: dict[str, Paper] = {}
    first_key: dict[int, str] = {}
    for paper in papers:
        keys = _dedupe_keys(paper)
        hit = next((by_key[k] for k in keys if k in by_key), None)
        if hit is None:
            if not keys:
                keys = [f"none:{id(paper)}"]
            for k in keys:
                by_key[k] = paper
            first_key[id(paper)] = keys[0]
            continue
        if _has_direct_pdf(paper) and not _has_direct_pdf(hit):
            # 用新条目替换旧条目在所有键上的登记
            for k, v in list(by_key.items()):
                if v is hit:
                    by_key[k] = paper
            for k in keys:
                by_key[k] = paper
            first_key[id(paper)] = first_key.pop(id(hit), keys[0])
    seen: set[int] = set()
    result: list[Paper] = []
    for paper in by_key.values():
        if id(paper) not in seen:
            seen.add(id(paper))
            result.append(paper)
    return result


"""按固定主题分配论文的排序逻辑。

用户固定六个主题：生物制药、微生物、小球藻与微藻、合成生物学、微生物与生化药学、生物学。
推荐不再按 Zotero 库的向量相似度（粗信号，且库里大部分是每日雷达自己的输出，会自我强化），
改为：期刊论文按命中的主题、每个主题最多 N 篇依次排列；预印本（无主题标签）排在之后，填满剩余名额。
"""

CATEGORY_THEME_MAP = {}


def order_by_topic(papers: list, topic_order: list, max_paper_num: int) -> list:
    if not topic_order:
        return papers[:max_paper_num]
    per_topic = max(1, max_paper_num // max(1, len(topic_order)))
    by_topic: dict[str, list] = {t: [] for t in topic_order}
    others: list = []
    for paper in papers:
        bucket = by_topic.get(getattr(paper, "topic", None) or "")
        if bucket is None:
            others.append(paper)
        else:
            bucket.append(paper)
    ordered: list = []
    for topic in topic_order:
        ordered.extend(by_topic[topic][:per_topic])
    # 期刊某主题当天候选不足时，剩余名额由预印本（及其他主题超额）补齐；期刊超额的最后进
    ordered.extend(others)
    for topic in topic_order:
        ordered.extend(by_topic[topic][per_topic:])
    return ordered[:max_paper_num]



def normalize_path_patterns(patterns: list[str] | ListConfig | None, config_key: str) -> list[str] | None:
    if patterns is None:
        return None

    if not isinstance(patterns, (list, ListConfig)):
        raise TypeError(
            f"config.zotero.{config_key} must be a list of glob patterns or null, "
            'for example ["2026/survey/**"]. Single strings are not supported.'
        )

    if any(not isinstance(pattern, str) for pattern in patterns):
        raise TypeError(f"config.zotero.{config_key} must contain only glob pattern strings.")

    return list(patterns)


def assign_topics(papers: list[Paper], keyword_map) -> list[Paper]:
    """给没有主题标签的论文（预印本等）按关键词打标签。

    期刊来源自己带主题；预印本没有，若不补，主题配额就只剩期刊论文，
    六个方向里往往只有一两个能分到名额。关键词取标题+摘要，先匹配者优先。
    """
    rules = [
        (str(topic), [str(k).lower() for k in (keys or []) if str(k).strip()])
        for topic, keys in (keyword_map or {}).items()
    ]
    if not rules:
        return papers
    tagged = 0
    for paper in papers:
        if getattr(paper, "topic", None):
            continue
        text = f"{paper.title or ''} {paper.abstract or ''}".lower()
        for topic, keywords in rules:
            if any(keyword in text for keyword in keywords):
                paper.topic = topic
                tagged += 1
                break
    if tagged:
        logger.info(f"Assigned topics to {tagged} untagged papers by keywords")
    return papers


_TLDR_BREAKER_THRESHOLD = 3


def generate_tldrs_with_breaker(papers, generate_one, budget_seconds,
                                threshold=_TLDR_BREAKER_THRESHOLD) -> int:
    """按时间预算生成摘要；连续失败达到阈值即熔断，剩余论文保留原文摘要。

    模型额度耗尽时每次调用要重试 4 次（约 65 秒），逐篇硬跑既浪费时间又可能顶到工作流
    上限。熔断只影响摘要生成，不影响选文与发信；被跳过的篇数计入降级比例，由邮件头部
    警示条暴露（FR-29）。返回被跳过的篇数。
    """
    deadline = time.monotonic() + budget_seconds
    skipped = 0
    failures = 0
    tripped = False
    for p in tqdm(papers):
        if tripped or time.monotonic() > deadline:
            skipped += 1
            p.tldr = p.tldr or p.abstract
            continue
        generate_one(p)
        if getattr(p, "tldr_failed", False):
            failures += 1
            if failures >= threshold:
                tripped = True
                logger.warning(
                    f"TLDR breaker tripped after {failures} consecutive failures; "
                    "remaining papers keep their English abstract"
                )
        else:
            failures = 0
    return skipped


class ModelRotatingClient:
    """额度耗尽时按顺序换模型（同平台各模型额度独立，实测可互补）。

    只对「quota」类错误轮换：限流、网络错误在 protocol 层已有重试，这里换模型只会放大
    请求量。`responses` 接口保持原样透传，不参与轮换（当前配置走 chat_completion）。
    """

    def __init__(self, client, primary_model: str, fallback_models: list[str]):
        from types import SimpleNamespace

        self._client = client
        self._models = [primary_model] + [
            m for m in fallback_models if m and m != primary_model
        ]
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.responses = getattr(client, "responses", None)

    def _create(self, **kwargs):
        last_error = None
        for model in self._models:
            kwargs["model"] = model
            try:
                return self._client.chat.completions.create(**kwargs)
            except Exception as exc:
                if "quota" not in str(exc).lower():
                    raise
                last_error = exc
                logger.warning(f"Model {model} quota exhausted; rotating to the next one")
        raise last_error


class Executor:
    def __init__(self, config:DictConfig):
        self.config = config
        self.include_path_patterns = normalize_path_patterns(config.zotero.include_path, "include_path")
        self.ignore_path_patterns = normalize_path_patterns(config.zotero.ignore_path, "ignore_path")
        self.retrievers = {
            source: get_retriever_cls(source)(config) for source in config.executor.source
        }
        self.openai_client = OpenAI(api_key=config.llm.api.key, base_url=config.llm.api.base_url)
        # 各模型额度独立：主模型报 quota 时按 fallback_models 顺序换一个继续
        fallback_models = [str(m) for m in (config.llm.get("fallback_models", []) or [])]
        primary_model = str(config.llm.get("generation_kwargs", {}).get("model", ""))
        if fallback_models and primary_model:
            self.openai_client = ModelRotatingClient(
                self.openai_client, primary_model, fallback_models
            )
        self._reranker = None

    @property
    def reranker(self):
        if self._reranker is None:
            self._reranker = get_reranker_cls(self.config.executor.reranker)(self.config)
        return self._reranker
    def fetch_zotero_corpus(self) -> list[CorpusPaper]:
        logger.info("Fetching zotero corpus")
        zot = zotero.Zotero(self.config.zotero.user_id, 'user', self.config.zotero.api_key)
        collections = zot.everything(zot.collections())
        collections = {c['key']:c for c in collections}
        corpus = zot.everything(zot.items(itemType='conferencePaper || journalArticle || preprint'))
        corpus = [c for c in corpus if c['data']['abstractNote'] != '']
        def get_collection_path(col_key:str) -> str:
            if p := collections[col_key]['data']['parentCollection']:
                return get_collection_path(p) + '/' + collections[col_key]['data']['name']
            else:
                return collections[col_key]['data']['name']
        for c in corpus:
            paths = [get_collection_path(col) for col in c['data']['collections']]
            c['paths'] = paths
        logger.info(f"Fetched {len(corpus)} zotero papers")
        return [CorpusPaper(
            title=c['data']['title'],
            abstract=c['data']['abstractNote'],
            added_date=datetime.strptime(c['data']['dateAdded'], '%Y-%m-%dT%H:%M:%SZ'),
            paths=c['paths']
        ) for c in corpus]
    
    def filter_corpus(self, corpus:list[CorpusPaper]) -> list[CorpusPaper]:
        if self.include_path_patterns:
            logger.info(f"Selecting zotero papers matching include_path: {self.include_path_patterns}")
            corpus = [
                c for c in corpus
                if any(
                    glob_match(path, pattern)
                    for path in c.paths
                    for pattern in self.include_path_patterns
                )
            ]
        if self.ignore_path_patterns:
            logger.info(f"Excluding zotero papers matching ignore_path: {self.ignore_path_patterns}")
            corpus = [
                c for c in corpus
                if not any(
                    glob_match(path, pattern)
                    for path in c.paths
                    for pattern in self.ignore_path_patterns
                )
            ]
        if self.include_path_patterns or self.ignore_path_patterns:
            samples = random.sample(corpus, min(5, len(corpus)))
            samples = '\n'.join([c.title + ' - ' + '\n'.join(c.paths) for c in samples])
            logger.info(f"Selected {len(corpus)} zotero papers:\n{samples}\n...")
        return corpus

    
    def _prerank_cap(self, papers: list[Paper], cap: int) -> list[Paper]:
        """重排序前按主题关键词预筛，控制 CPU 嵌入量。

        嵌入很慢（CPU 上每篇约 2 秒），而最终只选 18 篇；把候选压到 cap 篇，
        命中主题的优先保留（稳定排序，同组内保持原顺序）。cap<=0 时不做任何事。
        """
        if cap <= 0 or len(papers) <= cap:
            return papers
        keywords = self.config.executor.get('topic_keywords', {}) or {}
        all_kw = [str(k).lower() for kws in keywords.values() for k in (kws or [])]

        def _hit(p: Paper) -> bool:
            text = f"{p.title} {p.abstract}".lower()
            return any(k in text for k in all_kw)

        scored = [(1 if _hit(p) else 0, p) for p in papers]
        scored.sort(key=lambda item: item[0], reverse=True)  # 稳定：命中优先
        return [p for _, p in scored[:cap]]

    def _rank(self, papers: list[Paper], corpus: list[CorpusPaper]) -> list[Paper]:
        """按与 Zotero 库的相似度打分并降序返回。

        排序器（要下载嵌入模型）不可用时退回原顺序，绝不让它拖垮整次运行。
        """
        if not papers:
            return []
        try:
            ranked = self.reranker.rerank(list(papers), corpus)
            logger.info("Reranked papers by library similarity")
            return ranked
        except Exception as exc:
            logger.warning(f"Reranker unavailable, keeping source order: {exc}")
            return list(papers)

    def _load_feedback(self) -> dict[str, int]:
        """读取反馈汇总（.state/feedback.json）；不存在或损坏时静默返回空。"""
        path = Path(".state/feedback.json")
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {str(k): int(v) for k, v in (data.get("topics") or {}).items()}
        except Exception as exc:
            logger.warning(f"Feedback state ignored: {exc}")
            return {}

    def _select(self, papers: list[Paper], topic_order: list[str],
                scores: dict[str, int] | None = None) -> list[Paper]:
        """先按主题配额各取 N 篇（保证六个方向都有），再按相似度补齐。

        没有主题标签的来源（预印本）排在主题之后补齐剩余名额；
        主题内、补齐段内部都保持传入顺序（即相似度降序）。
        `scores` 是反馈净支持度：最高与最低差距 ≥2 时挪 1 个名额，最低保底 1 个。
        """
        limit = int(self.config.executor.max_paper_num)
        if not topic_order:
            return papers[:limit]
        per_topic = max(1, limit // max(1, len(topic_order)))
        quotas = {topic: per_topic for topic in topic_order}
        if scores:
            best = max(topic_order, key=lambda t: scores.get(t, 0))
            worst = min(topic_order, key=lambda t: scores.get(t, 0))
            if scores.get(best, 0) - scores.get(worst, 0) >= 2 and quotas[worst] > 1:
                quotas[best] += 1
                quotas[worst] -= 1
                logger.info(f"Feedback adjusted quotas: {best} +1, {worst} -1")
        by_topic: dict[str, list[Paper]] = {t: [] for t in topic_order}
        others: list[Paper] = []
        for paper in papers:
            bucket = by_topic.get(getattr(paper, "topic", None) or "")
            if bucket is None:
                others.append(paper)
            else:
                bucket.append(paper)
        selected: list[Paper] = []
        for topic in topic_order:
            selected.extend(by_topic[topic][:quotas[topic]])
        selected.extend(others)
        for topic in topic_order:
            selected.extend(by_topic[topic][quotas[topic]:])
        return selected[:limit]

    def _weight_topics_by_recent_corpus(self, topic_order: list[str], corpus: list[CorpusPaper]) -> list[str]:
        """按最近 30 天新加入 Zotero 的文献，重排主题顺序。

        只用已取回的语料，不额外请求 Zotero。默认关闭（`executor.dynamic_topic_weight`），
        因为固定顺序能保证六个方向都有名额，动态排序会让近期热点挤占其他方向。
        """
        keywords = self.config.executor.get("topic_keywords", {}) or {}
        if not keywords:
            return topic_order
        cutoff = datetime.utcnow() - timedelta(days=30)
        counts = {topic: 0 for topic in topic_order}
        for paper in corpus:
            if paper.added_date < cutoff:
                continue
            text = f"{paper.title} {paper.abstract}".lower()
            for topic, kws in keywords.items():
                if topic in counts and any(str(k).lower() in text for k in (kws or [])):
                    counts[topic] += 1
                    break
        if not any(counts.values()):
            return topic_order
        reordered = sorted(topic_order, key=lambda t: counts[t], reverse=True)
        logger.info(
            "Dynamic topic order by recent library additions: "
            + ", ".join(f"{t}:{counts[t]}" for t in reordered)
        )
        return reordered

    def _fetch_sources(self) -> tuple[list[Paper], dict[str, int]]:
        """并发抓取所有来源：来源之间互不依赖，串行时最慢的来源会阻塞其余全部。

        单个来源崩溃仍然只影响自己（计数记 0）；结果按来源配置顺序汇总，日志稳定可读。
        """

        def _one(item):
            source, retriever = item
            try:
                return source, retriever.retrieve_papers()
            except Exception as exc:
                # 单个来源崩溃不再拖垮整次运行，其他来源照常出邮件
                logger.error(f"Retriever {source} failed and was skipped: {exc}")
                return source, []

        workers = int(self.config.executor.get("fetch_workers", 0) or 0)
        workers = workers or min(6, max(1, len(self.retrievers)))
        logger.info(f"Fetching {len(self.retrievers)} sources with {workers} workers")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_one, self.retrievers.items()))

        all_papers: list[Paper] = []
        source_counts: dict[str, int] = {}
        for source, papers in results:
            source_counts[source] = len(papers)
            if not papers:
                logger.warning(f"No {source} papers found this run")
                continue
            logger.info(f"Retrieved {len(papers)} {source} papers")
            all_papers.extend(papers)
        return all_papers, source_counts

    def run(self):
        corpus = self.fetch_zotero_corpus()
        corpus = self.filter_corpus(corpus)
        if len(corpus) == 0:
            logger.error(f"No zotero papers found. Please check your zotero settings:\n{self.config.zotero}")
            return
        started = time.monotonic()
        all_papers, source_counts = self._fetch_sources()
        before = len(all_papers)
        all_papers = dedupe_papers(all_papers)
        if len(all_papers) < before:
            logger.info(f"Removed {before - len(all_papers)} duplicate papers across sources")
        all_papers = assign_topics(all_papers, self.config.executor.get('topic_keywords', {}) or {})
        logger.info(f"Total {len(all_papers)} papers retrieved; per source: {source_counts}")
        total_fetched = len(all_papers)
        # 重排序前按主题预筛候选：CPU 嵌入很慢，最终只选 18 篇，候选量没必要全量
        cap = int(self.config.executor.get('reranker_max_candidates', 0) or 0)
        if cap:
            before_cap = len(all_papers)
            all_papers = self._prerank_cap(all_papers, cap)
            if len(all_papers) < before_cap:
                logger.info(f"Pre-filtered {before_cap} -> {len(all_papers)} candidates before reranking")
        reranked = len(all_papers)
        if not all_papers and not self.config.executor.send_empty:
            logger.info("No new papers found. No email will be sent.")
            return
        ranked_papers = self._rank(all_papers, corpus)
        topic_order = list(self.config.executor.get('topic_order', []) or [])
        if not topic_order:
            # 没写 topic_order 时，主题顺序自动沿用 journal 主题的书写顺序，不用维护两处
            topic_order = [str(b.get('topic', ''))
                           for b in self.config.source.get('journal', {}).get('topics', [])
                           if str(b.get('topic', ''))]
        if topic_order and bool(self.config.executor.get('dynamic_topic_weight', False)):
            topic_order = self._weight_topics_by_recent_corpus(topic_order, corpus)
        if topic_order:
            logger.info(f'Using fixed topic order: {topic_order}')
        feedback_scores = (
            self._load_feedback()
            if bool(self.config.executor.get("feedback_boost", False))
            else {}
        )
        selected = self._select(ranked_papers, topic_order, feedback_scores)
        logger.info(f"Selected {len(selected)} papers for the email")
        logger.info(
            "Selected papers (topic:score): "
            + ", ".join(
                f"{(getattr(p, 'topic', None) or '-')}:{p.score:.1f}" if p.score is not None else f"{(getattr(p, 'topic', None) or '-')}:-"
                for p in selected
            )
        )
        logger.info("Generating TLDR and affiliations...")
        # 时间预算：无上限时，限流会把一次运行拖成一两个小时；到点后剩余论文保留英文原文摘要
        budget = int(self.config.executor.get("tldr_time_budget_seconds", 900))
        breaker = int(self.config.executor.get("tldr_breaker_threshold", 3))

        # 机构提取每篇要多一次模型调用；额度紧张时关掉可省一半消耗（邮件显示 Unknown Affiliation）
        want_affiliations = bool(self.config.executor.get("generate_affiliations", True))

        def _generate_one(p):
            p.generate_tldr(self.openai_client, self.config.llm)
            # 摘要都失败了就别再为机构提取再烧一轮重试：同一套限流，必然一起失败
            if want_affiliations and not getattr(p, "tldr_failed", False):
                p.generate_affiliations(self.openai_client, self.config.llm)

        skipped = generate_tldrs_with_breaker(selected, _generate_one, budget, breaker)
        if skipped:
            logger.warning(
                f"TLDR generation stopped early (budget/breaker); "
                f"{skipped} papers kept their English abstract"
            )
        # FR-29：整批摘要降级（额度耗尽、Key 失效）不会让主流程报错，必须在邮件里主动亮出来
        degraded = skipped + sum(1 for p in selected if getattr(p, "tldr_failed", False))
        total = len(selected)
        warn_ratio = float(self.config.executor.get("tldr_failure_warn_ratio", 0.5))
        tldr_stats = {
            "degraded": degraded,
            "total": total,
            "warn": total > 0 and degraded / total >= warn_ratio,
        }
        if tldr_stats["warn"]:
            logger.warning(
                f"TLDR degraded for {degraded}/{total} papers (>= {warn_ratio:.0%})"
            )
        # 发信之后再记已推送编号：只标记真正进入邮件的论文，落选的论文明天还有机会
        mark_pushed(selected)
        logger.info("Sending email...")
        stats = {
            "fetched": total_fetched,
            "reranked": reranked,
            "selected": len(selected),
            "seconds": int(time.monotonic() - started),
        }
        email_content = render_email(
            selected, source_counts=source_counts, tldr_stats=tldr_stats, stats=stats
        )
        send_email(self.config, email_content)
        logger.info("Email sent successfully")
