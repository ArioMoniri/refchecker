#!/usr/bin/env python3
"""
DBLP API Client for Reference Verification

DBLP is a curated computer science bibliography with excellent coverage of
conference papers (NeurIPS, ICML, ICLR, ACL, CVPR, etc.) — exactly the venues
most commonly hallucinated by LLMs.

The API is free and requires no key. See:
https://dblp.org/faq/How+to+use+the+dblp+search+API

The search API can answer with something other than JSON: an HTML page, or
an HTTP 202 "making sure you're not a bot" proof-of-work challenge that a
script cannot pass. Such an answer is not a "no match": it is raised as
:class:`DBLPNonJSONResponse` and recorded as ``failed(non_json_response)``.
After a few in a row the checker stops calling DBLP for a while and reports
the same failure without a request, so a run does not spend a request per
reference on an index that is refusing it.

DBLP covers computer science only. A reference that clearly belongs to
another field is not sent to it and is recorded as
``not_applicable(non_cs_venue)`` (see
:func:`refchecker.utils.source_trace.outside_computer_science`).
"""

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from refchecker.utils.http_throttle import HOST_THROTTLE
from refchecker.utils.source_trace import logs_query
from refchecker.utils.source_trace import outside_computer_science

from refchecker.utils.text_utils import (
    clean_title_for_search,
    normalize_text,
)

logger = logging.getLogger(__name__)


def _normalize_for_comparison(text: str) -> str:
    """Lowercase, strip punctuation, and collapse whitespace for fuzzy title matching."""
    import re
    text = normalize_text(text).lower()
    text = re.sub(r'[^a-z0-9\s]', '', text)
    return re.sub(r'\s+', ' ', text).strip()


def _title_similarity(a: str, b: str) -> float:
    """Quick word-overlap Jaccard similarity between two normalized titles."""
    words_a = set(_normalize_for_comparison(a).split())
    words_b = set(_normalize_for_comparison(b).split())
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union)


class DBLPNonJSONResponse(requests.exceptions.RequestException):
    """DBLP answered, but not with JSON (an HTML page or a bot challenge).

    ``failure_type`` is the ``failed(...)`` reason the hybrid checker records.
    """

    failure_type = 'non_json_response'


def _looks_like_json(response: Any) -> bool:
    headers = getattr(response, 'headers', None)
    try:
        content_type = headers.get('Content-Type', '') if headers is not None else ''
    except Exception:
        return True
    if not isinstance(content_type, str) or not content_type:
        return True
    content_type = content_type.lower()
    return 'json' in content_type or 'javascript' in content_type


def _content_type(response: Any) -> str:
    try:
        value = response.headers.get('Content-Type', '')
    except Exception:
        return ''
    return value if isinstance(value, str) else ''


class DBLPReferenceChecker:
    """Verify references against the DBLP computer science bibliography."""

    BASE_URL = 'https://dblp.org/search/publ/api'
    HOST = 'dblp.org'
    REQUEST_TIMEOUT = 15
    # DBLP asks for ≤1 req/s for unauthenticated clients
    MIN_REQUEST_INTERVAL = 1.1
    # After this many non-JSON answers in a row, stop asking for a while.
    NON_JSON_TRIP = 3
    NON_JSON_COOLDOWN = 600.0

    # Shared by every checker instance (the bulk workers each have one).
    _state_lock = threading.Lock()
    _non_json_streak = 0
    _blocked_until = 0.0

    def __init__(self, email: Optional[str] = None):
        self.session = requests.Session()
        self.session.headers.update({
            'Accept': 'application/json',
            'User-Agent': 'RefChecker/1.0.0 (https://github.com/markrussinovich/refchecker)',
        })
        self._last_request_time = 0.0

    def _throttle(self) -> None:
        # One budget for dblp.org across all threads (shared per-host throttle).
        HOST_THROTTLE.wait(self.HOST, self.MIN_REQUEST_INTERVAL)

    @classmethod
    def _note_non_json(cls) -> None:
        with cls._state_lock:
            cls._non_json_streak += 1
            if cls._non_json_streak >= cls.NON_JSON_TRIP:
                cls._blocked_until = time.monotonic() + cls.NON_JSON_COOLDOWN
                logger.warning(
                    'DBLP keeps answering with non-JSON pages (bot challenge or outage); '
                    'not calling it for %d minutes. Its lookups are recorded as failed(non_json_response).',
                    int(cls.NON_JSON_COOLDOWN // 60),
                )

    @classmethod
    def _note_json(cls) -> None:
        with cls._state_lock:
            cls._non_json_streak = 0
            cls._blocked_until = 0.0

    @classmethod
    def _blocked(cls) -> bool:
        with cls._state_lock:
            return cls._blocked_until > time.monotonic()

    @classmethod
    def reset_non_json_state(cls) -> None:
        cls._note_json()

    @logs_query('dblp', 'search')
    def _search(self, query: str, max_hits: int = 5) -> List[Dict[str, Any]]:
        from refchecker.utils.cache_utils import cached_api_response, cache_api_response
        cache_q = f"{query}|{max_hits}"
        hit = cached_api_response(getattr(self, 'cache_dir', None), 'dblp', 'search', cache_q)
        if hit is not None:
            return hit
        result = self._search_uncached(query, max_hits)
        cache_api_response(getattr(self, 'cache_dir', None), 'dblp', 'search', cache_q, result)
        return result

    def _search_uncached(self, query: str, max_hits: int = 5) -> List[Dict[str, Any]]:
        if self._blocked():
            raise DBLPNonJSONResponse('DBLP is answering with non-JSON pages; not called (cooling off)')
        params = {
            'q': query,
            'format': 'json',
            'h': max_hits,
        }
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            self._throttle()
            try:
                resp = self.session.get(self.BASE_URL, params=params, timeout=self.REQUEST_TIMEOUT)
                self._last_request_time = time.time()
                resp.raise_for_status()
                if resp.status_code != 200 or not _looks_like_json(resp):
                    # e.g. HTTP 202 + an HTML proof-of-work challenge page.
                    raise DBLPNonJSONResponse(
                        f'DBLP returned HTTP {resp.status_code} '
                        f"{_content_type(resp) or 'without a content type'} instead of JSON",
                        response=resp,
                    )
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise DBLPNonJSONResponse(f'DBLP returned a body that is not JSON: {exc}', response=resp) from exc
                if not isinstance(data, dict):
                    raise DBLPNonJSONResponse('DBLP returned JSON that is not an object', response=resp)
                self._note_json()
                result = data.get('result', {}) or {}
                hits_wrapper = result.get('hits', {}) or {}
                hits = hits_wrapper.get('hit', [])
                return hits if isinstance(hits, list) else []
            except DBLPNonJSONResponse as exc:
                # A challenge page does not go away in a second: no retry.
                self._note_non_json()
                logger.debug(f'DBLP: {exc}')
                raise
            except requests.exceptions.RequestException as exc:
                last_exc = exc
                if attempt == 0:
                    logger.debug(f'DBLP: search attempt {attempt+1} failed ({exc}), retrying...')
                    time.sleep(2)
        logger.debug(f'DBLP: search failed after retries: {last_exc}')
        raise last_exc

    def probe_available(self) -> bool:
        """One search: False when DBLP still answers with a non-JSON page.

        A timeout or outage counts as available (asking again may help);
        only a bot-check or other non-JSON answer is a refusal.
        """
        try:
            self._search_uncached('neural network', max_hits=1)
        except DBLPNonJSONResponse:
            return False
        except Exception as exc:
            logger.debug(f'DBLP: probe failed ({exc}); treating DBLP as available')
        return True

    @staticmethod
    def not_applicable_reason(reference: Dict[str, Any]) -> Optional[str]:
        """DBLP is searched by title only, and holds computer science only."""
        title = reference.get('title') or ''
        if len(title.strip()) < 5:
            return 'no_title'
        if outside_computer_science(reference):
            return 'non_cs_venue'
        return None

    def verify_reference(
        self, reference: Dict[str, Any]
    ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """Verify a reference against DBLP.

        Returns:
            (verified_data, errors, url) following the same contract as other checkers.
        """
        title = reference.get('title', '')
        if not title or len(title.strip()) < 5:
            return None, [], None

        search_title = clean_title_for_search(title)

        try:
            hits = self._search(search_title)
        except requests.exceptions.RequestException as exc:
            # Raised so the hybrid checker records the kind of failure
            # (rate limited, timeout, server error), never "not found".
            logger.debug(f'DBLP: request failed: {exc}')
            raise

        if not hits:
            logger.debug(f'DBLP: no results for "{search_title}"')
            return None, [], None

        # Find best matching hit
        best_hit = None
        best_score = 0.0

        for hit in hits:
            info = hit.get('info', {})
            hit_title = info.get('title', '')
            sim = _title_similarity(title, hit_title)
            if sim > best_score:
                best_score = sim
                best_hit = info

        if best_score < 0.85 or best_hit is None:
            logger.debug(f'DBLP: best match score {best_score:.2f} below threshold for "{title}"')
            return None, [], None

        # Validate author overlap to avoid false-positive title matches
        ref_authors = reference.get('authors', [])
        hit_authors_data = best_hit.get('authors', {}).get('author', [])
        if isinstance(hit_authors_data, dict):
            hit_authors_data = [hit_authors_data]
        hit_author_names = [a.get('text', '') if isinstance(a, dict) else str(a)
                            for a in hit_authors_data]

        if ref_authors and hit_author_names:
            ref_last_names = {a.split()[-1].lower() for a in ref_authors if a.strip()}
            hit_last_names = {a.split()[-1].lower() for a in hit_author_names if a.strip()}
            if ref_last_names and hit_last_names:
                overlap = ref_last_names & hit_last_names
                if not overlap:
                    logger.debug(f'DBLP: title matched but no author overlap — likely different paper')
                    return None, [], None

        # Build verified_data in the standard format
        hit_url = best_hit.get('url', '')
        hit_year = best_hit.get('year', '')

        verified_data = {
            'title': best_hit.get('title', ''),
            'authors': hit_author_names,
            'year': int(hit_year) if str(hit_year).isdigit() else None,
            'venue': best_hit.get('venue', ''),
            'url': hit_url,
            '_matched_database': 'DBLP',
            'source': 'dblp',
        }

        # Validate year
        errors: List[Dict[str, Any]] = []
        cited_year = reference.get('year')
        if cited_year and hit_year:
            try:
                # Suppress trivial 1-year gaps (online-ahead-of-print, epub vs print)
                if abs(int(cited_year) - int(hit_year)) > 1:
                    errors.append({
                        'warning_type': 'year',
                        'warning_details': f'Year mismatch: cited {cited_year}, DBLP has {hit_year}',
                        'ref_year_correct': int(hit_year),
                    })
            except (ValueError, TypeError):
                pass

        logger.debug(f'DBLP: verified "{title}" (score={best_score:.2f}, url={hit_url})')
        return verified_data, errors, hit_url
