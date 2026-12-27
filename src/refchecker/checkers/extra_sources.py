"""Optional sources a user can turn on. All are off by default.

They are asked last, after the standard sources found no match, so with none
enabled no request, answer or verdict changes. Their negative answers are
recorded, but count toward ``--not-found-min-sources`` only when
``--not-found-sources`` names them: Europe PMC holds PubMed's records, so the
two are not independent.

Looked at and left out (2026-12-27): CiNii Research requires a registered
application id (https://support.nii.ac.jp/en/cir/r_opensearch); J-STAGE
requires an approved application for any commercial use and forbids keeping
its data on a server for 24 hours or more, which exports and the Seen
References library do (https://www.jstage.jst.go.jp/static/pages/WebAPI/-char/ja).
"""

from __future__ import annotations

from typing import Any, Dict, List, NamedTuple, Tuple

from refchecker.utils.source_trace import OPTIONAL_SOURCES


class ExtraSource(NamedTuple):
    label: str
    hint: str
    module: str
    class_name: str


EXTRA_SOURCES: Dict[str, ExtraSource] = {
    'europe_pmc': ExtraSource('Europe PMC', 'Life-science articles, preprints and some books.',
                              'europe_pmc', 'EuropePMCReferenceChecker'),
    'open_library': ExtraSource('Open Library', 'Books.', 'open_library', 'OpenLibraryReferenceChecker'),
}
assert set(EXTRA_SOURCES) == OPTIONAL_SOURCES

#: Why other suggested sources are not offered.
EXCLUDED_SOURCES = {
    'cinii_research': 'CiNii Research is not included: its API requires a registered application id.',
    'j_stage': 'J-STAGE is not included: its API terms require an approved application for commercial use and '
               'do not allow keeping its data for 24 hours or more, as exports do.',
}


def parse_extra_sources(value: Any) -> Tuple[str, ...]:
    """Parse ``--extra-sources``: names from :data:`EXTRA_SOURCES`, comma-separated.

    Raises ``ValueError`` naming the first unknown entry.
    """
    if not value:
        return ()
    names: List[str] = []
    for item in value.split(',') if isinstance(value, str) else value:
        name = str(item).strip().lower().replace('-', '_').replace(' ', '_')
        name = {'europepmc': 'europe_pmc', 'openlibrary': 'open_library', 'jstage': 'j_stage',
                'cinii': 'cinii_research'}.get(name, name)
        if not name or name == 'none':
            continue
        if name in EXCLUDED_SOURCES:
            raise ValueError(EXCLUDED_SOURCES[name])
        if name not in EXTRA_SOURCES:
            raise ValueError(f'Unknown source "{str(item).strip()}". Use one of: {", ".join(EXTRA_SOURCES)}.')
        if name not in names:
            names.append(name)
    return tuple(names)


def describe_extra_sources() -> List[Dict[str, str]]:
    """Name, label and hint of each source, for the settings and forms."""
    return [{'name': name, 'label': source.label, 'hint': source.hint} for name, source in EXTRA_SOURCES.items()]
