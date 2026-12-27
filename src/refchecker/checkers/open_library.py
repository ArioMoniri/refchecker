"""Open Library as an optional verification source, for books.

Uses the book search (``/search.json``). Its usage guidelines
(https://openlibrary.org/developers/api, read 2026-12-27) need no key, allow
one request a second without contact details, and ask not to use the API for
bulk lookups. So it is asked about books only, once a second, and at most
:data:`HOURLY_BUDGET` times an hour; after that it is recorded as
``skipped(hourly_budget)``, never as a negative answer.

A match needs the title and the first author; the other authors are compared
as for every source. Editions differ in year, so a
cited year that no edition has is reported as a year difference.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple

from refchecker.checkers.pubmed import SIMILARITY_THRESHOLD, _first_surname
from refchecker.utils.http_json import get_json, unexpected_answer
from refchecker.utils.source_trace import SourceUnavailableError, logs_query
from refchecker.utils.text_utils import calculate_title_similarity, clean_title_for_search

SEARCH_URL = 'https://openlibrary.org/search.json'
REQUEST_INTERVAL = 1.0
HOURLY_BUDGET = 100
FIELDS = 'key,title,subtitle,author_name,first_publish_year,publish_year,publisher,edition_count'

_requests: Deque[float] = deque()
_requests_lock = threading.Lock()


def _spend_request() -> None:
    """Take one request from the process-wide hourly budget."""
    now = time.monotonic()
    with _requests_lock:
        while _requests and now - _requests[0] >= 3600:
            _requests.popleft()
        if len(_requests) >= HOURLY_BUDGET:
            raise SourceUnavailableError('hourly_budget')
        _requests.append(now)


class OpenLibraryReferenceChecker:
    """Verify books by title and first author in Open Library."""

    cache_dir: Optional[str] = None

    def __init__(self, session: Any = None) -> None:
        self.session = session

    def not_applicable_reason(self, reference: Dict[str, Any]) -> Optional[str]:
        from refchecker.core.research_export import classify_reference_type
        if classify_reference_type(reference) != 'book':
            return 'not_a_book'
        if not (reference.get('title') or '').strip():
            return 'no_title'
        return None if _first_surname(reference.get('authors')) else 'no_author'

    @logs_query('open_library', 'search')
    def _search(self, query: str, title: str, author: str) -> List[Dict[str, Any]]:
        from refchecker.utils.cache_utils import cache_api_response, cached_api_response
        hit = cached_api_response(self.cache_dir, 'open_library', 'search', query)
        if hit is None:
            _spend_request()
            payload = get_json(SEARCH_URL, {'title': title, 'author': author, 'limit': 10, 'fields': FIELDS},
                               interval=REQUEST_INTERVAL, session=self.session)
            hit = payload.get('docs') if isinstance(payload, dict) else None
            if not isinstance(hit, list):
                raise unexpected_answer('openlibrary.org')
            cache_api_response(self.cache_dir, 'open_library', 'search', query, hit)
        return [dict(record, authors=[{'name': name} for name in record.get('author_name') or []],
                     year=record.get('first_publish_year')) for record in hit]

    def verify_reference(self, reference: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        from refchecker.checkers.pubmed import _year, record_errors
        from refchecker.utils.doi_title_repair import _find, _words
        title = clean_title_for_search(reference.get('title') or '')
        surname = _first_surname(reference.get('authors'))
        best: Optional[Tuple[float, Dict[str, Any]]] = None
        for record in self._search(f'title={title} author={surname}', title, surname):
            wanted = [word.text for word in _words(surname)]
            if not any(_find(wanted, [word.text for word in _words(author['name'])]) >= 0 for author in record['authors']):
                continue
            titles = [record.get('title') or '']
            if record.get('subtitle'):
                titles.append(f"{titles[0]}: {record['subtitle']}")
            score = max(calculate_title_similarity(title, candidate) for candidate in titles)
            if score >= SIMILARITY_THRESHOLD and (best is None or score > best[0]):
                best = (score, record)
        if best is None:
            return None, [], None
        record = best[1]
        years = sorted({int(year) for year in record.get('publish_year') or [] if str(year).isdigit()})
        cited_year = _year(str(reference.get('year') or ''))
        # The years are those of the editions, compared below.
        errors = record_errors(reference, {'authors': record['authors']})
        shown_year = record.get('year')
        if cited_year and years:
            if cited_year in years:
                shown_year = cited_year
            else:
                nearest = min(years, key=lambda year: abs(year - cited_year))
                errors.append({
                    'warning_type': 'year',
                    'warning_details': f'No edition of {cited_year} in Open Library; the nearest is of {nearest}',
                    'ref_year_correct': nearest,
                })
                shown_year = nearest
        url = f"https://openlibrary.org{record['key']}" if record.get('key') else ''
        return {
            'title': record.get('title') or '', 'authors': record['authors'], 'year': shown_year,
            'venue': '', 'publisher': (record.get('publisher') or [''])[0], 'url': url,
            '_matched_database': 'Open Library', 'source': 'open_library',
        }, errors, url or None
