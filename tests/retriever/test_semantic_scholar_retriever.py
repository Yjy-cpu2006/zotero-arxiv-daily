

def test_convert_to_paper_prefers_doi_then_arxiv():
    from zotero_arxiv_daily.retriever.semantic_scholar_retriever import SemanticScholarRetriever

    r = SemanticScholarRetriever.__new__(SemanticScholarRetriever)

    # 有 DOI：url 指向 doi.org，开放获取优先作 pdf_url
    doi = r.convert_to_paper({
        "title": "  A paper  ", "abstract": "abs",
        "externalIds": {"DOI": "10.1/x", "ArXiv": "2401.00001"},
        "openAccessPdf": {"url": "https://example.com/p.pdf"},
    })
    assert doi.url == "https://doi.org/10.1/x"
    assert doi.pdf_url == "https://example.com/p.pdf"
    assert doi.title == "A paper"

    # 无 DOI 有 arXiv
    arxiv = r.convert_to_paper({
        "title": "B", "abstract": "abs", "externalIds": {"ArXiv": "2401.00002"},
    })
    assert arxiv.url == "https://arxiv.org/abs/2401.00002"

    # 无 DOI/arXiv 退回原始 url；缺标题或摘要返回 None
    assert r.convert_to_paper({"title": "C", "abstract": "", "url": "https://x"}) is None
    fallback = r.convert_to_paper({"title": "D", "abstract": "a", "url": "https://d"})
    assert fallback.url == "https://d"
