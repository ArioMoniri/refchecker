"""Occupied-locator check for references no source matched.

A citation that gives a journal, a volume and a first page names a place in
the published record. When no source holds the cited work, what is actually
at that place is strong evidence either way:

* another article is there (``occupied``): the citation's title, authors or
  year belong to something else, as in fabricated or chimeric citations.
  ``locator_same_first_author`` says whether that article has the cited first
  author: it can then be the cited work under another translation of its title;
* nothing indexed is there (``free``): the work may simply be unindexed, as
  for regional journals, supplements and old volumes.

The check is descriptive. It adds columns to the research export and never
turns a reference into a verified one. Its one effect on an outcome is that
``not_indexed_expected`` is not given when the article at the cited place does
not have the cited first author (see :mod:`refchecker.core.not_found_kind`).

PubMed is asked first (``journal[journal] AND volume[vi] AND page[pg]``),
then Crossref (a bibliographic query filtered to records whose volume and
first page equal the cited ones). Requests use the shared per-host throttle
and the same contact details as the verification sources.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

LOCATOR_OCCUPIED = 'occupied'
LOCATOR_FREE = 'free'
LOCATOR_FAILED = 'failed'
LOCATOR_NOT_APPLICABLE = 'not_applicable'

CROSSREF_HOST = 'api.crossref.org'
CROSSREF_WORKS_URL = f'https://{CROSSREF_HOST}/works'

# "Journal. 2015;26(2):123-130", "1971;48:214", "2019;40(Suppl 1):e123".
_VANCOUVER_RE = re.compile(r'\b(?:19|20)\d{2}[a-z]?\s*(?:[A-Za-z]{3}[^;:]{0,12})?;\s*(\d{1,4})\s*(?:\([^)]*\))?\s*:\s*([A-Za-z]?\d{1,6}[A-Za-z]?)\b')
# "J Vasc Interv Radiol 26 (2015) 123-130".
_ELSEVIER_RE = re.compile(r'\b(\d{1,4})\s*\(\s*(?:19|20)\d{2}\s*\)\s*,?\s*([A-Za-z]?\d{1,6}[A-Za-z]?)\s*[-\u2013,.]')
# "26(2), 123-130" and "26, 123-130" (APA).
_APA_RE = re.compile(r',\s*(\d{1,4})\s*(?:\(\s*[^)]{1,12}\))?\s*,\s*(?:pp?\.\s*)?([A-Za-z]?\d{1,6}[A-Za-z]?)\s*[-\u2013]\s*[A-Za-z]?\d')


def _first_page(pages: Any) -> str:
    text = str(pages or '').strip()
    match = re.match(r'\s*([A-Za-z]?\d{1,6}[A-Za-z]?)', text)
    return match.group(1) if match else ''


def cited_locator(reference: Dict[str, Any]) -> Tuple[str, str, str]:
    """``(venue, volume, first_page)`` the reference cites, or empty strings.

    Structured sources give the fields (``cited_volume`` / ``cited_first_page``),
    BibTeX gives ``volume`` / ``pages``; otherwise they are read from the citation string.
    """
    venue = str(reference.get('venue') or reference.get('journal') or '').strip()
    volume = str(reference.get('cited_volume') or reference.get('volume') or '').strip()
    first_page = _first_page(reference.get('cited_first_page') or reference.get('pages'))
    if not (volume and first_page):
        raw = str(reference.get('raw_text') or '')
        for pattern in (_VANCOUVER_RE, _ELSEVIER_RE, _APA_RE):
            match = pattern.search(raw)
            if match:
                volume, first_page = volume or match.group(1), first_page or match.group(2)
                break
    if not volume.isdigit():
        volume = ''
    return venue, volume, first_page


#: Largest journal volume read from PubMed when no article starts on the
#: cited page (records are read 200 per request).
PUBMED_VOLUME_LIMIT = 1500


class LocatorTooBroad(Exception):
    """The volume holds too many records to read; the locator stays undetermined."""


_PAGE_RE = re.compile(r'^\s*([A-Za-z]{0,2})(\d{1,6})([A-Za-z]?)\s*(?:[-\u2013]\s*([A-Za-z]{0,2})(\d{1,6})([A-Za-z]?))?')


def _page_parts(text: str) -> Optional[Tuple[str, int, int]]:
    """``(prefix, start, end)`` of a page or page range.

    Prefixes and suffixes (``S45``, ``e123``, ``1234A``) must match for two
    pages to be compared. Abbreviated ends are expanded: ``725-31`` is
    725–731.
    """
    match = _PAGE_RE.match(str(text or ''))
    if not match:
        return None
    prefix = (match.group(1) or match.group(3) or '').upper()
    start = int(match.group(2))
    if match.group(5):
        end_text = match.group(5)
        start_text = match.group(2)
        if len(end_text) < len(start_text):
            end_text = start_text[:len(start_text) - len(end_text)] + end_text
        end = int(end_text)
        if end < start:
            end = start
    else:
        end = start
    return prefix, start, end


def page_in_range(page: str, pages: Any) -> bool:
    """True when *page* is within the page range *pages* (same prefix)."""
    cited = _page_parts(page)
    span = _page_parts(pages)
    if not cited or not span:
        return False
    return cited[0] == span[0] and span[1] <= cited[1] <= span[2]




def _title_similarity(cited: str, found: str) -> Optional[float]:
    if not cited or not found:
        return None
    try:
        from refchecker.utils.text_utils import calculate_title_similarity
        return round(float(calculate_title_similarity(cited, found)), 4)
    except Exception as exc:  # scoring must never break the export
        logger.debug('locator title similarity failed: %s', exc)
        return None


def _venue_tokens(venue: str) -> set:
    return {token for token in re.findall(r'[a-z]+', (venue or '').lower()) if len(token) > 1 and token not in ('the', 'of', 'and')}


def _same_journal(cited: str, names: List[str]) -> bool:
    """Loose journal comparison: shared word prefixes cover NLM abbreviations."""
    cited_tokens = _venue_tokens(cited)
    if not cited_tokens:
        return False
    for name in names:
        tokens = _venue_tokens(name)
        if not tokens:
            continue
        matched = sum(1 for token in cited_tokens if any(other.startswith(token) or token.startswith(other) for other in tokens))
        if matched >= max(1, int(0.6 * len(cited_tokens) + 0.5)):
            return True
    return False


# A supplement in the issue position: "40(Suppl 1):", "23(3 Suppl):".
_ISSUE_SUPPLEMENT_RE = re.compile(r'\(\s*[^)]*\bsuppl', re.IGNORECASE)


def is_supplement_locator(reference: Dict[str, Any], first_page: str) -> bool:
    """True for supplement pages and e-locators, where the check does not apply.

    A page with a letter (``S45``, ``e123``, ``1234A``) is a supplement,
    abstract or electronic locator; a supplement issue is named in the
    citation (``40(Suppl 1):``) or in the reference's issue field.
    """
    if re.search(r'[A-Za-z]', str(first_page or '')):
        return True
    issue = str(reference.get('issue') or reference.get('cited_issue') or reference.get('number') or '')
    if re.search(r'\bsuppl', issue, re.IGNORECASE):
        return True
    return bool(_ISSUE_SUPPLEMENT_RE.search(str(reference.get('raw_text') or '')))


class LocatorChecker:
    """Finds what is published at a journal + volume + first page."""

    def __init__(self, pubmed: Any = None, email: Optional[str] = None, session: Any = None, timeout: float = 20.0,
                 use_crossref: bool = True):
        self._use_crossref = use_crossref
        self._pubmed = pubmed
        self._email = email
        self._session = session
        self._timeout = timeout
        #: Queries sent for the reference being checked (``locator_query``).
        self._sent: List[str] = []

    def _pubmed_checker(self) -> Any:
        if self._pubmed is None:
            from refchecker.checkers.pubmed import PubMedReferenceChecker
            self._pubmed = PubMedReferenceChecker(email=self._email)
        return self._pubmed

    def _pubmed_ids(self, term: str, limit: int) -> List[str]:
        from refchecker.checkers.pubmed import ESEARCH_URL
        self._sent.append(f'pubmed: {term}')
        payload = self._pubmed_checker()._get(ESEARCH_URL, {'db': 'pubmed', 'term': term, 'retmax': limit})
        result = payload.get('esearchresult') or {}
        if result.get('ERROR'):
            return []
        count = int(result.get('count') or 0)
        if count > limit:
            raise LocatorTooBroad(f'{count} PubMed records for {term!r}')
        return [str(pmid) for pmid in result.get('idlist') or [] if str(pmid).isdigit()]

    def _pubmed_records(self, venue: str, volume: str, first_page: str) -> List[Dict[str, Any]]:
        """Articles in the cited journal volume whose page range holds the cited page.

        An article that starts on the cited page is asked for first (one
        query); otherwise the volume's articles are read and their ranges
        compared, since a fabricated citation's page usually falls inside
        another article rather than at its start.
        """
        checker = self._pubmed_checker()
        journal = re.sub(r'["\[\]]', ' ', venue).strip()
        volume_term = f'"{journal}"[journal] AND {volume}[vi]'
        records: List[Dict[str, Any]] = []
        for term, limit in ((f'{volume_term} AND {first_page}[pg]', 20), (volume_term, PUBMED_VOLUME_LIMIT)):
            pmids = self._pubmed_ids(term, limit)
            for start in range(0, len(pmids), 200):
                for record in checker._esummary(pmids[start:start + 200]):
                    if str(record.get('volume') or '').strip() != volume:
                        continue
                    if not page_in_range(first_page, record.get('pages')):
                        continue
                    records.append({
                        'title': record.get('title') or '',
                        'doi': record.get('doi') or '',
                        'pages': record.get('pages') or '',
                        'authors': record.get('authors') or [],
                        'source': 'pubmed',
                    })
            if records:
                break
        return records

    def _crossref_records(self, venue: str, volume: str, first_page: str) -> List[Dict[str, Any]]:
        import requests
        from refchecker.utils.http_throttle import crossref_slot

        session = self._session or requests
        params = {
            'query.bibliographic': f'{venue} {volume} {first_page}',
            'rows': 20,
            'select': 'DOI,title,author,container-title,short-container-title,volume,page',
        }
        self._sent.append(f"crossref: query.bibliographic={params['query.bibliographic']} "
                          f"(volume={volume}, page range containing {first_page})")
        if self._email:
            params['mailto'] = self._email
        with crossref_slot(bool(self._email), single_doi=False):
            response = session.get(CROSSREF_WORKS_URL, params=params, timeout=self._timeout,
                                   headers={'User-Agent': 'RefChecker (https://github.com/markrussinovich/refchecker)'})
        if response.status_code != 200:
            raise requests.exceptions.HTTPError(f'{response.status_code} Crossref', response=response)
        items = ((response.json() or {}).get('message') or {}).get('items') or []
        records = []
        for item in items:
            if str(item.get('volume') or '').strip() != volume:
                continue
            if not page_in_range(first_page, item.get('page')):
                continue
            names = list(item.get('container-title') or []) + list(item.get('short-container-title') or [])
            if not _same_journal(venue, names):
                continue
            records.append({
                'title': ' '.join(item.get('title') or []),
                'doi': str(item.get('DOI') or '').lower(),
                'authors': [f"{author['family']}, {author.get('given') or ''}" if author.get('family') else author.get('name') or ''
                            for author in item.get('author') or [] if isinstance(author, dict)],
                'source': 'crossref',
            })
        return records

    def check(self, reference: Dict[str, Any]) -> Dict[str, Any]:
        """Locator columns for *reference* (see :data:`LOCATOR_COLUMNS`)."""
        result: Dict[str, Any] = {
            'locator_check': LOCATOR_NOT_APPLICABLE, 'locator_occupied_by_title': '',
            'locator_occupied_by_doi': '', 'locator_title_similarity': None, 'locator_source': '',
            'locator_query': '', 'locator_same_first_author': None,
        }
        venue, volume, first_page = cited_locator(reference)
        if not (venue and volume and first_page):
            return result
        if is_supplement_locator(reference, first_page):
            # Supplement abstracts and e-locators are mostly unindexed or
            # numbered, not paged: "nothing indexed there" would say nothing.
            return result
        self._sent = []
        cited_title = str(reference.get('title') or '')
        records: List[Dict[str, Any]] = []
        failures = 0
        for lookup in (self._pubmed_records, self._crossref_records) if self._use_crossref else (self._pubmed_records,):
            try:
                records = lookup(venue, volume, first_page)
            except Exception as exc:
                failures += 1
                logger.debug('locator lookup failed: %s', exc)
                continue
            if records:
                break
        result['locator_query'] = ' | '.join(self._sent)
        if not records:
            # "free" only when every lookup answered: a failed one may hold it.
            result['locator_check'] = LOCATOR_FAILED if failures else LOCATOR_FREE
            return result
        from refchecker.checkers.locator_match import same_first_author
        # The cited first author's article is the one to name, when several share the page.
        same_author = [same_first_author(reference.get('authors'), record.get('authors')) for record in records]
        best, agrees = max(zip(records, same_author), key=lambda pair: (
            pair[1] is True, _title_similarity(cited_title, pair[0]['title']) or 0.0))
        result.update({
            'locator_check': LOCATOR_OCCUPIED,
            'locator_occupied_by_title': best['title'],
            'locator_occupied_by_doi': best['doi'],
            'locator_title_similarity': _title_similarity(cited_title, best['title']),
            'locator_source': best['source'],
            'locator_same_first_author': agrees,
        })
        return result


LOCATOR_COLUMNS = [
    'locator_check', 'locator_occupied_by_title', 'locator_occupied_by_doi', 'locator_title_similarity',
    'locator_same_first_author', 'locator_source', 'locator_query',
]
