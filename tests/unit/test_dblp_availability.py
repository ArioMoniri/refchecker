"""DBLP: non-JSON answers and non-computer-science references (no network).

The DBLP search API can answer with an HTML page instead of JSON (an HTTP 202
"making sure you're not a bot" challenge). That is a failed lookup, recorded
as ``failed(non_json_response)``, never a crash and never "not found". A
reference that clearly lies outside computer science is not sent to DBLP and
is recorded as ``not_applicable(non_cs_venue)``, which counts as neither a
negative answer nor a failure.
"""

import json
from unittest.mock import Mock, patch

import requests

from refchecker.checkers.dblp import DBLPNonJSONResponse, DBLPReferenceChecker
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.core import research_export as rx
from refchecker.utils.source_trace import outside_computer_science

CONTEXT = {'paper_id': 'doi:10.1000/citing', 'input_spec': 'doi:10.1000/citing', 'extraction_method': 'crossref_deposited'}
CS_REFERENCE = {
    'title': 'Scheduling example workloads on imaginary clusters',
    'authors': ['Ann Author'], 'year': 2019, 'venue': 'Proceedings of the Example Symposium on Computing Systems',
}
CLINICAL_REFERENCE = {
    'title': 'Long-term outcomes of a hypothetical treatment in imaginary patients',
    'authors': ['A. Example'], 'year': 2011, 'venue': 'Journal of Example Medicine',
}
CHALLENGE_PAGE = "<!doctype html><html><head><title>Making sure you're not a bot!</title></head></html>"


def _response(status, body, content_type):
    response = requests.Response()
    response.status_code = status
    response._content = body.encode()
    response.headers['Content-Type'] = content_type
    return response


def _challenge():
    return _response(202, CHALLENGE_PAGE, 'text/html; charset=utf-8')


def _dblp(*responses):
    dblp = DBLPReferenceChecker()
    dblp.session = Mock()
    dblp.session.get.side_effect = list(responses)
    return dblp


def _hybrid(**sources):
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        checker = EnhancedHybridReferenceChecker(enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False)
    for name in ('local_db', 'semantic_scholar', 'crossref', 'openalex', 'dblp', 'acl_anthology', 'paperclip',
                 'openreview', 'arxiv_citation', 'official_proceedings', 'institutional_reports', 'datacite',
                 'pubmed'):
        setattr(checker, name, sources.get(name))
    return checker


class _NoMatch:
    def verify_reference(self, reference):
        return None, [], None


def _row(checker, reference):
    reference = dict(reference)
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'), patch('refchecker.checkers.dblp.time.sleep'):
        data, errors, url = checker.verify_reference(reference)
    return rx.build_reference_row(CONTEXT, 1, reference, errors, url, data, reference['_source_trace'])


def test_bot_challenge_page_is_a_non_json_failure_not_a_crash():
    dblp = _dblp(_challenge())
    try:
        dblp.verify_reference(CS_REFERENCE)
    except DBLPNonJSONResponse as exc:
        assert exc.failure_type == 'non_json_response'
        assert 'HTTP 202' in str(exc)
    else:  # pragma: no cover
        raise AssertionError('a challenge page must not read as "no match"')
    # A challenge page does not clear in a second: it is not retried.
    assert dblp.session.get.call_count == 1


def test_html_with_status_200_and_unparsable_json_are_non_json():
    for response in (_response(200, '<html>maintenance</html>', 'text/html'),
                     _response(200, 'not json at all', 'application/json')):
        dblp = _dblp(response)
        try:
            dblp.verify_reference(CS_REFERENCE)
        except DBLPNonJSONResponse:
            pass
        else:  # pragma: no cover
            raise AssertionError('unreadable answer must be a failure')
        DBLPReferenceChecker.reset_non_json_state()


def test_hybrid_records_failed_non_json_response():
    checker = _hybrid(crossref=_NoMatch(), dblp=_dblp(_challenge(), _challenge()))
    row = _row(checker, CS_REFERENCE)
    assert 'dblp:failed(non_json_response)' in row['source_answers']
    assert {'name': 'dblp', 'reason': 'non_json_response'} in row['sources_failed']
    assert row['outcome'] == 'indeterminate'
    assert checker.api_stats['dblp']['error'] == 1


def test_repeated_challenges_stop_the_requests_for_a_while():
    dblp = _dblp(*[_challenge()] * 3)
    for _ in range(3):
        try:
            dblp.verify_reference(CS_REFERENCE)
        except DBLPNonJSONResponse:
            pass
    assert dblp.session.get.call_count == 3
    # Tripped: the next lookups fail the same way without a request.
    for _ in range(5):
        try:
            dblp.verify_reference(CS_REFERENCE)
        except DBLPNonJSONResponse as exc:
            assert exc.failure_type == 'non_json_response'
    assert dblp.session.get.call_count == 3


def test_json_answer_still_parses():
    payload = {'result': {'hits': {'hit': [{'info': {
        'title': 'Scheduling example workloads on imaginary clusters.', 'year': '2019',
        'authors': {'author': [{'text': 'Ann Author'}]}, 'venue': 'Example Symposium',
        'url': 'https://dblp.org/rec/conf/example/Author19',
    }}]}}}
    dblp = _dblp(_response(200, json.dumps(payload), 'application/json'))
    data, errors, url = dblp.verify_reference(CS_REFERENCE)
    assert data['source'] == 'dblp' and url.endswith('Author19') and errors == []


def test_clinical_reference_is_not_applicable_to_dblp():
    dblp = _dblp()
    checker = _hybrid(crossref=_NoMatch(), dblp=dblp)
    row = _row(checker, CLINICAL_REFERENCE)
    assert 'dblp:not_applicable(non_cs_venue)' in row['source_answers']
    assert dblp.session.get.call_count == 0
    # Neither a negative answer nor a failure.
    assert row['n_sources_negative'] == 1  # crossref only
    assert 'dblp' not in row['sources_queried']
    assert row['sources_failed'] == []
    assert row['outcome'] == 'not_found'


def test_non_cs_heuristic_is_conservative():
    assert outside_computer_science(CLINICAL_REFERENCE)
    assert not outside_computer_science(CS_REFERENCE)
    # Biomedical but computational: DBLP may hold it.
    assert not outside_computer_science({'title': 'Deep learning for tumour segmentation in patients',
                                         'venue': 'Medical Image Computing and Computer Assisted Intervention'})
    assert not outside_computer_science({'title': 'Prediction of disease progression',
                                         'venue': 'Journal of Biomedical Informatics'})
    # Nothing marks it biomedical: DBLP is asked.
    assert not outside_computer_science({'title': 'A survey of example methods', 'venue': 'Example Letters'})


def test_probe_reports_a_refusal_and_an_answer():
    DBLPReferenceChecker.reset_non_json_state()
    assert DBLPReferenceChecker.probe_available(_dblp(_challenge())) is False
    DBLPReferenceChecker.reset_non_json_state()
    payload = {'result': {'hits': {'hit': []}}}
    assert DBLPReferenceChecker.probe_available(_dblp(_response(200, json.dumps(payload), 'application/json'))) is True
    # A timeout is not a refusal: asking again may well help.
    assert DBLPReferenceChecker.probe_available(
        _dblp(requests.exceptions.Timeout('slow'), requests.exceptions.Timeout('slow'))) is True
    DBLPReferenceChecker.reset_non_json_state()
