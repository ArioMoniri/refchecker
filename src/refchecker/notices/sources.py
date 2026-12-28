"""Where notices come from.

* Crossref: ``updated-by`` on the record of the cited work, which holds what
  publishers registered and the Retraction Watch database
  (https://www.crossref.org/documentation/retrieve-metadata/retraction-watch/).
* OpenAlex: ``is_retracted``.
* arXiv: the withdrawal remark, and the journal DOI its authors recorded.

Every function returns a :class:`~refchecker.utils.doi_batch.BatchResult`, so
"no such record" and "no answer" stay apart.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Sequence

from refchecker.utils.doi_batch import (
    CROSSREF_CHUNK, BadRequest, BatchFailed, BatchResult, lookup_dois, openalex_record, openalex_records,
)

ARXIV_CHUNK = 50
_ATOM = '{http://www.w3.org/2005/Atom}'
_ARXIV = '{http://arxiv.org/schemas/atom}'

_ARXIV_ID = re.compile(r'(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})', re.IGNORECASE)


def _get(url: str, params: Dict[str, Any], retries: int = 3) -> Any:
    from refchecker.core import corpus
    try:
        response = corpus._http_get(url, params, retries=retries)
    except corpus.SourceUnavailable as exc:
        raise BatchFailed('rate_limited' if exc.rate_limited else 'error') from exc
    if response.status_code == 400:
        raise BadRequest()
    if response.status_code not in (200, 404):
        raise BatchFailed('error')
    return response


def _message(response: Any) -> Dict[str, Any]:
    try:
        return response.json().get('message') or {}
    except (ValueError, AttributeError) as exc:
        raise BatchFailed('non_json_response') from exc


def crossref_records(dois: Sequence[str]) -> BatchResult:
    """Crossref records of *dois*, with their ``updated-by`` and ``relation`` fields."""
    from urllib.parse import quote

    def chunk(group: Sequence[str]) -> List[Dict[str, Any]]:
        response = _get('https://api.crossref.org/works', {
            'filter': ','.join(f'doi:{doi}' for doi in group), 'rows': len(group)})
        if response.status_code == 404:
            raise BatchFailed('error')
        return _message(response).get('items') or []

    def single(doi: str) -> Optional[Dict[str, Any]]:
        response = _get(f'https://api.crossref.org/works/{quote(doi, safe="/")}', {})
        return None if response.status_code == 404 else _message(response)

    return lookup_dois(dois, chunk, chunk=CROSSREF_CHUNK, single=single)


def openalex_retractions(dois: Sequence[str]) -> BatchResult:
    fields = 'doi,is_retracted,display_name'
    return lookup_dois(dois, lambda group: openalex_records(group, fields), single=lambda doi: openalex_record(doi, fields))


def arxiv_id(value: Any) -> str:
    """The bare arXiv id in *value* (no version), or ''."""
    text = str(value or '').strip()
    text = re.sub(r'^(?:https?://(?:www\.|export\.)?arxiv\.org/(?:abs|pdf)/|arxiv:|(?:https?://(?:dx\.)?doi\.org/)?10\.48550/arxiv\.)',
                  '', text, flags=re.IGNORECASE)
    match = re.match(_ARXIV_ID.pattern + r'(?=v\d+\b|\.pdf|$)', text, re.IGNORECASE)
    return match.group(0).lower() if match else ''


def arxiv_records(ids: Sequence[str]) -> BatchResult:
    """``{id: {title, comment, summary, doi, journal_ref, updated}}`` of the latest version of each paper."""
    from refchecker.utils.arxiv_rate_limiter import ArXivRateLimiter

    result = BatchResult({}, [], {})
    unique = list(dict.fromkeys(ids))
    pending = [unique[start:start + ARXIV_CHUNK] for start in range(0, len(unique), ARXIV_CHUNK)]
    while pending:
        group = pending.pop(0)
        ArXivRateLimiter.get_instance().wait()
        try:
            response = _get('https://export.arxiv.org/api/query', {'id_list': ','.join(group), 'max_results': len(group)})
            if response.status_code == 404:
                raise BatchFailed('error')
            found = _parse_arxiv(response.content)
        except BadRequest:
            # One malformed id spoils the whole list.
            if len(group) == 1:
                result.failed[group[0]] = 'bad_request'
            else:
                middle = len(group) // 2
                pending[:0] = [group[:middle], group[middle:]]
            continue
        except BatchFailed as exc:
            result.failed.update({value: exc.reason for value in group})
            continue
        for value in group:
            if value in found:
                result.found[value] = found[value]
            else:
                result.missing.append(value)
    return result


def _parse_arxiv(content: bytes) -> Dict[str, Dict[str, Any]]:
    try:
        feed = ET.fromstring(content)
    except ET.ParseError as exc:
        raise BatchFailed('unreadable_answer') from exc
    if not feed.tag.endswith('feed'):
        raise BatchFailed('unreadable_answer')
    records = {}
    for entry in feed.findall(f'{_ATOM}entry'):
        def text(name: str) -> str:
            return ' '.join((entry.findtext(name) or '').split())
        key = arxiv_id(text(f'{_ATOM}id'))
        if key:
            records[key] = {
                'title': text(f'{_ATOM}title'), 'summary': text(f'{_ATOM}summary'), 'updated': text(f'{_ATOM}updated')[:10],
                'comment': text(f'{_ARXIV}comment'), 'doi': text(f'{_ARXIV}doi'), 'journal_ref': text(f'{_ARXIV}journal_ref'),
            }
    return records
