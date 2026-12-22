"""Occupied-locator check, DOI provenance and the pre-indexing-era flag.

All three are descriptive export columns: they never change an outcome or
verdict. Lookups are replaced on the checker instance: no network.
"""

import xml.etree.ElementTree as ET

import pytest

from refchecker.core import corpus
from refchecker.core import locator_check as lc
from refchecker.core import research_export as rx

CONTEXT = {'paper_id': 'p1', 'input_spec': 'doi:10.1000/p1', 'paper_title': 'Citing', 'paper_year': 2024}
UNVERIFIED = [{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}]
ANSWERED = {'queried': ['crossref', 'openalex', 'pubmed'], 'failed': []}


@pytest.mark.parametrize('raw, expected', [
    ('Roe A. An example study of widgets. J Example Stud. 1971;48:214.', ('48', '214')),
    ('Doe J. Title. J Vasc Interv Radiol. 2015 Mar;26(2):123-130.', ('26', '123')),
    ('Doe J. Title. Eur Heart J. 2019;40(Suppl 1):e123.', ('40', 'e123')),
    ('Doe J, Roe K. Title. J Vasc Interv Radiol 26 (2015) 123-130.', ('26', '123')),
    ('Doe, J. (2015). Title. Journal of Tests, 26(2), 123-130.', ('26', '123')),
    ('Doe J. A book. Boston: Little, Brown; 1983.', ('', '')),
])
def test_cited_locator_from_the_citation_string(raw, expected):
    venue, volume, page = lc.cited_locator({'raw_text': raw, 'venue': 'Some Journal'})
    assert (volume, page) == expected


def test_structured_locator_fields_take_precedence():
    reference = {'venue': 'Example Letters', 'cited_volume': '12', 'cited_first_page': '301-305',
                 'raw_text': 'Doe (2021) A title Example Letters'}
    assert lc.cited_locator(reference) == ('Example Letters', '12', '301')


def _checker(pubmed=None, crossref=None):
    checker = lc.LocatorChecker(pubmed=object())

    def lookup(result):
        def call(venue, volume, page):
            if isinstance(result, Exception):
                raise result
            return list(result or [])
        return call

    checker._pubmed_records = lookup(pubmed)
    checker._crossref_records = lookup(crossref)
    return checker


REFERENCE = {'title': 'A synthetic study of imaginary widgets', 'venue': 'Example Letters',
             'cited_volume': '12', 'cited_first_page': '301', 'raw_text': ''}
OTHER = {'title': 'Unrelated observations on fictional gadgets', 'doi': '10.5555/example.2021.0001',
         'source': 'pubmed'}


def test_an_occupied_locator_names_the_article_that_is_there():
    result = _checker(pubmed=[OTHER]).check(REFERENCE)
    assert result['locator_check'] == 'occupied'
    assert result['locator_occupied_by_title'] == OTHER['title']
    assert result['locator_occupied_by_doi'] == OTHER['doi']
    assert result['locator_source'] == 'pubmed'
    assert result['locator_title_similarity'] is not None and result['locator_title_similarity'] < 0.9


def test_crossref_is_asked_when_pubmed_has_nothing_or_fails():
    crossref_hit = dict(OTHER, source='crossref')
    assert _checker(pubmed=[], crossref=[crossref_hit]).check(REFERENCE)['locator_source'] == 'crossref'
    assert _checker(pubmed=RuntimeError('429'), crossref=[crossref_hit]).check(REFERENCE)['locator_check'] == 'occupied'


def test_free_only_when_every_lookup_answered():
    assert _checker(pubmed=[], crossref=[]).check(REFERENCE)['locator_check'] == 'free'
    assert _checker(pubmed=RuntimeError('timeout'), crossref=[]).check(REFERENCE)['locator_check'] == 'failed'
    assert _checker(pubmed=RuntimeError('x'), crossref=RuntimeError('y')).check(REFERENCE)['locator_check'] == 'failed'


def test_not_applicable_without_a_full_locator():
    checker = _checker(pubmed=[OTHER])
    assert checker.check({'title': 'x', 'venue': 'Example Letters', 'raw_text': 'no locator here'})['locator_check'] == \
        'not_applicable'
    assert checker.check({'title': 'x', 'venue': '', 'cited_volume': '1', 'cited_first_page': '2'})['locator_check'] == \
        'not_applicable'


def test_journal_comparison_accepts_nlm_abbreviations():
    assert lc._same_journal('J Vasc Interv Radiol', ['Journal of Vascular and Interventional Radiology'])
    assert lc._same_journal('Ann Example Med', ['Annals of Example Medicine'])
    assert not lc._same_journal('Example Letters', ['Journal of Vascular and Interventional Radiology'])


def test_the_check_runs_only_for_unmatched_rows_and_never_changes_the_verdict():
    checker = _checker(pubmed=[OTHER])
    unmatched = rx.build_reference_row(CONTEXT, 1, dict(REFERENCE), UNVERIFIED, None, None, ANSWERED)
    assert unmatched['locator_check'] == 'not_checked'
    before = {key: unmatched[key] for key in ('outcome', 'verdict', 'flagged', 'flag_basis')}
    rx.apply_locator_check(unmatched, REFERENCE, checker)
    assert unmatched['locator_check'] == 'occupied'
    assert {key: unmatched[key] for key in before} == before

    matched_data = {'title': REFERENCE['title'], 'year': 2021, 'venue': 'Example Letters',
                    'authors': [{'name': 'A Doe'}], 'externalIds': {'DOI': '10.1/x'}}
    verified = rx.build_reference_row(CONTEXT, 2, dict(REFERENCE), [], 'https://doi.org/10.1/x', matched_data, ANSWERED)
    rx.apply_locator_check(verified, REFERENCE, checker)
    assert verified['outcome'] == 'verified' and verified['locator_check'] == 'not_checked'

    broken = rx.build_reference_row(CONTEXT, 3, dict(REFERENCE), UNVERIFIED, None, None, ANSWERED)

    class Broken:
        def check(self, reference):
            raise RuntimeError('boom')

    rx.apply_locator_check(broken, REFERENCE, Broken())
    assert broken['locator_check'] == 'failed' and broken['outcome'] == unmatched['outcome']


def test_locator_columns_are_exported_and_retried():
    for column in lc.LOCATOR_COLUMNS:
        assert column in rx.REFERENCE_COLUMNS and column in rx.VERIFICATION_COLUMNS
    row = rx.build_reference_row(CONTEXT, 1, dict(REFERENCE), UNVERIFIED, None, None, ANSWERED)
    assert (row['ref_volume'], row['ref_first_page']) == ('12', '301')
    rebuilt = rx.reference_from_row({key: value for key, value in row.items() if key != 'reference_input'})
    assert lc.cited_locator(rebuilt) == ('Example Letters', '12', '301')


@pytest.mark.parametrize('reference, matched_id, expected', [
    ({'doi': '10.1/a'}, '', 'cited'),
    ({'doi': '10.1/a', 'doi_source': 'cited'}, '', 'cited'),
    ({'doi': '10.1/a', 'crossref_doi_asserted_by': 'publisher'}, '', 'publisher'),
    ({'doi': '10.1/a', 'crossref_doi_asserted_by': 'crossref'}, 'doi:10.1/a', 'crossref'),
    ({'doi': ''}, 'doi:10.1/b', 'matched'),
    ({'doi': ''}, 'pmid:123', ''),
])
def test_doi_source(reference, matched_id, expected):
    assert rx.doi_source(reference, matched_id) == expected


def test_doi_source_column_for_a_matched_reference():
    matched_data = {'title': 'A paper', 'year': 2020, 'venue': 'J', 'authors': [{'name': 'A B'}],
                    'externalIds': {'DOI': '10.1/found'}}
    row = rx.build_reference_row(CONTEXT, 1, {'title': 'A paper', 'raw_text': 'A paper'}, [],
                                 'https://doi.org/10.1/found', matched_data, ANSWERED)
    assert row['ref_doi_source'] == 'matched'


@pytest.mark.parametrize('year, expected', [(1962, True), (1965, True), (1966, False), (2020, False),
                                            (None, None), ('n.d.', None)])
def test_pre_indexing_era(year, expected):
    row = rx.build_reference_row(CONTEXT, 1, {'title': 'Old work', 'year': year, 'raw_text': ''}, UNVERIFIED,
                                 None, None, ANSWERED)
    assert row['pre_indexing_era'] is expected


def test_jats_and_crossref_references_keep_the_cited_locator_and_doi_provenance():
    jats = ET.fromstring(
        '<ref><element-citation publication-type="journal"><person-group><name><surname>Roe</surname>'
        '<given-names>A</given-names></name></person-group><article-title>An example study</article-title>'
        '<source>J Example Stud</source><year>1971</year><volume>48</volume><fpage>214</fpage>'
        '<pub-id pub-id-type="doi">10.5555/x</pub-id></element-citation></ref>')
    reference = corpus.parse_jats_reference(jats)
    assert (reference['cited_volume'], reference['cited_first_page'], reference['doi_source']) == ('48', '214', 'cited')
    assert 'volume' not in reference and 'pages' not in reference  # no checker compares them

    deposited = corpus._crossref_reference({'article-title': 'An example study', 'journal-title': 'J Example Stud',
                                             'volume': '48', 'first-page': '214', 'year': '1971',
                                             'DOI': '10.5555/x', 'doi-asserted-by': 'crossref'})
    assert (deposited['cited_volume'], deposited['cited_first_page']) == ('48', '214')
    assert rx.doi_source(deposited) == 'crossref'


@pytest.mark.parametrize('page, pages, inside', [
    ('214', '210-19', True), ('214', '210-219', True), ('209', '210-19', False), ('305', '301-308', True),
    ('S45', 'S40-S50', True), ('45', 'S40-S50', False), ('e123', 'e123', True), ('1234A', '1234A', True),
    ('1234', '1234A', False), ('12', '', False), ('', '1-10', False),
])
def test_page_in_range(page, pages, inside):
    assert lc.page_in_range(page, pages) is inside


class FakePubMed:
    """ESearch/ESummary stand-in: a journal volume of three articles."""

    VOLUME = [
        {'pmid': '1', 'volume': '48', 'pages': '201-9', 'title': 'First fictional article of the volume'},
        {'pmid': '2', 'volume': '48', 'pages': '210-19', 'title': 'Second fictional article of the volume',
         'doi': '10.5555/example-48-210'},
        {'pmid': '3', 'volume': '48', 'pages': '220-6', 'title': 'Third fictional article of the volume'},
    ]

    def __init__(self, count=None):
        self.terms = []
        self.count = count

    def _get(self, url, params):
        term = params['term']
        self.terms.append(term)
        ids = [] if '[pg]' in term else [record['pmid'] for record in self.VOLUME]
        return {'esearchresult': {'idlist': ids, 'count': str(self.count if self.count is not None else len(ids))}}

    def _esummary(self, pmids):
        return [dict(record) for record in self.VOLUME if record['pmid'] in pmids]


def test_pubmed_lookup_finds_the_article_whose_range_holds_the_cited_page():
    pubmed = FakePubMed()
    checker = lc.LocatorChecker(pubmed=pubmed)
    checker._crossref_records = lambda *args: []
    result = checker.check({'title': 'An example study of widgets', 'venue': 'J Example Stud',
                            'raw_text': 'Roe A. An example study of widgets. J Example Stud. 1971;48:214.'})
    assert result['locator_check'] == 'occupied'
    assert result['locator_occupied_by_doi'] == '10.5555/example-48-210'
    # First the article starting on the page, then the volume.
    assert pubmed.terms == ['"J Example Stud"[journal] AND 48[vi] AND 214[pg]',
                            '"J Example Stud"[journal] AND 48[vi]']


def test_a_volume_too_large_to_read_leaves_the_locator_undetermined():
    checker = lc.LocatorChecker(pubmed=FakePubMed(count=lc.PUBMED_VOLUME_LIMIT + 1))
    checker._crossref_records = lambda *args: []
    result = checker.check({'title': 'x', 'venue': 'Big Journal', 'cited_volume': '9', 'cited_first_page': '9999'})
    assert result['locator_check'] == 'failed'


def test_only_not_found_rows_are_checked():
    rate_limited = {'queried': ['crossref', 'semantic_scholar'],
                    'failed': [{'name': 'semantic_scholar', 'failure_type': 'rate_limited'}]}
    row = rx.build_reference_row(CONTEXT, 1, dict(REFERENCE), UNVERIFIED, None, None, rate_limited)
    assert row['outcome'] == 'indeterminate'
    rx.apply_locator_check(row, REFERENCE, _checker(pubmed=[OTHER]))
    assert row['locator_check'] == 'not_checked'


@pytest.mark.parametrize('reference', [
    {'title': 'An abstract', 'venue': 'J Vasc Interv Radiol', 'raw_text': 'Doe J. An abstract. J Vasc Interv Radiol. 2012;23(3 Suppl):S45.'},
    {'title': 'An abstract', 'venue': 'Eur Heart J', 'raw_text': 'Doe J. An abstract. Eur Heart J. 2019;40(Suppl 1):1234.'},
    {'title': 'An article', 'venue': 'Radiology', 'cited_volume': '290', 'cited_first_page': 'e123'},
    {'title': 'An abstract', 'venue': 'Hepatology', 'cited_volume': '62', 'cited_first_page': '1234A'},
    {'title': 'An abstract', 'venue': 'Kidney Int', 'cited_volume': '94', 'cited_first_page': '45', 'issue': 'Suppl 2'},
])
def test_supplement_pages_and_e_locators_are_not_applicable(reference):
    checker = _checker(pubmed=[], crossref=[])
    result = checker.check(reference)
    assert result['locator_check'] == 'not_applicable' and result['locator_query'] == ''


def test_the_queries_sent_are_recorded_for_audit():
    pubmed = FakePubMed()
    pubmed.VOLUME = []
    checker = lc.LocatorChecker(pubmed=pubmed)

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {'message': {'items': []}}

    class Session:
        def get(self, url, params=None, **kwargs):
            return Response()

    checker._session = Session()
    result = checker.check({'title': 'x', 'venue': 'Example Letters', 'cited_volume': '12', 'cited_first_page': '301'})
    assert result['locator_check'] == 'free'
    assert result['locator_query'] == (
        'pubmed: "Example Letters"[journal] AND 12[vi] AND 301[pg] | pubmed: "Example Letters"[journal] AND 12[vi] | '
        'crossref: query.bibliographic=Example Letters 12 301 (volume=12, page range containing 301)')
