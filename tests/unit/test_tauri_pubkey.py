"""scripts/tauri_pubkey_from_private.py recomputes the updater public key
from a Tauri signing key exactly as `tauri signer generate` wrote it."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
KEYS = ROOT / "tests" / "fixtures" / "tauri_keys"
_spec = importlib.util.spec_from_file_location("tauri_pubkey", ROOT / "scripts" / "tauri_pubkey_from_private.py")
tp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tp)


@pytest.mark.parametrize("name,password", [("test-password", "testpw"), ("test-nopassword", "")])
def test_matches_tauri_cli_public_key(name, password):
    secret = (KEYS / f"{name}.key").read_text().strip()
    expected = (KEYS / f"{name}.key.pub").read_text().strip()
    assert tp.public_key_from_secret(secret, password) == expected


def test_wrong_password_is_rejected():
    secret = (KEYS / "test-password.key").read_text().strip()
    with pytest.raises(ValueError, match="wrong password"):
        tp.public_key_from_secret(secret, "nope")


def test_main_prints_only_the_public_key(monkeypatch, capsys):
    monkeypatch.setenv("TAURI_SIGNING_PRIVATE_KEY", (KEYS / "test-password.key").read_text())
    monkeypatch.setenv("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "testpw")
    assert tp.main() == 0
    out = capsys.readouterr().out.strip()
    assert out == (KEYS / "test-password.key.pub").read_text().strip()
