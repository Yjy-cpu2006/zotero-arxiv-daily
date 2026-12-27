"""Tests for zotero_arxiv_daily.construct_email: render_email, get_stars, get_block_html."""

from zotero_arxiv_daily.construct_email import render_email, get_stars, get_block_html, get_empty_html
from tests.canned_responses import make_sample_paper


def test_render_email_with_papers():
    papers = [make_sample_paper(score=7.5, tldr="A great paper.", affiliations=["MIT"])]
    html = render_email(papers)
    assert "Sample Paper Title" in html
    assert "A great paper." in html
    assert "MIT" in html


def test_render_email_empty_list():
    html = render_email([])
    assert "No Papers Today" in html


def test_render_email_author_truncation():
    authors = [f"Author {i}" for i in range(10)]
    paper = make_sample_paper(authors=authors, score=7.0, tldr="ok")
    html = render_email([paper])
    assert "Author 0" in html
    assert "Author 1" in html
    assert "Author 2" in html
    assert "..." in html
    assert "Author 8" in html
    assert "Author 9" in html
    # Middle authors should be truncated
    assert "Author 5" not in html


def test_render_email_affiliation_truncation():
    affiliations = [f"Uni {i}" for i in range(8)]
    paper = make_sample_paper(affiliations=affiliations, score=7.0, tldr="ok")
    html = render_email([paper])
    assert "Uni 0" in html
    assert "Uni 4" in html
    assert "..." in html
    assert "Uni 7" not in html


def test_render_email_no_affiliations():
    paper = make_sample_paper(affiliations=None, score=7.0, tldr="ok")
    html = render_email([paper])
    assert "Unknown Affiliation" in html


def test_get_stars_low_score():
    assert get_stars(5.0) == ""
    assert get_stars(6.0) == ""


def test_get_stars_high_score():
    stars = get_stars(8.0)
    assert stars.count("full-star") == 5


def test_get_stars_mid_score():
    stars = get_stars(7.0)
    assert "star" in stars
    assert stars.count("full-star") + stars.count("half-star") > 0


def test_get_block_html_contains_all_fields():
    html = get_block_html("Title", "Auth", "3.5", "Summary", "http://pdf.url", "MIT")
    assert "Title" in html
    assert "Auth" in html
    assert "3.5" in html
    assert "Summary" in html
    assert "http://pdf.url" in html
    assert "MIT" in html


def test_get_empty_html():
    html = get_empty_html()
    assert "No Papers Today" in html


def test_render_email_has_zotero_save_link():
    # AC-28：每篇论文应带「存入 Zotero」入口，参数为论文落地页（urlencode 后）
    paper = make_sample_paper(score=7.0, tldr="ok")
    html = render_email([paper])
    assert "存入 Zotero" in html
    assert "https://www.zotero.org/save?url=https%3A%2F%2Farxiv.org%2Fabs%2F2026.00001" in html


def test_render_email_warns_when_tldr_degraded():
    # AC-29：降级比例达到阈值时，邮件头部必须出现警示条
    papers = [make_sample_paper(score=7.0, tldr="ok") for _ in range(3)]
    html = render_email(papers, tldr_stats={"degraded": 2, "total": 3, "warn": True})
    assert "摘要生成异常" in html
    assert "2/3" in html


def test_render_email_no_warning_below_threshold():
    papers = [make_sample_paper(score=7.0, tldr="ok")]
    html = render_email(papers, tldr_stats={"degraded": 0, "total": 3, "warn": False})
    assert "摘要生成异常" not in html


def test_render_email_has_feedback_buttons():
    # AC-38：每张卡片有 👍/👎，指向预填 Issue
    paper = make_sample_paper(score=7.0, tldr="ok")
    html = render_email([paper])
    assert "issues/new?title=" in html
    assert "%F0%9F%91%8D" in html  # 👍
    assert "%F0%9F%91%8E" in html  # 👎


def test_render_email_has_stats_footer():
    # AC-41：邮件底部有运行统计
    paper = make_sample_paper(score=7.0, tldr="ok")
    html = render_email(
        [paper],
        stats={"fetched": 494, "reranked": 240, "selected": 18, "seconds": 350},
    )
    assert "抓取 494" in html
    assert "精选 240" in html
    assert "入选 18" in html
    assert "6 分钟" in html
