"""Europe PMC as an optional verification source (articles, preprints, some books).

Uses the RESTful search (``/webservices/rest/search``) at EMBL-EBI, which
answers without a key. EMBL-EBI's terms of use (https://www.ebi.ac.uk/about/terms-of-use/,
read 2026-12-27) allow free use with attribution and block clients that
overload the service, so requests are spaced to two a second.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from refchecker.checkers.pubmed import (
    PubMedReferenceChecker, SIMILARITY_THRESHOLD, _clean_record_title, _first_surname, _pubmed_author_to_name, record_errors,
)
from refchecker.utils.http_json import get_json, unexpected_answer
from refchecker.utils.source_trace import logs_query
from refchecker.utils.text_utils import clean_title_for_search, find_best_match

SEARCH_URL = 'https://www.ebi.ac.uk/europepmc/webservices/rest/search'
REQUEST_INTERVAL = 0.5
MAX_CANDIDATES = 5


def _to_verified_data(record: Dict[str, Any]) -> Dict[str, Any]:
    info = record.get('journalInfo') or {}
    journal = info.get('journal') or {}
    names = [author.get('fullName') or author.get('collectiveName')
             for author in (record.get('authorList') or {}).get('author') or [] if isinstance(author, dict)]
    if not any(names):
        names = str(record.get('authorString') or '').rstrip('.').split(', ')
    venue = journal.get('title') or (record.get('bookOrReportDetails') or {}).get('publisher') or ''
    year = str(record.get('pubYear') or info.get('yearOfPublication') or '')
    external = {key: record[field] for key, field in (('PubMed', 'pmid'), ('PubMedCentral', 'pmcid'), ('DOI', 'doi'))
                if record.get(field)}
    source, identifier = record.get('source') or 'MED', record.get('id') or ''
    return {
        'title': _clean_record_title(record.get('title') or ''),
        'authors': [{'name': _pubmed_author_to_name(name)} for name in names if name],
        'year': int(year) if year.isdigit() else None,
        'venue': venue, 'journal': venue, 'journal_abbrev': journal.get('medlineAbbreviation') or '',
        'volume': info.get('volume') or '', 'issue': info.get('issue') or '', 'pages': record.get('pageInfo') or '',
        'pmid': record.get('pmid') or '', 'doi': record.get('doi') or '', 'externalIds': external,
        'url': f'https://europepmc.org/article/{source}/{identifier}' if identifier else '',
        '_matched_database': 'Europe PMC', 'source': 'europe_pmc',
    }


class EuropePMCReferenceChecker:
    """Verify references by title (and first author) in Europe PMC."""

    cache_dir: Optional[str] = None

    def __init__(self, session: Any = None) -> None:
        self.session = session

    def not_applicable_reason(self, reference: Dict[str, Any]) -> Optional[str]:
        title = clean_title_for_search(reference.get('title') or '')
        return 'no_title' if len(PubMedReferenceChecker._title_terms(title)) < 2 else None

    @logs_query('europe_pmc', 'search')
    def _search(self, query: str) -> List[Dict[str, Any]]:
        from refchecker.utils.cache_utils import cache_api_response, cached_api_response
        hit = cached_api_response(self.cache_dir, 'europe_pmc', 'search', query)
        if hit is None:
            payload = get_json(SEARCH_URL, {
                'query': query, 'format': 'json', 'resultType': 'core', 'pageSize': MAX_CANDIDATES,
            }, interval=REQUEST_INTERVAL, session=self.session)
            # An error comes with HTTP 200 and {"errCode": ...}: no answer.
            found = payload.get('resultList') if isinstance(payload, dict) else None
            hit = found.get('result') if isinstance(found, dict) else None
            if not isinstance(hit, list):
                raise unexpected_answer('www.ebi.ac.uk')
            cache_api_response(self.cache_dir, 'europe_pmc', 'search', query, hit)
        return [_to_verified_data(record) for record in hit]

    def verify_reference(self, reference: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        title = clean_title_for_search(reference.get('title') or '')
        terms = [re.sub(r'[^\w-]', '', term) for term in PubMedReferenceChecker._title_terms(title)]
        by_title = ' AND '.join(f'TITLE:{term}' for term in terms if term)
        surname = re.sub(r'[^\w\s-]', ' ', _first_surname(reference.get('authors'))).strip()
        for query in ([f'{by_title} AND AUTH:"{surname}"'] if surname else []) + [by_title]:
            records = self._search(query)
            if not records:
                continue
            best, score = find_best_match(records, title, reference.get('year'), reference.get('authors'))
            if best and score >= SIMILARITY_THRESHOLD:
                return best, record_errors(reference, best), best.get('url') or None
        return None, [], None
