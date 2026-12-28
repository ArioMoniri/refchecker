"""Match a citation with a translated title by its place in the journal.

A citation that gives an English translation of a German title, or the German
title of a record that PubMed holds in English, cannot be found by title. Its
place in the published record still identifies it, when all of these agree:

* the citation shows that its title is a translation or not in English;
* the first author's surname, and the first initial when both give one;
* the journal, by the shared comparison (NLM catalogue and abbreviations);
* the year, the volume and the first page (the record must start there);
* exactly one PubMed record has all of them.

Any missing field, a second record, or a record whose title is comparable
(same language) and names another work means no match. The first author is
required because "any author" at the same place accepts other articles.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, NamedTuple, Optional

NOTE_CODE = 'matched_by_locator'
NOTE_TEXT = ('Matched by first author, journal, year, volume and page, not by title. '
             'The titles differ, as happens with a translated title. Compare them.')

#: Two titles in one language that share fewer of their content words name
#: different works. Two translations of one title share most nouns but rarely
#: the wording, so words are compared, not strings.
SAME_WORK_SHARE = 0.34

_FOREIGN_WORDS = frozenset(
    'der die das und bei von mit eine einer eines im zur zum nach ueber durch als fuer '
    'le les des une du et dans chez avec sur pour par aux '
    'el los las del una con para por en y '
    'il lo gli della delle dei di nel nella dopo '
    'os da dos das em um uma na nas nos com '
    'het een van voor bij met och av hos med ved og til'.split()
)
_ENGLISH_WORDS = frozenset('the of and with for from by a an to after between using versus is are on at'.split())


def _fold(text: str) -> str:
    text = unicodedata.normalize('NFKD', text or '')
    return ''.join(char for char in text if not unicodedata.combining(char)).casefold()


#: Written before a surname; a source may give the name without them.
_PARTICLES = frozenset('van von der den de del della di da dos du la le ter ten zu zur af av al el bin ibn'.split())


_TRANSLITERATIONS = ({}, str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue', 'ø': 'oe', 'å': 'aa'}), str.maketrans({'ø': 'o'}))


def _surname_forms(surname: str) -> set:
    """Spellings of one surname: without particles, 'Müller' also as 'Muller' and 'Mueller'."""
    forms = set()
    for table in _TRANSLITERATIONS:
        words = _fold(unicodedata.normalize('NFC', surname).lower().translate(table)).split()
        while len(words) > 1 and words[0] in _PARTICLES:
            words.pop(0)
        forms.add(' '.join(words))
    return forms - {''}


def _first_initial(names: Any, surname: str) -> str:
    """First letter of the first author's given name, '' when only a surname is given."""
    name = (list(names or []) or [''])[0]
    name = str((name.get('name') if isinstance(name, dict) else name) or '')
    given = [word for word in re.findall(r"[^\W\d_]+", _fold(name.replace(surname, ' ', 1))) if word not in _PARTICLES]
    return given[0][0] if given else ''


def same_first_author(cited: Any, found: Any) -> Optional[bool]:
    """Whether two author lists start with the same surname; None when one gives none.

    Different first initials ("Alder Z", "Alder B") are different people. An
    initial that one side does not give is not a difference.
    """
    from refchecker.checkers.pubmed import _first_surname
    surnames = [_first_surname(list(names or [])[:1]) for names in (cited, found)]
    first, second = (_surname_forms(surname) for surname in surnames)
    if not (first and second):
        return None
    initials = {_first_initial(names, surname) for names, surname in zip((cited, found), surnames)} - {''}
    return bool(first & second) and len(initials) < 2


def title_is_foreign(title: str) -> bool:
    """True when a title is clearly not in English (script or function words)."""
    from refchecker.core.not_found_kind import is_non_latin
    if is_non_latin(title):
        return True
    words = re.findall(r'[a-z]+', _fold(title))
    foreign = sum(1 for word in words if word in _FOREIGN_WORDS)
    return foreign >= 2 and foreign > sum(1 for word in words if word in _ENGLISH_WORDS)


def _title_is_bracketed(reference: Dict[str, Any]) -> bool:
    """``[Evaluation of an imaginary barrier]``: the usual mark of a translated title."""
    title = str(reference.get('title') or '').strip(' .')
    if not title:
        return False
    if title.startswith('[') and title.endswith(']'):
        return True
    return re.search(r'\[\s*' + re.escape(title) + r'\s*\.?\s*\]', str(reference.get('raw_text') or '')) is not None


class CitedPlace(NamedTuple):
    journal: str
    volume: str
    first_page: str
    year: int
    surname: str
    foreign: bool


def cited_place(reference: Dict[str, Any]) -> Optional[CitedPlace]:
    """What to look for, or None when a field or the translation cue is missing."""
    from refchecker.checkers.pubmed import _first_surname
    from refchecker.core.locator_check import cited_locator, is_supplement_locator
    from refchecker.core.not_found_kind import language_marker
    title = str(reference.get('title') or '')
    foreign = title_is_foreign(title)
    if not (foreign or _title_is_bracketed(reference) or language_marker(reference)):
        return None
    journal, volume, first_page = cited_locator(reference)
    year = re.match(r'\s*(\d{4})', str(reference.get('year') or ''))
    surname = _first_surname((reference.get('authors') or [])[:1])
    if not (journal and volume and first_page and year and surname) or is_supplement_locator(reference, first_page):
        return None
    return CitedPlace(journal, volume, first_page, int(year.group(1)), surname, foreign)


def _same_journal(cited: str, record: Dict[str, Any]) -> bool:
    from refchecker.utils.nlm_journals import same_nlm_journal
    from refchecker.utils.text_utils import are_venues_substantially_different
    names = [name for name in (record.get('venue'), record.get('journal_abbrev')) if name]
    return any(same_nlm_journal(cited, name) or not are_venues_substantially_different(cited, name) for name in names)


def _shared_words(first: str, second: str) -> float:
    """Share of the shorter title's content words that the other title has."""
    sets = []
    for title in (first, second):
        words = re.findall(r'[^\W\d_]+', _fold(title))
        sets.append({word[:5] for word in words if len(word) > 3 and word not in _ENGLISH_WORDS and word not in _FOREIGN_WORDS})
    smaller = min(len(sets[0]), len(sets[1]))
    return len(sets[0] & sets[1]) / smaller if smaller else 1.0


def _names_another_work(place: CitedPlace, title: str, record: Dict[str, Any]) -> bool:
    """True when a title of the record in the cited language is a different title."""
    from refchecker.core.not_found_kind import is_non_latin
    if place.foreign:
        comparable = record.get('vernacular_title') or ''
        if not comparable and not record.get('title_is_translation') and title_is_foreign(record.get('title') or ''):
            comparable = record.get('title')
        if is_non_latin(title) != is_non_latin(comparable):
            return False  # another script (or a transliteration): not comparable
    else:
        comparable = record.get('title') or ''
        if title_is_foreign(comparable):
            return False
    return bool(comparable) and _shared_words(title, comparable) < SAME_WORK_SHARE


def find_by_locator(reference: Dict[str, Any], pubmed: Any) -> Optional[Dict[str, Any]]:
    """The one PubMed record at the cited place, or None. Lookup failures are raised."""
    from refchecker.core.locator_check import _page_parts
    place = cited_place(reference)
    if place is None:
        return None
    page = _page_parts(place.first_page)
    matches: List[Dict[str, Any]] = []
    for record in pubmed.records_at_locator(place.journal, place.volume, place.first_page, place.year):
        start = _page_parts(record.get('pages'))
        if (str(record.get('volume') or '').strip() == place.volume
                and page and start and page[:2] == start[:2]
                and record.get('year') == place.year
                and same_first_author(reference.get('authors'), record.get('authors'))
                and _same_journal(place.journal, record)):
            matches.append(record)
    if len(matches) != 1 or _names_another_work(place, str(reference.get('title') or ''), matches[0]):
        return None
    return matches[0]


def locator_note(reference: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'info_type': NOTE_CODE, 'info_details': NOTE_TEXT, 'note': True,
        'original_title': str(reference.get('title') or ''), 'matched_title': record.get('title') or '',
    }
