"""Spreadsheets and delimited files to table blocks, one per sheet."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Dict, List, Tuple

from refchecker.retrieval.models import Block

MAX_SHEETS = 100
MAX_CELLS = 200_000
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_RATIO = 100

_GENE_DATE = re.compile(r'^(?:\d{1,2}-(?:Mar|Sep|Dec|Oct|Apr|Feb)|(?:Mar|Sep|Dec|Oct|Apr|Feb)-\d{1,2})$', re.I)


class UnsupportedSheet(ValueError):
    """A spreadsheet this tool does not read."""


def check_zip(data: bytes, *, max_members: int = 10_000) -> zipfile.ZipFile:
    """Open a zip after checking member count, unpacked size and ratio."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise UnsupportedSheet('the file is damaged or encrypted') from exc
    infos = archive.infolist()
    total = sum(info.file_size for info in infos)
    if len(infos) > max_members:
        raise UnsupportedSheet(f'the archive has more than {max_members} files')
    if total > MAX_UNPACKED_BYTES:
        raise UnsupportedSheet(f'the archive unpacks to more than {MAX_UNPACKED_BYTES // (1024 * 1024)} MB')
    if total > 10 * 1024 * 1024 and total > MAX_RATIO * max(1, len(data)):
        raise UnsupportedSheet('the archive is compressed far more than normal files are')
    return archive


def _is_date_format(number_format: str) -> bool:
    from openpyxl.styles.numbers import is_date_format
    return bool(is_date_format(number_format or ''))


def _display(value: Any, number_format: str) -> Tuple[str, str]:
    """``(text, note)`` for a stored value. The note is set when the format changes the meaning."""
    if isinstance(value, bool):
        return ('TRUE' if value else 'FALSE'), ''
    if isinstance(value, datetime):
        text = value.date().isoformat() if value.time() == time(0) else value.isoformat(sep=' ')
        return text, f'date cell, format {number_format}'
    if isinstance(value, date):
        return value.isoformat(), f'date cell, format {number_format}'
    if isinstance(value, (int, float)):
        exact = Decimal(repr(value))
        if '%' in (number_format or ''):
            return f'{(exact * 100).normalize():f}%', f'stored as {value!r}, format {number_format}'
        return (repr(value) if 'e' in repr(value).lower() else f'{exact:f}'), ''
    return str(value).strip(), ''


def xlsx_blocks(data: bytes, file_id: str = '', prefix: str = '') -> Tuple[List[Block], List[Dict[str, Any]]]:
    """Every sheet as a table block, and one record per sheet of what was read."""
    try:
        return _xlsx_blocks(data, file_id, prefix)
    except UnsupportedSheet:
        raise
    except Exception as exc:
        # The XML inside a workbook is parsed while its rows are read, by one of
        # several parsers with their own error types.
        raise UnsupportedSheet(f'the workbook is damaged ({type(exc).__name__})') from exc


def _xlsx_blocks(data: bytes, file_id: str, prefix: str) -> Tuple[List[Block], List[Dict[str, Any]]]:
    try:
        import openpyxl
        from openpyxl.utils import get_column_letter
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError as exc:
        raise UnsupportedSheet('reading .xlsx needs the openpyxl package') from exc
    check_zip(data).close()
    try:
        values = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        formulas = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except (InvalidFileException, KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
        raise UnsupportedSheet('the workbook could not be opened') from exc
    blocks: List[Block] = []
    record: List[Dict[str, Any]] = []
    left = MAX_CELLS
    try:
        for index, name in enumerate(values.sheetnames, start=1):
            sheet = values[name]
            if index > MAX_SHEETS or left <= 0 or not hasattr(sheet, 'iter_rows'):
                reason = 'chart sheet' if not hasattr(sheet, 'iter_rows') else 'the limit of sheets or cells was reached'
                record.append({'sheet': name, 'read': False, 'reason': reason, 'state': sheet.sheet_state})
                continue
            sheet.reset_dimensions()
            source = formulas[name]
            source.reset_dimensions()
            cells: List[Dict[str, Any]] = []
            rows = 0
            cut = False
            for row, formula_row in zip(sheet.iter_rows(), source.iter_rows()):
                used = False
                for cell, formula in zip(row, formula_row):
                    if cell.value is None and formula.value is None:
                        continue
                    if left <= 0:
                        cut = True
                        break
                    entry: Dict[str, Any] = {
                        'row': cell.row - 1 if cell.value is not None else formula.row - 1,
                        'col': (cell.column if cell.value is not None else formula.column) - 1,
                        'rowspan': 1, 'colspan': 1, 'header': False}
                    entry['address'] = f"{get_column_letter(entry['col'] + 1)}{entry['row'] + 1}"
                    is_formula = formula.data_type == 'f'
                    if cell.value is None:
                        entry.update(text='', note='formula, no stored result', flag='formula_without_value')
                    elif cell.data_type == 'e':
                        entry.update(text=str(cell.value), note='error value', flag='error_value')
                    else:
                        text, note = _display(cell.value, cell.number_format)
                        if is_formula:
                            note = '; '.join(part for part in ('stored result of a formula', note) if part)
                        entry.update(text=text, note=note)
                        if isinstance(cell.value, (datetime, date)) or (
                                isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool)
                                and _is_date_format(cell.number_format)):
                            entry['flag'] = 'date_cell'
                        elif isinstance(cell.value, str) and _GENE_DATE.match(text):
                            entry['flag'] = 'date_like_text'
                    cells.append(entry)
                    left -= 1
                    used = True
                rows += 1 if used else 0
                if cut:
                    break
            record.append({'sheet': name, 'read': True, 'rows': rows, 'state': sheet.sheet_state, 'cut': cut})
            if cells:
                notes = [] if sheet.sheet_state == 'visible' else [f'{sheet.sheet_state} sheet']
                blocks.append(Block(id=f'{prefix}S{index}', kind='table', sheet=name, table_label=name, file_id=file_id,
                                    section=f'Sheet {name}', cells=cells, notes=notes))
    finally:
        values.close()
        formulas.close()
    return blocks, record


def csv_blocks(data: bytes, file_id: str = '', prefix: str = '', name: str = '') -> Tuple[List[Block], List[Dict[str, Any]]]:
    """A delimited text file as one table block; the encoding and delimiter are recorded."""
    try:
        return _csv_blocks(data, file_id, prefix, name)
    except csv.Error as exc:
        raise UnsupportedSheet(f'the file is not a readable table ({exc})') from exc


def _csv_blocks(data: bytes, file_id: str, prefix: str, name: str) -> Tuple[List[Block], List[Dict[str, Any]]]:
    from openpyxl.utils import get_column_letter

    try:
        text, encoding = data.decode('utf-8-sig'), 'utf-8'
    except UnicodeDecodeError:
        text, encoding = data.decode('cp1252', errors='replace'), 'cp1252 (assumed; the file is not UTF-8)'
    try:
        delimiter = csv.Sniffer().sniff(text[:20_000], delimiters=',;\t|').delimiter
    except csv.Error:
        delimiter = '\t' if name.lower().endswith('.tsv') else ','
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    cells: List[Dict[str, Any]] = []
    rows = 0
    cut = False
    for row_index, row in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter)):
        for column, value in enumerate(row):
            if not value.strip():
                continue
            if len(cells) >= MAX_CELLS:
                cut = True
                break
            entry = {'row': row_index, 'col': column, 'rowspan': 1, 'colspan': 1, 'header': False,
                     'text': value.strip(), 'address': f'{get_column_letter(column + 1)}{row_index + 1}'}
            if _GENE_DATE.match(value.strip()):
                entry['flag'] = 'date_like_text'
            cells.append(entry)
        rows += 1
        if cut:
            break
    shown = {'\t': 'tab'}.get(delimiter, delimiter)
    record = [{'sheet': name or 'data', 'read': True, 'rows': rows, 'state': 'visible', 'cut': cut,
               'encoding': encoding, 'delimiter': shown}]
    if not cells:
        return [], record
    return [Block(id=f'{prefix}S1', kind='table', sheet=name or 'data', table_label=name or 'data', file_id=file_id,
                  section=f'File {name}' if name else 'Data file', cells=cells,
                  notes=[f'encoding {encoding}, delimiter {shown}'])], record
