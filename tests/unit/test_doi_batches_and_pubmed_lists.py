"""DOI trimming, batch lookups and PubMed reference lists. All records are invented."""

import json
import threading
import time
from unittest.mock import patch

import pytest
import requests

from refchecker.checkers.crossref import CrossRefReferenceChecker
from refchecker.checkers.pubmed import PubMedReferenceChecker
from refchecker.core import corpus
from refchecker.core import research_export as rx
from refchecker.core.bulk_pipeline import _parse_citation_string
from refchecker.notices import check_notices, sources as notice_sources
from refchecker.notices.check import Lookups
from refchecker.notices.sources import openalex_retractions
from refchecker.utils import doi_batch
from refchecker.utils.doi_batch import BadRequest, BatchFailed, lookup_dois
from refchecker.utils.doi_utils import normalize_doi, trim_doi
from refchecker.utils.http_throttle import HostGate
from refchecker.utils.plaintext_reference_parser import extract_identifiers

from tests.unit.test_doi_title_repair import _hybrid


@pytest.mark.parametrize('text,doi', [
    ('10.9999/abc[published', '10.9999/abc'), ('10.5555/abc]', '10.5555/abc'), ('10.5555/abc).', '10.5555/abc'),
    ('10.5555/abc def', '10.5555/abc'), ('10.5555/abc.', '10.5555/abc'), ('10.5555/abc[Epub ahead', '10.5555/abc'),
    ('10.5555/0012-9658(2006)87[2614:TITLE]2.0.CO;2', '10.5555/0012-9658(2006)87[2614:TITLE]2.0.CO;2'),
    ('10.5555/S0004-3702(99)00052-1', '10.5555/S0004-3702(99)00052-1'), ('10.5555/x(99)', '10.5555/x(99)'),
    ('10.5555/(SICI)1097-0258(19980815)17:15<1661::AID-SIM968>3.0.CO;2-2',
     '10.5555/(SICI)1097-0258(19980815)17:15<1661::AID-SIM968>3.0.CO;2-2'),
])
def test_trimming(text, doi):
    assert trim_doi(text) == doi
    assert normalize_doi(f'https://doi.org/{text}') == doi.lower()
    assert extract_identifiers(f'Alder B. Title. J Example. 2015. doi:{text}')['doi'] == doi


def _bad(chunk):
    if any('bad' in doi for doi in chunk):
        raise BadRequest()


def test_one_malformed_doi_does_not_cost_the_others():
    dois = [f'10.5555/a{number}' for number in range(49)] + ['10.5555/bad']
    calls = []

    def fetch(chunk):
        calls.append(len(chunk))
        _bad(chunk)
        return [{'doi': f'https://doi.org/{doi.upper()}'} for doi in reversed(chunk) if doi != '10.5555/a7']

    result = lookup_dois(dois, fetch)
    assert len(result.found) == 48 and result.missing == ['10.5555/a7']
    assert result.failed == {'10.5555/bad': 'bad_request'}
    assert calls[0] == 50 and len(calls) < 15


def test_no_splitting_on_a_rate_limit():
    calls = []

    def fetch(chunk):
        calls.append(chunk)
        raise BatchFailed('rate_limited')
    result = lookup_dois([f'10.5555/a{number}' for number in range(30)], fetch)
    assert len(calls) == 1 and set(result.failed.values()) == {'rate_limited'} and not result.missing


def test_separator_characters_go_alone():
    calls = []
    lookup_dois(['10.5555/a,b', '10.5555/c', '10.5555/d|e', '10.5555/f'], lambda chunk: calls.append(chunk) or [])
    assert calls == [['10.5555/c', '10.5555/f'], ['10.5555/a,b'], ['10.5555/d|e']]


def test_a_doi_with_a_separator_goes_to_the_single_lookup():
    def single(doi):
        return {'doi': doi} if doi == '10.5555/a,b' else None
    result = lookup_dois(['10.5555/a,b', '10.5555/c', '10.5555/d|e'], lambda chunk: [{'doi': doi} for doi in chunk], single=single)
    assert set(result.found) == {'10.5555/a,b', '10.5555/c'} and result.missing == ['10.5555/d|e'] and not result.failed


def test_openalex_single_lookup(monkeypatch):
    asked = []

    def get(url, params=None, **_kwargs):
        asked.append(url)
        return _response(404) if 'none' in url else _response(200, {'doi': 'https://doi.org/10.5555/a,b', 'is_retracted': True})
    monkeypatch.setattr(corpus, '_http_get', get)
    result = openalex_retractions(['10.5555/a,b', '10.5555/none,x'])
    assert result.found['10.5555/a,b']['is_retracted'] and result.missing == ['10.5555/none,x'] and not result.failed
    assert asked == ['https://api.openalex.org/works/doi:10.5555/a%2Cb', 'https://api.openalex.org/works/doi:10.5555/none%2Cx']


def test_crossref_prefetch_leaves_separator_dois_to_the_single_lookup():
    checker = CrossRefReferenceChecker()
    asked = []
    checker._fetch_doi_chunk = lambda chunk: asked.append(list(chunk)) or []
    checker.prefetch_works(['10.5555/a,b', '10.5555/c', '10.5555/d'])
    assert asked == [['10.5555/c', '10.5555/d']]


def _response(status, payload=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(payload or {}).encode()
    return response


def _work(doi):
    return {'DOI': doi, 'title': [f'Invented study {doi[-2:]} of imaginary shunts'], 'container-title': ['Journal of Example Radiology'],
            'author': [{'given': 'B.', 'family': 'Alder'}], 'issued': {'date-parts': [[2015]]}, 'URL': f'https://doi.org/{doi}'}


def test_prefetched_and_single_lookups_agree():
    dois = ['10.5555/e.1', '10.5555/e.2', '10.5555/none']
    urls = []

    def get(url, params=None, **_kwargs):
        urls.append(url)
        if url.endswith('/works'):
            return _response(200, {'message': {'items': [_work(doi) for doi in dois[:2]]}})
        doi = url.split('/works/')[1]
        return _response(200, {'message': _work(doi)}) if doi in dois[:2] else _response(404)

    references = [{'title': f'Invented study {doi[-2:]} of imaginary shunts', 'authors': ['Alder B'], 'year': 2015,
                   'venue': 'J Example Radiol', 'doi': doi, 'raw_text_synthesized': True} for doi in dois[:2]]
    with patch('requests.get', side_effect=get):
        single, batched = CrossRefReferenceChecker(), CrossRefReferenceChecker()
        assert batched.prefetch_works(dois) == 2
        before = len(urls)
        from_batch = [batched.verify_reference(dict(reference)) for reference in references]
        assert len(urls) == before  # answered from the batch
        assert from_batch == [single.verify_reference(dict(reference)) for reference in references]
        assert batched.get_work_by_doi('10.5555/none') is None and urls[-1].endswith('/10.5555/none')


def test_a_failed_prefetch_changes_nothing():
    checker = CrossRefReferenceChecker()
    with patch('requests.get', return_value=_response(503)), patch('refchecker.checkers.crossref.time.sleep'):
        assert checker.prefetch_works(['10.5555/e.1', '10.5555/e.2']) == 0
    assert checker._memo == {}


def test_one_crossref_request_at_a_time_on_the_public_pool():
    gate, active, most = HostGate(), [], []

    def request():
        with gate.slot('host', 1):
            active.append(1)
            most.append(len(active))
            time.sleep(0.002)
            active.pop()
    threads = [threading.Thread(target=request) for _ in range(8)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert max(most) == 1 and len(most) == 8


def test_retraction_reports_a_failed_lookup(monkeypatch):
    def records(chunk, _select):
        _bad(chunk)
        return [{'doi': f'https://doi.org/{doi}', 'is_retracted': doi.endswith('r'), 'display_name': 'x'} for doi in chunk]
    monkeypatch.setattr(notice_sources, 'openalex_records', records)
    lookups = Lookups(crossref=lambda dois: lookup_dois(dois, lambda chunk: _bad(chunk) or [{'DOI': doi, 'title': ['x']} for doi in chunk]))
    result = check_notices([{'doi': '10.5555/r'}, {'doi': '10.5555/ok[published'}, {'doi': '10.5555/bad'}], lookups)
    assert [item['status'] for item in result['results']] == ['retracted', 'clean', 'unknown']
    assert result['results'][2]['lookup_failed'] == 'Crossref: bad_request, OpenAlex: bad_request' and result['lookup_failed'] == 1


# ---------------------------------------------------------------------------
# PubMed reference lists
# ---------------------------------------------------------------------------

PUBMED_XML = '''<?xml version="1.0"?><PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>7000001</PMID>
<Article><Journal><JournalIssue><PubDate><Year>2020</Year></PubDate></JournalIssue><Title>Journal of Example Radiology</Title></Journal>
<ArticleTitle>An invented review.</ArticleTitle><AuthorList><Author><LastName>Roe</LastName><ForeName>Ann</ForeName></Author></AuthorList>
</Article></MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="pubmed">7000001</ArticleId><ArticleId IdType="doi">10.5555/review</ArticleId></ArticleIdList>
<ReferenceList><Title>References</Title><Reference><Citation>Alder B, Birch C. Outcomes of <i>imaginary</i> shunts in a fictional cohort. J Example Radiol. 2015;10(2):100-5.</Citation>
<ArticleIdList><ArticleId IdType="pubmed">1234567</ArticleId><ArticleId IdType="doi">10.5555/e.1</ArticleId></ArticleIdList></Reference>
<ReferenceList><Reference><Citation>Alder B. Personal communication, 2015.</Citation></Reference></ReferenceList>
<Reference><Citation>Birch C. Imaginary barriers in a fictional cohort. J Example Radiol. 2016;11(2):1-5.</Citation></Reference></ReferenceList>
</PubmedData></PubmedArticle></PubmedArticleSet>'''


def test_the_list_keeps_order_text_and_ids():
    meta, references = corpus.parse_pubmed_article(PUBMED_XML)
    assert (meta['title'], meta['doi'], meta['year'], meta['authors']) == ('An invented review', '10.5555/review', 2020, ['Ann Roe'])
    assert [reference['raw_text'][:12] for reference in references] == ['Alder B, Bir', 'Alder B. Per', 'Birch C. Ima']
    first = references[0]
    assert 'Outcomes of imaginary shunts' in first['raw_text']
    assert (first['doi'], first['pmid'], first['doi_source'], first['title']) == ('10.5555/e.1', '1234567', 'pubmed', '')
    assert references[2]['doi'] == '' and 'doi_source' not in references[2]


def test_entities_are_refused():
    with pytest.raises(ValueError):
        corpus.parse_pubmed_article('<!DOCTYPE x [<!ENTITY a "b">]><x/>')


def _fetch(monkeypatch, sources, xml=PUBMED_XML, deposited=2):
    def get(url, params=None, **_kwargs):
        response = requests.Response()
        response.status_code = 200
        if 'esearch' in url:
            response._content = b'{"esearchresult": {"idlist": ["7000001"]}}'
        elif 'efetch' in url:
            if xml is None:
                raise corpus.SourceUnavailable('eutils: HTTP 429', rate_limited=True)
            response._content = xml.encode()
        else:
            items = [{'unstructured': f'Alder B. Invented {number}. 2015.'} for number in range(deposited)]
            response._content = json.dumps({'message': {'DOI': '10.5555/review', 'title': ['x'], 'reference': items}}).encode()
        return response
    monkeypatch.setattr(corpus, '_http_get', get)
    return corpus.fetch_structured_paper('doi', '10.5555/review', sources=corpus.parse_structured_sources(sources))


def test_pubmed_as_the_source(monkeypatch):
    result = _fetch(monkeypatch, 'pubmed')
    assert result.extraction_method == 'pubmed_reference_list' and len(result.references) == 3
    assert {reference['deposit_source'] for reference in result.references} == {'pubmed_reference_list'}


def test_pubmed_is_opt_in_and_only_compares_counts(monkeypatch):
    assert 'pubmed_reference_list' not in corpus.parse_structured_sources(None)
    assert _fetch(monkeypatch, 'crossref').notes == []
    result = _fetch(monkeypatch, 'crossref,pubmed')
    assert result.extraction_method == 'crossref_deposited' and len(result.references) == 2
    assert result.notes == ['reference counts differ: crossref_deposited has 2, pubmed_reference_list has 3; either list may be partial']
    assert _fetch(monkeypatch, 'crossref,pubmed', deposited=3).notes == []
    assert 'could not be read' in _fetch(monkeypatch, 'crossref,pubmed', xml=None).notes[0]


def test_an_article_without_a_list(monkeypatch):
    bare = PUBMED_XML[:PUBMED_XML.index('<ReferenceList>')] + '</PubmedData></PubmedArticle></PubmedArticleSet>'
    with pytest.raises(LookupError, match='PubMed has no reference list for this article'):
        _fetch(monkeypatch, 'pubmed', xml=bare)
    with pytest.raises(corpus.SourceUnavailable):
        _fetch(monkeypatch, 'pubmed', xml=None)


def test_a_pmid_matched_by_nlm_must_agree_with_the_citation():
    _meta, references = corpus.parse_pubmed_article(PUBMED_XML)
    reference = dict(references[0], deposit_source='pubmed_reference_list', title='Outcomes of imaginary shunts in a fictional cohort')
    checker = PubMedReferenceChecker()
    right = {'title': 'Outcomes of imaginary shunts in a fictional cohort', 'authors': [{'name': 'B. Alder'}], 'year': 2015}
    wrong = {'title': 'A different invented work', 'authors': [{'name': 'E. Elm'}], 'year': 2001}
    with patch.object(checker, '_esummary', return_value=[right]):
        assert checker.verify_reference(reference)[0] is right
    with patch.object(checker, '_esummary', return_value=[wrong]), patch.object(checker, '_esearch', return_value=[]):
        assert checker.verify_reference(reference)[0] is None


def _listed(citation, **changes):
    """A reference of a PubMed list as the pipeline parses it."""
    reference = {'raw_text': citation, 'title': '', 'authors': [], 'year': None, 'venue': '', 'journal': '', 'doi': '', 'url': '',
                 'pmid': '1234567', 'deposit_source': 'pubmed_reference_list'}
    return dict(_parse_citation_string(reference) or reference, **changes)


def _listed_record(**changes):
    return dict({'title': 'An invented older study', 'authors': [{'name': 'X. Li'}], 'year': 1999, 'venue': 'J Example Stud',
                 'journal_abbrev': 'J Example Stud', 'volume': '39', 'pages': '467-71', 'pmid': '1234567',
                 'url': 'https://pubmed.ncbi.nlm.nih.gov/1234567/'}, **changes)


def _verify_listed(reference, record):
    pubmed = PubMedReferenceChecker()
    pubmed._esummary = lambda pmids: [record] if pmids else []
    pubmed._esearch = lambda term, *args, **kwargs: []
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'):
        data, errors, url = _hybrid(pubmed=pubmed).verify_reference(reference)
    return errors, rx.build_reference_row({}, 1, reference, errors, url, data, reference['_source_trace'])


def test_an_entry_without_a_title_is_resolved_by_its_pmid():
    reference = _listed('J Example Stud. 1999 Jun;39(6):467-71')
    assert (reference['title'], reference['authors'], reference['venue'], reference['year']) == ('', [], 'J Example Stud', 1999)
    errors, row = _verify_listed(reference, _listed_record())
    assert errors == [] and (row['outcome'], row['flagged'], row['matched_id']) == ('verified', False, 'pmid:1234567')
    assert row['matched_title'] == 'An invented older study'


@pytest.mark.parametrize('changes', [{'volume': '12'}, {'pages': '12-20'}, {'year': 1980}, {'venue': 'Annals of Fiction', 'journal_abbrev': ''}])
def test_a_pmid_the_text_does_not_confirm_is_neither_a_match_nor_a_flag(changes):
    errors, row = _verify_listed(_listed('J Example Stud. 1999 Jun;39(6):467-71'), _listed_record(**changes))
    assert (row['outcome'], row['flagged'], row['info_codes']) == ('not_checked', False, ['unparsed_reference'])
    assert errors[0]['unverified_kind'] == 'unparsed_reference'


def test_a_surname_counts_as_a_whole_word_before_the_year():
    record = {'title': 'Another invented work', 'authors': [{'name': 'X Li'}], 'year': 2015}
    reference = {'deposit_source': 'pubmed_reference_list', 'title': '', 'raw_text': 'Roe J. J Clin Example. 2015;1:2.'}
    assert not PubMedReferenceChecker._is_listed_work(reference, record)
    assert PubMedReferenceChecker._is_listed_work(dict(reference, raw_text='Li X. J Clin Example. 2015;1:2.'), record)


@pytest.mark.parametrize('esearch,efetch,note', [
    (['1', '2'], None, '2 PubMed records have this DOI'),
    ([], None, 'article is not in PubMed'),
    (['1'], (200, '<PubmedArticleSet></PubmedArticleSet>'), 'article is not in PubMed'),
])
def test_why_there_is_no_pubmed_list(monkeypatch, esearch, efetch, note):
    def get(url, params=None, **_kwargs):
        if 'esearch' in url:
            return _response(200, {'esearchresult': {'idlist': esearch}})
        response = _response(efetch[0])
        response._content = efetch[1].encode()
        return response
    monkeypatch.setattr(corpus, '_http_get', get)
    with pytest.raises(LookupError, match=note):
        corpus.fetch_structured_paper('doi', '10.5555/review', sources=corpus.parse_structured_sources('pubmed'))


def test_a_rejected_pubmed_request_is_a_failure(monkeypatch):
    monkeypatch.setattr(corpus, '_http_get', lambda url, params=None, **_kwargs: _response(400))
    with pytest.raises(corpus.SourceUnavailable, match='HTTP 400'):
        corpus.fetch_structured_paper('pmid', '123', sources=corpus.parse_structured_sources('pubmed'))


def test_openalex_chunk_is_within_the_documented_limit():
    assert doi_batch.OPENALEX_CHUNK <= 50


@pytest.mark.parametrize('header,wait', [('Wed, 21 Oct 2099 07:28:00 GMT', 61), ('5', 6), ('soon', None), (None, None)])
def test_a_crossref_retry_after_in_any_form_is_a_rate_limit(monkeypatch, header, wait):
    from refchecker.checkers.crossref import CrossRefReferenceChecker
    checker, waits = CrossRefReferenceChecker(), []

    class Limited:
        status_code = 429
        headers = {'Retry-After': header} if header else {}
    monkeypatch.setattr(checker, '_get', lambda *args, **kwargs: Limited())
    monkeypatch.setattr('refchecker.checkers.crossref.time.sleep', waits.append)
    assert checker._get_work_by_doi_uncached('10.5555/a') is None
    assert checker._search_works_uncached('imaginary shunts') == []
    assert checker._search_works_bibliographic_uncached('imaginary shunts') == []
    assert len(waits) == 3 * checker.max_retries
    if wait:
        assert set(waits) == {wait}
