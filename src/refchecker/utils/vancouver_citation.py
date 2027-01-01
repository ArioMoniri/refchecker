"""Vancouver citation strings: author lists, group authors and titles.

Vancouver (NLM/ICMJE) references write authors as ``Surname INITIALS`` and end
the list with a period::

    Alder B, Birch C, for the FABLE Investigators. Title. J Example Radiol. 2015;10(2):100-5.

Deposited reference lists also hold the same citation with its punctuation
lost (``Alder B Birch C Title J Example Radiol 2015 10 2 100 105``).

This module recognises both forms for
:func:`refchecker.utils.plaintext_reference_parser.parse_reference_text`. It
answers None whenever the string is not clearly in one of these styles, so
the general layouts still apply, and it returns an empty title when the
string holds none: no title is better than a wrong one.

Every pattern is bounded, because citation strings are untrusted input.
"""

from __future__ import annotations

import re
from typing import List, NamedTuple, Optional, Tuple

#: Longer strings are not single citations; the general parser handles them.
MAX_LENGTH = 1500
_MAX_AUTHORS = 200

_UPPER = 'A-Z\u00c0-\u00d6\u00d8-\u00de\u0100-\u024f'
_LOWER = 'a-z\u00df-\u00f6\u00f8-\u024f'
_APOSTROPHES = "'\u2019`"

_PARTICLE = (
    r'(?:(?:van|von|vander|vande|de|der|den|del|della|di|da|dos|das|du|la|le|el|al|bin|ibn|ter|ten|zu|zur|af|av)\s+'
    rf'|[dDlL][{_APOSTROPHES}]\s?)'
)
# A surname word: capitalised, with a lowercase letter ("Birch", "McElm",
# "Alder-Beech"), optionally followed by an affiliation number ("Alder1").
_SURNAME_WORD = (
    rf"[{_UPPER}][{_UPPER}{_LOWER}{_APOSTROPHES}\-]{{0,20}}[{_LOWER}][{_UPPER}{_LOWER}{_APOSTROPHES}\-]{{0,20}}\d{{0,2}}"
)
_INITIALS = rf'[{_UPPER}](?:-?[{_UPPER}]){{0,3}}'
_PERSON_RE = re.compile(
    rf'(?P<surname>{_PARTICLE}{{0,3}}(?:{_SURNAME_WORD}\s+){{1,3}})(?P<initials>{_INITIALS})(?![{_UPPER}{_LOWER}])\d{{0,2}}'
    r'(?:\s+(?:Jr|Sr|2nd|3rd|4th|II|III|IV)\b\.?(?=\s*(?:[,;:.*]|$))'
    rf'|\s+[a-z]{{2,5}}(?=\s*[,;.]))?\s?[*\u2020\u2021]?'
)
_GROUP_KEYWORD = (
    r'(?:Investigators?|Collaborators?|Collaborative|Group|Committee|Consortium|Network|Collaboration|Trialists|Initiative)'
)
_GROUP_RE = re.compile(
    r'(?:(?:and|for|on\s+behalf\s+of)\s+)?(?:the\s+)?(?P<name>(?:[^\s,;:.()\[\]"\u201c\u201d]{1,40}\s+){0,8}?'
    rf'{_GROUP_KEYWORD})\b\s?[*\u2020\u2021]?',
    re.IGNORECASE,
)
_ET_AL_RE = re.compile(r'et\.?\s{0,2}al\b', re.IGNORECASE)
_SEPARATOR_RE = re.compile(r'\s*(?:[,;]\s*(?:(?:and|&)\s+(?!the\b|for\b))?|\s(?:and|&)\s+)', re.IGNORECASE)
_LIST_END_RE = re.compile(r'\s*(?:\.(?:\s*:)?|:)\s+')
_YEAR = r'(?:1[6-9]\d{2}|20\d{2})'
# "2015;10", "2015 Mar;10": the year and volume that follow the journal.
_LOCATOR = rf'{_YEAR}[a-z]?(?:\s+[A-Z][A-Za-z\- ]{{2,14}}\d{{0,2}})?\s*;\s*(?:\d|\(|Suppl)'
_LOCATOR_RE = re.compile(rf'\b{_LOCATOR}')
_LOCATOR_START_RE = re.compile(rf'\(?{_YEAR}[a-z]?\b')

_GROUP_LOWERCASE = frozenset('of for the in on and to a an de et'.split())
_ABBREVIATION_END_RE = re.compile(r'(?:^|[\s(])(?:vs|cf|e\.g|i\.e|etc|st|dr|mr|fig|no|approx|al|U\.S|U\.K)$', re.IGNORECASE)
_NUMBERED_PART_RE = re.compile(r':\s*\d{1,2}$')
_BOUNDARY_RE = re.compile(r'([.?!])["\u201d]?\s+(?=[^\s\W_]|["\u201c\u2018\'(\[])')


class VancouverCitation(NamedTuple):
    authors: List[str]
    title: str
    #: Journal text, without the year, volume and pages that follow it.
    journal: str
    #: Publication year when the layout itself fixes it (run-together form).
    year: Optional[int]


def _is_group(text: str) -> bool:
    """True when *text* is a group author, not a phrase that ends in "group"."""
    match = _GROUP_RE.fullmatch(text.strip())
    if not match:
        return False
    words = match.group('name').split()[:-1]
    return all(word[0].isupper() or word[0].isdigit() or word.lower() in _GROUP_LOWERCASE for word in words)


def is_group_name(text: str) -> bool:
    """``FABLE Group`` / ``For the FABLE Trial Investigators`` (at most eight words)."""
    text = (text or '').strip().rstrip('.,;: ')
    return bool(text) and len(text) <= 160 and len(text.split()) <= 9 and _is_group(text)


def is_author_list(text: str) -> bool:
    """True when most comma-separated pieces of *text* are ``Surname INITIALS`` or a group.

    One such piece alone is not enough: "Vitamin D" and "Hepatitis B" have
    the same shape as an author.
    """
    pieces = [piece.strip(' .*') for piece in re.split(r'[,;]|\s(?:and|&)\s', (text or '')[:MAX_LENGTH]) if piece.strip(' .*')]
    people = sum(1 for piece in pieces if _PERSON_RE.fullmatch(piece))
    listed = people + sum(1 for piece in pieces if _ET_AL_RE.fullmatch(piece) or _is_group(piece))
    return people >= 2 and listed >= 0.6 * len(pieces)


def _clean_author(text: str) -> str:
    if _ET_AL_RE.fullmatch(text.strip(' .')):
        return 'et al'
    text = re.sub(r'[*\u2020\u2021]', '', text)
    text = re.sub(rf'(?<=[{_UPPER}{_LOWER}])\d{{1,2}}(?=\s|$)', '', text)
    text = re.sub(r'^(?:(?:and|for|on\s+behalf\s+of)\s+)?(?:the\s+)?(?=\S+\s)', '', text.strip(), flags=re.IGNORECASE) \
        if _is_group(text) else text
    text = re.sub(r"(?<=^[dDlL])`", "'", text.strip())
    return re.sub(r'\s+', ' ', text).strip(' .,;')


def _match_author(text: str, pos: int, separated: bool) -> Optional[Tuple[str, int, str]]:
    """``(kind, end, text)`` of the author starting at *pos*."""
    def group():
        match = _GROUP_RE.match(text, pos)
        return match if match and _is_group(match.group(0)) else None

    def ends_piece(match) -> bool:
        return bool(re.match(r'\s*(?:[,;]|[.:](?:\s|$))|\s(?:and|&)\s', text[match.end():match.end() + 8]))

    if separated:
        # "Fable IVL Collaborators" is a group, not the person "Fable IVL".
        match = group()
        if match and ends_piece(match):
            return 'group', match.end(), match.group(0)
    match = _ET_AL_RE.match(text, pos)
    if match:
        return 'et al', match.end(), match.group(0)
    match = _PERSON_RE.match(text, pos)
    if match:
        # Without separators, "Vitamin D deficiency" opens the title.
        if separated or not re.match(rf'\s+[{_LOWER}]', text[match.end():match.end() + 3]) \
                or re.match(rf'\s+{_PARTICLE}{{1,3}}{_SURNAME_WORD}\s+{_INITIALS}\b', text[match.end():match.end() + 80]):
            return 'person', match.end(), match.group(0)
        return None
    if not separated:
        match = group()
        # "Global Initiative for ..." opens the title.
        if match and not re.match(rf'\s*[{_LOWER}]', text[match.end():match.end() + 3]):
            return 'group', match.end(), match.group(0)
    return None


def _separated_authors(text: str) -> Optional[Tuple[List[str], int, int]]:
    """``(authors, number of persons, end)`` for a list that ends in ``. ``."""
    authors: List[str] = []
    persons = pos = 0
    while len(authors) < _MAX_AUTHORS:
        found = _match_author(text, pos, separated=True)
        if not found:
            return None
        kind, pos, raw = found
        authors.append(_clean_author(raw))
        persons += kind == 'person'
        end = _LIST_END_RE.match(text, pos)
        if end:
            return authors, persons, end.end()
        separator = _SEPARATOR_RE.match(text, pos)
        if separator:
            pos = separator.end()
        elif kind == 'person' and re.match(r'\s+et\.?\s{0,2}al\b', text[pos:pos + 12], re.IGNORECASE):
            pos += len(text[pos:]) - len(text[pos:].lstrip())  # "Alder B et al."
        else:
            return None
    return None


def read_author_list(text: str) -> List[str]:
    """The authors in *text* when all of it is a Vancouver author list, else []."""
    text = (text or '').strip().rstrip('.,;: ')
    if not text or len(text) > MAX_LENGTH:
        return []
    found = _separated_authors(text + '. ')
    if found and found[2] >= len(text):
        return found[0]
    authors: List[str] = []
    pos = 0
    while pos < len(text) and len(authors) < _MAX_AUTHORS:
        match = _match_author(text, pos, separated=False)
        if not match:
            return []
        authors.append(_clean_author(match[2]))
        pos = match[1] + len(text[match[1]:]) - len(text[match[1]:].lstrip())
    return authors


def _lowercase_words(text: str) -> int:
    return sum(1 for word in text.split() if word[0].islower())


def _known_journal(name: str) -> bool:
    from refchecker.utils.nlm_journals import journal_ids
    return bool(journal_ids(name.strip(' .,;')))


def is_journal_before_locator(segment: str, after: str) -> bool:
    """*segment* stands where the journal does: directly before ``year;volume``."""
    if not re.match(_LOCATOR, after):
        return False
    name = segment.strip(' .')
    return (_lowercase_words(name) < 3 or bool(re.search(r'\b(?:journal|annals|archives)\b', name, re.IGNORECASE))
            or _known_journal(name))


_JOURNAL_ONLY_RE = re.compile(
    rf'(?P<journal>[^;:]{{2,150}}?)[.,]?\s+(?P<year>{_YEAR})[a-z]?(?:\s+[A-Z][A-Za-z\- ]{{2,14}}\d{{0,2}})?\s*;\s*'
    r'(?:Suppl\s*)?\w{0,8}\s*(?:\([^)]{1,30}\))?\s*(?::\s*[A-Za-z]?\d[\w\s,\-\u2013]{0,30})?[.\s]*')


def journal_and_place(text: str) -> Optional[Tuple[str, int]]:
    """``(journal, year)`` when *text* holds only a journal, year, volume and pages.

    PubMed's reference lists hold such entries: ``J Example Radiol. 1999
    Jun;39(6):467-71``. They name neither authors nor a title.
    """
    match = _JOURNAL_ONLY_RE.fullmatch(_TRAILING_DOI_RE.sub('', (text or '')[:MAX_LENGTH]).strip())
    if not match:
        return None
    journal = match.group('journal').strip(' .,')
    if not re.match(rf'[{_UPPER}]', journal):
        return None
    # "Alder B. J Example Radiol. 2015;10:1" names an author too.
    if re.search(r'[.,]\s', journal) and not _known_journal(journal):
        return None
    if _lowercase_words(journal) >= 3 and not _known_journal(journal):
        return None
    return journal, int(match.group('year'))


def _split_title(rest: str) -> Tuple[str, str]:
    """``(title, journal and the remainder)`` of the text after the author list."""
    quoted = re.match(r'["\u201c](?P<title>[^"\u201c\u201d]{4,600})["\u201d](?P<after>.*)$', rest)
    if quoted:
        title, after = quoted.group('title'), quoted.group('after')
        # Quotes mark the title only when they hold all of it.
        if title.rstrip()[-1:] in '.,?!' or not after.strip() or re.match(r'\s*[.,;]|\s+In\b', after):
            return title, after.lstrip(' .,;')
    bracketed = re.match(r'\[(?P<title>[^\[\]]{8,600})\]\s*\.?\s+(?P<after>\S.*)$', rest)
    if bracketed and re.search(r'\s', bracketed.group('title')):
        return bracketed.group('title'), bracketed.group('after')

    ends = [match.end(1) for match in _BOUNDARY_RE.finditer(rest)]
    for index, end in enumerate(ends):
        core = rest[:end].rstrip('.?! ')
        after = rest[end:].lstrip(' "\u201d')
        if len(core) < 4 or _ABBREVIATION_END_RE.search(core[-10:]):
            continue
        if _NUMBERED_PART_RE.search(core):
            continue  # "FABLE guidelines: 7. Rating the quality ..."
        following = rest[end:ends[index + 1]].strip() if index + 1 < len(ends) else ''
        following_after = rest[ends[index + 1]:].lstrip() if index + 1 < len(ends) else ''
        if re.search(rf'(?:^|[\s.])[{_UPPER}]$', core) and not re.match(_LOCATOR, following_after):
            # "Response to J. Alder": an initial, unless what follows it is
            # the journal ("... and vitamin D. J Example Radiol. 2015;10").
            continue
        if rest[end - 1] in '?!' and _lowercase_words(following) >= 2 and not re.match(_LOCATOR, following_after) \
                and _LOCATOR_RE.search(following_after):
            continue  # "Do shunts work? A fictional audit of outcomes. J Example ..."
        if is_journal_before_locator(rest[:end], after):
            return '', rest
        return rest[:end], after
    return rest, ''


def _parse_separated(body: str) -> Optional[VancouverCitation]:
    found = _separated_authors(body)
    if not found:
        return None
    authors, persons, end = found
    rest = body[end:].strip()
    if persons < 2 and not (persons == 1 and _LOCATOR_RE.search(rest)):
        return None
    if re.match(rf'\(?{_YEAR}[a-z]?\)?(?:[.,:]|\s)(?!\s*;)', rest) and not re.match(_LOCATOR, rest):
        return None  # "Authors. 2018. Title." has its own layout
    if re.match(_LOCATOR, rest):
        return VancouverCitation(authors, '', '', None)
    if not rest:
        return None
    title, venue = _split_title(rest)
    locator = _LOCATOR_RE.search(venue)
    return VancouverCitation(authors, title, venue[:locator.start()] if locator else venue, None)


_TRAILING_DOI_RE = re.compile(r'\s*\b(?:doi:?\s{0,2})?(?:https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S{1,200}\s*$', re.IGNORECASE)
_RUN_TOGETHER_TAIL_RE = re.compile(rf'\s(?P<year>{_YEAR})(?:\s+[A-Za-z]?\d{{1,6}}[A-Za-z]?(?:\s?[-\u2013]\s?[A-Za-z]?\d{{1,6}})?){{1,4}}\s*$')


#: "N Engl J Med", "AJR Am J Roentgenol", "Eur J Radiol".
_BEFORE_J = frozenset('N Engl Am AJR Br Eur World Int Can Scand Indian Jpn Chin Korean Aust Asian Arab Acad Clin'.split())


def _split_run_together(head: str) -> Tuple[str, str]:
    """Title and journal of ``Title words J Example Radiol`` (no punctuation)."""
    bracketed = re.match(r'\[(?P<title>[^\[\]]{4,600})\]\s*(?P<journal>.*)$', head)
    if bracketed:
        return bracketed.group('title'), bracketed.group('journal')
    words = head.split()
    start = len(words)
    while start and re.match(rf'[{_UPPER}(&]|of$|and$|the$', words[start - 1]):
        start -= 1
    while start < len(words) and words[start][0].islower():
        start += 1
    # The longest journal name at the end that the NLM catalogue knows, else
    # the text from "J" and the words that stand before it in journal names.
    for index in range(start, len(words)):
        if _known_journal(' '.join(words[index:])):
            start = index
            break
    else:
        run = words[start:]
        if 'J' in run:
            first = run.index('J')
            while first and run[first - 1] in _BEFORE_J:
                first -= 1
            start += first
    title = ' '.join(words[:start])
    if _lowercase_words(title) < 2:
        return '', head
    return title, ' '.join(words[start:])


def _parse_run_together(body: str) -> Optional[VancouverCitation]:
    core = _TRAILING_DOI_RE.sub('', body).strip().rstrip('.')
    if re.search(r'[,;.]\s', core):
        return None
    tail = _RUN_TOGETHER_TAIL_RE.search(core)
    if not tail:
        return None
    head = core[:tail.start()].strip()
    authors: List[str] = []
    persons = pos = 0
    while len(authors) < _MAX_AUTHORS:
        found = _match_author(head, pos, separated=False)
        if not found:
            break
        kind, end, raw = found
        authors.append(_clean_author(raw))
        persons += kind == 'person'
        pos = end + len(head[end:]) - len(head[end:].lstrip())
    if persons < 2:
        return None
    title, journal = _split_run_together(head[pos:].strip())
    return VancouverCitation(authors, title, journal, int(tail.group('year')))


# ", discussion 485-486", ", quiz 562", ", v": what may follow the pages.
_AFTER_PAGES = r'(?:\s?[.,]{1,2}\s?(?:[A-Za-z]{1,12}\s?)?[\w\u2013\-]{0,12}){0,3}[.\s]*$'
# "201525(3):123-130": year, volume, issue and pages without the marks between them.
_FUSED_PLACE_RE = re.compile(
    r'(?<!\d)(?P<year>(?:19|20)\d{2})(?P<volume>\d{1,4})\s?(?:\((?P<issue>[^()]{1,30})\))?\s?:\s?'
    r'(?P<first>[A-Za-z]{0,2}\d{1,7}[A-Za-z]?)(?:\s?[-\u2013]\s?(?P<last>[A-Za-z]{0,2}\d{1,7}[A-Za-z]?))?' + _AFTER_PAGES)
# "199918304401-408" and "202194(1119):2.02E7": only the year can be told.
_FUSED_DIGITS_RE = re.compile(
    r'(?<![\d\u2013\-])(?P<year>(?:19|20)\d{2})(?:\d{4,12}(?:\s?[-\u2013]\s?[A-Za-z]?\d{1,7})?|\d{1,8}[A-Za-z]{1,2}\d{2,9}|\s?\(e-?pub[^()]{0,40}\)|\d{1,4}\s?(?:\([^()]{1,30}\))?\s?:\s?\d[\w.]{0,14})'
    + _AFTER_PAGES, re.IGNORECASE)
# "1361217-12182020": volume, first page, last page and year.
_SEPARATE_YEAR_RE = re.compile(rf'\({_YEAR}[a-z]?\)|\b{_YEAR}[a-z]?\s?;|[,;]\s?{_YEAR}[.\s]*$')
_YEAR_BEFORE_MARK_RE = re.compile(rf'\b{_YEAR}[a-z]?\s?[.,:]')
_FUSED_YEAR_LAST_RE = re.compile(
    r'(?<=[\sA-Za-z.)])\d{2,12}(?:\s?\([^()]{1,30}\))?(?:\s?:\s?[A-Za-z]?\d{1,7})?\s?[-\u2013]\s?[A-Za-z]?\d{1,7}(?P<year>(?:19|20)\d{2})[.\s]*$')
#: "Birch D, Jr, Cedar E": the comma before the suffix is not the end of an author.
_JUNIOR_RE = re.compile(r'\.?,\s?(?=(?:Jr|Sr|II|III|IV|2nd|3rd|4th)\b\.?\s*[,;:.])')
_SPACED_INITIALS_RE = re.compile(rf'(?<=\s[{_UPPER}])\s(?=[{_UPPER}]{{1,2}}(?:[\s,;.]|$))|(?<=\s[{_UPPER}]{{2}})\s(?=[{_UPPER}](?:[\s,;.]|$))')
_TITLE_START_RE = re.compile(rf'\s?(?=["\u201c\[]?(?:[{_UPPER}][\w\'\u2019\-]*[{_LOWER}]|[{_UPPER}]{{2}}|A\s|\d))')


class FusedCitation(NamedTuple):
    """What a run-together citation holds. Volume and pages stay '' when they cannot be told apart."""
    authors: List[str]
    title: str
    journal: str
    year: int
    volume: str = ''
    issue: str = ''
    first_page: str = ''
    last_page: str = ''


def _join_initials(text: str) -> str:
    """``Alder B C, Birch D, Jr, Cedar Eet al`` -> ``Alder BC, Birch D Jr, Cedar E, et al``."""
    text = re.sub(r'(?<=\s[A-Z])(?=et\s?al\b)', ', ', text)
    text = _JUNIOR_RE.sub(' ', text)
    for _ in range(3):
        text = _SPACED_INITIALS_RE.sub('', text)
    return text


def _text_after(original: str, joined: str, end: int) -> str:
    """What follows position *end* of *joined* in the text before its initials were joined."""
    left = sum(1 for char in joined[:end] if char not in ' ,')
    for position, char in enumerate(original):
        if not left:
            return original[position:].strip()
        left -= char not in ' ,'
    return ''


def _fused_author_list(text: str) -> List[str]:
    """The authors in *text* when all of it is an author list, commas or not; a group may follow a semicolon."""
    people, _, groups = text.strip(' .,;').partition(';')
    people = re.sub(r'(?<=[^,;\s])\s+(?=et\.?\s?al$)', ', ', people.strip(), flags=re.IGNORECASE)
    authors = read_author_list(people)
    return authors + [name.strip() for name in groups.split(';') if name.strip()] if authors else []


def _fused_authors(text: str) -> Tuple[List[str], str]:
    """``(authors, rest)`` of ``Alder B C, Birch D.Title`` and ``Alder B C Birch D Title``."""
    original, text = text, _join_initials(text)
    for dot in re.finditer(r'\.(?:\s?:)?|:', text):
        if _TITLE_START_RE.match(text, dot.end()):
            authors = _fused_author_list(text[:dot.start()])
            if authors:
                return authors, _text_after(original, text, dot.end())
    authors, pos, persons = [], 0, 0
    while len(authors) < _MAX_AUTHORS:
        found = _match_author(text, pos, separated=False)
        if not found or re.search(r'\s[A-Z]{2,4}$', found[2]) and found[2] in original:
            break  # "Ankle MR" opens the title when initials are written apart
        authors.append(_clean_author(found[2]))
        persons += found[0] == 'person'
        pos = found[1] + len(re.match(r'(?:\s*(?:Jr|Sr|II|III|IV)\b)?\s*', text[found[1]:]).group())
    if persons >= 2 or persons == 1 and re.search(r'\s[A-Z]{2,4}$', authors[0]):
        return authors, _text_after(original, text, pos)
    group = re.match(rf'(?P<name>[{_UPPER}][^.;:?!]{{3,120}})\.(?=[{_UPPER}])', text)
    return ([group['name']], _text_after(original, text, group.end())) if group else ([], original)


def _fused_title_and_journal(text: str) -> Optional[Tuple[str, str]]:
    """Title and journal of ``Title words J Example Radiol``, or None when the border cannot be told."""
    words = text.split()
    starts = [index for index in range(max(0, len(words) - 14), len(words))
              if (words[index][0].isupper() or words[index][0] == '(') and _known_journal(' '.join(words[index:]))][:1]
    # "J Example Med": the catalogue may know only its last word.
    marker = max((index for index, word in enumerate(words) if word == 'J'), default=0)
    if marker and len(words) - marker <= 8 and all(re.match(rf'[{_UPPER}(&]|(?:of|and|the)$', word) for word in words[marker:]):
        while marker and words[marker - 1] in _BEFORE_J:
            marker -= 1
        starts.append(marker)
    if not starts:
        return None
    index = min(starts)
    title, journal = ' '.join(words[:index]), ' '.join(words[index:])
    return (title, journal) if len(title.split()) >= 2 or len(title) >= 8 else None


def read_fused_citation(text: str) -> Optional[FusedCitation]:
    """Read a citation whose year, volume and pages run together, or None when *text* is not one.

    Some deposited lists lost what stood between the fields::

        Alder B C, Birch D E.Outcomes of an imaginary graft J Example Radiol 201525(3):123\u2013130.

    The title ends where a journal of the NLM catalogue, or a name that starts
    with "J", begins. When neither is found the title stays empty: a title with
    the journal and digits attached would be searched for and not found.
    """
    body = (text or '').strip()
    if not body or len(body) > MAX_LENGTH:
        return None
    core = _TRAILING_DOI_RE.sub('', body)
    place = _FUSED_PLACE_RE.search(core)
    tail = place or _FUSED_YEAR_LAST_RE.search(core) or _FUSED_DIGITS_RE.search(core)
    if not tail or _SEPARATE_YEAR_RE.search(core) or not place and _YEAR_BEFORE_MARK_RE.search(core[:tail.start()]):
        return None  # "(2001) Title. J Example 276: 32008-32015": those are pages
    authors, rest = _fused_authors(core[:tail.start()])
    # The full stop between title and journal may have lost its space ("adults.J Example").
    split = _fused_title_and_journal(re.sub(rf'(?<=[{_LOWER})\]][.?!])(?=[{_UPPER}])', ' ', rest).strip(' .,;'))
    if not split or not authors and re.search(r'\bet\.?\s?al\b', rest):
        # "Title. J Example 36:1-9": the general parser finds the border.
        return None if re.search(rf'[{_LOWER}\d)\]][.?!]\s+[{_UPPER}]', rest) else FusedCitation(authors, '', '', int(tail['year']))
    title, journal = split[0].strip(' .:'), split[1].strip(' .,;')
    if not place:
        return FusedCitation(authors, title, journal, int(tail['year']))
    return FusedCitation(authors, title, journal, int(place['year']), place['volume'], place['issue'] or '', place['first'], place['last'] or '')


def space_author_list(text: str) -> str:
    """*text* with the author list of ``Alder B C, Birch D.Title. J Example ...`` set right; else unchanged."""
    joined = _join_initials((text or '')[:MAX_LENGTH])
    for dot in re.finditer(r'\.', joined):
        if _TITLE_START_RE.match(joined, dot.end()) and is_author_list(joined[:dot.start()]) and read_author_list(joined[:dot.start()]):
            fixed = f'{joined[:dot.end()]} {_text_after(text, joined, dot.end())}'
            return fixed if fixed != text else text
    return text


def parse_vancouver(body: str) -> Optional[VancouverCitation]:
    """Parse *body* as a Vancouver citation, or None when it is not one."""
    if not body or len(body) > MAX_LENGTH:
        return None
    return _parse_separated(body) or _parse_separated(_JUNIOR_RE.sub(' ', body)) or _parse_run_together(body)
