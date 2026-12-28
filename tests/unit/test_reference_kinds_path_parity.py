"""The same citations give the same kinds, sentences and notes on every path. All citations are invented."""

from types import SimpleNamespace

import pytest

from backend.export import serialize_check_to_markdown
from backend.refchecker_wrapper import ProgressRefChecker
from refchecker.core import bulk_pipeline
from refchecker.core.locator_check import LocatorChecker
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.utils.error_utils import result_remarks
from refchecker.utils.plaintext_reference_parser import parse_citation_string
from refchecker.utils.reference_fixups import stored_result_as_reference

from tests.unit.test_doi_title_repair import RAW, TITLE, _hybrid, _offline, _record  # noqa: F401
from tests.unit.test_not_found_kinds import GERMAN, PLACE_LOOKUP, _NoMatch, _PubMed, _deposit, _other, _pubmed_record


def _references():
    broken = parse_citation_string(RAW)
    broken.update(title='on demand')  # what a bad parse leaves
    return [
        broken,
        parse_citation_string(GERMAN),
        parse_citation_string('Alder B. Personal communication, 2015.'),
        parse_citation_string('Alder B, Birch C. Principles of imaginary shunts. Berlin: Springer; 2014.'),
        parse_citation_string('Alder B, Birch C. J Example Radiol. 2015;10(2):100-5.'),
        _deposit(),
        parse_citation_string('Alder B, Birch C. Principles of invented barriers. J Example Stud. 2011;7(1):20-9. Japanese.'),
    ]


EXPECTED = [
    ('verified', None, ['title_repaired_from_doi']),
    ('verified', None, ['matched_by_locator']),
    ('unverified', 'not_a_public_work', []),
    ('unverified', 'not_indexed_expected', []),
    ('unverified', 'unparsed_reference', []),
    ('warning', None, []),
    ('unverified', None, []),  # another article stands at the cited place
]


class _TitleOnly(_PubMed):
    """PubMed that holds the German article only."""

    def records_at_locator(self, *place):
        return self.records if place[0] == 'J Example Radiol' else []

    def _get(self, _url, params):
        found = ['9'] if 'J Example Stud' in params['term'] else []
        return {'esearchresult': {'count': str(len(found)), 'idlist': found}}

    def _esummary(self, _pmids):
        return [{'title': 'Another invented article', 'volume': '7', 'pages': '20-9', 'doi': ''}]


def _shared_checker():
    return _hybrid(_record(), search=[_other()], semantic_scholar=_NoMatch(), pubmed=_TitleOnly([_pubmed_record()]))


def _web():
    web = ProgressRefChecker.__new__(ProgressRefChecker)
    web.checker, web.enrich_enabled, web.hallucination_verifier, web.check_id = _shared_checker(), False, None, None
    return web


def _cli():
    checker = ArxivReferenceChecker.__new__(ArxivReferenceChecker)
    checker.non_arxiv_checker = _shared_checker()
    checker.verify_github_reference = lambda reference: None
    checker.verify_webpage_reference = lambda reference: None
    checker.errors, checker.enable_parallel, checker.max_workers = [], False, 1
    for name in ('total_unverified_refs', 'total_errors_found', 'total_warnings_found', 'total_info_found'):
        setattr(checker, name, 0)
    checker._get_source_paper_url = lambda paper: ''
    return checker


PAPER = SimpleNamespace(title='Invented paper', authors=[], published=SimpleNamespace(year=2020), get_short_id=lambda: 'p1')


def test_web_cli_and_bulk_agree(monkeypatch):
    monkeypatch.setattr(LocatorChecker, '_pubmed_records', PLACE_LOOKUP)
    web, cli, bulk = _web(), _cli(), _cli()
    web_results = [web._check_reference_sync(reference, index) for index, reference in enumerate(_references())]
    cli_references, bulk_references = _references(), _references()
    cli_results = [cli.verify_reference(PAPER, reference) for reference in cli_references]
    bulk_pipeline._verify_bibliography_silent(bulk, PAPER, bulk_references, False, bulk_pipeline.BulkVerificationCache())

    for position, (status, kind, notes) in enumerate(EXPECTED):
        web_result = web_results[position]
        assert (web_result['status'], web_result['unverified_kind']) == (status, kind), position
        assert [note['code'] for note in web_result['reference_notes']] == notes
        assert web_result['suggestions'] == []
        errors, _url, _data = cli_results[position]
        remarks = result_remarks(errors)
        assert remarks == {key: web_result[key] for key in remarks}
        reference, (bulk_errors, _u, _d), _cached = bulk._last_reference_results[position]
        assert result_remarks(bulk_errors) == remarks
        assert (reference['title'] or 'Unknown Title') == (cli_references[position]['title'] or 'Unknown Title') == web_result['title']
    assert web_results[0]['title'] == TITLE
    merge = web_results[5]['warnings'][0]
    assert merge['error_type'] == 'possible_deposit_merge' and merge['title_match_url'].endswith('10.5555/example.2')

    # Notes count in no total, and a reference with only a note is no finding.
    counted = [ProgressRefChecker._compute_ref_stats(result) for result in web_results]
    assert sum(item['suggestions_count'] for item in counted) == bulk.total_info_found == 0
    assert sum(item['unverified_count'] for item in counted) == bulk.total_unverified_refs == 4
    assert sum(item['warnings_count'] for item in counted) == bulk.total_warnings_found == 1
    assert [entry.get('unverified_kind') for entry in bulk.errors] == [
        'not_a_public_work', 'not_indexed_expected', 'unparsed_reference', None, None]
    assert 'Another invented article' in web_results[6]['errors'][0]['error_details']


def test_checking_a_stored_result_again_gives_the_same_result():
    web = _web()
    for index, reference in enumerate(_references()):
        first = web._check_reference_sync(reference, index)
        again = web.checker.verify_reference(stored_result_as_reference(first))
        remarks = result_remarks(again[1])
        assert remarks == {key: first[key] for key in remarks}, index


def test_the_bulk_cache_does_not_hand_a_kind_to_another_citation():
    cache = bulk_pipeline.BulkVerificationCache()
    checker = _cli()
    reference = _references()[3]
    cache.put(reference, checker.verify_reference(PAPER, reference))
    assert cache.size == 0


@pytest.mark.parametrize('position,expected,absent', [
    (2, 'Not a public work: the citation says', 'error:'),
    (3, 'Not found. The sources searched often do not hold', None),
    (0, 'Note: Title read from the DOI record', 'error:'),
])
def test_server_side_report(position, expected, absent):
    result = _web()._check_reference_sync(_references()[position], 0)
    report = serialize_check_to_markdown({'paper_title': 'Invented paper', 'results': [result]})
    assert expected in report
    assert absent is None or absent not in report


def test_works_that_are_not_public_do_not_lower_the_health_score():
    from backend.export import _model
    web, verified = _web(), {'title': 'Imaginary shunts', 'status': 'verified', 'errors': [], 'warnings': []}
    not_public = web._check_reference_sync(_references()[2], 0)
    check = {'paper_title': 'Invented paper', 'results': [verified, not_public]}
    assert _model(check, corrections=False, sections=None)['health']['score'] == 100
    # The app sends its own counts; the server must reach the same score.
    summary = {'totalRefs': 2, 'references': {'verified': 1, 'unverified': 1, 'notPublic': 1}}
    assert _model(check, corrections=False, sections=None, summary=summary)['health']['score'] == 100


def test_a_reference_without_a_title_gets_a_label_and_no_placeholder():
    result = _web()._check_reference_sync(_references()[4], 0)
    report = serialize_check_to_markdown({'paper_title': 'Invented paper', 'results': [result]})
    assert 'No title found in this citation' in report and 'Unknown Title' not in report
