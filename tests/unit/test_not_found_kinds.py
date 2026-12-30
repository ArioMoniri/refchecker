"""Kinds of "not found", translated titles and merged deposits. All citations are invented."""

from unittest.mock import patch

import pytest
import requests

from refchecker.checkers import deposit_merge
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.checkers.locator_match import find_by_locator, same_first_author
from refchecker.core import not_found_kind as nfk
from refchecker.core import research_export as rx
from refchecker.core.locator_check import LocatorChecker, cited_locator
from refchecker.core.hallucination_policy import (
    build_hallucination_error_entry, count_raw_errors, pre_screen_hallucination,
)
from refchecker.utils.bibtex_parser import parse_bibtex_references
from refchecker.utils.plaintext_reference_parser import parse_citation_string

from tests.unit.test_doi_title_repair import DOI, _codes, _hybrid, _offline, _record  # noqa: F401


class _NoMatch:
    def __init__(self):
        self.calls = 0

    def verify_reference(self, reference):
        self.calls += 1
        return None, [], None


class _Fails(_NoMatch):
    def verify_reference(self, reference):
        raise requests.exceptions.Timeout('timed out')


def _verify(raw, checker=None, **fields):
    reference = parse_citation_string(raw) or {'title': '', 'authors': [], 'year': None, 'venue': '', 'doi': '', 'raw_text': raw}
    reference.update(fields)
    checker = checker or _hybrid(semantic_scholar=_NoMatch(), openalex=_NoMatch())
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'):
        data, errors, url = checker.verify_reference(reference)
    row = rx.build_reference_row({}, 1, reference, errors, url, data, reference.get('_source_trace'))
    return reference, data, errors, row


# ---------------------------------------------------------------------------
# Not a public work
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('raw,code,words', [
    ('Alder B. Personal communication, March 2015.', 'personal_communication', 'Personal communication'),
    ('Alder B, Birch C. Imaginary shunts (personal communication). 2015.', 'personal_communication', 'personal communication'),
    ('Alder B. Personal communication with Dr C Birch, 2015.', 'personal_communication', 'Personal communication'),
    ('Alder B, Birch C. Unpublished data. Example Hospital, 2014.', 'unpublished_data', 'Unpublished data'),
    ('Alder B. Imaginary shunts. Unpublished observations, 2014.', 'unpublished_data', 'Unpublished observations'),
    ('Data on file, Example Medical Inc, 2016.', 'data_on_file', 'Data on file'),
    ('Example Medical. Data on file. 2016.', 'data_on_file', 'Data on file'),
    ('Example Agency. Approval letter: imaginary device. 2012.', 'approval_letter', 'Approval letter'),
    ('Example Agency. Clearance letter for the imaginary shunt. 2012.', 'approval_letter', 'Clearance letter'),
])
def test_not_a_public_work(raw, code, words):
    s2 = _NoMatch()
    reference, data, errors, row = _verify(raw, _hybrid(semantic_scholar=s2))
    assert s2.calls == 0 and data is None
    assert (row['outcome'], row['outcome_reason'], row['outcome_reason_text']) == ('not_a_public_work', code, words)
    assert not row['flagged'] and row['n_sources_negative'] == 0 and row['sources_queried'] == []
    assert 'semantic_scholar:not_applicable(not_a_public_work)' in row['source_answers']
    assert errors[0]['unverified_reason'].startswith(f'Not a public work: the citation says \u201c{words}\u201d')
    entry = build_hallucination_error_entry(errors, reference)
    assert pre_screen_hallucination(entry) == ('skip', None)


@pytest.mark.parametrize('raw', [
    'Alder B. Personal communication devices in a fictional clinic. J Example Stud. 2015;10(2):100-5.',
    'Alder B. Unpublished data in imaginary systematic reviews. J Example Stud. 2015;10(2):100-5.',
    'Alder B. Unpublished data in imaginary systematic reviews. Example Press, 2015.',
    'Alder B. Personal communication. J Example Stud. 2015;10(2):100-5.',
    'Alder B. Personal communication. J Example Stud. 2015.',
    f'Alder B. Personal communication. 2015. doi:{DOI}',
    'Alder B. Data on file. https://example.org/data, 2015.',
    'Alder B. Imaginary shunts. In press, 2015.',
    'Alder B, Birch C. Barriers to care, personal communication, and trust. J Example Stud. 2015.',
    'Alder B. Publication bias: effect of unpublished data, unpublished data, and results. J Example Stud. In press 2015',
])
def test_a_marker_in_the_topic_or_with_a_locator_is_searched(raw):
    reference = parse_citation_string(raw)
    assert nfk.not_public_cue(reference) is None


@pytest.mark.parametrize('raw', [
    'Alder B, Birch C. Invented outcomes of a randomised trial (unpublished data). J Example Stud. 2015.',
    'Alder B, Birch C. Invented outcomes of a randomised trial. J Example Stud. 2015. Unpublished data.',
])
def test_a_marker_does_not_take_a_journal_citation_out_of_the_check(raw):
    s2 = _NoMatch()
    _reference, _data, errors, row = _verify(raw, _hybrid(semantic_scholar=s2))
    assert s2.calls == 1 and (row['outcome'], row['flagged']) == ('not_found', True)
    assert row['outcome_reason'] == 'unpublished_data'  # recorded, but it excuses nothing
    assert 'unverified_kind' not in errors[0]


@pytest.mark.parametrize('field', ['note', 'howpublished'])
def test_the_marker_in_a_bibtex_note(field):
    from refchecker.utils.bibtex_parser import parse_bibtex_references
    reference = parse_bibtex_references(
        '@misc{c, title={Lunar shunts}, author={Alder, B}, %s={Personal communication}, year={2015}}' % field)[0]
    assert nfk.not_public_cue(reference).code == 'personal_communication'


def test_the_marker_in_a_structured_reference():
    reference = {'title': 'Imaginary shunts', 'venue': 'unpublished data', 'authors': ['Alder B'], 'year': 2014,
                 'raw_text': '', 'doi': ''}
    assert nfk.not_public_cue(reference).code == 'unpublished_data'
    assert nfk.not_public_cue(dict(reference, doi=DOI)) is None


# ---------------------------------------------------------------------------
# Not found, often not indexed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('raw,code,text', [
    ('Alder B, Birch C. Imaginary shunts in a fictional cohort. J Example Radiol. 2015;10(2):100-5. Japanese.',
     'language_marker', 'Japanese'),
    ('Alder B, Birch C. Imaginary shunts in a fictional cohort [in German]. J Example Radiol. 2015;10(2):100-5.',
     'language_marker', '[in German]'),
    ('Alder B, Birch C. Principles of imaginary shunts. Berlin: Springer; 2014.', 'publisher_place', 'Springer, Berlin'),
    ('Alder B, Birch C. Principles of imaginary shunts. Report No. EX-1234. Example Institute, 2014.',
     'report_number', 'EX-1234'),
])
def test_not_indexed_expected(raw, code, text):
    reference, _data, errors, row = _verify(raw)
    assert (row['outcome'], row['outcome_reason'], row['outcome_reason_text']) == ('not_indexed_expected', code, text)
    # The evidence of absence survives, and the reference stays a candidate.
    assert row['flagged'] and row['flag_basis'] == 'not_indexed_expected'
    assert row['n_sources_negative'] >= 2 and 'semantic_scholar:negative' in row['source_answers']
    assert errors[0]['unverified_kind'] == 'not_indexed_expected'
    assert errors[0]['unverified_reason'].startswith('Not found. The sources searched often do not hold')
    entry = build_hallucination_error_entry(errors, reference)
    assert pre_screen_hallucination(entry)[0] != 'skip'


@pytest.mark.parametrize('raw', [
    'Alder B, Birch C. Japanese encephalitis in a fictional cohort. J Example Radiol. 2015;10(2):100-5.',
    'Alder B, Birch C. Teaching imaginary shunts in Spanish. J Example Radiol. 2015;10(2):100-5.',
    'Alder B, Birch C. Imaginary Shunts: Outcomes in a fictional cohort. J Example Radiol. 2015;10(2):100-5.',
    'Alder B, Birch C. Outcomes in women (Japanese) and men. J Example Radiol. 2015;10(2):100-5.',
])
def test_plain_not_found(raw):
    _reference, _data, errors, row = _verify(raw)
    assert row['outcome'] == 'not_found' and not row['outcome_reason'] and 'unverified_kind' not in errors[0]


def test_a_failed_source_stays_indeterminate():
    raw = 'Alder B, Birch C. Principles of imaginary shunts. Berlin: Springer; 2014.'
    _reference, _data, errors, row = _verify(raw, _hybrid(semantic_scholar=_Fails(), openalex=_NoMatch()))
    assert row['outcome'] == 'indeterminate' and not row['flagged'] and 'unverified_kind' not in errors[0]


#: conftest.py turns the place lookup off; these tests give it a stub PubMed.
PLACE_LOOKUP = LocatorChecker._pubmed_records


class _Occupied(_NoMatch):
    """PubMed that holds another article at the cited place."""

    def records_at_locator(self, *_place):
        return []

    def _get(self, _url, _params):
        return {'esearchresult': {'count': '1', 'idlist': ['9']}}

    def _esummary(self, _pmids):
        return [{'title': 'Thickness of invented barriers', 'volume': '10', 'pages': '100-5', 'doi': '',
                 'authors': [{'name': 'E. Elm'}]}]


def test_an_occupied_place_takes_the_excuse_away_on_every_path(monkeypatch):
    monkeypatch.setattr(LocatorChecker, '_pubmed_records', PLACE_LOOKUP)
    raw = 'Alder B, Birch C. Imaginary shunts in a fictional cohort. J Example Radiol. 2015;10(2):100-5. Japanese.'
    _reference, _data, errors, row = _verify(raw, _hybrid(semantic_scholar=_NoMatch(), pubmed=_Occupied()))
    assert 'unverified_kind' not in errors[0]
    assert 'Another article stands at the cited journal, volume and page: \u201cThickness of' in errors[0]['error_details']
    assert (row['outcome'], row['outcome_reason'], row['flagged']) == ('not_found', '', True)


def test_an_occupied_place_is_plain_not_found():
    raw = 'Alder B, Birch C. Imaginary shunts in a fictional cohort. J Example Radiol. 2015;10(2):100-5. Japanese.'
    reference, _data, _errors, row = _verify(raw)

    class Occupied:
        def check(self, _reference):
            return {'locator_check': 'occupied', 'locator_occupied_by_title': 'Another invented article'}
    rx.apply_locator_check(row, reference, Occupied())
    assert (row['outcome'], row['outcome_reason'], row['flag_basis']) == ('not_found', '', 'not_found')


def test_a_likely_verdict_still_wins():
    row = {'outcome': 'not_indexed_expected', 'hallucination_verdict': 'LIKELY'}
    rx.apply_flag(row)
    assert row['flag_basis'] == 'hallucination_likely'


def test_counts_add_up_and_the_old_not_found_is_the_sum():
    raws = [
        'Alder B, Birch C. Imaginary shunts in a fictional cohort. J Example Radiol. 2015;10(2):100-5.',
        'Alder B, Birch C. Principles of imaginary shunts. Berlin: Springer; 2014.',
        'Alder B. Personal communication, 2015.',
        'Alder B, Birch C. J Example Radiol. 2015;10(2):100-5.',
    ]
    rows = [_verify(raw)[3] for raw in raws]
    assert [row['outcome'] for row in rows] == ['not_found', 'not_indexed_expected', 'not_a_public_work', 'not_checked']
    assert rows[3]['info_codes'] == ['unparsed_reference'] and rows[3]['error_codes'] == [] and not rows[3]['flagged']
    paper = rx.summarize_paper({'status': 'ok'}, rows)
    counted = ('n_verified', 'n_not_found', 'n_indeterminate', 'n_not_checked', 'n_not_a_public_work', 'n_not_indexed_expected')
    assert sum(paper[name] for name in counted) == paper['n_references'] == 4
    overall = rx.build_summary([paper], rows)['overall']
    assert overall['not_found_or_not_indexed'] == 2 and overall['not_a_public_work'] == 1


def test_an_unreadable_citation_is_not_searched():
    s2 = _NoMatch()
    reference, _data, errors, _row = _verify('Alder B, Birch C. J Example Radiol. 2015;10(2):100-5.',
                                             _hybrid(semantic_scholar=s2))
    assert s2.calls == 0 and errors[0]['error_details'] == nfk.UNPARSED_SENTENCE
    assert pre_screen_hallucination(build_hallucination_error_entry(errors, reference)) == ('skip', None)


# ---------------------------------------------------------------------------
# Translated titles
# ---------------------------------------------------------------------------

GERMAN = ('Alder B, Birch C. Ergebnisse der Anlage von erfundenen Shunts bei einer Kohorte. '
          'J Example Radiol. 2015;10(2):100-5.')


def _pubmed_record(**changes):
    record = {
        'title': 'Results of invented shunts in a cohort', 'title_is_translation': True,
        'vernacular_title': 'Ergebnisse der Anlage von erfundenen Shunts bei einer Kohorte', 'language': ['ger'],
        'authors': [{'name': 'B. Alder'}, {'name': 'C. Birch'}], 'year': 2015, 'venue': 'Journal of Example Radiology',
        'journal_abbrev': 'J Example Radiol', 'volume': '10', 'pages': '100-5', 'pmid': '1',
        'externalIds': {'PubMed': '1'}, 'url': 'https://pubmed.ncbi.nlm.nih.gov/1/',
    }
    record.update(changes)
    return record


class _PubMed(_NoMatch):
    def __init__(self, records=(), error=None):
        super().__init__()
        self.records, self.error, self.asked = list(records), error, []

    def records_at_locator(self, *place):
        self.asked.append(place)
        if self.error:
            raise self.error
        return self.records


def test_a_translated_title_matches_by_its_place():
    pubmed = _PubMed([_pubmed_record()])
    _reference, data, errors, row = _verify(GERMAN, _hybrid(semantic_scholar=_NoMatch(), pubmed=pubmed))
    assert pubmed.asked == [('J Example Radiol', '10', '100', 2015)]
    assert data['pmid'] == '1' and _codes(errors) == ['matched_by_locator']
    assert (row['outcome'], row['verdict'], row['matched_by']) == ('verified', 'verified', 'locator')
    assert row['title_similarity'] < 0.8 and row['info_codes'] == ['matched_by_locator']
    assert 'pubmed:matched' in row['source_answers']
    assert count_raw_errors(errors) == (0, 0, 0)


@pytest.mark.parametrize('changes', [
    {'authors': [{'name': 'C. Birch'}, {'name': 'B. Alder'}]},  # the cited first author is not the first
    {'year': 2014}, {'volume': '11'}, {'pages': '98-105'}, {'venue': 'Annals of Fictional Surgery', 'journal_abbrev': ''},
    {'vernacular_title': 'Unterschiedliche Messwerte nach fiktiver Bestrahlung'},
])
def test_every_field_must_agree(changes):
    assert find_by_locator(parse_citation_string(GERMAN), _PubMed([_pubmed_record(**changes)])) is None


def test_two_records_at_one_place_are_no_match():
    assert find_by_locator(parse_citation_string(GERMAN), _PubMed([_pubmed_record(), _pubmed_record(pmid='2')])) is None


def test_an_english_title_without_a_marker_is_not_looked_up_by_place():
    pubmed = _PubMed([_pubmed_record()])
    raw = 'Alder B, Birch C. Imaginary shunts in a fictional cohort. J Example Radiol. 2015;10(2):100-5.'
    _reference, data, _errors, row = _verify(raw, _hybrid(semantic_scholar=_NoMatch(), pubmed=pubmed))
    assert pubmed.asked == [] and data is None and row['outcome'] == 'not_found'


def test_a_bracketed_title_and_a_record_of_another_work():
    raw = 'Alder B, Birch C. [Results of invented shunts in a group of patients]. J Example Radiol. 2015;10(2):100-5.'
    assert find_by_locator(parse_citation_string(raw), _PubMed([_pubmed_record()]))
    other = _pubmed_record(title='Measuring the thickness of fictional barriers')
    assert find_by_locator(parse_citation_string(raw), _PubMed([other])) is None


def test_a_failed_place_lookup_is_not_a_negative_answer():
    pubmed = _PubMed(error=requests.exceptions.Timeout('timed out'))
    _reference, _data, _errors, row = _verify(GERMAN, _hybrid(semantic_scholar=_NoMatch(), pubmed=pubmed))
    assert row['outcome'] == 'indeterminate' and 'pubmed:failed(timeout)' in row['source_answers']


# ---------------------------------------------------------------------------
# Possible merge of two deposited references
# ---------------------------------------------------------------------------

OTHER_TITLE = 'Thickness of invented barriers after simulated exposure'


def _deposit(**changes):
    reference = {'title': OTHER_TITLE, 'authors': ['Alder', 'et al.'], 'year': 2015, 'venue': 'J Example Radiol',
                 'journal': 'J Example Radiol', 'doi': DOI, 'url': f'https://doi.org/{DOI}', 'raw_text': '',
                 'raw_text_synthesized': True, 'deposit_source': 'crossref_deposited', 'type': 'non-arxiv'}
    reference.update(changes)
    return reference


def _other(**changes):
    return _record(**{'DOI': '10.5555/example.2', 'title': [OTHER_TITLE],
                      'author': [{'given': 'E.', 'family': 'Elm'}], **changes})


def _verify_deposit(reference, search):
    data, errors, _url = _hybrid(_record(), search=search).verify_reference(reference)
    return errors, rx.build_reference_row({}, 1, reference, errors, None, data, reference['_source_trace'])


def test_possible_deposit_merge():
    reference = _deposit()
    errors, row = _verify_deposit(reference, [_other()])
    assert _codes(errors) == ['possible_deposit_merge']
    assert 'Possible' in errors[0]['warning_details'] and 'heck the printed article' in errors[0]['warning_details']
    assert (row['outcome'], row['verdict'], row['flagged']) == ('verified', 'verified_with_warnings', False)
    assert (row['merge_title'], row['merge_doi'], row['merge_source']) == (OTHER_TITLE, '10.5555/example.2', 'CrossRef')
    assert row['matched_id'] == f'doi:{DOI}' and reference['title'] == OTHER_TITLE
    assert pre_screen_hallucination(build_hallucination_error_entry(errors, reference)) == ('skip', None)


@pytest.mark.parametrize('reference,search', [
    (_deposit(deposit_source=''), [_other()]),                                             # not a deposit
    (_deposit(), [_other(author=[{'given': 'B.', 'family': 'Alder'}])]),                   # the same author wrote both
    (_deposit(), [_other(DOI=DOI)]),                                                       # one work
    (_deposit(), [_other(title=['Some other invented work'])]),                            # the title is nowhere
    (_deposit(year=2010), [_other()]),
    (_deposit(authors=['Alder B', 'Birch C']), [_other(author=[                            # a cited author wrote the titled work
        {'given': 'E.', 'family': 'Elm'}, {'given': 'B.', 'family': 'Alder'}, {'given': 'C.', 'family': 'Birch'}])]),
    (_deposit(), []),
])
def test_no_merge(reference, search):
    errors, _row = _verify_deposit(reference, search)
    assert 'title' in _codes(errors) and 'possible_deposit_merge' not in _codes(errors)


@pytest.mark.parametrize('authors', [
    ['Dogwood', 'et al.'],
    ['Alder Z', 'Quill Q', 'Rook R'],  # only a common surname agrees
])
def test_no_merge_when_the_doi_has_other_authors(authors):
    errors, _row = _verify_deposit(_deposit(authors=authors), [_other()])
    assert _codes(errors) == ['author', 'doi']  # compared with the work of that title, not with the DOI's
    assert 'belongs to a different work' in errors[1]['error_details']


def test_no_merge_when_the_search_fails():
    checker = _hybrid(_record())
    checker.crossref._search_works_uncached = lambda *a, **k: checker.crossref._note_lookup_failure('429') or []
    _data, errors, _url = checker.verify_reference(_deposit())
    assert 'title' in _codes(errors) and deposit_merge.WARNING_CODE not in _codes(errors)


# ---------------------------------------------------------------------------
# Who wrote the article at the cited place
# ---------------------------------------------------------------------------

BRACKETED = ('Alder B, Birch C. [Assessment of an imaginary barrier in fictional persons]. '
             'J Example Radiol. 2015;10(2):100-5. German.')
CROSSREF_LOOKUP = LocatorChecker._crossref_records


class _AtPlace(_NoMatch):
    """PubMed that lists the given records at the cited place."""

    def __init__(self, *records):
        super().__init__()
        self.records = list(records)

    def records_at_locator(self, *_place):
        return []

    def _get(self, _url, _params):
        return {'esearchresult': {'count': str(len(self.records)), 'idlist': [str(n) for n in range(len(self.records))]}}

    def _esummary(self, _pmids):
        return self.records


def _place_result(monkeypatch, pubmed, raw=BRACKETED):
    monkeypatch.setattr(LocatorChecker, '_pubmed_records', PLACE_LOOKUP)
    reference, _data, errors, row = _verify(raw, _hybrid(semantic_scholar=_NoMatch(), pubmed=pubmed))
    rx.apply_locator_check(row, reference, LocatorChecker(pubmed=pubmed))
    return errors[0], row


@pytest.mark.parametrize('raw', [BRACKETED, BRACKETED.replace('2015;', '2016;')])
def test_an_article_by_the_cited_first_author_is_not_another_article(monkeypatch, raw):
    entry, row = _place_result(monkeypatch, _AtPlace(_pubmed_record()), raw)
    assert entry['unverified_kind'] == 'not_indexed_expected'
    assert 'An article whose first author has the same surname stands at the cited journal, volume and page under a different title: ' \
           '\u201cResults of invented shunts in a cohort\u201d' in entry['unverified_reason']
    assert 'nother article' not in str(entry)
    assert (row['outcome'], row['locator_check'], row['locator_same_first_author'], row['flagged']) == (
        'not_indexed_expected', 'occupied', True, True)


def test_the_cited_first_authors_article_is_named_when_two_share_the_page(monkeypatch):
    other = _pubmed_record(title='Assessment of an invented barrier in persons', authors=[{'name': 'E. Elm'}])
    entry, _row = _place_result(monkeypatch, _AtPlace(other, _pubmed_record()))
    assert 'Results of invented shunts' in entry['unverified_reason']


@pytest.mark.parametrize('authors,same,words', [
    ([{'name': 'C. Birch'}, {'name': 'B. Alder'}], False, 'Another article stands'),
    ([], None, 'An article whose authors could not be compared stands'),
])
def test_other_or_unknown_authors_take_the_excuse_away(monkeypatch, authors, same, words):
    entry, row = _place_result(monkeypatch, _AtPlace(_pubmed_record(authors=authors)))
    assert 'unverified_kind' not in entry and words in entry['error_details']
    assert (row['outcome'], row['locator_same_first_author']) == ('not_found', same)


def test_crossref_alone_names_the_authors_too(monkeypatch):
    asked = []

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {'message': {'items': [{
                'DOI': '10.5555/g', 'title': ['Bewertung einer erfundenen Barriere bei Patienten'],
                'container-title': ['J Example Radiol'], 'volume': '10', 'page': '100-105',
                'author': [{'given': 'B.', 'family': 'Alder'}]}]}}

    def get(_url, params=None, **_kwargs):
        asked.append(params)
        return Response()
    monkeypatch.setattr(LocatorChecker, '_crossref_records', CROSSREF_LOOKUP)
    monkeypatch.setattr(requests, 'get', get)
    entry, row = _place_result(monkeypatch, _AtPlace())
    assert 'author' in asked[0]['select'].split(',')
    assert entry['unverified_kind'] == 'not_indexed_expected' and 'first author has the same surname' in entry['unverified_reason']
    assert (row['locator_source'], row['locator_same_first_author']) == ('crossref', True)


@pytest.mark.parametrize('cited,found,same', [
    ('van der Berg J', 'J. van der Berg', True), ('M\u00fcller K', 'K. Mueller', True), ('Muller K', 'K. M\u00fcller', True),
    ('Alder B', 'B. Birch', False), ('', 'B. Alder', None),
])
def test_first_authors_are_compared_by_surname(cited, found, same):
    assert same_first_author([cited], [{'name': found}]) is same


def test_a_surname_with_a_particle_matches_by_place():
    raw = GERMAN.replace('Alder B', 'van der Berg B')
    record = _pubmed_record(authors=[{'name': 'B. van der Berg'}, {'name': 'C. Birch'}])
    assert find_by_locator(parse_citation_string(raw), _PubMed([record])) is record


@pytest.mark.parametrize('note,marker', [('in German', 'in German'), ('Japanese', 'Japanese'),
                                         ('Article in French. Unpublished', 'Article in French'), ('Japanese patients only', '')])
def test_a_language_in_a_bibtex_note(note, marker):
    entry = ('@article{a,title={Lunar shunts in patients},author={Alder, B},journal={J Example Stud},volume={10},'
             'pages={1--5},note={' + note + '},year={2015}}')
    reference = parse_bibtex_references(entry)[0]
    assert [tuple(cue) for cue in nfk.indexing_cues(reference)] == ([('language_marker', marker)] if marker else [])
    assert cited_locator(reference) == ('J Example Stud', '10', '1')


@pytest.mark.parametrize('text', [
    '\u5c71\u7530\u592a\u90ce, \u9234\u6728\u82b1\u5b50. \u67b6\u7a7a\u306e\u88c5\u7f6e\u306e\u52b9\u679c. \u65e5\u672c\u4f8b\u5b66\u4f1a\u8a8c 2018; 12: 45-50.',
    '\u0418\u0432\u0430\u043d\u043e\u0432 \u0418.\u0418., \u041f\u0435\u0442\u0440\u043e\u0432 \u041f.\u041f. \u0412\u044b\u043c\u044b\u0448\u043b\u0435\u043d\u043d\u044b\u0435 \u043f\u0440\u0438\u0431\u043e\u0440\u044b. \u0412\u0435\u0441\u0442\u043d\u0438\u043a. 2017. \u0422. 5. \u0421. 12-18.',
])
@pytest.mark.parametrize('details', ['Paper not found by any checker', 'crossref timed out'])
def test_a_citation_that_was_not_read_into_fields_says_so(text, details):
    from refchecker.core.hallucination_policy import build_hallucination_error_entry, pre_screen_hallucination
    from refchecker.core.not_found_kind import describe_unmatched
    from refchecker.utils.plaintext_reference_parser import parse_reference_text
    reference = {**parse_reference_text(text), 'raw_text': text}
    errors = [{'error_type': 'unverified', 'error_details': details}]
    describe_unmatched(reference, errors, None, None)
    assert errors[0]['unverified_kind'] == 'unparsed_reference' and 'could not be read into fields' in errors[0]['unverified_reason']
    assert ('timed out' in errors[0]['error_details']) is ('timed out' in details)
    assert pre_screen_hallucination(build_hallucination_error_entry(errors, reference)) == ('skip', None)


def test_a_non_latin_title_that_was_read_is_searched_as_before():
    from refchecker.core.not_found_kind import describe_unmatched
    title = '\u67b6\u7a7a\u306e\u88c5\u7f6e\u306e\u52b9\u679c'
    errors = [{'error_type': 'unverified', 'error_details': 'Paper not found by any checker'}]
    describe_unmatched({'title': title, 'authors': [], 'raw_text': f'{title}. \u65e5\u672c\u4f8b\u5b66\u4f1a\u8a8c 2018; 12: 45-50.'}, errors, None, None)
    assert errors[0].get('unverified_kind') != 'unparsed_reference'
