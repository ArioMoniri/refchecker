"""RIS export of structured report records (Zotero / EndNote / Mendeley import).

RIS is the interchange format every reference manager imports directly
(Zotero: File -> Import). This is the CLI / bulk counterpart of the WebUI's
"Corrections only" RIS export and of its one-click "Send to Zotero" button:
all three hand a reference manager the *verifier-corrected* metadata, never a
value that was flagged as wrong.

The input is the list of structured report records built by
``refchecker.core.report_builder.ReportBuilder`` — one record per reference
that had a finding. A record is written only when the verifier actually matched
the reference to a real publication (it carries a verified URL or at least one
``ref_*_correct`` field). References that could not be verified, or that were
flagged as likely hallucinated, are skipped: there is no trustworthy metadata
to put into a library for them.

The tag layout mirrors ``exportReferenceAsRIS`` in
``web-ui/src/utils/formatters.js`` so a reference exported from either path
imports identically.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from refchecker.utils.doi_utils import normalize_doi

_CORRECTION_FIELDS = (
    'ref_title_correct',
    'ref_authors_correct',
    'ref_year_correct',
    'ref_venue_correct',
    'ref_url_correct',
    'ref_doi_correct',
    'ref_arxiv_correct',
)

_ET_AL = re.compile(r'^(?:et\.?\s*al\.?|and others|others)$', re.IGNORECASE)
_ARXIV_ID = re.compile(r'(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)')


def _clean(value: Any) -> str:
    """Single-line string form of *value* (RIS is line-oriented)."""
    if value is None:
        return ''
    return re.sub(r'\s+', ' ', str(value)).strip()


def is_exportable_record(record: Dict[str, Any]) -> bool:
    """True when *record* has verified metadata worth importing."""
    if not isinstance(record, dict):
        return False
    if record.get('error_type') == 'unverified':
        return False
    assessment = record.get('hallucination_assessment') or {}
    if isinstance(assessment, dict) and assessment.get('verdict') == 'LIKELY':
        return False
    if _clean(record.get('ref_verified_url')):
        return True
    return any(_clean(record.get(field)) for field in _CORRECTION_FIELDS)


def _authors(record: Dict[str, Any], original: Dict[str, Any]) -> List[str]:
    corrected = record.get('ref_authors_correct')
    if isinstance(corrected, (list, tuple)):
        names: Iterable[Any] = corrected
    elif _clean(corrected):
        names = str(corrected).split(', ')
    elif isinstance(original.get('authors'), (list, tuple)):
        names = original['authors']
    else:
        names = str(record.get('ref_authors_cited') or '').split(', ')
    out = []
    for name in names:
        if isinstance(name, dict):
            name = name.get('name', '')
        name = _clean(name)
        if name and not _ET_AL.match(name):
            out.append(name)
    return out


def _arxiv_id(record: Dict[str, Any], original: Dict[str, Any]) -> str:
    """Corrected arXiv id if the verifier supplied one, else the cited one."""
    explicit_ids = (record.get('ref_arxiv_correct'), original.get('arxiv_id'))
    urls = (record.get('ref_url_correct'), record.get('ref_verified_url'))
    candidates = [_clean(value) for value in explicit_ids]
    candidates += [text for text in map(_clean, urls) if 'arxiv.org' in text.lower()]
    for text in candidates:
        match = _ARXIV_ID.search(text)
        if match:
            return match.group(1)
    return ''


def _ris_type(venue: str, arxiv_id: str) -> str:
    venue = venue.lower()
    if arxiv_id or 'arxiv' in venue:
        return 'GEN'
    if 'proceedings' in venue or 'workshop' in venue or 'conference' in venue:
        return 'CPAPER'
    if 'thesis' in venue or 'dissertation' in venue:
        return 'THES'
    if 'book' in venue:
        return 'BOOK'
    return 'JOUR'


def record_to_ris(record: Dict[str, Any], index: int = 0) -> Optional[str]:
    """Render one report record as an RIS entry, or None if not exportable."""
    if not is_exportable_record(record):
        return None
    original = record.get('original_reference')
    if not isinstance(original, dict):
        original = {}

    title = _clean(record.get('ref_title_correct')) or _clean(record.get('ref_title'))
    year = _clean(record.get('ref_year_correct')) or _clean(record.get('ref_year_cited'))
    venue = (_clean(record.get('ref_venue_correct')) or _clean(original.get('venue'))
             or _clean(original.get('journal')))
    doi = _clean(record.get('ref_doi_correct')) or _clean(original.get('doi'))
    doi = normalize_doi(doi) if doi else ''
    arxiv_id = _arxiv_id(record, original)

    if doi:
        url = f'https://doi.org/{doi}'
    elif arxiv_id:
        url = f'https://arxiv.org/abs/{arxiv_id}'
    else:
        url = (_clean(record.get('ref_url_correct')) or _clean(record.get('ref_verified_url'))
               or _clean(record.get('ref_url_cited')))

    ris_type = _ris_type(venue, arxiv_id)
    lines = [f'TY  - {ris_type}']
    if title:
        lines.append(f'TI  - {title}')
    for author in _authors(record, original):
        lines.append(f'AU  - {author}')
    if year and year.lower() not in ('none', 'n.d.', '0'):
        lines.append(f'PY  - {year}')
    if venue:
        lines.append(f"{'JO' if ris_type == 'JOUR' else 'T2'}  - {venue}")
    if doi:
        lines.append(f'DO  - {doi}')
    if arxiv_id:
        lines.append(f'AN  - arXiv:{arxiv_id}')
    if url:
        lines.append(f'UR  - {url}')
    lines.append(f'ID  - ref-{index + 1}')
    lines.append('ER  - ')
    return '\n'.join(lines)


def records_to_ris(records: Iterable[Dict[str, Any]]) -> str:
    """Render all exportable report records as one RIS document."""
    entries = []
    for record in records or []:
        entry = record_to_ris(record, len(entries))
        if entry:
            entries.append(entry)
    return ('\n\n'.join(entries) + '\n') if entries else ''
