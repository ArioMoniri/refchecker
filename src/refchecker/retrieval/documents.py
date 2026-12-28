"""Build a :class:`Document` from file bytes and check it is the paper asked for."""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, List, Optional, Tuple

from refchecker.retrieval import jats, models as m, pdftext, sheets
from refchecker.retrieval.fetch import FetchError, sniff, utc_now
from refchecker.retrieval.identify import normalize_title
from refchecker.retrieval.models import Block, Document, PaperIds, SourceFile

#: Shorter texts are cover pages, abstracts or paywall stubs, not full text.
MIN_FULLTEXT_CHARS = 1500

SUPPORTED_UPLOADS = ('.pdf', '.xml', '.nxml', '.xlsx', '.csv', '.tsv')
KIND_EXTENSIONS = {'pdf': '.pdf', 'jats': '.xml', 'xlsx': '.xlsx', 'csv': '.csv'}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_kind(name: str, data: bytes) -> str:
    """``pdf``, ``jats``, ``xlsx`` or ``csv``; raises ValueError with a reason."""
    extension = os.path.splitext(name.lower())[1]
    content = sniff(data)
    if content == 'pdf':
        return 'pdf'
    if content == 'xml' and extension in ('', '.xml', '.nxml'):
        return 'jats'
    if content == 'zip':
        if extension in ('.xlsx', '.xlsm'):
            return 'xlsx'
        raise ValueError(f'{extension or "zip"} files are not supported')
    if extension in ('.csv', '.tsv') and content != 'html' and b'\x00' not in data[:4096]:
        return 'csv'
    if extension in ('.xls', '.xlsb'):
        raise ValueError(f'{extension} files are not supported; save the workbook as .xlsx')
    if extension == '.xlsx':
        raise ValueError('the workbook is encrypted or damaged')
    if extension == '.pdf':
        raise ValueError('the file does not contain a PDF')
    raise ValueError(f'{extension or "this type of"} files are not supported')


def _block_chars(blocks: List[Block]) -> int:
    return sum(len(block.text) + len(block.caption) + sum(len(cell['text']) for cell in block.cells) for block in blocks)


def _front_text(blocks: List[Block], pages: int = 2) -> str:
    return ' '.join(block.text for block in blocks if block.page is None or block.page <= pages)


_DOI = re.compile(r'\b10\.\d{4,9}/[^\s"<>]+', re.I)
#: Printed before the title of another article: a comment on it, or a notice about it.
_ABOUT_TITLE = re.compile(
    r'(?:comment(?:s|ary)?(?:on|to)|repl(?:y|ies)(?:to|on)|responseto|rebuttalto|errat(?:um|a)(?:to|for|in)?|corrigend(?:um|a)(?:to|for)?|'
    r'(?:author|publisher)?corrections?(?:to|for)?|addendum(?:to)?|retraction(?:note|notice)?(?:to|of|for)?|withdrawal(?:of)?|'
    r'expressionofconcern(?:on|for|about)?|letter(?:regarding|about|on)|editorial(?:on|to)|peerreviewof|reviewof)$')


def _clean_doi(text: str) -> str:
    text = text.lower().rstrip('.,;:\'"’”')
    while text and text[-1] in ')]}' and text.count(text[-1]) > text.count({')': '(', ']': '[', '}': '{'}[text[-1]]):
        text = text[:-1].rstrip('.,;:')
    return text


def _doi_place(doi: str, text: str) -> int:
    """Where *text* prints exactly this DOI, also when a line breaks inside it; -1 when it does not.

    A longer DOI that begins the same way (``10.5555/x.1b`` for ``10.5555/x.1``) is another work.
    """
    pattern = re.compile(r'(?<!\d)' + r'\s*'.join(re.escape(char) for char in doi) + r'(?P<more>\S*)', re.I)
    for found in pattern.finditer(text):
        if not re.search(r'[^\W_]', _clean_doi('x' + found.group('more'))[1:]):
            return found.start()
    return -1


def other_dois(blocks: List[Block], doi: str) -> List[str]:
    """DOIs on the first page that are not *doi*, in the order printed."""
    first = '\n'.join(block.text for block in blocks if block.page == 1 and block.kind != 'reference')
    listed = [_clean_doi(item) for item in _DOI.findall(first)]
    # A DOI broken at a line end shows as a shorter one: not evidence of another work.
    # A part of the work itself (10.5555/x.1/s2, 10.5555/x.1.s2) is not another work either.
    own = doi.lower()
    return list(dict.fromkeys(item for item in listed if not own.startswith(item) and not re.match(re.escape(own) + r'[./?#]', item)))


def pdf_identity(blocks: List[Block], ids: PaperIds) -> Tuple[str, str]:
    """``(identity_check, version_stamp)`` from the first two pages of a PDF."""
    front = _front_text(blocks)
    stamp = re.search(r'arXiv:(\d{4}\.\d{4,5}|[a-z\-.]+/\d{7})(v\d+)?', front, re.I)
    version = stamp.group(2) or '' if stamp else ''
    if ids.doi:
        # With another DOI on the first page, this one may only be cited there: the title decides.
        printed = _doi_place(ids.doi, front) >= 0
        if printed and not other_dois(blocks, ids.doi):
            return 'matched_identifier', version
    if ids.arxiv_id and stamp and stamp.group(1).lower() == re.sub(r'v\d+$', '', ids.arxiv_id).lower():
        return 'matched_identifier', version
    title = normalize_title(ids.title)
    if len(title) >= 12:
        shown = normalize_title(front)
        at = shown.find(title)
        if at < 0 and ids.doi and printed:
            return 'not_possible', version
        if at < 0 or _ABOUT_TITLE.search(shown[max(0, at - 60):at]):
            return 'mismatch', version
        return 'matched_title', version
    return 'not_possible', version


def jats_identity(meta: dict, ids: PaperIds) -> str:
    """Every identifier both sides have must agree."""
    pairs = [(ids.doi, meta.get('doi')), (ids.pmcid, meta.get('pmcid')), (ids.pmid, meta.get('pmid'))]
    compared = [str(a).lower() == str(b).lower() for a, b in pairs if a and b]
    if compared:
        return 'matched_identifier' if all(compared) else 'mismatch'
    if ids.title and meta.get('title'):
        if normalize_title(ids.title) == normalize_title(meta['title']):
            return 'matched_title'
        return 'mismatch'
    return 'not_possible'


def _pages_note(pages: List[int]) -> str:
    shown = ', '.join(str(page) for page in pages[:20]) + (f' and {len(pages) - 20} more' if len(pages) > 20 else '')
    return f'PDF page {shown} has no text layer' if len(pages) == 1 else f'PDF pages {shown} have no text layer'


def build_main(data: bytes, ids: PaperIds, info: SourceFile, *, uploaded: bool = False) -> Document:
    """Text of a main file. Raises :class:`FetchError` with the trace status when it cannot be used."""
    kind = sniff(data)
    if kind == 'xml':
        try:
            article = jats.parse_xml(data)
            meta = jats.article_meta(article)
            blocks = jats.jats_blocks(article, info.file_id)
        except jats.NotJats as exc:
            raise FetchError(m.WRONG_TYPE, str(exc)) from exc
        if jats.body_chars(article) < (1 if uploaded else 500):
            raise FetchError(m.NO_FULL_TEXT, 'the record has an abstract but no article body')
        info.kind = 'jats'
        info.identity_check = 'user_supplied' if uploaded and not ids.has_identifier() else jats_identity(meta, ids)
        if not info.license:
            info.license = jats.license_text(article)
            info.license_source = 'the article XML' if info.license else ''
        document = Document(ids=ids, blocks=blocks, files=[info], extraction_method='jats',
                            notices=jats.notices(article))
        for name in ('title', 'doi', 'pmid', 'pmcid', 'year', 'authors', 'venue'):
            if not getattr(ids, name) and meta.get(name):
                setattr(ids, name, meta[name])
    elif kind == 'pdf':
        try:
            blocks, facts = pdftext.pdf_blocks(data, info.file_id)
        except pdftext.UnreadablePdf as exc:
            raise FetchError(m.WRONG_TYPE, str(exc)) from exc
        info.kind = 'pdf'
        info.pages = facts['pages']
        info.pages_without_text = facts['pages_without_text']
        chars = _block_chars(blocks)
        if chars < 20 * max(1, facts['pages']) and facts['pages_without_text']:
            raise FetchError(m.UNREADABLE, '' if uploaded else 'downloaded, no readable text')
        if not uploaded and chars < MIN_FULLTEXT_CHARS:
            raise FetchError(m.NO_FULL_TEXT, f'only {chars} characters of text; it may be a cover page or an abstract')
        identity, stamp = pdf_identity(blocks, ids)
        info.identity_check = 'user_supplied' if uploaded and not (ids.has_identifier() or ids.title) else identity
        if stamp and info.version == 'preprint':
            info.version_note = f'arXiv {stamp}'
        document = Document(ids=ids, blocks=blocks, files=[info], extraction_method=facts['method'])
        if facts['pages_without_text']:
            document.warnings.append(_pages_note(facts['pages_without_text']))
        others = other_dois(blocks, ids.doi) if ids.doi and not uploaded else []
        if others and identity != 'mismatch':
            document.warnings.append(f'The first page prints another DOI ({others[0]}). Check that this is the paper you want')
        if facts['pages_read'] < facts['pages']:
            document.truncated = True
            document.warnings.append(f"Only the first {facts['pages_read']} of {facts['pages']} pages were read")
        if facts['method'] == 'pypdf':
            document.warnings.append('Read without PyMuPDF: tables and superscripts are not recognised')
    else:
        raise FetchError(m.WRONG_TYPE)
    if info.identity_check == 'mismatch':
        if not uploaded:
            raise FetchError(m.WRONG_DOCUMENT, 'its title and identifiers do not match the request')
        document.warnings.append('The uploaded file does not show the title or identifier given for this paper')
    document.total_chars = _block_chars(document.blocks)
    return document


def add_data_file(document: Document, data: bytes, info: SourceFile, prefix: str) -> List[dict]:
    """Append a spreadsheet, delimited file or supplementary PDF/XML to *document*.

    Returns the per-sheet record. Raises ValueError when it cannot be read.
    """
    record: List[dict] = []
    if info.kind == 'xlsx':
        blocks, record = sheets.xlsx_blocks(data, info.file_id, prefix)
    elif info.kind == 'csv':
        blocks, record = sheets.csv_blocks(data, info.file_id, prefix, info.name)
    elif info.kind == 'pdf':
        try:
            blocks, facts = pdftext.pdf_blocks(data, info.file_id, prefix)
        except pdftext.UnreadablePdf as exc:
            raise ValueError(str(exc)) from exc
        info.pages, info.pages_without_text = facts['pages'], facts['pages_without_text']
        if facts['pages_without_text']:
            document.warnings.append(f"{info.name}: {_pages_note(facts['pages_without_text'])}")
        if facts['pages_read'] < facts['pages']:
            document.truncated = True
            document.warnings.append(f"{info.name}: only the first {facts['pages_read']} of {facts['pages']} pages were read")
    elif info.kind == 'jats':
        blocks = jats.jats_blocks(jats.parse_xml(data), info.file_id)
        for block in blocks:
            block.id = prefix + block.id
    else:
        raise ValueError('this type of file is not read')
    for item in record:
        if not item['read']:
            info.notes.append(f"Sheet {item['sheet']} not read: {item['reason']}")
        else:
            state = '' if item['state'] == 'visible' else f", {item['state']}"
            info.notes.append(f"Sheet {item['sheet']}: {item['rows']} rows read{state}"
                              + ('; the cell limit was reached and later rows were not read' if item['cut'] else ''))
            if item['cut']:
                document.truncated = True
    document.blocks.extend(blocks)
    document.files.append(info)
    document.total_chars = _block_chars(document.blocks)
    return record


def source_file(data: bytes, **values: Any) -> SourceFile:
    return SourceFile(file_id=sha256(data), size=len(data), retrieved_utc=utc_now(), **values)


def stored_name(info: SourceFile) -> str:
    """File name inside a run or output folder: from the hash, never from the source."""
    return f"{info.file_id}{KIND_EXTENSIONS.get(info.kind, '.bin')}"


def upload_kind(name: str, data: bytes) -> Optional[str]:
    try:
        return detect_kind(name, data)
    except ValueError:
        return None
