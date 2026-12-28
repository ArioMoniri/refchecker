"""Turn what the user typed into the identifiers of one paper."""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from refchecker.core import corpus
from refchecker.retrieval import models as m
from refchecker.retrieval.fetch import Fetcher, FetchError
from refchecker.retrieval.models import PaperIds

logger = logging.getLogger(__name__)

#: What reading a JSON answer raises when its fields do not have the documented types.
MALFORMED = (AttributeError, IndexError, KeyError, TypeError, ValueError)

_PREPRINT_URL = re.compile(r'(?:bio|med)rxiv\.org/content/(?:early/[\d/]+/)?(10\.\d{4,9}/[^\s?#]+?)(?:v\d+)?(?:\.full.*|\.abstract|\.pdf)?$', re.I)
_TRAILING_YEAR = re.compile(r'\s*\((1[89]\d{2}|20\d{2})\)\s*\.?$')
_MULTI = re.compile(r'(?:doi|pmid|pmcid|arxiv):\S+', re.I)

OPENALEX_FIELDS = 'id,doi,title,publication_year,authorships,primary_location,ids,type,is_retracted,best_oa_location,locations,open_access'


class IdentifierConflict(ValueError):
    """Two identifiers given for one paper belong to different works."""


class NotIdentified(ValueError):
    """The line is not an identifier or title this tool can look up."""


def normalize_title(title: str) -> str:
    """Lower-case letters and digits only, accents removed."""
    text = unicodedata.normalize('NFKD', title or '')
    return ''.join(ch for ch in text.lower() if ch.isalnum())


def surname(author: str) -> str:
    """Family name of ``Jane Roe``, ``Roe, Jane`` or ``Roe J``."""
    text = (author or '').strip()
    if not text:
        return ''
    if ',' in text:
        return normalize_title(text.split(',')[0])
    parts = text.split()
    if len(parts) > 1 and re.fullmatch(r'[A-Z]{1,3}\.?', parts[-1]):
        return normalize_title(' '.join(parts[:-1]))
    return normalize_title(parts[-1])


def _assign(ids: PaperIds, spec_type: str, value: str) -> bool:
    if spec_type == corpus.SPEC_DOI:
        ids.doi = value.rstrip('.,;').lower()
    elif spec_type == corpus.SPEC_PMID:
        ids.pmid = value
    elif spec_type == corpus.SPEC_PMCID:
        ids.pmcid = value.upper()
    elif spec_type == corpus.SPEC_OPENALEX:
        ids.openalex_id = value
    elif spec_type == corpus.SPEC_ARXIV:
        from refchecker.utils.url_utils import extract_arxiv_id_from_url
        version = re.search(r'v\d+$', value)
        plain = extract_arxiv_id_from_url(value) or re.sub(r'v\d+$', '', value)
        if value.lower().startswith('http') and plain == value:
            return False
        ids.arxiv_id = plain + (version.group(0) if version and not value.lower().startswith('http') else '')
    else:
        return False
    return True


def parse_spec(spec: str) -> PaperIds:
    """Identifiers in one input line. Never reads the filesystem.

    Accepted: a DOI, PMID, PMCID, arXiv id or OpenAlex id (bare, prefixed or
    as a URL); several prefixed identifiers of the same paper on one line; or a
    title, optionally as ``title | first author | year`` or ``title (year)``.
    """
    raw = (spec or '').strip()
    ids = PaperIds(spec=raw)
    if not raw:
        raise NotIdentified('empty line')
    several = _MULTI.findall(raw)
    if len(several) > 1:
        for part in several:
            _assign(ids, *corpus.detect_spec_type(part.rstrip(',;'), allow_local=False))
        return ids
    preprint = _PREPRINT_URL.search(raw)
    if preprint:
        ids.doi = preprint.group(1).lower()
        return ids
    spec_type, value = corpus.detect_spec_type(raw, allow_local=False)
    if _assign(ids, spec_type, value):
        return ids
    if spec_type == corpus.SPEC_URL:
        doi = re.search(r'10\.\d{4,9}/[^\s?#]+', raw)
        if doi:
            ids.doi = re.sub(r'(?:/full|/pdf|/abstract|\.pdf)$', '', doi.group(0)).lower()
            return ids
        raise NotIdentified('this web address has no identifier in it; give the DOI, PMID, PMCID or arXiv ID')
    parts = [part.strip() for part in raw.split('|')]
    title = parts[0]
    if len(parts) > 1:
        for part in parts[1:]:
            if re.fullmatch(r'1[89]\d{2}|20\d{2}', part):
                ids.year = int(part)
            elif part:
                ids.authors = [part]
    else:
        year = _TRAILING_YEAR.search(title)
        if year:
            ids.year = int(year.group(1))
            title = title[:year.start()]
    if len(re.findall(r'\w+', title)) < 3:
        raise NotIdentified('not a DOI, PMID, PMCID, arXiv ID or title')
    ids.title = title.strip()
    return ids


def ids_from_reference(reference: Dict[str, Any]) -> PaperIds:
    """Identifiers held on a checked reference."""
    ids = PaperIds(spec=str(reference.get('title') or ''))
    doi = str(reference.get('doi') or reference.get('verified_doi') or '').strip()
    doi = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:)', '', doi, flags=re.I).rstrip('/').lower()
    if doi.startswith('10.') and '/' in doi:
        ids.doi = doi
    ids.arxiv_id = re.sub(r'^arxiv:', '', str(reference.get('arxiv_id') or '').strip(), flags=re.I)
    ids.pmid = str(reference.get('pmid') or '').strip()
    pmcid = str(reference.get('pmcid') or '').strip().upper()
    ids.pmcid = pmcid if not pmcid or pmcid.startswith('PMC') else f'PMC{pmcid}'
    ids.title = str(reference.get('title') or '').strip()
    authors = reference.get('authors') or []
    ids.authors = [str(a.get('name') if isinstance(a, dict) else a) for a in authors] if isinstance(authors, list) else []
    try:
        ids.year = int(reference.get('year')) if reference.get('year') else None
    except (TypeError, ValueError):
        ids.year = None
    return ids


def openalex_work(fetcher: Fetcher, ids: PaperIds) -> Optional[Dict[str, Any]]:
    """The OpenAlex record for the strongest identifier, or None."""
    if ids.openalex_id:
        ref = ids.openalex_id
    elif ids.doi:
        ref = 'doi:' + quote(ids.doi, safe='/')
    elif ids.pmid:
        ref = f'pmid:{ids.pmid}'
    elif ids.pmcid:
        ref = f'pmcid:{ids.pmcid}'
    elif ids.arxiv_id:
        ref = 'doi:10.48550/arxiv.' + quote(re.sub(r'v\d+$', '', ids.arxiv_id).lower(), safe='/')
    else:
        return None
    answer = fetcher.get(f'https://api.openalex.org/works/{ref}', {'select': OPENALEX_FIELDS})
    if answer.status != 200:
        return None
    return answer.json()


def _convert(fetcher: Fetcher, identifier: str) -> Dict[str, str]:
    answer = fetcher.get('https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/',
                         {'ids': identifier, 'format': 'json'})
    if answer.status != 200:
        return {}
    records = answer.json().get('records') or []
    if not records or records[0].get('status') == 'error':
        return {}
    return {key: str(records[0].get(key) or '') for key in ('doi', 'pmid', 'pmcid')}


def absorb_openalex(ids: PaperIds, work: Dict[str, Any]) -> None:
    meta = corpus._openalex_meta(work)
    pmcid = str(meta.get('pmcid') or '').upper()
    if pmcid and not pmcid.startswith('PMC'):
        pmcid = f'PMC{pmcid}'
    listed = str(meta.get('doi') or '').lower()
    if ids.doi and listed and listed != ids.doi.lower() and not (ids.pmid or ids.pmcid):
        # OpenAlex files a preprint and its journal article as one work. The
        # other identifiers then belong to the article, not to what was asked for.
        ids.openalex_id = ids.openalex_id or meta.get('openalex_id') or ''
        ids.venue = ids.venue or meta.get('venue') or ''
        return
    found = {'doi': meta.get('doi') or '', 'pmid': str(meta.get('pmid') or ''), 'pmcid': pmcid}
    for name, value in found.items():
        given = getattr(ids, name)
        if given and value and given.lower() != value.lower():
            # A preprint and its journal version may each have their own DOI.
            if name == 'doi' and ids.arxiv_id:
                continue
            raise IdentifierConflict(
                f'{name.upper()} {given} and the other identifier belong to different works '
                f'(OpenAlex lists {value}). Remove the wrong one.')
        if value and not given and not value.startswith('10.48550/'):
            setattr(ids, name, value)
    ids.openalex_id = ids.openalex_id or meta.get('openalex_id') or ''
    ids.title = meta.get('title') or ids.title
    ids.authors = meta.get('authors') or ids.authors
    ids.year = meta.get('year') or ids.year
    ids.venue = meta.get('venue') or ids.venue
    ids.resolved_by = ids.resolved_by or 'OpenAlex'


def check_given_ids_agree(fetcher: Fetcher, ids: PaperIds) -> None:
    """When the user gave a DOI and a PMID/PMCID, both must name one work."""
    given = [(name, getattr(ids, name)) for name in ('pmid', 'pmcid') if getattr(ids, name)]
    if not given or not (ids.doi or len(given) > 1):
        return
    record = _convert(fetcher, given[0][1])
    for name in ('doi', 'pmid', 'pmcid'):
        value, other = getattr(ids, name), record.get(name) or ''
        if value and other and value.lower() != other.lower():
            raise IdentifierConflict(
                f'{given[0][0].upper()} {given[0][1]} belongs to {name.upper()} {other}, not {value}. '
                'Remove the wrong identifier.')


def complete_ids(fetcher: Fetcher, ids: PaperIds) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Fill in sibling identifiers and metadata.

    Returns ``(openalex_record, problems)``; *problems* names lookups that did
    not answer. Raises :class:`IdentifierConflict`.
    """
    problems: List[str] = []
    try:
        check_given_ids_agree(fetcher, ids)
    except FetchError as exc:
        if exc.status == m.CANCELLED:
            raise
        problems.append('The PMC identifier converter did not answer')
    except IdentifierConflict:
        raise
    except MALFORMED:
        problems.append('The PMC identifier converter gave an answer in an unexpected form')
    work = None
    try:
        work = openalex_work(fetcher, ids)
        if work:
            absorb_openalex(ids, work)
    except FetchError as exc:
        if exc.status == m.CANCELLED:
            raise
        problems.append('OpenAlex did not answer the identifier lookup')
    except IdentifierConflict:
        raise
    except MALFORMED:
        work = None
        problems.append('OpenAlex gave an answer in an unexpected form')
    if not ids.pmcid and (ids.pmid or ids.doi) and not (ids.doi or '').startswith('10.48550/'):
        try:
            record = _convert(fetcher, ids.pmid or ids.doi)
        except FetchError as exc:
            if exc.status == m.CANCELLED:
                raise
            problems.append('The PMC identifier converter did not answer')
        except MALFORMED:
            problems.append('The PMC identifier converter gave an answer in an unexpected form')
        else:
            for name, value in record.items():
                if value and not getattr(ids, name):
                    setattr(ids, name, value)
    return work, problems


def _candidate(title: str, authors: List[str], year: Optional[int], doi: str, source: str, pmid: str = '') -> Dict[str, Any]:
    return {'title': title, 'authors': authors[:3], 'year': year, 'doi': doi, 'pmid': pmid, 'source': source,
            'spec': f'doi:{doi}' if doi else (f'pmid:{pmid}' if pmid else '')}


def search_title(fetcher: Fetcher, ids: PaperIds) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], int]:
    """Look a title up in Crossref and OpenAlex.

    Returns ``(match, candidates, unanswered)``. *match* is set only when one
    work has the same normalised title and its first author or year agrees with
    what the user gave. A title alone never matches by itself.
    """
    candidates: List[Dict[str, Any]] = []
    unanswered = 0
    try:
        answer = fetcher.get('https://api.crossref.org/works', {'query.bibliographic': ids.title, 'rows': 5})
        for item in (answer.json().get('message') or {}).get('items') or []:
            meta = corpus._crossref_paper_meta(item)
            candidates.append(_candidate(meta['title'], meta['authors'], meta['year'], meta['doi'], 'Crossref'))
    except FetchError as exc:
        if exc.status == m.CANCELLED:
            raise
        unanswered += 1
    except MALFORMED:
        logger.warning('title search: an answer had an unexpected form', exc_info=True)
        unanswered += 1
    try:
        query = re.sub(r'[^\w\s-]', ' ', ids.title)
        answer = fetcher.get('https://api.openalex.org/works',
                             {'filter': f'title.search:{query}', 'per-page': 5, 'select': OPENALEX_FIELDS})
        for work in answer.json().get('results') or []:
            meta = corpus._openalex_meta(work)
            candidates.append(_candidate(meta['title'], meta['authors'], meta['year'], meta['doi'], 'OpenAlex', meta['pmid']))
    except FetchError as exc:
        if exc.status == m.CANCELLED:
            raise
        unanswered += 1
    except MALFORMED:
        logger.warning('title search: an answer had an unexpected form', exc_info=True)
        unanswered += 1

    unique: Dict[str, Dict[str, Any]] = {}
    for item in candidates:
        if item['spec']:
            unique.setdefault(item['spec'].lower(), item)
    wanted = normalize_title(ids.title)
    same_title = [item for item in unique.values() if normalize_title(item['title']) == wanted]
    confirmed = []
    for item in same_title:
        checks = []
        if ids.authors and item['authors']:
            checks.append(surname(ids.authors[0]) == surname(item['authors'][0]))
        if ids.year and item['year']:
            checks.append(int(ids.year) == int(item['year']))
        if checks and all(checks):
            confirmed.append(item)
    match = confirmed[0] if len(confirmed) == 1 else None
    others = [item for item in unique.values() if item not in same_title]
    return match, (same_title + others)[:5], unanswered
