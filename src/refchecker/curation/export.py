"""Export a run: values, one provenance line per cell, and the run manifest.

The default export has only values found in the source; every other cell is
blank and listed with its reason in the provenance. Nothing private is
written: no key, contact address, account name or local path.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Sequence, Tuple

from refchecker.__version__ import __version__
from refchecker.curation import run as runner
from refchecker.curation.schema import NUMERIC
from refchecker.curation.verify import MEANING, STATUS_LABELS, VERIFIED, count_statuses
from refchecker.retrieval.fetch import utc_now
from refchecker.retrieval.manifest import spreadsheet_text

EXPORT_FORMAT = 1
CELL_LIMIT = 32767

LIMITS = (
    MEANING,
    'Text in the paper that addresses the model can still be quoted; the quote shows where a value came from.',
    'Open-access copies and files you add are read. Scanned pages, figures and images are not.',
    'A preprint or an accepted manuscript can differ from the published article; see the version of each file.',
    'Not reported by the model does not mean that the paper has no such value.',
    'Running again can give other rows, even with the same settings.',
    'Quotes are kept short for checking. You are responsible for the licence terms when you reuse them.',
)

PROVENANCE_COLUMNS = (
    'row_id', 'field', 'paper_id', 'paper', 'exported', 'status', 'status_label', 'value', 'unit', 'printed', 'unit_printed',
    'unit_evidence', 'conversion', 'reason', 'reason_text', 'source_string', 'context', 'file_name', 'file_sha256',
    'pdf_page', 'section', 'table_label', 'sheet', 'cell_address', 'block_id', 'notes', 'also_found', 'checks',
    'row_warnings', 'schema_version',
)


def papers_of(folder: runner.RunFolder) -> List[Dict[str, Any]]:
    """Every paper of the run in the order given; unfinished ones are listed too."""
    result = []
    for entry in folder.config['papers']:
        record = folder.paper(entry['paper_id'])
        if record is None:
            record = {'paper_id': entry['paper_id'], 'spec': entry['spec'], 'label': runner.paper_label(entry),
                      'status': runner.QUEUED, 'reason': '', 'rows': [], 'parts': [], 'files': [], 'supplements': [],
                      'warnings': [], 'notice': '', 'trace': [], 'ids': {}, 'title': '', 'candidates': [],
                      'usage': runner.sum_usage([]), 'models_returned': [], 'temperature': [], 'schema_version': ''}
        # The title the user gave and the candidates for it, when one of them was chosen.
        result.append({**record, 'entered': entry.get('requested', ''), 'choices': entry.get('candidates', [])})
    return result


def _conversion_text(cell: Dict[str, Any]) -> str:
    record = cell.get('conversion') or {}
    if not record:
        return ''
    rule = record.get('formula') or f"factor {record.get('factor')}"
    text = f"{record.get('value')} {record['from']} = {record.get('result')} {record['to']} ({rule})"
    if record.get('rounded'):
        text += f"; rounded from {record['unrounded']} to the digits printed in the source"
    return text


def _paper_name(paper: Dict[str, Any]) -> str:
    ids = paper.get('ids') or {}
    return ids.get('doi') or ids.get('pmcid') or ids.get('pmid') or ids.get('arxiv_id') or paper['label']


def _notes(cell: Dict[str, Any]) -> str:
    return '; '.join(part for part in (cell.get('spread'), *cell.get('notes', [])) if part)


class Number(str):
    """A plain number with its printed digits: written as is in CSV, as a number in XLSX."""

    def value(self) -> Any:
        return float(self) if '.' in self else int(self)


def _typed(text: str, numeric: bool) -> str:
    """A :class:`Number` for a plain numeric value; text for everything else, bounds included."""
    if not numeric or not re.fullmatch(r'-?\d+(?:\.\d+)?', text):
        return text
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    if len(number.as_tuple().digits) > 15:
        return text
    return Number(text)


def build(folder: runner.RunFolder, *, include_unverified: bool = False) -> Dict[str, Any]:
    """The three tables of an export as plain data; both formats are written from this."""
    schema, papers = folder.schema, papers_of(folder)
    rows = [(paper, row) for paper in papers for row in paper['rows']]
    with_notes = {name for _paper, row in rows for name, cell in row['cells'].items() if cell.get('spread')
                  and (cell['status'] == VERIFIED or include_unverified)}
    columns = ['row_id', 'paper']
    for item in schema.fields:
        columns.append(item.name)
        if item.unit:
            columns.append(f'{item.name}__unit')
        if item.name in with_notes:
            columns.append(f'{item.name}__spread')
        if include_unverified:
            columns.append(f'{item.name}__status')
    columns += ['excluded_cells', 'source_note']
    values: List[Dict[str, Any]] = []
    provenance: List[Dict[str, Any]] = []
    excluded: Counter = Counter()
    for paper, row in rows:
        line: Dict[str, Any] = {'row_id': row['row_id'], 'paper': _paper_name(paper)}
        blank = 0
        for item in schema.fields:
            cell = row['cells'].get(item.name)
            if cell is None:
                continue
            shown = cell['display']
            if not shown and include_unverified and cell['status'] != VERIFIED:
                # The model's quote is all there is; the status column says so.
                shown = cell.get('printed') or ''
            exported = bool(shown) and (cell['status'] == VERIFIED or include_unverified)
            if cell['status'] not in (VERIFIED, 'not_found') and not exported:
                blank += 1
            if cell['status'] != VERIFIED:
                excluded[cell['reason'] or cell['status']] += 1
            line[item.name] = _typed(shown, item.type in NUMERIC) if exported else ''
            if item.unit:
                line[f'{item.name}__unit'] = (cell['unit'] or cell.get('unit_printed') or '') if exported else ''
            line[f'{item.name}__spread'] = cell.get('spread', '') if exported else ''
            line[f'{item.name}__status'] = STATUS_LABELS[cell['status']]
            provenance.append({
                'row_id': row['row_id'], 'field': item.name, 'paper_id': paper['paper_id'], 'paper': _paper_name(paper),
                'exported': 'yes' if exported else 'no', 'status': cell['status'],
                'status_label': STATUS_LABELS[cell['status']], 'value': cell['display'], 'unit': cell['unit'],
                'printed': cell['printed'], 'unit_printed': cell['unit_printed'], 'unit_evidence': cell['unit_evidence'],
                'conversion': _conversion_text(cell), 'reason': cell['reason'], 'reason_text': cell['reason_text'],
                'source_string': cell['source_string'], 'context': cell['context'], 'file_name': cell['file_name'],
                'file_sha256': cell['file_id'], 'pdf_page': cell['page'] if cell['page'] is not None else '',
                'section': cell['section'], 'table_label': cell['table_label'], 'sheet': cell['sheet'],
                'cell_address': cell['address'], 'block_id': cell['block_id'], 'notes': _notes(cell),
                'also_found': '; '.join(_place_text(place) for place in cell['also_found'] + cell['occurrences']),
                'checks': '; '.join(cell['checks']), 'row_warnings': '; '.join(row['warnings']),
                'schema_version': paper['schema_version'][:12],
            })
        line['excluded_cells'] = blank
        main = next((item for item in paper['files'] if item['role'] == 'main'), None)
        line['source_note'] = '; '.join(part for part in (
            (main or {}).get('version_note', ''), '' if paper['notice'].startswith('No notice') else paper['notice'],
            'paper partly read' if paper['status'] == runner.PARTLY_READ else '',
            *(part['reason'] for part in paper['parts'] if part['status'] == 'not_used')) if part)
        values.append(line)
    manifest = build_manifest(folder, papers, excluded, include_unverified)
    return {'columns': columns, 'values': values, 'provenance': provenance, 'manifest': manifest}


def _place_text(place: Dict[str, Any]) -> str:
    parts = [place.get('file_name'), f"PDF page {place['page']}" if place.get('page') else '', place.get('section'),
             place.get('table_label'), place.get('address')]
    return ', '.join(str(part) for part in parts if part)


def build_manifest(folder: runner.RunFolder, papers: Sequence[Dict[str, Any]], excluded: Dict[str, int],
                   include_unverified: bool) -> Dict[str, Any]:
    config, state = folder.config, folder.state()
    totals = {status: sum(1 for paper in papers if paper['status'] == status) for status in runner.PAPER_STATES}
    waiting = sum(1 for paper in papers if paper['status'] == runner.QUEUED)
    usage = runner.add_usage([paper['usage'] for paper in papers])
    cells = count_statuses(row for paper in papers for row in paper['rows'])
    not_exported = sum(count for status, count in cells.items() if status != VERIFIED)
    return {
        'export_format': EXPORT_FORMAT, 'exported_utc': utc_now(), 'title': config['title'],
        'app_version': config['app_version'], 'git_revision': config.get('git_revision', 'not known'), 'export_app_version': __version__,
        'run_status': state.get('status'), 'run_reason': state.get('reason', ''),
        'run_finished': state.get('status') == runner.RUN_COMPLETED,
        'created_utc': config['created_utc'], 'started_utc': state.get('started_utc'), 'finished_utc': state.get('finished_utc'),
        'meaning_of_found_in_source': MEANING,
        'includes_unverified_cells': include_unverified,
        'cells': cells, 'cells_not_found_in_source': not_exported, 'cells_by_reason': dict(sorted(excluded.items())),
        'papers_requested': len(papers), 'papers': {**totals, 'not_started': waiting},
        'rows': sum(len(paper['rows']) for paper in papers),
        'rows_from_model': sum(len(paper.get('raw_rows') or []) for paper in papers),
        'repeated_rows_dropped': sum(paper.get('repeats_dropped') or 0 for paper in papers),
        'rows_joined': sum(paper.get('rows_joined') or 0 for paper in papers),
        'schema': {**config['schema']}, 'schema_version': config['schema_version'],
        'provider': config['provider'], 'model_requested': config['model'],
        'models_returned': sorted({name for paper in papers for name in paper['models_returned']}),
        'custom_endpoint': config['custom_endpoint'],
        'temperature': sorted({note for paper in papers for note in paper['temperature']}),
        'options': config['options'], 'limit_changes': config.get('limit_changes', []),
        # What the rows were made with; the versions of the exporting app can differ.
        'versions': _versions_used(papers), 'export_versions': runner.versions(), 'export_git_revision': runner.app_revision(),
        'usage': {**usage, 'cost_usd': usage['cost_usd'] if usage['cost_usd'] is not None else 'unknown'},
        'paper_details': [_paper_details(paper) for paper in papers],
        'limits': list(LIMITS),
    }


def _versions_used(papers: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The versions stored with the papers: one number each, or a list when papers differ."""
    used: Dict[str, Any] = {}
    for paper in papers:
        for key, value in (paper.get('versions') or {}).items():
            used.setdefault(key, set()).add(value)
    return {key: values.pop() if len(values) == 1 else sorted(values) for key, values in used.items()}


def _paper_details(paper: Dict[str, Any]) -> Dict[str, Any]:
    keys = ('paper_id', 'status', 'reason', 'title', 'ids', 'files', 'supplements', 'warnings', 'notice', 'trace',
            'candidates', 'parts', 'schema_version', 'finished_utc', 'unknown_fields', 'versions', 'app_version',
            'git_revision', 'repeats_dropped', 'rows_joined')
    details = {key: paper.get(key) for key in keys}
    details['requested'] = paper['label']
    details['entered'] = paper['entered']
    details['rows'] = len(paper['rows'])
    cost = paper['usage']['cost_usd']
    details['usage'] = {**paper['usage'], 'cost_usd': cost if cost is not None else 'unknown'}
    return details


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

def _csv_text(columns: Sequence[str], lines: Sequence[Dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for line in lines:
        writer.writerow([line[column] if isinstance(line.get(column), Number) else spreadsheet_text(line.get(column, ''))
                         for column in columns])
    return buffer.getvalue()


def csv_files(export: Dict[str, Any]) -> Dict[str, bytes]:
    """``values.csv``, ``provenance.csv`` and ``manifest.json``; joined by row_id and field."""
    return {
        'values.csv': _csv_text(export['columns'], export['values']).encode('utf-8-sig'),
        'provenance.csv': _csv_text(PROVENANCE_COLUMNS, export['provenance']).encode('utf-8-sig'),
        'manifest.json': (json.dumps(export['manifest'], indent=2, ensure_ascii=False) + '\n').encode('utf-8'),
    }


def csv_zip(export: Dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in csv_files(export).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _flatten(value: Any, path: str = '') -> List[Tuple[str, Any]]:
    if isinstance(value, dict) and value:
        return [item for key, inner in value.items() for item in _flatten(inner, f'{path}.{key}' if path else str(key))]
    if isinstance(value, list) and value and any(isinstance(inner, (dict, list)) for inner in value):
        return [item for index, inner in enumerate(value, start=1) for item in _flatten(inner, f'{path}[{index}]')]
    if isinstance(value, list):
        return [(path, '; '.join(str(inner) for inner in value))]
    if isinstance(value, bool):
        return [(path, 'yes' if value else 'no')]
    return [(path, '' if value in (None, {}) else value)]


def xlsx(export: Dict[str, Any]) -> bytes:
    """A workbook with the sheets ``values``, ``provenance`` and ``run_manifest``."""
    import openpyxl
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    workbook = openpyxl.Workbook()
    cut: List[str] = []

    def put(sheet: Any, row: int, column: int, value: Any) -> None:
        if value is None or value == '':
            return
        cell = sheet.cell(row=row, column=column)
        if isinstance(value, Number):
            digits = len(value.partition('.')[2])
            cell.value = value.value()
            cell.number_format = '0.' + '0' * digits if digits else '0'
            return
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cell.value = value
            return
        text = ILLEGAL_CHARACTERS_RE.sub('', str(value))
        if len(text) > CELL_LIMIT:
            cut.append(f'{sheet.title}!{get_column_letter(column)}{row}')
            text = text[:CELL_LIMIT]
        cell.value = text
        cell.data_type = 's'  # text stays text: a leading = is not a formula, a gene name is not a date

    def table(sheet: Any, columns: Sequence[str], lines: Sequence[Dict[str, Any]]) -> None:
        for column, name in enumerate(columns, start=1):
            put(sheet, 1, column, name)
            sheet.cell(row=1, column=column).font = Font(bold=True)
            sheet.column_dimensions[get_column_letter(column)].width = min(48, max(12, len(name) + 2))
        for number, line in enumerate(lines, start=2):
            for column, name in enumerate(columns, start=1):
                put(sheet, number, column, line.get(name, ''))
        sheet.freeze_panes = 'B2'

    values = workbook.active
    values.title = 'values'
    table(values, export['columns'], export['values'])
    table(workbook.create_sheet('provenance'), PROVENANCE_COLUMNS, export['provenance'])
    manifest = workbook.create_sheet('run_manifest')
    lines = [{'item': key, 'value': value} for key, value in _flatten(export['manifest'])]
    table(manifest, ('item', 'value'), lines)
    if cut:
        row = manifest.max_row + 1
        put(manifest, row, 1, 'cells_cut_at_the_spreadsheet_limit')
        put(manifest, row, 2, '; '.join(cut)[:CELL_LIMIT])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def summary(folder: runner.RunFolder) -> Dict[str, Any]:
    """Counts for the end of a run; the same figures on every path."""
    papers = papers_of(folder)
    cells = count_statuses(row for paper in papers for row in paper['rows'])
    state = folder.state()
    rows = sum(len(paper['rows']) for paper in papers)
    gaps = any(paper['status'] != runner.DONE or any(part['status'] != 'read' for part in paper['parts']) for paper in papers)
    outcome = state.get('status')
    if outcome == runner.RUN_COMPLETED:
        outcome = 'no_rows' if not rows else 'finished_with_gaps' if gaps else 'finished'
    return {
        'status': state.get('status'), 'outcome': outcome, 'reason': state.get('reason', ''), 'papers': len(papers),
        'papers_with_rows': sum(1 for paper in papers if paper['rows']),
        'retryable': sum(1 for paper in papers if runner.can_retry(paper)),
        'paper_states': {status: sum(1 for paper in papers if paper['status'] == status)
                         for status in (*runner.PAPER_STATES, runner.QUEUED)},
        'rows': rows, 'cells': cells,
        'held_rows': sum(1 for paper in papers for row in paper['rows'] if row['held']),
        'usage': runner.add_usage([paper['usage'] for paper in papers]),
    }


