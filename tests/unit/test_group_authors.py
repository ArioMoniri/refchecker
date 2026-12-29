"""A group on one side and persons on the other cannot be compared. Synthetic names, except one real acronym."""

import pytest

from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.utils.error_utils import is_note
from refchecker.utils.text_utils import compare_authors

PERSONS = ['Ann Roe', 'Ben Doe', 'Cy Alder', 'Di Birch']


@pytest.mark.parametrize('cited, record', [
    (['ARDSNet'], PERSONS), (['WHO'], PERSONS), (['World Health Organization'], PERSONS), (['Example Study Group'], PERSONS),
    (['NICE-SUGAR'], PERSONS), (['American Example Society', 'Example Task Force'], PERSONS), (['ARDSNet', 'et al'], PERSONS),
    (PERSONS, ['EXAMPLE Investigators']), (['Roe A', 'et al'], ['Example Health Organization']), (PERSONS, ['EXAMPLE Investigators', 'et al.']),
])
def test_a_group_against_persons_is_not_compared(cited, record):
    ok, message = compare_authors(cited, record)
    assert ok and message.startswith('Authors not compared')


@pytest.mark.parametrize('cited, record', [
    (['ARDSNet'], ['Acute Respiratory Distress Syndrome Network']), (['WHO'], ['World Health Organization']),
    (['Ann Roe', 'Ed Cedar'], ['Ann Roe', 'EXAMPLE Investigators']),       # Cedar may be one of them
])
def test_the_same_group_or_its_members_match(cited, record):
    assert compare_authors(cited, record)[0]


@pytest.mark.parametrize('cited, record', [
    (['Ed Cedar'], PERSONS), (['SMITH'], PERSONS), (['LEE'], PERSONS), (['McDonald'], PERSONS), (['LeCun'], PERSONS),
    (['CEDAR', 'ELM'], PERSONS), (['Example Collaboration', 'Ed Cedar'], PERSONS),
    (['Ed Cedar', 'Flo Elm'], ['Ann Roe', 'EXAMPLE Investigators']), (['UNICEF'], ['World Health Organization']),
])
def test_other_persons_and_other_groups_stay_an_error(cited, record):
    assert not compare_authors(cited, record)[0]


@pytest.fixture
def checker(monkeypatch):
    made = EnhancedHybridReferenceChecker()
    monkeypatch.setattr(made, '_postprocess_verification', lambda data, errors, url, _ref: (data, errors, url))
    monkeypatch.setattr(made, '_cross_verify_secondary', lambda *_a: None)
    monkeypatch.setattr(made, '_add_cited_doi_identity_error', lambda *_a: None)
    monkeypatch.setattr(made, 'find_cited_place', lambda *_a: {})
    return made


def test_the_reader_is_told_and_nothing_is_counted(checker, monkeypatch):
    data = {'title': 'Invented ventilation of fictional lungs', 'authors': [{'name': name} for name in PERSONS]}
    monkeypatch.setattr(checker, '_verify_reference_core', lambda _ref: (dict(data), [], 'https://doi.org/10.5555/a'))
    _data, errors, _url = checker.verify_reference({'title': data['title'], 'authors': ['ARDSNet'], 'year': 2000})
    assert [is_note(error) for error in errors] == [True] and 'could not be compared' in errors[0]['info_details']
    _data, errors, _url = checker.verify_reference({'title': data['title'], 'authors': PERSONS, 'year': 2000})
    assert not errors


def test_an_invented_group_without_a_match_stays_unverified(checker, monkeypatch):
    unverified = {'error_type': 'unverified', 'error_details': 'Paper not found by any checker'}
    monkeypatch.setattr(checker, '_verify_reference_core', lambda _ref: (None, [dict(unverified)], None))
    data, errors, _url = checker.verify_reference({'title': 'Invented shunts', 'authors': ['EXAMPLENet'], 'year': 2000})
    assert data is None and errors[0]['error_type'] == 'unverified'
