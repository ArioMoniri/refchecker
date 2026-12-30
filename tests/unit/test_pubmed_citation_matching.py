"""ECitMatch: many cited places per request, and a record counts only when every field agrees."""

import json
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker

TITLE = 'Outcomes of a fictional graft in imaginary patients'
CITED = {'title': TITLE, 'authors': ['Alder B', 'Birch C'], 'year': 2018, 'venue': 'Radiology', 'type': 'non-arxiv',
         'raw_text': f'Alder B, Birch C. {TITLE}. Radiology. 2018;69(4):1197-1202.'}
RECORD = {'uid': '99999901', 'title': TITLE + '.', 'pubdate': '2018 Apr', 'source': 'Radiology', 'fulljournalname': 'Radiology',
          'volume': '69', 'pages': '1197-202', 'authors': [{'name': 'Alder B', 'authtype': 'Author'}, {'name': 'Birch C', 'authtype': 'Author'}]}
OTHER = dict(CITED, title='A second invented study of imaginary shunts', raw_text='Alder B, Birch C. A second invented study of imaginary '
             'shunts. Radiology. 2018;70(1):1-9.')


class Sources:
    """PubMed knows RECORD; every other source answers with nothing."""

    def __init__(self, record=RECORD, status=200, answer='99999901'):
        self.record, self.status, self.answer, self.asked = record, status, answer, []

    def send(self, _adapter, request, **_kwargs):
        parts = urlsplit(request.url)
        query = {name: values[0] for name, values in parse_qs(parts.query).items()}
        self.asked.append((parts.netloc, parts.path.rsplit('/', 1)[-1], query))
        response = requests.Response()
        response.status_code, response.url, response.request, body = 200, request.url, request, {}
        if parts.path.endswith('ecitmatch.cgi'):
            response.status_code = self.status
            body = ''.join(f"{line}{self.answer if '|69|1197|' in line else 'NOT_FOUND'}\n" for line in query['bdata'].split('\r'))
        elif parts.path.endswith('esummary.fcgi'):
            body = {'result': {'uids': ['99999901'], '99999901': self.record}}
        elif parts.path.endswith('esearch.fcgi'):
            body = {'esearchresult': {'idlist': []}}
        elif parts.netloc == 'api.crossref.org':
            body = {'message': {'items': []}}
        elif parts.netloc == 'api.openalex.org':
            body = {'results': []}
        elif parts.netloc == 'api.semanticscholar.org':
            body = {'data': []}
        else:
            response.status_code = 404
        response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
        response.headers['Content-Type'] = 'application/json'
        return response

    def check(self, reference, *others):
        with mock.patch.object(requests.adapters.HTTPAdapter, 'send', self.send_bound()), mock.patch('time.sleep', lambda _seconds: None):
            hybrid = EnhancedHybridReferenceChecker()
            hybrid.prefetch_dois([reference, *others])
            before = len(self.asked)
            data, errors, url = hybrid.verify_reference(reference)
        return data, errors, url, [host for host, _path, _query in self.asked[before:]]

    def send_bound(self):
        return lambda adapter, request, **kwargs: self.send(adapter, request, **kwargs)


def test_an_agreeing_record_needs_no_further_request():
    sources = Sources()
    reference = dict(CITED)
    data, errors, url, asked = sources.check(reference, dict(OTHER))
    assert data['title'] == TITLE and errors == [] and url == 'https://pubmed.ncbi.nlm.nih.gov/99999901/'
    assert 'api.semanticscholar.org' not in asked and 'api.crossref.org' not in asked
    answers = reference['_source_trace']['answers']
    assert answers.pop('pubmed') == {'state': 'matched', 'reason': ''}
    assert {'semantic_scholar', 'crossref', 'openalex', 'dblp', 'datacite'} <= set(answers)
    assert all(answer == {'state': 'skipped', 'reason': 'confirmed_by_pubmed'} for answer in answers.values())
    assert reference['_source_trace']['queried'] == ['pubmed']


def test_the_citations_go_out_in_one_request():
    sources = Sources()
    sources.check(dict(CITED), dict(OTHER))
    requests_sent = [query for _host, path, query in sources.asked if path == 'ecitmatch.cgi']
    assert len(requests_sent) == 1 and requests_sent[0]['db'] == 'pubmed'
    assert requests_sent[0]['bdata'].split('\r') == ['Radiology|2018|69|1197|Alder|0|', 'Radiology|2018|70|1|Alder|1|']


@pytest.mark.parametrize('cited', [
    {'title': 'Fictional stent placement in imaginary shunts'},
    {'title': 'Outcomes of a fictional stent in imaginary patients'},
    {'authors': ['Alder B', 'Roe J']},
    {'authors': ['Alder B', 'Birch C', 'Doe A']},
], ids=['invented title', 'one word of the title', 'an author', 'one author more'])
def test_a_difference_sends_the_citation_the_ordinary_way(cited):
    asked = Sources().check(dict(CITED, **cited), dict(OTHER))[3]
    assert {'api.semanticscholar.org', 'api.crossref.org', 'api.openalex.org'} <= set(asked)


@pytest.mark.parametrize('record', [{'pubdate': '2017'}, {'volume': '68'}, {'pages': '1190-1202'}, {'authors': []},
                                    {'source': 'Lancet', 'fulljournalname': 'The Lancet'}])
def test_a_record_that_differs_is_not_used(record):
    """The citation matcher corrects some fields itself, so its answer is compared again."""
    asked = Sources(record={**RECORD, **record}).check(dict(CITED), dict(OTHER))[3]
    assert 'api.semanticscholar.org' in asked


@pytest.mark.parametrize('settings', [{'status': 500}, {'status': 429}, {'answer': 'AMBIGUOUS 99999901,99999902'}, {'answer': 'NOT_FOUND'}])
def test_no_answer_is_no_evidence(settings):
    reference = dict(CITED)
    data, errors, _url, asked = Sources(**settings).check(reference, dict(OTHER))
    assert 'api.semanticscholar.org' in asked and data is None
    plain = dict(CITED)
    assert Sources(**settings).check(plain)[1] == errors  # as without the batch (one reference is not sent)
    assert reference['_source_trace']['answers'] == plain['_source_trace']['answers']


@pytest.mark.parametrize('identifier', [{'doi': '10.5555/a.1'}, {'pmid': '123456'}, {'url': 'https://doi.org/10.5555/a.1'}, {'type': 'arxiv'}, {'title': ''}])
def test_what_is_not_sent(identifier):
    from refchecker.checkers.pubmed import PubMedReferenceChecker
    assert PubMedReferenceChecker._place_key(CITED) == ('Radiology', '2018', '69', '1197', 'Alder')
    assert PubMedReferenceChecker._place_key({**CITED, **identifier}) is None
