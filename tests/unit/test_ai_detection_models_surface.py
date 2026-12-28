"""The detector registry features reach every path: the backend API the web UI
calls and the ``refchecker-webui check`` CLI (which bulk runs script). No
network — Hub access is mocked.
"""
import json

import pytest
from fastapi.testclient import TestClient

from backend import cli
from refchecker.ai_detection import cli as ai_cli
from backend import main as backend_main
from backend.auth import UserInfo, require_user
from refchecker.ai_detection import calibration, hf_registry, local_backend
from refchecker.ai_detection import model_manager as mm

_CFG = {
    "architectures": ["RobertaForSequenceClassification"], "model_type": "roberta",
    "id2label": {"0": "human", "1": "ai"}, "max_position_embeddings": 514,
}
_META = {
    "id": "Acme/Detector", "sha": "abc123", "pipeline_tag": "text-classification",
    "gated": False, "lastModified": "2026-05-01T00:00:00.000Z", "tags": ["license:mit"],
    "siblings": [{"rfilename": "config.json", "size": 700},
                 {"rfilename": "model.safetensors", "size": 300 * 1024 * 1024}],
}


@pytest.fixture
def storage(monkeypatch, tmp_path):
    monkeypatch.setenv("REFCHECKER_AI_DETECTION_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(mm, "deps_available", lambda: True)
    local_backend._engines.clear()
    return tmp_path


@pytest.fixture
def hub(monkeypatch):
    state = {"config": dict(_CFG)}

    def fake_get(url, token=None):
        if "/api/models?" in url:
            return [{"id": "Acme/Detector", "downloads": 9, "tags": ["license:mit"]}]
        if "/resolve/" in url:
            return state["config"]
        if "missing" in url:
            raise hf_registry.HFDetectorError("not_found", "Model not found on Hugging Face.")
        return dict(_META)

    monkeypatch.setattr(hf_registry, "_http_get_json", fake_get)
    return state


@pytest.fixture
def client(storage, hub, monkeypatch):
    app = backend_main.app
    app.dependency_overrides[require_user] = lambda: UserInfo(id=1, provider="test")
    monkeypatch.setattr(backend_main, "is_multiuser_mode", lambda: False)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(require_user, None)


# ── Backend API ────────────────────────────────────────────────────────────

def test_api_search_inspect_add_list_remove(client):
    r = client.get("/api/ai-detection/detectors/search", params={"q": "detector"})
    assert r.status_code == 200
    assert r.json()["results"][0]["key"] == "hf:acme/detector"
    assert client.get("/api/ai-detection/detectors/search", params={"q": " "}).json()["results"] == []

    r = client.get("/api/ai-detection/detectors/inspect", params={"spec": "hf:acme/detector"})
    assert r.status_code == 200 and r.json()["loadable"] is True and r.json()["license"] == "mit"

    r = client.post("/api/ai-detection/detectors/custom", json={"spec": "acme/detector"})
    assert r.status_code == 200
    body = r.json()
    assert body["key"] == "hf:acme/detector" and body["custom"] is True
    assert body["calibrated"] is False and body["installed"] is False

    listed = {d["key"]: d for d in client.get("/api/ai-detection/detectors").json()["detectors"]}
    assert "hf:acme/detector" in listed
    assert listed["tropa-mini"]["calibrated"] is True and listed["desklib"]["calibrated"] is False
    assert listed["radar"]["legacy"] is True and listed["radar"]["installable"] is True

    # The key contains a slash; the path the web UI calls must accept it
    # (URL-encoded, as the browser sends it).
    r = client.delete("/api/ai-detection/detectors/hf%3Aacme%2Fdetector", params={"unregister": True})
    assert r.status_code == 200 and r.json()["state"] == "removed"
    assert mm.get_detector("hf:acme/detector") is None


def test_api_add_reports_why_a_model_is_refused(client, hub):
    r = client.post("/api/ai-detection/detectors/custom", json={"spec": "not a repo"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_spec"

    r = client.post("/api/ai-detection/detectors/custom", json={"spec": "acme/missing"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"

    hub["config"] = dict(_CFG, auto_map={"AutoModel": "m.C"})
    r = client.post("/api/ai-detection/detectors/custom", json={"spec": "acme/detector"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "needs_remote_code"

    hub["config"] = dict(_CFG, id2label={"0": "LABEL_0", "1": "LABEL_1"})
    r = client.post("/api/ai-detection/detectors/custom", json={"spec": "acme/detector"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ambiguous_labels"
    r = client.post("/api/ai-detection/detectors/custom",
                    json={"spec": "acme/detector", "ai_index": 1})
    assert r.status_code == 200 and r.json()["key"] == "hf:acme/detector"


def test_api_install_and_remove_routes_the_web_ui_uses(client, monkeypatch):
    """The UI posts to /detectors/{key}/install and deletes /detectors/{key};
    both must exist for built-in and hf: keys."""
    started, deleted = [], []
    monkeypatch.setattr(mm, "start_detector_download",
                        lambda k: started.append(k) or {"key": k, "state": "downloading"})
    monkeypatch.setattr(mm, "delete_detector",
                        lambda k: deleted.append(k) or {"key": k, "state": "idle"})
    assert client.post("/api/ai-detection/detectors/tmr/install").status_code == 200
    client.post("/api/ai-detection/detectors/custom", json={"spec": "acme/detector"})
    assert client.post("/api/ai-detection/detectors/hf%3Aacme%2Fdetector/install").status_code == 200
    assert started == ["tmr", "hf:acme/detector"]

    assert client.delete("/api/ai-detection/detectors/tmr").status_code == 200
    assert deleted == ["tmr"]
    assert client.delete("/api/ai-detection/detectors/nope").status_code == 404


def test_api_registry_changes_are_admin_only_in_multiuser_mode(client, monkeypatch):
    monkeypatch.setattr(backend_main, "is_multiuser_mode", lambda: True)
    r = client.post("/api/ai-detection/detectors/custom", json={"spec": "acme/detector"})
    assert r.status_code == 403
    assert client.delete("/api/ai-detection/detectors/tmr").status_code == 403
    assert mm.get_detector("hf:acme/detector") is None


# ── CLI ────────────────────────────────────────────────────────────────────

def _run(argv, capsys):
    args = cli.parse_args(["check"] + argv)
    rc = cli.run_check(args)
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_cli_list_detectors_shows_calibration_and_legacy(storage, capsys):
    rc, out, _ = _run(["--list-detectors", "--json"], capsys)
    assert rc == 0
    rows = {r["key"]: r for r in json.loads(out)["detectors"]}
    assert rows["desklib"]["calibrated"] is False and rows["desklib"]["threshold"] is None
    assert rows["tropa-mini"]["calibrated"] is True and rows["tropa-mini"]["threshold_source"]
    assert rows["mage"]["legacy"] is True
    assert rows["radar"]["installable"] is True

    rc, out, _ = _run(["--list-detectors"], capsys)
    assert rc == 0
    assert "UNCALIBRATED" in out and "legacy" in out and "high band at score >=" in out


def test_cli_search_detectors(storage, hub, capsys):
    rc, out, _ = _run(["--search-detectors", "detector", "--json"], capsys)
    assert rc == 0 and json.loads(out)["results"][0]["key"] == "hf:acme/detector"
    rc, out, _ = _run(["--search-detectors", "detector"], capsys)
    assert rc == 0 and "hf:acme/detector" in out and "not an endorsement" in out


def test_cli_add_detector_registers_and_selects_it(storage, hub, capsys):
    rc, out, _ = _run(["--add-detector", "hf:acme/detector", "--no-download"], capsys)
    assert rc == 0 and "Registered hf:acme/detector" in out and "uncalibrated" in out
    assert mm.get_detector("hf:acme/detector")["custom"] is True

    # Not installed yet → --detectors refuses it and names it as available.
    with pytest.raises(cli.DetectorSelectionError) as ei:
        ai_cli.resolve_selected_detectors("hf:Acme/Detector")
    assert "not installed: hf:acme/detector" in str(ei.value)
    assert "hf:acme/detector" in ei.value.available

    # Installed → accepted in any spelling, canonicalised.
    import refchecker.ai_detection.model_manager as model_manager
    orig = model_manager.is_detector_installed
    model_manager.is_detector_installed = lambda k: k == "hf:acme/detector"
    try:
        assert ai_cli.resolve_selected_detectors("HF:Acme/Detector") == ["hf:acme/detector"]
    finally:
        model_manager.is_detector_installed = orig

    rc, out, _ = _run(["--remove-detector", "hf:acme/detector"], capsys)
    assert rc == 0 and mm.get_detector("hf:acme/detector") is None


def test_cli_add_detector_explains_refusals(storage, hub, capsys):
    hub["config"] = dict(_CFG, id2label={"0": "LABEL_0", "1": "LABEL_1"})
    rc, _, err = _run(["--add-detector", "hf:acme/detector", "--no-download"], capsys)
    assert rc == 1 and "ambiguous_labels" in err and "AI class index" in err
    rc, out, _ = _run(["--add-detector", "hf:acme/detector", "--ai-index", "1",
                       "--no-download", "--json"], capsys)
    assert rc == 0 and json.loads(out)["detector"]["key"] == "hf:acme/detector"
    assert mm.get_detector("hf:acme/detector")["ai_index"] == 1

    rc, out, _ = _run(["--add-detector", "nonsense", "--json"], capsys)
    assert rc == 1 and json.loads(out)["error"] == "invalid_spec"


def test_cli_add_detector_downloads_and_reports_failure(storage, hub, monkeypatch, capsys):
    monkeypatch.setattr(mm, "start_detector_download",
                        lambda k: {"key": k, "state": "error", "error": "deps_not_installed",
                                   "message": "Local detection runtime not installed."})
    rc, _, err = _run(["--add-detector", "tmr"], capsys)
    assert rc == 1 and "runtime not installed" in err


def test_cli_calibrate_detector(storage, monkeypatch, tmp_path, capsys):
    rc, _, err = _run(["--calibrate-detector", "tmr"], capsys)
    assert rc == 1 and "--human-text" in err

    seen = {}

    def fake_calibrate(key, paths, progress=None, **kw):
        seen.update(key=key, paths=list(paths))
        rec = {"detector": key, "n_samples": 120, "unit": "document", "documents_read": 120,
               "human_score_median": 0.2, "human_score_max": 0.7,
               "threshold_fpr_1": 0.6501, "threshold_fpr_0_1": None,
               "calibrated_at": "2026-12-01T00:00:00+00:00"}
        calibration.save_calibration(key, rec)
        return rec

    monkeypatch.setattr(calibration, "calibrate_detector", fake_calibrate)
    rc, out, _ = _run(["--calibrate-detector", "tmr", "--human-text", str(tmp_path),
                       "--human-text", "more"], capsys)
    assert rc == 0 and seen == {"key": "tmr", "paths": [str(tmp_path), "more"]}
    assert "1% FPR:   0.6501" in out and "0.1% FPR: not estimable" in out

    rc, out, _ = _run(["--list-detectors", "--json"], capsys)
    row = {r["key"]: r for r in json.loads(out)["detectors"]}["tmr"]
    assert row["calibrated"] is True and row["threshold"] == 0.6501

    rc, out, _ = _run(["--clear-calibration", "tmr"], capsys)
    assert rc == 0 and "calibration removed" in out
    assert calibration.get_calibration("tmr") is None

    def failing(key, paths, progress=None, **kw):
        raise calibration.CalibrationError("Detector 'tmr' is not installed.")

    monkeypatch.setattr(calibration, "calibrate_detector", failing)
    rc, _, err = _run(["--calibrate-detector", "tmr", "--human-text", "x"], capsys)
    assert rc == 1 and "not installed" in err


def test_cli_report_labels_uncalibrated_results(capsys):
    cli._print_human_report({
        "summary": {}, "references": [], "paper_source": "p", "source_type": "file",
        "ai_detection": {
            "band": "medium", "overall_score": 0.97, "backend_used": "local",
            "detector_key": "tmr", "calibrated": False, "band_capped": True,
            "multi": {"detectors": [
                {"key": "tmr", "band": "medium", "overall_score": 0.97, "calibrated": False},
                {"key": "tropa-mini", "band": "high", "overall_score": 0.99, "calibrated": True},
                {"key": "mage", "band": "unavailable", "overall_score": None},
            ], "comparison": {"band_agreement": False}},
        },
    })
    out = capsys.readouterr().out
    assert "UNCALIBRATED detector (tmr)" in out and "band capped at medium" in out
    assert "- tmr: band=medium score=0.97 [uncalibrated, capped at medium]" in out
    assert "- tropa-mini: band=high score=0.99\n" in out
    assert "- mage: band=unavailable score=—\n" in out


def test_cli_service_help_lists_sapling():
    parser = cli.build_check_parser()
    text = parser.format_help()
    assert "sapling" in text and "--search-detectors" in text and "--calibrate-detector" in text
    args = parser.parse_args(["--paper", "x", "--ai-detection", "api",
                              "--ai-detection-service", "pangram:some-model"])
    assert args.ai_detection_service == "pangram:some-model"
