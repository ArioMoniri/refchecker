"""Tests for the shared update check (src/refchecker/utils/update_check.py)."""

import io
import json

import pytest

from refchecker.utils import update_check as uc


GITHUB_URL_PREFIX = "https://api.github.com/"
PYPI_URL_PREFIX = "https://pypi.org/"


def _rel(tag, body="", published="2026-12-01T10:00:00Z", draft=False, prerelease=False):
    return {
        "tag_name": tag,
        "body": body,
        "published_at": published,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/markrussinovich/refchecker/releases/tag/{tag}",
    }


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for var in ("REFCHECKER_NO_UPDATE_CHECK", "CI", "REFCHECKER_UPDATE_REPO", "REFCHECKER_DEPLOYMENT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REFCHECKER_CACHE_DIR", str(tmp_path))


class FakeHTTP:
    def __init__(self, github=None, pypi=None):
        self.github = github
        self.pypi = pypi
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append((url, timeout))
        target = self.github if url.startswith(GITHUB_URL_PREFIX) else self.pypi
        if isinstance(target, Exception):
            raise target
        if target is None:
            raise ConnectionError("offline")
        return target


def _install(monkeypatch, **kw):
    fake = FakeHTTP(**kw)
    monkeypatch.setattr(uc, "_http_get_json", fake)
    return fake


def test_newer_release_reported_with_notes(monkeypatch):
    _install(monkeypatch, github=[
        _rel("v3.1.20", body="## What's new\n- faster"),
        _rel("v3.1.19"),
        _rel("desktop-v0.9.30"),
    ])
    r = uc.check_for_update("3.1.18")
    assert r["update_available"] is True
    assert r["latest"] == "3.1.20"
    assert r["current"] == "3.1.18"
    assert "faster" in r["notes_markdown"]
    assert r["url"].endswith("/v3.1.20")
    assert r["published_at"] == "2026-12-01T10:00:00Z"
    assert r["channel"] == "python"
    assert r["error"] is None
    assert r["checked_at"]


def test_version_comparison_is_numeric_not_lexical(monkeypatch):
    _install(monkeypatch, github=[_rel("v3.1.9"), _rel("v3.1.10")])
    r = uc.check_for_update("3.1.9")
    assert r["latest"] == "3.1.10"
    assert r["update_available"] is True


@pytest.mark.parametrize("current", ["3.1.18", "3.2.0"])
def test_equal_or_older_remote_is_not_an_update(monkeypatch, current):
    _install(monkeypatch, github=[_rel("v3.1.18")])
    r = uc.check_for_update(current)
    assert r["update_available"] is False
    assert r["latest"] == "3.1.18"
    assert r["error"] is None


def test_prereleases_drafts_and_garbage_tags_ignored(monkeypatch):
    _install(monkeypatch, github=[
        _rel("v9.0.0", prerelease=True),
        _rel("v8.0.0", draft=True),
        _rel("v7.0.0rc1"),
        _rel("vgarbage"),
        _rel("release-5"),
        _rel("desktop-latest"),
        {"tag_name": None},
        "not-a-dict",
        _rel("v3.1.19"),
    ])
    r = uc.check_for_update("3.1.18")
    assert r["latest"] == "3.1.19"
    assert r["update_available"] is True


def test_desktop_channel_reads_desktop_tags(monkeypatch):
    _install(monkeypatch, github=[_rel("v3.1.30"), _rel("desktop-v0.9.23", body="desk notes"), _rel("desktop-v0.9.22")])
    r = uc.check_for_update("0.9.22", channel="desktop")
    assert r["latest"] == "0.9.23"
    assert r["update_available"] is True
    assert r["notes_markdown"] == "desk notes"


def test_github_failure_falls_back_to_pypi(monkeypatch):
    fake = _install(monkeypatch, github=ConnectionError("blocked"), pypi={
        "info": {"version": "3.1.21"},
        "releases": {"3.1.21": [{"upload_time_iso_8601": "2026-12-05T00:00:00Z"}]},
    })
    r = uc.check_for_update("3.1.18")
    assert r["update_available"] is True
    assert r["latest"] == "3.1.21"
    assert r["published_at"] == "2026-12-05T00:00:00Z"
    assert r["url"].endswith("/releases/tag/v3.1.21")
    assert r["source"] == "pypi"
    assert any(u.startswith(PYPI_URL_PREFIX) and "academic-refchecker" in u for u, _ in fake.calls)


def test_desktop_channel_has_no_pypi_fallback(monkeypatch):
    fake = _install(monkeypatch, github=ConnectionError("blocked"), pypi={"info": {"version": "9.9.9"}})
    r = uc.check_for_update("0.9.0", channel="desktop")
    assert r["update_available"] is False
    assert r["error"]
    assert all(not u.startswith(PYPI_URL_PREFIX) for u, _ in fake.calls)


def test_total_failure_never_raises(monkeypatch):
    _install(monkeypatch, github=ConnectionError("down"), pypi=ValueError("bad json"))
    r = uc.check_for_update("3.1.18")
    assert r["update_available"] is False
    assert "GitHub" in r["error"] and "PyPI" in r["error"]


def test_unexpected_exception_never_raises(monkeypatch):
    monkeypatch.setattr(uc, "get_update_repo", lambda repo=None: (_ for _ in ()).throw(RuntimeError("boom")))
    r = uc.check_for_update("3.1.18")
    assert r["update_available"] is False
    assert "boom" in r["error"]


def test_garbage_current_version_is_not_an_update(monkeypatch):
    _install(monkeypatch, github=[_rel("v3.1.19")])
    r = uc.check_for_update("not-a-version")
    assert r["update_available"] is False


def test_result_is_cached(monkeypatch, tmp_path):
    fake = _install(monkeypatch, github=[_rel("v3.1.19", body="notes")])
    first = uc.check_for_update("3.1.18")
    second = uc.check_for_update("3.1.18")
    assert len(fake.calls) == 1
    assert second["source"] == "cache"
    assert second["latest"] == first["latest"] and second["notes_markdown"] == "notes"
    # Cache is version-independent: a newer local version re-evaluates against it.
    third = uc.check_for_update("3.1.19")
    assert third["update_available"] is False
    assert len(fake.calls) == 1
    data = json.loads((tmp_path / uc.CACHE_FILENAME).read_text())
    assert "python:markrussinovich/refchecker" in data


def test_cache_expires_after_ttl(monkeypatch):
    fake = _install(monkeypatch, github=[_rel("v3.1.19")])
    real_time = uc.time.time
    uc.check_for_update("3.1.18")
    monkeypatch.setattr(uc.time, "time", lambda: real_time() + uc.CACHE_TTL_SECONDS + 5)
    uc.check_for_update("3.1.18")
    assert len(fake.calls) == 2


def test_failures_cached_for_shorter_time(monkeypatch):
    fake = _install(monkeypatch, github=ConnectionError("x"), pypi=ConnectionError("y"))
    uc.check_for_update("3.1.18")
    n = len(fake.calls)
    uc.check_for_update("3.1.18")
    assert len(fake.calls) == n  # error cached -> no repeated slow startup
    real_time = uc.time.time
    monkeypatch.setattr(uc.time, "time", lambda: real_time() + uc.ERROR_CACHE_TTL_SECONDS + 5)
    uc.check_for_update("3.1.18")
    assert len(fake.calls) > n


def test_corrupt_cache_is_ignored(monkeypatch, tmp_path):
    (tmp_path / uc.CACHE_FILENAME).write_text("{not json")
    _install(monkeypatch, github=[_rel("v3.1.19")])
    assert uc.check_for_update("3.1.18")["update_available"] is True


def test_opt_out_env_makes_no_network_call(monkeypatch):
    fake = _install(monkeypatch, github=[_rel("v9.0.0")])
    monkeypatch.setenv("REFCHECKER_NO_UPDATE_CHECK", "1")
    r = uc.check_for_update("3.1.18")
    assert r["update_available"] is False
    assert "REFCHECKER_NO_UPDATE_CHECK" in r["error"]
    assert fake.calls == []


def test_ci_env_disables(monkeypatch):
    fake = _install(monkeypatch, github=[_rel("v9.0.0")])
    monkeypatch.setenv("CI", "true")
    r = uc.check_for_update("3.1.18")
    assert r["update_available"] is False and "CI" in r["error"]
    assert fake.calls == []


def test_ci_false_does_not_disable(monkeypatch):
    _install(monkeypatch, github=[_rel("v9.0.0")])
    monkeypatch.setenv("CI", "false")
    assert uc.check_for_update("3.1.18")["update_available"] is True


def test_force_bypasses_opt_out_and_cache(monkeypatch):
    fake = _install(monkeypatch, github=[_rel("v9.0.0")])
    monkeypatch.setenv("CI", "1")
    assert uc.check_for_update("3.1.18", force=True)["update_available"] is True
    assert uc.check_for_update("3.1.18", force=True)["update_available"] is True
    assert len(fake.calls) == 2


def test_repo_override_env(monkeypatch):
    fake = _install(monkeypatch, github=[_rel("v9.0.0")])
    monkeypatch.setenv("REFCHECKER_UPDATE_REPO", "someone/fork")
    uc.check_for_update("3.1.18")
    assert "repos/someone/fork/releases" in fake.calls[0][0]


def test_invalid_repo_override_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("REFCHECKER_UPDATE_REPO", "../../etc?x=1")
    assert uc.get_update_repo() == uc.DEFAULT_REPO


def test_timeout_is_passed_and_budget_shared(monkeypatch):
    fake = _install(monkeypatch, github=ConnectionError("x"), pypi={"info": {"version": "3.1.30"}})
    uc.check_for_update("3.1.18", timeout=2)
    assert fake.calls[0][1] == 2
    assert fake.calls[1][1] <= 2


def test_upgrade_commands_by_method():
    assert uc.upgrade_commands("pip") == ["pip install -U academic-refchecker"]
    assert uc.upgrade_commands("docker") == ["docker pull ghcr.io/markrussinovich/refchecker:latest"]
    both = uc.upgrade_commands("unknown")
    assert any("pip install" in c for c in both) and any("docker pull" in c for c in both)


def test_detect_install_method_env(monkeypatch):
    monkeypatch.setenv("REFCHECKER_DEPLOYMENT", "docker")
    assert uc.detect_install_method() == "docker"


# ---- CLI helpers ----------------------------------------------------------

class _TTY(io.StringIO):
    def isatty(self):
        return True


def test_cli_notice_printed_on_tty(monkeypatch):
    _install(monkeypatch, github=[_rel("v3.1.19")])
    out = _TTY()
    uc.maybe_print_cli_update_notice("3.1.18", stream=out)
    text = out.getvalue()
    assert "Update available: v3.1.19 (you have v3.1.18)" in text
    assert "pip install -U academic-refchecker" in text
    assert "release notes: https://github.com/" in text


def test_cli_notice_suppressed_when_not_tty(monkeypatch):
    fake = _install(monkeypatch, github=[_rel("v3.1.19")])
    out = io.StringIO()  # isatty() -> False
    assert uc.maybe_print_cli_update_notice("3.1.18", stream=out) is None
    assert out.getvalue() == ""
    assert fake.calls == []  # no network either


def test_cli_notice_suppressed_in_ci(monkeypatch):
    fake = _install(monkeypatch, github=[_rel("v3.1.19")])
    monkeypatch.setenv("CI", "1")
    out = _TTY()
    uc.maybe_print_cli_update_notice("3.1.18", stream=out)
    assert out.getvalue() == "" and fake.calls == []


def test_cli_notice_silent_when_up_to_date(monkeypatch):
    _install(monkeypatch, github=[_rel("v3.1.18")])
    out = _TTY()
    uc.maybe_print_cli_update_notice("3.1.18", stream=out)
    assert out.getvalue() == ""


def test_check_update_command_prints_full_notes(monkeypatch):
    _install(monkeypatch, github=[_rel("v3.1.19", body="- Added the update banner")])
    monkeypatch.setenv("REFCHECKER_NO_UPDATE_CHECK", "1")  # explicit request overrides
    out = io.StringIO()
    rc = uc.run_check_update_command("3.1.18", stream=out)
    text = out.getvalue()
    assert rc == 0
    assert "v3.1.19 is available (you have v3.1.18)" in text
    assert "released 2026-12-01" in text
    assert "Added the update banner" in text


def test_check_update_command_up_to_date_and_error(monkeypatch):
    _install(monkeypatch, github=[_rel("v3.1.18")])
    out = io.StringIO()
    assert uc.run_check_update_command("3.1.18", stream=out) == 0
    assert "up to date" in out.getvalue()

    _install(monkeypatch, github=ConnectionError("x"), pypi=ConnectionError("y"))
    out = io.StringIO()
    assert uc.run_check_update_command("3.1.18", stream=out) == 1
    assert "Could not check for updates" in out.getvalue()
