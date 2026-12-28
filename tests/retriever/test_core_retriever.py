

def test_convert_to_paper_uses_doi_and_download():
    from zotero_arxiv_daily.retriever.core_retriever import CoreRetriever

    r = CoreRetriever.__new__(CoreRetriever)
    paper = r.convert_to_paper({
        "title": "A core paper", "abstract": "abs",
        "doi": "10.2/y", "downloadUrl": "https://example.com/dl.pdf",
        "publisherName": "Some Publisher",
    })
    assert paper.url == "https://doi.org/10.2/y"
    assert paper.pdf_url == "https://example.com/dl.pdf"
    assert paper.venue == "Some Publisher"
    assert r.convert_to_paper({"title": "", "abstract": "abs"}) is None
