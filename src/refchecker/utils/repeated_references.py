"""Entries of a reference list that name a work listed earlier.

Every listed entry is checked and counted on every path; a repeat carries a
note (see ``error_utils.is_note``) that names the entry it repeats. Shared by
the CLI, bulk runs, the web app and the numbering audit.
"""

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence

NOTE_CODE = 'repeated_reference'
#: Key on a reference: the 1-based number of the earlier entry.
KEY = 'repeats_reference'


def _letters(text: Any) -> str:
    folded = unicodedata.normalize('NFKD', str(text or ''))
    return ''.join(ch for ch in folded.casefold() if ch.isalnum())


def _doi(entry: Dict[str, Any]) -> str:
    match = re.search(r'10\.\d{4,9}/\S+', str(entry.get('doi') or entry.get('url') or entry.get('cited_url') or '').lower())
    return match.group(0).rstrip('.,;') if match else ''


def _first_author(entry: Dict[str, Any]) -> frozenset:
    """The names of the first author without initials, or nothing when unknown."""
    authors = entry.get('authors') or []
    first = authors[0] if isinstance(authors, list) and authors else authors if isinstance(authors, str) else ''
    if isinstance(first, dict):
        first = first.get('name') or ''
    plain = ''.join(ch for ch in unicodedata.normalize('NFKD', str(first)) if not unicodedata.combining(ch))
    words = re.findall(r'[^\W\d_]+', plain)
    names = [word for word in words if not (len(word) == 1 and word.isascii()) and not (word.isupper() and len(word) <= 3)]
    return frozenset(word.casefold() for word in names or sorted(words, key=len)[-1:])


def _other_first_author(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """True when both entries name a first author and these are two people."""
    from refchecker.checkers.pubmed import _first_surname
    name_a, name_b = _first_author(a), _first_author(b)
    if not name_a or not name_b or name_a <= name_b or name_b <= name_a:
        return False
    surnames = [_letters(_first_surname(entry['authors'][:1] if isinstance(entry['authors'], list) else [entry['authors']])) for entry in (a, b)]
    return surnames[0] != surnames[1] or not surnames[0]


def _differs(a: Dict[str, Any], b: Dict[str, Any], *keys: str) -> bool:
    first, second = (next((_letters(entry[key]) for key in keys if entry.get(key)), '') for entry in (a, b))
    return bool(first and second and first != second)


def same_work(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Same title, and nothing that tells the works apart.

    One title by two first authors, in two volumes or with two DOIs is two works
    (or one entry is wrong, and then it is no repeat either). A short title
    ('Editorial') in two journals is no evidence on its own.
    """
    title = _letters(a.get('title'))
    if not title or title != _letters(b.get('title')):
        return False
    doi_a, doi_b = _doi(a), _doi(b)
    if doi_a and doi_b:
        return doi_a == doi_b
    year_a, year_b = str(a.get('year') or ''), str(b.get('year') or '')
    years = [int(year[:4]) for year in (year_a, year_b) if year[:4].isdigit()]
    if len(years) == 2 and abs(years[0] - years[1]) > 1:
        return False      # a yearly report; a preprint and its journal version are a year apart at most
    if _other_first_author(a, b) or (_differs(a, b, 'cited_volume', 'volume') and (not years or years[0] == years[-1])):
        return False
    return len(title) >= 20 or not _differs(a, b, 'venue', 'journal')


def mark_repeated_references(references: Sequence[Dict[str, Any]], cited: Optional[Sequence[Dict[str, Any]]] = None) -> int:
    """Set or clear ``repeats_reference`` on every entry; returns how many repeat an earlier one.

    *cited* gives the citation of each entry when *references* are stored results.
    """
    earlier: Dict[str, List[int]] = {}
    repeats = 0
    for position, reference in enumerate(references):
        reference.pop(KEY, None)
        citation = cited[position] if cited is not None else reference
        key = _letters(citation.get('title'))
        if not key:
            continue
        seen = earlier.setdefault(key, [])
        first = next((other for other in seen if same_work(citation, cited[other] if cited is not None else references[other])), None)
        if first is None:
            seen.append(position)
        else:
            reference[KEY] = first + 1
            repeats += 1
    return repeats


def repeat_text(number: int) -> str:
    return f'Same work as reference {number}, listed again.'


def with_repeat_note(issues: Optional[Iterable[Dict[str, Any]]], reference: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """*issues* with the note for *reference*, if it repeats an entry. The input is not changed."""
    kept = [issue for issue in issues or [] if issue.get('info_type') != NOTE_CODE]
    if reference.get(KEY):
        kept.append({'info_type': NOTE_CODE, 'info_details': repeat_text(reference[KEY]), 'note': True})
    return kept or None


def without_repeat_notes(notes: Optional[Iterable[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    return [note for note in notes or [] if note.get('code') != NOTE_CODE]


def mark_result(result: Dict[str, Any], reference: Dict[str, Any]) -> None:
    """Copy the mark of *reference* to its result, in the shape the web app stores."""
    notes = without_repeat_notes(result.get('reference_notes'))
    result.pop(KEY, None)
    if reference.get(KEY):
        result[KEY] = reference[KEY]
        notes.append({'code': NOTE_CODE, 'text': repeat_text(reference[KEY])})
    if notes or result.get('reference_notes'):
        result['reference_notes'] = notes


def refresh_result_notes(results: Sequence[Dict[str, Any]]) -> int:
    """Bring the notes of a stored result list up to date with the list as it is now."""
    cited = []
    for result in results:
        original = result.get('original_reference')
        # The current fields count: the user can edit a stored entry.
        cited.append({**(original if isinstance(original, dict) else {}),
                      **{key: result[key] for key in ('title', 'authors', 'year') if result.get(key)}})
    repeats = mark_repeated_references(results, cited)
    for result in results:
        mark_result(result, dict(result))
    return repeats


def listed_again(title: Any, kept: int, source_text: Optional[str]) -> bool:
    """True when *source_text* prints *title* more than *kept* times.

    A model that reads a long list in overlapping parts can return one entry
    twice; an entry the list really prints twice is kept.
    """
    letters = _letters(title)
    return len(letters) >= 12 and bool(source_text) and _letters(source_text).count(letters) > kept


__all__ = ['KEY', 'NOTE_CODE', 'listed_again', 'mark_result', 'mark_repeated_references', 'refresh_result_notes', 'repeat_text',
           'same_work', 'with_repeat_note', 'without_repeat_notes']
