"""Shared crash reporter (refchecker.utils.crash_report): redaction, storage,
grouping, retention, hooks and the never-raise guarantee."""

import asyncio
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from refchecker.utils import crash_report as cr


@pytest.fixture
def crash_dir(monkeypatch, tmp_path):
    d = tmp_path / "crashes"
    monkeypatch.setenv("REFCHECKER_CRASH_DIR", str(d))
    monkeypatch.delenv("REFCHECKER_NO_CRASH_REPORTS", raising=False)
    return d


def _raise(exc):
    try:
        raise exc
    except BaseException as e:  # noqa: BLE001
        return e


# ---------------------------------------------------------------------------
# Redaction: every pattern
# ---------------------------------------------------------------------------

# Token-shaped values are assembled at runtime (prefix + body) so the source
# holds no literal that a secret scanner reports as a leaked credential.
def _tok(prefix: str, body: str) -> str:
    return prefix + body


SECRETS = [
    ("openai key", f"using {_tok('sk-proj-', 'AbCdEf1234567890xyz')} now", "AbCdEf1234567890xyz"),
    ("openai legacy key", f"key {_tok('sk-', '1234567890abcdefABCDEF')}", "1234567890abcdefABCDEF"),
    ("anthropic key", _tok("sk-ant-api03-", "SECRETsecret_1234-abcd"), "SECRETsecret_1234"),
    ("github token", _tok("ghp_", "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"), "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"),
    ("github oauth token", _tok("gho_", "abcdefghijklmnop1234"), "abcdefghijklmnop1234"),
    ("github fine-grained", _tok("github_pat_", "11ABCDEFG0123456789_abcdefXYZ"), "11ABCDEFG0123456789_abcdefXYZ"),
    ("huggingface token", _tok("hf_", "aBcDeFgHiJkLmNoPqRsTuVwXyZ012345"), "aBcDeFgHiJkLmNoPqRsTuVwXyZ012345"),
    ("google key", _tok("AIza", "SyA-1234567890abcdefghijklmnopqrstu"), "SyA-1234567890abcdefghijklmnopqrstu"),
    ("bearer header", "headers={'Authorization': 'Bearer abc.def-ghi_jkl123'}", "abc.def-ghi_jkl123"),
    ("bare bearer", "sent Bearer zyxwvutsrqponm987654", "zyxwvutsrqponm987654"),
    ("authorization header", "Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
    ("x-api-key header", "x-api-key: myverysecretvalue42", "myverysecretvalue42"),
    ("api_key query", "GET /v1?api_key=s3cr3tValue&q=x", "s3cr3tValue"),
    ("apiKey json", '{"apiKey": "jsonsecret999"}', "jsonsecret999"),
    ("token kwarg", "connect(token=tok_ABC123xyz)", "tok_ABC123xyz"),
    ("access_token", "access_token=ya29.a0AfH6SMBx", "ya29.a0AfH6SMBx"),
    ("password", "password=hunter2hunter2", "hunter2hunter2"),
    ("password dict", "{'password': 'p@ssw0rd!'}", "p@ssw0rd!"),
    ("secret", "client_secret=topsecretvalue", "topsecretvalue"),
    ("secret colon", "SECRET: shhh-quiet-123", "shhh-quiet-123"),
    ("bare key", "key=plainkeyvalue77", "plainkeyvalue77"),
    ("jwt", "cookie rc=eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.SflKxwRJSMeKKF2QT4fwpMeJf36P", "SflKxwRJSMeKKF2QT4fwpMeJf36P"),
    ("jwt bare", "tok eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefGHIJKL_mnop", "eyJzdWIiOiIxMjM0In0"),
    ("email", "user is jane.doe+tag@example.co.uk here", "jane.doe+tag@example.co.uk"),
    ("email simple", "contact: a.b@uni-x.edu", "a.b@uni-x.edu"),
]


@pytest.mark.parametrize("label,text,secret", SECRETS, ids=[s[0] for s in SECRETS])
def test_redact_removes_every_pattern(label, text, secret):
    out = cr.redact(text)
    assert secret not in out, f"{label} leaked: {out}"
    assert "REDACTED" in out


@pytest.mark.parametrize("text,expected", [
    (f"api_key={_tok('sk-ant-api03-', 'SECRET1234567890')} next", "api_key=[REDACTED] next"),
    ("token=eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.SflKxwRJSMeKKF2QT4", "token=[REDACTED_JWT]"),
    ("{'api_key': 'sk-abcdefghijklmn'}", "{'api_key': '[REDACTED]'}"),
])
def test_overlapping_rules_leave_clean_markers(text, expected):
    assert cr.redact(text) == expected


def test_redact_home_directory(monkeypatch):
    home = str(Path.home())
    out = cr.redact(f'File "{home}/projects/refchecker/x.py", line 3')
    assert home not in out
    assert '"~/projects/refchecker/x.py"' in out


def test_redact_windows_home(monkeypatch):
    monkeypatch.setattr(cr, "_home_variants", lambda: ["C:\\Users\\alice", "C:/Users/alice"])
    out = cr.redact("at C:\\Users\\alice\\AppData\\x.py and C:/Users/alice/y")
    assert "alice" not in out
    assert out == "at ~\\AppData\\x.py and ~/y"


def test_redact_leaves_innocent_text():
    text = "max_tokens=100 tokenizer=cl100k ValueError: bad title 'Attention is all you need'"
    assert cr.redact(text) == text


def test_redact_obj_drops_sensitive_keys_and_bodies():
    out = cr.redact_obj({
        "route": "/api/check", "api_key": "plain", "Authorization": "x",
        "body": "full paper text", "nested": {"msg": "mail a@b.org", "token": "t"},
    })
    assert out["route"] == "/api/check"
    assert out["api_key"] == "[REDACTED]"
    assert out["Authorization"] == "[REDACTED]"
    assert out["body"] == "[OMITTED]"
    assert out["nested"]["token"] == "[REDACTED]"
    assert "a@b.org" not in out["nested"]["msg"]


def test_report_is_redacted_end_to_end(crash_dir):
    cr.install_log_buffer()
    logging.getLogger("refchecker.test").warning("calling with api_key=LOGSECRET123 for x@y.com")
    exc = _raise(RuntimeError(f"failed sk-ant-SHOULDNOTAPPEAR1 at {Path.home()}/paper.pdf"))
    path = cr.record_crash(exc, source="cli", context={"note": "Bearer CONTEXTSECRET99", "password": "pw"})
    assert path is not None and path.exists()
    raw = path.read_text(encoding="utf-8")
    for leaked in ("LOGSECRET123", "x@y.com", "SHOULDNOTAPPEAR1", "CONTEXTSECRET99", str(Path.home()) + "/paper"):
        assert leaked not in raw
    data = json.loads(raw)
    assert "~/paper.pdf" in data["message"]
    assert any("api_key=[REDACTED]" in line for line in data["log_tail"])


# ---------------------------------------------------------------------------
# Report contents, storage, grouping, retention
# ---------------------------------------------------------------------------

def test_report_fields(crash_dir):
    path = cr.record_crash(_raise(KeyError("missing")), source="backend", context={"route": "GET /api/x"})
    data = json.loads(path.read_text())
    for key in ("id", "timestamp", "source", "refchecker_version", "python_version", "os",
                "exception_type", "message", "traceback", "context", "log_tail", "count"):
        assert key in data
    assert data["source"] == "backend"
    assert data["exception_type"] == "KeyError"
    assert data["count"] == 1
    assert data["timestamp"].endswith("Z")
    assert "Traceback" in data["traceback"]
    assert data["context"] == {"route": "GET /api/x"}
    assert path.parent == crash_dir
    assert path.name == f"crash-{data['id']}.json"


def test_default_dir_under_update_cache_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("REFCHECKER_CRASH_DIR", raising=False)
    monkeypatch.setenv("REFCHECKER_CACHE_DIR", str(tmp_path))
    assert cr.get_crash_dir() == tmp_path / "crash-reports"


def test_identical_crashes_are_grouped(crash_dir):
    def boom():
        raise ValueError("same place")

    paths = []
    for _ in range(3):
        try:
            boom()
        except ValueError as e:
            paths.append(cr.record_crash(e, source="cli"))
    assert len(set(paths)) == 1
    assert json.loads(paths[0].read_text())["count"] == 3
    assert len(list(crash_dir.glob("crash-*.json"))) == 1


def test_different_crashes_and_sources_not_grouped(crash_dir):
    a = cr.record_crash(_raise(ValueError("a")), source="cli")
    b = cr.record_crash(_raise(TypeError("b")), source="cli")
    c = cr.record_crash(_raise(ValueError("a")), source="bulk")
    assert len({a, b, c}) == 3


def test_group_window_expires(crash_dir, monkeypatch):
    exc = _raise(ValueError("x"))
    first = cr.record_crash(exc, source="cli")
    real_time = time.time
    monkeypatch.setattr(cr.time, "time", lambda: real_time() + cr.GROUP_WINDOW_SECONDS + 60)
    second = cr.record_crash(exc, source="cli")
    assert first != second


def test_retention_keeps_newest(crash_dir, monkeypatch):
    monkeypatch.setattr(cr, "MAX_REPORTS", 5)
    for i in range(8):
        p = cr.record_crash({"type": f"E{i}", "message": f"m{i}"}, source="web-ui")
        os.utime(p, (1000 + i, 1000 + i))
    cr._prune(crash_dir)
    files = sorted(crash_dir.glob("crash-*.json"), key=lambda p: p.stat().st_mtime)
    assert len(files) == 5
    kept_types = {json.loads(p.read_text())["exception_type"] for p in files}
    assert kept_types == {"E3", "E4", "E5", "E6", "E7"}


def test_retention_default_is_50(crash_dir):
    for i in range(55):
        cr.record_crash({"type": f"E{i}", "message": "m"}, source="cli", include_log_tail=False)
    assert len(list(crash_dir.glob("crash-*.json"))) == 50


def test_list_read_delete(crash_dir):
    p1 = cr.record_crash(_raise(ValueError("one")), source="cli")
    p2 = cr.record_crash(_raise(TypeError("two")), source="bulk")
    reports = cr.list_reports()
    assert {r["source"] for r in reports} == {"cli", "bulk"}
    rid = json.loads(p1.read_text())["id"]
    assert cr.read_report(rid)["message"] == "one"
    assert cr.read_report("../../etc/passwd") is None
    assert cr.delete_report("../x") is False
    assert cr.delete_report(rid) is True
    assert cr.read_report(rid) is None
    assert cr.delete_all_reports() == 1
    assert cr.list_reports() == []
    assert not p2.exists()


def test_frontend_dict_input_groups_across_ports(crash_dir):
    stack1 = "TypeError: x is undefined\n    at Foo (http://127.0.0.1:51234/assets/index-abc.js:10:20)\n    at Bar (http://127.0.0.1:51234/assets/index-abc.js:30:5)"
    stack2 = stack1.replace("51234", "60001")
    a = cr.record_crash({"type": "TypeError", "message": "x is undefined", "stack": stack1}, source="desktop")
    b = cr.record_crash({"type": "TypeError", "message": "x is undefined", "stack": stack2}, source="desktop")
    assert a == b
    assert json.loads(a.read_text())["count"] == 2


# ---------------------------------------------------------------------------
# Opt-out and never-raise
# ---------------------------------------------------------------------------

def test_disabled_by_env(crash_dir, monkeypatch):
    monkeypatch.setenv("REFCHECKER_NO_CRASH_REPORTS", "1")
    assert cr.record_crash(_raise(ValueError("x")), source="cli") is None
    before = sys.excepthook
    assert cr.install_crash_handlers("cli") is False
    assert sys.excepthook is before
    assert not crash_dir.exists()


def test_record_crash_never_raises(monkeypatch, crash_dir):
    def broken(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(cr, "_write_json", broken)
    assert cr.record_crash(_raise(ValueError("x")), source="cli") is None
    monkeypatch.setattr(cr, "get_crash_dir", broken)
    assert cr.record_crash(_raise(ValueError("x")), source="cli") is None
    assert cr.list_reports() == []
    assert cr.read_report("abc") is None
    assert cr.delete_all_reports() == 0


def test_unwritable_dir_returns_none(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("REFCHECKER_CRASH_DIR", str(blocker / "sub"))
    monkeypatch.delenv("REFCHECKER_NO_CRASH_REPORTS", raising=False)
    assert cr.record_crash(_raise(ValueError("x")), source="cli") is None


def test_ring_buffer_is_bounded():
    h = cr.RingBufferHandler(capacity=3)
    log = logging.getLogger("refchecker.test.ring")
    log.addHandler(h)
    log.setLevel(logging.INFO)
    try:
        for i in range(10):
            log.info("line %d", i)
    finally:
        log.removeHandler(h)
    assert len(h.lines()) == 3
    assert h.lines()[-1].endswith("line 9")


# ---------------------------------------------------------------------------
# Hooks
# ---------------------------------------------------------------------------

@pytest.fixture
def restore_hooks():
    saved = (sys.excepthook, threading.excepthook)
    yield
    sys.excepthook, threading.excepthook = saved


def test_excepthook_records_chains_and_prints(crash_dir, restore_hooks, capsys):
    called = []
    sys.excepthook = lambda *a: called.append(a)
    assert cr.install_crash_handlers("cli") is True
    assert cr.install_crash_handlers("cli") is True  # idempotent
    exc = _raise(ValueError("hooked"))
    sys.excepthook(type(exc), exc, exc.__traceback__)
    assert len(called) == 1
    err = capsys.readouterr().err
    assert "RefChecker crashed; a report was saved to" in err
    reports = cr.list_reports()
    assert len(reports) == 1 and reports[0]["source"] == "cli"


def test_excepthook_ignores_keyboard_interrupt(crash_dir, restore_hooks):
    sys.excepthook = lambda *a: None
    cr.install_crash_handlers("cli")
    exc = _raise(KeyboardInterrupt())
    sys.excepthook(type(exc), exc, exc.__traceback__)
    assert cr.list_reports() == []


def test_excepthook_survives_broken_previous_hook(crash_dir, restore_hooks):
    def bad(*a):
        raise RuntimeError("previous hook broke")

    sys.excepthook = bad
    cr.install_crash_handlers("cli")
    exc = _raise(ValueError("x"))
    sys.excepthook(type(exc), exc, exc.__traceback__)  # must not raise
    assert len(cr.list_reports()) == 1


def test_threading_hook(crash_dir, restore_hooks):
    seen = []
    threading.excepthook = lambda args: seen.append(args.exc_type)
    cr.install_crash_handlers("backend")

    def worker():
        raise RuntimeError("in thread")

    t = threading.Thread(target=worker, name="w1")
    t.start()
    t.join()
    assert seen == [RuntimeError]
    data = cr.read_report(cr.list_reports()[0]["id"])
    assert data["exception_type"] == "RuntimeError"
    assert data["context"] == {"thread": "w1"}


def test_asyncio_handler(crash_dir):
    previous = []

    async def main():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda lp, ctx: previous.append(ctx))
        assert cr.install_asyncio_exception_handler(source="backend") is True

        async def boom():
            raise ValueError("task crash")

        task = asyncio.ensure_future(boom())
        await asyncio.sleep(0.01)
        loop.call_exception_handler({"message": "Task exception was never retrieved",
                                     "exception": task.exception(), "future": task})

    asyncio.run(main())
    assert len(previous) == 1
    reports = cr.list_reports()
    assert len(reports) == 1 and reports[0]["source"] == "backend"


def test_cli_list_command(crash_dir, capsys):
    assert cr.run_list_command() == 0
    assert "No crash reports" in capsys.readouterr().out
    cr.record_crash(_raise(ValueError("listed")), source="cli")
    assert cr.run_list_command() == 0
    out = capsys.readouterr().out
    assert "ValueError: listed" in out and "[cli]" in out
