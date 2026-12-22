"""NLM journal catalogue: is a cited journal name the same journal as the record's?

Built from NLM's list of journals in PubMed (``J_Medline.txt``, public domain;
see ``scripts/build_nlm_journals.py``). Each journal is known by its title,
its MEDLINE abbreviation and its ISO abbreviation. Two venue strings name the
same journal when both resolve to one catalogue entry, so ``N Engl J Med`` and
``The New England journal of medicine``, ``BMJ`` and ``BMJ (Clinical research
ed.)``, or ``J Vasc Interv Radiol`` and ``Journal of vascular and
interventional radiology : JVIR`` compare equal, while ``Nature`` and
``Nature communications`` do not.

The table ships with the package (``refchecker/data/nlm_journals.tsv.gz``)
and is read once, lazily, on first use. Every path (CLI, web UI, bulk) uses
the same file, so the same inputs give the same verdicts. If the file is
missing the check answers False and venue comparison falls back to the
existing rules.
"""

from __future__ import annotations

import gzip
import logging
import os
import re
import threading
from typing import Dict, FrozenSet, Optional, Set

logger = logging.getLogger(__name__)

DATA_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'nlm_journals.tsv.gz')

_LOCK = threading.Lock()
_INDEX: Optional[Dict[str, FrozenSet[int]]] = None
_SOURCE = ''

# A trailing place or edition qualifier: "Lancet (London, England)".
_TRAILING_QUALIFIER_RE = re.compile(r'\s*\([^()]*\)\s*$')


def _normalize(name: str) -> str:
    from refchecker.utils.venue_abbreviations import _normalize_venue
    return _normalize_venue(name)


# A leading acronym before the full title: "AJR. American journal of roentgenology".
_LEADING_ACRONYM_RE = re.compile(r'^[A-Z][A-Z0-9&]{1,9}\.\s+(.{8,})$')


def _variants(title: str):
    yield title
    stripped = _TRAILING_QUALIFIER_RE.sub('', title)
    yield stripped
    for text in (title, stripped):
        if ' : ' in text:
            yield text.split(' : ', 1)[0]
        match = _LEADING_ACRONYM_RE.match(text)
        if match:
            yield match.group(1)


def _load() -> Dict[str, FrozenSet[int]]:
    global _INDEX, _SOURCE
    if _INDEX is not None:
        return _INDEX
    with _LOCK:
        if _INDEX is not None:
            return _INDEX
        index: Dict[str, Set[int]] = {}
        try:
            with gzip.open(DATA_FILE, 'rt', encoding='utf-8') as handle:
                number = 0
                for line in handle:
                    if line.startswith('#'):
                        _SOURCE = line[1:].strip()
                        continue
                    parts = line.rstrip('\n').split('\t')
                    if not parts or not parts[0]:
                        continue
                    number += 1
                    names = set(_variants(parts[0]))
                    names.update(part for part in parts[1:] if part)
                    for name in names:
                        key = _normalize(name)
                        if key:
                            index.setdefault(key, set()).add(number)
        except OSError as exc:
            logger.warning('NLM journal catalogue not available (%s); venue checks use the built-in rules only', exc)
        _INDEX = {key: frozenset(ids) for key, ids in index.items()}
        return _INDEX


def catalogue_source() -> str:
    """The catalogue's header (source and retrieval date), or '' when it could not be read."""
    _load()
    return _SOURCE


def journal_ids(venue: Optional[str]) -> FrozenSet[int]:
    """Catalogue entries *venue* names (by title, abbreviation, or title without qualifier)."""
    if not venue:
        return frozenset()
    index = _load()
    found: Set[int] = set()
    for variant in _variants(str(venue)):
        found.update(index.get(_normalize(variant), ()))
    return frozenset(found)


def same_nlm_journal(venue1: Optional[str], venue2: Optional[str]) -> bool:
    """True when both strings name one NLM catalogue journal."""
    first = journal_ids(venue1)
    return bool(first) and bool(first & journal_ids(venue2))
