"""Per-source query log: what each source was asked and how many records came back.

The log is descriptive (``source_queries`` in the research export) and never
changes a lookup. Sources are stubbed: no network.
"""

import pytest

from refchecker.core import research_export as rx
from refchecker.utils import source_trace as st

from tests.unit.test_pubmed_checker import (
    ANATOMY_REFERENCE, ESEARCH_EMPTY, ESEARCH_HIT, ESUMMARY, _checker, _hybrid, _NoMatch, _response,
)


class FakeSource:
    def __init__(self, result=None, exc=None):
        self.result, self.exc = result, exc

    @st.logs_query('fake', 'search')
    def search(self, query, limit=5):
        if self.exc:
            raise self.exc
        return self.result


@pytest.fixture(autouse=True)
def _no_open_log():
    st.bind_query_log(None)
    yield
    st.bind_query_log(None)


def test_nothing_is_recorded_outside_a_traced_verification():
    assert FakeSource(result=[1, 2]).search('q') == [1, 2]
    assert st.current_query_log() is None


def test_queries_hits_and_failures_are_recorded():
    log = st.open_query_log()
    FakeSource(result=[{'a': 1}, {'b': 2}]).search('two hits')
    FakeSource(result=[]).search('no hits')
    FakeSource(result=None).search('none')
    FakeSource(result={'title': 'x'}).search('one record')
    with pytest.raises(TimeoutError):
        FakeSource(exc=TimeoutError()).search('times out')
    assert [(entry['query'], entry['hits']) for entry in log] == [
        ('two hits', 2), ('no hits', 0), ('none', 0), ('one record', 1), ('times out', None)]
    assert st.format_queries(log[:2] + log[-1:]) == (
        'fake/search: two hits -> 2; fake/search: no hits -> 0; fake/search: times out -> failed')


def test_the_log_is_capped():
    log = st.open_query_log()
    source = FakeSource(result=[])
    for number in range(st.MAX_LOGGED_QUERIES + 5):
        source.search('x' * (st.MAX_QUERY_LENGTH + 50) + str(number))
    assert len(log) == st.MAX_LOGGED_QUERIES
    assert all(len(entry['query']) == st.MAX_QUERY_LENGTH for entry in log)


def test_hybrid_records_pubmed_queries_on_the_trace_and_in_the_export():
    pubmed = _checker(_response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    checker = _hybrid(semantic_scholar=_NoMatch(), crossref=_NoMatch(), openalex=_NoMatch(), pubmed=pubmed)
    reference = dict(ANATOMY_REFERENCE)
    data, errors, url = checker.verify_reference(reference)
    queries = reference['_source_trace']['queries']
    assert queries and queries[0]['source'] == 'pubmed' and queries[0]['kind'] == 'esearch'
    assert queries[0]['hits'] == 1 and '[ti]' in queries[0]['query']
    row = rx.build_reference_row({}, 1, reference, errors, url, data, reference['_source_trace'])
    assert row['source_queries'].startswith('pubmed/esearch: ') and row['source_queries'].endswith('-> 1')
    # The log is closed after the verification: later lookups on this thread
    # (for example the occupied-locator check) are not added to it.
    assert st.current_query_log() is None


def test_a_negative_pubmed_answer_shows_the_zero_hit_queries():
    pubmed = _checker(_response(200, ESEARCH_EMPTY), _response(200, ESEARCH_EMPTY))
    checker = _hybrid(crossref=_NoMatch(), pubmed=pubmed)
    reference = dict(ANATOMY_REFERENCE)
    data, errors, url = checker.verify_reference(reference)
    assert data is None
    assert reference['_source_trace']['answers']['pubmed']['state'] == 'negative'
    pubmed_queries = [entry for entry in reference['_source_trace']['queries'] if entry['source'] == 'pubmed']
    assert pubmed_queries and all(entry['hits'] == 0 for entry in pubmed_queries)


def test_source_queries_column_is_exported_and_retried():
    assert 'source_queries' in rx.REFERENCE_COLUMNS and 'source_queries' in rx.VERIFICATION_COLUMNS
    row = rx.build_reference_row({}, 1, {'title': 'x'}, [], None, None, {'queried': [], 'failed': []})
    assert row['source_queries'] == ''


# ---------------------------------------------------------------------------
# Near-miss diagnostics
# ---------------------------------------------------------------------------

CITED = {'title': 'A synthetic study of imaginary widgets in example populations', 'authors': ['A Roe', 'B Doe'],
         'year': 2019, 'venue': 'Journal of Example Studies', 'cited_volume': '48', 'cited_first_page': '214'}


def _queries(*candidates, source='crossref'):
    return [{'source': source, 'kind': 'search', 'query': 'q', 'hits': len(candidates), 'candidates': list(candidates)}]


def test_candidate_summaries_from_each_source_shape():
    crossref = {'title': ['A title'], 'author': [{'given': 'Ann', 'family': 'Roe'}], 'issued': {'date-parts': [[2019, 3]]},
                'container-title': ['Journal of Example Studies'], 'volume': '48', 'page': '210-219', 'DOI': '10.5555/X'}
    openalex = {'display_name': 'A title', 'authorships': [{'author': {'display_name': 'Ann Roe'}}],
                'publication_year': 2019, 'primary_location': {'source': {'display_name': 'J Example Stud'}},
                'doi': 'https://doi.org/10.5555/x'}
    s2 = {'title': 'A title', 'authors': [{'name': 'Ann Roe'}], 'year': 2019, 'venue': 'J Example Stud', 'paperId': 'abc'}
    dblp = {'info': {'title': 'A title', 'authors': {'author': [{'text': 'Ann Roe'}]}, 'year': '2019', 'venue': 'JES'}}
    for record in (crossref, openalex, s2, dblp):
        summary = st.candidate_summary(record)
        assert summary['title'] == 'A title' and summary['authors'] == ['Ann Roe'] and summary['year'] == 2019
    assert st.candidate_summary(crossref)['id'] == '10.5555/x'
    assert st.candidate_summary(openalex)['id'] == '10.5555/x'
    assert st.candidate_summary({'no': 'title'}) is None


def test_garbled_citation_of_a_real_work_agrees_on_most_fields():
    candidate = {'title': 'A synthetic study of imaginary widgets in example populations', 'authors': ['Ann Roe'],
                 'year': 2020, 'venue': 'Journal of Example Studies', 'volume': '48', 'pages': '210-219', 'id': '10.5555/x'}
    result = rx.near_miss(CITED, _queries(candidate))
    assert result['near_miss_source'] == 'crossref' and result['near_miss_id'] == '10.5555/x'
    assert result['near_miss_title_similarity'] >= 0.9
    assert set(result['near_miss_agree'].split(',')) >= {'title', 'first_author', 'year', 'volume', 'pages'}
    assert result['near_miss_conflict'] == ''


def test_mixed_details_agree_on_some_fields_and_conflict_on_others():
    candidate = {'title': 'Unrelated observations on fictional gadgets', 'authors': ['Ann Roe'], 'year': 2019,
                 'venue': 'Journal of Example Studies', 'volume': '48', 'pages': '300-309', 'id': '10.5555/y'}
    result = rx.near_miss(CITED, _queries(candidate))
    assert 'first_author' in result['near_miss_agree'] and 'volume' in result['near_miss_agree']
    assert 'title' in result['near_miss_conflict'] and 'pages' in result['near_miss_conflict']


def test_the_closest_candidate_is_chosen_and_nothing_similar_leaves_it_empty():
    far = {'title': 'Completely different topic', 'authors': ['Zed Zee'], 'year': 1990, 'id': 'far'}
    near = {'title': 'A synthetic study of imaginary widgets', 'authors': ['Ann Roe'], 'year': 2019, 'id': 'near'}
    assert rx.near_miss(CITED, _queries(far, near))['near_miss_id'] == 'near'
    empty = rx.near_miss(CITED, [{'source': 'pubmed', 'kind': 'esearch', 'query': 'q', 'hits': 0}])
    assert empty['near_miss_id'] == '' and empty['near_miss_title_similarity'] is None


def test_near_miss_columns_only_for_unmatched_rows():
    unverified = [{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}]
    candidate = {'title': 'A synthetic study of imaginary widgets', 'authors': ['Ann Roe'], 'year': 2019, 'id': 'near'}
    trace = {'queried': ['crossref'], 'failed': [], 'queries': _queries(candidate)}
    row = rx.build_reference_row({}, 1, dict(CITED), unverified, None, None, trace)
    assert row['outcome'] == 'not_found' and row['near_miss_id'] == 'near'
    matched = {'title': CITED['title'], 'authors': [{'name': 'Ann Roe'}], 'year': 2019, 'externalIds': {'DOI': '10.1/x'}}
    verified = rx.build_reference_row({}, 2, dict(CITED), [], 'https://doi.org/10.1/x', matched, trace)
    assert verified['outcome'] == 'verified' and verified['near_miss_id'] == ''
    for column in rx.NEAR_MISS_COLUMNS:
        assert column in rx.REFERENCE_COLUMNS and column in rx.VERIFICATION_COLUMNS


def test_hybrid_keeps_pubmed_summaries_as_candidates_for_an_unmatched_reference():
    pubmed = _checker(_response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    checker = _hybrid(semantic_scholar=_NoMatch(), crossref=_NoMatch(), openalex=_NoMatch(), pubmed=pubmed)
    # A citation whose title differs from the PubMed record: it stays unmatched.
    reference = dict(ANATOMY_REFERENCE, title='An unrelated garbled title about something else entirely')
    data, _errors, _url = checker.verify_reference(reference)
    assert data is None
    summaries = [entry for entry in reference['_source_trace']['queries'] if entry['kind'] == 'summary']
    assert summaries and summaries[0]['candidates'][0]['title']


def test_a_matched_reference_keeps_queries_but_not_candidates():
    pubmed = _checker(_response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    checker = _hybrid(semantic_scholar=_NoMatch(), crossref=_NoMatch(), openalex=_NoMatch(), pubmed=pubmed)
    reference = dict(ANATOMY_REFERENCE)
    data, _errors, _url = checker.verify_reference(reference)
    assert data is not None
    queries = reference['_source_trace']['queries']
    assert queries and not any('candidates' in entry for entry in queries)
