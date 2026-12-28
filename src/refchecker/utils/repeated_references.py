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
    authors = entry.get('authors') or []
    first = authors[0] if isinstance(authors, list) and authors else authors if isinstance(authors, str) else ''
    if isinstance(first, dict):
        first = first.get('name') or ''
    folded = ''.join(ch for ch in unicodedata.normalize('NFKD', str(first).casefold()) if not unicodedata.combining(ch))
    return frozenset(re.findall(r'[^\W\d_]{3,}', folded))


def same_work(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Same title, and nothing that tells the works apart.

    'Editorial' by two authors in two years, or one title with two DOIs, are
    two works (or one of them has the wrong DOI, which has to be checked).
    """
    title = _letters(a.get('title'))
    if not title or title != _letters(b.get('title')):
        return False
    doi_a, doi_b = _doi(a), _doi(b)
    if doi_a and doi_b:
        return doi_a == doi_b
    year_a, year_b = str(a.get('year') or ''), str(b.get('year') or '')
    name_a, name_b = _first_author(a), _first_author(b)
    years = [int(year[:4]) for year in (year_a, year_b) if year[:4].isdigit()]
    if len(years) == 2 and abs(years[0] - years[1]) > 1:
        return False      # a yearly report; a preprint and its journal version are a year apart at most
    other_year = len(years) == 2 and years[0] != years[1]
    other_author = bool(name_a and name_b and not name_a & name_b)
    # A short title ('Introduction') is no evidence on its own.
    return not (other_author and (other_year or len(title) < 20))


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
