"""Runs the real command line over eight synthetic papers, with the sources answered from memory.

Only the HTTP layer and the pauses between requests are replaced, so lookups, traces, rows and files are those
of a normal run. Settings, all from the environment:

``RUN_LOG``           file that gets a line per finished lookup
``RUN_KILL_AFTER``    SIGKILL after this many lookups
``RUN_SIGNAL_AFTER``  SIGTERM at the start of this lookup (``RUN_SIGNALS=2``: twice)
``RUN_DELAY``         seconds per lookup
``RUN_WORKERS``       papers at a time (default 1)
``RUN_DOWN``          host that answers with HTTP 503
"""

import json
import os
import re
import signal
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

import requests

WORDS = ('Anchor', 'Basalt', 'Cobalt', 'Dahlia', 'Ember', 'Fjord', 'Garnet', 'Harbor', 'Indigo', 'Juniper', 'Kelp', 'Lagoon')
PAPERS = 8


def work(paper, number):
    """A synthetic work; every fourth is held by no source, number 7 is cited by all papers."""
    if number == 7:
        paper = 0
    title = f'{WORDS[number % 12]} response of {WORDS[(paper * 5 + number) % 12].lower()} tissue in trial {paper}{number:02d}'
    return {'title': title, 'doi': f'10.5555/work.{paper}.{number}', 'year': 2000 + number, 'volume': str(10 + paper),
            'page': str(100 * number + paper), 'exists': number % 4 != 3 or number == 7}


def record(paper, number):
    item = work(paper, number)
    return {'DOI': item['doi'], 'title': [item['title']], 'type': 'journal-article', 'container-title': ['J Example Stud'],
            'author': [{'given': 'Ann', 'family': 'Roe'}, {'given': 'Bob', 'family': 'Doe'}],
            'issued': {'date-parts': [[item['year'] + (number == 5)]]}, 'volume': item['volume'], 'page': item['page'],
            'URL': f"https://doi.org/{item['doi']}", 'score': 90}


def deposited(paper):
    references = []
    for number in range(10):
        item = work(paper, number)
        entry = {'key': f'r{number}', 'article-title': item['title'], 'author': 'Roe A', 'year': str(item['year']),
                 'journal-title': 'J Example Stud', 'volume': item['volume'], 'first-page': item['page']}
        if number % 2 == 0 and item['exists']:
            entry['DOI'] = item['doi']
        references.append(entry)
    references.append(dict(references[1], key='again'))          # listed twice
    references.append({'key': 'text', 'unstructured': 'Personal communication.'})
    return references


WORKS = {record(p, n)['DOI']: record(p, n) for p in range(PAPERS) for n in range(10) if work(p, n)['exists']}


def answer(url):
    parts = urlsplit(url)
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    host, path = parts.hostname or '', unquote(parts.path)
    if host == os.environ.get('RUN_DOWN'):
        return 503, {}
    if host == 'api.crossref.org':
        paper = re.fullmatch(r'/works/10\.5555/paper\.(\d+)', path)
        if paper:
            number = int(paper.group(1))
            return 200, {'message': {'DOI': f'10.5555/paper.{number}', 'title': [f'Citing paper {number}'], 'type': 'journal-article',
                                     'issued': {'date-parts': [[2024]]}, 'container-title': ['J Example Stud'],
                                     'author': [{'given': 'Cy', 'family': 'Poe'}], 'reference': deposited(number)}}
        if path.startswith('/works/'):
            found = WORKS.get(path[len('/works/'):])
            return (200, {'message': found}) if found else (404, {})
        if 'doi:' in query.get('filter', ''):
            names = re.findall(r'doi:([^,]+)', query['filter'])
            return 200, {'message': {'items': [WORKS[name] for name in names if name in WORKS]}}
        text = ' '.join(value for key, value in query.items() if key.startswith('query')).lower()
        return 200, {'message': {'items': [item for item in WORKS.values() if item['title'][0].lower() in text]}}
    if host == 'api.semanticscholar.org':
        return 200, {'data': [], 'total': 0}
    if host == 'api.openalex.org':
        return (200, {'results': [], 'meta': {'count': 0}}) if 'filter' in query or 'search' in query else (404, {})
    if host == 'eutils.ncbi.nlm.nih.gov':
        return 200, {'esearchresult': {'idlist': [], 'count': '0'}, 'result': {}}
    if host == 'aclanthology.org':
        return 200, '<html></html>'
    if host == 'dblp.org':
        return 200, {'result': {'hits': {'@total': '0'}}}
    return 404, {}


def send(_session, request, **_kwargs):
    status, body = answer(request.url)
    response = requests.Response()
    response.status_code, response.url, response.request = status, request.url, request
    response._content = json.dumps(body).encode()
    response.headers['Content-Type'] = 'application/json'
    return response


def main():
    requests.Session.send = send
    pause, time.sleep = time.sleep, lambda _seconds: None
    from refchecker.core import bulk_pipeline, refchecker

    bulk_pipeline.PAPER_WORKERS = int(os.environ.get('RUN_WORKERS', '1'))
    verify, lock, count = refchecker.ArxivReferenceChecker.verify_reference, threading.Lock(), [0]
    kill_after, signal_after = (int(os.environ.get(name) or 0) for name in ('RUN_KILL_AFTER', 'RUN_SIGNAL_AFTER'))

    def slow_verify(self, paper, reference):
        title = reference.get('title')
        with lock:
            count[0] += 1
            number = count[0]
        if number == signal_after:
            for _ in range(int(os.environ.get('RUN_SIGNALS', '1'))):
                os.kill(os.getpid(), signal.SIGTERM)
                pause(0.2)
        pause(float(os.environ.get('RUN_DELAY') or 0))
        result = verify(self, paper, reference)
        with open(os.environ['RUN_LOG'], 'a', encoding='utf-8') as log:
            log.write(f"{getattr(paper, '_input_spec', '')}\t{title}\n")
        if number == kill_after:
            os.kill(os.getpid(), signal.SIGKILL)
        return result

    refchecker.ArxivReferenceChecker.verify_reference = slow_verify
    refchecker.run()


if __name__ == '__main__':
    main()
