"""Record the HTTP answers of the bibliographic sources, and replay them offline.

Both modes sit at the one place every source goes through, the ``requests``
transport adapter, so the code under test runs unchanged. The replay never
opens a connection: a request without a recorded answer is listed in
``missing`` and fails like an outage, so it cannot be mistaken for "no match".
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import re
import threading
from typing import Any, Dict, Iterator, List
from unittest import mock
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import requests

#: Never written to a recording: who asked, and with which key.
PRIVATE_PARAMS = frozenset({'api_key', 'apikey', 'key', 'mailto', 'email', 'tool', 'token'})
KEPT_HEADERS = ('Content-Type', 'Location')
#: Large fields no check reads. They are removed from recorded JSON answers.
DROPPED_FIELDS = frozenset({
    'reference', 'references', 'referenced_works', 'related_works', 'abstract', 'abstract_inverted_index', 'license',
    'concepts', 'topics', 'keywords', 'mesh', 'counts_by_year', 'institutions', 'affiliations', 'affiliation',
    'raw_affiliation_strings', 'sustainable_development_goals', 'tldr', 'embedding', 'assertion', 'indexed',
    'content-domain', 'citation_normalized_percentile', 'cited_by_percentile_year', 'x_query', 'funder', 'awards',
    'role', 'sequence', 'ORCID', 'listed_in', 'disclaimer', 'created', 'deposited', 'update-policy',
    'funders', 'apc_list', 'apc_paid', 'corresponding_institution_ids', 'history',
})


def request_key(method: str, url: str, body: Any) -> str:
    """One request, without the private parameters and whatever their order."""
    parts = urlsplit(url)
    query = sorted((name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)
                   if name.lower() not in PRIVATE_PARAMS)
    key = f'{method.upper()} ' + urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))
    if body:
        data = body if isinstance(body, bytes) else str(body).encode('utf-8')
        key += ' body:' + hashlib.sha256(data).hexdigest()[:16]
    return key


def _prune(value: Any) -> Any:
    if isinstance(value, dict):
        return {name: _prune(item) for name, item in value.items() if name not in DROPPED_FIELDS}
    if isinstance(value, list):
        return [_prune(item) for item in value]
    return value


def _stored_body(text: str) -> str:
    try:
        return json.dumps(_prune(json.loads(text)), ensure_ascii=False, separators=(',', ':'))
    except ValueError:
        return text


def _response(request: requests.PreparedRequest, entry: Dict[str, Any]) -> requests.Response:
    response = requests.Response()
    response.status_code = entry['status']
    response.headers.update(entry.get('headers') or {})
    response.url = request.url
    response.request = request
    response.encoding = 'utf-8'
    response.raw = io.BytesIO(entry['body'].encode('utf-8'))
    return response


class Recording:
    """Answers by request key."""

    def __init__(self) -> None:
        self.entries: Dict[str, Dict[str, Any]] = {}
        self.missing: List[str] = []
        self.used: set = set()
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: str) -> 'Recording':
        recording = cls()
        with gzip.open(path, 'rt', encoding='utf-8') as handle:
            for line in handle:
                entry = json.loads(line)
                recording.entries[entry.pop('request')] = entry
        return recording

    def save(self, path: str) -> None:
        # No name and no time in the gzip header: the same answers give the same file.
        with open(path, 'wb') as raw, gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) as handle:
            for key in sorted(self.entries):
                entry = dict(self.entries[key], body=_stored_body(self.entries[key]['body']))
                line = json.dumps({'request': key, **entry}, ensure_ascii=False)
                handle.write(line.encode('utf-8') + b'\n')

    @contextlib.contextmanager
    def record(self, only_missing: bool = False) -> Iterator['Recording']:
        """Ask the sources and keep every answer. A later success replaces a 429 or 5xx.

        With *only_missing*, a request whose answer is recorded is not sent again.
        """
        send = requests.adapters.HTTPAdapter.send

        def recording_send(adapter: Any, request: Any, **kwargs: Any) -> requests.Response:
            key = request_key(request.method, request.url, request.body)
            with self._lock:
                self.used.add(key)
                known = self.entries.get(key) if only_missing else None
            if known and known['status'] != 429 and known['status'] < 500:
                return _response(request, known)
            kwargs['stream'] = False
            response = send(adapter, request, **kwargs)
            response.content  # read it now, so the text below is complete
            with self._lock:
                self.entries[key] = {
                    'status': response.status_code,
                    'headers': {name: response.headers[name] for name in KEPT_HEADERS if name in response.headers},
                    'body': _stored_body(response.text),
                }
            return response

        with mock.patch.object(requests.adapters.HTTPAdapter, 'send', recording_send):
            yield self

    @contextlib.contextmanager
    def replay(self) -> Iterator['Recording']:
        """Answer from the recording only, without waiting between requests."""
        from refchecker.utils.http_throttle import HOST_THROTTLE

        def replaying_send(_adapter: Any, request: Any, **_kwargs: Any) -> requests.Response:
            key = request_key(request.method, request.url, request.body)
            with self._lock:
                entry = self.entries.get(key)
                (self.used.add if entry else self.missing.append)(key)
            if entry is None:
                raise requests.exceptions.ConnectionError(f'not recorded: {key}')
            return _response(request, entry)

        with mock.patch.object(requests.adapters.HTTPAdapter, 'send', replaying_send), \
                mock.patch.object(HOST_THROTTLE, 'wait', lambda *_args, **_kwargs: 0.0), \
                mock.patch('time.sleep', lambda _seconds: None):
            yield self


def _names(record: Dict[str, Any]) -> List[str]:
    return [name.strip() for name in record['author'].split(' and ')]


def _semantic_scholar(record: Dict[str, Any], path: str) -> Dict[str, Any]:
    if path.endswith('/search/match'):
        return {'error': 'Title match not found'}
    return {'total': 1, 'data': [{
        'paperId': '0' * 40, 'title': record['title'], 'authors': [{'name': name} for name in _names(record)],
        'year': record['year'], 'venue': record['journal'], 'externalIds': {'CorpusId': 1, **({'DOI': record['doi']} if record.get('doi') else {})},
        'journal': {'name': record['journal'], 'volume': record.get('volume', ''), 'pages': record.get('pages', '')},
        'url': 'https://www.semanticscholar.org/paper/' + '0' * 40}]}


def _crossref(record: Dict[str, Any], path: str) -> Dict[str, Any]:
    split = [name.rsplit(' ', 1) for name in _names(record)]
    return {'status': 'ok', 'message': {'total-results': 1, 'items': [{
        'DOI': record.get('doi') or '10.5555/record.1', 'title': [record['title']], 'container-title': [record['journal']],
        'author': [{'given': given, 'family': family} for given, family in split], 'type': 'journal-article',
        'issued': {'date-parts': [[record['year']]]}, 'published-print': {'date-parts': [[record['year']]]},
        'volume': record.get('volume', ''), 'page': record.get('pages', '')}]}}


def _openalex(record: Dict[str, Any], path: str) -> Dict[str, Any]:
    first, _, last = record.get('pages', '').partition('-')
    return {'meta': {'count': 1}, 'results': [{
        'id': 'https://openalex.org/W1', 'doi': None, 'title': record['title'], 'display_name': record['title'],
        'publication_year': record['year'], 'type': 'article', 'ids': {'openalex': 'https://openalex.org/W1'},
        'authorships': [{'author': {'display_name': name}} for name in _names(record)],
        'primary_location': {'source': {'display_name': record['journal']}}, 'locations': [],
        'biblio': {'volume': record.get('volume'), 'first_page': first or None, 'last_page': last or None}}]}


def _pubmed(record: Dict[str, Any], path: str) -> Dict[str, Any]:
    if 'esearch' in path:
        return {'esearchresult': {'idlist': ['99999999']}}
    initials = [(name.rsplit(' ', 1)[-1], ''.join(re.findall(r'\b[A-Z]', name.rsplit(' ', 1)[0]))) for name in _names(record)]
    return {'result': {'uids': ['99999999'], '99999999': {
        'uid': '99999999', 'title': record['title'] + '.', 'pubdate': str(record['year']), 'source': record['journal'],
        'fulljournalname': record['journal'], 'volume': record.get('volume', ''), 'pages': record.get('pages', ''),
        'authors': [{'name': f'{family} {given}', 'authtype': 'Author'} for family, given in initials]}}}


SYNTHETIC_SOURCES = {'semantic_scholar': ('api.semanticscholar.org', _semantic_scholar), 'crossref': ('api.crossref.org', _crossref),
                     'openalex': ('api.openalex.org', _openalex), 'pubmed': ('eutils.ncbi.nlm.nih.gov', _pubmed)}


@contextlib.contextmanager
def one_source_holds(source: str, record: Dict[str, Any]) -> Iterator[None]:
    """Every search of *source* returns *record*; the other sources answer that they have nothing."""
    from refchecker.utils.http_throttle import HOST_THROTTLE
    holder, answer = SYNTHETIC_SOURCES[source]
    nothing = {'api.crossref.org': {'status': 'ok', 'message': {'total-results': 0, 'items': []}},
               'api.openalex.org': {'meta': {'count': 0}, 'results': []},
               'api.semanticscholar.org': {'total': 0, 'data': []},
               'eutils.ncbi.nlm.nih.gov': {'esearchresult': {'idlist': []}, 'result': {'uids': []}},
               'dblp.org': {'result': {'hits': {'@total': '0'}}}}

    def send(_adapter: Any, request: Any, **_kwargs: Any) -> requests.Response:
        parts = urlsplit(request.url)
        status, body = 200, nothing.get(parts.netloc)
        # A search answers; a lookup by DOI or id finds only what the record carries.
        by_id = parts.netloc == 'api.crossref.org' and parts.path != '/works' or '/paper/DOI:' in parts.path
        if parts.netloc == holder and not by_id:
            body = answer(record, parts.path)
        if parts.netloc == holder and by_id and record.get('doi') and record['doi'].lower() in unquote(parts.path).lower():
            body = answer(record, parts.path)
            body = body['data'][0] if 'data' in body else {'status': 'ok', 'message': body['message']['items'][0]}
        elif body is None or by_id or 'error' in body:
            status = 404
        if parts.netloc == 'aclanthology.org':  # its search page is filled in by the browser
            return _response(request, {'status': 200, 'headers': {'Content-Type': 'text/html'}, 'body': '<div class="gcse-searchresults-only"></div>'})
        return _response(request, {'status': status, 'headers': {'Content-Type': 'application/json'},
                                   'body': json.dumps(body or {})})

    with mock.patch.object(requests.adapters.HTTPAdapter, 'send', send), \
            mock.patch.object(HOST_THROTTLE, 'wait', lambda *_args, **_kwargs: 0.0), \
            mock.patch('time.sleep', lambda _seconds: None):
        yield
