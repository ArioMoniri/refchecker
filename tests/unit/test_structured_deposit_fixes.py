"""Structured (Crossref / JATS) references without a title, and particle surnames.

Publisher deposits often give only first author, year, journal, volume, page
and DOI. Such a reference must be identified by its DOI: its journal name is
not its title, and the citation text RefChecker assembles from those fields
is not a citation string to re-parse or search.
"""

import xml.etree.ElementTree as ET
from unittest.mock import patch

import pytest

from refchecker.checkers.crossref import CrossRefReferenceChecker
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.core import bulk_pipeline
from refchecker.core.corpus import _crossref_reference, parse_jats_reference
from refchecker.utils.text_utils import compare_authors, enhanced_name_match

UNTITLED_DEPOSIT = {
    'key': 'ref8', 'DOI': '10.1016/j.ejrad.2019.04.017', 'volume': '30',
    'first-page': '1168', 'author': 'Patel', 'year': '2019', 'journal-title': 'Eur J Radiol',
}


def test_untitled_crossref_deposit_keeps_an_empty_title_and_marks_its_text_as_assembled():
    reference = _crossref_reference(UNTITLED_DEPOSIT)
    assert reference['title'] == ''
    assert reference['venue'] == 'Eur J Radiol'
    assert reference['doi'] == '10.1016/j.ejrad.2019.04.017'
    assert reference['raw_text_synthesized'] is True

    deposited_string = _crossref_reference({'unstructured': 'Patel A. A title. Eur J Radiol 2019;30:1168.'})
    assert deposited_string['raw_text_synthesized'] is False


def test_untitled_journal_citation_in_jats_does_not_take_the_journal_as_its_title():
    element = ET.fromstring(
        '<ref><element-citation publication-type="journal">'
        '<person-group person-group-type="author"><name><surname>Patel</surname><given-names>A</given-names></name></person-group>'
        '<source>Eur J Radiol</source><year>2019</year><volume>30</volume><fpage>1168</fpage>'
        '<pub-id pub-id-type="doi">10.1016/j.ejrad.2019.04.017</pub-id>'
        '</element-citation></ref>'
    )
    reference = parse_jats_reference(element)
    assert reference['title'] == ''
    assert reference['venue'] == 'Eur J Radiol'
    assert reference['raw_text_synthesized'] is True

    book = parse_jats_reference(ET.fromstring(
        '<ref><element-citation publication-type="book"><source>The Art of Computer Programming</source>'
        '</element-citation></ref>'
    ))
    assert book['title'] == 'The Art of Computer Programming'


def test_assembled_citation_text_is_not_re_parsed(monkeypatch):
    def must_not_parse(original):
        raise AssertionError('assembled text was re-parsed')

    monkeypatch.setattr(bulk_pipeline, '_parse_citation_string', must_not_parse)
    checker = type('Checker', (), {'llm_extractor': None, 'extraction_method': 'crossref_deposited'})()
    references = [_crossref_reference(UNTITLED_DEPOSIT)]
    assert bulk_pipeline._parse_unstructured_references(checker, references, None) == references


def test_crossref_does_not_search_assembled_text_when_the_doi_does_not_resolve():
    checker = CrossRefReferenceChecker()
    reference = _crossref_reference(dict(UNTITLED_DEPOSIT, DOI='10.1016/j.ejrad.2019.99.999'))
    with patch.object(checker, 'get_work_by_doi', return_value=None), \
            patch.object(checker, 'search_works_bibliographic', side_effect=AssertionError('searched')):
        data, errors, url = checker.verify_reference(reference)
    assert data is None and errors == [] and url is None


class _Crossref:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def verify_reference(self, reference):
        self.calls += 1
        return self.result


class _MustNotBeAsked:
    def verify_reference(self, reference):
        raise AssertionError('an untitled reference was searched by metadata')


def _hybrid(crossref):
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        checker = EnhancedHybridReferenceChecker(
            enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False,
        )
    for name in ('local_db', 'semantic_scholar', 'openalex', 'dblp', 'acl_anthology', 'paperclip',
                 'openreview', 'arxiv_citation', 'official_proceedings', 'institutional_reports', 'datacite'):
        setattr(checker, name, None)
    checker.semantic_scholar = _MustNotBeAsked()
    checker.openalex = _MustNotBeAsked()
    checker.crossref = crossref
    return checker


def test_untitled_reference_with_a_doi_is_verified_by_its_doi():
    record = {'title': 'Imaging consensus guidelines', 'DOI': '10.1016/j.ejrad.2019.04.017'}
    crossref = _Crossref((record, [], 'https://doi.org/10.1016/j.ejrad.2019.04.017'))
    checker = _hybrid(crossref)
    data, errors, url = checker._verify_reference_core(_crossref_reference(UNTITLED_DEPOSIT))
    assert crossref.calls == 1
    assert data is record and errors == []


def test_untitled_reference_whose_doi_does_not_resolve_is_not_found_not_matched_to_another_paper():
    checker = _hybrid(_Crossref((None, [], None)))
    data, errors, url = checker._verify_reference_core(
        _crossref_reference(dict(UNTITLED_DEPOSIT, DOI='10.1016/j.ejrad.2019.99.999'))
    )
    assert data is None
    assert [error['error_type'] for error in errors] == ['unverified']


@pytest.mark.parametrize('cited, actual, expected', [
    ('von Rossum', 'Anna von Rossum', True),
    ('de Souza', 'Maria de Souza', True),
    ('von Rossum', 'von Rossum, Anna', True),
    ('van Dyke', 'J. van Dyke', True),
    ('von Rossum', 'Anna von Rossberg', False),
    ('de Souza', 'Maria Souza Lima', False),
])
def test_bare_particle_surname(cited, actual, expected):
    assert enhanced_name_match(cited, actual) is expected


def test_first_author_with_a_particle_is_not_an_author_error():
    match, message = compare_authors(
        ['von Rossum', 'et al.'],
        [{'name': 'Anna von Rossum'}, {'name': 'I. Laher'}, {'name': 'J. Choy'}],
    )
    assert match, message


FIELDS_ONLY = {'author': 'Doe', 'year': '2020', 'article-title': 'Widget repair outcomes', 'journal-title': 'J Example Med',
               'volume': '12', 'first-page': '300'}


@pytest.mark.parametrize('changes, expected', [
    ({}, 'Doe (2020) Widget repair outcomes. J Example Med 12:300'),
    ({'issue': '3'}, 'Doe (2020) Widget repair outcomes. J Example Med 12(3):300'),
    ({'volume': ''}, 'Doe (2020) Widget repair outcomes. J Example Med p. 300'),
    ({'first-page': ''}, 'Doe (2020) Widget repair outcomes. J Example Med 12'),
    ({'article-title': 'Do widgets heal?'}, 'Doe (2020) Do widgets heal? J Example Med 12:300'),
    ({'volume': '', 'first-page': '', 'journal-title': ''}, 'Doe (2020) Widget repair outcomes'),
])
def test_assembled_crossref_citation_keeps_the_cited_location(changes, expected):
    reference = _crossref_reference({**FIELDS_ONLY, **changes})
    assert reference['raw_text'] == expected
    assert reference['raw_text_synthesized'] is True


@pytest.mark.parametrize('reference', [
    _crossref_reference({**FIELDS_ONLY, 'issue': '3'}),
    parse_jats_reference(ET.fromstring(
        '<ref><element-citation publication-type="journal"><person-group person-group-type="author"><name><surname>Doe</surname>'
        '<given-names>J</given-names></name></person-group><article-title>Widget repair outcomes</article-title>'
        '<source>J Example Med</source><year>2020</year><volume>12</volume><issue>3</issue><fpage>300</fpage>'
        '</element-citation></ref>')),
], ids=['crossref', 'jats'])
def test_export_row_shows_the_deposited_location(reference):
    from refchecker.core.place_check import testability
    from refchecker.core.research_export import build_reference_row, reference_from_row

    row = build_reference_row({}, 1, reference, [], '', None)
    assert (row['ref_volume'], row['ref_issue'], row['ref_first_page']) == ('12', '3', '300')
    assert all(part in row['raw_text'] for part in ('J Example Med', '12', '3', '300'))
    assert testability(reference) == {'place_testable': True, 'place_missing_fields': ['doi']}
    assert row['place_testable'] is True
    assert reference_from_row(row)['cited_issue'] == '3'
