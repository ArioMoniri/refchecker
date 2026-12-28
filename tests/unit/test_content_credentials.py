"""C2PA Content Credentials: real signatures, checked by the C2PA library.

``fixtures/provenance/c2pa-test-signed.jpg`` is ``C.jpg`` from the c2pa-rs
project's own test files (MIT OR Apache-2.0), signed with their test key.
"""
import json
from pathlib import Path

import pytest

from refchecker import watermark
from refchecker.watermark import content_credentials as cc

SIGNED = Path(__file__).parents[1] / "fixtures" / "provenance" / "c2pa-test-signed.jpg"
needs_library = pytest.mark.skipif(not cc.library_available(), reason="c2pa-python not installed")


def _pdf_with(tmp_path, *pictures):
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    for data in pictures:
        doc.new_page().insert_image(fitz.Rect(50, 80, 400, 300), stream=data)
    path = tmp_path / "pictures.pdf"
    doc.save(path)
    return str(path)


@needs_library
def test_a_signed_picture_inside_a_pdf_names_its_signer(tmp_path):
    result = cc.check_pdf(_pdf_with(tmp_path, SIGNED.read_bytes()))
    assert result["available"] and result["images"] == {"total": 1, "checked": 1, "not_checkable": 0}
    item, = result["items"]
    # The test certificate is not on the trust list: the signature holds, the
    # name is not vouched for, and the wording must say both.
    assert item["state"] == "valid" and item["signer"] == "C2PA Test Signing Cert" and item["page"] == 1
    text = cc.describe_item(item)
    assert "A picture on page 1" in text and "name itself is not confirmed" in text
    json.dumps(result)


@needs_library
def test_a_changed_picture_is_reported_as_broken(tmp_path):
    data = bytearray(SIGNED.read_bytes())
    data[-2000] ^= 0x01
    item = cc.check_bytes(bytes(data), "image/jpeg")
    assert item["state"] == "invalid" and item["problems"]
    text = cc.describe_item(dict(item, location="a picture on page 1"))
    assert "does not check out" in text and "It says" not in text


@needs_library
def test_no_credential_is_reported_as_none(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    plain = tmp_path / "plain.jpg"
    Image.new("RGB", (200, 200), "white").save(plain)
    result = cc.check_pdf(_pdf_with(tmp_path, plain.read_bytes()))
    assert result["items"] == [] and "finding none means nothing" in result["note"]


def test_a_missing_library_says_so_instead_of_guessing(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "library_available", lambda: False)
    result = cc.check_pdf(_pdf_with(tmp_path, SIGNED.read_bytes()))
    item, = result["items"]
    assert item["state"] == "unverified" and "pip install c2pa-python" in cc.describe_item(item)


def test_the_bundled_trust_lists_are_complete_and_carry_no_personal_data():
    anchors = cc._trust_anchors()
    assert anchors.count("BEGIN CERTIFICATE") == anchors.count("END CERTIFICATE") > 50
    assert "@" not in anchors
    root = Path(__file__).parents[2]
    assert '"data/*.pem"' in (root / "pyproject.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize("manifest,expected", [
    ({"digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia",
      "softwareAgent": {"name": "Example Generator"}}, "made with generative AI (Example Generator)"),
    ({"digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/digitalCapture"}, None),
    ({"action": "com.anthropic.claude.provided", "softwareAgent": "Claude"}, "made or processed with Claude"),
])
def test_ai_use_is_only_what_the_credential_says(manifest, expected):
    store = {"active_manifest": "m", "manifests": {"m": {
        "signature_info": {"issuer": "Example Signer"},
        "assertions": [{"label": "c2pa.actions.v2", "data": {"actions": [manifest]}}]}}}
    assert cc._describe(store, "Valid")["ai_use"] == expected


def test_unreadable_or_absent_pdf(tmp_path):
    assert cc.check_pdf(None)["reason"] == "no_pdf"
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"nope")
    assert cc.check_pdf(str(bad))["reason"] == "unreadable_pdf"


@needs_library
def test_reports_carry_the_same_sentence(tmp_path):
    result = watermark.run_watermark_checks("Plain words.", provenance_metadata=True,
                                            pdf_path=_pdf_with(tmp_path, SIGNED.read_bytes()))
    lines = "\n".join(watermark.summary_lines(result))
    assert result["content_credentials"]["items"][0]["text"] in lines
    assert "signature not validated" not in lines


def test_a_person_called_claude_is_not_the_ai():
    from refchecker.watermark.content_credentials import _ai_use
    assert _ai_use({}, "Claude Roe Photography", "Example Camera") is None
    assert _ai_use({}, "Claude Roe", "Claude Roe Studio") is None
    assert _ai_use({}, None, "Claude") == "made or processed with Claude"
    assert _ai_use({}, "Anthropic, PBC", None) == "made or processed with Claude"


def test_a_word_that_contains_anthropic_is_not_anthropic():
    from refchecker.watermark.content_credentials import _ai_use, describe_item
    assert _ai_use({}, "Example Philanthropic Trust", "Example Camera") is None
    assert "Anthropic is not on that list" not in describe_item(
        {"state": "valid", "signer": "Example Philanthropic Trust", "location": "a picture on page 1"})
    assert _ai_use({}, None, "openai/1.0") == "made or processed with OpenAI"
