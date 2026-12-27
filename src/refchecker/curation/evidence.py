"""What a viewer needs to show the source of one cell.

For a PDF: the page and the rectangles of the quoted characters, taken from
the file the value was read from. For XML and sheets: the passage or the
cells around the value. A position is never guessed; when there is none,
``note`` says why.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from refchecker.curation.run import RunFolder
from refchecker.retrieval import pdftext
from refchecker.retrieval.models import Block, Document, SourceFile

ROWS_AROUND = 5
COLUMNS_AROUND = 3


def find_cell(record: Dict[str, Any], row_id: str, field_name: str) -> Optional[Dict[str, Any]]:
    row = next((item for item in record.get('rows') or [] if item['row_id'] == row_id), None)
    return row['cells'].get(field_name) if row else None


def _table_excerpt(block: Block, row: int, col: int) -> Dict[str, Any]:
    """The cell with its neighbours, plus the header rows above it."""
    rows = sorted({cell['row'] for cell in block.cells})
    columns = sorted({cell['col'] for cell in block.cells})
    at_row, at_column = rows.index(row), columns.index(col)
    near = rows[max(0, at_row - ROWS_AROUND):at_row + ROWS_AROUND + 1]
    if block.sheet:
        heads = rows[:1]
    else:
        heads = [index for index in rows if index < row and all(
            cell.get('header') for cell in block.cells if cell['row'] == index)]
    shown_rows = sorted(set(heads[:4]) | set(near))
    shown_columns = sorted({columns[0]} | set(columns[max(0, at_column - COLUMNS_AROUND):at_column + COLUMNS_AROUND + 1]))
    by_place = {(cell['row'], cell['col']): cell for cell in block.cells if cell['row'] in set(shown_rows)}

    def letter(index: int) -> str:
        text = ''
        index += 1
        while index:
            index, rest = divmod(index - 1, 26)
            text = chr(65 + rest) + text
        return text

    return {
        'kind': 'table', 'sheet': block.sheet, 'label': block.table_label, 'caption': block.caption, 'footnotes': block.footnotes,
        'columns': [letter(index) if block.sheet else '' for index in shown_columns],
        'rows': [{
            'label': str(index + 1) if block.sheet else '',
            'cells': [{'text': (by_place.get((index, column)) or {}).get('text', ''),
                       'header': bool((by_place.get((index, column)) or {}).get('header')) or index in heads,
                       'target': (index, column) == (row, col)} for column in shown_columns],
        } for index in shown_rows],
        'rows_total': len(rows),
    }


def _text_excerpt(document: Document, block: Block, text: str, cell: Dict[str, Any]) -> Dict[str, Any]:
    same = [item for item in document.blocks if item.file_id == block.file_id and item.kind in ('text', 'heading', 'caption')]
    position = next((index for index, item in enumerate(same) if item.id == block.id), None)
    before = same[position - 1].text if position else ''
    after = same[position + 1].text if position is not None and position + 1 < len(same) else ''
    return {'kind': 'text', 'heading': block.section, 'before': before, 'text': text, 'after': after,
            'start': cell['char_start'], 'end': cell['char_end'],
            'value_start': cell['value_start'], 'value_end': cell['value_end']}


def cell_evidence(folder: RunFolder, record: Dict[str, Any], cell: Dict[str, Any]) -> Dict[str, Any]:
    """Evidence for one stored cell."""
    files = [SourceFile.from_dict(item) for item in record.get('files') or []]
    info = next((item for item in files if item.file_id == cell['file_id']), None)
    result: Dict[str, Any] = {
        'cell': cell, 'file': info.to_dict() if info else None, 'page': cell['page'], 'rects': [], 'value_rects': [],
        'excerpt': None, 'note': '', 'can_show_pdf': False}
    if info is None:
        main = next((item for item in files if item.role == 'main'), None)
        if main is not None:
            stored = folder.read_source(main)
            result.update(file=main.to_dict(), can_show_pdf=main.kind == 'pdf' and stored is not None)
        result['note'] = 'There is no location to show, because the quoted text was not found in the source.'
        if cell.get('occurrences'):
            result['note'] = 'There is no single location to show: the quoted text appears in more than one place.'
        elif cell['status'] == 'not_found':
            result['note'] = 'The model reported no value for this field.'
        return result
    data = folder.read_source(info)
    if data is None:
        result['note'] = 'The source file is no longer stored, or it was changed. The quoted text and location are kept below.'
        return result
    document = folder.document(record['paper_id'])
    block = next((item for item in document.blocks if item.id == cell['block_id']), None) if document else None
    if block is None:
        result['note'] = 'The text this value was read from is no longer stored.'
        return result
    in_cell = cell['part'] == 'cell'
    if info.kind == 'pdf':
        result['can_show_pdf'] = True
        place = (cell['row'], cell['col']) if in_cell else None
        text = next((item['text'] for item in block.cells if (item['row'], item['col']) == place), '') if in_cell else block.text
        if cell['part'] in ('cell', 'text') and cell['page']:
            earlier = [item for item in document.blocks if item.kind == 'table' and item.file_id == block.file_id
                       and item.page == block.page]
            table_index = next((index for index, item in enumerate(earlier) if item.id == block.id), 0)

            def rects(start: Optional[int], end: Optional[int]) -> List[Dict[str, float]]:
                if start is None or end is None:
                    return []
                return pdftext.locate(data, cell['page'], block.id, start, end, text[start:end], place, table_index)

            result['rects'] = rects(cell['char_start'], cell['char_end'])
            result['value_rects'] = rects(cell['value_start'], cell['value_end'])
        if not result['rects']:
            result['note'] = f"This text was found on PDF page {cell['page']} but could not be marked on the page image."
        return result
    if in_cell:
        result['excerpt'] = _table_excerpt(block, cell['row'], cell['col'])
    else:
        text = {'text': block.text, 'caption': block.caption, 'footnotes': block.footnotes}[cell['part']]
        result['excerpt'] = _text_excerpt(document, block, text, cell)
    if info.kind == 'jats':
        result['note'] = 'This source is XML, so it has sections but no page numbers.'
    return result
