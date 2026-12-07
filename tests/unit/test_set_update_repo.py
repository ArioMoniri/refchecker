"""scripts/set_update_repo.py points a build's update checks at its own repo."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("set_update_repo", ROOT / "scripts" / "set_update_repo.py")
sur = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sur)


def test_python_constants_are_rewritten(tmp_path):
    src = (ROOT / "src" / "refchecker" / "utils" / "update_check.py").read_text(encoding="utf-8")
    target = tmp_path / "update_check.py"
    target.write_text(src, encoding="utf-8")
    sur.set_python_repo("SomeOwner/refchecker", target)
    text = target.read_text(encoding="utf-8")
    assert 'DEFAULT_REPO = "SomeOwner/refchecker"' in text
    assert 'DOCKER_IMAGE = "ghcr.io/someowner/refchecker:latest"' in text


def test_desktop_endpoint_and_pubkey(tmp_path):
    conf = json.loads((ROOT / "tauri-app" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    target = tmp_path / "tauri.conf.json"
    target.write_text(json.dumps(conf), encoding="utf-8")
    old_key = conf["plugins"]["updater"]["pubkey"]

    sur.set_desktop_repo("SomeOwner/refchecker", None, target)
    updater = json.loads(target.read_text(encoding="utf-8"))["plugins"]["updater"]
    assert updater["endpoints"] == [
        "https://github.com/SomeOwner/refchecker/releases/download/desktop-latest/latest.json"
    ]
    assert updater["pubkey"] == old_key  # kept when none is given

    sur.set_desktop_repo("SomeOwner/refchecker", "NEWKEY", target)
    assert json.loads(target.read_text(encoding="utf-8"))["plugins"]["updater"]["pubkey"] == "NEWKEY"


def test_rejects_bad_repo():
    with pytest.raises(SystemExit):
        sur.main(["--repo", "not a repo"])
