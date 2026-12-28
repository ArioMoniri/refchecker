"""Look up many DOIs with few requests.

Crossref (``filter=doi:a,doi:b``) and OpenAlex (``filter=doi:a|b``) answer
several DOIs in one request, but one malformed DOI makes the whole request
fail with HTTP 400. :func:`lookup_dois` sends chunks, joins the answers by
normalised DOI (never by position), and on a 400 halves the chunk until the
bad DOI stands alone, so the others still get their answers. It never splits
on a rate limit, a server error or a timeout: that would multiply the load.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence

from refchecker.utils.doi_utils import normalize_doi

#: Chunk sizes. OpenAlex documents up to 100 values in one filter; 50 keeps
#: the answer on one page.
OPENALEX_CHUNK = 50
CROSSREF_CHUNK = 20

BAD_REQUEST = 'bad_request'


class BadRequest(Exception):
    """The service rejected the request itself (HTTP 400)."""


class BatchFailed(Exception):
    """The request got no answer; ``reason`` is ``rate_limited``, ``server_error``, ``timeout`` or ``error``."""

    def __init__(self, reason: str = 'error') -> None:
        super().__init__(reason)
        self.reason = reason


class BatchResult(NamedTuple):
    #: ``{doi: record}`` for the DOIs the service holds.
    found: Dict[str, Any]
    #: DOIs an answered request did not return.
    missing: List[str]
    #: ``{doi: reason}`` for DOIs that got no answer.
    failed: Dict[str, str]


def fits_a_filter(doi: str) -> bool:
    """False for a DOI with ``,`` or ``|``, the characters that separate filter values."""
    return ',' not in doi and '|' not in doi


def lookup_dois(
    dois: Iterable[str],
    fetch: Callable[[Sequence[str]], List[Dict[str, Any]]],
    *,
    chunk: int = OPENALEX_CHUNK,
    single: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    record_doi: Callable[[Dict[str, Any]], str] = lambda record: record.get('doi') or record.get('DOI') or '',
) -> BatchResult:
    """Look up *dois* through *fetch*, which takes a chunk and returns records.

    *fetch* raises :class:`BadRequest` for an HTTP 400 and :class:`BatchFailed`
    when its own retries are exhausted. DOIs that do not fit a filter go to
    *single*, which returns the record of one DOI, or None when there is none,
    and raises the same exceptions.
    """
    unique = list(dict.fromkeys(doi for doi in (normalize_doi(str(value or '')) for value in dois) if doi))
    alone = [doi for doi in unique if not fits_a_filter(doi)]
    together = [doi for doi in unique if doi not in set(alone)]
    pending = [together[start:start + chunk] for start in range(0, len(together), chunk)] + [[doi] for doi in alone]
    result = BatchResult({}, [], {})
    while pending:
        group = pending.pop(0)
        try:
            if single is not None and len(group) == 1 and not fits_a_filter(group[0]):
                record = single(group[0])
                if record:
                    result.found[group[0]] = record
                else:
                    result.missing.append(group[0])
                continue
            records = fetch(group)
        except BadRequest:
            if len(group) == 1:
                result.failed[group[0]] = BAD_REQUEST
            else:
                middle = len(group) // 2
                pending[:0] = [group[:middle], group[middle:]]
            continue
        except BatchFailed as exc:
            result.failed.update({doi: exc.reason for doi in group})
            continue
        by_doi = {normalize_doi(str(record_doi(record) or '')): record for record in records or [] if isinstance(record, dict)}
        for doi in group:
            if doi in by_doi:
                result.found[doi] = by_doi[doi]
            else:
                result.missing.append(doi)
    return result


def openalex_record(doi: str, select: str) -> Optional[Dict[str, Any]]:
    """The OpenAlex work of one DOI, for DOIs that do not fit a filter."""
    from urllib.parse import quote
    response = _openalex_get(f'https://api.openalex.org/works/doi:{quote(doi, safe="/")}', {'select': select})
    if response.status_code == 404:
        return None
    return _openalex_json(response)


def openalex_records(dois: Sequence[str], select: str) -> List[Dict[str, Any]]:
    """One OpenAlex request for *dois*, for :func:`lookup_dois`."""
    response = _openalex_get('https://api.openalex.org/works', {
        'filter': 'doi:' + '|'.join(dois), 'select': select, 'per-page': len(dois),
    })
    return _openalex_json(response).get('results') or []


def _openalex_get(url: str, params: Dict[str, Any]) -> Any:
    from refchecker.core.corpus import SourceUnavailable, _http_get
    try:
        return _http_get(url, params, retries=3)
    except SourceUnavailable as exc:
        raise BatchFailed('rate_limited' if exc.rate_limited else 'error') from exc


def _openalex_json(response: Any) -> Dict[str, Any]:
    if response.status_code == 400:
        raise BadRequest()
    if response.status_code != 200:
        raise BatchFailed('error')
    try:
        return response.json()
    except ValueError as exc:
        raise BatchFailed('non_json_response') from exc
