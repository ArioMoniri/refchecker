"""Corpus inputs for research-scale runs: identifier detection, list files,
sampling and structured reference sources. No network access."""

import os
import re

import pytest

from refchecker.core import corpus
from refchecker.core.corpus import (
    CorpusEntry,
    SourceUnavailable,
    detect_spec_type,
    expand_input_specs,
    fetch_structured_paper,
    hash_specs,
    load_corpus_entries,
    parse_jats_article,
    parse_structured_sources,
    sample_entries,
)

JATS_XML = """<?xml version="1.0"?>
<pmc-articleset><article xmlns:xlink="http://www.w3.org/1999/xlink">
<front>
  <journal-meta><journal-title-group><journal-title>Journal of Tests</journal-title></journal-title-group></journal-meta>
  <article-meta>
    <article-id pub-id-type="pmid">30000001</article-id>
    <article-id pub-id-type="pmc">7000001</article-id>
    <article-id pub-id-type="doi">10.1000/jt.2020.1</article-id>
    <title-group><article-title>A Study of <italic>Things</italic></article-title></title-group>
    <contrib-group>
      <contrib contrib-type="author"><name><surname>Roe</surname><given-names>Jane</given-names></name></contrib>
    </contrib-group>
    <pub-date pub-type="epub"><year>2020</year></pub-date>
    <pub-date pub-type="collection"><year>2021</year></pub-date>
  </article-meta>
</front>
<back><ref-list>
  <title>References</title>
  <ref id="B1"><label>1</label><element-citation publication-type="journal">
    <person-group person-group-type="author">
      <name><surname>Smith</surname><given-names>J</given-names></name>
      <name><surname>Lee</surname><given-names>K</given-names></name>
      <etal/>
    </person-group>
    <article-title>Deep learning for cells</article-title>
    <source>Nature</source><year>2019</year><volume>1</volume>
    <pub-id pub-id-type="doi">https://doi.org/10.1038/abc123</pub-id>
    <pub-id pub-id-type="pmid">12345678</pub-id>
  </element-citation></ref>
  <ref id="B2"><mixed-citation publication-type="book">
    <person-group person-group-type="author"><name><surname>Knuth</surname><given-names>D</given-names></name></person-group>
    <source>The Art of Computer Programming</source>
    <publisher-name>Addison-Wesley</publisher-name><year>1997</year>
  </mixed-citation></ref>
  <ref id="B3"><mixed-citation publication-type="web">World Health Organization.
    <ext-link ext-link-type="uri" xlink:href="https://www.who.int/report">WHO report</ext-link>
  </mixed-citation></ref>
  <ref id="B4"><mixed-citation>Doe A. A preprint about models. arXiv:2101.01234, 2021.</mixed-citation></ref>
  <ref id="B5"><note>Personal communication, 2018.</note></ref>
</ref-list></back>
</article></pmc-articleset>
"""


class _Response:
    def __init__(self, status_code=200, payload=None, text=''):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError('no json')
        return self._payload


# ---------------------------------------------------------------------------
# Identifier detection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('spec, expected', [
    ('2301.00001', ('arxiv', '2301.00001')),
    ('2301.00001v2', ('arxiv', '2301.00001v2')),
    ('hep-th/9901001', ('arxiv', 'hep-th/9901001')),
    ('arxiv:2301.00001', ('arxiv', '2301.00001')),
    ('https://arxiv.org/abs/2301.00001', ('arxiv', 'https://arxiv.org/abs/2301.00001')),
    ('10.48550/arXiv.2301.00001', ('arxiv', '2301.00001')),
    ('doi:10.48550/arXiv.2301.00001', ('arxiv', '2301.00001')),
    ('10.1038/S41586-020-2649-2', ('doi', '10.1038/s41586-020-2649-2')),
    ('doi:10.1000/XYZ', ('doi', '10.1000/xyz')),
    ('https://doi.org/10.1000/xyz', ('doi', '10.1000/xyz')),
    ('PMC7759461', ('pmcid', 'PMC7759461')),
    ('pmc7759461', ('pmcid', 'PMC7759461')),
    ('pmcid:7759461', ('pmcid', 'PMC7759461')),
    ('https://pmc.ncbi.nlm.nih.gov/articles/PMC7759461/', ('pmcid', 'PMC7759461')),
    ('https://www.ncbi.nlm.nih.gov/pmc/articles/PMC7759461/', ('pmcid', 'PMC7759461')),
    ('pmid:33301246', ('pmid', '33301246')),
    ('33301246', ('pmid', '33301246')),
    ('https://pubmed.ncbi.nlm.nih.gov/33301246/', ('pmid', '33301246')),
    ('W2741809807', ('openalex', 'W2741809807')),
    ('openalex:https://openalex.org/w2741809807', ('openalex', 'W2741809807')),
    ('https://openalex.org/W2741809807', ('openalex', 'W2741809807')),
    ('https://example.org/paper.pdf', ('url', 'https://example.org/paper.pdf')),
    ('not-an-identifier', ('unknown', 'not-an-identifier')),
    ('1234', ('unknown', '1234')),
    ('', ('unknown', '')),
])
def test_detect_spec_type(spec, expected):
    assert detect_spec_type(spec) == expected


def test_detect_local_paths_win_over_identifier_patterns(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / '33301246').write_text('x')
    (tmp_path / 'refs').mkdir()
    assert detect_spec_type('33301246')[0] == 'file'
    assert detect_spec_type('refs')[0] == 'directory'
    assert detect_spec_type('refs/*.bib')[0] == 'glob'


def test_expand_input_specs_directories_globs_and_identifiers(tmp_path):
    corpus_dir = tmp_path / 'corpus'
    (corpus_dir / 'sub').mkdir(parents=True)
    for name in ('a.pdf', 'b.bib', 'c.bbl', 'notes.md', 'sub/d.tex'):
        (corpus_dir / name).write_text('x')
    specs = expand_input_specs([
        str(corpus_dir), 'https://doi.org/10.1000/XYZ', 'PMC1', '2301.00001', 'garbage id',
        str(corpus_dir / '*.bib'), 'doi:10.1000/xyz',
    ])
    files = [os.path.relpath(spec, corpus_dir) for spec in specs[:4]]
    assert files == ['a.pdf', 'b.bib', 'c.bbl', os.path.join('sub', 'd.tex')]
    # identifiers are canonicalised; unknown lines survive so they are reported as failures
    assert specs[4:] == ['doi:10.1000/xyz', 'pmcid:PMC1', '2301.00001', 'garbage id']


@pytest.mark.parametrize('url,expected', [
    ('https://onlinelibrary.example/doi/full/10.5555/abc.123', ('doi', '10.5555/abc.123')),
    ('https://journal.example/articles/10.5555/abc.2020.7/full?x=1', ('doi', '10.5555/abc.2020.7')),
    ('https://journal.example/doi/10.5555/abc;jsessionid=1', ('doi', '10.5555/abc')),
    ('https://journal.example/doi/pdf/10.5555/abc', ('url', 'https://journal.example/doi/pdf/10.5555/abc')),
    ('https://journal.example/article/7', ('url', 'https://journal.example/article/7')),
])
def test_publisher_page_addresses_give_their_doi(url, expected):
    assert detect_spec_type(url) == expected


# ---------------------------------------------------------------------------
# List files and sampling
# ---------------------------------------------------------------------------

def test_load_plain_text_list(tmp_path):
    path = tmp_path / 'list.txt'
    path.write_text('# comment\n\n2301.00001\n  PMC1  \n')
    assert [entry.spec for entry in load_corpus_entries(str(path))] == ['2301.00001', 'PMC1']


def test_load_csv_list_keeps_metadata_and_prefixes_typed_columns(tmp_path):
    path = tmp_path / 'list.csv'
    path.write_text('DOI,Venue,Year\n10.1000/a,NeurIPS,2024\nhttps://doi.org/10.1000/b,ICLR,2025\n,ICLR,2025\n')
    entries = load_corpus_entries(str(path))
    assert [entry.spec for entry in entries] == ['doi:10.1000/a', 'https://doi.org/10.1000/b']
    assert entries[0].metadata == {'venue': 'NeurIPS', 'year': '2024'}


def test_load_csv_without_id_column_and_empty_list_fail(tmp_path):
    bad = tmp_path / 'bad.csv'
    bad.write_text('venue,year\nA,2020\n')
    with pytest.raises(ValueError, match='no identifier column'):
        load_corpus_entries(str(bad))
    empty = tmp_path / 'empty.txt'
    empty.write_text('# nothing\n')
    with pytest.raises(ValueError, match='No paper specifications'):
        load_corpus_entries(str(empty))


def _entries():
    return [CorpusEntry(f'p{i}', {'venue': 'A' if i < 60 else ('B' if i < 90 else 'C')}) for i in range(100)]


def test_sample_is_seeded_and_order_preserving():
    entries = _entries()
    first = sample_entries(entries, 10, seed=3)
    assert first == sample_entries(entries, 10, seed=3)
    assert first != sample_entries(entries, 10, seed=4)
    assert len(first) == 10
    positions = [entries.index(entry) for entry in first]
    assert positions == sorted(positions)
    assert sample_entries(entries, 500, seed=1) == entries
    with pytest.raises(ValueError):
        sample_entries(entries, 0)


def test_stratified_sample_is_proportional():
    sample = sample_entries(_entries(), 20, seed=1, stratify_by='Venue')
    counts = {name: sum(1 for entry in sample if entry.metadata['venue'] == name) for name in 'ABC'}
    assert counts == {'A': 12, 'B': 6, 'C': 2}
    with pytest.raises(ValueError, match='no such column'):
        sample_entries(_entries(), 5, stratify_by='country')


def test_stratified_sample_gives_small_strata_one_paper():
    entries = [CorpusEntry(f'p{i}', {'venue': 'big'}) for i in range(98)] + [
        CorpusEntry('s1', {'venue': 'small'}), CorpusEntry('s2', {'venue': 'tiny'})]
    sample = sample_entries(entries, 5, seed=0, stratify_by='venue')
    assert len(sample) == 5
    assert {entry.metadata['venue'] for entry in sample} == {'big', 'small', 'tiny'}


def test_hash_specs_is_order_sensitive():
    assert hash_specs(['a', 'b']) == hash_specs(['a', 'b'])
    assert hash_specs(['a', 'b']) != hash_specs(['b', 'a'])
    assert len(hash_specs([])) == 64


def test_parse_structured_sources():
    assert parse_structured_sources(None) == ('pmc_jats', 'crossref_deposited')
    assert parse_structured_sources('none') == ()
    assert parse_structured_sources('all') == (
        'pmc_jats', 'crossref_deposited', 'pubmed_reference_list', 'openalex_referenced_works')
    assert parse_structured_sources('openalex, jats,jats') == ('openalex_referenced_works', 'pmc_jats')
    with pytest.raises(ValueError):
        parse_structured_sources('scopus')


# ---------------------------------------------------------------------------
# JATS
# ---------------------------------------------------------------------------

def test_parse_jats_article_metadata_and_references():
    meta, refs = parse_jats_article(JATS_XML)
    assert meta['title'] == 'A Study of Things'
    assert meta['venue'] == 'Journal of Tests'
    assert meta['authors'] == ['Jane Roe']
    assert (meta['year'], meta['doi'], meta['pmid'], meta['pmcid']) == (2020, '10.1000/jt.2020.1', '30000001', 'PMC7000001')
    assert len(refs) == 5

    journal = refs[0]
    assert journal['title'] == 'Deep learning for cells'
    assert journal['venue'] == 'Nature' and journal['year'] == 2019
    assert journal['doi'] == '10.1038/abc123' and journal['url'] == 'https://doi.org/10.1038/abc123'
    assert journal['pmid'] == '12345678' and journal['label'] == '1'
    assert journal['authors'][-1] == 'et al.' and len(journal['authors']) == 3
    assert journal['jats_publication_type'] == 'journal' and journal['type'] == 'non-arxiv'
    assert 'Deep learning for cells Nature' in ' '.join(journal['raw_text'].split())

    book = refs[1]
    assert book['title'] == 'The Art of Computer Programming' and book['venue'] == 'Addison-Wesley'

    web = refs[2]
    assert web['url'] == 'https://www.who.int/report' and web['jats_publication_type'] == 'web'

    preprint = refs[3]
    assert preprint['type'] == 'arxiv' and preprint['url'] == 'https://arxiv.org/abs/2101.01234'
    assert preprint['title'] == '' and preprint['year'] == 2021

    bare = refs[4]
    assert bare['title'] == '' and bare['type'] == 'other' and 'Personal communication' in bare['raw_text']


def test_parse_jats_without_article_raises():
    with pytest.raises(ValueError):
        parse_jats_article('<pmc-articleset><error>not open access</error></pmc-articleset>')


# ---------------------------------------------------------------------------
# Structured resolution with mocked HTTP
# ---------------------------------------------------------------------------

CROSSREF_MESSAGE = {
    'title': ['Crossref Paper'], 'container-title': ['Journal X'],
    'author': [{'given': 'Ann', 'family': 'Author'}],
    'issued': {'date-parts': [[2022, 5, 1]]}, 'DOI': '10.1000/x',
    'reference': [
        {'key': 'r1', 'article-title': 'First cited work', 'author': 'Brown', 'year': '2018',
         'journal-title': 'Science', 'DOI': '10.1126/science.1', 'doi-asserted-by': 'publisher'},
        {'key': 'r2', 'volume-title': 'A Book Title', 'author': 'Green', 'year': '2001'},
        {'key': 'r3', 'unstructured': 'White P. Some unstructured citation. J Things. 2015;3:1-2.'},
        {'key': 'r4'},
    ],
}

OPENALEX_WORK = {
    'id': 'https://openalex.org/W1', 'title': 'OpenAlex Paper', 'publication_year': 2021,
    'doi': 'https://doi.org/10.1000/OA', 'ids': {'pmid': 'https://pubmed.ncbi.nlm.nih.gov/111'},
    'primary_location': {'source': {'display_name': 'OA Journal'}},
    'authorships': [{'author': {'display_name': 'Olga A'}}],
    'referenced_works': ['https://openalex.org/W2', 'https://openalex.org/W3'],
}
OPENALEX_REFS = {'results': [
    {'id': 'https://openalex.org/W3', 'title': 'Cited three', 'publication_year': 2010, 'doi': None,
     'authorships': [], 'primary_location': None, 'ids': {}},
    {'id': 'https://openalex.org/W2', 'title': 'Cited two', 'publication_year': 2012,
     'doi': 'https://doi.org/10.1000/two', 'authorships': [{'author': {'display_name': 'T Wo'}}],
     'primary_location': {'source': {'display_name': 'J2'}}, 'ids': {}},
]}


def _router(routes, calls):
    def fake_get(url, params=None, **kwargs):
        calls.append(url)
        for fragment, response in routes.items():
            if fragment in url:
                if isinstance(response, Exception):
                    raise response
                return response
        return _Response(404)
    return fake_get


def test_pmcid_uses_jats_first(monkeypatch):
    calls = []
    monkeypatch.setattr(corpus, '_http_get', _router({'efetch': _Response(200, text=JATS_XML)}, calls))
    result = fetch_structured_paper('pmcid', 'PMC7000001')
    assert result.extraction_method == 'pmc_jats'
    assert len(result.references) == 5
    assert result.paper.title == 'A Study of Things' and result.paper.get_short_id() == 'pmcid:PMC7000001'
    assert result.paper.published.year == 2020 and result.paper.year_known
    assert result.paper.canonical_url == 'https://pmc.ncbi.nlm.nih.gov/articles/PMC7000001/'
    assert len(calls) == 1


def test_doi_falls_back_to_crossref_when_not_in_pmc(monkeypatch):
    calls = []
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': [{'status': 'error'}]}),
        'api.crossref.org': _Response(200, {'message': CROSSREF_MESSAGE}),
    }, calls))
    result = fetch_structured_paper('doi', '10.1000/x')
    assert result.extraction_method == 'crossref_deposited'
    assert [ref['title'] for ref in result.references] == ['First cited work', 'A Book Title', '']
    first, book, unstructured = result.references
    assert first['doi'] == '10.1126/science.1' and first['venue'] == 'Science' and first['year'] == 2018
    assert first['authors'] == ['Brown', 'et al.'] and first['first_author_only']
    assert book['venue'] == '' and book['type'] == 'non-arxiv'
    assert unstructured['raw_text'].startswith('White P.') and unstructured['year'] == 2015
    assert unstructured['type'] == 'other'
    assert any('not in PubMed Central' in note for note in result.notes)
    assert any('1 deposited reference(s) had no content' in note for note in result.notes)
    assert result.paper.title == 'Crossref Paper'


def test_id_conversion_falls_back_to_eutils_when_the_converter_refuses(monkeypatch):
    calls = []
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(403),
        'esearch.fcgi': _Response(200, {'esearchresult': {'idlist': ['30000001']}}),
        'elink.fcgi': _Response(200, {'linksets': [{'linksetdbs': [{'dbto': 'pmc', 'links': ['7000001']}]}]}),
        'efetch': _Response(200, text=JATS_XML),
    }, calls))
    result = fetch_structured_paper('doi', '10.1000/jt.2020.1')
    assert result.extraction_method == 'pmc_jats' and result.paper.pmcid == 'PMC7000001'
    assert [url.rsplit('/', 1)[-1] for url in calls[1:]] == ['esearch.fcgi', 'elink.fcgi', 'efetch.fcgi']

    calls.clear()
    result = fetch_structured_paper('pmid', '30000001')
    assert result.extraction_method == 'pmc_jats'
    assert not any('esearch' in url for url in calls)  # a PMID needs no DOI search


def test_ambiguous_doi_search_is_not_guessed_from(monkeypatch):
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': SourceUnavailable('pmc.ncbi.nlm.nih.gov: HTTP 503'),
        'esearch.fcgi': _Response(200, {'esearchresult': {'idlist': ['1', '2']}}),
    }, []))
    assert corpus.convert_ids('10.1000/x') == {}


def test_no_reference_list_is_a_lookup_error_not_an_outage(monkeypatch):
    message = dict(CROSSREF_MESSAGE, reference=[])
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': _Response(200, {'message': message}),
    }, []))
    with pytest.raises(LookupError, match='deposited no references'):
        fetch_structured_paper('doi', '10.1000/x')


def test_transport_failure_is_source_unavailable(monkeypatch):
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': SourceUnavailable('api.crossref.org: HTTP 503'),
    }, []))
    with pytest.raises(SourceUnavailable, match='HTTP 503'):
        fetch_structured_paper('doi', '10.1000/x')


def test_openalex_is_opt_in_and_marked_as_resolved_only(monkeypatch):
    calls = []
    routes = {
        'api.openalex.org/works/W1': _Response(200, OPENALEX_WORK),
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': _Response(404),
        'api.openalex.org/works': _Response(200, OPENALEX_REFS),
    }
    monkeypatch.setattr(corpus, '_http_get', _router(routes, calls))
    with pytest.raises(LookupError):
        fetch_structured_paper('openalex', 'W1')  # default sources do not include OpenAlex

    result = fetch_structured_paper('openalex', 'W1', sources=parse_structured_sources('all'))
    assert result.extraction_method == 'openalex_referenced_works'
    # order follows referenced_works, not the API response
    assert [ref['title'] for ref in result.references] == ['Cited two', 'Cited three']
    assert result.references[0]['doi'] == '10.1000/two'
    assert result.references[1]['url'] == 'https://openalex.org/W3'
    assert any('fabricated references cannot appear' in note for note in result.notes)
    assert result.paper.doi == '10.1000/oa' and result.paper.venue == 'OA Journal'


def test_fetch_structured_rejects_non_structured_types():
    with pytest.raises(ValueError):
        fetch_structured_paper('arxiv', '2301.00001')


def test_http_get_sends_contact_details_and_counts_calls(monkeypatch):
    seen = {}

    class _Session:
        def get(self, url, params=None, headers=None, timeout=None):
            seen.update(url=url, params=dict(params or {}), headers=dict(headers or {}))
            return _Response(200, {})

    monkeypatch.setenv('REFCHECKER_CONTACT_EMAIL', 'lab@example.org')
    monkeypatch.setenv('NCBI_API_KEY', 'k123')
    monkeypatch.setattr(corpus._THROTTLE, 'wait', lambda host, interval: None)
    corpus._http_get('https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi', {'db': 'pmc'}, session=_Session())
    assert seen['params'].get('email') == 'lab@example.org' and seen['params'].get('api_key') == 'k123'
    assert 'lab@example.org' in seen['headers'].get('User-Agent', '')
    assert corpus.corpus_api_call_counts()['eutils.ncbi.nlm.nih.gov']['ok'] >= 1


def test_rate_limited_fetch_is_marked_as_throttling(monkeypatch):
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': SourceUnavailable('api.crossref.org: HTTP 429 after 6 attempt(s)', rate_limited=True),
    }, []))
    with pytest.raises(SourceUnavailable) as caught:
        fetch_structured_paper('doi', '10.1000/x')
    assert caught.value.rate_limited is True


@pytest.mark.parametrize('extra, expected', [
    ({'type': 'erratum'}, 'registered as type "erratum"'),
    ({'page': 'S12'}, 'a supplement abstract (page S12)'),
    ({'page': 'S90-S91'}, 'a supplement abstract (page S90-S91)'),
    ({'page': 'S90-91'}, 'a supplement abstract (page S90-91)'),
    ({'page': 'A4-A8'}, 'front matter (page A4-A8)'),
    ({'page': '112-112'}, 'a single page (112-112)'),
    ({'page': '2051-2051.e1'}, 'a single page (2051-2051.e1)'),
    ({'title': ['Erratum']}, 'a correction notice (titled "Erratum")'),
    ({'title': ['Corrigendum to "A study"']}, 'a correction notice'),
    ({'title': ['Correction to: Outcomes of TIPS']}, 'a correction notice'),
    ({'title': ['Correction']}, 'a correction notice'),
])
def test_items_that_normally_have_no_references_say_so(monkeypatch, extra, expected):
    message = dict(CROSSREF_MESSAGE, reference=[], **extra)
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': _Response(200, {'message': message}),
    }, []))
    with pytest.raises(corpus.NoReferencesExpected, match=re.escape(expected)):
        fetch_structured_paper('doi', '10.1000/x')


@pytest.mark.parametrize('page', ['e45', '1123-45', '12-19', '', '1234', 'S1-S12', 'S12-S10', 'e45-e52', '2051-2058.e3'])
def test_ordinary_articles_without_references_stay_unexplained(monkeypatch, page):
    message = dict(CROSSREF_MESSAGE, reference=[], type='journal-article', page=page)
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': _Response(200, {'message': message}),
    }, []))
    with pytest.raises(LookupError) as caught:
        fetch_structured_paper('doi', '10.1000/x')
    assert not isinstance(caught.value, corpus.NoReferencesExpected)


@pytest.mark.parametrize('title', ['Correction of scoliosis in adolescents', 'Errata in coding', 'Corrections officers'])
def test_titles_that_only_start_like_a_correction_stay_unexplained(monkeypatch, title):
    message = dict(CROSSREF_MESSAGE, reference=[], type='journal-article', title=[title])
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': _Response(200, {'message': message}),
    }, []))
    with pytest.raises(LookupError) as caught:
        fetch_structured_paper('doi', '10.1000/x')
    assert not isinstance(caught.value, corpus.NoReferencesExpected)


def test_openalex_work_type_counts_when_crossref_calls_it_an_article(monkeypatch):
    message = dict(CROSSREF_MESSAGE, reference=[], type='journal-article', title=['Notice'])
    work = dict(OPENALEX_WORK, type='erratum', referenced_works=[])
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': []}),
        'api.crossref.org': _Response(200, {'message': message}),
        'api.openalex.org/works': _Response(200, work),
    }, []))
    with pytest.raises(corpus.NoReferencesExpected, match='registered as type "erratum"'):
        fetch_structured_paper('doi', '10.1000/x', sources=(corpus.METHOD_CROSSREF, corpus.METHOD_OPENALEX))


def test_structured_failure_has_no_llm_hint():
    from refchecker.utils.extraction_status import describe_extraction_failure
    reason = 'no_structured_references: No structured reference list available for doi:10.1000/x'
    assert 'llm' not in describe_extraction_failure(reason, 'structured source').lower()
    assert '--llm-provider' in describe_extraction_failure('', 'pdf')


@pytest.mark.parametrize('order, method', [
    (('pmc_jats', 'crossref_deposited'), 'pmc_jats'),
    (('crossref_deposited', 'pmc_jats'), 'crossref_deposited'),
])
def test_structured_sources_are_tried_in_the_order_given(monkeypatch, order, method):
    """An article with both a PMC reference list and a Crossref deposit: the first source listed wins."""
    calls = []
    monkeypatch.setattr(corpus, '_http_get', _router({
        'idconv': _Response(200, {'records': [{'pmcid': 'PMC7000001', 'doi': '10.1000/x', 'pmid': '111'}]}),
        'efetch': _Response(200, text=JATS_XML),
        'api.crossref.org': _Response(200, {'message': CROSSREF_MESSAGE}),
    }, calls))
    result = fetch_structured_paper('doi', '10.1000/x', sources=order)
    assert result.extraction_method == method
    if method == 'crossref_deposited':
        # PMC was never asked: Crossref already had the list.
        assert not any('efetch' in url or 'idconv' in url for url in calls)
    assert corpus.parse_structured_sources('crossref,jats') == ('crossref_deposited', 'pmc_jats')
