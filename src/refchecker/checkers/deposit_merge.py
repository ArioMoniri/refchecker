"""Two references merged into one entry of a publisher's deposited list.

In a deposited reference list (JATS, Crossref, PubMed) an entry can carry the
DOI of one reference and the title of its neighbour. The DOI's record then
agrees with the cited authors while the title is that of another real work.
That is a fault of the deposit, not necessarily of the authors, and only the
printed article can settle it.

The finding needs both halves: the DOI record has the cited authors (the
caller has seen no author error) and year but another title, and one title
search finds a record with the cited title, a different DOI and none of the
cited authors. One shared author (a wrong DOI for another paper of the group,
a preprint, a translation) is not a merge, and the title error stays. A failed
search reports nothing and leaves the title error as it was.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

WARNING_CODE = 'possible_deposit_merge'
WARNING_TEXT = ("Possible merge of two references in the deposited list: the DOI and the title point to two "
                "different works. Check the printed article.")

MIN_TITLE_MATCH = 0.9
MAX_DOI_TITLE_SIMILARITY = 0.5
MAX_RECORD_SIMILARITY = 0.6


def _names(record: Dict[str, Any]) -> List[str]:
    names = []
    for author in record.get('authors') or record.get('author') or []:
        if isinstance(author, dict):
            name = author.get('name') or ' '.join(part for part in (author.get('given'), author.get('family')) if part)
        else:
            name = str(author)
        if name and name.strip().lower().rstrip('.') != 'et al':
            names.append(name.strip())
    return names


def _title(record: Dict[str, Any]) -> str:
    value = record.get('title') or ''
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    return str(value)


def _doi(record: Dict[str, Any]) -> str:
    from refchecker.utils.doi_utils import normalize_doi
    return normalize_doi(str(record.get('DOI') or record.get('doi') or ''))


def _same_first_author(first: List[str], second: List[str]) -> bool:
    from refchecker.checkers.locator_match import _fold
    from refchecker.checkers.pubmed import _first_surname
    a, b = _fold(_first_surname(first[:1])), _fold(_first_surname(second[:1]))
    return bool(a) and a == b


def _surnames(names: List[str]) -> set:
    from refchecker.checkers.locator_match import _fold
    from refchecker.checkers.pubmed import _first_surname
    return {_fold(_first_surname([name])) for name in names} - {''}


def is_candidate(reference: Dict[str, Any], doi_record: Dict[str, Any]) -> bool:
    """True when the DOI record has the cited first author and year but another title."""
    from refchecker.utils.doi_title_repair import cited_year, record_years
    from refchecker.utils.text_utils import calculate_title_similarity
    title, record_title = str(reference.get('title') or ''), _title(doi_record)
    if not reference.get('deposit_source') or len(title.split()) < 3 or not record_title:
        return False
    if calculate_title_similarity(title, record_title) >= MAX_DOI_TITLE_SIMILARITY:
        return False
    if not _same_first_author(_names(reference), _names(doi_record)):
        return False
    year = cited_year(reference, str(reference.get('raw_text') or ''))
    return bool(year) and any(abs(year - other) <= 1 for other in record_years(doi_record))


def other_work(reference: Dict[str, Any], doi_record: Dict[str, Any], candidates: List[Dict[str, Any]]
               ) -> Optional[Dict[str, Any]]:
    """The candidate that holds the cited title and is by other authors, or None."""
    from refchecker.utils.text_utils import calculate_title_similarity
    title = str(reference.get('title') or '')
    best = None
    for candidate in candidates or []:
        candidate_title, doi = _title(candidate), _doi(candidate)
        if not candidate_title or not doi or doi == _doi(doi_record):
            continue
        similarity = calculate_title_similarity(title, candidate_title)
        if similarity < MIN_TITLE_MATCH:
            continue
        names = _names(candidate)
        if not names:
            continue
        if _surnames(names) & (_surnames(_names(reference)) | _surnames(_names(doi_record))):
            return None  # a cited author wrote the titled work: the DOI is wrong, nothing was merged
        if calculate_title_similarity(candidate_title, _title(doi_record)) >= MAX_RECORD_SIMILARITY:
            continue
        if best is None or similarity > best[0]:
            best = (similarity, candidate)
    return best[1] if best else None


def merge_warning(doi_record: Dict[str, Any], doi_source: str, other: Dict[str, Any], other_source: str) -> Dict[str, Any]:
    from refchecker.utils.doi_utils import construct_doi_url
    return {
        'warning_type': WARNING_CODE,
        'warning_details': WARNING_TEXT,
        'doi_title': _title(doi_record), 'doi_url': construct_doi_url(_doi(doi_record)), 'doi_source': doi_source,
        'title_match_title': _title(other), 'title_match_doi': _doi(other),
        'title_match_url': construct_doi_url(_doi(other)), 'title_match_source': other_source,
    }
