"""R43 — per-reference full-text retrieval for grounded chat.

Exercises ``refchecker.utils.reference_fulltext`` with the shared cascade
replaced at its seam (``rf._find``; the cascade has its own tests in
``test_fulltext_finder.py``) and asserts the honesty contract:

  * OA hit  → ``(full_text, 'pdf')`` — chat grounds in the fetched document.
  * OA miss → ``(None, 'tldr')``     — the FE keeps the TL;DR disclaimer.
  * Soft-fail: a download / extraction / resolver error never raises; it falls
    back to ``(None, 'tldr')``.
  * Cached per identity (arXiv id / DOI / title), including confirmed misses.
    A source that did not answer is not cached as a miss.
"""

import pytest

from refchecker.retrieval import models as m
from refchecker.utils import reference_fulltext as rf


def _result(text=None, status=None):
    document = None
    if text is not None:
        document = m.Document(ids=m.PaperIds(), blocks=[m.Block(id="b1", kind="text", text=text, page=1)])
    return m.FullTextResult(status or ("found" if document else "not_found"), document=document)


@pytest.fixture(autouse=True)
def _clear_cache():
    rf.clear_cache()
    yield
    rf.clear_cache()


# --------------------------------------------------------------------------- #
# Identity / DOI helpers                                                       #
# --------------------------------------------------------------------------- #

def test_identity_key_priority_and_normalization():
    # arXiv wins over DOI/title.
    assert rf._identity_key({"arxiv_id": "2310.06825", "doi": "10.1/x", "title": "T"}) == "arxiv:2310.06825"
    # DOI is normalised (resolver prefix stripped, lowercased).
    assert rf._identity_key({"doi": "https://doi.org/10.1145/AbC"}) == "doi:10.1145/abc"
    # Title fallback is lowercased.
    assert rf._identity_key({"title": "Attention Is All You Need"}) == "title:attention is all you need"
    # No real identity → None (caller won't attempt retrieval).
    assert rf._identity_key({}) is None
    assert rf._identity_key({"doi": "not-a-doi"}) is None


def test_clean_doi_rejects_non_doi():
    assert rf._clean_doi("10.1145/3292500") == "10.1145/3292500"
    assert rf._clean_doi("doi:10.5555/Foo/Bar") == "10.5555/foo/bar"
    assert rf._clean_doi("https://example.com/x") is None
    assert rf._clean_doi(None) is None


# --------------------------------------------------------------------------- #
# OA hit → full-text grounding                                                 #
# --------------------------------------------------------------------------- #

def test_oa_hit_returns_full_text_and_pdf_source(monkeypatch):
    full = "F" * (rf._MIN_FULLTEXT_CHARS + 100)
    monkeypatch.setattr(rf, "_find", lambda reference: _result(full))
    text, source = rf.get_reference_fulltext({"arxiv_id": "2101.00001"})
    assert (text, source) == (full, "pdf")  # no page markers added to the text


def test_fulltext_capped_to_chat_grounding_budget(monkeypatch, caplog):
    # In ref-mode the fetched full text rides into the chat as a message-history
    # turn, so the backend's MAX_GROUNDING_CHARS guard never truncates it — this
    # cap is the REAL bound. It must stay in lockstep with the chat budget so an
    # oversized reference body can't overflow the model context / inflate cost.
    monkeypatch.setattr(rf, "_find", lambda reference: _result("F" * (rf._MAX_FULLTEXT_CHARS * 3)))
    with caplog.at_level("INFO", logger=rf.__name__):
        text, source = rf.get_reference_fulltext({"arxiv_id": "2101.00001"})
    assert source == "pdf"
    assert text is not None and len(text) == rf._MAX_FULLTEXT_CHARS
    assert "cut from" in caplog.text

    # The cap must match the backend chat grounding budget it is documented to
    # mirror, so the two bounds can't silently drift apart. Skip cleanly when
    # the (desktop-only) backend package isn't present — this util ships in the
    # core library independently of the FastAPI backend.
    article_chat = pytest.importorskip("backend.article_chat")
    assert rf._MAX_FULLTEXT_CHARS == article_chat.MAX_GROUNDING_CHARS


def test_delegates_to_the_cascade_with_the_held_link_and_the_users_contact(monkeypatch):
    seen = {}

    def fake(ids, *, options, held_url):
        seen.update(ids=ids, options=options, held_url=held_url)
        return _result()

    monkeypatch.setattr("refchecker.retrieval.find_full_text", fake)
    monkeypatch.setenv("REFCHECKER_CONTACT_EMAIL", "someone@example.org")
    rf.get_reference_fulltext({"doi": "https://doi.org/10.5555/ABC", "title": "An example title",
                               "authors": ["Jane Roe"], "year": "2021",
                               "enrichment": {"links": {"oa_pdf": "https://host.example/paper.pdf"}}})
    assert seen["held_url"] == "https://host.example/paper.pdf"
    assert (seen["ids"].doi, seen["ids"].year) == ("10.5555/abc", 2021)
    assert seen["options"].contact_email == "someone@example.org"
    assert seen["options"].supplements is False


# --------------------------------------------------------------------------- #
# OA miss → tldr fallback                                                      #
# --------------------------------------------------------------------------- #

def test_no_open_copy_returns_tldr(monkeypatch):
    monkeypatch.setattr(rf, "_find", lambda reference: _result())
    assert rf.get_reference_fulltext({"doi": "10.5555/abc"}) == (None, "tldr")


def test_too_short_extraction_is_a_miss(monkeypatch):
    monkeypatch.setattr(rf, "_find", lambda reference: _result("tiny"))
    assert rf.get_reference_fulltext({"doi": "10.5555/abc"}) == (None, "tldr")


def test_no_identity_returns_tldr():
    assert rf.get_reference_fulltext({}) == (None, "tldr")


def test_error_soft_fails(monkeypatch):
    def boom(reference):
        raise RuntimeError("network down")

    monkeypatch.setattr(rf, "_find", boom)
    assert rf.get_reference_fulltext({"doi": "10.5555/abc"}) == (None, "tldr")


# --------------------------------------------------------------------------- #
# Caching                                                                      #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("result, calls_expected", [
    (_result("G" * 2000), 1),                       # found
    (_result(), 1),                                 # every source said no
    (_result(status="could_not_check"), 2),         # a source did not answer: ask again
])
def test_only_settled_answers_are_cached(monkeypatch, result, calls_expected):
    calls = []
    monkeypatch.setattr(rf, "_find", lambda reference: calls.append(1) or result)
    first = rf.get_reference_fulltext({"doi": "10.5555/abc"})
    assert rf.get_reference_fulltext({"doi": "10.5555/abc"}) == first
    assert len(calls) == calls_expected
