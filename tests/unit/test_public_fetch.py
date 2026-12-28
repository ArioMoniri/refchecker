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

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            body = b'<html><title>Internal manual</title></html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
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
