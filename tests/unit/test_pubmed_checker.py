"""PubMed (NCBI E-utilities) as a verification source. All HTTP is mocked."""

import json
from unittest.mock import Mock, patch

import pytest
import requests

from refchecker.checkers import pubmed as pubmed_module
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.checkers.pubmed import PubMedReferenceChecker, looks_biomedical
from refchecker.core import research_export as rx

# A monograph-era journal article that only MEDLINE indexes (no DOI).
ANATOMY_REFERENCE = {
    'title': 'The arrangement of the muscles of the human hand',
    'authors': ['Example A', 'Sample BC'],
    'year': 1957,
    'venue': 'J Anat',
}

ESEARCH_HIT = {'esearchresult': {'count': '1', 'idlist': ['13400001']}}
ESEARCH_EMPTY = {'esearchresult': {'count': '0', 'idlist': []}}
ESUMMARY = {
    'result': {
        'uids': ['13400001'],
        '13400001': {
            'uid': '13400001',
            'title': 'The arrangement of the muscles of the human hand.',
            'authors': [{'name': 'Example A', 'authtype': 'Author'}, {'name': 'Sample BC', 'authtype': 'Author'},
                        {'name': 'Some Study Group', 'authtype': 'CollectiveName'}],
            'pubdate': '1957 Jan',
            'source': 'J Anat',
            'fulljournalname': 'Journal of anatomy',
            'volume': '91', 'issue': '1', 'pages': '1-12',
            'articleids': [{'idtype': 'pubmed', 'value': '13400001'}],
            'elocationid': '',
            'pubtype': ['Journal Article'],
        },
    },
}


def _response(status, payload=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(payload if payload is not None else {}).encode()
    response.headers.update(headers or {})
    return response


def _checker(*responses, **kwargs):
    checker = PubMedReferenceChecker(**kwargs)
    checker.session = Mock()
    checker.session.get.side_effect = list(responses)
    return checker


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(pubmed_module.time, 'sleep', lambda *_: None)
    monkeypatch.setattr(pubmed_module, '_shared_throttle', lambda: Mock())
    monkeypatch.delenv('NCBI_API_KEY', raising=False)
    monkeypatch.delenv('REFCHECKER_CONTACT_EMAIL', raising=False)


def test_search_then_summary_maps_to_the_shared_verified_data_shape():
    checker = _checker(_response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    data, errors, url = checker.verify_reference(dict(ANATOMY_REFERENCE))
    assert errors == []
    assert url == 'https://pubmed.ncbi.nlm.nih.gov/13400001/'
    assert data['title'] == 'The arrangement of the muscles of the human hand'
    assert data['year'] == 1957 and data['venue'] == 'Journal of anatomy' and data['journal_abbrev'] == 'J Anat'
    assert data['authors'] == [{'name': 'A. Example'}, {'name': 'B. C. Sample'}]
    assert data['pmid'] == '13400001' and data['externalIds'] == {'PubMed': '13400001'}
    assert data['_matched_database'] == 'PubMed'
    first = checker.session.get.call_args_list[0]
    term = first.kwargs['params']['term']
    assert 'arrangement[ti]' in term and 'Example[au]' in term and '1956:1958[dp]' in term
    assert first.kwargs['params']['db'] == 'pubmed' and first.kwargs['params']['tool'] == 'refchecker'


def test_falls_back_to_title_only_search():
    checker = _checker(_response(200, ESEARCH_EMPTY), _response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    data, _errors, _url = checker.verify_reference(dict(ANATOMY_REFERENCE))
    assert data is not None
    second_term = checker.session.get.call_args_list[1].kwargs['params']['term']
    assert '[au]' not in second_term and '[dp]' not in second_term


def test_no_record_is_a_valid_negative_answer():
    checker = _checker(_response(200, ESEARCH_EMPTY), _response(200, ESEARCH_EMPTY))
    assert checker.verify_reference(dict(ANATOMY_REFERENCE)) == (None, [], None)


def test_dissimilar_record_is_not_accepted():
    summary = json.loads(json.dumps(ESUMMARY))
    summary['result']['13400001']['title'] = 'Completely unrelated cardiology outcomes in a registry'
    checker = _checker(_response(200, ESEARCH_HIT), _response(200, summary))
    assert checker.verify_reference(dict(ANATOMY_REFERENCE)) == (None, [], None)


@pytest.mark.parametrize('changes, expected', [
    ({'year': 1962, 'doi': '10.1000/other'}, {'year', 'doi'}),
    ({'authors': ['Other Z']}, {'author'}),
])
def test_year_author_and_doi_disagreements_are_reported(changes, expected):
    summary = json.loads(json.dumps(ESUMMARY))
    summary['result']['13400001']['articleids'].append({'idtype': 'doi', 'value': '10.1000/anat.1957.1'})
    checker = _checker(_response(200, ESEARCH_HIT), _response(200, summary))
    data, errors, _url = checker.verify_reference(dict(ANATOMY_REFERENCE, **changes))
    kinds = {error.get('error_type') or error.get('warning_type') for error in errors}
    assert kinds == expected
    assert data['doi'] == '10.1000/anat.1957.1'


def test_wrong_year_and_wrong_authors_together_are_not_accepted():
    checker = _checker(_response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    reference = dict(ANATOMY_REFERENCE, year=1962, authors=['Other Z'])
    assert checker.verify_reference(reference) == (None, [], None)


def test_pmid_is_looked_up_directly():
    checker = _checker(_response(200, ESUMMARY))
    data, _errors, _url = checker.verify_reference({'title': '', 'pmid': '13400001'})
    assert data['pmid'] == '13400001'
    assert checker.session.get.call_args.kwargs['params']['id'] == '13400001'


@pytest.mark.parametrize('responses, exc_status', [
    ([_response(429)] * 3, 429),
    ([_response(503)] * 3, 503),
    ([_response(200, {'error': 'API rate limit exceeded'})] * 3, 429),
])
def test_throttling_and_server_errors_raise_after_retries(responses, exc_status):
    checker = _checker(*responses)
    with pytest.raises(requests.exceptions.HTTPError) as info:
        checker.verify_reference(dict(ANATOMY_REFERENCE))
    assert info.value.response.status_code == exc_status
    assert checker.session.get.call_count == 3


def test_timeouts_raise_after_retries():
    checker = PubMedReferenceChecker()
    checker.session = Mock()
    checker.session.get.side_effect = requests.exceptions.Timeout('slow')
    with pytest.raises(requests.exceptions.Timeout):
        checker.verify_reference(dict(ANATOMY_REFERENCE))
    assert checker.session.get.call_count == 3


def test_retry_recovers_after_a_rate_limit():
    checker = _checker(_response(429, headers={'Retry-After': '1'}), _response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    data, _errors, _url = checker.verify_reference(dict(ANATOMY_REFERENCE))
    assert data is not None


def test_api_key_and_contact_email(monkeypatch):
    checker = _checker(_response(200, ESEARCH_EMPTY), _response(200, ESEARCH_EMPTY))
    assert checker.min_interval() == pytest.approx(0.34)
    monkeypatch.setenv('NCBI_API_KEY', 'env-key')
    monkeypatch.setenv('REFCHECKER_CONTACT_EMAIL', 'lab@example.org')
    assert checker.min_interval() == pytest.approx(0.11)
    checker.verify_reference(dict(ANATOMY_REFERENCE))
    params = checker.session.get.call_args.kwargs['params']
    assert params['api_key'] == 'env-key' and params['email'] == 'lab@example.org'
    checker.set_contact(email='run@example.org', api_key='run-key')
    assert checker._api_key() == 'run-key' and checker._contact_email() == 'run@example.org'


def test_requests_are_spaced_by_the_shared_host_throttle(monkeypatch):
    throttle = Mock()
    monkeypatch.setattr(pubmed_module, '_shared_throttle', lambda: throttle)
    checker = _checker(_response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    checker.verify_reference(dict(ANATOMY_REFERENCE))
    assert [call.args for call in throttle.wait.call_args_list] == [(pubmed_module.EUTILS_HOST, 0.34)] * 2


def test_not_applicable_without_a_title_or_pmid():
    checker = PubMedReferenceChecker()
    assert checker.not_applicable_reason({'title': ''}) == 'no_title'
    assert checker.not_applicable_reason({'title': '', 'pmid': '123456'}) is None
    assert checker.not_applicable_reason(ANATOMY_REFERENCE) is None


@pytest.mark.parametrize('reference, expected', [
    ({'title': 'x', 'venue': 'N Engl J Med'}, True),
    ({'title': 'Muscles of the hand', 'venue': 'J Anat'}, True),
    ({'title': 'Outcomes in patients after surgery', 'venue': ''}, True),
    ({'title': 'x', 'pmid': '1'}, True),
    ({'title': 'Attention is all you need', 'venue': 'NeurIPS'}, False),
    ({'title': 'Social media analytics at scale', 'venue': 'Proc. KDD'}, False),
    ({'title': 'Neural networks for parsing', 'venue': 'ACL'}, False),
])
def test_biomedical_heuristic(reference, expected):
    assert looks_biomedical(reference) is expected


# ---------------------------------------------------------------------------
# In the hybrid checker
# ---------------------------------------------------------------------------

class _NoMatch:
    def __init__(self):
        self.calls = 0

    def verify_reference(self, reference):
        self.calls += 1
        return None, [], None


class _Recorder:
    def __init__(self, result=(None, [], None), exc=None):
        self.result, self.exc, self.calls = result, exc, 0

    def verify_reference(self, reference):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.result


def _hybrid(**sources):
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        checker = EnhancedHybridReferenceChecker(enable_openalex=False, enable_crossref=False,
                                                 enable_arxiv_citation=False)
    for name in ('local_db', 'semantic_scholar', 'crossref', 'openalex', 'dblp', 'acl_anthology', 'paperclip',
                 'openreview', 'arxiv_citation', 'official_proceedings', 'institutional_reports', 'datacite',
                 'pubmed'):
        setattr(checker, name, sources.get(name))
    return checker


def _pubmed_match():
    checker = _checker(_response(200, ESEARCH_HIT), _response(200, ESUMMARY))
    return checker


def test_hybrid_verifies_a_medline_only_reference_through_pubmed():
    pubmed = _pubmed_match()
    crossref, openalex = _NoMatch(), _NoMatch()
    checker = _hybrid(semantic_scholar=_NoMatch(), crossref=crossref, openalex=openalex, pubmed=pubmed)
    reference = dict(ANATOMY_REFERENCE)
    data, errors, url = checker.verify_reference(reference)
    assert data['_matched_checker'] == 'pubmed' and data['_matched_database'] == 'PubMed'
    assert url == 'https://pubmed.ncbi.nlm.nih.gov/13400001/'
    assert not [error for error in errors if error.get('error_type') == 'unverified']
    answers = reference['_source_trace']['answers']
    assert answers['pubmed']['state'] == 'matched'
    row = rx.build_reference_row({}, 1, reference, errors, url, data, reference['_source_trace'])
    assert row['outcome'] == 'verified' and row['matched_source'] == 'PubMed' and row['matched_id'] == 'pmid:13400001'


def test_biomedical_reference_asks_pubmed_in_the_parallel_round():
    pubmed = _Recorder()
    checker = _hybrid(crossref=_NoMatch(), pubmed=pubmed, official_proceedings=_Recorder())
    reference = dict(ANATOMY_REFERENCE)
    checker.verify_reference(reference)
    assert pubmed.calls == 1
    queried = reference['_source_trace']['queried']
    # Asked alongside Crossref, before the proceedings fallback.
    assert queried.index('pubmed') < queried.index('official_proceedings')


def test_other_references_reach_pubmed_as_a_last_resort():
    pubmed = _Recorder()
    checker = _hybrid(crossref=_NoMatch(), pubmed=pubmed)
    reference = {'title': 'A general theory of distributed widgets', 'authors': ['C. Author'], 'year': 2015,
                 'venue': 'Proc. Widget Symposium'}
    data, errors, _url = checker.verify_reference(reference)
    assert data is None and pubmed.calls == 1
    assert reference['_source_trace']['answers']['pubmed']['state'] == 'negative'
    assert errors[0]['sources_negative'] == 2


def test_pubmed_is_not_asked_when_another_source_matched():
    pubmed = _Recorder()
    record = {'title': ANATOMY_REFERENCE['title'], 'authors': [{'name': 'A. Example'}], 'year': 1957}
    checker = _hybrid(semantic_scholar=_Recorder(result=(record, [], 'https://example.org/r')), pubmed=pubmed)
    data, _errors, _url = checker.verify_reference(dict(ANATOMY_REFERENCE))
    assert data is not None and pubmed.calls == 0


@pytest.mark.parametrize('status, reason', [(429, 'rate_limited'), (503, 'server_error')])
def test_pubmed_failures_are_recorded_as_failures(status, reason):
    pubmed = _checker(*[_response(status)] * 6)
    checker = _hybrid(crossref=_NoMatch(), pubmed=pubmed)
    reference = dict(ANATOMY_REFERENCE)
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'):
        data, errors, _url = checker.verify_reference(reference)
    assert data is None
    assert reference['_source_trace']['answers']['pubmed'] == {'state': 'failed', 'reason': reason}
    assert 'PubMed' in errors[0]['error_details']
    row = rx.build_reference_row({}, 1, reference, errors, None, None, reference['_source_trace'])
    assert row['outcome'] == 'indeterminate'


def test_pubmed_timeout_is_recorded_as_timeout():
    pubmed = PubMedReferenceChecker()
    pubmed.session = Mock()
    pubmed.session.get.side_effect = requests.exceptions.Timeout('slow')
    checker = _hybrid(crossref=_NoMatch(), pubmed=pubmed)
    reference = dict(ANATOMY_REFERENCE)
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'):
        checker.verify_reference(reference)
    assert reference['_source_trace']['answers']['pubmed'] == {'state': 'failed', 'reason': 'timeout'}


def test_hybrid_builds_the_pubmed_checker_with_contact_details(monkeypatch):
    monkeypatch.setenv('REFCHECKER_CONTACT_EMAIL', 'env@example.org')
    checker = EnhancedHybridReferenceChecker(enable_openalex=False, enable_crossref=False,
                                             enable_arxiv_citation=False, enable_acl_anthology=False,
                                             ncbi_api_key='ctor-key')
    assert isinstance(checker.pubmed, PubMedReferenceChecker)
    assert checker.pubmed.email == 'env@example.org' and checker.pubmed.api_key == 'ctor-key'
    checker.set_contact_credentials('run@example.org', 'run-key')
    assert checker.pubmed.email == 'run@example.org' and checker.pubmed.api_key == 'run-key'
    disabled = EnhancedHybridReferenceChecker(enable_openalex=False, enable_crossref=False,
                                              enable_arxiv_citation=False, enable_pubmed=False)
    assert disabled.pubmed is None
