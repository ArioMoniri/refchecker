"""An "AI detection only" run reads no reference list, and says so."""
import asyncio

import pytest

pytest.importorskip("fastapi")

from backend.refchecker_wrapper import ProgressRefChecker


@pytest.mark.parametrize("name, text", [
    ("paper.txt", "We measured nothing. " * 100 + "\nReferences\n[1] Roe A. Example study. J Example Stud. 2020."),
    ("refs.bib", "@article{roe, title={Example study}, author={Roe, A}, year={2020}}"),
])
def test_ai_only_reads_no_references(tmp_path, monkeypatch, name, text):
    source = tmp_path / name
    source.write_text(text)
    events = []

    async def progress(event, data):
        events.append((event, data))

    checker = ProgressRefChecker(use_llm=False, detection_mode="ai_only", progress_callback=progress, cache_dir=str(tmp_path / "cache"))

    def refuse(*_args, **_kwargs):
        raise AssertionError("reference extraction was started")

    async def detect(body, title):
        return {"band": "low", "chars": len(body)}

    monkeypatch.setattr("backend.refchecker_wrapper._make_cli_checker", refuse)
    monkeypatch.setattr(checker, "_run_ai_detection", detect)
    result = asyncio.run(checker.check_paper(str(source), "file"))

    assert result["references"] == []
    assert result["ai_detection"]["chars"] == len(text)
    assert result["extraction_method"] == "ai_only"
    done = [data for event, data in events if event == "completed"]
    assert done[0]["extraction_method"] == "ai_only" and "skipped" in done[0]["message"]
