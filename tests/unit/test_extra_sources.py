"""Optional sources: off by default, same option on every path. All records are invented."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests

from refchecker.checkers import open_library
from refchecker.checkers.europe_pmc import EuropePMCReferenceChecker
from refchecker.checkers.extra_sources import EXTRA_SOURCES, parse_extra_sources
from refchecker.checkers.open_library import OpenLibraryReferenceChecker
from refchecker.core import research_export as rx
from refchecker.core.research_cli import research_command_line, validate_research_args
from refchecker.utils import http_json
from refchecker.utils.plaintext_reference_parser import parse_citation_string

from tests.unit.test_doi_title_repair import _hybrid, _offline  # noqa: F401
from tests.unit.test_not_found_kinds import _NoMatch

ARTICLE = 'Alder B, Birch C. Outcomes of imaginary shunts in a fictional cohort. J Example Radiol. 2015;10(2):100-5.'
BOOK = 'Alder B, Birch C. Principles of imaginary shunts. 2nd ed. Berlin: Example Verlag; 2014.'
EPMC = {'resultList': {'result': [{
    'id': '1', 'source': 'MED', 'pmid': '1', 'title': 'Outcomes of imaginary shunts in a fictional cohort.',
    'authorList': {'author': [{'fullName': 'Alder B'}, {'fullName': 'Birch C'}]}, 'pubYear': '2015',
    'journalInfo': {'volume': '10', 'journal': {'title': 'Journal of Example Radiology', 'medlineAbbreviation': 'J Example Radiol'}},
    'pageInfo': '100-5'}]}}
NOTHING = {'hitCount': 0, 'resultList': {'result': []}}
SHELF = {'docs': [{'key': '/works/OL1W', 'title': 'Principles of imaginary shunts', 'author_name': ['Ann B. Alder', 'C. Birch'],
                   'first_publish_year': 2009, 'publish_year': [2009, 2014], 'publisher': ['Example Verlag']}]}


def _answer(status=200, payload=None, text=None):
    response = requests.Response()
    response.status_code = status
    response._content = (text if text is not None else json.dumps(payload if payload is not None else {})).encode()
    return response


def _session(*answers):
    session = Mock()
    session.get.side_effect = list(answers)
    return session


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch):
    monkeypatch.setattr(http_json, '_sleep', lambda _seconds: None)
    open_library._requests.clear()


def _verify(raw, **extra):
    checker = _hybrid(semantic_scholar=_NoMatch(), openalex=_NoMatch())
    checker.enable_extra_sources(list(extra))
    for name, session in extra.items():
        checker.extra_sources[name].session = session
    reference = parse_citation_string(raw)
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'):
        data, errors, url = checker.verify_reference(reference)
    return data, errors, rx.build_reference_row({}, 1, reference, errors, url, data, reference['_source_trace'])


def test_off_by_default():
    checker = _hybrid()
    assert checker.extra_sources == {} and not set(EXTRA_SOURCES) & set(checker._source_names())
    _data, _errors, row = _verify(ARTICLE)
    assert row['outcome'] == 'not_found' and 'europe_pmc' not in row['source_answers']


def test_europe_pmc_match_and_miss():
    data, errors, row = _verify(ARTICLE, europe_pmc=_session(_answer(payload=EPMC)))
    assert (row['outcome'], row['matched_source'], errors) == ('verified', 'Europe PMC', [])
    assert data['url'] == 'https://europepmc.org/article/MED/1'
    _data, _errors, row = _verify(ARTICLE, europe_pmc=_session(_answer(payload=NOTHING), _answer(payload=NOTHING)))
    assert row['outcome'] == 'not_found' and 'europe_pmc:negative' in row['source_answers']


@pytest.mark.parametrize('answers,reason', [
    ([_answer(429)] * 3, 'rate_limited'), ([_answer(503)] * 3, 'server_error'),
    ([requests.exceptions.Timeout('slow')] * 3, 'timeout'), ([_answer(text='<html>')], 'non_json_response'),
])
def test_a_failed_answer_is_never_negative(answers, reason):
    # The hybrid checker retries a failed source once more.
    _data, _errors, row = _verify(ARTICLE, europe_pmc=_session(*(answers * 2)))
    assert f'europe_pmc:failed({reason})' in row['source_answers'] and row['outcome'] == 'indeterminate'


@pytest.mark.parametrize('payload', [{'errCode': 404, 'errMsg': 'No search criteria provided'}, {}, {'resultList': None}, []])
def test_an_error_sent_with_http_200_is_never_negative(payload):
    _data, _errors, row = _verify(ARTICLE, europe_pmc=_session(*[_answer(payload=payload)] * 4))
    assert 'europe_pmc:failed(error)' in row['source_answers'] and row['outcome'] == 'indeterminate'
    _data, _errors, row = _verify(BOOK, open_library=_session(*[_answer(payload=payload)] * 4))
    assert 'open_library:failed(error)' in row['source_answers'] and row['outcome'] == 'indeterminate'


def test_open_library_is_asked_about_books_only():
    session = _session()
    _data, _errors, row = _verify(ARTICLE, open_library=session)
    assert session.get.call_count == 0 and 'open_library:not_applicable(not_a_book)' in row['source_answers']


def test_open_library_match_editions_and_authors():
    data, errors, row = _verify(BOOK, open_library=_session(_answer(payload=SHELF)))
    assert (row['outcome'], row['matched_source'], errors, data['year']) == ('verified', 'Open Library', [], 2014)
    _data, errors, row = _verify(BOOK.replace('2014', '2020'), open_library=_session(_answer(payload=SHELF)))
    assert row['outcome'] == 'verified' and errors[0]['warning_type'] == 'year' and '2014' in errors[0]['warning_details']
    shelf = {'docs': [dict(SHELF['docs'][0], author_name=['E. Elm'])]}
    _data, _errors, row = _verify(BOOK, open_library=_session(_answer(payload=shelf)))
    assert row['outcome'] == 'not_indexed_expected' and 'open_library:negative' in row['source_answers']


def test_open_library_compares_whole_surnames_and_all_authors():
    raw = 'Roe J, Quill Q, Rook R. Principles of imaginary shunts. Berlin: Springer; 2014.'

    def row_for(*names):
        shelf = {'docs': [dict(SHELF['docs'][0], author_name=list(names))]}
        return _verify(raw, open_library=_session(_answer(payload=shelf)))[2]
    assert 'open_library:negative' in row_for('Ann Monroe')['source_answers']  # "roe" is no word of it
    row = row_for('Jane Roe', 'E. Elm', 'F. Fir')
    assert row['outcome'] == 'verified' and row['error_codes'] == ['author'] and row['author_match'] is False
    assert row_for('Jane Roe', 'Quinn Quill', 'Rita Rook')['error_codes'] == []


def test_open_library_budget_is_skipped_not_negative(monkeypatch):
    monkeypatch.setattr(open_library, 'HOURLY_BUDGET', 0)
    session = _session()
    _data, _errors, row = _verify(BOOK, open_library=session)
    assert session.get.call_count == 0 and 'open_library:skipped(hourly_budget)' in row['source_answers']


def test_their_negatives_count_only_when_named():
    trace = {'answers': {'crossref': {'state': 'negative'}, 'europe_pmc': {'state': 'negative'}, 'pubmed': {'state': 'failed'}}}
    errors = [{'error_type': 'unverified'}]
    assert rx.classify_outcome(errors, None, None, trace, 2) == 'indeterminate'
    assert rx.classify_outcome(errors, None, None, trace, 2, ('crossref', 'europe_pmc')) == 'not_found'


def test_the_option():
    assert parse_extra_sources('Europe-PMC, open_library,europe_pmc') == ('europe_pmc', 'open_library')
    assert parse_extra_sources(None) == parse_extra_sources('') == ()
    with pytest.raises(ValueError, match='Unknown source "scopus". Use one of: europe_pmc, open_library.'):
        parse_extra_sources('scopus')
    with pytest.raises(ValueError, match='CiNii Research is not included: its API requires a registered'):
        parse_extra_sources('cinii')
    args = SimpleNamespace(extra_sources='open_library', no_llm=True)
    assert validate_research_args(args) is None
    assert research_command_line(args)[-2:] == ['--extra-sources', 'open_library']
    assert 'Unknown source' in validate_research_args(SimpleNamespace(extra_sources='scopus'))


def test_every_path_takes_the_option(tmp_path, monkeypatch):
    from backend import cli, research_runs
    from refchecker.core.bulk_pipeline import _BulkCheckerConfig
    from refchecker.core.refchecker import ArxivReferenceChecker
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path))
    checker = ArxivReferenceChecker(llm_config={'disabled': True})
    checker.set_extra_sources('europe_pmc')
    worker = _BulkCheckerConfig.from_checker(checker).create_worker_checker()
    assert worker.extra_sources == checker.extra_sources == ('europe_pmc',)
    args = research_runs.research_args(tmp_path, {'paper_list_name': 'p.txt', 'extra_sources': 'europe_pmc'})
    assert args.extra_sources == 'europe_pmc'
    from backend.refchecker_wrapper import ProgressRefChecker
    assert list(ProgressRefChecker(use_llm=False, extra_sources=('open_library',)).checker.extra_sources) == ['open_library']
    assert cli.build_check_parser().parse_args(['--paper', 'x', '--extra-sources', 'open_library']).extra_sources == ('open_library',)
