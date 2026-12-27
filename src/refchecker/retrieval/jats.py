"""JATS article XML to text blocks with section paths and table grids."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

from refchecker.core.corpus import _find_all, _find_first, _local, _text, parse_jats_article
from refchecker.retrieval.models import Block

_SUPERSCRIPT = str.maketrans('0123456789+-−–', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁻')
_SUBSCRIPT = str.maketrans('0123456789+-−–', '₀₁₂₃₄₅₆₇₈₉₊₋₋₋')
_SKIP = frozenset({'ref-list', 'object-id', 'graphic', 'inline-graphic', 'tex-math'})
_PARAGRAPHS = frozenset({'p', 'disp-formula', 'disp-quote', 'def-item', 'list-item', 'verse-group', 'speech', 'statement'})
MAX_TABLE_CELLS = 200_000
#: Articles nest a few dozen elements; the readers walk the tree by recursion.
MAX_DEPTH = 200


class NotJats(ValueError):
    """The file is not a JATS article this tool can read."""


def superscript(text: str) -> str:
    """Digits and signs as Unicode superscripts, so ``10<sup>-3</sup>`` is not read as ``10-3``."""
    return text.translate(_SUPERSCRIPT)


def subscript(text: str) -> str:
    return text.translate(_SUBSCRIPT)


def parse_xml(data: bytes) -> ET.Element:
    """Parse article XML. A DOCTYPE is allowed; entity declarations are not."""
    if re.search(rb'<!ENTITY', data, re.IGNORECASE):
        raise NotJats('the XML declares entities, which this tool does not load')
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise NotJats(f'the XML could not be parsed ({exc})') from exc
    level, depth = [root], 0
    while level:
        depth += 1
        if depth > MAX_DEPTH:
            raise NotJats('the XML is nested deeper than an article is')
        level = [child for node in level for child in node]
    article = root if _local(root.tag) == 'article' else _find_first(root, 'article')
    if article is None:
        raise NotJats('there is no article in the XML')
    return article


def inline_text(element: Optional[ET.Element], stop: frozenset = _SKIP) -> str:
    """Text of an element with superscripts and subscripts kept distinct."""
    if element is None:
        return ''
    parts: List[str] = []

    def walk(node: ET.Element) -> None:
        tag = _local(node.tag)
        if tag in stop:
            return
        if tag in ('sup', 'sub'):
            inner = ''.join(node.itertext())
            shifted = superscript(inner.strip()) if tag == 'sup' else subscript(inner.strip())
            parts.append(shifted)
        else:
            if tag == 'break':
                parts.append(' ')
            parts.append(node.text or '')
            for child in node:
                walk(child)
                parts.append(child.tail or '')

    walk(element)
    return re.sub(r'[ \t\r\n\f]+', ' ', ''.join(parts)).strip()


def _table_grid(table: ET.Element) -> List[Dict[str, Any]]:
    """Cells of an XHTML table; spanning cells are listed once with their span."""
    cells: List[Dict[str, Any]] = []
    occupied: Dict[Tuple[int, int], bool] = {}
    row_index = 0
    for row in (item for item in table.iter() if _local(item.tag) == 'tr'):
        in_head = any(row is item for head in _find_all(table, 'thead') for item in head.iter())
        column = 0
        for cell in row:
            tag = _local(cell.tag)
            if tag not in ('td', 'th'):
                continue
            while occupied.get((row_index, column)):
                column += 1
            rowspan = max(1, min(_int(cell.get('rowspan')), 5000))
            colspan = max(1, min(_int(cell.get('colspan')), 500))
            cells.append({'row': row_index, 'col': column, 'rowspan': rowspan, 'colspan': colspan,
                          'text': inline_text(cell), 'header': in_head or tag == 'th'})
            for r in range(row_index, row_index + rowspan):
                for c in range(column, column + colspan):
                    occupied[(r, c)] = True
            column += colspan
            if len(occupied) > MAX_TABLE_CELLS:
                raise NotJats('a table in the XML is larger than this tool reads')
        row_index += 1
    return cells


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def jats_blocks(article: ET.Element, file_id: str = '') -> List[Block]:
    """Abstract, body, floats and back matter except the reference list."""
    blocks: List[Block] = []
    counters: Dict[str, int] = {}

    def next_id(prefix: str) -> str:
        counters[prefix] = counters.get(prefix, 0) + 1
        return f'{prefix}{counters[prefix]}'

    def add(kind: str, text: str, section: str) -> None:
        if text:
            blocks.append(Block(id=next_id('b'), kind=kind, text=text, section=section, file_id=file_id))

    def table_wrap(node: ET.Element, section: str) -> None:
        label = inline_text(_find_first(node, 'label'))
        caption = inline_text(_find_first(node, 'caption'))
        foot = _find_first(node, 'table-wrap-foot')
        tables = _find_all(node, 'table')
        if not tables:
            add('caption', ' '.join(part for part in (label, caption) if part), section)
            return
        for table in tables:
            blocks.append(Block(
                id=next_id('T'), kind='table', section=section, table_label=label, file_id=file_id,
                caption=' '.join(part for part in (label, caption) if part), footnotes=inline_text(foot),
                cells=_table_grid(table)))

    def walk(node: ET.Element, section: str) -> None:
        for child in node:
            tag = _local(child.tag)
            if tag in _SKIP or tag in ('sub-article', 'response', 'title', 'label'):
                continue
            if tag == 'sec' or tag in ('app', 'ack', 'notes', 'glossary', 'fn-group', 'boxed-text', 'abstract'):
                title_node = next((item for item in child if _local(item.tag) == 'title'), None)
                title = inline_text(title_node) or {'abstract': 'Abstract', 'ack': 'Acknowledgements'}.get(tag, '')
                path = ' > '.join(part for part in (section, title) if part)
                add('heading', title, path)
                walk(child, path or section)
            elif tag == 'table-wrap':
                table_wrap(child, section)
            elif tag == 'fig':
                add('caption', ' '.join(part for part in (
                    inline_text(_find_first(child, 'label')), inline_text(_find_first(child, 'caption'))) if part), section)
            elif tag in _PARAGRAPHS:
                nested = [item for item in child.iter() if _local(item.tag) in ('table-wrap', 'fig')]
                add('text', inline_text(child, _SKIP | {'table-wrap', 'fig'}), section)
                for item in nested:
                    if _local(item.tag) == 'table-wrap':
                        table_wrap(item, section)
                    else:
                        add('caption', inline_text(_find_first(item, 'caption')), section)
            else:
                walk(child, section)

    front = _find_first(article, 'front')
    if front is not None:
        add('heading', inline_text(_find_first(front, 'article-title')), 'Title')
        for abstract in _find_all(front, 'abstract'):
            holder = ET.Element('holder')
            holder.append(abstract)
            walk(holder, '')
    for name in ('body', 'floats-group', 'back'):
        part = next((child for child in article if _local(child.tag) == name), None)
        if part is not None:
            walk(part, '')
    return blocks


def body_chars(article: ET.Element) -> int:
    """Characters in <body>; 0 when the record is an abstract only."""
    body = next((child for child in article if _local(child.tag) == 'body'), None)
    return len(_text(body)) if body is not None else 0


def article_meta(article: ET.Element) -> Dict[str, Any]:
    meta, _references = parse_jats_article(ET.tostring(article, encoding='unicode'))
    return meta


def license_text(article: ET.Element) -> str:
    """The licence the XML states: its URL when given, else its text. Never inferred."""
    for node in _find_all(article, 'license'):
        for child in node.iter():
            if _local(child.tag) == 'license_ref' and _text(child):
                return _text(child)
            for name, value in child.attrib.items():
                if _local(name) == 'href' and value.startswith('http'):
                    return value
        text = _text(node)
        if text:
            return text[:300]
    return ''


_NOTICE_TYPES = {
    'retracted-article': 'This record is linked to a retraction',
    'retraction-forward': 'A retraction of this article is recorded',
    'correction-forward': 'A correction to this article is recorded',
    'corrected-article': 'This record is linked to a corrected article',
    'expression-of-concern': 'An expression of concern is recorded',
    'object-of-concern': 'An expression of concern is recorded',
}


def notices(article: ET.Element) -> List[str]:
    found: List[str] = []
    if article.get('article-type') == 'retraction':
        found.append('This document is a retraction notice')
    front = _find_first(article, 'front')
    for node in _find_all(front, 'related-article') if front is not None else []:
        text = _NOTICE_TYPES.get(node.get('related-article-type') or '')
        if text and text not in found:
            found.append(text)
    return found


def supplement_names(article: ET.Element) -> List[Dict[str, str]]:
    """Every supplementary file the XML lists: ``{'name', 'label'}``."""
    found: List[Dict[str, str]] = []
    seen = set()
    nodes = _find_all(article, 'supplementary-material') + _find_all(article, 'inline-supplementary-material')
    for node in nodes:
        label = inline_text(_find_first(node, 'label')) or inline_text(_find_first(node, 'title'))
        for child in node.iter():
            for name, value in child.attrib.items():
                if _local(name) == 'href' and value and value not in seen and _local(child.tag) in (
                        'supplementary-material', 'inline-supplementary-material', 'media'):
                    seen.add(value)
                    found.append({'name': value, 'label': label})
    return found
