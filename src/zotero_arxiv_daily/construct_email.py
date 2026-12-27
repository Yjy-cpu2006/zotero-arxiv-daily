from .protocol import Paper
import math


from urllib.parse import quote

framework = """
<!DOCTYPE HTML>
<html>
<head>
  <style>
    .star-wrapper {
      font-size: 1.3em; /* 调整星星大小 */
      line-height: 1; /* 确保垂直对齐 */
      display: inline-flex;
      align-items: center; /* 保持对齐 */
    }
    .half-star {
      display: inline-block;
      width: 0.5em; /* 半颗星的宽度 */
      overflow: hidden;
      white-space: nowrap;
      vertical-align: middle;
    }
    .full-star {
      vertical-align: middle;
    }
  </style>
</head>
<body>

<div>
    __CONTENT__
</div>

<br><br>
<div>
To unsubscribe, remove your email in your Github Action setting.
</div>

</body>
</html>
"""

def get_empty_html():
  block_template = """
  <table border="0" cellpadding="0" cellspacing="0" width="100%" style="font-family: Arial, sans-serif; border: 1px solid #ddd; border-radius: 8px; padding: 16px; background-color: #f9f9f9;">
  <tr>
    <td style="font-size: 20px; font-weight: bold; color: #333;">
        No Papers Today. Take a Rest!
    </td>
  </tr>
  </table>
  """
  return block_template

def get_block_html(title:str, authors:str, rate:str, tldr:str, pdf_url:str, affiliations:str=None, venue:str=None, source:str=None, pdf_label:str='PDF', save_url:str=None, feedback_buttons:str=''):
    block_template = """
    <table border="0" cellpadding="0" cellspacing="0" width="100%" style="font-family: Arial, sans-serif; border: 1px solid #ddd; border-radius: 8px; padding: 16px; background-color: #f9f9f9;">
    <tr>
        <td style="font-size: 20px; font-weight: bold; color: #333;">
            {title}
        </td>
    </tr>
    <tr>
        <td style="font-size: 14px; color: #666; padding: 8px 0;">
            {authors}
            <br>
            <i>{affiliations}</i>
        </td>
    </tr>
    <tr>
        <td style="font-size: 14px; color: #666; padding: 4px 0;">
            <strong>Journal:</strong> {venue} &nbsp;|&nbsp; <strong>Source:</strong> {source}
        </td>
    </tr>
    <tr>
        <td style="font-size: 14px; color: #333; padding: 8px 0;">
            <strong>Relevance:</strong> {rate}
        </td>
    </tr>
    <tr>
        <td style="font-size: 14px; color: #333; padding: 8px 0;">
            <strong>TLDR:</strong> {tldr}
        </td>
    </tr>

    <tr>
        <td style="padding: 8px 0;">
            <a href="{pdf_url}" style="display: inline-block; text-decoration: none; font-size: 14px; font-weight: bold; color: #fff; background-color: #d9534f; padding: 8px 16px; border-radius: 4px;">{pdf_label}</a>{save_button}{feedback_buttons}
        </td>
    </tr>
</table>
"""
    save_button = ""
    if save_url:
        # zotero.org/save 是官方「保存到 Zotero」入口，浏览器装了 Connector 即一键入库，
        # 没装时会引导安装，比 zotero:// 自定义协议在各种邮件客户端里更可靠。
        save_button = (
            '<a href="https://www.zotero.org/save?url=' + quote(save_url, safe="") + '" '
            'style="display: inline-block; text-decoration: none; font-size: 14px; '
            'font-weight: bold; color: #fff; background-color: #2f6f9f; padding: 8px 16px; '
            'border-radius: 4px; margin-left: 8px;">存入 Zotero</a>'
        )
    return block_template.format(title=title, authors=authors,rate=rate, tldr=tldr, pdf_url=pdf_url, affiliations=affiliations, venue=venue or '-', source=source or '-', pdf_label=pdf_label, save_button=save_button, feedback_buttons=feedback_buttons)

def get_stars(score:float):
    full_star = '<span class="full-star">⭐</span>'
    half_star = '<span class="half-star">⭐</span>'
    low = 6
    high = 8
    if score <= low:
        return ''
    elif score >= high:
        return full_star * 5
    else:
        interval = (high-low) / 10
        star_num = math.ceil((score-low) / interval)
        full_star_num = int(star_num/2)
        half_star_num = star_num - full_star_num * 2
        return '<div class="star-wrapper">'+full_star * full_star_num + half_star * half_star_num + '</div>'


SOURCE_LABELS = {
    "journal": "Europe PMC 期刊",
    "openalex": "OpenAlex 期刊",
    "biorxiv": "bioRxiv",
    "medrxiv": "medRxiv",
    "chemrxiv": "chemRxiv",
    "arxiv": "arXiv",
}
SOURCE_ORDER = ["journal", "openalex", "biorxiv", "medrxiv", "chemrxiv", "arxiv"]


def get_header_html(source_counts: dict[str, int] | None, date_label: str) -> str:
    """邮件顶部一行：日期 + 各来源抓到多少篇；为 0 的来源显式点名，避免静默失效看不出来。"""
    if not source_counts:
        return ""
    counts = " · ".join(
        f"{SOURCE_LABELS.get(name, name)} {source_counts.get(name, 0)}"
        for name in SOURCE_ORDER
        if name in source_counts
    )
    empty = [
        SOURCE_LABELS.get(name, name)
        for name in SOURCE_ORDER
        if name in source_counts and not source_counts.get(name)
    ]
    note = ""
    if empty:
        note = (
            '<br><span style="color:#b45309">本次无新论文：'
            + "、".join(empty)
            + "（可能是平台当天没有更新，或任务在整点运行遇到发布间隙）</span>"
        )
    return (
        '<div style="font-family:Arial,sans-serif;font-size:14px;color:#333;padding:4px 0 16px">'
        f"<b>{date_label}</b> ｜ {counts}{note}</div>"
    )


def get_topic_header_html(topic: str, count: int) -> str:
    """主题分组标题。"""
    return (
        '<div style="font-family:Arial,sans-serif;font-size:17px;font-weight:bold;'
        "color:#1f3a68;padding:20px 0 8px;margin-bottom:10px;"
        f'border-bottom:2px solid #e4e9f0">{topic}'
        f'<span style="font-size:13px;font-weight:normal;color:#6b7c93">（{count} 篇）</span></div>'
    )


def get_tldr_warning_html(stats: dict) -> str:
    """摘要整批降级时的头部警示：不打扰正常日子，模型坏了要让用户当场看见。"""
    degraded = stats.get("degraded", 0)
    total = stats.get("total", 0)
    return (
        '<div style="font-family:Arial,sans-serif;font-size:14px;color:#7c2d12;'
        'background:#fef3c7;border:1px solid #f59e0b;border-radius:6px;'
        'padding:10px 12px;margin:0 0 16px">'
        f"<b>摘要生成异常：{degraded}/{total} 篇未能生成中文摘要</b>，已回退为英文原文摘要。"
        "多为模型接口限流或额度异常；连续出现请检查 API Key、Base 地址与套餐额度。"
        "</div>"
    )


FEEDBACK_REPO = "Yjy-cpu2006/zotero-arXiv-Daily"


def _feedback_url(verdict: str, p: Paper) -> str:
    """预填一条反馈 Issue：标题以「符号 主题 论文标题」开头，汇总脚本按此格式解析。"""
    from urllib.parse import quote as _q

    topic = getattr(p, "topic", None) or "未分类"
    title = f"{verdict} {topic} {p.title}"[:180]
    body = f"{verdict} 反馈\n\n主题：{topic}\n论文：{p.title}\n链接：{p.url}\n来源：{p.source}\n"
    return f"https://github.com/{FEEDBACK_REPO}/issues/new?title={_q(title)}&body={_q(body)}"


def _feedback_buttons_html(p: Paper) -> str:
    style = (
        "display:inline-block;text-decoration:none;font-size:13px;"
        "padding:6px 10px;border-radius:4px;margin-left:8px;"
    )
    return "".join(
        f'<a href="{_feedback_url(mark, p)}" style="{style}color:#fff;background:{color}">'
        f"{mark} {label}</a>"
        for mark, label, color in (("👍", "有用", "#2e7d32"), ("👎", "不相关", "#6b7280"))
    )


def _render_card(p: Paper) -> str:
    # rate = get_stars(p.score)
    rate = round(p.score, 1) if p.score is not None else "Unknown"
    author_list = [a for a in p.authors]
    num_authors = len(author_list)
    if num_authors <= 5:
        authors = ", ".join(author_list)
    else:
        authors = ", ".join(author_list[:3] + ["..."] + author_list[-2:])
    if p.affiliations is not None:
        affiliations = p.affiliations[:5]
        affiliations = ", ".join(affiliations)
        if len(p.affiliations) > 5:
            affiliations += ", ..."
    else:
        affiliations = "Unknown Affiliation"
    # 指向 DOI 页面的链接没有可直接下载的 PDF，按钮文字如实说明
    pdf_label = "PDF" if p.pdf_url and not p.pdf_url.startswith("https://doi.org/") else "论文页面（无开放获取 PDF）"
    return get_block_html(
        p.title, authors, rate, p.tldr, p.pdf_url, affiliations,
        venue=p.venue, source=p.source, pdf_label=pdf_label,
        save_url=p.url or p.pdf_url,
        feedback_buttons=_feedback_buttons_html(p),
    )


def get_footer_html(stats: dict) -> str:
    """邮件底部一行运行统计：抓取 → 精选 → 入选，加耗时。"""
    seconds = int(stats.get("seconds", 0) or 0)
    minutes = seconds / 60
    duration = f"{minutes:.0f} 分钟" if minutes >= 1 else f"{seconds} 秒"
    return (
        '<div style="font-family:Arial,sans-serif;font-size:12px;color:#8494a8;'
        'padding:16px 0 4px;border-top:1px solid #e4e9f0;margin-top:16px">'
        f"抓取 {stats.get('fetched', 0)} → 精选 {stats.get('reranked', 0)} → 入选 "
        f"{stats.get('selected', 0)} · 耗时 {duration}"
        "</div>"
    )


def render_email(
    papers: list[Paper],
    source_counts: dict[str, int] | None = None,
    tldr_stats: dict | None = None,
    stats: dict | None = None,
) -> str:
    from datetime import datetime, timezone, timedelta

    date_label = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    parts = [get_header_html(source_counts, date_label)]
    if tldr_stats and tldr_stats.get("warn"):
        parts.append(get_tldr_warning_html(tldr_stats))
    if stats:
        parts.append(get_footer_html(stats))
    if len(papers) == 0:
        return framework.replace("__CONTENT__", "".join(parts) + get_empty_html())

    # 按主题分组显示（论文已按主题排好序，这里只插入分组标题，不改变顺序）
    groups: list[tuple[str, list[Paper]]] = []
    index: dict[str, int] = {}
    for paper in papers:
        topic = getattr(paper, "topic", None) or ""
        if topic not in index:
            index[topic] = len(groups)
            groups.append((topic, []))
        groups[index[topic]][1].append(paper)

    for topic, group in groups:
        if topic:
            parts.append(get_topic_header_html(topic, len(group)))
        parts.extend(_render_card(paper) for paper in group)

    return framework.replace("__CONTENT__", "".join(parts))
