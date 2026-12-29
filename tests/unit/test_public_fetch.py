"""Links in a paper must not reach hosts inside the network RefChecker runs in."""

import asyncio
import http.server
import io
import threading

import pytest
import requests

from refchecker.checkers.pdf_paper_checker import PDFPaperChecker
from refchecker.checkers.webpage_checker import WebPageChecker
from refchecker.utils import url_utils


@pytest.fixture
def internal(monkeypatch):
    """A server on this machine, and the paths it was asked for."""
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)
    asked = []
    pages = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            kind, body, length = pages.get(self.path, ('text/html', b'<html><title>Internal manual</title></html>', True))
            self.send_response(200)
            self.send_header('Content-Type', kind)
            if length:
                self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass            # the reader stopped at its limit

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(url_utils, 'TEST_PAGES', pages, raising=False)
    yield server.server_address[1], asked
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost', '2130706433', '[::ffff:127.0.0.1]'])
def test_a_cited_web_page_on_an_internal_host_is_not_fetched(internal, host):
    port, asked = internal
    checker = WebPageChecker(request_delay=0)
    data, errors, _url = checker.verify_reference({'title': 'Internal manual', 'url': f'http://{host}:{port}/docs/'})
    assert data is None and errors and asked == []


def test_a_cited_pdf_on_an_internal_host_is_not_fetched(internal):
    port, asked = internal
    checker = PDFPaperChecker()
    assert checker._download_pdf(f'http://127.0.0.1:{port}/a.pdf') is None
    assert checker._find_pdf_url_in_page(f'http://127.0.0.1:{port}/a') is None
    assert asked == []


def test_a_redirect_to_an_internal_host_is_refused(internal, monkeypatch):
    port, asked = internal
    session = url_utils.public_session()
    real = session.get

    def get(url, **kwargs):
        if 'public.example' not in url:
            return real(url, **kwargs)
        response = requests.Response()
        response.status_code = 302
        response.raw = io.BytesIO()
        response.headers['location'] = f'http://127.0.0.1:{port}/latest/meta-data'
        return response

    monkeypatch.setattr(session, 'get', get)
    with pytest.raises(requests.exceptions.InvalidURL):
        url_utils.get_public('https://public.example/docs', session)
    assert asked == []


def test_behind_a_proxy_a_name_for_an_internal_address_is_refused(monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
    monkeypatch.setattr(url_utils.socket, 'getaddrinfo', lambda *_a, **_k: [(2, 1, 6, '', ('10.0.0.8', 0))])
    with pytest.raises(requests.exceptions.InvalidURL):
        url_utils.get_public('https://intranet.example/docs')


def test_the_text_for_ai_detection_is_not_fetched_from_an_internal_host(internal, tmp_path):
    from backend.refchecker_wrapper import ProgressRefChecker

    port, asked = internal
    checker = ProgressRefChecker(llm_provider=None, use_llm=False, cache_dir=str(tmp_path))
    assert asyncio.run(checker._download_and_extract_pdf_body(f'http://127.0.0.1:{port}/a.pdf')) == ''
    assert asked == []


def test_a_publisher_page_on_an_internal_host_is_not_read(internal, tmp_path):
    from backend.refchecker_wrapper import ProgressRefChecker

    port, asked = internal
    checker = ProgressRefChecker(llm_provider=None, use_llm=False, cache_dir=str(tmp_path))
    with pytest.raises(ValueError):
        asyncio.run(checker.check_paper(f'http://127.0.0.1:{port}/article', 'url'))
    assert asked == []


@pytest.fixture
def reachable(internal, monkeypatch):
    """The same server, as if it were on the public internet, with small limits."""
    port, _asked = internal
    monkeypatch.setattr(url_utils, '_ensure_public_ip', lambda _address: None)
    monkeypatch.setattr(url_utils, 'MAX_PAGE_BYTES', 1024 * 1024)
    monkeypatch.setattr(url_utils, 'MAX_PDF_BYTES', 2 * 1024 * 1024)
    monkeypatch.setattr(url_utils, 'MAX_PAPER_BYTES', 3 * 1024 * 1024)
    monkeypatch.setattr(url_utils, '_BLOCKED_HOSTS', set())
    return f'http://127.0.0.1:{port}', url_utils.TEST_PAGES


@pytest.mark.parametrize('says_length', [True, False])
def test_a_page_above_the_limit_is_called_too_large(reachable, says_length):
    base, pages = reachable
    pages['/docs/a'] = ('text/html', b'<html><title>Example study</title></html>' + b' ' * 1024 * 1024, says_length)
    checker = WebPageChecker(request_delay=0)
    reference = {'title': 'Example study', 'url': f'{base}/docs/a'}
    for data, errors, _url in (checker.verify_reference(reference), checker.verify_raw_url_for_unverified_reference(reference)):
        assert data is None and 'too large to check, more than 1 MB' in errors[0]['error_details']
    assert 'too large' in checker.check_unverified_url_reference(reference)
    pages['/docs/a'] = ('text/html', b'<html><title>Example study</title></html>', says_length)
    assert checker.verify_raw_url_for_unverified_reference(reference)[0]


def test_a_pdf_above_the_limit_is_called_too_large(reachable):
    base, pages = reachable
    pages['/a.pdf'] = ('application/pdf', b'%PDF-1.7 ' + b' ' * 2 * 1024 * 1024, False)
    _data, errors, _url = PDFPaperChecker().verify_reference({'title': 'Example study', 'url': f'{base}/a.pdf'})
    assert 'too large to check, more than 2 MB' in errors[0]['error_details']


def test_the_paper_itself_has_a_limit_too(reachable):
    base, pages = reachable
    pages['/a.pdf'] = ('application/pdf', b'%PDF-1.7 ' + b' ' * 1024 * 1024, False)
    assert url_utils.download_pdf_bytes(f'{base}/a.pdf').startswith(b'%PDF')
    pages['/a.pdf'] = ('application/pdf', b'%PDF-1.7 ' + b' ' * 3 * 1024 * 1024, False)
    with pytest.raises(url_utils.ResponseTooLarge, match='more than 3 MB'):
        url_utils.download_pdf_bytes(f'{base}/a.pdf')


def test_the_reader_is_told_the_size_and_not_that_the_page_is_missing():
    from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker

    details = f'{WebPageChecker.BLOCKED_URL_DETAIL} ({url_utils.ResponseTooLarge(10 * 1024 * 1024)})'
    assert EnhancedHybridReferenceChecker._url_failure_message(details, 'https://a.example/x') == (
        'Cited URL could not be accessed to confirm the reference (the file is too large to check, more than 10 MB): https://a.example/x')


def test_a_refused_address_is_not_called_missing(internal):
    port, _asked = internal
    checker = WebPageChecker(request_delay=0)
    _data, errors, _url = checker.verify_raw_url_for_unverified_reference({'title': 'x', 'url': f'http://127.0.0.1:{port}/docs/'})
    assert 'not on the public internet' in errors[0]['error_details']


def test_the_page_crossref_names_is_read_with_the_same_checks(internal):
    from refchecker.checkers.crossref import CrossRefReferenceChecker

    port, asked = internal
    page = f'http://127.0.0.1:{port}/post'
    work = {'type': 'posted-content', 'link': [{'URL': page}]}
    assert not CrossRefReferenceChecker()._primary_page_confirms_cited_author({'url': page, 'authors': ['Garnett, A.']}, work)
    assert asked == []
