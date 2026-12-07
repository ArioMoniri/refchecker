"""Crash reports through both CLI paths (academic-refchecker -> core.refchecker.main,
and refchecker-webui check): --crash-reports lists them, and an unexpected
exception records a report, prints one stderr line and exits with EXIT_CODE_ERROR."""

import json
import sys
import threading

import pytest

from refchecker.utils import crash_report as cr
from refchecker.utils.extraction_status import EXIT_CODE_ERROR


@pytest.fixture
def crash_env(monkeypatch, tmp_path):
    d = tmp_path / "crashes"
    monkeypatch.setenv("REFCHECKER_CRASH_DIR", str(d))
    monkeypatch.setenv("REFCHECKER_NO_UPDATE_CHECK", "1")
    monkeypatch.delenv("REFCHECKER_NO_CRASH_REPORTS", raising=False)
    saved = (sys.excepthook, threading.excepthook)
    yield d
    sys.excepthook, threading.excepthook = saved


def _seed():
    try:
        raise ValueError("seeded crash")
    except ValueError as e:
        return cr.record_crash(e, source="bulk")


def test_core_cli_lists_crash_reports(monkeypatch, capsys, crash_env):
    from refchecker.core import refchecker as core
    _seed()
    monkeypatch.setattr(sys, "argv", ["academic-refchecker", "--crash-reports"])
    assert core.main() == 0
    out = capsys.readouterr().out
    assert "ValueError: seeded crash" in out and "[bulk]" in out


def test_webui_check_lists_crash_reports(capsys, crash_env):
    from backend import cli
    _seed()
    args = cli.parse_args(["check", "--crash-reports"])
    assert args._handler(args) == 0
    assert "ValueError: seeded crash" in capsys.readouterr().out


def test_core_cli_crash_records_report_and_exits_with_error(monkeypatch, capsys, crash_env):
    from refchecker.core import refchecker as core

    def explode(*a, **kw):
        raise RuntimeError("checker exploded with sk-ant-NOTINREPORT123")

    monkeypatch.setattr(core, "ArxivReferenceChecker", explode)
    monkeypatch.setattr(sys, "argv", ["academic-refchecker", "--paper", "2401.00001"])
    assert core.main() == EXIT_CODE_ERROR
    err = capsys.readouterr().err
    notices = [l for l in err.splitlines() if l.startswith("RefChecker crashed; a report was saved to ")]
    assert len(notices) == 1
    reports = cr.list_reports()
    assert len(reports) == 1 and reports[0]["source"] == "cli"
    raw = open(reports[0]["path"], encoding="utf-8").read()
    assert "NOTINREPORT123" not in raw
    assert json.loads(raw)["exception_type"] == "RuntimeError"
    assert reports[0]["path"] in notices[0]


def test_webui_check_crash_records_report(monkeypatch, capsys, crash_env):
    from backend import cli

    async def explode(args):
        raise RuntimeError("analysis exploded")

    monkeypatch.setattr(cli, "_analyze_paper", explode)
    monkeypatch.setattr(cli, "_print_update_notice", lambda: None)
    args = cli.parse_args(["check", "--paper", "2401.00001"])
    assert args._handler(args) == EXIT_CODE_ERROR
    err = capsys.readouterr().err
    assert "RefChecker crashed; a report was saved to" in err
    assert cr.list_reports()[0]["source"] == "cli"


def test_cli_crash_with_reports_disabled_prints_no_notice(monkeypatch, capsys, crash_env):
    from backend import cli
    monkeypatch.setenv("REFCHECKER_NO_CRASH_REPORTS", "1")

    async def explode(args):
        raise RuntimeError("boom")

    monkeypatch.setattr(cli, "_analyze_paper", explode)
    monkeypatch.setattr(cli, "_print_update_notice", lambda: None)
    args = cli.parse_args(["check", "--paper", "x"])
    assert args._handler(args) == EXIT_CODE_ERROR
    assert "RefChecker crashed" not in capsys.readouterr().err
    assert not crash_env.exists()


def test_bulk_paper_crash_records_report_without_changing_result(monkeypatch, crash_env):
    """A per-paper exception in the bulk runner is still handled as a failed
    paper, and now also leaves a 'bulk' crash report (no paper data in it)."""
    from unittest.mock import MagicMock

    from refchecker.core import bulk_pipeline as bp

    def explode(checker, job, research_run):
        raise KeyError("unexpected in paper")

    sentinel = object()
    monkeypatch.setattr(bp, "_resolve_structured_spec", explode)
    monkeypatch.setattr(bp, "_reset_worker_state", lambda checker: None)
    monkeypatch.setattr(bp, "_build_bulk_result", lambda *a, **kw: sentinel)
    checker = MagicMock()
    checker.research_run = None
    result, pending = bp._process_bulk_paper_job(
        checker=checker, job=bp.BulkPaperJob(index=0, input_spec="/secret/paper.pdf"),
        debug_mode=False, extraction_batcher=None, hallucination_pool=None, verification_cache=None,
    )
    assert result is sentinel and pending == []
    assert checker.fatal_error is True
    reports = cr.list_reports()
    assert len(reports) == 1 and reports[0]["source"] == "bulk"
    data = cr.read_report(reports[0]["id"])
    assert data["context"] == {"stage": "paper_job"}
    # The paper spec is only in the (redacted) log tail, never in the report fields.
    assert "/secret/paper.pdf" not in json.dumps({k: v for k, v in data.items() if k != "log_tail"})
