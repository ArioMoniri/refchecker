"""Per-source answer accounting for unmatched references.

A source counts as a negative answer only when it was called and gave a
valid answer without a match. Sources that failed (rate limit, timeout,
server error) are always failures; sources that could not hold the
reference, or could not answer at all, are recorded as not applicable or
skipped and count as neither. No network: every HTTP call is mocked.
"""

import itertools
import json
from unittest.mock import Mock, patch

import pytest
import requests

from refchecker.checkers.acl_anthology import ACLAnthologyReferenceChecker
from refchecker.checkers.datacite import DataCiteChecker
from refchecker.checkers.dblp import DBLPReferenceChecker
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.checkers.institutional_reports import InstitutionalReportsChecker
from refchecker.checkers.official_proceedings import OfficialProceedingsChecker
from refchecker.core import research_export as rx

UNVERIFIED = [{'error_type': 'unverified', 'error_details': 'Paper not found by any checker'}]
CONTEXT = {'paper_id': 'doi:10.1000/p', 'input_spec': 'doi:10.1000/p', 'extraction_method': 'crossref_deposited'}

# An untraceable journal reference from a medical bibliography (no DOI).
MEDICAL_REFERENCE = {
    'title': 'Long-term outcomes of a hypothetical treatment in imaginary patients',
    'authors': ['A. Example', 'B. Sample'],
    'year': 2011,
    'venue': 'Journal of Example Medicine',
}


def _response(status, text='', payload=None):
    response = requests.Response()
    response.status_code = status
    response._content = (json.dumps(payload) if payload is not None else text).encode()
    response.headers['Content-Type'] = 'application/json' if payload is not None else 'text/html'
    return response


class _NoMatch:
    def __init__(self):
        self.calls = 0

    def verify_reference(self, reference):
        self.calls += 1
        return None, [], None


class _Raises:
    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    def verify_reference(self, reference):
        self.calls += 1
        raise self.exc


def _http_error(status):
    return requests.exceptions.HTTPError(f'{status} Client Error', response=_response(status))


CLIENT_SIDE_SEARCH_PAGE = (
    '<html><head><title>Search Results - ACL Anthology</title></head><body>'
    '<h2 id=title>Search Results</h2><p>The search results you see here are provided by '
    '<a href=https://developers.google.com/custom-search/>Google Custom Search.</a></p></body></html>'
)


def _session(*responses):
    session = Mock()
    session.get.side_effect = list(responses)
    return session


def _hybrid(**sources):
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        checker = EnhancedHybridReferenceChecker(
            enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False,
        )
    for name in ('local_db', 'semantic_scholar', 'crossref', 'openalex', 'dblp', 'acl_anthology', 'paperclip',
                 'openreview', 'arxiv_citation', 'official_proceedings', 'institutional_reports', 'datacite',
                 'pubmed'):
        setattr(checker, name, sources.get(name))
    return checker


def _real_dblp(*responses):
    dblp = DBLPReferenceChecker()
    dblp.session = _session(*responses)
    return dblp


def _real_acl(*responses):
    acl = ACLAnthologyReferenceChecker()
    acl.session = _session(*responses)
    return acl


def _verify(checker, reference):
    reference = dict(reference)
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'), \
            patch('refchecker.checkers.dblp.time.sleep'), patch('refchecker.checkers.acl_anthology.time.sleep'):
        data, errors, url = checker.verify_reference(reference)
    return reference, data, errors, url


def _states(reference):
    return {name: entry['state'] for name, entry in reference['_source_trace']['answers'].items()}


# ---------------------------------------------------------------------------
# The reported case: unmatched biomedical reference, no Semantic Scholar key
# ---------------------------------------------------------------------------

def _reported_case():
    crossref, openalex, pubmed = _NoMatch(), _NoMatch(), _NoMatch()
    checker = _hybrid(
        semantic_scholar=_Raises(_http_error(429)),
        crossref=crossref,
        openalex=openalex,
        pubmed=pubmed,
        # DBLP holds computer science only: a clinical reference is not sent to it.
        dblp=_real_dblp(*[_response(429)] * 4),
        acl_anthology=_real_acl(_response(200, CLIENT_SIDE_SEARCH_PAGE)),
        official_proceedings=OfficialProceedingsChecker(),
        institutional_reports=InstitutionalReportsChecker(),
        datacite=DataCiteChecker(),
    )
    for name in ('official_proceedings', 'institutional_reports', 'datacite'):
        getattr(checker, name).session = Mock(side_effect=AssertionError(f'{name} must not be called'))
    return checker, (crossref, openalex, pubmed)


def test_unmatched_reference_counts_only_real_negative_answers():
    checker, _ = _reported_case()
    reference, data, errors, _url = _verify(checker, MEDICAL_REFERENCE)
    assert data is None and errors[0]['error_type'] == 'unverified'

    row = rx.build_reference_row(CONTEXT, 1, reference, errors, None, None, reference['_source_trace'])
    assert row['n_sources_negative'] == 3  # crossref, openalex, pubmed
    assert sorted(row['sources_queried']) == ['crossref', 'openalex', 'pubmed', 'semantic_scholar']
    assert {item['name']: item['reason'] for item in row['sources_failed']} == {'semantic_scholar': 'rate_limited'}
    assert row['n_sources_negative'] <= len(row['sources_queried']) - len(row['sources_failed'])
    # Sources that were not called are recorded, but count as neither.
    answers = row['source_answers']
    assert 'official_proceedings:not_applicable(no_known_program)' in answers
    assert 'institutional_reports:not_applicable(no_known_report_index)' in answers
    assert 'datacite:not_applicable(no_doi)' in answers
    assert 'acl_anthology:skipped(search_results_rendered_client_side)' in answers
    assert 'semantic_scholar:failed(rate_limited)' in answers and 'dblp:not_applicable(non_cs_venue)' in answers
    assert checker.dblp.session.get.call_count == 0
    # The shared unverified error carries the same counts (CLI/WebUI reports, benchmark).
    assert errors[0]['sources_checked'] == 4 and errors[0]['sources_negative'] == 3
    # Strict rule: failures make it indeterminate; K=3 is met, K=4 is not.
    assert row['outcome'] == 'indeterminate'
    assert rx.build_reference_row(CONTEXT, 1, reference, errors, None, None, reference['_source_trace'],
                                  min_negative_sources=3)['outcome'] == 'not_found'
    assert rx.build_reference_row(CONTEXT, 1, reference, errors, None, None, reference['_source_trace'],
                                  min_negative_sources=4)['outcome'] == 'indeterminate'


def test_api_stats_separate_no_match_from_errors_and_skips():
    checker, _ = _reported_case()
    _verify(checker, MEDICAL_REFERENCE)
    stats = checker.api_stats
    assert stats['crossref']['no_match'] == 1 and stats['crossref']['error'] == 0
    assert stats['dblp']['not_applicable'] == 1 and stats['dblp']['error'] == 0 and stats['dblp']['no_match'] == 0
    assert stats['acl_anthology']['skipped'] == 1
    assert stats['datacite']['not_applicable'] == 1
    assert stats['official_proceedings']['not_applicable'] == 1
    assert stats['institutional_reports']['not_applicable'] == 1


def test_acl_anthology_is_not_asked_again_once_its_search_is_known_unusable():
    acl = _real_acl(_response(200, CLIENT_SIDE_SEARCH_PAGE))
    checker = _hybrid(crossref=_NoMatch(), acl_anthology=acl)
    _verify(checker, MEDICAL_REFERENCE)
    reference, _data, _errors, _url = _verify(checker, dict(MEDICAL_REFERENCE, title='Another unindexed work title'))
    assert acl.session.get.call_count == 1
    assert _states(reference)['acl_anthology'] == 'skipped'


@pytest.mark.parametrize('exc, reason', [
    (requests.exceptions.Timeout('read timed out'), 'timeout'),
    (_http_error(429), 'rate_limited'),
    (_http_error(503), 'server_error'),
    (requests.exceptions.ConnectionError('connection reset'), 'error'),
    (ValueError('bad payload'), 'error'),
])
def test_every_kind_of_failure_is_recorded_as_failed(exc, reason):
    checker = _hybrid(crossref=_NoMatch(), openalex=_Raises(exc))
    reference, _data, errors, _url = _verify(checker, MEDICAL_REFERENCE)
    answers = reference['_source_trace']['answers']
    assert answers['openalex'] == {'state': 'failed', 'reason': reason}
    assert answers['crossref'] == {'state': 'negative', 'reason': ''}
    assert [item['name'] for item in reference['_source_trace']['failed']] == ['openalex']
    assert errors[0]['sources_checked'] == 2 and errors[0]['sources_negative'] == 1


def test_a_successful_retry_after_a_failure_is_a_negative_answer():
    class FlakyThenEmpty:
        calls = 0

        def verify_reference(self, reference):
            self.calls += 1
            if self.calls == 1:
                raise requests.exceptions.Timeout('slow')
            return None, [], None

    flaky = FlakyThenEmpty()
    checker = _hybrid(crossref=_NoMatch(), openalex=flaky)
    reference, *_ = _verify(checker, MEDICAL_REFERENCE)
    assert flaky.calls == 2
    assert _states(reference) == {'crossref': 'negative', 'openalex': 'negative'}
    assert reference['_source_trace']['failed'] == []


def test_matched_source_and_other_records_are_not_negatives():
    record = {'title': MEDICAL_REFERENCE['title'], 'authors': [{'name': 'A. Example'}], 'year': 2011}

    class Match:
        def verify_reference(self, reference):
            return dict(record), [], 'https://example.org/record'

    checker = _hybrid(semantic_scholar=_NoMatch(), crossref=Match(), openalex=_NoMatch())
    reference, data, errors, _url = _verify(checker, MEDICAL_REFERENCE)
    assert data['_matched_checker'] == 'crossref'
    states = _states(reference)
    assert states['crossref'] == 'matched' and states['semantic_scholar'] == 'negative'
    row = rx.build_reference_row(CONTEXT, 1, reference, errors, _url, data, reference['_source_trace'])
    assert row['outcome'] == 'verified'
    assert row['n_sources_negative'] == len([s for s in states.values() if s == 'negative'])


# ---------------------------------------------------------------------------
# Each source type's states
# ---------------------------------------------------------------------------

def test_datacite_states():
    datacite = DataCiteChecker()
    assert datacite.not_applicable_reason({'title': 'x'}) == 'no_doi'
    assert datacite.not_applicable_reason({'doi': '10.5281/zenodo.1'}) is None
    datacite.session = _session(_response(404))
    assert datacite.verify_reference({'doi': '10.5281/zenodo.1'}) == (None, [], None)
    datacite.session = _session(_response(503))
    _data, errors, _url = datacite.verify_reference({'doi': '10.5281/zenodo.1'})
    assert errors[0]['error_type'] == 'api_failure' and errors[0]['failure_type'] == 'server_error'
    datacite.session = _session(_response(429))
    assert datacite.verify_reference({'doi': '10.5281/zenodo.1'})[1][0]['failure_type'] == 'throttled'
    datacite.session = Mock()
    datacite.session.get.side_effect = requests.exceptions.Timeout('slow')
    assert datacite.verify_reference({'doi': '10.5281/zenodo.1'})[1][0]['failure_type'] == 'timeout'


@pytest.mark.parametrize('status, state', [(404, 'negative'), (503, 'failed'), (429, 'failed')])
def test_datacite_answer_in_the_hybrid(status, state):
    datacite = DataCiteChecker()
    datacite.session = _session(_response(status))
    checker = _hybrid(crossref=_NoMatch(), datacite=datacite)
    reference, _data, errors, _url = _verify(checker, dict(MEDICAL_REFERENCE, doi='10.1000/abc.123'))
    assert _states(reference)['datacite'] == state
    assert errors[0]['sources_negative'] == (2 if state == 'negative' else 1)


def test_dblp_and_acl_states():
    for checker_class in (DBLPReferenceChecker, ACLAnthologyReferenceChecker):
        assert checker_class.not_applicable_reason({'title': ''}) == 'no_title'
        assert checker_class.not_applicable_reason({'title': 'A real title'}) is None
    dblp = _real_dblp(_response(200, payload={'result': {'hits': {'hit': []}}}))
    assert dblp.verify_reference({'title': 'Some unindexed title'}) == (None, [], None)
    dblp = _real_dblp(_response(500), _response(500))
    with patch('refchecker.checkers.dblp.time.sleep'), pytest.raises(requests.exceptions.HTTPError):
        dblp.verify_reference({'title': 'Some unindexed title'})
    acl = _real_acl(_response(200, CLIENT_SIDE_SEARCH_PAGE))
    from refchecker.utils.source_trace import SourceUnavailableError
    with pytest.raises(SourceUnavailableError):
        acl.verify_reference({'title': 'Some unindexed title'})
    assert acl.unavailable_reason == 'search_results_rendered_client_side'


def test_dblp_without_a_title_is_not_applicable_in_the_hybrid():
    dblp = _real_dblp()
    checker = _hybrid(crossref=_NoMatch(), dblp=dblp)
    reference, *_ = _verify(checker, dict(MEDICAL_REFERENCE, title='', doi='10.1000/abc'))
    assert dblp.session.get.call_count == 0


def test_report_index_and_proceedings_states():
    reports = InstitutionalReportsChecker()
    assert reports.not_applicable_reason(MEDICAL_REFERENCE) == 'no_known_report_index'
    report_ref = {'title': 'A report', 'volume': '12', 'venue': 'Tech. Rep., Department of Statistics, University of Chicago'}
    assert reports.not_applicable_reason(report_ref) is None
    reports.session = _session(_response(503))
    with pytest.raises(requests.exceptions.HTTPError):
        reports.verify_reference(report_ref)
    proceedings = OfficialProceedingsChecker()
    assert proceedings.not_applicable_reason(MEDICAL_REFERENCE) == 'no_known_program'
    assert proceedings.not_applicable_reason(dict(MEDICAL_REFERENCE, title='')) == 'no_title'


def test_report_index_failure_is_recorded_in_the_hybrid():
    reports = InstitutionalReportsChecker()
    reports.session = Mock()
    reports.session.get.side_effect = requests.exceptions.ConnectionError('down')
    checker = _hybrid(crossref=_NoMatch(), institutional_reports=reports)
    report_ref = {'title': 'A report on things', 'volume': '12', 'authors': ['A. Example'], 'year': 2001,
                  'venue': 'Tech. Rep., Department of Statistics, University of Chicago'}
    reference, *_ = _verify(checker, report_ref)
    assert reference['_source_trace']['answers']['institutional_reports']['state'] == 'failed'


def test_semantic_scholar_skipped_when_the_complete_local_snapshot_answered():
    class LocalMiss:
        database_label = 'Semantic Scholar'

        def verify_reference(self, reference):
            return None, [], None

        def has_complete_coverage(self):
            return True

    checker = _hybrid(semantic_scholar=_NoMatch(), crossref=_NoMatch())
    checker.local_db_checkers = [('local_s2', 'Semantic Scholar', LocalMiss())]
    checker.local_db = checker.local_db_checkers[0][2]
    reference, *_ = _verify(checker, MEDICAL_REFERENCE)
    states = _states(reference)
    assert states['local_s2'] == 'negative'
    assert states['semantic_scholar'] == 'skipped'
    assert 'semantic_scholar' not in reference['_source_trace']['queried']


# ---------------------------------------------------------------------------
# Invariant: n_sources_negative <= |called| - |failed|
# ---------------------------------------------------------------------------

STATES = ('matched', 'found', 'negative', 'failed', 'not_applicable', 'skipped')
SOURCES = ('semantic_scholar', 'crossref', 'openalex', 'pubmed', 'dblp', 'datacite')


@pytest.mark.parametrize('combo', list(itertools.product(STATES, repeat=3)))
def test_negative_count_never_exceeds_called_minus_failed(combo):
    answers = {name: {'state': state, 'reason': 'rate_limited' if state == 'failed' else ''}
               for name, state in zip(SOURCES, combo)}
    trace = {'queried': [n for n, a in answers.items() if a['state'] in ('matched', 'found', 'negative', 'failed')],
             'failed': [{'name': n, 'failure_type': 'throttled'} for n, a in answers.items() if a['state'] == 'failed'],
             'answers': answers}
    matched = 'matched' in combo
    data = {'title': MEDICAL_REFERENCE['title'], '_matched_checker': 'x'} if matched else None
    row = rx.build_reference_row(CONTEXT, 1, dict(MEDICAL_REFERENCE), [] if matched else UNVERIFIED, None, data, trace)
    assert row['n_sources_negative'] <= len(row['sources_queried']) - len(row['sources_failed'])
    assert row['n_sources_negative'] == combo.count('negative')
    assert len(row['sources_failed']) == combo.count('failed')
    if not matched:
        expected = ('indeterminate' if combo.count('failed') or not combo.count('negative') else 'not_found')
        assert row['outcome'] == expected


def test_invariant_holds_for_a_trace_from_the_hybrid():
    checker, _ = _reported_case()
    reference, _data, errors, _url = _verify(checker, MEDICAL_REFERENCE)
    trace = reference['_source_trace']
    called = [n for n, a in trace['answers'].items() if a['state'] in ('matched', 'found', 'negative', 'failed')]
    assert sorted(trace['queried']) == sorted(called)
    row = rx.build_reference_row(CONTEXT, 1, reference, errors, None, None, trace)
    assert row['n_sources_negative'] <= len(called) - len(row['sources_failed'])


# ---------------------------------------------------------------------------
# --not-found-sources
# ---------------------------------------------------------------------------

def _trace(**states):
    return {'queried': [n for n, s in states.items() if s in ('negative', 'failed')],
            'failed': [{'name': n, 'failure_type': 'throttled'} for n, s in states.items() if s == 'failed'],
            'answers': {n: {'state': s, 'reason': ''} for n, s in states.items()}}


def test_only_listed_sources_count_toward_k():
    trace = _trace(semantic_scholar='failed', crossref='negative', dblp='negative', acl_anthology='negative',
                   datacite='not_applicable')
    assert rx.classify_outcome(UNVERIFIED, None, None, trace, 2) == 'not_found'
    listed = ('crossref', 'openalex', 'semantic_scholar', 'pubmed')
    assert rx.classify_outcome(UNVERIFIED, None, None, trace, 2, listed) == 'indeterminate'
    assert rx.classify_outcome(UNVERIFIED, None, None, trace, 1, listed) == 'not_found'
    row = rx.build_reference_row(CONTEXT, 1, dict(MEDICAL_REFERENCE), UNVERIFIED, None, None, trace,
                                 min_negative_sources=2, count_sources=listed)
    assert row['n_sources_negative'] == 3 and row['n_sources_negative_counted'] == 1
    assert row['outcome'] == 'indeterminate'
    # Unlisted sources are still recorded.
    assert 'dblp:negative' in row['source_answers']


def test_source_list_parsing():
    from refchecker.utils.source_trace import parse_source_list

    assert parse_source_list('crossref, OpenAlex,semantic-scholar,pubmed') == (
        'crossref', 'openalex', 'semantic_scholar', 'pubmed')
    assert parse_source_list('arxiv,s2,medline,crossref,crossref') == (
        'arxiv_citation', 'semantic_scholar', 'pubmed', 'crossref')
    assert parse_source_list('') == () and parse_source_list(None) == ()
    with pytest.raises(ValueError, match='unknown source'):
        parse_source_list('crossref,scopus')


def test_source_answers_round_trip():
    from refchecker.utils.source_trace import format_source_answers, parse_source_answers

    answers = {'crossref': {'state': 'negative', 'reason': ''},
               'semantic_scholar': {'state': 'failed', 'reason': 'rate_limited'},
               'datacite': {'state': 'not_applicable', 'reason': 'no_doi'}}
    text = format_source_answers(answers)
    assert text == 'crossref:negative; semantic_scholar:failed(rate_limited); datacite:not_applicable(no_doi)'
    assert parse_source_answers(text) == answers


def test_old_traces_without_answers_still_classify():
    old = {'queried': ['crossref', 'openalex'], 'failed': [{'name': 'openalex', 'failure_type': 'throttled'}]}
    row = rx.build_reference_row(CONTEXT, 1, dict(MEDICAL_REFERENCE), UNVERIFIED, None, None, old)
    assert row['outcome'] == 'indeterminate' and row['n_sources_negative'] == 1
    assert row['source_answers'] == 'crossref:negative; openalex:failed(rate_limited)'


def test_summary_counts_answers_per_source():
    trace = _trace(crossref='negative', semantic_scholar='failed', datacite='not_applicable')
    rows = [rx.build_reference_row(CONTEXT, 1, dict(MEDICAL_REFERENCE), UNVERIFIED, None, None, trace)]
    summary = rx.build_summary([], rows)
    assert summary['source_answer_counts']['crossref'] == {'negative': 1}
    assert summary['source_answer_counts_unmatched']['semantic_scholar'] == {'failed': 1}
    assert summary['source_answer_counts']['datacite'] == {'not_applicable': 1}


def test_schema_version_and_columns():
    assert rx.SCHEMA_VERSION == 7
    for column in ('source_answers', 'n_sources_negative_counted', 'ref_volume', 'ref_first_page',
                   'pre_indexing_era', 'ref_doi_source', 'locator_check', 'locator_occupied_by_title',
                   'locator_occupied_by_doi', 'locator_title_similarity', 'locator_same_first_author',
                   'locator_source', 'locator_query', 'source_queries',
                   'outcome_reason', 'title_as_parsed', 'title_repaired_from_doi', 'matched_by', 'merge_title',
                   'place_testable', 'place_missing_fields', 'place_result', 'author_near_miss'):
        assert column in rx.REFERENCE_COLUMNS


def test_manifest_records_the_source_list(tmp_path):
    run = rx.ResearchRun(export_prefix=str(tmp_path / 'audit'), min_negative_sources=2,
                         not_found_sources=('crossref', 'pubmed'))
    manifest = run.build_manifest('completed')
    assert manifest['thresholds']['not_found_sources'] == ['crossref', 'pubmed']
    assert 'among crossref, pubmed' in manifest['thresholds']['not_found_rule']
    assert 'dblp' in manifest['thresholds']['domain_limited_sources']


def test_cli_validation_and_command_line_for_the_source_list():
    from types import SimpleNamespace

    from refchecker.core.research_cli import build_research_run, research_command_line, validate_research_args

    base = dict(no_llm=True, structured_sources=None, sample=None, sample_stratify_by=None, paper_list='l.txt',
                validation_sample=None, research_export='out/a', retry_failed=False, validation_score=None,
                llm_provider=None, hallucination_provider=None)
    assert 'use it with --not-found-min-sources' in validate_research_args(
        SimpleNamespace(**base, not_found_min_sources=0, not_found_sources='crossref'))
    assert 'unknown source' in validate_research_args(
        SimpleNamespace(**base, not_found_min_sources=2, not_found_sources='crossref,nope'))
    args = SimpleNamespace(**base, not_found_min_sources=2, not_found_sources='crossref, pubmed')
    assert validate_research_args(args) is None
    argv = research_command_line(args)
    assert argv[argv.index('--not-found-sources') + 1] == 'crossref,pubmed'
    run = build_research_run(args, ['doi:10.1/x'], {}, None, command_line=[], embedded=True)
    assert run.not_found_sources == ('crossref', 'pubmed') and run.min_negative_sources == 2


def test_cli_parser_accepts_the_flag(monkeypatch):
    import sys

    from refchecker.core import refchecker as refchecker_module

    captured = {}

    def fake_validate(args):
        captured['args'] = args
        return 'stop here'

    monkeypatch.setattr('refchecker.core.research_cli.validate_research_args', fake_validate)
    monkeypatch.setattr(sys, 'argv', ['academic-refchecker', '--paper-list', 'x.txt', '--not-found-min-sources', '2',
                                      '--not-found-sources', 'crossref,pubmed'])
    refchecker_module.main()
    assert captured['args'].not_found_sources == 'crossref,pubmed'


def test_web_research_args_carry_the_source_list(tmp_path):
    from backend.research_runs import research_args

    args = research_args(tmp_path, {'paper_list_name': 'papers.txt', 'not_found_min_sources': 2,
                                    'not_found_sources': 'crossref,pubmed'})
    assert args.not_found_sources == 'crossref,pubmed' and args.not_found_min_sources == 2
