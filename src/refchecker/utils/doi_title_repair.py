"""Read a badly parsed title from the record of the DOI the citation gives.

Splitting a citation string into fields can put an author list, a quoted word
or the journal in the title. When the cited DOI resolves, its record says what
the title is, but using it blindly would hide a wrong DOI. The title is taken
from the record only when the citation text itself agrees with the record:

* the record's title has at least three words and 20 characters;
* it occurs in the citation text on word boundaries, or a stretch of equal
  length is at least 0.92 similar and differs in no number, Roman numeral,
  negation or opposite;
* the surname of an author in the record stands before that stretch (a surname
  that occurs only inside the title or the journal does not count);
* the cited year is within one year of a year in the record;
* the title was read badly. When the parsed title is the matching stretch
  itself, nothing was misread: a difference is the citation's own, and the
  title error stands.

There is no weaker fallback. A title and a year without an author would accept
a real title with the wrong authors; year, volume and page with any surname
would accept another article.

Every word that differs between a similar stretch and the record is reported
as a title warning (:func:`wording_differences`), also when the general wording
check would take it for a plural or an inflection. British/American spelling
and "&" for "and" are not differences.

After a repair the reference's title is the record's title, so comparing the
two again gives 1.0 by construction. That is not independent evidence. For a
similar stretch, ``title_citation_text`` keeps what the citation says.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

MIN_TITLE_WORDS = 3
MIN_TITLE_LENGTH = 20
MIN_SIMILARITY = 0.92
#: Longer texts are not compared: record titles are third-party input and the
#: search for a similar stretch takes time proportional to both lengths.
MAX_TITLE_LENGTH = 600
MAX_RAW_LENGTH = 4000
MAX_YEAR_DIFFERENCE = 1
#: Further words in the parsed title that mean it is a longer, different title.
MAX_EXTRA_WORDS = 2

MATCH_EXACT = 'exact'
MATCH_FUZZY = 'fuzzy'

NOTE_CODE = 'title_repaired_from_doi'
NOTE_TEXT = 'Title read from the DOI record; the citation text contains it.'
NOTE_TEXT_FUZZY = 'Title read from the DOI record; the citation text contains it with slightly different wording.'

_WORD_RE = re.compile(r'[^\W_]+')
_ROMAN = frozenset('ii iii iv v vi vii viii ix x xi xii'.split())
_NEGATIONS = frozenset('no not non nor never without with neither cannot'.split())
_OPPOSITES = (('hyper', 'hypo'), ('intra', 'extra'), ('intra', 'inter'), ('pre', 'post'), ('increas', 'decreas'))
_NOTICE_PREFIXES = (
    ('erratum',), ('erratum', 'to'), ('erratum', 'for'), ('corrigendum',), ('corrigendum', 'to'), ('correction',),
    ('correction', 'to'), ('comment', 'on'), ('comments', 'on'), ('commentary', 'on'), ('reply', 'to'),
    ('response', 'to'), ('letter', 'to'), ('retraction', 'of'), ('retraction',), ('re',), ('regarding',),
    ('reply',), ('response',), ('comment',), ('commentary',), ('addendum',), ('addendum', 'to'), ('rebuttal',),
    ('discussion',), ('discussion', 'of'), ('discussion', 'on'), ('review', 'of'), ('summary', 'of'),
    ('editorial', 'on'), ('abstract', 'of'), ('protocol', 'for'), ('protocol', 'of'),
)
_NEUTRAL_WORDS = frozenset(
    'et al doi pmid pmcid http https www org vol volume no pp pages page suppl epub internet '
    'jan feb mar apr may jun jul aug sep oct nov dec'.split()
)


class TitleRepair(NamedTuple):
    title: str
    #: Where the title stands in the citation text.
    start: int
    end: int
    similarity: float
    match: str


class _Word(NamedTuple):
    text: str
    start: int
    end: int


def _fold(text: str) -> str:
    text = unicodedata.normalize('NFKD', text)
    return ''.join(char for char in text if not unicodedata.combining(char)).casefold()


def _words(text: str) -> List[_Word]:
    return [_Word(_fold(match.group(0)), match.start(), match.end()) for match in _WORD_RE.finditer(text or '')]


def clean_record_title(value: Any) -> str:
    """The record's title as plain text (tags and LaTeX removed)."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    from refchecker.utils.text_utils import strip_html_markup, strip_latex_commands
    text = strip_latex_commands(strip_html_markup(str(value or '')))
    return re.sub(r'\s+', ' ', text).strip().rstrip('.').strip()


def _record_author_surnames(record: Dict[str, Any]) -> List[List[str]]:
    """Folded words of each author's surname."""
    surnames: List[str] = []
    for author in record.get('author') or []:  # Crossref names the family name
        if isinstance(author, dict) and (author.get('family') or author.get('name')):
            surnames.append(str(author.get('family') or author.get('name')))
    if not surnames:
        for author in record.get('authors') or []:
            name = author.get('name') if isinstance(author, dict) else author
            name = str(name or '').strip()
            surnames.append(name.split(',', 1)[0] if ',' in name else name.split(' ')[-1])
    if not surnames:
        for entry in record.get('authorships') or []:  # OpenAlex
            surnames.append(str(((entry or {}).get('author') or {}).get('display_name') or '').split(' ')[-1])
    folded = [[word.text for word in _words(name)] for name in surnames]
    return [words for words in folded if len(''.join(words)) >= 2]


def record_years(record: Dict[str, Any]) -> Set[int]:
    """Print, online and issue years of a record."""
    years: Set[int] = set()
    for key in ('published-print', 'published-online', 'published', 'issued'):
        parts = (record.get(key) or {}).get('date-parts') if isinstance(record.get(key), dict) else None
        if parts and parts[0] and parts[0][0]:
            years.add(int(parts[0][0]))
    for key in ('year', 'publication_year'):
        if str(record.get(key) or '').isdigit():
            years.add(int(record[key]))
    return years


def _find(needle: Sequence[str], haystack: Sequence[str]) -> int:
    size = len(needle)
    if not size:
        return -1
    for index in range(len(haystack) - size + 1):
        if haystack[index] == needle[0] and list(haystack[index:index + size]) == list(needle):
            return index
    return -1


def _changes_meaning(cited: Sequence[str], record: Sequence[str]) -> bool:
    """True when the two wordings differ in a number, Roman numeral, negation or opposite."""
    for tag, a1, a2, b1, b2 in SequenceMatcher(None, cited, record, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        changed = list(cited[a1:a2]) + list(record[b1:b2])
        if any(any(char.isdigit() for char in word) or word in _ROMAN or word in _NEGATIONS for word in changed):
            return True
        left, right = ' '.join(cited[a1:a2]), ' '.join(record[b1:b2])
        for first, second in _OPPOSITES:
            if (first in left and second in right) or (second in left and first in right):
                return True
    return False


def _locate(title: str, raw: str) -> Optional[Tuple[int, int, float, str]]:
    """First and last word index of *title* in *raw*, similarity and match kind."""
    title_words = [word.text for word in _words(title)]
    raw_words = [word.text for word in _words(raw)]
    index = _find(title_words, raw_words)
    if index >= 0:
        return index, index + len(title_words) - 1, 1.0, MATCH_EXACT
    target = ' '.join(title_words)
    best: Optional[Tuple[int, int, float, str]] = None
    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(target)
    for start in range(len(raw_words)):
        length, end = -1, start
        while end < len(raw_words) and length + 1 + len(raw_words[end]) <= len(target):
            length += 1 + len(raw_words[end])
            end += 1
        # The stretch of equal length ends within a word: try both ends.
        for stop in {end - 1, min(end, len(raw_words) - 1)}:
            if stop < start:
                continue
            matcher.set_seq1(' '.join(raw_words[start:stop + 1]))
            floor = max(MIN_SIMILARITY, best[2] if best else 0.0)
            if matcher.real_quick_ratio() < floor or matcher.quick_ratio() < floor:
                continue
            ratio = matcher.ratio()
            if ratio >= MIN_SIMILARITY and (best is None or ratio > best[2]):
                best = (start, stop, ratio, MATCH_FUZZY)
    if best:
        best = _align_ends(raw_words, title_words, best)
    if best and _changes_meaning(raw_words[best[0]:best[1] + 1], title_words):
        return None
    return best


def _align_ends(raw_words: Sequence[str], title_words: Sequence[str], found: Tuple[int, int, float, str]
                ) -> Tuple[int, int, float, str]:
    """Drop words at the ends of a similar stretch that belong to no word of the title.

    The best window can start with an author's initial or end with a word of
    the journal when the title itself is a little shorter in the citation.
    """
    first, last, similarity, match = found
    codes = SequenceMatcher(None, raw_words[first:last + 1], title_words, autojunk=False).get_opcodes()
    lead, tail = codes[0], codes[-1]
    if lead[0] != 'equal' and len(codes) > 1:
        first += max(0, (lead[2] - lead[1]) - (lead[4] - lead[3]))
    if tail[0] != 'equal' and len(codes) > 1:
        last -= max(0, (tail[2] - tail[1]) - (tail[4] - tail[3]))
    return first, last, similarity, match


def wording_differences(cited: str, record: str) -> List[Tuple[str, str]]:
    """``(cited, record)`` words that differ.

    Spacing, hyphenation, "&" for "and" and British/American spelling are not
    differences. Every other word is one, a plural included.
    """
    left, right = ([word.text for word in _words(re.sub(r'&(?:amp;)?', ' and ', text or ''))] for text in (cited, record))
    differences = []
    for tag, a1, a2, b1, b2 in SequenceMatcher(None, left, right, autojunk=False).get_opcodes():
        first, second = left[a1:a2], right[b1:b2]
        if tag == 'equal' or ''.join(first) == ''.join(second):
            continue
        if len(first) == len(second):
            changed = [(a, b) for a, b in zip(first, second) if a != b and not _same_word_spelled_otherwise(a, b)]
            first, second = [a for a, _b in changed], [b for _a, b in changed]
        if first or second:
            differences.append((' '.join(first), ' '.join(second)))
    return differences


def _same_word_spelled_otherwise(first: str, second: str) -> bool:
    """'tumour' / 'tumor'. Short words are left out: 'four' is not 'for'."""
    from refchecker.utils.error_utils import is_spelling_only_title_difference
    return min(len(first), len(second)) >= 4 and is_spelling_only_title_difference(first, second)


_PART_RE = re.compile(
    r'[\s.,:;(\-\u2013\u2014]*(?:part|phase|chapter|section)\s+(?:\d|[ivx]+\b|one\b|two\b|three\b|four\b)', re.IGNORECASE)
_NUMBER_AFTER_RE = re.compile(r'\s+(?:\d{1,2}|(?:II|III|IV|VI{0,3}|IX|XI{0,2}))\b(?!\s*[:(])')


def _names_in(lead: str, names: Set[str]) -> bool:
    """True when the words before the title, up to the last punctuation, are authors."""
    from refchecker.utils.vancouver_citation import is_group_name, read_author_list
    words = [word.text for word in _words(lead)]
    return (not words or words[-1] == 'al' or words[-1].isdigit() or is_group_name(lead) or bool(read_author_list(lead))
            or all(word in names or len(word) == 1 or word in ('and', 'jr', 'sr') for word in words))


def _title_goes_on(raw: str, words: List[_Word], first: int, last: int, names: Set[str], subtitle: str) -> bool:
    """True when the cited title extends beyond the stretch that matched."""
    lead = re.split(r'[.,:;?!*)\]\u201d]', raw[:words[first].start].rstrip(' \t"\u201c\u2018\'[('))[-1].strip()
    if not _names_in(lead, names):
        return True  # "Late outcomes of ...", "Long-term outcomes of ..."
    rest = raw[words[last].end:]
    if _PART_RE.match(rest) or _NUMBER_AFTER_RE.match(rest):
        return True
    further = re.match(r'["\u201d\u2019\']?\s+([^\W\d_][\w\-]*)', rest)
    if further and further.group(1)[0].islower() and _fold(further.group(1)) not in _NEUTRAL_WORDS:
        return True
    second = re.match(r'\s*(?::|\s[\-\u2013\u2014]\s)\s*([^.?!;]{3,300})', rest)
    if second:
        added = [word.text for word in _words(second.group(1))]
        lowercase = [word for word in re.findall(r'\b[a-z][\w\-]*', second.group(1)) if _fold(word) not in _NEUTRAL_WORDS]
        known = [word.text for word in _words(subtitle)]
        # A subtitle the record keeps in a field of its own is the same title.
        if lowercase and added[:len(known) or 1] != known:
            return True
    return False


def _extra_title_words(parsed_title: str, record_title: str, reference: Dict[str, Any], record: Dict[str, Any]) -> int:
    """Words the parsed title holds besides the record's title, its authors and its journal."""
    located = _locate(record_title, parsed_title)
    if not located:
        return 0
    words = [word.text for word in _words(parsed_title)]
    from refchecker.utils.vancouver_citation import is_group_name
    before = words[:located[0]]
    extra = ([] if is_group_name(parsed_title[:_words(parsed_title)[located[0]].start]) else before) + words[located[1] + 1:]
    known: Set[str] = set(_NEUTRAL_WORDS)
    for source in (reference, record):
        for key in ('venue', 'journal', 'container-title', 'short-container-title'):
            value = source.get(key)
            if isinstance(value, dict):
                value = value.get('name')
            known.update(word.text for word in _words(' '.join(value) if isinstance(value, list) else str(value or '')))
        for author in source.get('authors') or []:
            name = author.get('name') if isinstance(author, dict) else author
            known.update(word.text for word in _words(str(name or '')))
    return sum(1 for word in extra if len(word) > 2 and not any(char.isdigit() for char in word)
               and not any(other.startswith(word) for other in known))


def cited_year(reference: Dict[str, Any], raw: str) -> Optional[int]:
    match = re.match(r'\s*(\d{4})', str(reference.get('year') or ''))
    if match:
        return int(match.group(1))
    from refchecker.utils.plaintext_reference_parser import extract_year
    return extract_year(raw)


def find_title_repair(reference: Dict[str, Any], record: Dict[str, Any]) -> Optional[TitleRepair]:
    """The record's title when the citation text supports it, else None.

    The caller has checked that *record* is the record of the cited DOI and
    that the parsed title is empty or does not match it.
    """
    raw = str(reference.get('raw_text') or '')
    # A string assembled from parsed fields would confirm the parse with itself.
    if not raw.strip() or reference.get('raw_text_synthesized'):
        return None
    title = clean_record_title(record.get('title'))
    if len(_words(title)) < MIN_TITLE_WORDS or not MIN_TITLE_LENGTH <= len(title) <= MAX_TITLE_LENGTH:
        return None
    if len(raw) > MAX_RAW_LENGTH:
        return None
    year, years = cited_year(reference, raw), record_years(record)
    if not year or not any(abs(year - other) <= MAX_YEAR_DIFFERENCE for other in years):
        return None
    surnames = _record_author_surnames(record)
    if not surnames:
        return None
    located = _locate(title, raw)
    if not located:
        return None
    first, last, similarity, match = located
    words = _words(raw)
    before = [word.text for word in words[:first]]
    if not any(_find(surname, before) >= 0 for surname in surnames):
        return None
    if any(tuple(before[-len(prefix):]) == prefix for prefix in _NOTICE_PREFIXES):
        return None
    names = {word for surname in surnames for word in surname}
    for source in (record, reference):
        for author in source.get('authors') or source.get('author') or []:
            name = ' '.join(str(value) for value in author.values()) if isinstance(author, dict) else str(author)
            names.update(word.text for word in _words(name))
    subtitle = record.get('subtitle')
    subtitle = ' '.join(map(str, subtitle)) if isinstance(subtitle, (list, tuple)) else str(subtitle or '')
    if _title_goes_on(raw, words, first, last, names - {word.text for word in words[first:last + 1]}, subtitle):
        return None
    parsed = str(reference.get('title') or '')
    extra = _extra_title_words(parsed, title, reference, record)
    if extra > MAX_EXTRA_WORDS:
        return None
    parsed_words = [word.text for word in _words(parsed)]
    stretch = [word.text for word in words[first:last + 1]]
    if parsed_words and (match == MATCH_FUZZY or extra) and \
            SequenceMatcher(None, ' '.join(parsed_words), ' '.join(stretch), autojunk=False).ratio() >= MIN_SIMILARITY:
        return None  # the title was read as the citation has it: the difference is real
    return TitleRepair(title, words[first].start, words[last].end, round(similarity, 4), match)


#: Fields a repair writes; the originals are kept so that a second
#: verification starts from the citation as it was parsed.
_REPAIRED_FIELDS = ('title', 'authors', 'venue', 'journal')
REPAIR_KEYS = ('title_repaired_from_doi', 'title_as_parsed', 'title_repair_doi', 'title_repair_match',
               'title_repair_similarity', 'title_citation_text', 'fields_as_parsed')


def _authors_before(raw: str, start: int) -> List[str]:
    """Author names written before the title, or [] when they cannot be read."""
    from refchecker.utils.plaintext_reference_parser import _strip_label, looks_like_author_list, split_author_names
    from refchecker.utils.vancouver_citation import read_author_list
    text = _strip_label(raw[:start])[1].strip(' \t"\u201c\u2018\'[(')
    text = re.sub(r'[\s,.]*\(?(?:1[6-9]|20)\d{2}[a-z]?\)?[.,:]?$', '', text).strip()
    names = read_author_list(text)
    if names:
        return names
    return split_author_names(text) if looks_like_author_list(text) else []


def repair_updates(reference: Dict[str, Any], record: Dict[str, Any], repair: TitleRepair, doi: str,
                   authors_disputed: bool) -> Dict[str, Any]:
    """The fields to change on *reference*. Nothing but the title comes from the record.

    When the parse also spoiled the authors or the journal, they are read
    again from the citation text around the title, so comparing them with the
    record still tests the citation and not the record against itself.
    """
    raw = str(reference.get('raw_text') or '')
    updates: Dict[str, Any] = {
        'title': repair.title,
        'title_repaired_from_doi': True,
        'title_as_parsed': str(reference.get('title') or ''),
        'title_repair_doi': doi,
        'title_repair_match': repair.match,
        'title_repair_similarity': repair.similarity,
        'fields_as_parsed': {key: reference.get(key) for key in _REPAIRED_FIELDS},
    }
    if repair.match == MATCH_FUZZY:
        updates['title_citation_text'] = raw[repair.start:repair.end]
    title_words = {word.text for word in _words(repair.title) if len(word.text) > 3}
    spoiled = any(word.text in title_words for author in reference.get('authors') or []
                  for word in _words(str(author.get('name') if isinstance(author, dict) else author)))
    if authors_disputed or spoiled or not reference.get('authors'):
        authors = _authors_before(raw, repair.start)
        if authors and authors != reference.get('authors'):
            updates['authors'] = authors
    venue_words = [word.text for word in _words(str(reference.get('venue') or reference.get('journal') or ''))]
    if not venue_words or len(title_words & set(venue_words)) >= 2:
        from refchecker.utils.plaintext_reference_parser import clean_venue
        tail = raw[repair.end:].lstrip(' \t.,;:"\u201d\u2019\')]')
        tail = re.split(r'\b(?:1[6-9]|20)\d{2}\b|\b(?:https?:|doi\b|10\.\d{4,9}/)', tail, maxsplit=1)[0]
        venue = clean_venue(tail)
        if venue:
            updates['venue'] = updates['journal'] = venue
    return updates


def restore_parsed_fields(reference: Dict[str, Any]) -> None:
    """Undo a repair in place, so verifying again gives the same result."""
    if not reference.get('title_repaired_from_doi'):
        return
    reference.update(reference.get('fields_as_parsed') or {'title': reference.get('title_as_parsed') or ''})
    for key in REPAIR_KEYS:
        reference.pop(key, None)


def repair_note(updates: Dict[str, Any]) -> Dict[str, Any]:
    """The note reported with the result (see ``error_utils.is_note``)."""
    return {
        'info_type': NOTE_CODE,
        'info_details': NOTE_TEXT_FUZZY if updates.get('title_repair_match') == MATCH_FUZZY else NOTE_TEXT,
        'note': True,
        'original_title': updates.get('title_as_parsed') or '',
        'matched_title': updates.get('title') or '',
        'reference_updates': dict(updates),
    }
