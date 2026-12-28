"""What kind of "not found" a reference is.

Two kinds need separating from "every source was asked and none has it":

``not_a_public_work``
    The citation names something with no public record: a personal
    communication, unpublished data, data on file, an approval letter. It is
    recognised before any lookup, no source is asked and it is not flagged.
``not_indexed_expected``
    Every source answered and none had the work, but the citation has a
    feature of works these sources often do not hold: a language marker, a
    publisher and city, or a report number. It describes an unmatched
    reference; it is no evidence that the work exists. A fabricated citation
    can carry the same feature, so it stays a candidate for review.

``unparsed_reference`` marks a citation without a readable title or
identifier: there was nothing to search for.

Pure functions, shared by every path. The sentences are written here so the
CLI, reports, exports and the web UI show the same text.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

KIND_NOT_PUBLIC = 'not_a_public_work'
KIND_NOT_INDEXED = 'not_indexed_expected'
KIND_UNPARSED = 'unparsed_reference'
#: Kinds no source was asked about.
NOTHING_SEARCHED_KINDS = frozenset({KIND_NOT_PUBLIC, KIND_UNPARSED})

UNPARSED_SENTENCE = ('Could not check: no title could be read from this citation. '
                     'Compare it with the original text.')


UNREAD_SENTENCE = ('Could not check: this citation could not be read into fields (authors, title, journal), '
                   'so it was looked up only as a whole. Check it by hand.')


class Cue(NamedTuple):
    #: ``personal_communication``, ``language_marker``, ...
    code: str
    #: The words in the citation that gave it.
    text: str


#: What the BibTeX parser stores as the citation text: "@misc{key, ...}".
_BIBTEX_STUB_RE = re.compile(r'@\w+\{[^{}]*, \.\.\.\}')


def _raw(reference: Dict[str, Any]) -> str:
    raw = str(reference.get('raw_text') or '')
    if raw.strip() and not _BIBTEX_STUB_RE.fullmatch(raw.strip()):
        return re.sub(r'\s+', ' ', raw).strip()
    parts = (reference.get('title'), reference.get('venue') or reference.get('journal'), reference.get('publisher'),
             reference.get('citation_note'), reference.get('year'))
    return '. '.join(str(part).strip() for part in parts if part)


_IDENTIFIER_RE = re.compile(
    r'\b10\.\d{4,9}/\S|https?://|\bwww\.|\bPMID\b|\bPMC\d{4,}|\barXiv\b', re.IGNORECASE)
_LOCATOR_RE = re.compile(
    r'\b(?:19|20)\d{2}[a-z]?(?:\s+[A-Z][a-z]{2,8}(?:\s+\d{1,2})?)?\s*;\s*\d|\b\d{1,4}\s*(?:\([^)]{1,20}\))?\s*:\s*[A-Za-z]?\d{1,6}\b')


def has_public_identifier(reference: Dict[str, Any]) -> bool:
    """True when the citation carries something that can be looked up directly."""
    if any(reference.get(key) for key in ('doi', 'pmid', 'pmcid', 'arxiv_id', 'isbn', 'openalex_id')):
        return True
    # BibTeX's howpublished = {Personal communication} lands in ``url``.
    if any(re.search(r'\w\.\w|://', str(reference.get(key) or '')) for key in ('url', 'cited_url')):
        return True
    return bool(_IDENTIFIER_RE.search(_raw(reference)))


def _has_journal_locator(reference: Dict[str, Any]) -> bool:
    if reference.get('cited_volume') or reference.get('cited_first_page') or reference.get('volume'):
        return True
    from refchecker.core.locator_check import cited_locator
    _venue, volume, page = cited_locator(reference)
    return bool(volume or page or _LOCATOR_RE.search(_raw(reference)))


# ---------------------------------------------------------------------------
# Not a public work
# ---------------------------------------------------------------------------

# "with Dr B Alder", "from Example Medical": a name follows, not a topic.
_NAMED = r"(?:\s+(?:with|from|to|by|at)\s+(?:the\s+)?[A-Z][\w.'\u2019&-]*(?:\s+(?:of|and|the|&|[A-Z][\w.'\u2019&-]*)){0,7})?"
_WHEN = r'(?:\s+\(?(?:[A-Z][a-z]{2,8}\.?\s+)?(?:\d{1,2}\s+)?(?:[A-Z][a-z]{2,8}\s+)?(?:19|20)\d{2}\)?)?'
_NOT_PUBLIC_MARKERS = (
    ('personal_communication', r'(?i:(?:(?:written|oral|verbal)\s+)?personal\s+communications?)' + _NAMED),
    ('unpublished_data', r"(?i:(?:(?:our|authors?['\u2019]?s?|own)\s+)?unpublished\s+(?:data|results?|observations?|manuscript))" + _NAMED),
    ('data_on_file', r'(?i:data\s+on\s+file)' + _NAMED),
    ('approval_letter', r"(?:[A-Z0-9][\w()./'\u2019-]*\s+){0,5}(?i:approval|clearance)\s+(?i:letters?)(?:(?:\s+(?:for|to|from|of)|:)\s+.{1,80})?"),
)
_NOT_PUBLIC_RES = tuple(
    (code, re.compile(r'(?:[Ii]n\s+|[Ss]ee\s+)?(?P<words>' + pattern + ')' + _WHEN))
    for code, pattern in _NOT_PUBLIC_MARKERS
)
_APPROVAL_LOWER_RE = re.compile(r'(?:approval|clearance)\s+letters?', re.IGNORECASE)
_JOURNAL_NAME_RE = re.compile(r'\bJ\b|\b(?:journal|annals|archives|proceedings|transactions|review)\b', re.IGNORECASE)


def _segments(text: str) -> List[str]:
    """The citation cut at sentence ends, commas, semicolons and brackets."""
    pieces = re.split(r'\.\s+|[;,\[\]]\s*|\s*[()]\s*', text)
    whole = re.split(r'\.\s+|[;\[\]]\s*', text)
    return list(dict.fromkeys(piece.strip(' .,;:"\u201c\u201d*') for piece in pieces + whole if piece.strip(' .,;:')))


def _names_a_journal(reference: Dict[str, Any]) -> bool:
    """True when the citation gives a title of its own and a journal it stands in."""
    venue = str(reference.get('venue') or reference.get('journal') or '').strip(' .')
    title = str(reference.get('title') or '').strip(' .')
    if not venue or not title or any(
            pattern.fullmatch(text) for text in (venue, title) for _code, pattern in _NOT_PUBLIC_RES):
        return False
    if _JOURNAL_NAME_RE.search(venue):
        return True
    from refchecker.utils.nlm_journals import journal_ids
    return bool(journal_ids(venue))


def not_public_cue(reference: Dict[str, Any]) -> Optional[Cue]:
    """The words that say the citation describes no public work, or None.

    The marker must be the source, not the topic: it is a segment of its own,
    a parenthetical or the venue, and the citation holds no DOI, PMID, arXiv
    id, URL or journal volume and page. A title in a journal is searched for
    whatever the citation says about its data, so that adding "(unpublished
    data)" does not take a citation out of the check.
    """
    if has_public_identifier(reference) or _has_journal_locator(reference) or _names_a_journal(reference):
        return None
    return not_public_marker(reference)


def not_public_marker(reference: Dict[str, Any]) -> Optional[Cue]:
    """The words "unpublished data", "data on file", ... standing on their own in the citation."""
    venue = str(reference.get('venue') or reference.get('journal') or '')
    title = str(reference.get('title') or '')
    for segment in _segments(_raw(reference)) + [venue.strip(' .'), title.strip(' .')]:
        if not segment or len(segment) > 200:
            continue
        for code, pattern in _NOT_PUBLIC_RES:
            match = pattern.fullmatch(segment)
            if not match:
                continue
            words = match.group('words')
            if words.lower() == title.lower().strip(' .') and _JOURNAL_NAME_RE.search(venue):
                continue  # an article that has the phrase as its title
            if code == 'approval_letter':
                words = _APPROVAL_LOWER_RE.search(words).group(0)
            else:
                words = re.sub(r'\s+(?:with|from|to|by|at)\s.*$', '', words)
            return Cue(code, words)
    return None


def not_public_sentence(cue: Cue) -> str:
    return (f'Not a public work: the citation says \u201c{cue.text}\u201d, so there is no public record to find. '
            'It was not searched for and is not flagged.')


# ---------------------------------------------------------------------------
# Not found, and often not indexed
# ---------------------------------------------------------------------------

_LANGUAGES = (
    'Arabic', 'Bulgarian', 'Chinese', 'Croatian', 'Czech', 'Danish', 'Dutch', 'Estonian', 'Farsi', 'Finnish', 'French',
    'German', 'Greek', 'Hebrew', 'Hungarian', 'Icelandic', 'Indonesian', 'Italian', 'Japanese', 'Korean', 'Latvian',
    'Lithuanian', 'Norwegian', 'Persian', 'Polish', 'Portuguese', 'Romanian', 'Russian', 'Serbian', 'Slovak',
    'Slovenian', 'Spanish', 'Swedish', 'Thai', 'Turkish', 'Ukrainian', 'Vietnamese',
)
_LANGUAGE = '(?:' + '|'.join(_LANGUAGES) + ')'
_LANGUAGE_TAIL = r'(?:\s*(?:[,;]|with|and)\s*[^\])]{0,60})?'
_LANGUAGE_RES = (
    # "[in German]", "[Article in French]"
    re.compile(rf'[\[(]\s*(?:(?:article|text|paper)\s+)?in\s+{_LANGUAGE}{_LANGUAGE_TAIL}\s*[\])]', re.IGNORECASE),
    # "(Japanese)", "[Japanese, English abstract]" where the title ends, not inside it
    re.compile(rf'[\[(]\s*{_LANGUAGE}{_LANGUAGE_TAIL}\s*[\])](?=\s*(?:[.,;:]|$))', re.IGNORECASE),
    # "... 2015;10(2):100-5. Japanese."
    re.compile(rf'(?<=[.;:\d\])]\s)(?:In\s+)?{_LANGUAGE}\s*\.?\s*(?=$|(?:doi|PMID|https?)\b)'),
)
_LANGUAGE_NOTE_RE = re.compile(rf'(?:(?:(?:article|text|paper)\s+)?in\s+)?{_LANGUAGE}{_LANGUAGE_TAIL}', re.IGNORECASE)
_NON_LATIN_RE = re.compile(r'[\u0370-\u03ff\u0400-\u052f\u0590-\u06ff\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]')

_CITY = r"[A-Z][A-Za-z\u00c0-\u024f.'\u2019-]+(?:\s[A-Z][A-Za-z\u00c0-\u024f.'\u2019-]+){0,2}(?:,\s*[A-Z][A-Za-z.]{1,12})?"
_PUBLISHER_WORD = (
    r'(?:Press|Publishers?|Publishing|Publications|Verlag|Books|Saunders|Mosby|Elsevier|Springer|Wiley|Thieme|Lippincott|'
    r'Wilkins|Raven|Livingstone|Karger|Blackwell|McGraw[- ]Hill|Butterworths?|Arnold|Editions?|Editorial|Shuppan|Shoin)'
)
_PUBLISHER_RES = (
    # "Berlin: Example Verlag; 2014"
    re.compile(rf'(?:^|[.;)\]]\s+)(?P<city>{_CITY})\s*:\s*(?P<publisher>[A-Z][^;:.]{{1,60}}?)\s*;\s*(?:19|20)\d{{2}}\b'),
    # "Berlin: Springer, 2014", "Berlin: Springer"
    re.compile(rf"(?:^|[.;)\]]\s+)(?P<city>{_CITY})\s*:\s*(?P<publisher>(?:[A-Z][\w&'\u2019-]*\s+(?:(?:and|&)\s+)?){{0,4}}{_PUBLISHER_WORD})\b"),
)
_REPORT_RES = (
    re.compile(r'\b(?:Technical\s+Report|Tech\.?\s+Rep\.?|Research\s+Report|Report|Publication|Publ\.?|Document|Working\s+Paper|'
               r'Bulletin|Circular)\s+(?:No\.?|Nr\.?|Number|#)\s*(?P<number>[A-Z0-9][\w./-]*\d[\w./-]*|\d+)', re.IGNORECASE),
    re.compile(r'\b(?P<number>TR-\d[\w-]*|[A-Z]{2,6}/[A-Z]{2,8}/\d{2,4}(?:\.\d+)?)\b'),
)


def language_marker(reference: Dict[str, Any]) -> str:
    """The language note in the citation ("Japanese.", "[in German]"), or ''.

    A language name inside a title ("Japanese encephalitis in ...") is not one.
    """
    note = str(reference.get('citation_note') or '')  # BibTeX: note = {in German}
    for part in re.split(r'[.;]\s*', note):
        if _LANGUAGE_NOTE_RE.fullmatch(part.strip(' ()[]')):
            return part.strip()
    raw = _raw(reference)
    for pattern in _LANGUAGE_RES:
        match = pattern.search(raw)
        if match:
            return match.group(0).strip(' .')
    return ''


def is_non_latin(text: Any) -> bool:
    """True when a text is mostly written in a non-Latin script."""
    letters = [char for char in str(text or '') if char.isalpha()]
    return len(letters) >= 4 and len(_NON_LATIN_RE.findall(''.join(letters))) >= 0.5 * len(letters)


def indexing_cues(reference: Dict[str, Any]) -> List[Cue]:
    """Features of works that bibliographic indexes often do not hold.

    None for a citation with a DOI, PMID or arXiv id: such a work is
    registered, so its absence is not expected.
    """
    raw = _raw(reference)
    if any(reference.get(key) for key in ('doi', 'pmid', 'pmcid', 'arxiv_id')) or \
            re.search(r'\b10\.\d{4,9}/\S|\bPMID\b|\barXiv\b', raw, re.IGNORECASE):
        return []
    cues: List[Cue] = []
    marker = language_marker(reference)
    if marker:
        cues.append(Cue('language_marker', marker))
    elif is_non_latin(reference.get('title')):
        cues.append(Cue('language_marker', str(reference.get('title'))[:60]))
    if not (reference.get('cited_volume') or re.search(r'\b(?:19|20)\d{2}\s*;\s*\d', raw)):
        for pattern in _PUBLISHER_RES:
            match = pattern.search(raw)
            if match:
                cues.append(Cue('publisher_place', f"{match.group('publisher').strip()}, {match.group('city').strip()}"))
                break
        for pattern in _REPORT_RES:
            match = pattern.search(raw)
            if match:
                cues.append(Cue('report_number', match.group('number').rstrip('.')))
                break
    return cues


def not_indexed_sentence(cues: Sequence[Cue]) -> str:
    reasons = {
        'language_marker': 'the citation is marked \u201c{}\u201d',
        'publisher_place': 'it names a publisher and a city, as a book does ({})',
        'report_number': 'it has a report number ({})',
    }
    reason = '; '.join(reasons[cue.code].format(cue.text) for cue in cues)
    return f'Not found. The sources searched often do not hold this kind of work: {reason}. Check it by hand.'


# ---------------------------------------------------------------------------
# On a verification result
# ---------------------------------------------------------------------------

def not_public_error(cue: Cue) -> Dict[str, Any]:
    sentence = not_public_sentence(cue)
    return {
        'error_type': 'unverified', 'error_details': sentence, 'sources_checked': 0, 'sources_negative': 0,
        'unverified_kind': KIND_NOT_PUBLIC, 'unverified_reason': sentence, 'unverified_cues': [list(cue)],
    }


def unparsed_error() -> Dict[str, Any]:
    return {
        'error_type': 'unverified', 'error_details': UNPARSED_SENTENCE, 'sources_checked': 0, 'sources_negative': 0,
        'unverified_kind': KIND_UNPARSED, 'unverified_reason': UNPARSED_SENTENCE,
    }


def unverified_kind(errors: Optional[Sequence[Dict[str, Any]]]) -> Tuple[str, str]:
    """``(kind, sentence)`` recorded on a result, or ``('', '')``."""
    for error in errors or []:
        if error.get('unverified_kind'):
            return str(error['unverified_kind']), str(error.get('unverified_reason') or '')
    return '', ''


#: Set on an unverified entry when an article that is not known to be by the
#: cited first author stands at the cited place.
LOCATOR_OCCUPIED_KEY = 'locator_occupied'


def _article_at_cited_place(reference: Dict[str, Any], locator_checker: Any) -> Tuple[str, Optional[bool]]:
    """Title of the article at the cited place, and whether it has the cited first author.

    ``('', None)`` when there is none, no place is cited or no answer came.
    The second value is None when either side names no author.
    """
    if locator_checker is None:
        return '', None
    try:
        found = locator_checker.check(reference)
    except Exception:  # the check describes the result, it never decides it
        return '', None
    if found.get('locator_check') != 'occupied':
        return '', None
    return str(found.get('locator_occupied_by_title') or ''), found.get('locator_same_first_author')


def _place_sentence(title: str, same_first_author: Optional[bool]) -> str:
    place = 'at the cited journal, volume and page'
    if same_first_author:
        return (f'An article whose first author has the same surname stands {place} under a different title: \u201c{title}\u201d. '
                'It may be this work with its title translated differently, or the citation may be wrong. Compare the two.')
    if same_first_author is None:
        return f'An article whose authors could not be compared stands {place}: \u201c{title}\u201d'
    return f'Another article stands {place}: \u201c{title}\u201d'


def _is_unread(reference: Dict[str, Any]) -> bool:
    """True when the parser left a citation in a non-Latin script in one piece, as its title."""
    title, raw = (re.sub(r'\s+', ' ', str(reference.get(key) or '')).strip() for key in ('title', 'raw_text'))
    if reference.get('authors') or not is_non_latin(title) or not re.search(r'[.\u3002\uff0e]\s*\S', title):
        return False
    return len(re.sub(r'\W', '', title)) >= 0.6 * len(re.sub(r'\W', '', raw))


def lookup_failed_text(entry: Dict[str, Any]) -> str:
    """The details of an unverified entry when they say that a source did not answer, else ''."""
    from refchecker.core.reference_status import lookup_incomplete
    return str(entry.get('error_details') or '') if lookup_incomplete({'errors': [entry]}) else ''


def describe_unmatched(reference: Dict[str, Any], errors: Optional[List[Dict[str, Any]]],
                       verified_data: Optional[Dict[str, Any]], url: Optional[str], locator_checker: Any = None) -> None:
    """Add ``not_indexed_expected`` to an unmatched result, in place.

    Only when every source that was asked answered: with a failed source the
    reference could not be checked, and no kind is given. When another
    article stands at the cited journal, volume and page, "often not indexed"
    does not explain the result: the article is named instead. An article by
    the cited first author can be the work itself under another translation
    of its title, so the kind is kept and the article is named with it.
    """
    entry = next((error for error in errors or [] if error.get('error_type') == 'unverified'), None)
    if entry is None or verified_data or entry.get('unverified_kind'):
        return
    if any(error.get('error_type') in ('doi', 'arxiv_id', 'url') for error in errors or []):
        return
    from refchecker.core.research_export import OUTCOME_NOT_FOUND, classify_outcome
    if _is_unread(reference):
        failed = lookup_failed_text(entry)
        entry.update(unparsed_error(), error_details=f'{UNREAD_SENTENCE} {failed}'.strip(), unverified_reason=UNREAD_SENTENCE)
        return
    if classify_outcome(errors, None, url, reference.get('_source_trace')) != OUTCOME_NOT_FOUND:
        return
    if not (reference.get('title') or '').strip() and reference.get('deposit_source') == 'pubmed_reference_list' \
            and not reference.get('doi'):
        # Only a PMID that NLM assigned, and a record the text does not
        # confirm: there was no title to search for.
        entry.update(unparsed_error())
        return
    cues = indexing_cues(reference)
    if cues:
        other, same_first_author = _article_at_cited_place(reference, locator_checker)
        if other and not same_first_author:
            entry[LOCATOR_OCCUPIED_KEY] = True
            entry['error_details'] = (f"{str(entry.get('error_details') or '').rstrip('. ')}. "
                                      f'{_place_sentence(other, same_first_author)}')
            return
        entry['unverified_kind'] = KIND_NOT_INDEXED
        entry['unverified_reason'] = ' '.join(
            [not_indexed_sentence(cues)] + ([_place_sentence(other, True)] if other else []))
        entry['unverified_cues'] = [list(cue) for cue in cues]
