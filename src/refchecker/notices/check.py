"""Attach notices to a reference list. Pure assembly; the lookups are in :mod:`.sources`.

Rules that keep this from accusing anyone wrongly:

* A notice is reported only when a source holds one. Nothing is inferred.
* "No notice found" needs an answer. When Crossref did not answer, the result
  is ``unknown``, never clean.
* When the record of the cited DOI has another title than the citation, its
  notices are shown under ``title_differs`` and are not counted. Without a
  notice the result is ``unknown``: that record says nothing about the cited work.
* A notice never changes the verification status of the reference.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, Iterable, List, Optional

from refchecker.utils.doi_utils import normalize_doi as _normalize_doi

from . import sources
from .sources import arxiv_id

STATUS_RETRACTED = 'retracted'
STATUS_WITHDRAWN = 'withdrawn'
STATUS_CONCERN = 'concern'
STATUS_CORRECTED = 'corrected'
STATUS_TITLE_DIFFERS = 'title_differs'
STATUS_CLEAN = 'clean'
STATUS_UNKNOWN = 'unknown'
STATUS_NO_ID = 'no_doi'

# Crossref update types, most serious first. New versions and editions are not
# notices about a problem and are left out. Publishers also deposit misspelled
# or differently punctuated types, so the type is normalised before the lookup.
_KINDS = {
    'retraction': (STATUS_RETRACTED, 'Retraction'),
    'partial_retraction': (STATUS_RETRACTED, 'Partial retraction'),
    'withdrawal': (STATUS_WITHDRAWN, 'Withdrawal'),
    'removal': (STATUS_WITHDRAWN, 'Removal'),
    'expression_of_concern': (STATUS_CONCERN, 'Expression of concern'),
    'correction': (STATUS_CORRECTED, 'Correction'),
    'corrigendum': (STATUS_CORRECTED, 'Corrigendum'),
    'erratum': (STATUS_CORRECTED, 'Erratum'),
    'addendum': (STATUS_CORRECTED, 'Addendum'),
    'clarification': (STATUS_CORRECTED, 'Clarification'),
    'reinstatement': ('', 'Reinstatement'),
}
_RANK = [STATUS_RETRACTED, STATUS_WITHDRAWN, STATUS_CONCERN, STATUS_CORRECTED]
_SOURCE_NAMES = {'publisher': 'Crossref (publisher)', 'retraction-watch': 'Crossref (Retraction Watch)'}

_TITLE_MARK = re.compile(
    r'^\W*(?P<kind>(?i:retracted|withdrawn)|REMOVED)\b(?i:\s+(?:article|chapter|paper))?\s*[:\]]\s*')
_TITLE_TAIL = re.compile(r'\s*[\[(](?:retracted|withdrawn)(?:\s+article)?[\])]\s*$', re.IGNORECASE)
_ACKNOWLEDGED = re.compile(r'\b(?:retracted|retraction|withdrawn|withdrawal)\b', re.IGNORECASE)
# "This paper has been withdrawn by the authors", as arXiv shows it. It must open the
# abstract or a sentence of the comments, so that a paper *about* a withdrawal is not taken for one.
_WITHDRAWN_REMARK = (r'(?:(?:this|the|our)\s+)?(?:arxiv\s+)?(?:paper|article|submission|manuscript|preprint|work)\s+(?:has\s+been|is|was)\s+'
                     r'(?:temporarily\s+)?withdrawn\b(?!\s+from\s+(?!arxiv))')   # "withdrawn from a conference" is not
_WITHDRAWN_ABSTRACT = re.compile(rf'^\W*(?:{_WITHDRAWN_REMARK}|withdrawn\s*(?:[.:;]|$|by\b))', re.IGNORECASE)
_WITHDRAWN_COMMENT = re.compile(rf'(?:^\W*|[.;:]\s+)(?:{_WITHDRAWN_REMARK}|withdrawn\s*(?:[.:;]|$|by\b))', re.IGNORECASE)
# "Comment on: Widget repair" is not the work "Widget repair".
_ABOUT_A_WORK = re.compile(r'^\W*(?:comments?|commentary|reply|response|re|letter|correspondence|erratum|corrigendum|correction)\b'
                           r'(?:\s+(?:to|on|from|about|by)\b|\s*:)', re.IGNORECASE)
_PREPRINT_VENUE = re.compile(
    r'\b(?:arxiv|biorxiv|medrxiv|chemrxiv|psyarxiv|socarxiv|ssrn|research\s*square|preprints?(?:\.org)?|corr|osf|'
    r'cold\s+spring\s+harbor\s+laboratory)\b', re.IGNORECASE)
#: Below this the record is treated as another work.
MIN_TITLE_SIMILARITY = 0.6


def normalize_doi(raw: Any) -> Optional[str]:
    """The DOI in *raw* (a DOI, a doi.org address, ``doi:...``), or None."""
    text = str(raw or '').strip().lower()
    start = text.find('10.')
    doi = _normalize_doi(text[start:]) if start >= 0 else ''
    return doi if re.match(r'10\.\d{4,9}/.', doi) else None


def _matched_doi(ref: Dict[str, Any]) -> Optional[str]:
    """The DOI of the work the reference was verified against."""
    if ref.get('verified_doi'):
        return normalize_doi(ref['verified_doi'])
    for link in ref.get('authoritative_urls') or []:
        if isinstance(link, dict) and link.get('type') == 'doi':
            return normalize_doi(link.get('url'))
    return None


def _arxiv_of(ref: Dict[str, Any]) -> str:
    """The arXiv id a reference carries or was matched to."""
    links = [link.get('url') for link in ref.get('authoritative_urls') or [] if isinstance(link, dict) and link.get('type') == 'arxiv']
    return next(filter(None, map(arxiv_id, (ref.get('arxiv_id'), ref.get('doi'), ref.get('cited_url'), ref.get('url'), *links))), '')


def _identify(ref: Dict[str, Any]) -> Dict[str, Any]:
    """Which record to ask for: ``doi`` or ``arxiv_id``, the printed DOI when the match has another, and the
    journal DOI already known for a cited preprint."""
    original = ref.get('original_reference') if isinstance(ref.get('original_reference'), dict) else {}
    matched = _matched_doi(ref)
    cited = normalize_doi(original.get('doi') if original else ref.get('doi')) or None
    # arXiv registers its DOIs at DataCite, so the arXiv record is asked instead.
    journal = next((doi for doi in (matched, cited, normalize_doi(ref.get('doi'))) if doi and not arxiv_id(doi)), None)
    arxiv = _arxiv_of(ref)
    if arxiv and _cites_preprint(ref):
        cites_arxiv = any(map(arxiv_id, (original.get('doi'), original.get('url'), ref.get('doi'), ref.get('cited_url')))) \
            or bool(_PREPRINT_VENUE.search(_first(ref.get('venue') or ref.get('journal'))))
        cites_journal = bool(original and cited and not arxiv_id(cited))
        if not journal or (cites_arxiv and not cites_journal):
            return {'doi': None, 'arxiv_id': arxiv, 'known_journal_doi': journal, 'other_doi': None}
    other = cited if cited and cited != journal and not arxiv_id(cited) else None
    return {'doi': journal, 'arxiv_id': None if journal else arxiv or None, 'known_journal_doi': None, 'other_doi': other}


def _first(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    return ' '.join(str(value or '').split())


def _clean_title(title: str) -> str:
    return _TITLE_TAIL.sub('', _TITLE_MARK.sub('', title))


def _same_title(cited: str, *records: Optional[str]) -> bool:
    """True unless a record title is known and none resembles the cited one."""
    from refchecker.utils.text_utils import calculate_title_similarity
    titles = [_clean_title(title) for title in records if title]
    cited = _clean_title(cited or '')
    if not cited or not titles:
        return True
    titles = [title for title in titles if bool(_ABOUT_A_WORK.match(title)) == bool(_ABOUT_A_WORK.match(cited))]
    plain = lambda text: re.sub(r'[\W_]+', ' ', text.lower()).strip()  # noqa: E731
    for title in titles:
        short, long = sorted((plain(cited), plain(title)), key=len)
        # A subtitle left out, on either side, also with a typing error in the rest.
        if len(short.split()) >= 4 and (short in long or SequenceMatcher(None, short, long[:len(short)]).ratio() >= 0.92):
            return True
        if calculate_title_similarity(cited, title) >= MIN_TITLE_SIMILARITY:
            return True
    return False


def _says_so(title: str, texts: Iterable[Any]) -> bool:
    """True when the reference names the notice. "Brain retraction injury" in the title does not."""
    if _clean_title(title) != title:
        return True
    words = r'\W+'.join(map(re.escape, re.findall(r'\w+', title)))
    texts = [re.sub(words, ' ', str(text or ''), flags=re.IGNORECASE) if words else str(text or '') for text in texts]
    return any(_ACKNOWLEDGED.search(text) for text in texts)


def _seriousness(item: Dict[str, Any]) -> int:
    order = [*_RANK, STATUS_TITLE_DIFFERS]
    return order.index(item['status']) if item['status'] in order else len(order)


def _date(update: Dict[str, Any]) -> str:
    parts = ((update.get('updated') or {}).get('date-parts') or [[]])[0] or []
    return '-'.join(f'{int(part):02d}' for part in parts if part)


def _crossref_notices(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The notices on a Crossref record, one per kind and notice DOI, oldest first."""
    found: Dict[Any, Dict[str, Any]] = {}
    for update in record.get('updated-by') or []:
        kind = re.sub(r'[\s-]+', '_', str(update.get('type') or '').strip().lower())
        if kind not in _KINDS:
            continue
        doi = normalize_doi(update.get('DOI')) or ''
        source = _SOURCE_NAMES.get(str(update.get('source')), 'Crossref')
        notice = {'kind': kind, 'label': _KINDS[kind][1], 'date': _date(update), 'doi': doi,
                  'url': f'https://doi.org/{doi}' if doi else '', 'sources': [source]}
        known = found.setdefault((kind, doi), notice)
        if known is not notice:
            known['sources'] = list(dict.fromkeys(known['sources'] + notice['sources']))
            known['date'] = min(filter(None, (known['date'], notice['date'])), default='')
    notices = sorted(found.values(), key=lambda item: item['date'])
    title = _first(record.get('title'))
    mark = _TITLE_MARK.match(title)
    if mark and not any(_KINDS[item['kind']][0] in (STATUS_RETRACTED, STATUS_WITHDRAWN) for item in notices):
        kind = {'retracted': 'retraction', 'withdrawn': 'withdrawal', 'removed': 'removal'}[mark.group('kind').lower()]
        notices.append({'kind': kind, 'label': _KINDS[kind][1], 'date': '', 'doi': '', 'url': '', 'sources': ['Crossref (title of the record)']})
    return notices


def _status(notices: Iterable[Dict[str, Any]]) -> str:
    """The most serious standing notice. A reinstatement cancels what came before it."""
    notices = list(notices)
    reinstated = max((item['date'] for item in notices if item['kind'] == 'reinstatement'), default='')
    standing = {_KINDS[item['kind']][0] for item in notices
                if not (reinstated and _KINDS[item['kind']][0] in (STATUS_RETRACTED, STATUS_WITHDRAWN, STATUS_CONCERN)
                        and item['date'] <= reinstated)}
    return next((status for status in _RANK if status in standing), STATUS_CLEAN)


def _published_doi(record: Dict[str, Any]) -> str:
    """The journal DOI a preprint record names (Crossref ``is-preprint-of``)."""
    for target in (record.get('relation') or {}).get('is-preprint-of') or []:
        doi = normalize_doi(target.get('id')) if isinstance(target, dict) else None
        if doi:
            return doi
    return ''


def _is_preprint(record: Dict[str, Any]) -> bool:
    return record.get('type') == 'posted-content'


def _cites_preprint(ref: Dict[str, Any]) -> bool:
    """True when the citation names no journal, conference or publisher."""
    venue = _first(ref.get('venue') or ref.get('journal'))
    return not venue or bool(_PREPRINT_VENUE.search(venue))


class Lookups:
    """The three lookups, replaceable in tests."""

    def __init__(self, crossref: Optional[Callable] = None, openalex: Optional[Callable] = None, arxiv: Optional[Callable] = None):
        self.crossref = crossref or sources.crossref_records
        self.openalex = openalex or sources.openalex_retractions
        self.arxiv = arxiv or sources.arxiv_records


def _empty() -> Any:
    from refchecker.utils.doi_batch import BatchResult
    return BatchResult({}, [], {})


def check_notices(references: Any, lookups: Optional[Lookups] = None) -> Dict[str, Any]:
    """Look up every reference that has a DOI or an arXiv id."""
    lookups = lookups or Lookups()
    items: List[Dict[str, Any]] = []
    refs: List[Dict[str, Any]] = []
    for position, ref in enumerate(references if isinstance(references, list) else []):
        if not isinstance(ref, dict):
            continue
        refs.append(ref)
        items.append({
            'index': ref.get('index') or ref.get('ref_num') or position + 1, 'title': ref.get('title') or '',
            **_identify(ref), 'status': STATUS_NO_ID, 'notices': [], 'record_title': '', 'acknowledged': False, 'published': None,
        })

    dois = list(dict.fromkeys(doi for item in items for doi in (item['doi'], item['other_doi']) if doi))
    arxiv_ids = list(dict.fromkeys(item['arxiv_id'] for item in items if item['arxiv_id']))
    crossref = lookups.crossref(dois) if dois else _empty()
    openalex = lookups.openalex(dois) if dois else _empty()
    arxiv = lookups.arxiv(arxiv_ids) if arxiv_ids else _empty()

    for item, ref in zip(items, refs):
        journal_doi, other_doi = item.pop('known_journal_doi'), item.pop('other_doi')
        if item['doi']:
            _apply_doi(item, crossref, openalex)
            if other_doi:
                # A notice on the printed DOI must not be hidden by a clean match.
                printed = {**item, 'doi': other_doi}
                _apply_doi(printed, crossref, openalex)
                if printed['notices'] and _seriousness(printed) < _seriousness(item):
                    item.update(printed)
        elif item['arxiv_id']:
            _apply_arxiv(item, arxiv)
            if journal_doi and not (item['published'] or {}).get('doi'):
                item['published'] = {'doi': journal_doi, 'source': 'the matched record'}
        if item['notices']:
            original = ref.get('original_reference') if isinstance(ref.get('original_reference'), dict) else {}
            item['acknowledged'] = _says_so(ref.get('title') or '', (ref.get('raw_text'), original.get('raw_text'), original.get('note')))
        if item['published'] and not _cites_preprint(ref):
            item['published'] = None

    _describe_published(items, lookups)
    counts = {status: sum(1 for item in items if item['status'] == status)
              for status in (*_RANK, STATUS_TITLE_DIFFERS, STATUS_CLEAN, STATUS_UNKNOWN, STATUS_NO_ID)}
    return {
        'checked': len(items), 'with_doi': len(dois), 'looked_up': sum(1 for item in items if item['doi'] or item['arxiv_id']),
        'retracted': counts[STATUS_RETRACTED], 'counts': counts,
        'published_versions': sum(1 for item in items if item['published']),
        'lookup_failed': sum(1 for item in items if item.get('lookup_failed')),
        'results': items, 'source': 'crossref, openalex, arxiv',
    }


def attach_notices(references: List[Dict[str, Any]], result: Dict[str, Any]) -> None:
    """Keep the outcome on each reference as ``retraction``, for the citation check.

    ``retracted`` is None when nothing answered: "not checked" is not "not retracted".
    """
    for ref, item in zip((ref for ref in references if isinstance(ref, dict)), result['results']):
        status = item['status']
        known = status not in (STATUS_UNKNOWN, STATUS_NO_ID, STATUS_TITLE_DIFFERS)
        ref['retraction'] = {'status': status, 'retracted': status in (STATUS_RETRACTED, STATUS_WITHDRAWN) if known else None}


def _apply_doi(item: Dict[str, Any], crossref: Any, openalex: Any) -> None:
    doi = item['doi']
    record, work = crossref.found.get(doi), openalex.found.get(doi)
    item['record_title'] = _first((record or {}).get('title')) or _first((work or {}).get('display_name'))
    notices = _crossref_notices(record) if record else []
    if work and work.get('is_retracted') and _status(notices) not in (STATUS_RETRACTED, STATUS_WITHDRAWN) \
            and not any(notice['kind'] == 'reinstatement' for notice in notices):
        notices.append({'kind': 'retraction', 'label': 'Retraction', 'date': '', 'doi': '', 'url': '', 'sources': ['OpenAlex']})
    item['notices'] = notices
    failed = {name: result.failed[doi] for name, result in (('Crossref', crossref), ('OpenAlex', openalex)) if doi in result.failed}
    if failed:
        item['lookup_failed'] = ', '.join(f'{name}: {reason}' for name, reason in failed.items())
    titles = (_first((record or {}).get('title')), _first((record or {}).get('original-title')), _first((work or {}).get('display_name')))
    if notices:
        item['status'] = _status(notices) if _same_title(item['title'], *titles) else STATUS_TITLE_DIFFERS
    elif 'Crossref' in failed or not (record or work) or not _same_title(item['title'], *titles):
        # OpenAlex holds retractions only, so alone it cannot clear a work, and
        # the record of another work does not clear the cited one.
        item['status'] = STATUS_UNKNOWN
    else:
        item['status'] = STATUS_CLEAN
    if record and _is_preprint(record) and _published_doi(record):
        item['published'] = {'doi': _published_doi(record), 'source': 'Crossref'}


def _apply_arxiv(item: Dict[str, Any], arxiv: Any) -> None:
    value = item['arxiv_id']
    if value in arxiv.failed:
        item['lookup_failed'] = f'arXiv: {arxiv.failed[value]}'
    record = arxiv.found.get(value)
    if not record:
        item['status'] = STATUS_UNKNOWN
        return
    item['record_title'] = record.get('title') or ''
    if _WITHDRAWN_COMMENT.search(record.get('comment') or '') or _WITHDRAWN_ABSTRACT.search(record.get('summary') or ''):
        item['notices'] = [{'kind': 'withdrawal', 'label': 'Withdrawal', 'date': record.get('updated') or '', 'doi': '',
                            'url': f'https://arxiv.org/abs/{value}', 'sources': ['arXiv']}]
    item['status'] = _status(item['notices'])
    if item['notices'] and not _same_title(item['title'], item['record_title']):
        item['status'] = STATUS_TITLE_DIFFERS
    doi = normalize_doi(record.get('doi'))
    if (doi and not arxiv_id(doi)) or record.get('journal_ref'):
        item['published'] = {'doi': '' if not doi or arxiv_id(doi) else doi, 'journal_ref': record.get('journal_ref') or '', 'source': 'arXiv'}


def _describe_published(items: List[Dict[str, Any]], lookups: Lookups) -> None:
    """Title, journal, year and notices of the journal versions."""
    wanted = list(dict.fromkeys(item['published']['doi'] for item in items if item['published'] and item['published']['doi']))
    found = lookups.crossref(wanted).found if wanted else {}
    for item in items:
        published = item['published']
        if not published:
            continue
        record = found.get(published['doi']) or {}
        year = ((record.get('issued') or {}).get('date-parts') or [[None]])[0]
        published.update({
            'title': _first(record.get('title')), 'venue': _first(record.get('container-title')), 'year': (year or [None])[0],
            'url': f"https://doi.org/{published['doi']}" if published['doi'] else '',
            'notices': _crossref_notices(record) if record else [],
        })
        published['status'] = _status(published['notices']) if record else STATUS_UNKNOWN


# ---------------------------------------------------------------------------
# Wording, shared by every surface that prints text
# ---------------------------------------------------------------------------

def notice_text(notice: Dict[str, Any]) -> str:
    date = f" {notice['date']}" if notice.get('date') else ''
    where = f" {notice['url']}" if notice.get('url') else ''
    return f"{notice['label']}{date}{where} [{', '.join(notice['sources'])}]"


def published_text(published: Dict[str, Any]) -> str:
    place = ', '.join(str(value) for value in (published.get('venue'), published.get('year')) if value) or published.get('journal_ref') or ''
    text = ' '.join(value for value in (place, published.get('url')) if value)
    status = published.get('status')
    if status in (STATUS_RETRACTED, STATUS_WITHDRAWN, STATUS_CONCERN):
        text += ' (that version: ' + '; '.join(notice_text(item) for item in published['notices']) + ')'
    return text


_HEADINGS = (
    (STATUS_RETRACTED, 'Retracted, in full or in part'), (STATUS_WITHDRAWN, 'Withdrawn or removed'), (STATUS_CONCERN, 'Expression of concern'),
    (STATUS_CORRECTED, 'Corrected'), (STATUS_TITLE_DIFFERS, 'Notice on a DOI whose record has a different title: check the DOI'),
)


def summary_lines(result: Dict[str, Any]) -> List[str]:
    """The result as plain text lines."""
    counts, items = result['counts'], result['results']
    lines = [f"Notices: {counts[STATUS_RETRACTED]} retracted, {counts[STATUS_WITHDRAWN]} withdrawn, {counts[STATUS_CONCERN]} with an "
             f"expression of concern, {counts[STATUS_CORRECTED]} corrected; {result['looked_up']} of {result['checked']} references "
             'have a DOI or arXiv id to look up']
    for status, heading in _HEADINGS:
        chosen = [item for item in items if item['status'] == status]
        if chosen:
            lines.append(f'  {heading}')
        for item in chosen:
            said = ' (the reference already says so)' if item['acknowledged'] and status in (STATUS_RETRACTED, STATUS_WITHDRAWN) else ''
            lines.append(f"    [{item['index']}] {item['title'] or item['doi'] or item['arxiv_id']}{said}")
            if status == STATUS_TITLE_DIFFERS:
                lines.append(f"        record of {item['doi'] or 'arXiv ' + str(item['arxiv_id'])}: {item['record_title']}")
            lines += [f'        {notice_text(notice)}' for notice in item['notices']]
    published = [item for item in items if item['published']]
    if published:
        lines.append('  Cited as a preprint, published since')
        lines += [f"    [{item['index']}] {item['title']}: {published_text(item['published'])}" for item in published]
    if counts[STATUS_UNKNOWN]:
        lines.append(f"  {counts[STATUS_UNKNOWN]} could not be checked ({result['lookup_failed']} lookups got no answer, the others have no record under this title)")
    lines.append('  "No notice found" does not prove that a work was never corrected or retracted. Read the notice before you act.')
    return lines
