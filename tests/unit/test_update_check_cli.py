"""The update notice / --check-update through both CLI paths
(academic-refchecker -> core.refchecker.main, and refchecker-webui check)."""

import sys

import pytest

from refchecker.utils import update_check as uc


RELEASES = [{
    "tag_name": "v99.0.0",
    "body": "## Highlights\n- The update banner",
    "published_at": "2026-12-01T00:00:00Z",
    "html_url": "https://github.com/markrussinovich/refchecker/releases/tag/v99.0.0",
}]


@pytest.fixture
def fake_http(monkeypatch, tmp_path):
    for var in ("REFCHECKER_NO_UPDATE_CHECK", "CI", "REFCHECKER_UPDATE_REPO"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REFCHECKER_CACHE_DIR", str(tmp_path))
    calls = []

    def fake(url, timeout):
        calls.append(url)
        return RELEASES

    monkeypatch.setattr(uc, "_http_get_json", fake)
    return calls


def test_core_cli_check_update_prints_notes_and_exits(monkeypatch, capsys, fake_http):
    from refchecker.core import refchecker as core
    monkeypatch.setattr(sys, "argv", ["academic-refchecker", "--check-update"])
    rc = core.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "v99.0.0 is available" in out
    assert "The update banner" in out


def test_core_cli_notice_suppressed_when_not_tty(monkeypatch, capsys, fake_http):
    from refchecker.core import refchecker as core
    monkeypatch.setattr(sys, "argv", ["academic-refchecker"])  # no paper -> exits 1
    rc = core.main()
    captured = capsys.readouterr()
    assert rc == 1
    assert "Update available" not in captured.err
    assert "Update available" not in captured.out
    assert fake_http == []  # captured stderr is not a TTY: no network call


def test_core_cli_notice_on_tty_goes_to_stderr_only(monkeypatch, capsys, fake_http):
    from refchecker.core import refchecker as core
    monkeypatch.setattr(uc, "_stream_is_tty", lambda s: True)
    monkeypatch.setattr(sys, "argv", ["academic-refchecker"])
    core.main()
    captured = capsys.readouterr()
    assert "Update available: v99.0.0" in captured.err
    assert "Update available" not in captured.out


def test_webui_check_update_flag(monkeypatch, capsys, fake_http):
    from backend import cli
    args = cli.parse_args(["check", "--check-update"])
    rc = args._handler(args)
    out = capsys.readouterr().out
    assert rc == 0
    assert "v99.0.0 is available" in out and "The update banner" in out


def test_webui_check_notice_suppressed_when_not_tty(monkeypatch, capsys, fake_http):
    from backend import cli
    args = cli.parse_args(["check"])  # no --paper -> error exit before work
    assert args._handler(args) == 1
    assert "Update available" not in capsys.readouterr().err
    assert fake_http == []
