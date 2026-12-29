"""OpenAI Content Provenance API connector, against a local stand-in that
answers in the form OpenAI documents
(https://developers.openai.com/api/docs/guides/content-provenance)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from refchecker import watermark
from refchecker.watermark import openai_provenance as op

NONE = [{"type": "c2pa", "outcome": "not_detected", "validation_state": "not_present",
         "issuer": None, "model": None, "generated_at": None},
        {"type": "synthid", "outcome": "not_detected", "model": None, "generated_at": None}]
SYNTHID = [NONE[0], {"type": "synthid", "outcome": "detected", "model": None, "generated_at": None}]


@pytest.fixture
def service(monkeypatch):
    seen, answers = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers.get("Authorization"), body))
            code, payload, headers = answers.pop(0) if answers else (200, NONE, {})
            data = json.dumps({"object": "content_provenance_check", "created_at": 1, "results": payload}
                              if code == 200 else {"error": {"message": "secret detail"}}).encode()
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("REFCHECKER_OPENAI_PROVENANCE_URL",
                       f"http://127.0.0.1:{server.server_port}/v1/content_provenance_checks")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield seen, answers
    server.shutdown()


@pytest.fixture
def pdf(tmp_path):
    fitz = pytest.importorskip("pymupdf")
    Image = pytest.importorskip("PIL.Image")

    def make(*pictures):
        doc = fitz.open()
        for n, (size, fmt) in enumerate(pictures):
            path = tmp_path / f"p{n}.{fmt}"
            Image.new("RGB", (size, size), (n * 20, 10, 10)).save(path)
            page = doc.new_page()
            page.insert_text((50, 50), "Confidential manuscript text")
            page.insert_image(fitz.Rect(50, 80, 400, 300), filename=str(path))
        if not pictures:
            doc.new_page()
        out = tmp_path / "doc.pdf"
        doc.save(out)
        return str(out)
    return make


def test_only_pictures_are_sent_and_a_mark_is_reported_with_its_page(service, pdf):
    seen, answers = service
    answers += [(200, NONE, {}), (200, SYNTHID, {})]
    result = op.check_pdf(pdf((300, "jpg"), (300, "png"), (40, "png")), "sk-test")
    assert result["status"] == "detected" and result["checked"] == 2 and result["too_small"] == 1
    assert [i["page"] for i in result["items"] if i["status"] == "detected"] == [2]
    assert [s[1] for s in seen] == ["Bearer sk-test"] * 2
    assert b"image/jpeg" in seen[0][2] and b"image/png" in seen[1][2]
    assert not any(b"Confidential" in s[2] or b"%PDF" in s[2] or b"doc.pdf" in s[2] for s in seen)
    lines = "\n".join(op.describe_lines(result))
    assert "picture on page 2: SynthID watermark" in lines and "says nothing about the text" in lines


def test_nothing_found_is_not_reassurance(service, pdf):
    result = op.check_pdf(pdf((300, "jpg")), "sk-test")
    assert result["status"] == "not_detected"
    assert "No mark does not mean no AI" in "\n".join(op.describe_lines(result))


@pytest.mark.parametrize("code,words", [(401, "API key"), (404, "does not have access"),
                                        (500, "had an error"), (429, "usage limit")])
def test_errors_are_explained_and_stop_the_run(service, pdf, code, words):
    seen, answers = service
    answers += [(code, None, {"Retry-After": "120"})]
    result = op.check_pdf(pdf((300, "jpg"), (300, "png")), "sk-test")
    assert result["status"] == "not_checkable" and words in result["detail"] and len(seen) == 1
    assert "secret detail" not in json.dumps(result)


def test_a_short_rate_limit_is_waited_for(service, pdf):
    seen, answers = service
    answers += [(429, None, {"Retry-After": "3"}), (200, SYNTHID, {})]
    waits = []
    result = op.check_pdf(pdf((300, "jpg")), "sk-test", sleep=waits.append)
    assert waits == [3.0] and result["status"] == "detected"


def test_no_key_no_pictures_or_no_agreement_sends_nothing(service, pdf):
    seen, _ = service
    assert op.check_pdf(pdf((300, "jpg")), None)["reason"] == "api_key_missing"
    assert op.check_pdf(None, "sk-test")["reason"] == "no_pdf"
    assert op.check_pdf(pdf(), "sk-test")["reason"] == "no_pictures"
    result = watermark.run_watermark_checks("t", provenance_metadata=True, openai_api_key="sk-test",
                                            pdf_path=pdf((300, "jpg")))
    assert "openai_provenance" not in result and seen == []


def test_the_key_never_reaches_the_result(service, pdf):
    result = watermark.run_watermark_checks("t", openai_provenance=True, openai_api_key="sk-secret",
                                            pdf_path=pdf((300, "jpg")))
    assert result["openai_provenance"]["status"] == "not_detected" and "sk-secret" not in json.dumps(result)


def test_pictures_over_the_limit_are_counted_but_not_decoded(service, pdf, monkeypatch):
    seen, _answers = service
    decoded = []
    from refchecker.watermark import content_credentials as cc
    original = cc.jpeg_bytes
    monkeypatch.setattr(cc, "jpeg_bytes", lambda obj: decoded.append(1) or original(obj))
    monkeypatch.setattr(op, "MAX_PICTURES", 2)
    result = op.check_pdf(pdf(*[(200 + n, "jpg") for n in range(5)]), "sk-test")
    assert (len(seen), len(decoded), result["over_limit"]) == (2, 2, 3)
