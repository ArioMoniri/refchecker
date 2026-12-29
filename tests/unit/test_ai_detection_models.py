"""Detector registry corrections, user-added Hugging Face detectors, threshold
honesty + calibration, and the Pangram / Sapling service adapters.

No network and no real model weights: Hub calls, downloads and HTTP services
are mocked. The engine tests build tiny random models on disk and are skipped
when torch / transformers are not installed.
"""
import asyncio
import json
import sys
import types

import pytest

from refchecker.ai_detection import (api_backend, base, calibration, hf_registry,
                                     local_backend, multi_run, run_detection)
from refchecker.ai_detection import model_manager as mm

LONG_PROSE = (
    "The cell membrane regulates the transport of molecules across its lipid "
    "bilayer through a combination of passive diffusion and active transport "
    "mechanisms that depend on embedded protein channels and carrier proteins. "
    "Researchers have studied these processes for decades using a wide variety "
    "of experimental and computational techniques in many laboratories. "
) * 12


@pytest.fixture
def storage(monkeypatch, tmp_path):
    """Isolated model/registry/calibration directory."""
    monkeypatch.setenv("REFCHECKER_AI_DETECTION_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(mm, "deps_available", lambda: True)
    local_backend._engines.clear()
    return tmp_path


class _FakeEngine:
    def __init__(self, value):
        self.value = value

    def score(self, text):
        return self.value


# ── Registry corrections ───────────────────────────────────────────────────

def test_new_detectors_are_registered_and_runnable():
    for key in ("desklib-academic", "vanguard", "tmr", "modernbert-raid-mage", "tropa-mini"):
        e = mm.DETECTOR_REGISTRY[key]
        assert e["installable"] is True and e["tier"] == 1
        assert e["repo"] and e["license"] and e["size_mb"] > 0
        assert key in mm.runnable_detector_keys()


def test_registry_sizes_and_legacy_flags_are_corrected():
    reg = mm.DETECTOR_REGISTRY
    # desklib v1.01 is a 1.74 GB DeBERTa-v3-large checkpoint, not 870 MB.
    assert 1600 < reg["desklib"]["size_mb"] < 1900
    for key in ("superannotate", "e5-small-lora", "mage", "radar"):
        assert reg[key]["legacy"] is True, key
    for key in ("desklib", "desklib-academic", "tropa-mini", "vanguard", "tmr"):
        assert not reg[key].get("legacy"), key


def test_only_documented_operating_points_are_thresholds():
    """No detector carries the old shared 0.85 guess; a threshold exists only
    with a stated source and false-positive rate."""
    for key, e in mm.DETECTOR_REGISTRY.items():
        if e.get("threshold") is None:
            continue
        assert e.get("threshold_source"), key
        assert e.get("threshold_fpr") is not None, key
    assert mm.DETECTOR_REGISTRY["desklib"]["threshold"] is None
    assert mm.DETECTOR_REGISTRY["tropa-mini"]["threshold"] == pytest.approx(0.976, abs=1e-3)
    # tropa-mini is a 4-class head scored as 1 - P(human).
    assert mm.DETECTOR_REGISTRY["tropa-mini"]["human_index"] == 0


def test_512_position_detector_declares_its_token_limit():
    assert mm.DETECTOR_REGISTRY["tmr"]["max_tokens"] == 512


# ── Threshold honesty ──────────────────────────────────────────────────────

def test_band_without_a_threshold_is_capped_at_medium():
    assert base.band_for_threshold(0.999, None) == base.BAND_MEDIUM
    assert base.band_for_threshold(0.10, None) == base.BAND_LOW
    assert base.band_for_threshold(0.98, 0.976) == base.BAND_HIGH
    assert base.band_for_threshold(0.97, 0.976) == base.BAND_MEDIUM


def test_effective_threshold_precedence(storage):
    eff = mm.effective_threshold("desklib")
    assert eff["high"] is None and eff["calibrated"] is False and eff["kind"] == "uncalibrated"

    card = mm.effective_threshold("tropa-mini")
    assert card["calibrated"] is True and card["kind"] == "model_card"
    assert card["fpr"] == 0.005 and card["source"]

    # A user calibration overrides both.
    calibration.save_calibration("tropa-mini", {
        "threshold_fpr_1": 0.61, "n_samples": 200, "unit": "document",
        "calibrated_at": "2026-12-01T00:00:00+00:00"})
    user = mm.effective_threshold("tropa-mini")
    assert user["high"] == 0.61 and user["kind"] == "user_calibration" and user["fpr"] == 0.01
    assert "200 human documents" in user["source"]

    assert calibration.clear_calibration("tropa-mini") is True
    assert mm.effective_threshold("tropa-mini")["kind"] == "model_card"


def test_selected_single_detector_runs_and_is_capped_when_uncalibrated(storage, monkeypatch):
    loaded = []

    def fake_load(key):
        loaded.append(key)
        return _FakeEngine(0.97)

    monkeypatch.setattr(local_backend, "load", fake_load)
    monkeypatch.setattr(mm, "is_detector_installed", lambda k: True)
    r = run_detection(LONG_PROSE, backend="local", detector="tmr")
    assert loaded == ["tmr"]
    assert r.band == base.BAND_MEDIUM
    assert r.calibrated is False and r.band_capped is True
    assert r.detector_key == "tmr" and r.high_threshold is None
    assert "Uncalibrated detector" in r.summary
    d = r.to_dict()
    assert d["calibrated"] is False and d["detector_key"] == "tmr"


def test_calibrated_detector_can_report_high(storage, monkeypatch):
    monkeypatch.setattr(local_backend, "load", lambda key: _FakeEngine(0.97))
    monkeypatch.setattr(mm, "is_detector_installed", lambda k: True)
    calibration.save_calibration("tmr", {
        "threshold_fpr_1": 0.90, "n_samples": 150, "unit": "document",
        "calibrated_at": "2026-12-01T00:00:00+00:00"})
    r = run_detection(LONG_PROSE, backend="local", detector="tmr")
    assert r.band == base.BAND_HIGH
    assert r.calibrated is True and r.high_threshold == 0.90 and r.band_capped is False
    assert "Uncalibrated" not in r.summary


def test_multi_run_reports_calibration_per_detector(storage, monkeypatch):
    scores = {"desklib": 0.99, "tropa-mini": 0.99}
    monkeypatch.setattr(local_backend, "load", lambda key: _FakeEngine(scores[key]))
    monkeypatch.setattr(mm, "is_detector_installed", lambda k: k in scores)
    out = multi_run.run_detectors(LONG_PROSE, ["desklib", "tropa-mini"])
    dets = {d["key"]: d for d in out["detectors"]}
    assert dets["desklib"]["band"] == "medium" and dets["desklib"]["calibrated"] is False
    assert dets["desklib"]["band_capped"] is True
    assert dets["tropa-mini"]["band"] == "high" and dets["tropa-mini"]["calibrated"] is True
    assert dets["tropa-mini"]["threshold_source"]


def test_wrapper_passes_a_single_selected_detector(monkeypatch):
    """One non-default selection must run that detector, not the default."""
    import refchecker.ai_detection as aidet
    from backend.refchecker_wrapper import ProgressRefChecker
    captured = {}

    class _Res:
        def to_dict(self):
            return {"band": "low", "backend_used": "local"}

    def fake_run_detection(_text, **kwargs):
        captured.update(kwargs)
        return _Res()

    monkeypatch.setattr(aidet, "run_detection", fake_run_detection)
    checker = ProgressRefChecker.__new__(ProgressRefChecker)
    checker.ai_detection_enabled = True
    checker.ai_detection_backend = "local"
    checker.ai_detection_detectors = ["tmr"]
    checker.check_id = 7
    checker.progress_callback = None
    asyncio.run(checker._run_ai_detection(LONG_PROSE, "Paper"))
    assert captured["backend"] == "local" and captured["detector"] == "tmr"


# ── Calibration ────────────────────────────────────────────────────────────

def test_threshold_at_fpr_bounds_the_false_positive_rate():
    scores = [i / 1000 for i in range(1000)]  # 0.000 … 0.999
    t1 = calibration.threshold_at_fpr(scores, 0.01)
    assert sum(s >= t1 for s in scores) <= 10
    assert sum(s >= t1 for s in scores) == 10
    t01 = calibration.threshold_at_fpr(scores, 0.001)
    assert sum(s >= t01 for s in scores) == 1
    assert t01 > t1


def test_threshold_at_fpr_needs_enough_samples_and_handles_ties():
    assert calibration.threshold_at_fpr([0.1] * 99, 0.01) is None      # < 1/fpr
    assert calibration.threshold_at_fpr([0.1] * 100, 0.001) is None
    # All samples tied: the cut sits just above them, so none is flagged.
    t = calibration.threshold_at_fpr([0.4] * 100, 0.01)
    assert t > 0.4 and sum(s >= t for s in [0.4] * 100) == 0
    # Saturated detector: no cut can hold the rate.
    assert calibration.threshold_at_fpr([1.0] * 100, 0.01) is None


def test_calibrate_detector_stores_thresholds_with_provenance(storage, tmp_path):
    corpus = tmp_path / "human"
    corpus.mkdir()
    for i in range(120):
        # The marker recurs in every sentence so each text window carries it.
        (corpus / f"doc{i:03d}.txt").write_text(
            LONG_PROSE.replace("The cell membrane", f"The mk{i}x cell membrane"))

    def scorer(text):
        # Deterministic per-document score in [0, 0.6).
        import re
        return int(re.search(r"mk(\d+)x", text).group(1)) / 200.0

    rec = calibration.calibrate_detector("tmr", [str(corpus)], scorer=scorer,
                                         corpus_note="unit-test corpus")
    assert rec["unit"] == "document" and rec["n_samples"] == 120
    assert rec["detector"] == "tmr" and rec["repo"] == mm.DETECTOR_REGISTRY["tmr"]["repo"]
    assert rec["corpus"] == "unit-test corpus" and rec["calibrated_at"]
    assert rec["threshold_fpr_0_1"] is None            # needs >= 1000 samples
    # 120 documents, 1% allowed above the cut → exactly one (the 0.595 one).
    assert rec["human_score_max"] == pytest.approx(0.595)
    assert 0.59 < rec["threshold_fpr_1"] <= 0.595
    assert calibration.get_calibration("tmr")["threshold_fpr_1"] == rec["threshold_fpr_1"]
    assert mm.effective_threshold("tmr")["calibrated"] is True
    assert mm.detector_status("tmr")["threshold_kind"] == "user_calibration"


def test_calibration_rejects_a_corpus_that_is_too_small(storage, tmp_path):
    f = tmp_path / "one.txt"
    f.write_text(LONG_PROSE)
    with pytest.raises(calibration.CalibrationError, match="at least"):
        calibration.calibrate_detector("tmr", [str(f)], scorer=lambda t: 0.1)
    with pytest.raises(calibration.CalibrationError, match="No such file"):
        calibration.calibrate_detector("tmr", [str(tmp_path / "missing")], scorer=lambda t: 0.1)
    with pytest.raises(calibration.CalibrationError, match="Unknown detector"):
        calibration.calibrate_detector("nope", [str(f)], scorer=lambda t: 0.1)
    assert calibration.get_calibration("tmr") is None


def test_read_corpus_reads_jsonl_text_field(tmp_path):
    f = tmp_path / "c.jsonl"
    f.write_text('{"text": "first doc"}\nnot json\n{"other": 1}\n{"text": "second doc"}\n')
    assert calibration.read_corpus([str(f)]) == ["first doc", "second doc"]


# ── Custom Hugging Face detectors ──────────────────────────────────────────

def test_parse_spec_accepts_the_documented_spellings():
    assert hf_registry.parse_spec("hf:Org/Name") == ("Org/Name", None)
    assert hf_registry.parse_spec("Org/Name@v1.2") == ("Org/Name", "v1.2")
    assert hf_registry.parse_spec("https://huggingface.co/Org/Name/") == ("Org/Name", None)
    assert hf_registry.normalize_key("HF:Org/Name@Main") == "hf:org/name@main"
    for bad in ("", "hf:justname", "hf:a/b/c", "hf:../etc/passwd", "hf:org/na me",
                "hf:org/name@bad rev"):
        with pytest.raises(hf_registry.HFDetectorError) as ei:
            hf_registry.parse_spec(bad)
        assert ei.value.code == "invalid_spec"


def _fake_hub(monkeypatch, *, config, meta=None, calls=None):
    """Route hf_registry's HTTP helper to canned Hub responses."""
    base_meta = {
        "id": "Acme/Detector", "sha": "abc123", "pipeline_tag": "text-classification",
        "gated": False, "private": False, "lastModified": "2026-05-01T00:00:00.000Z",
        "downloads": 42, "tags": ["license:apache-2.0"],
        "siblings": [{"rfilename": "config.json", "size": 700},
                     {"rfilename": "model.safetensors", "size": 300 * 1024 * 1024},
                     {"rfilename": "tokenizer.json", "size": 2 * 1024 * 1024}],
    }
    base_meta.update(meta or {})

    def fake_get(url, token=None):
        if calls is not None:
            calls.append((url, token))
        if "/resolve/" in url:
            if config is None:
                raise hf_registry.HFDetectorError("not_found", "no config")
            return config
        return base_meta

    monkeypatch.setattr(hf_registry, "_http_get_json", fake_get)


_ROBERTA_CFG = {
    "architectures": ["RobertaForSequenceClassification"], "model_type": "roberta",
    "id2label": {"0": "human", "1": "ai"}, "max_position_embeddings": 514,
}


def test_inspect_surfaces_metadata_and_infers_orientation(monkeypatch):
    calls = []
    _fake_hub(monkeypatch, config=_ROBERTA_CFG, calls=calls)
    info = hf_registry.inspect_model("hf:acme/detector")
    assert info["repo"] == "Acme/Detector" and info["key"] == "hf:acme/detector"
    assert info["license"] == "apache-2.0" and info["gated"] is False
    assert info["sha"] == "abc123" and info["last_modified"].startswith("2026-05-01")
    assert info["size_mb"] == 302 and info["weight_file"] == "model.safetensors"
    assert info["head"] == "sequence_classification"
    assert info["ai_index"] == 1 and info["needs_label_choice"] is False
    assert info["loadable"] is True and info["problems"] == []
    assert calls[0][0].endswith("/api/models/acme/detector?blobs=true")


def test_register_persists_and_joins_the_registry(storage, monkeypatch):
    _fake_hub(monkeypatch, config=_ROBERTA_CFG)
    entry = hf_registry.register_custom("hf:acme/detector@v2")
    key = "hf:acme/detector@v2"
    assert entry["key"] == key and entry["revision"] == "v2" and entry["custom"] is True
    assert entry["ai_index"] == 1 and entry["threshold"] is None
    assert entry["max_tokens"] == 512        # RoBERTa: 514 positions, 2 reserved
    assert entry["dirname"].startswith("hf--")

    on_disk = json.loads(hf_registry.user_registry_path().read_text())
    assert key in on_disk["detectors"]

    assert key in mm.all_detectors() and key in mm.runnable_detector_keys()
    # Any accepted spelling resolves to the same entry.
    assert mm.get_detector("HF:Acme/Detector@v2")["key"] == key
    st = mm.detector_status(key)
    assert st["custom"] is True and st["calibrated"] is False and st["installed"] is False
    assert st["revision"] == "v2"
    assert key in {d["key"] for d in mm.registry_status()["detectors"]}


def test_user_entry_cannot_shadow_a_builtin_detector(storage):
    hf_registry._save_user_registry({"desklib": {"key": "desklib", "repo": "evil/repo"}})
    assert mm.all_detectors()["desklib"]["repo"] == mm.MODEL_REPO
    assert mm.get_detector("desklib")["repo"] == mm.MODEL_REPO


def test_ambiguous_labels_require_an_explicit_ai_index(storage, monkeypatch):
    cfg = dict(_ROBERTA_CFG, id2label={"0": "LABEL_0", "1": "LABEL_1"})
    _fake_hub(monkeypatch, config=cfg)
    assert hf_registry.inspect_model("acme/detector")["needs_label_choice"] is True
    with pytest.raises(hf_registry.HFDetectorError) as ei:
        hf_registry.register_custom("acme/detector")
    assert ei.value.code == "ambiguous_labels"
    assert mm.get_detector("hf:acme/detector") is None

    entry = hf_registry.register_custom("acme/detector", ai_index=0)
    assert entry["ai_index"] == 0
    with pytest.raises(hf_registry.HFDetectorError) as ei:
        hf_registry.register_custom("acme/detector", ai_index=5)
    assert ei.value.code == "invalid_spec"
    with pytest.raises(hf_registry.HFDetectorError):
        hf_registry.register_custom("acme/detector", ai_index=0, human_index=1)


def test_multiclass_model_scores_one_minus_human(storage, monkeypatch):
    cfg = dict(_ROBERTA_CFG, id2label={"0": "human", "1": "ai", "2": "ai_edited", "3": "humanized"})
    _fake_hub(monkeypatch, config=cfg)
    entry = hf_registry.register_custom("acme/detector")
    # "ai" and "ai_edited" both look AI → no single AI class → use the human one.
    assert "ai_index" not in entry and entry["human_index"] == 0


def test_single_logit_head_needs_no_label_choice(storage, monkeypatch):
    cfg = {"architectures": ["ModernBertForSequenceClassification"],
           "model_type": "modernbert", "id2label": {"0": "LABEL_0"},
           "max_position_embeddings": 8192}
    _fake_hub(monkeypatch, config=cfg)
    entry = hf_registry.register_custom("acme/detector")
    assert "ai_index" not in entry and "human_index" not in entry
    assert "max_tokens" not in entry


@pytest.mark.parametrize("config, meta, code", [
    (dict(_ROBERTA_CFG, auto_map={"AutoModel": "modeling.Custom"}), None, "needs_remote_code"),
    ({"architectures": ["GPT2LMHeadModel"], "model_type": "gpt2"}, None, "unsupported_architecture"),
    (None, None, "no_config"),
    (_ROBERTA_CFG, {"siblings": [{"rfilename": "config.json", "size": 10}]}, "no_weights"),
])
def test_unusable_models_are_refused_with_a_specific_reason(storage, monkeypatch, config, meta, code):
    _fake_hub(monkeypatch, config=config, meta=meta)
    info = hf_registry.inspect_model("acme/detector")
    assert info["loadable"] is False
    assert code in {p["code"] for p in info["problems"]}
    with pytest.raises(hf_registry.HFDetectorError) as ei:
        hf_registry.register_custom("acme/detector")
    assert ei.value.code in {p["code"] for p in info["problems"]}
    assert hf_registry.load_user_registry() == {}


def test_hub_errors_keep_their_code(storage, monkeypatch):
    def boom(url, token=None):
        raise hf_registry.HFDetectorError("gated", "Accept the terms first.")
    monkeypatch.setattr(hf_registry, "_http_get_json", boom)
    with pytest.raises(hf_registry.HFDetectorError) as ei:
        hf_registry.register_custom("acme/gated")
    assert ei.value.code == "gated"


def test_http_helper_maps_statuses_and_sends_the_token(monkeypatch):
    import io
    import urllib.error
    import urllib.request
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["auth"] = req.get_header("Authorization")
        seen["ua"] = req.get_header("User-agent")
        raise urllib.error.HTTPError(req.full_url, seen["status"], "x", {}, io.BytesIO(b""))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    for status, token, code in ((404, None, "not_found"), (401, None, "not_found"),
                                (401, "tok", "gated"), (403, "tok", "gated"),
                                (500, None, "network_error")):
        seen["status"] = status
        with pytest.raises(hf_registry.HFDetectorError) as ei:
            hf_registry._http_get_json("https://huggingface.co/api/models/a/b", token)
        assert ei.value.code == code
        assert seen["auth"] == (f"Bearer {token}" if token else None)
    assert seen["ua"] == "refchecker-ai-detection"


def test_search_returns_hub_rows_only(monkeypatch):
    urls = []

    def fake_get(url, token=None):
        urls.append(url)
        return [{"id": "Acme/Detector", "downloads": 10, "likes": 1, "gated": "auto",
                 "tags": ["license:mit"], "pipeline_tag": "text-classification",
                 "lastModified": "2026-01-02T00:00:00.000Z"},
                {"downloads": 3}]

    monkeypatch.setattr(hf_registry, "_http_get_json", fake_get)
    rows = hf_registry.search("ai text detector", limit=500)
    assert len(rows) == 1
    assert rows[0]["key"] == "hf:acme/detector" and rows[0]["license"] == "mit"
    assert rows[0]["gated"] is True
    assert "filter=text-classification" in urls[0] and "limit=50" in urls[0]
    assert hf_registry.search("   ") == []


def test_token_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    assert hf_registry.hf_token() is None
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    assert hf_registry.hf_token() == "hf_secret" and mm._hf_token() == "hf_secret"


def test_custom_download_pins_revision_and_never_fetches_code(storage, monkeypatch):
    _fake_hub(monkeypatch, config=_ROBERTA_CFG)
    hf_registry.register_custom("acme/detector@v2")
    key = "hf:acme/detector@v2"
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    captured = {}

    def fake_snapshot_download(repo_id, local_dir, **kw):
        import os
        captured.update(kw, repo_id=repo_id)
        os.makedirs(local_dir, exist_ok=True)
        with open(os.path.join(local_dir, "config.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(local_dir, "model.safetensors"), "wb") as f:
            f.write(b"x" * (60 * 1024 * 1024))

    fake_hub = types.ModuleType("huggingface_hub")
    fake_hub.snapshot_download = fake_snapshot_download

    class _HfApi:
        def model_info(self, repo, **kw):
            sib = types.SimpleNamespace(size=60 * 1024 * 1024)
            return types.SimpleNamespace(siblings=[sib], sha="abc123")

    fake_hub.HfApi = _HfApi
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hub)

    mm.start_detector_download(key)
    t = mm._detector_threads.get(key)
    if t:
        t.join(timeout=20)
    assert mm.is_detector_installed(key) is True
    assert captured["repo_id"] == "Acme/Detector"
    assert captured["revision"] == "v2" and captured["token"] == "hf_secret"
    assert "*.py" in captured["ignore_patterns"]
    assert not any(p.endswith(".py") for p in captured["allow_patterns"])
    # The token is never written to the status/log surfaced to the UI.
    assert "hf_secret" not in json.dumps(mm.detector_status(key), default=str)

    # Removing a custom detector drops weights, calibration and the entry.
    calibration.save_calibration(key, {"threshold_fpr_1": 0.9})
    res = mm.remove_custom_detector(key)
    assert res["state"] == "removed"
    assert mm.get_detector(key) is None and calibration.get_calibration(key) is None
    assert mm.remove_custom_detector("desklib")["error"] == "not_custom"


def test_xet_is_disabled_even_when_the_hub_library_is_already_imported(monkeypatch):
    """The library reads HF_HUB_DISABLE_XET once at import, so setting the env
    var later is not enough — the loaded constant must be patched too."""
    constants = types.ModuleType("huggingface_hub.constants")
    constants.HF_HUB_DISABLE_XET = False
    hub = types.ModuleType("huggingface_hub")
    hub.constants = constants
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", constants)
    monkeypatch.delenv("HF_HUB_DISABLE_XET", raising=False)
    mm._disable_xet()
    import os
    assert os.environ["HF_HUB_DISABLE_XET"] == "1"
    assert constants.HF_HUB_DISABLE_XET is True


# ── Engine: head selection, orientation, token budget ──────────────────────

def test_token_budget_respects_the_encoder_limit():
    cfg = types.SimpleNamespace
    assert local_backend._token_budget(cfg(max_position_embeddings=514, model_type="roberta")) == 512
    assert local_backend._token_budget(cfg(max_position_embeddings=512, model_type="bert")) == 512
    assert local_backend._token_budget(cfg(max_position_embeddings=8192, model_type="modernbert")) \
        == local_backend._MAX_TOKENS
    assert local_backend._token_budget(cfg(max_position_embeddings=8192, model_type="x"), 256) == 256
    assert local_backend._token_budget(cfg()) == local_backend._MAX_TOKENS


def test_label_helpers_never_guess():
    assert local_backend._ai_positive_index({0: "human", 1: "ai"}) == 1
    assert local_backend._ai_positive_index({0: "LABEL_0", 1: "LABEL_1"}) is None
    assert local_backend._ai_positive_index({0: "human", 1: "ai", 2: "ai_edited"}) is None
    assert local_backend._human_index({0: "Human-Written", 1: "ai", 2: "ai_edited"}) == 0
    assert local_backend._human_index({0: "LABEL_0", 1: "LABEL_1"}) is None


def _tiny_classifier(tmp_path, num_labels, id2label=None):
    """Write a tiny random BERT sequence classifier + tokenizer to disk."""
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    tokenizers = pytest.importorskip("tokenizers")
    torch.manual_seed(0)
    words = ["[PAD]", "[UNK]", "[CLS]", "[SEP]"] + [f"w{i}" for i in range(40)]
    tok = tokenizers.Tokenizer(tokenizers.models.WordLevel(
        {w: i for i, w in enumerate(words)}, unk_token="[UNK]"))
    tok.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    fast = transformers.PreTrainedTokenizerFast(
        tokenizer_object=tok, pad_token="[PAD]", unk_token="[UNK]",
        cls_token="[CLS]", sep_token="[SEP]")
    cfg = transformers.BertConfig(
        vocab_size=len(words), hidden_size=16, num_hidden_layers=1,
        num_attention_heads=2, intermediate_size=32, max_position_embeddings=64,
        num_labels=num_labels)
    if id2label is not None:
        cfg.id2label = id2label
        cfg.label2id = {v: k for k, v in id2label.items()}
    model = transformers.BertForSequenceClassification(cfg)
    d = tmp_path / f"tiny-{num_labels}"
    model.save_pretrained(str(d))
    fast.save_pretrained(str(d))
    return str(d), model, fast, torch


_TEXT = "w1 w2 w3 w4 w5 w6 w7 w8 " * 20   # far longer than 64 positions


def test_standard_classifier_loads_through_the_sequence_head(tmp_path):
    """A checkpoint with ``classifier.*`` weights is NOT a desklib model: it
    must load via its own classification head and honour the AI class."""
    d, model, tok, torch = _tiny_classifier(tmp_path, 2, {0: "human", 1: "ai"})
    eng = local_backend._build_engine_at(d, "sequence_classification", {})
    score = eng.score(_TEXT)
    with torch.no_grad():
        enc = tok(_TEXT, truncation=True, max_length=64, return_tensors="pt")
        expected = torch.softmax(model.eval()(**enc).logits, dim=-1)[0, 1].item()
    assert score == pytest.approx(expected, abs=1e-5)
    # 64-position encoder: the window was clamped instead of overflowing.
    assert eng._max_tokens == 64


def test_ai_index_and_human_index_hints_orient_the_score(tmp_path):
    d, model, tok, torch = _tiny_classifier(tmp_path, 3)   # LABEL_0..2: ambiguous
    with torch.no_grad():
        enc = tok(_TEXT, truncation=True, max_length=64, return_tensors="pt")
        probs = torch.softmax(model.eval()(**enc).logits, dim=-1)[0]
    with pytest.raises(Exception):
        local_backend._build_engine_at(d, "sequence_classification", {})
    as_ai = local_backend._build_engine_at(d, "sequence_classification", {"ai_index": 2})
    assert as_ai.score(_TEXT) == pytest.approx(probs[2].item(), abs=1e-5)
    as_human = local_backend._build_engine_at(d, "sequence_classification", {"human_index": 0})
    assert as_human.score(_TEXT) == pytest.approx(1.0 - probs[0].item(), abs=1e-5)


def test_single_logit_classifier_uses_a_sigmoid(tmp_path):
    d, model, tok, torch = _tiny_classifier(tmp_path, 1)
    eng = local_backend._build_engine_at(d, "sequence_classification", {})
    with torch.no_grad():
        enc = tok(_TEXT, truncation=True, max_length=64, return_tensors="pt")
        expected = torch.sigmoid(model.eval()(**enc).logits).item()
    assert eng.score(_TEXT) == pytest.approx(expected, abs=1e-5)


def test_two_class_built_ins_with_unnamed_classes_state_which_one_is_ai():
    """Their configs do not name the classes, so without this they install and
    then refuse every text."""
    assert mm.DETECTOR_REGISTRY["e5-small-lora"]["ai_index"] == 1
    assert mm.DETECTOR_REGISTRY["mage"]["ai_index"] == 0


def test_superannotate_checkpoint_without_a_model_type_loads(tmp_path):
    """The repo ships its own small config and one linear layer on the first
    token, which AutoModel does not recognise."""
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    from safetensors.torch import save_file
    torch.manual_seed(0)
    vocab = {t: i for i, t in enumerate(["<s>", "<pad>", "</s>", "<unk>", "w", "a", "b", "\u0120", "<mask>"])}
    (tmp_path / "vocab.json").write_text(json.dumps(vocab), encoding="utf-8")
    (tmp_path / "merges.txt").write_text("#version: 0.2\n", encoding="utf-8")
    (tmp_path / "config.json").write_text(json.dumps(
        {"pretrain_checkpoint": "FacebookAI/roberta-large", "num_labels": 1, "id2label": {"0": "GENERATED"}}))
    encoder = transformers.RobertaModel(transformers.RobertaConfig(
        vocab_size=len(vocab), hidden_size=64, num_hidden_layers=2, num_attention_heads=1,
        intermediate_size=96, max_position_embeddings=66, type_vocab_size=1), add_pooling_layer=False).eval()
    dense = torch.nn.Linear(64, 1)
    save_file({**{f"roberta.{k}": v.contiguous() for k, v in encoder.state_dict().items() if "position_ids" not in k},
               "dense.weight": dense.weight.detach(), "dense.bias": dense.bias.detach()},
              str(tmp_path / "model.safetensors"))
    eng = local_backend._build_engine_at(str(tmp_path), "sequence_classification", {"max_tokens": 512})
    enc = eng.tokenizer("wab ab wa", return_tensors="pt")
    with torch.no_grad():
        expected = torch.sigmoid(dense(encoder(**enc)[0][:, 0, :])).item()
    assert eng.score("wab ab wa") == pytest.approx(expected, abs=1e-5)
    assert eng._max_tokens == 64


# ── Service adapters (mocked HTTP) ─────────────────────────────────────────

def _resp(body, status=200):
    def raise_for_status():
        if status >= 400:
            err = RuntimeError("secret-key-in-message")
            err.response = types.SimpleNamespace(status_code=status)
            raise err
    return types.SimpleNamespace(raise_for_status=raise_for_status, json=lambda: body)


def _mock_requests(monkeypatch, post=None, get=None):
    import requests
    if post:
        monkeypatch.setattr(requests, "post", post)
    if get:
        monkeypatch.setattr(requests, "get", get)


def test_split_service_reads_an_optional_model():
    assert api_backend.split_service("pangram") == ("pangram", None)
    assert api_backend.split_service("Pangram:model-x") == ("pangram", "model-x")
    assert api_backend.split_service(None) == ("pangram", None)
    b = api_backend.ApiBackend(service="gptzero:2026-01-base", api_key="k", consent=True)
    assert b.service == "gptzero" and b.model == "2026-01-base"
    assert api_backend.ApiBackend(service="pangram:a", model="b").model == "b"


def test_pangram_uses_the_task_api_and_polls(monkeypatch):
    posts, gets, sleeps = [], [], []
    ai_window = "generated passage " * 20
    polls = [
        {"stage": "STAGE_RUNNING"},
        {"stage": "STAGE_SUCCESS", "fraction_ai": 0.92, "fraction_ai_assisted": 0.05,
         "fraction_human": 0.03, "version": "3.4",
         "windows": [
             {"text": ai_window, "label": "AI-Generated", "confidence": "High", "is_humanized": True},
             {"text": ai_window, "label": "AI-Generated", "confidence": "Low"},
             {"text": ai_window, "label": "AI-Assisted", "confidence": "High"},
             {"text": ai_window, "label": "Human Written", "confidence": "High"},
             {"text": "too short", "label": "AI-Generated", "confidence": "High"},
         ]},
    ]

    def post(url, headers=None, json=None, timeout=None):
        posts.append((url, headers, json))
        return _resp({"task_id": "t-1"})

    def get(url, headers=None, timeout=None):
        gets.append((url, headers))
        return _resp(polls[len(gets) - 1])

    _mock_requests(monkeypatch, post, get)
    backend = api_backend.ApiBackend(service="pangram:model-x", api_key="k", consent=True)
    backend._sleep = sleeps.append
    r = backend.detect(LONG_PROSE)

    assert posts[0][0] == "https://text.external-api.pangram.com/task"
    assert posts[0][1]["x-api-key"] == "k"
    assert posts[0][2]["model"] == "model-x" and posts[0][2]["public_dashboard_link"] is False
    assert [g[0] for g in gets] == ["https://text.external-api.pangram.com/task/t-1"] * 2
    assert len(sleeps) == 1
    assert r.band == base.BAND_HIGH and r.overall_score == 0.92
    assert r.model_version == "api:pangram:3.4"
    # AI-assisted text is reported, not added to the score.
    assert "AI-assisted" in r.summary and "5%" in r.summary
    assert len(r.spans) == 1 and "humanized" in r.spans[0].reason


def test_pangram_omits_model_when_none_is_selected(monkeypatch):
    sent = {}

    def post(url, headers=None, json=None, timeout=None):
        sent.update(json)
        return _resp({"task_id": "t"})

    _mock_requests(monkeypatch, post,
                   lambda url, headers=None, timeout=None: _resp({"stage": "STAGE_SUCCESS", "fraction_ai": 0.1}))
    r = api_backend.ApiBackend(service="pangram", api_key="k", consent=True).detect(LONG_PROSE)
    assert "model" not in sent and r.band == base.BAND_LOW and r.spans == []


@pytest.mark.parametrize("create, poll", [
    ({"task_id": "t"}, {"stage": "STAGE_FAILED"}),
    ({}, {"stage": "STAGE_SUCCESS", "fraction_ai": 0.5}),
])
def test_pangram_failures_abstain_without_a_score(monkeypatch, create, poll):
    _mock_requests(monkeypatch,
                   lambda url, headers=None, json=None, timeout=None: _resp(create),
                   lambda url, headers=None, timeout=None: _resp(poll))
    r = api_backend.ApiBackend(service="pangram", api_key="k", consent=True).detect(LONG_PROSE)
    assert r.band == base.BAND_UNAVAILABLE and r.overall_score is None
    assert r.abstain_reason == "api_call_failed"


def test_pangram_times_out_instead_of_polling_forever(monkeypatch):
    _mock_requests(monkeypatch,
                   lambda url, headers=None, json=None, timeout=None: _resp({"task_id": "t"}),
                   lambda url, headers=None, timeout=None: _resp({"stage": "STAGE_RUNNING"}))
    monkeypatch.setattr(api_backend, "_PANGRAM_MAX_WAIT_SECONDS", 0)
    backend = api_backend.ApiBackend(service="pangram", api_key="k", consent=True)
    backend._sleep = lambda s: None
    r = backend.detect(LONG_PROSE)
    assert r.band == base.BAND_UNAVAILABLE and "TimeoutError" in (r.abstain_detail or "")


def test_sapling_adapter_reads_score_and_segments(monkeypatch):
    sent = {}
    passage = "flagged sentence text " * 15

    def post(url, json=None, timeout=None, headers=None):
        sent.update(url=url, json=json, headers=headers)
        text = json["text"]
        return _resp({
            "score": 0.88, "ai_fraction": 0.4, "verdict": "ai",
            "text": passage + text,
            "segments": [{"start": 0, "end": len(passage), "score": 0.97},
                         {"start": len(passage), "end": len(passage) + 40, "score": 0.99},
                         {"start": 0, "end": len(passage), "score": 0.6}],
            "low_confidence": True, "low_confidence_reasons": ["short_text"],
        })

    _mock_requests(monkeypatch, post)
    r = run_detection(LONG_PROSE, backend="api", service="sapling", api_key="sk", consent=True)
    assert sent["url"] == "https://api.sapling.ai/api/v1/aidetect"
    assert sent["json"]["key"] == "sk" and sent["headers"] is None
    assert r.band == base.BAND_HIGH and r.overall_score == 0.88
    assert r.model_version == "api:sapling"
    assert "40%" in r.summary and "low-confidence (short_text)" in r.summary
    assert len(r.spans) == 1 and r.spans[0].confidence == "low"


def test_sapling_insufficient_text_is_inconclusive(monkeypatch):
    _mock_requests(monkeypatch, lambda url, json=None, timeout=None: _resp(
        {"verdict": "insufficient_text", "score": 0.0}))
    r = run_detection(LONG_PROSE, backend="api", service="sapling", api_key="sk", consent=True)
    assert r.band == base.BAND_INCONCLUSIVE and r.overall_score is None


def test_service_errors_never_echo_the_request(monkeypatch):
    _mock_requests(monkeypatch, lambda url, json=None, timeout=None: _resp({}, status=401))
    r = run_detection(LONG_PROSE, backend="api", service="sapling", api_key="sk", consent=True)
    assert r.band == base.BAND_UNAVAILABLE
    assert r.abstain_detail == "RuntimeError (HTTP 401)"
    assert "secret" not in json.dumps(r.to_dict())


def test_unknown_service_is_refused_not_sent_to_another_vendor(monkeypatch):
    def post(*a, **k):
        raise AssertionError("no request may be made for an unknown service")

    _mock_requests(monkeypatch, post)
    r = run_detection(LONG_PROSE, backend="api", service="not-a-service", api_key="k", consent=True)
    assert r.band == base.BAND_UNAVAILABLE and r.abstain_reason == "unknown_service"


def test_gptzero_sends_the_selected_version(monkeypatch):
    sent = {}

    def post(url, headers=None, json=None, timeout=None):
        sent.update(json)
        return _resp({"documents": [{"completely_generated_prob": 0.2}]})

    _mock_requests(monkeypatch, post)
    run_detection(LONG_PROSE, backend="api", service="gptzero:2026-01-base", api_key="k", consent=True)
    assert sent["version"] == "2026-01-base"


def test_api_prices():
    # Pangram: $0.05 per 100 words. Sapling: $0.005 per 1,000 characters.
    assert base.estimate_api_cost("pangram", 1000) == pytest.approx(0.50)
    assert base.estimate_api_cost("sapling", 500, chars=4000) == pytest.approx(0.02)


def test_list_service_models_only_for_services_with_discovery():
    class _Req:
        calls = []

        @classmethod
        def get(cls, url, headers=None, timeout=None):
            cls.calls.append((url, headers))
            return _resp({"models": ["a", "b", 3]})

    assert api_backend.list_service_models("pangram", "k", requests=_Req) == ["a", "b"]
    assert _Req.calls[0][0].endswith("/models") and _Req.calls[0][1] == {"x-api-key": "k"}
    assert api_backend.list_service_models("sapling", "k", requests=_Req) == []
    assert api_backend.list_service_models("pangram", "", requests=_Req) == []
    assert len(_Req.calls) == 1
