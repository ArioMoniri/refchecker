"""PDF to text blocks with page numbers, and back to rectangles on the page.

The blocks of a page are built by one function from the characters PyMuPDF
reports, so the same offsets can later be turned into rectangles for the
viewer (:func:`locate`). Nothing is guessed: a string that is not at its
stored place has no rectangle.
"""

from __future__ import annotations

import io
import re
import statistics
import warnings
from typing import Any, Dict, List, Optional, Tuple

from refchecker.retrieval.jats import superscript
from refchecker.retrieval.models import Block

MAX_PAGES = 2000
MIN_PAGE_CHARS = 20
_SUPERSCRIPT_FLAG = 1
_REFERENCES = re.compile(r'^\W*(?:\d+\.?\s*)?(references|bibliography|literature cited|works cited|reference list)\W*\d*\W*$', re.I)
_AFTER_REFERENCES = re.compile(
    r'^\W*(?:[A-Z0-9]+\.?\s*)?(appendi|supplement|supporting information|figure legends|tables?\b|acknowledg|'
    r'author contributions|extended data|methods\b|annex)', re.I)
_CAPTION = re.compile(r'^(table|fig(?:ure)?|supplementary (?:table|fig(?:ure)?))\.?\s*S?\d+', re.I)


class UnreadablePdf(ValueError):
    """The bytes are not a PDF that can be opened."""


def _pymupdf() -> Any:
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                import fitz
            return fitz
        except ImportError:
            return None


def _open(data: bytes) -> Any:
    module = _pymupdf()
    if module is None:
        return None
    try:
        document = module.open(stream=data, filetype='pdf')
    except Exception as exc:  # PyMuPDF raises several unrelated types
        raise UnreadablePdf('the PDF could not be opened') from exc
    if getattr(document, 'needs_pass', False):
        document.close()
        raise UnreadablePdf('the PDF is password protected')
    return document


def _page_text_blocks(page: Any) -> List[Dict[str, Any]]:
    """Text blocks of a page as characters with boxes, lines joined by a newline."""
    result = []
    for raw in page.get_text('rawdict').get('blocks', []):
        if raw.get('type') != 0:
            continue
        chars: List[Tuple[str, Optional[tuple]]] = []
        sizes: List[float] = []
        bold = 0
        for line in raw.get('lines', []):
            if chars:
                chars.append(('\n', None))
            for span in line.get('spans', []):
                raised = bool(int(span.get('flags') or 0) & _SUPERSCRIPT_FLAG)
                for char in span.get('chars', []):
                    text = char.get('c') or ''
                    if raised:
                        text = superscript(text)
                    for piece in text:
                        chars.append((piece, tuple(char['bbox'])))
                    sizes.append(float(span.get('size') or 0))
                    bold += 1 if int(span.get('flags') or 0) & 16 or 'bold' in str(span.get('font', '')).lower() else 0
        text = ''.join(char for char, _box in chars)
        if text.strip():
            result.append({'chars': chars, 'text': text, 'bbox': tuple(raw['bbox']),
                           'size': statistics.median(sizes) if sizes else 0.0,
                           'bold': bool(sizes) and bold > len(sizes) * 0.8, 'lines': len(raw.get('lines', []))})
    return result


def _has_ruling(page: Any) -> bool:
    """True when the page draws at least two long horizontal lines or a grid of boxes."""
    across = set()
    for drawing in page.get_cdrawings():
        box = drawing.get('rect')
        if box is None:
            continue
        if drawing.get('type') and len(drawing.get('items') or []) > 200:
            continue  # a plot, not a table
        if box[2] - box[0] >= 40:
            across.add(round(box[1]))
            across.add(round(box[3]))
        if len(across) >= 3:
            return True
    return False


def _page_tables(page: Any) -> List[Dict[str, Any]]:
    """Ruled tables whose grid PyMuPDF recovers; others stay ordinary text."""
    if not _has_ruling(page):
        return []  # the table search is slow and finds nothing without lines
    try:
        found = page.find_tables()
    except Exception:  # the table finder fails on some damaged pages
        return []
    tables = []
    for table in found.tables:
        grid = table.extract()
        if len(grid) < 2 or max((len(row) for row in grid), default=0) < 2:
            continue
        filled = sum(1 for row in grid for value in row if (value or '').strip())
        if filled < 0.5 * sum(len(row) for row in grid):
            continue
        tables.append({'bbox': tuple(table.bbox), 'rows': [list(row.cells) for row in table.rows]})
    return tables


def _inside(box: tuple, outer: tuple) -> bool:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return outer[0] <= x <= outer[2] and outer[1] <= y <= outer[3]


def _cell_chars(text_blocks: List[Dict[str, Any]], box: tuple) -> List[Tuple[str, Optional[tuple]]]:
    chars: List[Tuple[str, Optional[tuple]]] = []
    for block in text_blocks:
        run = False
        for char, bbox in block['chars']:
            if bbox is None:
                if run:
                    chars.append((' ', None))
                    run = False
                continue
            if _inside(bbox, box):
                if not run and chars and chars[-1][0] != ' ':
                    chars.append((' ', None))
                chars.append((char, bbox))
                run = True
            else:
                run = False
    while chars and chars[-1][0].isspace():
        chars.pop()
    while chars and chars[0][0].isspace():
        chars.pop(0)
    return chars


def _page_layout(page: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(text blocks outside tables, tables with cell characters)`` of a page."""
    text_blocks = _page_text_blocks(page)
    tables = []
    for table in _page_tables(page):
        cells = []
        for row_index, row in enumerate(table['rows']):
            for column, box in enumerate(row):
                if box is None:
                    continue
                cells.append({'row': row_index, 'col': column, 'chars': _cell_chars(text_blocks, tuple(box))})
        tables.append({'bbox': table['bbox'], 'cells': cells})
    tables.sort(key=lambda table: (table['bbox'][1], table['bbox'][0]))
    outside = []
    for block in text_blocks:
        kept = [(char, box) for char, box in block['chars']
                if box is None or not any(_inside(box, table['bbox']) for table in tables)]
        text = ''.join(char for char, _box in kept)
        if text.strip():
            outside.append(dict(block, chars=kept, text=text))
    return outside, tables


def pdf_blocks(data: bytes, file_id: str = '', prefix: str = '') -> Tuple[List[Block], Dict[str, Any]]:
    """Blocks of a PDF and facts about it (pages, pages without text, method)."""
    document = _open(data)
    if document is None:
        return _pypdf_blocks(data, file_id, prefix)
    blocks: List[Block] = []
    empty: List[int] = []
    try:
        count = document.page_count
        layouts = []
        for index in range(min(count, MAX_PAGES)):
            outside, tables = _page_layout(document.load_page(index))
            layouts.append((index + 1, outside, tables))
            chars = sum(len(block['text'].strip()) for block in outside)
            chars += sum(len(cell['chars']) for table in tables for cell in table['cells'])
            if chars < MIN_PAGE_CHARS:
                empty.append(index + 1)
    finally:
        document.close()
    weights: Dict[float, int] = {}
    for _page, outside, _tables in layouts:
        for block in outside:
            weights[round(block['size'], 1)] = weights.get(round(block['size'], 1), 0) + len(block['text'])
    body_size = max(weights, key=lambda size: weights[size]) if weights else 0.0
    repeated: Dict[str, int] = {}
    for _page, outside, _tables in layouts:
        for text in {re.sub(r'\W+|\d+', ' ', block['text']).strip() for block in outside}:
            repeated[text] = repeated.get(text, 0) + 1
    section = ''
    in_references = False
    table_number = 0
    for page_number, outside, tables in layouts:
        pending = [(table['bbox'][1], table) for table in tables]
        for number, block in enumerate(outside, start=1):
            while pending and pending[0][0] <= block['bbox'][1]:
                table_number += 1
                blocks.append(_table_block(pending.pop(0)[1], table_number, page_number, section, file_id, prefix, outside))
            text = block['text'].strip()
            short = block['lines'] <= 2 and len(text) <= 150
            heading = short and not text.endswith(('.', ',', ';')) and re.search(r'[A-Za-z]{3}', text) and (
                block['size'] > body_size * 1.1 or block['bold'] or bool(_REFERENCES.match(text)))
            # A line printed on many pages is a running header, not a heading.
            heading = heading and repeated.get(re.sub(r'\W+|\d+', ' ', text).strip(), 0) < 3
            titled = _AFTER_REFERENCES.match(text) and len(text.split()) <= 6
            larger = heading and block['size'] > body_size * 1.1 and not re.search(r'\d{4}', text)
            lettered = heading and re.match(r'[A-Z]\.?\s+[A-Z][a-z]', text) and not re.search(r'\d', text)
            if in_references and short and not _REFERENCES.match(text) and (titled or larger or lettered):
                # What follows the list (legends, appendices) is read again. Its
                # title is known by its words, by a font larger than the text, or
                # by the letter of an appendix set in bold.
                heading, in_references = True, False
            elif heading and _REFERENCES.match(text):
                in_references = True
            if heading:
                section = re.sub(r'\s+', ' ', text)
            kind = 'heading' if heading else 'caption' if _CAPTION.match(text) else 'reference' if in_references else 'text'
            blocks.append(Block(id=f'{prefix}p{page_number}.b{number}', kind=kind, text=block['text'],
                                page=page_number, section=section, file_id=file_id))
        for _top, table in pending:
            table_number += 1
            blocks.append(_table_block(table, table_number, page_number, section, file_id, prefix, outside))
    return blocks, {'pages': count, 'pages_without_text': empty, 'method': 'pymupdf', 'pages_read': min(count, MAX_PAGES)}


def _table_block(table: Dict[str, Any], number: int, page: int, section: str, file_id: str, prefix: str,
                 outside: List[Dict[str, Any]]) -> Block:
    """A recovered table with the caption printed directly above or below it."""
    caption = label = ''
    best = 60.0
    for block in outside:
        match = _CAPTION.match(block['text'].strip())
        if not match or not match.group(0).lower().startswith(('table', 'supplementary table')):
            continue
        gap = min(abs(table['bbox'][1] - block['bbox'][3]), abs(block['bbox'][1] - table['bbox'][3]))
        if gap < best:
            best, caption, label = gap, re.sub(r'\s+', ' ', block['text'].strip()), match.group(0)
    first_row = min((cell['row'] for cell in table['cells']), default=0)
    return Block(
        id=f'{prefix}T{number}', kind='table', page=page, section=section, table_label=label, caption=caption,
        file_id=file_id,
        cells=[{'row': cell['row'], 'col': cell['col'], 'rowspan': 1, 'colspan': 1,
                'text': ''.join(char for char, _box in cell['chars']), 'header': cell['row'] == first_row}
               for cell in table['cells']])


def _pypdf_blocks(data: bytes, file_id: str, prefix: str) -> Tuple[List[Block], Dict[str, Any]]:
    """Plain page text for installs without PyMuPDF: no tables, no superscripts, no rectangles."""
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = list(reader.pages)[:MAX_PAGES]
        texts = [page.extract_text() or '' for page in pages]
        count = len(reader.pages)
    except (PyPdfError, ValueError, KeyError, TypeError, OSError) as exc:
        raise UnreadablePdf('the PDF could not be opened') from exc
    blocks: List[Block] = []
    empty = []
    in_references = False
    for number, text in enumerate(texts, start=1):
        if len(text.strip()) < MIN_PAGE_CHARS:
            empty.append(number)
        for index, part in enumerate(re.split(r'\n\s*\n', text), start=1):
            if not part.strip():
                continue
            lines = part.split('\n')
            start = next((i for i, line in enumerate(lines) if _REFERENCES.match(line.strip())), None)
            pieces = [(part, in_references)]
            if not in_references and start is not None:
                pieces = [('\n'.join(lines[:start]), False), ('\n'.join(lines[start:]), True)]
                in_references = True
            for offset, (piece, is_reference) in enumerate(pieces):
                if piece.strip():
                    suffix = 'r' if offset else ''
                    blocks.append(Block(id=f'{prefix}p{number}.b{index}{suffix}', file_id=file_id, page=number,
                                        kind='reference' if is_reference else 'text', text=piece))
    return blocks, {'pages': count, 'pages_without_text': empty, 'method': 'pypdf', 'pages_read': len(pages)}


def _line_rects(boxes: List[Optional[tuple]], width: float, height: float) -> List[Dict[str, float]]:
    rects: List[List[float]] = []
    for box in boxes:
        if box is None:
            continue
        last = rects[-1] if rects else None
        middle = (box[1] + box[3]) / 2
        if last and last[1] - 2 <= middle <= last[3] + 2 and box[0] >= last[0] - 2 and box[0] - last[2] < 40:
            last[0], last[1] = min(last[0], box[0]), min(last[1], box[1])
            last[2], last[3] = max(last[2], box[2]), max(last[3], box[3])
        else:
            rects.append(list(box))
    return [{'x': round(r[0] / width, 5), 'y': round(r[1] / height, 5), 'w': round((r[2] - r[0]) / width, 5),
             'h': round((r[3] - r[1]) / height, 5)} for r in rects if r[2] > r[0] and r[3] > r[1]]


def locate(data: bytes, page_number: int, block_id: str, start: int, end: int, expected: str,
           cell: Optional[Tuple[int, int]] = None, table_index_on_page: int = 0) -> List[Dict[str, float]]:
    """Rectangles (0..1 of the page) of characters *start*..*end* of a block.

    For a table, *cell* is ``(row, col)`` and the offsets are inside that cell.
    Returns ``[]`` when the characters there are not *expected*.
    """
    document = _open(data)
    if document is None:
        return []
    try:
        if not 1 <= page_number <= document.page_count:
            return []
        page = document.load_page(page_number - 1)
        outside, tables = _page_layout(page)
        width, height = float(page.rect.width), float(page.rect.height)
    finally:
        document.close()
    chars: List[Tuple[str, Optional[tuple]]] = []
    if cell is not None:
        if table_index_on_page < len(tables):
            chars = next((item['chars'] for item in tables[table_index_on_page]['cells']
                          if (item['row'], item['col']) == cell), [])
    else:
        number = re.search(r'\.b(\d+)$', block_id)
        if number and 0 < int(number.group(1)) <= len(outside):
            chars = outside[int(number.group(1)) - 1]['chars']
    picked = chars[start:end]
    if not picked or ''.join(char for char, _box in picked) != expected:
        return []
    return _line_rects([box for _char, box in picked], width, height)
