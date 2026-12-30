"""Is a record with another title the cited work?

Sources return works by the cited authors when they do not hold the cited one.
Authors and year agree then, so only the title or the place in the literature
can tell the two apart.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, List, Mapping, Optional, Set

#: Below the first similarity a title names another work. Between the two it is
#: a badly cited title or a sister article, and the place decides: another
#: volume and another first page make it another work. Chosen from public data;
#: docs/RESEARCH.md ("Another work by the same authors") has the figures.
OTHER_WORK_TITLE = 0.5
SAME_WORK_TITLE = 0.8

#: A title part or a shortened title must have this many words to identify a work.
_MIN_WORDS = 4
_MIN_CONTENT_WORDS = 4
#: A title from which words were left out ('ESC guidelines on heart failure') must keep this many.
_MIN_KEPT_WORDS = 3
_PART_RE = re.compile(r'\s*[:?!;\u2013\u2014]\s+|\.\s+|\s+-\s+')
_FUNCTION_WORDS = frozenset(
    'a an and are as at be by for from in into is it its of on or the to with without via their than that this these '
    'those vs versus using'.split())


_ROMAN = {'ii': '2', 'iii': '3', 'iv': '4', 'vi': '6', 'vii': '7', 'viii': '8', 'ix': '9'}


def _greek_name(char: str) -> str:
    name = unicodedata.name(char, '')
    return f' {name.split()[3].lower()} ' if re.match(r'GREEK \w+ LETTER \w+$', name) else char


def _words(text: str) -> List[str]:
    """The words of a title, with Greek letters named and Roman numerals as digits."""
    text = ''.join(char for char in unicodedata.normalize('NFKD', text) if not unicodedata.combining(char))
    if len(re.findall(r'[\u0370-\u03ff]{2,}', text)) < 2:  # single letters, not a Greek title
        text = re.sub(r'(?<![\u0370-\u03ff])[\u0370-\u03ff](?![\u0370-\u03ff])', lambda match: _greek_name(match.group()), text)
    return [_ROMAN.get(word, word) for word in re.findall(r'[^\W_]+', text.casefold())]


def _content(words: List[str]) -> List[str]:
    return [word for word in words if word not in _FUNCTION_WORDS]


def _is_shortened(shorter: List[str], longer: List[str]) -> bool:
    """Every content word of *shorter* stands in *longer*, in the same order."""
    rest = iter(_content(longer))
    wanted = _content(shorter)
    return len(wanted) >= _MIN_KEPT_WORDS and all(any(_same_word(word, other) for other in rest) for word in wanted)


def _contains(longer: List[str], shorter: List[str]) -> bool:
    size = len(shorter)
    return any(longer[start:start + size] == shorter for start in range(len(longer) - size + 1))


def _same_word(first: str, second: str) -> bool:
    """Equal, abbreviated ('manag' for 'management') or misspelled. Numbers must be equal."""
    if first == second:
        return True
    shorter, longer = sorted((first, second), key=len)
    if len(shorter) < 4 or any(char.isdigit() for char in first + second):
        return False
    return longer.startswith(shorter) or SequenceMatcher(None, first, second, autojunk=False).ratio() >= 0.8


def _with_words_of(cited: List[str], found: List[str]) -> str:
    """The cited title with its misspelled and abbreviated words written as in the found one."""
    rest, text = [word for word in found if word not in cited], []
    for word in cited:
        match = None if word in found else next((other for other in rest if _same_word(word, other)), None)
        if match is not None:
            rest.remove(match)
        text.append(match or word)
    return ' '.join(text)


def title_agreement(cited: str, found: str, raw_text: str = '') -> float:
    """How well two titles name one work, 0 to 1.

    The ordinary title similarity, computed after typing errors and shortened
    words are set right, so that it measures different words and not spelling.
    A title cut short, a main title or a subtitle alone, and a record title
    that stands word for word in the citation text (the title was read wrongly
    from it) agree in full. A title that only leaves words out scores at least
    :data:`OTHER_WORK_TITLE`.
    """
    from refchecker.utils.text_utils import calculate_title_similarity, strip_html_markup, strip_latex_commands
    if not cited or not found:
        return 0.0
    cited, found, raw_text = (strip_html_markup(strip_latex_commands(str(text))) for text in (cited, found, raw_text or ''))
    cited_words, found_words = _words(cited), _words(found)
    if len(found_words) >= _MIN_WORDS and _contains(_words(raw_text), found_words):
        return 1.0
    shorter, longer = sorted((cited_words, found_words), key=len)
    if len(_content(shorter)) >= _MIN_CONTENT_WORDS and _contains(longer, shorter):
        return 1.0

    def similarity(first: List[str], second: List[str]) -> float:
        return calculate_title_similarity(_with_words_of(first, second), ' '.join(second))

    score = max(calculate_title_similarity(cited, found), similarity(cited_words, found_words))
    parts = [[_words(part) for part in _PART_RE.split(title) if _words(part)] for title in (cited, found)]
    if min(len(part) for part in parts) == 1:  # one of them may be only the main title or only the subtitle
        whole, divided = sorted(parts, key=len)
        score = max([score] + [similarity(whole[0], part) for part in divided if len(part) >= _MIN_WORDS])
    if _is_shortened(shorter, longer):  # words left out: only a contradicting place makes it another work
        score = max(score, OTHER_WORK_TITLE)
    return score


def _title(record: Mapping[str, Any]) -> str:
    value = record.get('title') or record.get('display_name') or ''
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    return str(value)


def _venue(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    if isinstance(value, dict):
        value = value.get('name') or value.get('display_name') or ''
    return str(value or '').strip()


def record_place(record: Mapping[str, Any]) -> List[str]:
    """``[venue, volume, pages]`` of a record of any source; '' for what it does not give."""
    journal, biblio = record.get('journal'), record.get('biblio')
    nested: Dict[str, Any] = {}
    for part in (journal, biblio):  # Semantic Scholar and OpenAlex
        if isinstance(part, dict):
            nested.update({name: value for name, value in part.items() if value})
    return [
        _venue(record.get('venue')) or _venue(journal) or _venue(record.get('container-title')),
        str(record.get('volume') or nested.get('volume') or '').strip(),
        str(record.get('pages') or record.get('page') or nested.get('pages') or nested.get('first_page') or '').strip(),
    ]


def same_place(reference: Dict[str, Any], record: Mapping[str, Any]) -> Optional[bool]:
    """True: volume and first page agree. False: both differ. None: unknown, or only one agrees."""
    from refchecker.core.place_check import cited_place, parse_pages
    place = cited_place(reference)
    _venue_name, volume, pages = record_place(record)
    page = parse_pages(pages)
    volumes = [re.match(r'\d+', number) for number in (place.volume, volume)]  # '33 Suppl 1' is volume 33
    if not (all(volumes) and place.page and page):
        return None
    agree = {volumes[0].group() == volumes[1].group(), place.page[:2] == page[:2]}
    return agree.pop() if len(agree) == 1 else None


def identifier_agrees(reference: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """The citation carries an identifier of the record (DOI, PMID, PMCID, arXiv id, Semantic Scholar id)."""
    from refchecker.utils.doi_utils import normalize_doi
    ids = {str(name).lower(): str(value).strip().lower() for name, value in (record.get('externalIds') or {}).items() if value}
    cited_ids = reference.get('externalIds')
    cited = [str(reference.get(name) or '') for name in ('doi', 'url', 'cited_url', 'venue', 'journal', 'eprint', 'arxiv_id')]
    cited += [str(value) for value in (cited_ids if isinstance(cited_ids, dict) else {}).values()]
    text = ' '.join(cited).lower()
    dois = {normalize_doi(str(value)) for value in (record.get('doi'), record.get('DOI'), ids.get('doi')) if value}
    if dois & {normalize_doi(value) for value in cited if value}:
        return True
    cited_pmid = str(reference.get('pmid') or '').strip()
    for value in {str(record.get('pmid') or ''), ids.get('pubmed', ''), ids.get('pmid', '')} - {''}:
        if value == cited_pmid or re.search(rf'pubmed\D{{0,20}}{re.escape(value)}(?!\d)', text):
            return True
    pmcid = re.sub(r'\D', '', ids.get('pubmedcentral', '') or str(record.get('pmcid') or ''))
    if pmcid and re.search(rf'pmc{pmcid}(?!\d)', f"{text} {reference.get('pmcid') or ''}".lower()):
        return True
    arxiv_id = ids.get('arxiv', '').split('v')[0]
    if arxiv_id and arxiv_id in text:
        return True
    corpus_id = ids.get('corpusid', '')
    return bool(corpus_id and re.search(rf'corpusid:{re.escape(corpus_id)}(?!\d)', text))


def is_another_work(reference: Dict[str, Any], record: Optional[Mapping[str, Any]]) -> bool:
    """True when the titles differ and neither an identifier nor volume and first page tie the two.

    A title that differs only a little needs a contradicting place as well.
    """
    title, found = str(reference.get('title') or ''), _title(record or {})
    if not title.strip() or not found.strip():
        return False
    agreement = title_agreement(title, found, str(reference.get('raw_text') or ''))
    if agreement >= SAME_WORK_TITLE or identifier_agrees(reference, record or {}):
        return False
    place = same_place(reference, record or {})
    return place is False or (place is None and agreement < OTHER_WORK_TITLE)


def _surnames(authors: Any) -> Set[str]:
    from refchecker.checkers.locator_match import _surname_forms
    from refchecker.checkers.pubmed import _first_surname
    found: Set[str] = set()
    for author in authors or []:
        found |= _surname_forms(_first_surname([author]))
    return found


def _persons(authors: Any) -> List[str]:
    """The names of *authors* in Latin script without "et al."; [] when a group or a name in another script is among them."""
    from refchecker.utils.text_utils import _is_collective_author_shorthand, _is_et_al_author_token, _is_group_author
    names = [str((author.get('name') if isinstance(author, dict) else author) or '').strip() for author in authors or []]
    names = [name for name in names if name and not _is_et_al_author_token(name)]
    if any(_is_group_author(name) or _is_collective_author_shorthand(name) or not re.search(r'[A-Za-z]', name) for name in names):
        return []
    return names


def _may_be_one_person(first: str, second: str) -> bool:
    """Names that agree, or one of two surnames ('Alvarez' for 'Robert Alvarez Ochoa'). Other initials mean another person."""
    from refchecker.utils.text_utils import enhanced_name_match
    if enhanced_name_match(first, second):
        return True
    for short, long in ((_words(first), _words(second)), (_words(second), _words(first))):
        names = [word for word in short if len(word) > 2]
        rest = [word for word in long if word not in names]
        initials = [word[0] for word in short if len(word) <= 2]
        if initials:  # the full words are surnames; the first one and the initial must fit
            if names and names[0] in long and any(word[0] == initials[0] for word in rest):
                return True
        elif names and all(name in long for name in names):
            return True
    return False


def no_author_in_common(reference: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """True when persons are given on both sides and no name agrees.

    A surname of the record's first author elsewhere in the citation text
    means that the authors were read wrongly from it.
    """
    cited, found = _persons(reference.get('authors')), _persons(record.get('authors'))
    if not cited or not found or any(_may_be_one_person(name, other) for name in cited for other in found):
        return False
    text = ''.join(_words(f"{reference.get('title') or ''} {reference.get('raw_text') or ''}"))
    read = {word for name in cited for word in _words(name)}
    return not any(len(word) >= 5 and word not in read and word in text for word in _surnames(found[:1]))


def is_generic_title(title: str) -> bool:
    """A title so short that unrelated works share it ('Outcomes of dialysis access')."""
    return 0 < len(_content(_words(title))) <= 3


def wrong_identifier(reference: Mapping[str, Any], record: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The cited identifier ('DOI ...' or 'PMID ...') that led to *record*, when *record* is another work.

    An identifier alone does not make a record the cited work: title and
    authors must not both be others. A mistyped, translated or later title
    keeps the authors, and a wrong author list keeps the title; those are
    findings about the cited work. Without persons on both sides nothing is said.
    """
    from refchecker.utils.doi_utils import normalize_doi
    title, found = str(reference.get('title') or ''), _title(record or {})
    if not title.strip() or not found.strip() or not re.search(r'[A-Za-z]{3}', title):
        return None
    if not no_author_in_common(reference, record or {}):
        return None
    if title_agreement(title, found, str(reference.get('raw_text') or '')) >= OTHER_WORK_TITLE:
        return None
    ids = {str(name).lower(): str(value).strip() for name, value in (record.get('externalIds') or {}).items() if value}
    dois = {normalize_doi(str(value)) for value in (record.get('doi'), record.get('DOI'), ids.get('doi')) if value}
    for name in ('doi', 'url', 'cited_url'):
        doi = normalize_doi(str(reference.get(name) or ''))
        if doi and doi in dois and not doi.startswith('10.48550/arxiv.'):
            return f'DOI {doi}'
    pmid = str(record.get('pmid') or ids.get('pubmed') or '')
    cited = f"{reference.get('pmid') or ''} {(reference.get('externalIds') or {}).get('PubMed') or ''}".split()
    if pmid and (pmid in cited or re.search(rf"pubmed\D{{0,20}}{re.escape(pmid)}(?!\d)", str(reference.get('url') or '').lower())):
        return f'PMID {pmid}'
    return None


def without_identifiers(reference: Mapping[str, Any]) -> Dict[str, Any]:
    """A copy of the citation to be searched for by its text alone."""
    return {name: value for name, value in reference.items()
            if name not in ('doi', 'pmid', 'pmcid', 'url', 'cited_url', 'externalIds')}


def shares_an_author(reference: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    return bool(_surnames(reference.get('authors')) & _surnames(record.get('authors')))
