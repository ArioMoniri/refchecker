"""Watermark / provenance checks: the statistics, key profiles, the keyed
SynthID-Text test (against the reference implementation), PDF metadata, and
the three paths that expose them (wrapper, CLI, backend API, exports).

No network: tokenizers are injected and the reference processor runs locally.
"""
import asyncio
import inspect
import json
import math
import random

import pytest

from refchecker import watermark
from refchecker.watermark import profiles, provenance, providers, synthid_keyed

KEYS = [654, 400, 836, 123, 340, 443, 597, 160, 57, 29, 590, 639, 13, 715, 468,
        990, 966, 226, 324, 585, 118, 504, 421, 521, 129, 669, 732, 225, 90, 960]
OTHER_KEYS = [k + 7919 for k in KEYS]
VOCAB = 50_000


@pytest.fixture
def profile_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("REFCHECKER_WATERMARK_PROFILE_DIR", str(tmp_path / "profiles"))
    return tmp_path / "profiles"


def _profile(name="lab", keys=KEYS, **extra):
    return dict({"name": name, "tokenizer": "org/model", "keys": list(keys), "ngram_len": 5}, **extra)


class NumberTokenizer:
    """Text is space-separated token ids — stands in for the model tokenizer."""

    def encode(self, text, add_special_tokens=False):
        return [int(t) for t in text.split()]

    def decode(self, ids):
        return " ".join(str(i) for i in ids)


def _plain_ids(n, seed):
    rng = random.Random(seed)
    return [rng.randrange(VOCAB) for _ in range(n)]


def _watermarked_ids(n, keys=KEYS, seed=0, candidates=8):
    """Tokens chosen, among random candidates, to maximise the reference
    g-values — what watermarked sampling does, without needing a model."""
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    prof = profiles.validate_profile(_profile(keys=keys))
    _, processor = synthid_keyed._reference_processor(prof)
    rng = random.Random(seed)
    ngram = prof["ngram_len"]
    ids = [rng.randrange(VOCAB) for _ in range(ngram - 1)]
    for _ in range(n):
        cands = [rng.randrange(VOCAB) for _ in range(candidates)]
        batch = torch.tensor([ids[-(ngram - 1):] + [c] for c in cands], dtype=torch.long)
        with torch.no_grad():
            g = processor.compute_g_values(batch)[:, -1, :].sum(dim=1)
        ids.append(cands[int(g.argmax())])
    return ids


def _text(ids):
    return " ".join(str(i) for i in ids)


# ── Statistics ─────────────────────────────────────────────────────────────

def _exact_sf(k, n, p):
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))


@pytest.mark.parametrize("k,n,p", [(0, 10, 0.5), (5, 10, 0.5), (6, 10, 0.5), (10, 10, 0.5),
                                   (3, 40, 0.1), (30, 40, 0.5), (1, 200, 0.49), (120, 200, 0.5)])
def test_binomial_tail_matches_the_exact_sum(k, n, p):
    assert math.exp(synthid_keyed.binomial_log_sf(k, n, p)) == pytest.approx(_exact_sf(k, n, p), rel=1e-9)


def test_binomial_tail_edges_and_extreme_values():
    assert synthid_keyed.binomial_log_sf(11, 10, 0.5) == -math.inf
    assert synthid_keyed.binomial_log_sf(0, 0, 0.5) == 0.0
    # Far beyond float underflow: still finite and ordered.
    far = synthid_keyed.binomial_log_sf(9000, 12000, 0.5)
    assert far < -700 and math.isfinite(far)
    assert synthid_keyed.binomial_log_sf(9100, 12000, 0.5) < far
    with pytest.raises(ValueError):
        synthid_keyed.binomial_log_sf(1, 2, 1.0)


def test_score_bits_short_sequence_is_one_test():
    stats = synthid_keyed.score_bits([15] * 200, depth=30, p0=0.5)
    assert stats["tests"] == 1 and stats["best_window"] is None
    assert stats["mean_g"] == 0.5 and stats["log_p"] == stats["document_log_p"]
    assert math.exp(stats["log_p"]) > 0.4


def test_score_bits_finds_a_marked_passage_and_corrects_for_the_search():
    ones = [15] * 2000
    ones[1000:1400] = [19] * 400          # one marked stretch in a long document
    stats = synthid_keyed.score_bits(ones, depth=30, p0=0.5)
    best = stats["best_window"]
    assert (best["start"], best["end"]) == (1000, 1400)
    assert best["log_p"] < stats["document_log_p"]
    assert stats["tests"] == 1 + 9
    assert stats["log_p"] == pytest.approx(best["log_p"] + math.log(stats["tests"]))


def test_score_bits_never_reports_a_probability_above_one():
    stats = synthid_keyed.score_bits([14] * 1000, depth=30, p0=0.5)
    assert stats["log_p"] == 0.0


# ── Providers ──────────────────────────────────────────────────────────────

def test_only_runnable_providers_are_listed():
    """No placeholder rows: every listed provider can actually run."""
    rows = providers.list_providers()
    assert [r["key"] for r in rows] == ["synthid-keyed", "openai-images"]
    assert all(r["available"] is True and "status" not in r and "reason" not in r for r in rows)


def test_only_the_documented_vendor_endpoint_is_called():
    """No guessed URL: OpenAI's picture check is the only published one."""
    import pathlib
    import re
    called = set()
    for f in pathlib.Path(watermark.__file__).parent.glob("*.py"):
        source = f.read_text(encoding="utf-8")
        called |= set(re.findall(r'_?URL = "(https?://[^"]+)"', source))
        if f.name not in ("openai_provenance.py", "providers.py"):
            assert "https://" not in source and "requests" not in source, f.name
    assert called == {"https://api.openai.com/v1/content_provenance_checks"}


def test_what_cannot_be_checked_is_named_with_reason_and_link():
    rows = {r["key"]: r for r in providers.list_cannot_check()}
    assert set(rows) == {"claude-text", "openai-text", "gemini-text"}
    assert all(r["reason"] and r["link"].startswith("https://") and r["link_label"] for r in rows.values())
    assert "private preview" in rows["claude-text"]["reason"]


def test_disclaimer_says_what_cannot_be_checked():
    text = watermark.DISCLAIMER
    for name in ("Gemini", "Claude", "ChatGPT"):
        assert name in text
    assert "cannot check" in text and "does not mean the text is human-written" in text


# ── Profiles ───────────────────────────────────────────────────────────────

def test_profile_defaults_and_validation():
    p = profiles.validate_profile(_profile())
    assert p["context_history_size"] == 1024 and p["sampling_table_size"] == 65536
    assert p["sampling_table_seed"] == 0 and p["alpha"] == 1e-3

    for bad in (
        [], _profile(keys=[]), _profile(keys=["a"]), _profile(keys=[True, 2]),
        _profile(keys=[2 ** 70]), dict(_profile(), tokenizer=" "), dict(_profile(), ngram_len=1),
        dict(_profile(), ngram_len="5"), dict(_profile(), alpha=0.9), _profile(name="../x"),
        {k: v for k, v in _profile().items() if k != "ngram_len"},
    ):
        with pytest.raises(profiles.ProfileError):
            profiles.validate_profile(bad)


def test_profile_store_roundtrip_never_exposes_keys(profile_dir):
    view = profiles.save_profile(_profile())
    assert view["name"] == "lab" and view["depth"] == 30 and "keys" not in view
    assert str(KEYS[0]) not in json.dumps(view)
    assert (profile_dir / "lab.json").stat().st_mode & 0o077 == 0
    assert profiles.load_profile("lab")["keys"] == KEYS
    assert [v["name"] for v in profiles.list_profiles()] == ["lab"]
    assert all("keys" not in v for v in profiles.list_profiles())
    # The fingerprint identifies the parameters without revealing them.
    assert view["fingerprint"] != profiles.public_view(
        profiles.validate_profile(_profile(keys=OTHER_KEYS)))["fingerprint"]
    assert profiles.delete_profile("lab") is True and profiles.delete_profile("lab") is False
    with pytest.raises(profiles.ProfileError):
        profiles.delete_profile("../../etc/passwd")


def test_profile_can_be_loaded_from_a_file_path(profile_dir, tmp_path):
    path = tmp_path / "my model.json"
    path.write_text(json.dumps({k: v for k, v in _profile().items() if k != "name"}))
    assert profiles.load_profile(str(path))["name"] == "my-model"
    with pytest.raises(profiles.ProfileError, match="not found"):
        profiles.load_profile("missing")
    (tmp_path / "broken.json").write_text("{nope")
    with pytest.raises(profiles.ProfileError, match="Could not read"):
        profiles.load_profile(str(tmp_path / "broken.json"))


def test_a_bare_name_never_reads_a_file_from_the_working_directory(profile_dir, tmp_path, monkeypatch):
    (tmp_path / "lab").write_text(json.dumps(_profile(keys=OTHER_KEYS)))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(profiles.ProfileError, match="not found"):
        profiles.load_profile("lab")


# ── Keyed SynthID-Text test ────────────────────────────────────────────────

def test_watermarked_text_is_detected_with_the_right_keys(profile_dir):
    ids = _watermarked_ids(600)
    profiles.save_profile(_profile())
    r = synthid_keyed.check_text(_text(ids), "lab", tokenizer=NumberTokenizer())
    assert r["status"] == "detected" and r["provider"] == "synthid-keyed"
    assert r["p_value"] < 1e-20 and r["log10_p_value"] < -20
    assert r["mean_g"] > 0.55 and r["expected_mean_g"] == pytest.approx(0.5, abs=0.01)
    assert r["scored_tokens"] >= 590 and r["tokens"] == len(ids) and r["truncated"] is False
    assert r["profile"]["name"] == "lab" and "keys" not in r["profile"]
    assert str(KEYS[0]) not in json.dumps(r["profile"])
    assert r["summary"] == "Watermark detected for this key profile."


def test_same_text_is_not_detected_with_other_keys(profile_dir):
    ids = _watermarked_ids(600)
    profiles.save_profile(_profile(name="other", keys=OTHER_KEYS))
    r = synthid_keyed.check_text(_text(ids), "other", tokenizer=NumberTokenizer())
    assert r["status"] == "not_detected" and r["p_value"] > 1e-3
    assert "not evidence of human authorship" in r["summary"]


def test_unwatermarked_text_is_not_detected(profile_dir):
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    profiles.save_profile(_profile())
    for seed in range(5):
        r = synthid_keyed.check_text(_text(_plain_ids(700, seed)), "lab", tokenizer=NumberTokenizer())
        assert r["status"] == "not_detected", (seed, r["p_value"])
        assert 0.47 < r["mean_g"] < 0.53


def test_a_marked_passage_inside_a_longer_document_is_located(profile_dir):
    marked = _watermarked_ids(400, seed=3)
    ids = _plain_ids(800, 11) + marked + _plain_ids(800, 12)
    profiles.save_profile(_profile())
    r = synthid_keyed.check_text(_text(ids), "lab", tokenizer=NumberTokenizer())
    assert r["status"] == "detected" and r["tests"] > 1
    best = r["best_window"]
    assert best["p_value"] < r["document"]["p_value"]
    # The strongest window overlaps the marked stretch (tokens 800–1204).
    assert best["token_start"] < 1204 and best["token_end"] > 800
    assert best["excerpt"] and len(best["excerpt"]) <= 400


def test_repeated_passages_are_not_counted_twice(profile_dir):
    """Copy-pasting a passage must not manufacture evidence."""
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    prof = profiles.validate_profile(_profile())
    once = _plain_ids(300, 5)
    single = synthid_keyed.g_value_counts(once, prof)
    doubled = synthid_keyed.g_value_counts(once + once, prof)
    assert len(doubled["ones"]) <= len(single["ones"]) + prof["ngram_len"]


def test_too_short_text_is_not_checkable(profile_dir):
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    profiles.save_profile(_profile())
    r = synthid_keyed.check_text(_text(_plain_ids(40, 1)), "lab", tokenizer=NumberTokenizer())
    assert r["status"] == "not_checkable" and r["reason"] == "too_short"
    assert "p_value" not in r and "at least 100" in r["detail"]


def test_missing_profile_runtime_or_tokenizer_is_not_checkable(profile_dir, monkeypatch):
    r = synthid_keyed.check_text("1 2 3", "nope", tokenizer=NumberTokenizer())
    assert r["status"] == "not_checkable" and r["reason"] == "profile_error" and r["profile"] is None

    profiles.save_profile(_profile())

    def no_runtime(profile):
        raise synthid_keyed.RuntimeMissing("ImportError")

    with monkeypatch.context() as m:
        m.setattr(synthid_keyed, "_reference_processor", no_runtime)
        r = synthid_keyed.check_text("1 2 3", "lab", tokenizer=NumberTokenizer())
        assert r["reason"] == "runtime_missing" and "torch" in r["detail"]
        assert r["profile"]["name"] == "lab"

    def no_tokenizer(tokenizer_id):
        raise OSError("offline")

    monkeypatch.setattr(synthid_keyed, "_reference_processor", lambda p: (None, None))
    monkeypatch.setattr(synthid_keyed, "_load_tokenizer", no_tokenizer)
    r = synthid_keyed.check_text("1 2 3", "lab")
    assert r["reason"] == "tokenizer_unavailable" and "org/model" in r["detail"]


# ── PDF provenance metadata ────────────────────────────────────────────────

def _pdf(tmp_path, name="doc.pdf", info=None, xmp=None, tail=b""):
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if info:
        writer.add_metadata(info)
    if xmp:
        from pypdf.generic import DecodedStreamObject, NameObject
        stream = DecodedStreamObject()
        stream.set_data(xmp.encode("utf-8"))
        stream[NameObject("/Type")] = NameObject("/Metadata")
        stream[NameObject("/Subtype")] = NameObject("/XML")
        writer._root_object[NameObject("/Metadata")] = writer._add_object(stream)
    path = tmp_path / name
    with open(path, "wb") as fh:
        writer.write(fh)
    if tail:
        with open(path, "ab") as fh:
            fh.write(tail)
    return str(path)


def test_pdf_metadata_reports_tools_and_is_labelled_strippable(tmp_path):
    path = _pdf(tmp_path, info={"/Producer": "pdfTeX-1.40.25", "/Creator": "LaTeX with hyperref",
                                "/Author": "A. Person"})
    meta = provenance.read_pdf_provenance(path)
    assert meta["available"] is True
    assert meta["producer"] == "pdfTeX-1.40.25" and meta["creator"] == "LaTeX with hyperref"
    assert meta["ai_tool_mentions"] == [] and meta["declares_algorithmic_source"] is False
    assert meta["c2pa"]["present"] is False
    assert "easily removed or forged" in meta["note"] and "missing metadata means nothing" in meta["note"]
    assert "A. Person" not in json.dumps(meta)      # personal fields are not read


def test_pdf_metadata_reports_an_ai_tool_named_by_the_file(tmp_path):
    xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description>'
           '<xmp:CreatorTool>ChatGPT canvas export</xmp:CreatorTool>'
           '<Iptc4xmpExt:DigitalSourceType>http://cv.iptc.org/newscodes/digitalsourcetype/'
           'trainedAlgorithmicMedia</Iptc4xmpExt:DigitalSourceType>'
           '</rdf:Description></rdf:RDF></x:xmpmeta>')
    meta = provenance.read_pdf_provenance(_pdf(tmp_path, info={"/Producer": "Skia/PDF m120"}, xmp=xmp))
    assert meta["xmp_creator_tool"] == "ChatGPT canvas export"
    assert meta["ai_tool_mentions"] == [
        {"field": "xmp_creator_tool", "value": "ChatGPT canvas export", "matched": "chatgpt"}]
    assert meta["declares_algorithmic_source"] is True


def test_pdf_c2pa_marker_is_reported_as_present_not_validated(tmp_path):
    meta = provenance.read_pdf_provenance(_pdf(tmp_path, tail=b"\n% application/c2pa\n"))
    assert meta["c2pa"]["present"] is True and meta["c2pa"]["validated"] is False
    assert "not" in meta["c2pa"]["note"].lower()


def test_pdf_metadata_unavailable_cases(tmp_path):
    assert provenance.read_pdf_provenance(None)["reason"] == "no_pdf"
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    meta = provenance.read_pdf_provenance(str(bad))
    assert meta["available"] is False and meta["reason"] == "unreadable_pdf" and meta["note"]


# ── Orchestration and the shared text rendering ────────────────────────────

def test_nothing_runs_unless_requested():
    assert watermark.run_watermark_checks("some text") is None


def test_result_reports_only_the_checks_that_ran(profile_dir, tmp_path):
    result = watermark.run_watermark_checks("1 2 3", profile="nope", pdf_path=None,
                                            provenance_metadata=True)
    assert [c["status"] for c in result["checks"]] == ["not_checkable"]
    assert "not_checked" not in result
    assert result["pdf_metadata"]["reason"] == "no_pdf"
    assert result["disclaimer"] == watermark.DISCLAIMER
    json.dumps(result)                                  # storable as-is

    only_meta = watermark.run_watermark_checks("", provenance_metadata=True, pdf_path=_pdf(tmp_path))
    assert only_meta["checks"] == [] and only_meta["pdf_metadata"]["available"] is True


def test_summary_lines_cover_every_outcome():
    assert watermark.summary_lines(None) == []
    base = {"provider": "synthid-keyed", "label": "SynthID-Text (your own keys)",
            "profile": {"name": "lab"}, "mean_g": 0.59, "expected_mean_g": 0.5, "scored_tokens": 800}
    lines = watermark.summary_lines({
        "checks": [dict(base, status="detected", p_value=2.5e-40, best_window={"excerpt": "the passage"}),
                   dict(base, status="not_detected", p_value=0.42),
                   dict(base, status="not_checkable", reason="too_short", detail="Only 12 tokens.")],
        "pdf_metadata": {"available": True, "creator": "Word", "producer": "Word", "note": "strippable",
                         "ai_tool_mentions": [{"field": "creator", "value": "ChatGPT"}],
                         "c2pa": {"present": True}},
        "disclaimer": watermark.DISCLAIMER,
    })
    text = "\n".join(lines)
    assert "[profile lab]: DETECTED (p = 2.5e-40" in text and 'strongest passage: "the passage"' in text
    assert "not detected (p = 0.42" in text and "Not evidence of human authorship." in text
    assert "not checkable — Only 12 tokens." in text
    assert "Not checked" not in text
    assert "PDF metadata: Word\n" in text and "names an AI tool in creator: ChatGPT" in text
    assert "signature not validated" in text and text.endswith(watermark.DISCLAIMER)

    assert "signature not validated" not in "\n".join(watermark.summary_lines({
        "pdf_metadata": {"available": True, "c2pa": {"present": True}},
        "content_credentials": {"available": True, "items": [], "images": {"checked": 0}}}))

    lines = watermark.summary_lines({"checks": [], "pdf_metadata": {"available": False, "reason": "no_pdf"}})
    assert lines == ["PDF metadata: not available (no_pdf)"]


# ── Wrapper (shared by CLI, bulk and web) ──────────────────────────────────

def _bare_checker(**attrs):
    from backend.refchecker_wrapper import ProgressRefChecker
    checker = object.__new__(ProgressRefChecker)
    checker.check_id = 7
    events = []

    async def emit(kind, data):
        events.append((kind, data))

    checker.emit_progress = emit
    for k, v in attrs.items():
        setattr(checker, k, v)
    return checker, events


def test_wrapper_accepts_the_options():
    from backend.refchecker_wrapper import ProgressRefChecker
    params = inspect.signature(ProgressRefChecker.__init__).parameters
    assert params["watermark_profile"].default is None
    assert params["provenance_metadata"].default is False


def test_wrapper_runs_nothing_by_default():
    checker, events = _bare_checker(watermark_profile=None, provenance_metadata=False)
    assert asyncio.run(checker._run_watermark_checks("text", "/x.pdf")) is None
    assert events == []


def test_wrapper_runs_the_checks_and_emits_the_result(monkeypatch, tmp_path):
    seen = {}

    def fake(text, **options):
        seen.update(options, text=text)
        return {"checks": [], "disclaimer": "d"}

    monkeypatch.setattr(watermark, "run_watermark_checks", fake)
    checker, events = _bare_checker(watermark_profile="lab", provenance_metadata=True)
    result = asyncio.run(checker._run_watermark_checks("body", "/p.pdf"))
    assert result == {"checks": [], "disclaimer": "d"}
    assert seen == {"text": "body", "profile": "lab", "pdf_path": "/p.pdf", "provenance_metadata": True,
                    "chatbot_traces": False, "openai_provenance": False, "openai_api_key": None}
    assert events == [("watermark_result", {"checks": [], "disclaimer": "d", "check_id": 7})]


@pytest.mark.parametrize("attrs,runs", [
    ({}, False), ({"chatbot_traces": True}, True), ({"ai_detection_enabled": True}, True)])
def test_leftover_chatbot_text_is_searched_when_asked_or_with_ai_detection(attrs, runs):
    checker, events = _bare_checker(**attrs)
    result = asyncio.run(checker._run_watermark_checks("Rates fell oaicite:2 in 2021.", None))
    assert bool(result) is runs and bool(events) is runs
    if runs:
        assert result["chatbot_traces"]["status"] == "found"


def test_wrapper_never_fails_the_check(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(watermark, "run_watermark_checks", boom)
    checker, events = _bare_checker(watermark_profile="lab", provenance_metadata=False)
    assert asyncio.run(checker._run_watermark_checks("body", None)) is None and events == []


# ── CLI ────────────────────────────────────────────────────────────────────

def _cli(argv, capsys):
    from backend import cli
    rc = cli.run_check(cli.parse_args(["check"] + argv))
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_cli_lists_providers(profile_dir, capsys):
    rc, out, _ = _cli(["--list-watermark-providers", "--json"], capsys)
    payload = json.loads(out)
    assert rc == 0 and payload["profiles"] == []
    assert [p["key"] for p in payload["providers"]] == ["synthid-keyed", "openai-images"]

    rc, out, _ = _cli(["--list-watermark-providers"], capsys)
    assert rc == 0 and "synthid-keyed" in out and "NOT AVAILABLE" not in out
    assert "No stored key profiles" in out and "ChatGPT" in out  # the disclaimer names it


def test_cli_saves_lists_and_removes_a_profile(profile_dir, tmp_path, capsys):
    path = tmp_path / "p.json"
    path.write_text(json.dumps(_profile()))
    rc, out, _ = _cli(["--save-watermark-profile", str(path)], capsys)
    assert rc == 0 and "Stored watermark profile 'lab' (30 keys" in out and str(KEYS[0]) not in out
    rc, out, _ = _cli(["--list-watermark-providers"], capsys)
    assert "lab: tokenizer=org/model keys=30 ngram_len=5" in out and str(KEYS[0]) not in out
    rc, out, _ = _cli(["--remove-watermark-profile", "lab"], capsys)
    assert rc == 0 and profiles.list_profiles() == []
    rc, _, err = _cli(["--remove-watermark-profile", "lab"], capsys)
    assert rc == 1 and "no stored watermark profile" in err

    path.write_text(json.dumps(_profile(keys=[])))
    rc, _, err = _cli(["--save-watermark-profile", str(path)], capsys)
    assert rc == 1 and "'keys' must be a list" in err


def test_cli_passes_the_options_to_the_shared_checker(monkeypatch):
    from backend import cli
    captured = {}

    class FakeChecker:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(cli, "ProgressRefChecker", FakeChecker, raising=False)
    import backend.refchecker_wrapper as wrapper
    monkeypatch.setattr(wrapper, "ProgressRefChecker", FakeChecker)
    args = cli.parse_args(["check", "--paper", "x.pdf", "--watermark-profile", "lab",
                           "--provenance-metadata", "--chatbot-traces", "--openai-provenance"])
    args._selected_detectors = []
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    cli._build_checker(args)
    assert captured["watermark_profile"] == "lab" and captured["provenance_metadata"] is True
    assert captured["chatbot_traces"] is True and captured["openai_provenance"] is True
    assert captured["openai_provenance_api_key"] == "sk-env"

    args = cli.parse_args(["check", "--paper", "x.pdf"])
    args._selected_detectors = []
    cli._build_checker(args)
    assert captured["watermark_profile"] is None and captured["provenance_metadata"] is False
    assert captured["chatbot_traces"] is False and captured["openai_provenance"] is False
    assert captured["openai_provenance_api_key"] is None      # an unrelated key is not picked up


def test_cli_report_prints_the_shared_summary(capsys):
    from backend import cli
    result = {"checks": [{"provider": "synthid-keyed", "label": "SynthID-Text (your own keys)",
                          "profile": {"name": "lab"}, "status": "not_detected", "p_value": 0.5,
                          "scored_tokens": 900}],
              "disclaimer": watermark.DISCLAIMER}
    cli._print_human_report({"summary": {}, "references": [], "paper_source": "p",
                             "source_type": "file", "watermark": result})
    out = capsys.readouterr().out
    assert "AI marks and chatbot traces (advisory)" in out
    for line in watermark.summary_lines(result):
        assert line in out


# ── Backend API ────────────────────────────────────────────────────────────

@pytest.fixture
def client(profile_dir, monkeypatch):
    from fastapi.testclient import TestClient
    from backend import main as backend_main
    from backend.auth import UserInfo, require_user
    app = backend_main.app
    app.dependency_overrides[require_user] = lambda: UserInfo(id=1, provider="test")
    monkeypatch.setattr(backend_main, "is_multiuser_mode", lambda: False)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(require_user, None)


def test_api_roster_and_profile_lifecycle(client):
    body = client.get("/api/watermark/providers").json()
    assert body["profiles"] == [] and body["disclaimer"] == watermark.DISCLAIMER
    assert [p["key"] for p in body["providers"]] == ["synthid-keyed", "openai-images"]

    r = client.post("/api/watermark/profiles", json=_profile())
    assert r.status_code == 200 and r.json()["profile"]["name"] == "lab"
    assert str(KEYS[0]) not in r.text
    listing = client.get("/api/watermark/providers")
    assert [p["name"] for p in listing.json()["profiles"]] == ["lab"]
    assert str(KEYS[0]) not in listing.text and "keys" not in listing.json()["profiles"][0]

    r = client.post("/api/watermark/profiles", json=_profile(keys=[]))
    assert r.status_code == 400 and "'keys' must be a list" in r.json()["detail"]

    assert client.delete("/api/watermark/profiles/lab").status_code == 200
    assert client.delete("/api/watermark/profiles/lab").status_code == 404
    # A traversal attempt never reaches the filesystem (unrouted or rejected).
    assert client.delete("/api/watermark/profiles/..%2F..%2Fx").status_code in (400, 404, 405)
    assert client.delete("/api/watermark/profiles/..x").status_code == 400


def test_api_profile_changes_are_admin_only_in_multiuser_mode(client, monkeypatch):
    from backend import main as backend_main
    monkeypatch.setattr(backend_main, "is_multiuser_mode", lambda: True)
    assert client.post("/api/watermark/profiles", json=_profile()).status_code == 403
    assert client.delete("/api/watermark/profiles/lab").status_code == 403
    assert client.get("/api/watermark/providers").status_code == 200
    assert profiles.list_profiles() == []


def test_api_requests_can_only_name_a_stored_profile():
    from backend import main as backend_main
    ok = backend_main._stored_watermark_profile
    assert ok("lab") == "lab" and ok("  lab-2.v1 ") == "lab-2.v1"
    for bad in (None, "", "/etc/passwd", "../x", "a/b", "C:\\x.json", "x" * 80, 5):
        assert ok(bad) is None


def test_api_check_options_reach_the_checker():
    from backend import main as backend_main
    for fn in (backend_main.run_check,):
        params = inspect.signature(fn).parameters
        assert params["watermark_profile"].default is None
        assert params["provenance_metadata"].default is False
    fields = backend_main.BatchUrlsRequest.model_fields if hasattr(backend_main, "BatchUrlsRequest") else None
    if fields is not None:
        assert "watermark_profile" in fields and "provenance_metadata" in fields
    src = inspect.getsource(backend_main)
    for name in ("chatbot_traces", "openai_provenance", "openai_provenance_api_key"):
        assert name in inspect.signature(backend_main.run_check).parameters
        assert src.count(f"{name}: ") == 5            # two JSON bodies, two forms, the runner
    assert src.count("watermark_profile=watermark_profile, provenance_metadata=provenance_metadata") == 3


def test_result_is_stored_and_returned_with_the_check(tmp_path):
    from backend.database import Database
    db = Database(str(tmp_path / "wm.db"))
    result = {"checks": [{"provider": "synthid-keyed", "status": "not_detected", "p_value": 0.4}],
              "disclaimer": watermark.DISCLAIMER}

    async def go():
        await db.init_db()
        cid = await db.create_pending_check("T", "s", "file")
        await db.update_check_results(
            check_id=cid, paper_title="T", total_refs=0, errors_count=0, warnings_count=0,
            suggestions_count=0, unverified_count=0, refs_with_errors=0,
            refs_with_warnings_only=0, refs_verified=0, results=[], watermark=result)
        other = await db.create_pending_check("U", "s", "file")
        return await db.get_check_by_id(cid), await db.get_check_by_id(other)

    stored, untouched = asyncio.run(go())
    assert stored["watermark"] == result and "watermark_json" not in stored
    assert "watermark" not in untouched


# ── Exports (bulk and single reports) ──────────────────────────────────────

def _check_with_watermark():
    return {
        "paper_title": "A paper", "results": [], "timestamp": "2026-12-01",
        "watermark": {
            "checks": [{"provider": "synthid-keyed", "label": "SynthID-Text (your own keys)",
                        "profile": {"name": "lab"}, "status": "detected", "p_value": 1e-30,
                        "mean_g": 0.6, "expected_mean_g": 0.5, "scored_tokens": 700,
                        "best_window": {"excerpt": "<b>marked</b> passage"}}],
            "disclaimer": watermark.DISCLAIMER,
        },
    }


def test_exports_carry_the_watermark_section():
    from backend import export
    check = _check_with_watermark()
    md = export.serialize_check_to_markdown(check)
    assert "## AI marks and chatbot traces (advisory)" in md
    assert "DETECTED (p = 1e-30" in md and "Not checked" not in md
    assert watermark.DISCLAIMER in md

    html = export.serialize_check_to_html(check)
    assert "AI marks and chatbot traces (advisory)" in html and "DETECTED" in html
    assert "<b>marked</b>" not in html and "&lt;b&gt;marked&lt;/b&gt;" in html

    batch_md = export.serialize_batch_to_markdown([check, {"paper_title": "Plain", "results": []}])
    assert batch_md.count("AI marks and chatbot traces (advisory)") == 1


def test_exports_omit_the_section_when_not_run_or_not_selected():
    from backend import export
    heading = export._WATERMARK_HEADING
    assert heading not in export.serialize_check_to_markdown({"paper_title": "P", "results": []})
    md = export.serialize_check_to_markdown(_check_with_watermark(), sections={"summary", "references"})
    assert heading not in md


def test_every_report_quotes_a_leftover_trace_the_same_way():
    """CLI, bulk and single exports render the one shared sentence."""
    from backend import export
    result = watermark.run_watermark_checks("Rates fell oaicite:2 in 2021.", chatbot_traces=True)
    check = {"paper_title": "P", "results": [], "watermark": result}
    line = next(x.strip() for x in watermark.summary_lines(result) if "oaicite:2" in x)
    assert "line 1 of the extracted text" in line
    assert line in export.serialize_check_to_markdown(check)
    assert line in export.serialize_batch_to_markdown([check])
    assert export._e(line) in export.serialize_check_to_html(check)


@pytest.mark.parametrize("producer,named", [("Lombard Press PDF 2", False), ("Hubbard Typesetter", False), ("ChatGPT", True),
                                            ("gpt-4o export", True), ("Google Gemini", True), ("bard/1.0", True)])
def test_a_program_name_that_contains_an_ai_name_is_not_an_ai_tool(tmp_path, producer, named):
    from pypdf import PdfWriter
    from refchecker.watermark.provenance import read_pdf_provenance
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.add_metadata({"/Producer": producer})
    path = tmp_path / "doc.pdf"
    writer.write(str(path))
    assert bool(read_pdf_provenance(str(path))["ai_tool_mentions"]) is named
