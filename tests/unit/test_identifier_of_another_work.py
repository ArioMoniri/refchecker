"""A cited DOI or PMID whose record has another title and other authors is not a match."""

import pytest

from refchecker.checkers.pubmed import PubMedReferenceChecker
from refchecker.core.place_check import result_of_match, was_unmatched
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.core.research_export import build_reference_row
from refchecker.utils.same_work import no_author_in_common, without_identifiers, wrong_identifier
from tests.http_replay import one_source_holds

DOI = '10.5555/jer.2018.1'
OWNER = {'title': 'Outcomes of a fictional graft in imaginary patients', 'author': 'B. Alder and C. Birch', 'year': 2018,
         'journal': 'Journal of Example Radiology', 'doi': DOI}
RECORD = {'title': OWNER['title'], 'authors': [{'name': 'B. Alder'}, {'name': 'C. Birch'}], 'doi': DOI, 'pmid': '1234567'}
CITED = {'title': 'Seasonal migration of invented lichens', 'authors': ['J. Roe', 'A. Doe'], 'year': 2018, 'type': 'non-arxiv'}


@pytest.mark.parametrize('changes,expected', [
    ({'doi': DOI}, f'DOI {DOI}'),
    ({'url': f'https://doi.org/{DOI}'}, f'DOI {DOI}'),
    ({'pmid': '1234567'}, 'PMID 1234567'),
    ({'url': 'https://pubmed.ncbi.nlm.nih.gov/1234567/'}, 'PMID 1234567'),
    ({}, None),                                                             # no identifier led to the record
    ({'doi': DOI, 'authors': ['C. Birch']}, None),                          # one author agrees: a wrong or translated title
    ({'doi': DOI, 'authors': ['Z. Birch', 'A. Doe']}, f'DOI {DOI}'),         # a surname in common, but another person
    ({'doi': DOI, 'authors': ['Birch', 'A. Doe']}, None),                   # a surname alone may be the same person
    ({'doi': DOI, 'title': OWNER['title']}, None),                          # the title agrees: a wrong author list
    ({'doi': DOI, 'title': 'Fictional graft in imaginary patients'}, None),  # shortened title
    ({'doi': DOI, 'authors': []}, None),
    ({'doi': DOI, 'authors': ['Example Study Group']}, None),               # a group cannot be compared with persons
    ({'doi': DOI, 'authors': ['\u738b\u4f1f']}, None),                      # nor can names in another script
    ({'doi': DOI, 'title': '\u865a\u6784\u7684\u7814\u7a76'}, None),
    ({'doi': DOI, 'raw_text': f"Roe J, Doe A. A chapter. In: {OWNER['title']}. 2018."}, None),  # the DOI of the whole book
])
def test_when_an_identifier_is_another_works(changes, expected):
    assert wrong_identifier({**CITED, **changes}, RECORD) == expected


def test_the_search_goes_on_without_the_identifiers():
    reference = {**CITED, 'doi': DOI, 'pmid': '1', 'url': 'https://doi.org/x', 'raw_text': 'r'}
    assert without_identifiers(reference) == {**CITED, 'raw_text': 'r'}


def _verify(reference):
    checker = ArxivReferenceChecker(llm_config={'disabled': True})
    with one_source_holds('crossref', OWNER):
        errors, url, data = checker.verify_reference(None, reference)
    return errors, build_reference_row({'paper_id': 'p'}, 1, reference, errors, url, data, source_trace=reference['_source_trace']), data


def test_the_reference_is_not_matched_by_the_doi_alone():
    reference = {**CITED, 'doi': DOI}
    errors, row, data = _verify(reference)
    assert data is None and {'unverified', 'doi'} <= {error.get('error_type') for error in errors}
    assert any(error.get('error_details') == f"Cited DOI {DOI} belongs to a different work: '{OWNER['title']}'" for error in errors)
    assert row['outcome'] == 'not_found' and 'doi' in row['error_codes']
    assert reference['doi'] == DOI  # the citation itself is unchanged


def test_right_authors_keep_the_doi_match():
    errors, row, data = _verify({**CITED, 'doi': DOI, 'authors': ['B. Alder', 'C. Birch']})
    assert data and row['outcome'] == 'verified' and [error['error_type'] for error in errors if 'error_type' in error] == ['title']


def test_a_real_work_with_the_doi_of_another_is_found_by_its_title(monkeypatch):
    checker = ArxivReferenceChecker(llm_config={'disabled': True}).non_arxiv_checker
    own = {'title': CITED['title'], 'authors': [{'name': 'J. Roe'}, {'name': 'A. Doe'}], 'doi': '10.5555/own'}
    monkeypatch.setattr(checker, '_verify_reference_core', lambda ref: (dict(RECORD if ref.get('doi') else own), [], None))
    monkeypatch.setattr(checker, '_cross_verify_secondary', lambda *_args: None)
    reference = {**CITED, 'doi': DOI}
    data, errors, _url = checker.verify_reference(reference)
    assert data['doi'] == '10.5555/own' and [error['error_type'] for error in errors] == ['doi']
    assert errors[0]['ref_doi_correct'] == '10.5555/own'
    assert not was_unmatched(data, errors)
    assert result_of_match(reference, data, errors)['place_doi_result'] == 'other_work'


@pytest.mark.parametrize('cited,found,same', [
    ('\u00c1lvarez', 'Robert Iv\u00e1n Alvarez Ochoa', True), ('Alvarez R', 'Robert Alvarez Ochoa', True), ('Garc\u00eda L\u00f3pez M', 'Mar\u00eda Garc\u00eda', True),
    ('Alvarez T', 'Robert Alvarez Ochoa', False), ('J Kim', 'Sung Kim', False), ('Wei Zhang', 'Zhang Wei', True),
])
def test_one_person_under_two_spellings(cited, found, same):
    assert no_author_in_common({'authors': [cited]}, {'authors': [{'name': found}]}) is not same


def test_authors_read_wrongly_from_the_citation_are_not_other_persons():
    record = {'authors': [{'name': 'C. Alderson'}]}
    assert not no_author_in_common({'authors': ['GRAFT'], 'title': 'AldersonCBirchG Loss of fictional cells'}, record)
    assert no_author_in_common({'authors': ['GRAFT'], 'title': 'Loss of fictional cells'}, record)


@pytest.mark.parametrize('changes,matched', [
    ({}, False),                                                      # other authors, other journal, a title of three words
    ({'authors': ['B. Alder']}, True),
    ({'journal': 'Journal of Example Radiology'}, True),              # the journal agrees: a wrong author list
    ({'title': 'Outcomes of fictional grafts in imaginary patients'}, True),  # a telling title: a wrong author list
])
def test_a_generic_title_needs_an_author_or_the_journal(changes, matched):
    cited = {**CITED, 'title': 'Outcomes of fictional grafts', 'journal': 'Archives of Invented Botany', **changes}
    checker = ArxivReferenceChecker(llm_config={'disabled': True})
    with one_source_holds('crossref', {**OWNER, 'title': cited['title']}):
        _errors, _url, data = checker.verify_reference(None, cited)
    assert bool(data) is matched


def test_pubmed_compares_the_title_of_a_record_found_by_pmid(monkeypatch):
    checker = PubMedReferenceChecker()
    monkeypatch.setattr(checker, '_esummary', lambda _pmids: [dict(RECORD, year=2018)])
    _data, errors, _url = checker.verify_reference({**CITED, 'pmid': '1234567', 'authors': ['B. Alder', 'C. Birch']})
    assert [error['error_type'] for error in errors] == ['title']
    assert checker.verify_reference({**CITED, 'pmid': '1234567', 'authors': ['B. Alder', 'C. Birch'], 'title': OWNER['title']})[1] == []
