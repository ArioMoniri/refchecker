"""Synthetic papers and a fake HTTP session for the full-text and curator tests."""

import io
import json
from urllib.parse import parse_qs, urlsplit

TITLE = 'Synthetic dose study of compound X in example animals'
DOI = '10.5555/example.2021.001'
FILLER = ('This synthetic paragraph exists only to give the document enough words to count as a full text. ' * 20).strip()


class FakeResponse:
    def __init__(self, status=200, body=b'', headers=None, chunk=None):
        self.status_code = status
        self._body = body if isinstance(body, bytes) else str(body).encode('utf-8')
        self.headers = dict(headers or {})
        self._chunk = chunk
        self.closed = False

    def iter_content(self, size):
        step = self._chunk or size
        for start in range(0, len(self._body), step):
            yield self._body[start:start + step]

    def close(self):
        self.closed = True


class FakeSession:
    """Answers by URL prefix. A route is a response, a callable(url), an exception, or a list used in turn."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []
        self.headers_seen = []

    def get(self, url, headers=None, stream=None, allow_redirects=None, timeout=None):
        assert stream is True and allow_redirects is False and timeout
        self.calls.append(url)
        self.headers_seen.append(headers or {})
        for prefix in sorted(self.routes, key=len, reverse=True):
            if url.startswith(prefix):
                route = self.routes[prefix]
                if isinstance(route, list):
                    route = route.pop(0) if len(route) > 1 else route[0]
                if callable(route) and not isinstance(route, FakeResponse):
                    route = route(url)
                if isinstance(route, Exception):
                    raise route
                return route
        return FakeResponse(404, b'{}')

    def asked(self, part):
        return [url for url in self.calls if part in url]


def json_response(payload, status=200):
    return FakeResponse(status, json.dumps(payload), {'Content-Type': 'application/json'})


def query(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def make_pdf(paragraphs=None, *, title=TITLE, doi=DOI, table=None, table_caption='Table 1. Arms and doses',
             references=None, blank_pages=0, filler=True, html=None):
    """A small PDF: title, DOI, paragraphs, an optional ruled table, optional reference list."""
    import pymupdf

    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((60, 60), title[:70], fontsize=15)
    if doi:
        page.insert_text((60, 80), f'https://doi.org/{doi}', fontsize=9)
    y = 100
    for paragraph in paragraphs or []:
        page.insert_textbox(pymupdf.Rect(60, y, 540, y + 60), paragraph, fontsize=10)
        y += 64
    if html:
        page.insert_htmlbox(pymupdf.Rect(60, y, 540, y + 50), html)
        y += 54
    if table:
        page.insert_text((60, y + 10), table_caption, fontsize=10)
        y += 20
        width = 460 / len(table[0])
        xs = [60 + width * i for i in range(len(table[0]) + 1)]
        ys = [y + 20 * i for i in range(len(table) + 1)]
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]))
        for line in ys:
            page.draw_line((xs[0], line), (xs[-1], line))
        for r, row in enumerate(table):
            for c, text in enumerate(row):
                page.insert_text((xs[c] + 4, ys[r] + 14), str(text), fontsize=10)
    if filler:
        second = document.new_page()
        second.insert_textbox(pymupdf.Rect(60, 60, 540, 780), FILLER, fontsize=10)
    for _ in range(blank_pages):
        document.new_page()
    if references:
        last = document.new_page()
        last.insert_text((60, 60), 'References', fontsize=14)
        last.insert_textbox(pymupdf.Rect(60, 80, 540, 400), references, fontsize=10)
    data = document.tobytes()
    document.close()
    return data


def make_jats(body='', *, title=TITLE, doi=DOI, pmcid='9990001', doctype=True, back='', front='', filler=True,
              article_type='research-article'):
    head = ('<?xml version="1.0"?>\n<!DOCTYPE article PUBLIC "-//NLM//DTD JATS//EN" "JATS.dtd">\n' if doctype
            else '<?xml version="1.0"?>\n')
    text = f'<sec><title>Filler</title><p>{FILLER}</p></sec>' if filler else ''
    return (f'{head}<article xmlns:xlink="http://www.w3.org/1999/xlink" article-type="{article_type}"><front><article-meta>'
            f'<article-id pub-id-type="doi">{doi}</article-id><article-id pub-id-type="pmc">{pmcid}</article-id>'
            f'<title-group><article-title>{title}</article-title></title-group>'
            '<contrib-group><contrib contrib-type="author"><name><surname>Roe</surname><given-names>Jane</given-names>'
            f'</name></contrib></contrib-group><pub-date><year>2021</year></pub-date>{front}'
            f'<abstract><p>Short synthetic abstract.</p></abstract></article-meta></front>'
            f'<body>{body}{text}</body><back>{back}</back></article>').encode('utf-8')


def make_xlsx(sheets, *, hidden=(), formats=None):
    """``sheets`` maps a sheet name to rows; ``formats`` maps ``(sheet, address)`` to a number format."""
    import openpyxl

    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
        if name in hidden:
            sheet.sheet_state = hidden[name] if isinstance(hidden, dict) else 'hidden'
    for (name, address), number_format in (formats or {}).items():
        workbook[name][address].number_format = number_format
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def openalex_work(**values):
    work = {'id': 'https://openalex.org/W999000111', 'doi': f'https://doi.org/{DOI}', 'title': TITLE,
            'publication_year': 2021, 'authorships': [{'author': {'display_name': 'Jane Roe'}}], 'ids': {},
            'is_retracted': False, 'open_access': {'is_oa': False}, 'best_oa_location': None, 'locations': []}
    work.update(values)
    return work


# --- dataset curator -------------------------------------------------------

def schema_dict(**values):
    """One row per arm: arm (key), n, dose in mg, design."""
    data = {
        'title': 'Synthetic doses', 'row_definition': 'one row per treatment arm', 'confirmed': True, 'fields': [
            {'name': 'arm', 'type': 'text', 'is_key': True},
            {'name': 'n', 'type': 'integer'},
            {'name': 'dose', 'type': 'number', 'unit': 'mg'},
        ]}
    data.update(values)
    return data


def cell(block, source, printed=None, **values):
    return {'block': block, 'source': source, 'printed': printed if printed is not None else source, **values}


def rows_reply(*rows):
    return json.dumps({'rows': [{'cells': row} for row in rows]})


class FakeProvider:
    """Answers from a list or a function of the prompt; records what it was asked."""

    provider_id = 'fake'
    model = 'fake-model-1'

    def __init__(self, replies, tokens=(100, 20)):
        self.replies = replies
        self.tokens = tokens
        self.calls = []

    def is_available(self):
        return True

    def complete(self, system, user, *, max_tokens):
        from refchecker.llm.completion import LLMReply

        self.calls.append((system, user))
        answer = self.replies(user) if callable(self.replies) else self.replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, LLMReply):
            return answer
        return LLMReply(answer, 'stop', *self.tokens, model=self.model, temperature='0')
