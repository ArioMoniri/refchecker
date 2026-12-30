#!/usr/bin/env python3
"""PubMed (NCBI E-utilities) as a verification source.

MEDLINE indexes much of the medical literature that Semantic Scholar,
Crossref and OpenAlex cover poorly: older articles, journals that never
deposited DOIs, and MEDLINE-only records. This checker searches PubMed by
title (narrowed by first author and year when the reference gives them),
fetches the candidates' summaries, and returns the best match in the same
``verified_data`` shape as the other checkers, so the shared author, year
and venue comparisons apply unchanged.

Requests use ESearch and ESummary (https://www.ncbi.nlm.nih.gov/books/NBK25499/).
They are spaced to NCBI's published limits: 3 requests per second without an
API key, 10 with ``NCBI_API_KEY``. The spacing is shared, per host, with the
PubMed/PMC requests that fetch structured reference lists, so a research run
stays within one budget. The contact e-mail (``REFCHECKER_CONTACT_EMAIL`` /
``--contact-email``) is sent as NCBI asks.

Citations with a journal, year, volume, first page and author can be looked up
many at a time with ECitMatch (same chapter), see :meth:`prefetch_citations`.

Failures are raised as ``requests`` exceptions (timeout, HTTP 429, HTTP 5xx)
after a bounded retry, so the hybrid checker records them as
``failed(timeout|rate_limited|server_error)`` and never as "not found".
"""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from refchecker.config.settings import get_config
from refchecker.utils.source_trace import logs_query
from refchecker.utils.doi_utils import compare_dois, extract_doi_from_url, normalize_doi
from refchecker.utils.error_utils import create_title_error, format_doi_mismatch, format_title_mismatch, format_year_mismatch
from refchecker.utils.same_work import title_agreement
from refchecker.utils.text_utils import (
    calculate_title_similarity, clean_title_for_search, compare_authors, find_best_match,
)

logger = logging.getLogger(__name__)

EUTILS_HOST = 'eutils.ncbi.nlm.nih.gov'
ESEARCH_URL = f'https://{EUTILS_HOST}/entrez/eutils/esearch.fcgi'
ESUMMARY_URL = f'https://{EUTILS_HOST}/entrez/eutils/esummary.fcgi'
ECITMATCH_URL = f'https://{EUTILS_HOST}/entrez/eutils/ecitmatch.cgi'
#: Citations per ECitMatch request. NCBI documents no limit; this keeps the URL short.
ECITMATCH_CHUNK = 50
#: Records per ESummary request (NCBI asks for POST above about 200 ids).
ESUMMARY_CHUNK = 100
PUBMED_RECORD_URL = 'https://pubmed.ncbi.nlm.nih.gov/{pmid}/'

SIMILARITY_THRESHOLD = get_config()['text_processing']['similarity_threshold']

_STOPWORDS = frozenset(
    'a an and are as at be by for from in into is it of on or the to with without via its their than '
    'that this these those vs versus'.split()
)
# Words that make a reference look biomedical. Used only to decide whether
# PubMed is asked early (alongside Crossref/OpenAlex) or as a last resort.
_BIOMEDICAL_RE = re.compile(
    r'\b(medic\w*|med|clin\w*|surg(?:ery|ical|eons?)?|radiol\w*|cardio\w*|cardiac|oncol\w*|cancers?|'
    r'tumou?rs?|patholog\w*|pharma\w*|nurs(?:e|es|ing)|health\w*|patients?|therap\w*|diseases?|lancet|jama|bmj|'
    r'nejm|physiol\w*|anat|anatom\w*|roentgenol\w*|neurol\w*|neurosurg\w*|neurosci\w*|endocrin\w*|gastro\w*|hepat\w*|'
    r'nephrol\w*|urol\w*|pa?ediatr\w*|obstet\w*|gyn(?:a)?ecol\w*|dermatol\w*|ophthalm\w*|psychiatr\w*|'
    r'immunol\w*|infect\w*|epidemiol\w*|biochem\w*|genet\w*|hospitals?|dental|dentist\w*|orthop\w*|'
    r'an(?:a)?esth\w*|emergency|transplant\w*|diabet\w*|renal|kidney|liver|stroke|blood|'
    r'randomi[sz]ed|meta-analysis|systematic\s+review|clinical\s+trials?)\b',
    re.IGNORECASE,
)


def looks_biomedical(reference: Dict[str, Any]) -> bool:
    """True when the reference names a PubMed id or reads like medical literature."""
    if reference.get('pmid') or reference.get('pmcid'):
        return True
    external = reference.get('externalIds') or {}
    if isinstance(external, dict) and (external.get('PubMed') or external.get('PMID')):
        return True
    text = ' '.join(str(reference.get(key) or '') for key in ('venue', 'journal', 'title'))
    return bool(_BIOMEDICAL_RE.search(text))


def _shared_throttle() -> Any:
    """The process-wide per-host throttle (shared with the corpus fetchers)."""
    from refchecker.utils.http_throttle import HOST_THROTTLE
    return HOST_THROTTLE


def _record_call(ok: bool) -> None:
    try:
        from refchecker.core import corpus
        with corpus._CALL_LOCK:
            corpus._CALL_COUNTS[EUTILS_HOST]['ok' if ok else 'failed'] += 1
    except Exception:  # pragma: no cover
        pass


def _pubmed_author_to_name(name: str) -> str:
    """'Smith JA' -> 'J. A. Smith' (the form the shared author comparison expects)."""
    name = re.sub(r'\s+', ' ', name or '').strip()
    parts = name.split(' ')
    if len(parts) >= 2 and re.fullmatch(r'[A-Z]{1,3}', parts[-1]):
        initials = ' '.join(f'{letter}.' for letter in parts[-1])
        return f"{initials} {' '.join(parts[:-1])}"
    return name


def _clean_record_title(title: str) -> str:
    title = re.sub(r'\s+', ' ', title or '').strip().rstrip('.').strip()
    if title.startswith('[') and title.endswith(']'):
        # PubMed gives translated titles in brackets.
        title = title[1:-1].strip()
    return title.rstrip('.').strip()


def _year(pubdate: str) -> Optional[int]:
    match = re.search(r'\b(1[6-9]\d{2}|20\d{2})\b', pubdate or '')
    return int(match.group(1)) if match else None


def _first_surname(authors: Any) -> str:
    for author in authors or []:
        name = author.get('name') if isinstance(author, dict) else str(author or '')
        name = re.sub(r'\s+', ' ', name or '').strip()
        if not name or name.lower() in ('et al', 'et al.', 'others'):
            continue
        if ',' in name:
            surname = name.split(',', 1)[0]
        else:
            tokens = name.split(' ')
            # 'Smith JA' (Vancouver) keeps the surname first.
            if len(tokens) >= 2 and re.fullmatch(r'[A-Z]{1,3}\.?', tokens[-1]):
                surname = ' '.join(tokens[:-1])
            else:
                surname = tokens[-1]
        surname = re.sub(r'[^\w\s\'-]', '', surname).strip()
        if len(surname) >= 2:
            return surname
    return ''


def record_errors(reference: Dict[str, Any], candidate: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Author, year and DOI differences between the citation and a matched record."""
    errors: List[Dict[str, Any]] = []
    cited_authors = [a for a in reference.get('authors') or [] if a]
    if cited_authors and candidate.get('authors'):
        authors_match, author_error = compare_authors(cited_authors, candidate['authors'])
        if not authors_match:
            errors.append({
                'error_type': 'author',
                'error_details': author_error,
                'ref_authors_correct': ', '.join(author['name'] for author in candidate['authors']),
            })
    cited_year = reference.get('year')
    record_year = candidate.get('year')
    if cited_year and record_year:
        try:
            if abs(int(cited_year) - int(record_year)) > 1:
                errors.append({
                    'warning_type': 'year',
                    'warning_details': format_year_mismatch(cited_year, record_year),
                    'ref_year_correct': record_year,
                })
        except (TypeError, ValueError):
            pass
    cited_doi = reference.get('doi') or extract_doi_from_url(reference.get('url') or '') or ''
    if cited_doi and candidate.get('doi') and not compare_dois(normalize_doi(cited_doi), candidate['doi']):
        errors.append({
            'error_type': 'doi',
            'error_details': format_doi_mismatch(cited_doi, candidate['doi']),
            'ref_doi_correct': candidate['doi'],
        })
    return errors


class PubMedReferenceChecker:
    """Verify references against PubMed through NCBI E-utilities."""

    REQUEST_TIMEOUT = 15
    MAX_ATTEMPTS = 3
    MAX_CANDIDATES = 5

    def __init__(self, email: Optional[str] = None, api_key: Optional[str] = None, timeout: Optional[float] = None):
        self.email = email or None
        self.api_key = api_key or None
        self.timeout = timeout or self.REQUEST_TIMEOUT
        #: Records that ECitMatch found, by cited place (see prefetch_citations).
        self._at_place: Dict[Tuple[str, ...], Dict[str, Any]] = {}
        self.session = requests.Session()
        self.session.headers.update({
            'Accept': 'application/json',
            'User-Agent': 'RefChecker (https://github.com/markrussinovich/refchecker)',
        })

    # -- configuration -------------------------------------------------
    def set_contact(self, email: Optional[str] = None, api_key: Optional[str] = None) -> None:
        """Use a per-run contact e-mail / NCBI key (the web UI passes them per run)."""
        if email:
            self.email = email
        if api_key:
            self.api_key = api_key

    def _contact_email(self) -> Optional[str]:
        if self.email:
            return self.email
        try:
            from refchecker.core.corpus import _contact_email
            return _contact_email()
        except Exception:  # pragma: no cover
            return os.getenv('REFCHECKER_CONTACT_EMAIL') or None

    def _api_key(self) -> Optional[str]:
        if self.api_key:
            return self.api_key
        try:
            from refchecker.core.corpus import _ncbi_api_key
            return _ncbi_api_key()
        except Exception:  # pragma: no cover
            return os.getenv('NCBI_API_KEY') or None

    def min_interval(self) -> float:
        """Seconds between requests: 10/s with an API key, 3/s without."""
        return 0.11 if self._api_key() else 0.34

    def not_applicable_reason(self, reference: Dict[str, Any]) -> Optional[str]:
        """Why PubMed cannot be asked about *reference*, or None."""
        if self._pmid(reference):
            return None
        title = clean_title_for_search(reference.get('title') or '')
        if len(self._title_terms(title)) < 2:
            return 'no_title'
        return None

    # -- HTTP ------------------------------------------------------------
    def _get(self, url: str, params: Dict[str, Any], as_text: bool = False) -> Any:
        """GET a JSON (or plain text) E-utilities response with spacing and bounded retry.

        Raises ``requests.Timeout`` / ``requests.HTTPError`` (429 or 5xx) /
        ``requests.RequestException`` when NCBI cannot answer.
        """
        params = dict(params)
        params.setdefault('retmode', 'json')
        params.setdefault('tool', 'refchecker')
        email = self._contact_email()
        if email:
            params.setdefault('email', email)
        api_key = self._api_key()
        if api_key:
            params.setdefault('api_key', api_key)
        throttle = _shared_throttle()
        last_exc: Optional[Exception] = None
        for attempt in range(self.MAX_ATTEMPTS):
            throttle.wait(EUTILS_HOST, self.min_interval())
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
            except requests.exceptions.RequestException as exc:
                _record_call(False)
                last_exc = exc
                time.sleep(min(2 ** attempt, 8))
                continue
            status = response.status_code
            payload: Any = None
            if status == 200 and as_text:
                _record_call(True)
                return response.text
            if status == 200:
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and 'rate limit' in str(payload.get('error') or '').lower():
                    # NCBI sometimes reports throttling in a 200 body; report
                    # it as a 429 so callers classify it as rate limiting.
                    status = 429
                    response.status_code = 429
            if status == 429 or status >= 500:
                _record_call(False)
                reason = 'rate limit exceeded' if status == 429 else 'server error'
                last_exc = requests.exceptions.HTTPError(f'{status} PubMed {reason}', response=response)
                retry_after = response.headers.get('Retry-After') if response.headers else None
                try:
                    delay = float(retry_after) if retry_after else 2 ** attempt
                except (TypeError, ValueError):
                    delay = 2 ** attempt
                time.sleep(min(delay, 10))
                continue
            if status != 200 or not isinstance(payload, dict):
                _record_call(False)
                raise requests.exceptions.HTTPError(f'{status} PubMed returned an unreadable response', response=response)
            _record_call(True)
            return payload
        assert last_exc is not None
        raise last_exc

    # -- search ------------------------------------------------------------
    @staticmethod
    def _pmid(reference: Dict[str, Any]) -> str:
        external = reference.get('externalIds') or {}
        value = reference.get('pmid') or (external.get('PubMed') if isinstance(external, dict) else '') or ''
        value = str(value).strip()
        if not value:
            match = re.search(r'pubmed\.ncbi\.nlm\.nih\.gov/(\d{5,9})', str(reference.get('url') or ''))
            value = match.group(1) if match else ''
        return value if value.isdigit() else ''

    @staticmethod
    def _title_terms(title: str) -> List[str]:
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", title or '')
        terms = [word.strip("'-") for word in words if word.lower() not in _STOPWORDS and len(word) > 1]
        return terms[:12]

    @logs_query('pubmed', 'esearch')
    def _esearch(self, term: str) -> List[str]:
        payload = self._get(ESEARCH_URL, {'db': 'pubmed', 'term': term, 'retmax': self.MAX_CANDIDATES})
        result = payload.get('esearchresult') or {}
        if result.get('ERROR'):
            # A malformed query is a valid "no answer" for this query, not an outage.
            logger.debug('PubMed ESearch error for %r: %s', term, result.get('ERROR'))
            return []
        return [str(pmid) for pmid in result.get('idlist') or [] if str(pmid).isdigit()]

    @logs_query('pubmed', 'summary')
    def _esummary(self, pmids: List[str]) -> List[Dict[str, Any]]:
        if not pmids:
            return []
        payload = self._get(ESUMMARY_URL, {'db': 'pubmed', 'id': ','.join(pmids)})
        result = payload.get('result') or {}
        records = []
        for uid in result.get('uids') or pmids:
            record = result.get(str(uid))
            if isinstance(record, dict) and not record.get('error'):
                records.append(self._to_verified_data(record))
        return records

    # -- citation matching ---------------------------------------------------
    @staticmethod
    def _place_key(reference: Dict[str, Any]) -> Optional[Tuple[str, ...]]:
        """``(journal, year, volume, first page, surname)``, or None when one is missing or an identifier is cited."""
        from refchecker.core.place_check import cited_place
        if not reference.get('title') or reference.get('pmid') or reference.get('arxiv_id') or reference.get('type') == 'arxiv':
            return None
        place = cited_place(reference)
        surname = _first_surname((reference.get('authors') or [])[:1])
        if place.doi or not (place.journal and place.year and place.volume and place.page and surname):
            return None
        fields = (place.journal, str(place.year), place.volume, place.page.text, surname)
        return tuple(re.sub(r'[|\s]+', ' ', field).strip() for field in fields)

    def prefetch_citations(self, references: List[Dict[str, Any]]) -> int:
        """Look up what PubMed holds at the cited places, many per request. Returns the number of records.

        Only :meth:`confirmed_citation` uses the records. A citation that
        ECitMatch does not find, or that could not be asked for, takes the
        ordinary way: this is never a negative answer.
        """
        keys = [key for key in dict.fromkeys(map(self._place_key, references)) if key and key not in self._at_place]
        if len(keys) < 2:
            return 0
        pmids: Dict[Tuple[str, ...], str] = {}
        for start in range(0, len(keys), ECITMATCH_CHUNK):
            chunk = keys[start:start + ECITMATCH_CHUNK]
            # journal_title|year|volume|first_page|author_name|your_key|
            citations = '\r'.join('|'.join(key) + f'|{number}|' for number, key in enumerate(chunk))
            answer = self._get(ECITMATCH_URL, {'db': 'pubmed', 'retmode': 'xml', 'bdata': citations}, as_text=True)
            for line in answer.splitlines():
                parts = line.strip().split('|')
                if len(parts) >= 7 and parts[5].isdigit() and int(parts[5]) < len(chunk) and parts[6].strip().isdigit():
                    pmids[chunk[int(parts[5])]] = parts[6].strip()
        wanted = list(dict.fromkeys(pmids.values()))
        records: Dict[str, Dict[str, Any]] = {}
        for start in range(0, len(wanted), ESUMMARY_CHUNK):
            records.update((record['pmid'], record) for record in self._esummary(wanted[start:start + ESUMMARY_CHUNK]))
        found = {key: records[pmid] for key, pmid in pmids.items() if pmid in records}
        self._at_place.update(found)
        return len(found)

    def confirmed_citation(self, reference: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The prefetched record, when the citation agrees with it in every field; no request is made.

        Title, authors, journal, year, volume and first page must all agree.
        With any difference the other sources are asked as usual.
        """
        from refchecker.checkers.locator_match import _same_journal
        from refchecker.core.place_check import _person_names
        from refchecker.utils.same_work import same_place
        from refchecker.utils.text_utils import find_title_word_substitutions
        key = self._place_key(reference) if self._at_place else None
        record = self._at_place.get(key) if key else None
        if record is None or str(record.get('year')) != key[1] or not same_place(reference, record):
            return None
        title = str(reference['title'])
        if calculate_title_similarity(title, record['title']) < 0.95 or find_title_word_substitutions(title, record['title']):
            return None
        cited, listed = _person_names(reference['authors']), record.get('authors') or []
        cut_short = len(cited) < len(reference['authors'])  # it ends with "et al."
        if len(cited) > len(listed) or (len(cited) < len(listed) and not cut_short):
            return None
        if record_errors(reference, record) or not _same_journal(key[0], record):
            return None
        return dict(record)

    def records_at_locator(self, journal: str, volume: str, first_page: str, year: int) -> List[Dict[str, Any]]:
        """Records of *journal* that start on *first_page* of *volume* in *year*."""
        name = re.sub(r'["\[\]]', ' ', journal).strip()
        pmids = self._esearch(f'"{name}"[journal] AND {volume}[vi] AND {first_page}[pg] AND {year}[dp]')
        return self._esummary(pmids)

    def search(self, reference: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Candidate records for *reference* (title + first author + year, then title alone)."""
        title = clean_title_for_search(reference.get('title') or '')
        terms = self._title_terms(title)
        if len(terms) < 2:
            return []
        title_query = ' AND '.join(f'{term}[ti]' for term in terms)
        surname = _first_surname(reference.get('authors'))
        year = None
        try:
            year = int(str(reference.get('year') or '')[:4])
        except ValueError:
            year = None
        queries = []
        narrowed = title_query
        if surname:
            narrowed += f' AND {surname}[au]'
        if year:
            narrowed += f' AND {year - 1}:{year + 1}[dp]'
        if narrowed != title_query:
            queries.append(narrowed)
        queries.append(title_query)
        for query in queries:
            pmids = self._esearch(query)
            if pmids:
                return self._esummary(pmids)
        return []

    # -- records -------------------------------------------------------------
    @staticmethod
    def _to_verified_data(record: Dict[str, Any]) -> Dict[str, Any]:
        pmid = str(record.get('uid') or '')
        doi = ''
        pmcid = ''
        for article_id in record.get('articleids') or []:
            kind = (article_id or {}).get('idtype')
            if kind == 'doi' and not doi:
                doi = str(article_id.get('value') or '')
            elif kind == 'pmc' and not pmcid:
                pmcid = str(article_id.get('value') or '')
        if not doi:
            match = re.search(r'doi:\s*(10\.\S+)', str(record.get('elocationid') or ''))
            doi = match.group(1).rstrip('.') if match else ''
        authors = [
            {'name': _pubmed_author_to_name(author.get('name', ''))}
            for author in record.get('authors') or []
            if isinstance(author, dict) and author.get('name') and author.get('authtype', 'Author') == 'Author'
        ]
        venue = record.get('fulljournalname') or record.get('source') or ''
        external = {'PubMed': pmid}
        if doi:
            external['DOI'] = doi
        if pmcid:
            external['PubMedCentral'] = pmcid
        data = {
            'title': _clean_record_title(record.get('title') or ''),
            'authors': authors,
            'year': _year(record.get('pubdate') or record.get('epubdate') or ''),
            'venue': venue,
            'journal': venue,
            'journal_abbrev': record.get('source') or '',
            'volume': record.get('volume') or '',
            'issue': record.get('issue') or '',
            'pages': record.get('pages') or '',
            'pmid': pmid,
            'externalIds': external,
            'url': PUBMED_RECORD_URL.format(pmid=pmid) if pmid else '',
            'publication_types': list(record.get('pubtype') or []),
            'language': [str(lang) for lang in record.get('lang') or []],
            'vernacular_title': _clean_record_title(record.get('vernaculartitle') or ''),
            # PubMed gives the English translation of a title in brackets.
            'title_is_translation': str(record.get('title') or '').lstrip().startswith('['),
            '_matched_database': 'PubMed',
            'source': 'pubmed',
        }
        if doi:
            data['doi'] = doi
        return data

    @staticmethod
    def _is_listed_work(reference: Dict[str, Any], record: Dict[str, Any]) -> bool:
        """Whether a record found by PMID is the work the citation names.

        A PMID in PubMed's own reference lists was assigned by NLM's matching,
        and one in a supplied list by whoever made it, not by the authors, so the citation text must agree with the record:
        its title, or for an untitled citation the first author and year, or
        the journal, year, volume and first page.
        """
        if reference.get('deposit_source') not in ('pubmed_reference_list', 'supplied_list'):
            return True
        if not (reference.get('title') or reference.get('raw_text')):
            return True  # a PMID alone: there is no text to compare
        from refchecker.utils.doi_title_repair import _find, _locate, _words
        title, raw = str(reference.get('title') or ''), str(reference.get('raw_text') or '')
        if title and calculate_title_similarity(title, record.get('title') or '') >= SIMILARITY_THRESHOLD:
            return True
        if record.get('title') and _locate(record['title'], raw):
            return True
        if title:
            return False
        year = str(record.get('year') or '')
        words = [word.text for word in _words(raw)]
        if not year or year not in words:
            return False
        surname = [word.text for word in _words(_first_surname(record.get('authors')))]
        if surname and _find(surname, words[:words.index(year)]) >= 0:
            return True
        from refchecker.checkers.locator_match import _same_journal
        from refchecker.core.locator_check import _page_parts, cited_locator
        journal, volume, first_page = cited_locator(reference)
        cited, start = _page_parts(first_page), _page_parts(record.get('pages'))
        return bool(journal and volume and volume == str(record.get('volume') or '').strip()
                    and cited and start and cited[:2] == start[:2] and _same_journal(journal, record))

    # -- verification ----------------------------------------------------------
    def verify_reference(self, reference: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """Verify *reference* against PubMed.

        Returns ``(verified_data, errors, url)``; ``(None, [], None)`` when
        PubMed answered and has no matching record. Network failures are
        raised (see the module docstring).
        """
        pmid = self._pmid(reference)
        candidate: Optional[Dict[str, Any]] = None
        if pmid:
            records = self._esummary([pmid])
            candidate = records[0] if records else None
            if candidate is not None and not self._is_listed_work(reference, candidate):
                candidate = None
        if candidate is None:
            title = clean_title_for_search(reference.get('title') or '')
            if not title:
                return None, [], None
            records = self.search(reference)
            if not records:
                logger.debug('PubMed: no records for %r', title)
                return None, [], None
            best, score = find_best_match(records, title, reference.get('year'), reference.get('authors'))
            if not best or score < SIMILARITY_THRESHOLD:
                logger.debug('PubMed: best score %.2f below threshold for %r', score or 0.0, title)
                return None, [], None
            candidate = best

        errors = record_errors(reference, candidate)
        title = str(reference.get('title') or '')
        if title and title_agreement(title, candidate['title'], str(reference.get('raw_text') or '')) < SIMILARITY_THRESHOLD:
            # Found by its PMID: the title was not compared yet.
            errors.insert(0, create_title_error(format_title_mismatch(title, candidate['title']), candidate['title']))
        return candidate, errors, candidate.get('url') or None
