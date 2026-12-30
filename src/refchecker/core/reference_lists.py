"""Reference lists the user supplies: one row per citation in a paper list.

A ``--paper-list`` file (.csv or .tsv) with a ``citation`` column does not only
name the papers, it brings their reference lists. Its identifier column names
the citing article, so the same article stands on one row per citation::

    doi,position,citation,citation_doi,citation_pmid,source,retrieved
    10.5555/a.1,1,"Roe J, Doe A. An example. J Example Stud. 2019;4(2):11-19.",,,Publisher page,2026-01-31

The format is described in docs/RESEARCH.md ("Your own reference lists").
Every problem is reported with its line and column, and nothing is checked
until the file is right.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

METHOD_SUPPLIED = 'supplied_list'
CITATION_COLUMN = 'citation'
REQUIRED_COLUMNS = (CITATION_COLUMN, 'source', 'retrieved')
OPTIONAL_COLUMNS = ('position', 'citation_doi', 'citation_pmid')
OWN_COLUMNS = REQUIRED_COLUMNS + OPTIONAL_COLUMNS
#: Problems shown at once.
_SHOWN = 10


@dataclass
class ReferenceList:
    """The supplied reference list of one citing article."""

    spec: str
    source: str
    retrieved: str
    references: List[Dict[str, Any]]
    #: The other columns of the file (venue, year, ...), as for any paper list.
    metadata: Dict[str, str] = field(default_factory=dict)

    def key(self) -> str:
        """Changes with every edit of the list, its source or its date."""
        content = [self.source, self.retrieved, self.references]
        return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode('utf-8', 'replace')).hexdigest()


def is_table(path: Any) -> bool:
    return str(path or '').lower().endswith(('.csv', '.tsv'))


def _header(text: str, delimiter: str) -> List[str]:
    return [name.strip().lower() for name in next(csv.reader(io.StringIO(text), delimiter=delimiter), [])]


def holds_reference_lists(text: str, delimiter: str = ',') -> bool:
    return CITATION_COLUMN in _header(text, delimiter)


def _reference(citation: str, doi: str, pmid: str) -> Dict[str, Any]:
    """In the shape of the lists that Crossref and PubMed give; the text is parsed later."""
    reference: Dict[str, Any] = {
        'title': '', 'authors': [], 'year': None, 'venue': '', 'journal': '',
        'url': f'https://doi.org/{doi}' if doi else '', 'doi': doi,
        'type': 'non-arxiv' if (doi or pmid) else 'other', 'raw_text': citation, 'deposit_source': METHOD_SUPPLIED,
    }
    if doi:
        reference['doi_source'] = 'cited' if doi.lower() in citation.lower() else 'supplied'
    if pmid:
        reference['pmid'] = pmid
    return reference


class _Problems:
    def __init__(self, path: str) -> None:
        self.path, self.found = path, []

    def add(self, line: int, column: str, text: str) -> None:
        self.found.append(f'line {line}, {column}: {text}')

    def raise_if_any(self) -> None:
        if self.found:
            more = len(self.found) - _SHOWN
            raise ValueError(f'{os.path.basename(self.path)}: the reference list cannot be read\n  ' + '\n  '.join(self.found[:_SHOWN])
                             + (f'\n  and {more} more' if more > 0 else ''))


def parse_reference_lists(text: str, path: str, id_columns: Sequence[str], delimiter: str = ',') -> List[ReferenceList]:
    """The lists of a file, one per citing article in the order they first appear.

    Raises ``ValueError`` naming the line and column of what is wrong.
    """
    from refchecker.core import corpus
    from refchecker.utils.doi_utils import is_valid_doi_format, normalize_doi

    problems = _Problems(path)
    header = _header(text, delimiter)
    id_column = next((name for name in id_columns if name in header), None)
    if id_column is None:
        problems.add(1, 'header', 'no column names the citing article. Add a doi column (or pmid, pmcid, id)')
    missing = [name for name in REQUIRED_COLUMNS if name not in header]
    if missing:
        problems.add(1, 'header', f"missing column(s): {', '.join(missing)}. A file with a citation column is read as "
                                  'reference lists, one citation per row')
    repeated = [name for name, count in Counter(header).items() if name and count > 1]
    if repeated:
        problems.add(1, 'header', f"column(s) given twice: {', '.join(repeated)}")
    problems.raise_if_any()

    today = dt.date.today() + dt.timedelta(days=1)  # it may be tomorrow already where the list was made
    found: Dict[str, Dict[str, Any]] = {}
    reader = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
    next(reader)
    line = reader.line_num + 1
    try:
        for cells in reader:
            start, line = line, reader.line_num + 1
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) != len(header):
                problems.add(start, 'row', f'{len(cells)} fields, but the header has {len(header)}. '
                                           'Put a citation that contains the separator in double quotes')
                continue
            row = {name: re.sub(r'\s+', ' ', cell).strip() for name, cell in zip(header, cells) if name}
            spec_text = row[id_column]
            if not spec_text:
                problems.add(start, id_column, 'empty. Every row names the citing article')
                continue
            prefix = id_column.replace('_id', '')
            if id_column in ('doi', 'pmid', 'pmcid', 'openalex_id') and not re.match(r'[a-z]+:', spec_text, re.IGNORECASE):
                spec_text = f'{prefix}:{spec_text}'
            spec_type, identifier = corpus.detect_spec_type(spec_text, allow_local=False)
            bad_doi = spec_type == corpus.SPEC_DOI and not is_valid_doi_format(identifier)
            if bad_doi or spec_type not in corpus.STRUCTURED_SPEC_TYPES | {corpus.SPEC_ARXIV}:
                problems.add(start, id_column, f'"{row[id_column]}" is not a DOI, PMID, PMCID, OpenAlex id or arXiv id')
                continue
            spec = corpus.canonical_spec(spec_type, identifier)

            doi = normalize_doi(row.get('citation_doi', ''))
            if row.get('citation_doi') and not is_valid_doi_format(doi):
                problems.add(start, 'citation_doi', f'"{row["citation_doi"]}" is not a DOI')
            pmid = re.sub(r'^pmid:\s*', '', row.get('citation_pmid', ''), flags=re.IGNORECASE)
            if pmid and not re.fullmatch(r'\d{1,9}', pmid):
                problems.add(start, 'citation_pmid', f'"{row["citation_pmid"]}" is not a PMID (1 to 9 digits)')
            if not (row['citation'] or doi or pmid):
                problems.add(start, 'citation', 'empty, and neither citation_doi nor citation_pmid is given')
            if not row['source']:
                problems.add(start, 'source', 'empty. Say where the list comes from')
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', row['retrieved']):
                    raise ValueError
                if dt.date.fromisoformat(row['retrieved']) > today:
                    problems.add(start, 'retrieved', f"{row['retrieved']} is in the future")
            except ValueError:
                problems.add(start, 'retrieved', f'"{row["retrieved"]}" is not a date like 2026-01-31')

            shared = {name: value for name, value in row.items() if name not in (id_column, *OPTIONAL_COLUMNS, CITATION_COLUMN)}
            article = found.setdefault(spec, {'line': start, 'shared': shared, 'rows': []})
            for name, value in shared.items():
                if value != article['shared'][name]:
                    problems.add(start, name, f'"{value}" differs from "{article["shared"][name]}" on line {article["line"]}, '
                                              'the first row of the same article')
            position: Optional[int] = None
            if row.get('position'):
                if re.fullmatch(r'0*[1-9]\d{0,5}', row['position']):
                    position = int(row['position'])
                else:
                    problems.add(start, 'position', f'"{row["position"]}" is not a whole number from 1')
            article['rows'].append((start, position, _reference(row['citation'], doi, pmid)))
    except csv.Error as exc:
        problems.add(line, 'row', f'not valid CSV ({exc}). A quote inside a quoted citation is written twice')
    for article in found.values():
        _check_positions(article['rows'], problems)
    problems.raise_if_any()
    if not found:
        raise ValueError(f'{os.path.basename(path)}: no citations below the header')
    return [ReferenceList(
        spec=spec, source=article['shared']['source'], retrieved=article['shared']['retrieved'],
        references=[reference for _line, _position, reference in article['rows']],
        metadata={name: value for name, value in article['shared'].items() if name not in OWN_COLUMNS},
    ) for spec, article in found.items()]


def _check_positions(rows: List[Tuple[int, Optional[int], Dict[str, Any]]], problems: _Problems) -> None:
    """Order the rows of one article by position, which must run from 1 without gaps."""
    if all(position is None for _line, position, _reference_ in rows):
        return  # the order of the file is the order of the list
    seen: Dict[int, int] = {}
    for line, position, _reference_ in rows:
        if position is None:
            problems.add(line, 'position', 'empty, but other rows of the same article have one')
        elif position in seen:
            problems.add(line, 'position', f'{position} is on line {seen[position]} already')
        else:
            seen[position] = line
    if len(seen) == len(rows) and max(seen) != len(rows):
        gap = next(number for number in range(1, max(seen) + 1) if number not in seen)
        problems.add(rows[0][0], 'position', f'the list of this article has no number {gap}. Numbers run from 1 without gaps')
    rows.sort(key=lambda row: row[1] or 0)


def read_reference_lists(path: Any) -> List[ReferenceList]:
    """The reference lists of a .csv or .tsv file; ``[]`` for any other file, an ordinary paper list included."""
    if not is_table(path):
        return []
    from refchecker.core.corpus import _ID_COLUMNS
    from refchecker.utils.text_files import read_text_file
    text = read_text_file(str(path))
    delimiter = '\t' if str(path).lower().endswith('.tsv') else ','
    if not holds_reference_lists(text, delimiter):
        return []
    return parse_reference_lists(text, str(path), _ID_COLUMNS, delimiter)


def describe(lists: Dict[str, ReferenceList]) -> Optional[Dict[str, Any]]:
    """The entry of the run manifest: where the supplied lists came from."""
    if not lists:
        return None
    origins: Dict[Tuple[str, str], List[int]] = {}
    for supplied in lists.values():
        origins.setdefault((supplied.source, supplied.retrieved), []).append(len(supplied.references))
    keys = sorted(f'{spec} {supplied.key()}' for spec, supplied in lists.items())
    return {
        'articles': len(lists), 'references': sum(len(supplied.references) for supplied in lists.values()),
        'sha256': hashlib.sha256('\n'.join(keys).encode('utf-8')).hexdigest(),
        'origins': [{'source': source, 'retrieved': retrieved, 'articles': len(counts), 'references': sum(counts)}
                    for (source, retrieved), counts in sorted(origins.items())],
    }


def as_paper(supplied: ReferenceList) -> Any:
    """The list as the result of a structured source, for the shared pipeline."""
    from refchecker.core import corpus
    spec_type, identifier = corpus.detect_spec_type(supplied.spec, allow_local=False)
    year = supplied.metadata.get('year', '')
    urls = {corpus.SPEC_DOI: 'https://doi.org/{}', corpus.SPEC_PMID: 'https://pubmed.ncbi.nlm.nih.gov/{}/',
            corpus.SPEC_PMCID: 'https://pmc.ncbi.nlm.nih.gov/articles/{}/', corpus.SPEC_OPENALEX: 'https://openalex.org/{}',
            corpus.SPEC_ARXIV: 'https://arxiv.org/abs/{}'}
    paper = corpus.StructuredPaper(
        identifier, title=supplied.metadata.get('title', ''), venue=supplied.metadata.get('venue', ''),
        year=int(year[:4]) if re.match(r'\d{4}', year) else None, canonical_url=urls[spec_type].format(identifier),
        **({spec_type: identifier} if spec_type in ('doi', 'pmid', 'pmcid') else {}))
    note = f'reference list supplied by the user (source: {supplied.source}; retrieved: {supplied.retrieved})'
    return corpus.StructuredResult(paper=paper, references=[dict(reference) for reference in supplied.references],
                                   extraction_method=METHOD_SUPPLIED, notes=[note])
