"""What stands at the place a citation prints, and which work its DOI names.

For a reference no source matched, three questions are asked:

* **page**: which article holds the cited journal, volume and first page;
* **DOI**: which work the printed DOI belongs to;
* **near miss**: does the first author have another article in the same
  journal, volume and year (a real work cited with the wrong title or pages).

The answers are remarks. They never verify a reference, never change its
status and never decide the hallucination verdict. "Another work stands there"
would harm an honest author when it is wrong, so it is said only when the
journal is the same one, the year fits, nobody is on both author lists, the
titles differ, the two articles cannot simply share a page, and the page
number is known to be unique in the volume (or the issue agrees). Everything
short of that is ``unclear`` or ``ambiguous``.

There is no result "impossible". The indexes do not list everything a volume
holds (supplements, letters, unindexed issues), so they cannot show that a
page does not exist. The one thing a registry can rule out is a DOI, and that
result is ``not_registered``.

:mod:`refchecker.core.locator_check` is the older check behind the
``locator_*`` columns of the research export. Its rules are unchanged; answers
from PubMed are shared with it, so nothing is asked twice.
"""

from __future__ import annotations

import copy
import logging
import re
import threading
import time
from collections import OrderedDict
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

CITED_WORK = 'cited_work'
OTHER_WORK = 'other_work'
#: Something is there, and whether it is the cited work cannot be told.
UNCLEAR = 'unclear'
#: Several articles fit: page numbers repeat within the volume.
AMBIGUOUS = 'ambiguous'
#: The page is the cited work's and the DOI another's, or the reverse.
MIXED = 'mixed'
#: Every source answered and none lists an article there.
NOTHING_INDEXED = 'nothing_indexed'
#: doi.org says that the DOI does not exist.
NOT_REGISTERED = 'not_registered'
LOOKUP_FAILED = 'lookup_failed'
NOT_CHECKABLE = 'not_checkable'
#: The check did not run: the reference was matched, or was not searched for.
NOT_CHECKED = 'not_checked'

NEAR_MISS_FOUND = 'found'
NEAR_MISS_SEVERAL = 'several'
NEAR_MISS_NONE = 'none'

#: How :mod:`not_found_kind` names an article in the message of a result.
AT_THE_PLACE = 'at the cited journal, volume and page'
PLACE_NOTE = 'cited_place'
NEAR_MISS_NOTE = 'author_near_miss'
#: No answer in time (a source failed, or the time for the reference was used up), so nothing can be said of the place.
PLACE_FAILED_NOTE = 'place_lookup_failed'
PLACE_NOTE_CODES = frozenset({PLACE_NOTE, NEAR_MISS_NOTE, PLACE_FAILED_NOTE})

#: Read from the citation alone, for every reference.
TESTABILITY_COLUMNS = ['place_testable', 'place_missing_fields']
PLACE_COLUMNS = TESTABILITY_COLUMNS + [
    'place_result', 'place_text', 'place_supplement_not_excluded',
    'place_page_result', 'place_page_reason', 'place_page_title', 'place_page_pages', 'place_page_doi', 'place_page_source',
    'place_doi_result', 'place_doi_reason', 'place_doi_title', 'place_doi_source',
    'author_near_miss', 'author_near_miss_title', 'author_near_miss_pages', 'author_near_miss_doi',
    'author_near_miss_count', 'author_near_miss_source', 'author_near_miss_text',
    'place_query',
]

#: Seconds one reference may spend here, and how long a source that failed is
#: left alone. The check is a remark: it must not hold up a verification.
TIME_BUDGET = 25.0
REQUEST_TIMEOUT = 10.0
#: No request is sent later than this after the verification began. The web UI
#: gives up on a reference after 90 seconds, and would lose its result.
LATEST_START = 55.0
SOURCE_PAUSE = 30.0
BUSY_WAIT = 2.0
FAILURES_BEFORE_PAUSE = 2

SAME_TITLE = 0.8
SIMILAR_TITLE = 0.6
SIMILAR_WORDS = 0.8

#: No issue has this many pages, so a page above it is counted through the volume.
MAX_ISSUE_PAGES = 1000

_DASH = r'\s*[-\u2013\u2014]+\s*'
_PAGE = r'[A-Za-z]{0,2}\d{1,8}[A-Za-z]?'
_PAGES = rf'(?P<first>{_PAGE})(?:{_DASH}(?P<last>{_PAGE}))?(?![\w])'
_YEAR = r'(?:19|20)\d{2}'
# The styles of locator_check, keeping the issue and the last page as well.
_PRINTED_RES = (
    # "2015 Mar;26(2):123-130"
    re.compile(rf'\b{_YEAR}[a-z]?\s*(?:[A-Za-z]{{3}}[^;:]{{0,12}})?;\s*(?P<volume>\d{{1,4}})\s*(?:\((?P<issue>[^)]*)\))?\s*:\s*{_PAGES}'),
    # "26 (2015) 123-130"
    re.compile(rf'\b(?P<volume>\d{{1,4}})\s*(?:\((?P<issue>\d{{1,3}})\)\s*)?\(\s*{_YEAR}\s*\)\s*,?\s*{_PAGES}\s*(?:[,.;]|$)'),
    # "vol. 26, no. 2, pp. 123-130"
    re.compile(rf'\bvol(?:ume)?\.?\s*(?P<volume>\d{{1,4}})\s*,\s*(?:(?:no|issue|iss)\.?\s*(?P<issue>[\w\s.]{{1,12}}?)\s*,\s*)?'
               rf'(?:[A-Za-z.]+\s+)?(?:pp?|pages?)\.?\s*{_PAGES}', re.IGNORECASE),
    # "26(2), 123-130"
    re.compile(rf',\s*(?P<volume>\d{{1,4}})\s*(?:\((?P<issue>[^)]{{1,12}})\))?\s*,\s*(?:pp?\.\s*)?(?P<first>{_PAGE}){_DASH}(?P<last>{_PAGE})(?!\w)'),
)
_VOLUME_RE = re.compile(r'[A-Za-z]{0,2}\d{1,4}[A-Za-z]?')
_SUPPLEMENT_RE = re.compile(r'\bsuppl|^\s*s\s*\d*\s*$|^\s*\d+\s*s\s*$', re.IGNORECASE)


# ---------------------------------------------------------------------------
# What the citation prints
# ---------------------------------------------------------------------------

class Page(NamedTuple):
    """``S45`` is ('S', 45, 45); ``725-31`` is ('', 725, 731)."""
    prefix: str
    start: int
    end: int
    #: False when only a first page is given: the article may be longer.
    has_end: bool
    #: The first page as it is written: "e0123456" keeps its zeros.
    text: str

    @property
    def is_article_number(self) -> bool:
        return self.prefix == 'E' or self.start > 99999


_PAGE_SPAN_RE = re.compile(rf'\s*([A-Za-z]{{0,2}})(\d{{1,8}})([A-Za-z]?)(?![\w])(?:{_DASH}([A-Za-z]{{0,2}})(\d{{1,8}})([A-Za-z]?)(?!\w))?')


def parse_pages(text: Any) -> Optional[Page]:
    match = _PAGE_SPAN_RE.match(str(text or ''))
    if not match:
        return None
    prefix = (match.group(1) or match.group(3) or '').upper()
    first, last = match.group(2), match.group(5)
    start, label = int(first), ''.join(match.group(1, 2, 3))
    if not last:
        return Page(prefix, start, start, False, label)
    if len(last) < len(first):
        last = first[:len(first) - len(last)] + last
    return Page(prefix, start, max(start, int(last)), True, label)


class CitedPlace(NamedTuple):
    journal: str
    volume: str
    page: Optional[Page]
    issue: str
    year: Optional[int]
    doi: str

    @property
    def missing(self) -> List[str]:
        """Fields the citation does not give, in a fixed order."""
        given = (('journal', self.journal), ('volume', self.volume), ('first_page', self.page), ('doi', self.doi))
        return [name for name, value in given if not value]

    @property
    def is_supplement(self) -> bool:
        return bool(_SUPPLEMENT_RE.search(self.issue) or re.search(r'(?i)\bsuppl', self.volume)
                    or self.page and self.page.prefix == 'S')

    @property
    def has_page_place(self) -> bool:
        return bool(self.journal and _VOLUME_RE.fullmatch(self.volume) and self.page)

    @property
    def testable(self) -> bool:
        """True when a DOI, or a journal, volume and page outside a supplement, can be looked up."""
        return bool(self.doi) or (self.has_page_place and not self.is_supplement)

    @property
    def key(self) -> List[Any]:
        """Identifies the place, to tell whether a stored finding is about it (JSON-safe)."""
        return [self.journal, self.volume, list(self.page) if self.page else None, self.issue, self.year, self.doi]


def _year(value: Any) -> Optional[int]:
    match = re.match(r'\s*(\d{4})', str(value or ''))
    return int(match.group(1)) if match else None


def cited_doi(reference: Dict[str, Any]) -> str:
    """The printed DOI, or '' (arXiv DOIs are the arXiv checks' business)."""
    from refchecker.utils.doi_utils import is_valid_doi_format, normalize_doi
    for key in ('doi', 'url', 'cited_url'):
        value = reference.get(key)
        if isinstance(value, str) and value:
            doi = normalize_doi(value)
            if is_valid_doi_format(doi):
                return '' if doi.startswith('10.48550/arxiv.') else doi
    return ''


def cited_place(reference: Dict[str, Any]) -> CitedPlace:
    """Journal, volume, pages, issue, year and DOI of a citation; '' or None for what it does not give."""
    journal = str(reference.get('venue') or reference.get('journal') or '').strip()
    volume = str(reference.get('cited_volume') or reference.get('volume') or '').strip()
    issue = str(reference.get('cited_issue') or reference.get('issue') or reference.get('number') or '').strip()
    pages = str(reference.get('cited_first_page') or '').strip()
    last_page = str(reference.get('cited_last_page') or '').strip()
    if pages and last_page and not re.search(r'[-\u2013]', pages):
        pages = f'{pages}-{last_page}'
    pages = pages or str(reference.get('pages') or '').strip()
    page = parse_pages(pages)
    if not (volume and page and issue):
        raw = str(reference.get('raw_text') or '')
        for pattern in _PRINTED_RES:
            match = pattern.search(raw)
            if not match:
                continue
            printed = parse_pages(match.group('first') + (f"-{match.group('last')}" if match.group('last') else ''))
            if volume and volume != match.group('volume') or page and printed and page[:2] != printed[:2]:
                continue  # another number in the text, not the place given in the fields
            volume = volume or match.group('volume')
            page = printed if page is None or not page.has_end else page
            issue = issue or (match.group('issue') or '').strip()
            break
    return CitedPlace(journal, volume, page, issue, _year(reference.get('year')), cited_doi(reference))


def testability(reference: Dict[str, Any]) -> Dict[str, Any]:
    """``place_testable`` and ``place_missing_fields``: read from the citation, no lookup."""
    place = cited_place(reference)
    return {'place_testable': place.testable, 'place_missing_fields': place.missing}


# ---------------------------------------------------------------------------
# Comparing a citation with the article found
# ---------------------------------------------------------------------------

_MINOR_WORDS = frozenset('the of and for in on a an de la le der die das und et y e del di'.split())


def journal_fit(cited: str, names: Iterable[str]) -> str:
    """``same``, ``similar`` or '' (another journal).

    ``same`` needs one entry of the NLM catalogue, or the same words in the
    same order with abbreviations allowed. "Ann Surg" is not "Annals of
    Surgical Oncology": the extra word makes it another journal.
    """
    from refchecker.utils.nlm_journals import journal_ids
    from refchecker.utils.text_utils import are_venues_substantially_different

    def words(name: str) -> List[str]:
        return [word for word in re.findall(r'[^\W\d_]+', (name or '').lower()) if word not in _MINOR_WORDS]

    ids, cited_words, fit = journal_ids(cited), words(cited), ''
    if not cited_words:
        return ''
    for name in names:
        if not name:
            continue
        found, other = journal_ids(name), words(name)
        if ids and found and not ids & found:
            continue
        if cited_words == other or (ids & found and len(ids) == 1):
            return 'same'
        if len(other) == len(cited_words) and all(
                a.startswith(b) or b.startswith(a) for a, b in zip(cited_words, other)):
            return 'same'
        if ids & found or not are_venues_substantially_different(cited, name):
            fit = 'similar'
    return fit


def _issue_numbers(issue: Any) -> FrozenSet[int]:
    text = re.sub(r'(?i)\bp(?:ar)?t\.?\s*\w+', ' ', str(issue or ''))
    return frozenset(int(number) for number in re.findall(r'\d+', text))


def _is_supplement_issue(issue: Any) -> bool:
    return bool(_SUPPLEMENT_RE.search(str(issue or '')))


_GROUP_RE = re.compile(r'\b(?:group|committee|consortium|society|association|collaborat\w*|organi[sz]ation|investigators|'
                       r'network|college|force|agency|institute|ministry|department|council|commission)\b', re.IGNORECASE)


def _person_names(authors: Any) -> List[str]:
    names = []
    for author in authors or []:
        name = str((author.get('name') if isinstance(author, dict) else author) or '').strip()
        if name and name.lower().strip('.') not in ('et al', 'others', 'url reference'):
            names.append(name)
    return names


def _name_words(names: Sequence[str]) -> set:
    from refchecker.checkers.locator_match import _PARTICLES, _TRANSLITERATIONS, _fold
    found = set()
    for name in names:
        name = name.split(',', 1)[0]
        words = re.findall(r'[^\W\d_]+', name)
        if any(not (word.isupper() and len(word) <= 3) for word in words):  # leave out initials: "Doe JA"
            name = ' '.join(word for word in words if not (word.isupper() and len(word) <= 3))
        for table in _TRANSLITERATIONS:
            found.update(word for word in re.findall(r'[^\W\d_]+', _fold(name.lower().translate(table)))
                         if len(word) > 1 and word not in _PARTICLES)
    return found


def _share_a_name(cited: Sequence[str], found: Sequence[str], raw_text: str) -> bool:
    """True when someone may be on both author lists.

    Spelling variants count, and so does a surname of the article anywhere in
    the citation text: the parse may have lost an author.
    """
    first, second = _name_words(cited), _name_words(found)
    if first & second:
        return True
    if any(len(a) > 4 and len(b) > 4 and SequenceMatcher(None, a, b).ratio() >= 0.8 for a in first for b in second):
        return True
    return bool({word for word in second if len(word) > 3} & _name_words(re.split(r'[,;]', raw_text)))


def compare_work(reference: Dict[str, Any], record: Dict[str, Any]) -> Tuple[str, str]:
    """``(cited_work | other_work | unclear, reason)`` for a record found by place or DOI."""
    from refchecker.checkers.locator_match import _shared_words, same_first_author
    from refchecker.core.not_found_kind import _NON_LATIN_RE, is_non_latin
    from refchecker.utils.text_utils import calculate_title_similarity
    title, raw_text = str(reference.get('title') or ''), str(reference.get('raw_text') or '')
    titles = [str(value) for value in (record.get('title'), record.get('vernacular_title')) if value]
    similarity = max([float(calculate_title_similarity(title, other)) for other in titles] or [0.0]) if title else 0.0
    if similarity >= SAME_TITLE:
        return CITED_WORK, 'same_title'
    printed = re.sub(r'[\W_]+', '', raw_text.lower())
    if any(len(compact) >= 20 and compact in printed for compact in (re.sub(r'[\W_]+', '', other.lower()) for other in titles)):
        return CITED_WORK, 'title_in_citation'
    if not title or not titles:
        return UNCLEAR, 'no_title'
    if same_first_author(reference.get('authors'), record.get('authors')):
        return UNCLEAR, 'same_first_author'
    cited, found = _person_names(reference.get('authors')), _person_names(record.get('authors'))
    if not cited or not found or _GROUP_RE.search(cited[0]) or _GROUP_RE.search(found[0]):
        return UNCLEAR, 'authors_unknown'
    if is_non_latin(' '.join([title] + cited)) != is_non_latin(' '.join(titles[:1] + found)) \
            or bool(_NON_LATIN_RE.search(''.join(cited))) != bool(_NON_LATIN_RE.search(''.join(found))):
        return UNCLEAR, 'other_script'
    if _share_a_name(cited, found, raw_text):
        return UNCLEAR, 'shared_author'
    if similarity >= SIMILAR_TITLE or any(_shared_words(title, other) >= SIMILAR_WORDS for other in titles):
        return UNCLEAR, 'similar_title'
    return OTHER_WORK, ''


def _overlap(cited: Page, found: Page) -> str:
    """How an article covers the cited first page.

    ``covers``: the two articles cannot both be there. ``begins``: it starts on
    the cited page, and the citation does not say how long the cited work is.
    ``shares``: it ends on that page, or is on that page alone. In the last two
    cases another item may start there: letters and news items often begin on
    the first page of a longer article, and indexes leave many of them out.
    """
    if cited.prefix != found.prefix or not found.start <= cited.start <= found.end:
        return ''
    if cited.is_article_number and found.start == cited.start:
        return 'covers'
    if min(cited.end, found.end) - cited.start >= 1 or found.start < cited.start < found.end:
        return 'covers'
    if found.start == cited.start and found.end > found.start and not cited.has_end:
        return 'begins'
    return 'shares'


def _conflict(first: Page, second: Page) -> bool:
    """Two articles that cannot be in one page sequence."""
    if first.prefix != second.prefix:
        return False
    return min(first.end, second.end) - max(first.start, second.start) >= 1


def pages_are_unique(records: Sequence[Dict[str, Any]]) -> Optional[bool]:
    """Whether page numbers run through the volume; None when too few articles are listed to tell.

    False when issues start again at page 1, or when many of the listed
    articles cover the same pages.
    """
    first_pages: Dict[str, int] = {}
    pages: List[Page] = []
    for record in records:
        page = parse_pages(record.get('pages'))
        issue = str(record.get('issue') or '')
        if page is None or page.prefix or _is_supplement_issue(issue):
            continue
        pages.append(page)
        if issue:
            first_pages[issue] = min(page.start, first_pages.get(issue, page.start))
    low = sum(1 for start in first_pages.values() if start <= 20)
    if low >= 2 and low * 2 >= len(first_pages):
        return False
    if len(pages) < 5:
        return None
    pages.sort(key=lambda page: (page.start, page.end))
    clashes, reach = 0, pages[0]
    for page in pages[1:]:
        clashes += _conflict(reach, page)
        reach = max(reach, page, key=lambda item: item.end)
    return clashes * 10 <= len(pages)


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------

class SourceUnavailable(Exception):
    """The source failed, is paused after a failure, or the time is used up."""


class _Memo:
    """Answers by request, least recently used first out. Failures are never kept."""

    def __init__(self, size: int = 64):
        self._size, self._items, self._lock = size, OrderedDict(), threading.Lock()

    def get(self, key: Any) -> Any:
        with self._lock:
            if key not in self._items:
                return None
            self._items.move_to_end(key)
            return self._items[key]

    def put(self, key: Any, value: Any) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)


_SUMMARY_KEYS = ('uid', 'articleids', 'elocationid', 'authors', 'fulljournalname', 'source', 'title', 'pubdate', 'epubdate',
                 'volume', 'issue', 'pages', 'pubtype', 'lang', 'vernaculartitle', 'error')


def _slim(payload: Dict[str, Any]) -> Dict[str, Any]:
    """An ESummary answer with only the fields that are read."""
    result = payload.get('result')
    if not isinstance(result, dict):
        return payload
    return {'result': {uid: {key: record[key] for key in _SUMMARY_KEYS if key in record} if isinstance(record, dict) else record
                       for uid, record in result.items()}}


class PlaceChecker:
    """Looks up the cited place, the cited DOI and near misses of unmatched references.

    Each hybrid checker has one, shared by its threads. Answers are kept in
    memory; every request goes through the shared per-host throttle and is given
    up after :data:`REQUEST_TIMEOUT`. Only a "too many requests" from Crossref
    is asked once more.
    """

    def __init__(self, crossref: Any = None, datacite: Any = None, session: Any = None,
                 clock: Callable[[], float] = time.monotonic):
        self._crossref, self._datacite, self._session, self._clock = crossref, datacite, session, clock
        self._memo = _Memo()
        self._paused: Dict[str, float] = {}
        self._failures: Dict[str, int] = {}

    def remembering(self, pubmed: Any, once: bool = False, deadline: Optional[float] = None,
                    unavailable: FrozenSet[str] = frozenset()) -> Any:
        """A copy of the PubMed client that keeps answers here.

        With *once* a request is not repeated and waits at most
        :data:`REQUEST_TIMEOUT`; without it the client's own retries apply.
        """
        if pubmed is None or not hasattr(pubmed, '_get'):
            return pubmed
        client = copy.copy(pubmed)
        if once:
            client.MAX_ATTEMPTS, client.timeout = 1, REQUEST_TIMEOUT
        ask = client._get

        def get(url: str, params: Dict[str, Any]) -> Dict[str, Any]:
            key = (url, tuple(sorted((name, str(value)) for name, value in params.items())))
            answer = self._memo.get(key)
            if answer is None:
                answer = self._guarded('pubmed', deadline, unavailable, lambda: ask(url, params)) if once else ask(url, params)
                answer = _slim(answer)
                self._memo.put(key, answer)
            return answer

        client._get = get
        return client

    def _guarded(self, source: str, deadline: Optional[float], unavailable: FrozenSet[str], ask: Callable[[], Any]) -> Any:
        now = self._clock()
        if source in unavailable or self._paused.get(source, 0.0) > now:
            raise SourceUnavailable(source)
        if deadline is not None and now > deadline:
            raise SourceUnavailable('time')
        try:
            answer = ask()
        except SourceUnavailable:
            raise
        except Exception as exc:
            status = getattr(getattr(exc, 'response', None), 'status_code', None)
            if status is None or status == 429 or status >= 500:
                self._failures[source] = self._failures.get(source, 0) + 1
                if self._failures[source] >= FAILURES_BEFORE_PAUSE:
                    self._paused[source], self._failures[source] = self._clock() + SOURCE_PAUSE, 0
            raise
        self._failures[source] = 0
        return answer

    # -- Crossref --------------------------------------------------------
    def _crossref_get(self, url: str, params: Dict[str, Any], email: Optional[str], deadline: Optional[float],
                      unavailable: FrozenSet[str], single_doi: bool = False) -> Optional[Dict[str, Any]]:
        """The ``message`` of a Crossref answer, ``{}`` for 404."""
        import requests
        from refchecker.utils.http_throttle import crossref_slot
        key = (url, tuple(sorted((name, str(value)) for name, value in params.items())))
        answer = self._memo.get(key)
        if answer is not None:
            return answer

        def send() -> Any:
            sent = dict(params, mailto=email) if email else params
            with crossref_slot(bool(email), single_doi=single_doi):
                if deadline is not None and self._clock() > deadline:
                    raise SourceUnavailable('time')  # used up waiting for the slot
                return (self._session or requests).get(
                    url, params=sent, timeout=REQUEST_TIMEOUT,
                    headers={'User-Agent': 'RefChecker (https://github.com/markrussinovich/refchecker)'})

        def ask() -> Dict[str, Any]:
            response = send()
            if response.status_code == 429:  # the public pool is shared: ask once more
                time.sleep(BUSY_WAIT)
                response = send()
            if response.status_code == 404 and single_doi:
                return {}
            if response.status_code != 200:
                raise requests.exceptions.HTTPError(f'{response.status_code} Crossref', response=response)
            return (response.json() or {}).get('message') or {}

        answer = self._guarded('crossref', deadline, unavailable, ask)
        if 'items' in answer:
            answer = {'total-results': answer.get('total-results'), 'items': [_crossref_record(item) for item in answer['items'] or []]}
        self._memo.put(key, answer)
        return answer

    # -- the check -------------------------------------------------------
    def check(self, reference: Dict[str, Any], pubmed: Any = None, use_crossref: bool = True, email: Optional[str] = None,
              unavailable: Iterable[str] = (), deadline: Optional[float] = None) -> Dict[str, Any]:
        """All of :data:`PLACE_COLUMNS` for an unmatched reference. Never raises.

        *unavailable* names sources that failed while the reference was being
        verified: they are not asked again. *deadline* is on this checker's clock.
        """
        limit = self._clock() + TIME_BUDGET
        look = _Lookup(self, reference, pubmed, use_crossref, email, frozenset(unavailable),
                       limit if deadline is None else min(limit, deadline))
        result = empty_columns(reference)
        look.found_here = lambda: CITED_WORK in (result['place_page_result'], result['place_doi_result'])
        for part, fallback in ((look.page, {'place_page_result': LOOKUP_FAILED}), (look.doi, {'place_doi_result': LOOKUP_FAILED}),
                               (look.near_miss, {'author_near_miss': LOOKUP_FAILED})):
            try:
                result.update(part())
            except Exception as exc:  # a remark must never break a verification
                logger.debug('place check failed: %s', exc)
                result.update(fallback)
        result['place_result'] = combined_result(result['place_page_result'], result['place_doi_result'])
        result['place_supplement_not_excluded'] = bool(
            result['place_page_result'] == OTHER_WORK and not look.same_issue)
        result['place_query'] = ' | '.join(look.sent)
        result['place_text'] = place_sentence(reference, result)
        result['author_near_miss_text'] = near_miss_sentence(result)
        return result


def _crossref_record(item: Dict[str, Any]) -> Dict[str, Any]:
    if 'names' in item:
        return item

    def joined(value: Any) -> str:
        return ' '.join(str(part) for part in value) if isinstance(value, list) else str(value or '')

    def listed(value: Any) -> List[str]:
        return [str(part) for part in value] if isinstance(value, list) else [str(value)] if value else []

    parts = next((parts for parts in ((((item.get(key) or {}).get('date-parts') or [[None]])[0]) for key in
                                      ('published-print', 'issued', 'published')) if parts and parts[0]), [None])
    from refchecker.utils.text_utils import strip_html_markup
    return {
        'title': strip_html_markup(joined(item.get('title'))).strip(),
        'vernacular_title': strip_html_markup(joined(item.get('original-title'))).strip(),
        'authors': [f"{author['family']}, {author.get('given') or ''}".rstrip(', ') if author.get('family') else str(author.get('name') or '')
                    for author in item.get('author') or [] if isinstance(author, dict)],
        'doi': str(item.get('DOI') or '').lower(),
        'volume': str(item.get('volume') or '').strip(),
        'issue': str(item.get('issue') or '').strip(),
        'pages': str(item.get('page') or item.get('article-number') or '').strip(),
        'year': parts[0],
        'names': listed(item.get('container-title')) + listed(item.get('short-container-title')),
        'issn': listed(item.get('ISSN')),
        'source': 'crossref',
    }


def _pubmed_record(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'title': str(record.get('title') or ''), 'vernacular_title': str(record.get('vernacular_title') or ''),
        'authors': [str((author.get('name') if isinstance(author, dict) else author) or '') for author in record.get('authors') or []],
        'doi': str(record.get('doi') or '').lower(), 'volume': str(record.get('volume') or '').strip(),
        'issue': str(record.get('issue') or '').strip(), 'pages': str(record.get('pages') or '').strip(),
        'year': record.get('year'), 'names': [name for name in (record.get('venue'), record.get('journal_abbrev')) if name],
        'issn': [], 'source': 'pubmed',
    }


_CROSSREF_FIELDS = 'DOI,title,original-title,author,container-title,short-container-title,volume,issue,page,article-number,ISSN,issued,published-print'
_CROSSREF_PAGE_SIZE = 1000


class _Lookup:
    """The lookups for one reference."""

    def __init__(self, checker: PlaceChecker, reference: Dict[str, Any], pubmed: Any, use_crossref: bool, email: Optional[str],
                 unavailable: FrozenSet[str], deadline: float):
        self._checker, self._reference, self._email = checker, reference, email
        self._unavailable, self._deadline = unavailable, deadline
        self._use_crossref = use_crossref
        self._pubmed = checker.remembering(pubmed, once=True, deadline=deadline, unavailable=unavailable)
        self._volumes: Dict[str, List[Dict[str, Any]]] = {}
        self._page_record: Dict[str, Any] = {}
        self.found_here: Callable[[], bool] = lambda: False
        #: The issue numbers of the citation and the article agree: no supplement.
        self.same_issue = False
        self.place = cited_place(reference)
        self.sent: List[str] = []

    # -- sources ---------------------------------------------------------
    def _pubmed_search(self, conditions: str, limit: int) -> List[Dict[str, Any]]:
        from refchecker.checkers.pubmed import ESEARCH_URL
        from refchecker.core.locator_check import LocatorTooBroad
        journal = re.sub(r'["\[\]]', ' ', self.place.journal).strip()
        term = f'"{journal}"[journal] AND {self.place.volume}[vi]{conditions}'
        self.sent.append(f'pubmed: {term}')
        answer = self._pubmed._get(ESEARCH_URL, {'db': 'pubmed', 'term': term, 'retmax': limit}).get('esearchresult') or {}
        unknown = (answer.get('warninglist') or {}).get('quotedphrasesnotfound') or []
        if any('[journal]' in str(phrase) for phrase in unknown):
            self._volumes['pubmed'] = []  # PubMed does not list this journal
        if int(answer.get('count') or 0) > limit:
            raise LocatorTooBroad(term)
        ids = [str(pmid) for pmid in answer.get('idlist') or [] if str(pmid).isdigit()]
        records = []
        for start in range(0, len(ids), 200):
            records.extend(_pubmed_record(record) for record in self._pubmed._esummary(ids[start:start + 200]))
        return [record for record in records if record['volume'] == self.place.volume]

    def _crossref_list(self, params: Dict[str, Any]) -> Dict[str, Any]:
        self.sent.append('crossref: ' + '&'.join(f'{name}={value}' for name, value in params.items() if name not in ('select', 'rows')))
        return self._checker._crossref_get('https://api.crossref.org/works', dict(params, select=_CROSSREF_FIELDS),
                                           self._email, self._deadline, self._unavailable)

    def _crossref_volume(self) -> List[Dict[str, Any]]:
        """Every Crossref record of the cited journal volume (the journal's year, by ISSN)."""
        from refchecker.core.locator_check import LocatorTooBroad
        place = self.place
        found = self._crossref_list({'query.bibliographic': f'{place.journal} {place.volume} {place.page.text if place.page else ""}'.strip(),
                                     'rows': 20})['items']
        own = [record for record in found if journal_fit(place.journal, record['names'])]
        own.sort(key=lambda record: journal_fit(place.journal, record['names']) != 'same')
        issn = next((record['issn'][0] for record in own if record['issn']), '')
        year = next((record['year'] for record in own if record['volume'] == place.volume and record['year']), None) or place.year
        if not issn or not year:
            return [record for record in own if record['volume'] == place.volume]
        records: List[Dict[str, Any]] = []
        for offset in (0, _CROSSREF_PAGE_SIZE):
            page = self._crossref_list({'filter': f'issn:{issn},from-pub-date:{year},until-pub-date:{year}',
                                        'rows': _CROSSREF_PAGE_SIZE, **({'offset': offset} if offset else {})})
            if int(page.get('total-results') or 0) > 2 * _CROSSREF_PAGE_SIZE:
                raise LocatorTooBroad(issn)
            records.extend(page['items'])
            if int(page.get('total-results') or 0) <= offset + _CROSSREF_PAGE_SIZE:
                break
        known = {record['doi'] for record in records}
        records.extend(record for record in own if record['doi'] not in known)
        return [record for record in records if record['volume'] == place.volume]

    def _volume(self, source: str) -> List[Dict[str, Any]]:
        if source not in self._volumes:
            from refchecker.core.locator_check import PUBMED_VOLUME_LIMIT
            self._volumes[source] = (self._pubmed_search('', PUBMED_VOLUME_LIMIT) if source == 'pubmed' else self._crossref_volume())
        return self._volumes[source]

    @property
    def _sources(self) -> List[str]:
        return (['pubmed'] if self._pubmed is not None else []) + (['crossref'] if self._use_crossref else [])

    # -- page --------------------------------------------------------------
    def page(self) -> Dict[str, Any]:
        place = self.place
        if not place.has_page_place or not self._sources:
            return {'place_page_result': NOT_CHECKABLE, 'place_page_reason': 'fields_missing' if self._sources else 'no_source'}
        if place.is_supplement:
            # Supplements have page numbers of their own and are mostly unindexed.
            return {'place_page_result': NOT_CHECKABLE, 'place_page_reason': 'supplement'}
        from refchecker.core.locator_check import LocatorTooBroad
        weaker: Optional[Dict[str, Any]] = None
        failed, too_large, volume_known = False, False, False
        for source in self._sources:
            try:
                found = self._page_from(source)
                volume_known = volume_known or found is not None or bool(self._volumes.get(source))
            except LocatorTooBroad:
                too_large = True
                continue
            except Exception as exc:
                logger.debug('place lookup at %s failed: %s', source, exc)
                failed = True
                continue
            if found is None:
                continue
            if found['place_page_result'] in (CITED_WORK, OTHER_WORK, AMBIGUOUS):
                return found
            weaker = weaker or found
        if weaker is not None:
            return weaker
        if failed:
            return {'place_page_result': LOOKUP_FAILED, 'place_page_reason': 'source_failed'}
        if too_large:
            return {'place_page_result': NOT_CHECKABLE, 'place_page_reason': 'volume_too_large'}
        return {'place_page_result': NOTHING_INDEXED,
                'place_page_reason': 'page_not_listed' if volume_known else 'volume_not_listed'}

    def _page_from(self, source: str) -> Optional[Dict[str, Any]]:
        """The finding of one source, or None when it lists nothing there."""
        records = self._pubmed_search(f' AND {self.place.page.text}[pg]', 20) if source == 'pubmed' else self._volume(source)
        hits = self._hits(records)
        if not hits and source == 'pubmed':
            hits = self._hits(self._volume(source))
        if not hits:
            return None
        judged = [(self._judge(record, how), record, how) for record, how in hits]
        for wanted in (CITED_WORK, UNCLEAR):
            chosen = [entry for entry in judged if entry[0][0] == wanted]
            others = any(entry[0][0] == OTHER_WORK for entry in judged)
            if wanted == UNCLEAR and others:
                # One that may share the page says nothing against one that cannot.
                chosen = [entry for entry in chosen if entry[0][1] not in ('page_shared', 'same_first_page')]
            if chosen:
                (verdict, reason), record, _how = chosen[0]
                return self._found(verdict, reason, record)
        others = [entry for entry in judged if entry[0][0] == OTHER_WORK]
        if not others:
            return None  # they are in another issue
        record = others[0][1]
        if any(_conflict(parse_pages(a[1]['pages']), parse_pages(b[1]['pages']))
               for index, a in enumerate(others) for b in others[index + 1:]):
            return self._found(AMBIGUOUS, 'pages_repeat', record)
        same_issue = bool(self._issue_agrees(record))
        if not same_issue:
            unique = self._page_is_unique(source)
            if unique is None:
                return self._found(UNCLEAR, 'issue_not_cited', record)
            if not unique:
                return self._found(AMBIGUOUS, 'pages_repeat', record)
        self.same_issue = same_issue
        return self._found(OTHER_WORK, 'page_taken', record)

    def _hits(self, records: Sequence[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], str]]:
        hits = []
        for record in records:
            pages = parse_pages(record['pages'])
            how = _overlap(self.place.page, pages) if pages else ''
            if how and journal_fit(self.place.journal, record['names']):
                hits.append((record, how))
        return hits

    def _issue_agrees(self, record: Dict[str, Any]) -> Optional[bool]:
        cited, found = _issue_numbers(self.place.issue), _issue_numbers(record['issue'])
        return bool(cited & found) if cited and found else None

    def _judge(self, record: Dict[str, Any], how: str) -> Tuple[str, str]:
        verdict, reason = compare_work(self._reference, record)
        if verdict != OTHER_WORK:
            return verdict, reason
        if self._issue_agrees(record) is False:
            if self._page_is_unique(record['source']) is False:
                return NOTHING_INDEXED, 'other_issue'
            return UNCLEAR, 'other_issue'
        if _is_supplement_issue(record['issue']):
            return UNCLEAR, 'supplement'
        if journal_fit(self.place.journal, record['names']) != 'same':
            return UNCLEAR, 'journal_name'
        if self.place.year and record['year'] and abs(self.place.year - int(record['year'])) > 1:
            return UNCLEAR, 'other_year'
        if how != 'covers':
            return UNCLEAR, 'same_first_page' if how == 'begins' else 'page_shared'
        return OTHER_WORK, 'page_taken'

    def _page_is_unique(self, source: str) -> Optional[bool]:
        """Whether the volume's page numbers run through its issues; None when that is not known."""
        from refchecker.core.locator_check import LocatorTooBroad
        page = self.place.page
        if page.start > MAX_ISSUE_PAGES:
            return True
        if page.prefix:
            # "e124" and "e0012" number the articles of a volume; "e1" may start each issue.
            return True if page.start > 100 or len(re.sub(r'\D', '', page.text)) >= 4 else None
        try:
            records = self._volume(source)
        except (LocatorTooBroad, SourceUnavailable):
            return None
        except Exception as exc:
            logger.debug('volume listing failed: %s', exc)
            return None
        return pages_are_unique(records)

    def _found(self, verdict: str, reason: str, record: Dict[str, Any]) -> Dict[str, Any]:
        self._page_record = record
        return {
            'place_page_result': verdict, 'place_page_reason': reason, 'place_page_title': record['title'],
            'place_page_pages': record['pages'], 'place_page_doi': record['doi'], 'place_page_source': record['source'],
        }

    # -- DOI ---------------------------------------------------------------
    def doi(self) -> Dict[str, Any]:
        doi = self.place.doi
        if not doi:
            return {'place_doi_result': NOT_CHECKABLE, 'place_doi_reason': 'fields_missing'}
        if not self._use_crossref and self._checker._datacite is None:
            return {'place_doi_result': NOT_CHECKABLE, 'place_doi_reason': 'no_source'}
        failed, record = False, None
        for lookup in ((self._crossref_doi,) if self._use_crossref else ()) + (self._datacite_doi,):
            try:
                record = lookup(doi)
            except Exception as exc:
                logger.debug('DOI place lookup failed: %s', exc)
                failed = True
                continue
            if record:
                break
        if record:
            verdict, reason = compare_work(self._reference, record)
            return {'place_doi_result': verdict, 'place_doi_reason': reason, 'place_doi_title': record['title'],
                    'place_doi_source': record['source']}
        from refchecker.utils import doi_utils
        self.sent.append(f'doi.org: {doi}')
        if self._checker._clock() <= self._deadline and doi_utils.doi_is_unregistered(doi):
            return {'place_doi_result': NOT_REGISTERED, 'place_doi_reason': 'not_registered', 'place_doi_source': 'doi.org'}
        if failed:
            return {'place_doi_result': LOOKUP_FAILED, 'place_doi_reason': 'source_failed'}
        return {'place_doi_result': NOTHING_INDEXED, 'place_doi_reason': 'no_record'}

    def _crossref_doi(self, doi: str) -> Optional[Dict[str, Any]]:
        from urllib.parse import quote
        self.sent.append(f'crossref: works/{doi}')
        known = getattr(self._checker._crossref, '_memo', None)
        work = known.get(doi) if isinstance(known, dict) else None
        if not work:
            work = self._checker._crossref_get(f'https://api.crossref.org/works/{quote(doi, safe="/")}', {}, self._email,
                                               self._deadline, self._unavailable, single_doi=True)
        return _crossref_record(work) if work else None

    def _datacite_doi(self, doi: str) -> Optional[Dict[str, Any]]:
        client = self._checker._datacite
        if client is None:
            return None
        self.sent.append(f'datacite: {doi}')
        from refchecker.checkers.datacite import _extract_creator_names, _extract_title
        attributes = self._checker._guarded('datacite', self._deadline, self._unavailable, lambda: client.get_work_by_doi(doi))
        if not attributes:
            return None
        return {'title': _extract_title(attributes), 'authors': _extract_creator_names(attributes), 'source': 'datacite'}

    # -- same first author, journal, volume and year -------------------------
    def near_miss(self) -> Dict[str, Any]:
        from refchecker.checkers.locator_match import _fold
        from refchecker.checkers.pubmed import _first_surname
        place, authors = self.place, _person_names(self._reference.get('authors'))
        surname = _first_surname(authors[:1])
        if not (place.journal and place.volume and place.year and surname) or _GROUP_RE.search(authors[0]) \
                or place.is_supplement or not self._sources:
            return {'author_near_miss': NOT_CHECKABLE}
        if self.found_here():
            return {}  # the work is at its place: no other article is meant
        failed = False
        for source in self._sources:
            try:
                if source in self._volumes:
                    records = self._volumes[source]
                elif source == 'pubmed':
                    name = re.sub(r"[^\w' -]", ' ', surname).strip()
                    records = self._pubmed_search(f' AND {place.year - 1}:{place.year + 1}[dp] AND {name}[1au]', 20)
                else:
                    records = self._crossref_list({
                        'query.bibliographic': f'{place.journal} {place.volume}', 'query.author': _fold(surname),
                        'filter': f'from-pub-date:{place.year - 1},until-pub-date:{place.year + 1}', 'rows': 50})['items']
            except Exception as exc:
                logger.debug('near-miss lookup at %s failed: %s', source, exc)
                failed = True
                continue
            found = self._by_the_first_author(records)
            if found:
                best = found[0]
                return {
                    'author_near_miss': NEAR_MISS_FOUND if len(found) == 1 else NEAR_MISS_SEVERAL,
                    'author_near_miss_title': best['title'], 'author_near_miss_pages': best['pages'],
                    'author_near_miss_doi': best['doi'], 'author_near_miss_count': len(found),
                    'author_near_miss_source': best['source'],
                }
        return {'author_near_miss': LOOKUP_FAILED if failed else NEAR_MISS_NONE}

    def _by_the_first_author(self, records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Articles by the cited first author in the cited volume, the closest title first.

        The article at the cited page is left out: the place finding names it.
        """
        from refchecker.checkers.locator_match import same_first_author
        from refchecker.utils.text_utils import calculate_title_similarity
        place, title = self.place, str(self._reference.get('title') or '')
        at_the_page = self._page_record.get('title')
        found = [record for record in records if record['title'] and record['title'] != at_the_page
                 and record['volume'] == place.volume and record['year'] and abs(int(record['year']) - place.year) <= 1
                 and journal_fit(place.journal, record['names']) == 'same'
                 and same_first_author(self._reference.get('authors'), record['authors'])]
        found.sort(key=lambda record: -float(calculate_title_similarity(title, record['title'])) if title else 0.0)
        return found


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------

def empty_columns(reference: Dict[str, Any], state: str = NOT_CHECKED) -> Dict[str, Any]:
    """The columns of a reference the check did not run for."""
    row: Dict[str, Any] = {column: '' for column in PLACE_COLUMNS}
    row.update(testability(reference), place_result=state, place_page_result=state, place_doi_result=state,
               author_near_miss=state, author_near_miss_count=None, place_supplement_not_excluded=None)
    return row


#: Strongest finding first; what is left when neither the page nor the DOI names a work.
_RANK = (CITED_WORK, OTHER_WORK, AMBIGUOUS, UNCLEAR, NOT_REGISTERED, LOOKUP_FAILED, NOTHING_INDEXED, NOT_CHECKABLE, NOT_CHECKED)


def combined_result(page: str, doi: str) -> str:
    """One result for the printed page and the printed DOI."""
    if {page, doi} == {CITED_WORK, OTHER_WORK}:
        return MIXED
    return min(page, doi, key=_RANK.index)


def _shorten(title: str, limit: int = 160) -> str:
    title = re.sub(r'\s+', ' ', title or '').strip().rstrip('.')
    return title if len(title) <= limit else title[:limit].rsplit(' ', 1)[0] + '\u2026'


def _article(title: str, pages: str, doi: str) -> str:
    page = parse_pages(pages)
    kind = 'pages' if page and page.has_end else 'article number' if page and page.is_article_number else 'page'
    details = [f'{kind} {pages}'] if pages else []
    details += [f'doi:{doi}'] if doi else []
    return f'\u201c{_shorten(title)}\u201d' + (f" ({', '.join(details)})" if details else '')


def _page_sentence(place: CitedPlace, row: Dict[str, Any]) -> str:
    """What stands at the printed page; '' when nothing is known."""
    result, reason = row['place_page_result'], row['place_page_reason']
    if result not in (CITED_WORK, OTHER_WORK, AMBIGUOUS, UNCLEAR):
        return ''
    label = 'Article number' if place.page.is_article_number else 'Page'
    where = f'{label} {place.page.text} of volume {place.volume}'
    article = _article(row['place_page_title'], row['place_page_pages'], row['place_page_doi'])
    if result == CITED_WORK:
        return f'{where} holds an article with this title: {article}. Compare it with the citation.'
    if result == OTHER_WORK:
        note = (' The citation does not say which issue, and a supplement with its own page numbers is not excluded.'
                if row['place_supplement_not_excluded'] and not place.issue else
                ' A supplement with its own page numbers is not excluded.' if row['place_supplement_not_excluded'] else '')
        return f'{where} belongs to another article: {article}.{note}'
    if result == AMBIGUOUS:
        return (f'{where} can fit more than one article, because page numbers repeat within the volume. '
                f'One of them is {article}. The issue number would tell them apart.')
    explanation = {
        'same_first_author': 'It has the same first author, so it may be this work under another title.',
        'shared_author': 'The author lists may have a name in common, so it may be this work under another title.',
        'similar_title': 'The titles are similar, so it may be this work.',
        'authors_unknown': 'The authors could not be compared, so it may be this work under another title.',
        'other_script': 'The two are written in different scripts and could not be compared.',
        'no_title': 'The titles could not be compared.',
        'page_shared': 'Another item may begin on the same page.',
        'same_first_page': 'It begins there, but a short item can share the page, and the citation gives no last page.',
        'other_issue': f'It is in another issue than the cited issue {place.issue}.',
        'other_year': f'It is not from {place.year}, so the volume or the year may be wrong.',
        'issue_not_cited': 'The citation gives no issue, and page numbers may repeat within the volume.',
        'journal_name': 'The journal names are similar but may not be the same journal.',
        'supplement': 'It is in a supplement, which has its own page numbers.',
    }.get(reason, 'Whether it is the cited work could not be told.')
    return f'An article is listed at {where[0].lower()}{where[1:]}: {article}. {explanation} Compare the two.'


def _doi_sentence(place: CitedPlace, row: Dict[str, Any]) -> str:
    result, title = row['place_doi_result'], f"\u201c{_shorten(row['place_doi_title'])}\u201d"
    if result == CITED_WORK:
        return f'The printed DOI {place.doi} names a work with this title: {title}. Compare it with the citation.'
    if result == OTHER_WORK:
        return f'The printed DOI {place.doi} belongs to another work: {title}.'
    if result == UNCLEAR:
        return f'The printed DOI {place.doi} names {title}. It may be this work under another title. Compare the two.'
    if result == NOT_REGISTERED:
        return f'The printed DOI {place.doi} is not registered at doi.org. It may be a typing error.'
    return ''


def place_sentence(reference: Dict[str, Any], row: Dict[str, Any]) -> str:
    """The finding in plain words, the same on every path; '' when nothing was found."""
    place = cited_place(reference)
    return ' '.join(part for part in (_page_sentence(place, row), _doi_sentence(place, row)) if part)


def near_miss_sentence(row: Dict[str, Any]) -> str:
    if row['author_near_miss'] not in (NEAR_MISS_FOUND, NEAR_MISS_SEVERAL):
        return ''
    article = _article(row['author_near_miss_title'], row['author_near_miss_pages'], row['author_near_miss_doi'])
    if row['author_near_miss'] == NEAR_MISS_FOUND:
        return (f'A first author of this name has another article in the same journal and volume: {article}. '
                'The citation may mean that one. This is a hint, not a match.')
    return (f"A first author of this name has {row['author_near_miss_count']} other articles in the same journal and volume. "
            f'The closest title is {article}. The citation may mean one of them. This is a hint, not a match.')


def failed_sentence(row: Dict[str, Any]) -> str:
    """Which lookups got no answer: silence would read as "nothing found"."""
    failed = [name for column, name in (('place_page_result', 'the cited page'), ('place_doi_result', 'the cited DOI'),
                                        ('author_near_miss', 'other articles by the first author')) if row.get(column) == LOOKUP_FAILED]
    if not failed:
        return ''
    listed = ' and '.join(filter(None, (', '.join(failed[:-1]), failed[-1])))
    return f'No source answered in time, so {listed} could not be looked up. Check again later.'


def notes(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The findings as notes on the result (see ``error_utils.is_note``)."""
    return [{'info_type': code, 'info_details': text, 'note': True}
            for code, text in ((PLACE_NOTE, row['place_text']), (NEAR_MISS_NOTE, row['author_near_miss_text']),
                               (PLACE_FAILED_NOTE, failed_sentence(row))) if text]


def _doi_names_another_work(errors: Optional[Sequence[Dict[str, Any]]]) -> bool:
    return any(error.get('error_type') == 'doi' and 'belongs to a different work' in str(error.get('error_details') or '')
               for error in errors or [])


def _found_by_its_text(verified_data: Dict[str, Any], errors: Optional[Sequence[Dict[str, Any]]]) -> bool:
    """True when the match is the cited work itself and not the work that the cited DOI names."""
    title = verified_data.get('title') or ''
    title = str(title[0] if isinstance(title, list) and title else title)
    return not any(
        error.get('error_type') == 'doi' and str(error.get('error_details') or '').endswith(f"different work: '{title}'")
        for error in errors or [])


def was_unmatched(verified_data: Optional[Dict[str, Any]], errors: Optional[Sequence[Dict[str, Any]]]) -> bool:
    """True when the reference was searched for and stays without a match.

    A record found by the cited DOI that is another work is no match either.
    """
    from refchecker.core.not_found_kind import NOTHING_SEARCHED_KINDS, unverified_kind
    if _doi_names_another_work(errors) and not (verified_data and _found_by_its_text(verified_data, errors)):
        return True
    return (not verified_data and any(error.get('error_type') == 'unverified' for error in errors or [])
            and unverified_kind(errors)[0] not in NOTHING_SEARCHED_KINDS
            and not any('url references paper' in str(error.get('error_details') or '').lower() for error in errors or []))


def remark_on_unmatched(reference: Dict[str, Any], verified_data: Optional[Dict[str, Any]], errors: Optional[List[Dict[str, Any]]],
                        find: Callable[[], Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """*errors* with the notes on the cited place, for a reference that stays unmatched.

    The whole finding is kept in ``_source_trace`` for the research export.
    """
    if not was_unmatched(verified_data, errors):
        return errors
    from refchecker.core.not_found_kind import LOCATOR_OCCUPIED_KEY
    try:
        found = find()
        trace = reference.get('_source_trace')
        if isinstance(trace, dict):
            trace['place'] = dict(found, key=cited_place(reference).key)
        shown = found
        if _doi_names_another_work(errors):  # the finding says it already
            shown = dict(found, place_text=_page_sentence(cited_place(reference), found))
        remarks = notes(shown)
        if any(error.get(LOCATOR_OCCUPIED_KEY) or AT_THE_PLACE in str(error.get('unverified_reason') or '') for error in errors or []):
            # The message of the result names the article already.
            remarks = [note for note in remarks if note['info_type'] != PLACE_NOTE]
        return list(errors or []) + remarks
    except Exception as exc:  # a remark must never break a verification
        logger.debug('place remark skipped: %s', exc)
        return errors


def remark_on_other_work(reference: Dict[str, Any], verified_data: Optional[Dict[str, Any]],
                         errors: Optional[List[Dict[str, Any]]], works: Sequence[Tuple[str, Dict[str, Any]]]
                         ) -> Optional[List[Dict[str, Any]]]:
    """*errors* with a note naming the work by the same authors that a source returned instead.

    *works* are ``(source label, record)`` pairs that were not taken as the
    cited work because the title is another one.
    """
    if not works or not was_unmatched(verified_data, errors):
        return errors
    from refchecker.utils.same_work import record_place, title_agreement
    title = str(reference.get('title') or '')
    source, record = max(works, key=lambda work: title_agreement(title, str(work[1].get('title') or '')))
    found = str(record.get('title') or '')
    if any(error.get('info_type') in (NEAR_MISS_NOTE, PLACE_NOTE) and _shorten(found) in str(error.get('info_details') or '')
           for error in errors or []):
        return errors  # named already
    year = _year(record.get('year') or record.get('publication_year'))
    details = [detail for detail in (record_place(record)[0], str(year or '')) if detail]
    text = (f'{source} has another work by the cited authors: “{_shorten(found)}”'
            + (f" ({', '.join(details)})" if details else '')
            + '. Its title is not the cited one, so it was not taken as a match. '
              'The citation may give a wrong title for that work. This is a hint, not a match.')
    return list(errors or []) + [{'info_type': NEAR_MISS_NOTE, 'info_details': text, 'note': True}]


def columns_for(reference: Dict[str, Any], trace: Optional[Dict[str, Any]], verified_data: Optional[Dict[str, Any]],
                errors: Optional[Sequence[Dict[str, Any]]], find: Optional[Callable[[], Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The :data:`PLACE_COLUMNS` of an export row.

    A finding stored with a cached result is used only for the same place;
    otherwise *find* looks it up (answers are remembered, so this is cheap).
    """
    if not was_unmatched(verified_data, errors):
        return result_of_match(reference, verified_data, errors)
    stored = (trace or {}).get('place')
    if not isinstance(stored, dict) or stored.get('key') != cited_place(reference).key:
        stored = find() if find is not None else None
    return {column: stored.get(column) for column in PLACE_COLUMNS} if stored else empty_columns(reference)


def result_of_match(reference: Dict[str, Any], verified_data: Optional[Dict[str, Any]], errors: Optional[Sequence[Dict[str, Any]]]
                    ) -> Dict[str, Any]:
    """The columns of a matched reference: only what the matched record itself says of the printed DOI."""
    row = empty_columns(reference)
    doi = cited_doi(reference)
    data = verified_data if isinstance(verified_data, dict) else {}
    external = data.get('externalIds') if isinstance(data.get('externalIds'), dict) else {}
    from refchecker.utils.doi_utils import normalize_doi
    own = [normalize_doi(str(value)) for value in (data.get('doi'), data.get('DOI'), external.get('DOI')) if value]
    if doi and doi not in own and _doi_names_another_work(errors):
        row.update(place_doi_result=OTHER_WORK, place_doi_reason='title_and_authors',
                   place_text=next(error['error_details'] for error in errors or [] if _doi_names_another_work([error])))
    if not doi or doi not in own:
        return row
    title = data.get('title')
    title = str((title[0] if title else '') if isinstance(title, list) else title or '')
    if not any('title' in (error.get('error_type'), error.get('warning_type')) for error in errors or []):
        verdict = CITED_WORK
    else:
        authors = data.get('authors') or _crossref_record({'author': data.get('author')})['authors']
        verdict, _reason = compare_work(reference, {'title': title, 'authors': authors})
    row.update(place_result=verdict, place_doi_result=verdict, place_doi_reason='matched_record', place_doi_title=title,
               place_doi_source='matched_record')
    row['place_text'] = _doi_sentence(cited_place(reference), row) if verdict != CITED_WORK else ''
    return row


# ---------------------------------------------------------------------------
# Counts per journal (research export)
# ---------------------------------------------------------------------------

JOURNAL_ROLES = ('citing', 'cited')
_JOURNAL_RESULTS = (CITED_WORK, OTHER_WORK, MIXED, UNCLEAR, AMBIGUOUS, NOT_REGISTERED, NOTHING_INDEXED, LOOKUP_FAILED, NOT_CHECKABLE,
                    NOT_CHECKED)
JOURNAL_COLUMNS = (['journal_role', 'journal', 'n_references', 'n_testable', 'n_not_testable']
                   + [f'n_missing_{name}' for name in ('journal', 'volume', 'first_page', 'doi')] + ['n_unmatched']
                   + [f'n_unmatched_{name}' for name in _JOURNAL_RESULTS] + ['n_author_near_miss'])


def count_by_journal(rows: Iterable[Dict[str, Any]], unmatched: Callable[[Dict[str, Any]], bool]) -> List[Dict[str, Any]]:
    """How many references of each journal could be tested, and with what result.

    Counted twice: by the journal of the citing paper and by the cited journal.
    """
    from refchecker.utils.nlm_journals import journal_ids
    tables: Dict[Tuple[str, Any], Dict[str, Any]] = {}
    groups: Dict[str, Any] = {}

    def group(name: str) -> Any:
        if name not in groups:
            ids = journal_ids(name) if name else frozenset()
            groups[name] = min(ids) if len(ids) == 1 else re.sub(r'[\W_]+', ' ', name.lower()).strip()
        return groups[name]

    for row in rows:
        if 'place_testable' not in row:
            continue  # written by an older version
        for role, column in zip(JOURNAL_ROLES, ('paper_venue', 'ref_venue')):
            name = str(row.get(column) or '').strip()
            entry = tables.setdefault((role, group(name)), {
                **{key: 0 for key in JOURNAL_COLUMNS}, 'journal_role': role, 'journal': name})
            entry['n_references'] += 1
            entry['n_testable' if row['place_testable'] else 'n_not_testable'] += 1
            for field in row.get('place_missing_fields') or []:
                entry[f'n_missing_{field}'] += 1
            if unmatched(row):
                entry['n_unmatched'] += 1
                entry[f"n_unmatched_{row.get('place_result') or NOT_CHECKED}"] += 1
                entry['n_author_near_miss'] += row.get('author_near_miss') in (NEAR_MISS_FOUND, NEAR_MISS_SEVERAL)
    return sorted(tables.values(), key=lambda entry: (JOURNAL_ROLES.index(entry['journal_role']), -entry['n_references'],
                                                      entry['journal'].lower()))
