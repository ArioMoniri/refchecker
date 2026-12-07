"""Regression tests for the report-vs-UI and extraction-honesty fixes.

[B] The exported / published report honours the findings the app is showing
    (``backend.export.apply_filtered_issues``), so it no longer lists cosmetic
    or style-suppressed issues that the UI already hid.
[C] The reference-extraction system prompt forbids expanding an initial into a
    fabricated given name ("Morgan KA" must stay "Morgan KA").
"""
import pytest

from backend import export as _export
from refchecker.llm.providers import LLMProviderMixin


# ── [B] apply_filtered_issues ─────────────────────────────────────────

AUTHOR_ISSUE = {
    "error_type": "author",
    "error_details": "Author 2 mismatch: cited: Kira A. Morgan actual: Kerry A. Morgan",
}
YEAR_ISSUE = {"error_type": "year", "error_details": "Year mismatch: 2020 vs 2021"}
VENUE_WARNING = {
    "warning_type": "venue",
    "warning_details": "Venue mismatch: cited: J Am Acad Orthop Surg actual: Journal of the AAOS",
}


def _check_with_issues():
    return {
        "paper_title": "P",
        "results": [
            {"title": "Ref 1", "authors": ["Porto JR"], "status": "error",
             "errors": [dict(AUTHOR_ISSUE), dict(YEAR_ISSUE)],
             "warnings": [dict(VENUE_WARNING)]},
            {"title": "Ref 2", "authors": ["Doe J"], "status": "verified",
             "errors": [], "warnings": []},
        ],
    }


def _slim(issue):
    """What the share dialog sends: just the identifying type + text."""
    return {
        "error_type": issue.get("error_type") or issue.get("warning_type") or "",
        "error_details": issue.get("error_details") or issue.get("warning_details") or "",
    }


def _kept(*, errors=(), warnings=()):
    return {"errors": [_slim(i) for i in errors], "warnings": [_slim(i) for i in warnings]}


def test_suppressed_issues_are_dropped_from_the_report():
    check = _check_with_issues()
    # The app hid the cosmetic author mismatch and the NLM venue abbreviation.
    out = _export.apply_filtered_issues(check, [_kept(errors=[YEAR_ISSUE]), _kept()])

    assert out is not check  # a copy, the stored check is untouched
    assert check["results"][0]["errors"] == [AUTHOR_ISSUE, YEAR_ISSUE]
    errs, major, minor = _export._issues_for(out["results"][0])
    assert errs == ["Year mismatch: 2020 vs 2021"]
    assert major == [] and minor == []


def test_all_issues_suppressed_leaves_a_clean_reference():
    out = _export.apply_filtered_issues(_check_with_issues(), [_kept(), _kept()])
    assert out["results"][0]["errors"] == []
    assert out["results"][0]["warnings"] == []
    assert _export._issues_for(out["results"][0]) == ([], [], [])


def test_stored_finding_is_rendered_not_the_client_copy():
    """The client list is a keep-list; the report shows the stored object."""
    out = _export.apply_filtered_issues(
        _check_with_issues(),
        [_kept(errors=[AUTHOR_ISSUE, YEAR_ISSUE], warnings=[VENUE_WARNING]), _kept()],
    )
    ref = out["results"][0]
    assert ref["errors"] == [AUTHOR_ISSUE, YEAR_ISSUE]
    assert ref["warnings"] == [VENUE_WARNING]  # still keyed warning_type/_details


def test_client_cannot_add_or_reword_a_finding():
    check = _check_with_issues()
    injected = {"error_type": "year", "error_details": "<script>alert(1)</script>"}
    out = _export.apply_filtered_issues(
        check, [{"errors": [_slim(YEAR_ISSUE), injected], "warnings": []}, _kept()])
    ref = out["results"][0]
    # An unknown finding means the client saw a different shape of this
    # reference, so its keep-list is not trusted: the stored findings stand.
    assert ref["errors"] == [AUTHOR_ISSUE, YEAR_ISSUE]
    assert ref["warnings"] == [VENUE_WARNING]
    assert "<script>" not in str(out)


def test_duplicate_findings_are_matched_one_for_one():
    check = _check_with_issues()
    check["results"][0]["errors"] = [dict(YEAR_ISSUE), dict(YEAR_ISSUE)]
    check["results"][0]["warnings"] = []
    out = _export.apply_filtered_issues(check, [_kept(errors=[YEAR_ISSUE]), _kept()])
    assert out["results"][0]["errors"] == [YEAR_ISSUE]


def test_noop_on_reference_count_mismatch():
    check = _check_with_issues()
    # One entry for two references: don't risk mis-aligning issues to refs.
    assert _export.apply_filtered_issues(check, [_kept()]) is check


@pytest.mark.parametrize("filtered", [None, [], "nope", {"errors": []}])
def test_noop_without_a_usable_keep_list(filtered):
    check = _check_with_issues()
    assert _export.apply_filtered_issues(check, filtered) is check


def test_non_dict_entry_keeps_that_reference_unfiltered():
    out = _export.apply_filtered_issues(_check_with_issues(), [None, _kept()])
    assert out["results"][0]["errors"] == [AUTHOR_ISSUE, YEAR_ISSUE]


def test_results_stored_as_json_text_are_supported():
    import json

    check = _check_with_issues()
    check["results"] = json.dumps(check["results"])
    out = _export.apply_filtered_issues(check, [_kept(errors=[YEAR_ISSUE]), _kept()])
    assert out["results"][0]["errors"] == [YEAR_ISSUE]


def test_rendered_report_omits_the_suppressed_issue():
    check = _check_with_issues()
    full, _, _ = _export.render_export(check, "md")
    assert "Kira A. Morgan" in full  # the drift this fix removes

    filtered = _export.apply_filtered_issues(check, [_kept(errors=[YEAR_ISSUE]), _kept()])
    for fmt in ("md", "html"):
        content, _, _ = _export.render_export(filtered, fmt)
        assert "Kira A. Morgan" not in content
        assert "Year mismatch: 2020 vs 2021" in content


# ── [B] endpoint wiring ───────────────────────────────────────────────

@pytest.fixture
def export_client(monkeypatch):
    from fastapi.testclient import TestClient
    from backend import main as backend_main
    from backend.auth import UserInfo, require_user

    async def _fake_get_check(check_id, current_user):
        return _check_with_issues()

    monkeypatch.setattr(backend_main, "_get_accessible_check_or_404", _fake_get_check)
    app = backend_main.app
    app.dependency_overrides[require_user] = lambda: UserInfo(id=1, provider="test")
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_post_export_applies_the_keep_list(export_client):
    resp = export_client.post("/api/export/7/file", json={
        "fmt": "md",
        "filtered_refs": [_kept(errors=[YEAR_ISSUE]), _kept()],
    })
    assert resp.status_code == 200
    assert "attachment" in resp.headers["content-disposition"]
    assert "Kira A. Morgan" not in resp.text
    assert "Year mismatch: 2020 vs 2021" in resp.text


def test_post_export_without_keep_list_matches_get(export_client):
    get_resp = export_client.get("/api/export/7/file", params={"fmt": "md"})
    post_resp = export_client.post("/api/export/7/file", json={"fmt": "md"})
    assert get_resp.status_code == post_resp.status_code == 200
    assert "Kira A. Morgan" in get_resp.text

    def stable(text):
        # Drop the "generated at" line, which carries a timestamp.
        return [line for line in text.splitlines() if "enerated" not in line]

    assert stable(post_resp.text) == stable(get_resp.text)


# ── [C] extraction prompt preserves initials ──────────────────────────

def test_extraction_prompt_forbids_expanding_initials():
    prompt = LLMProviderMixin._get_system_prompt(None)  # returns a literal; self unused
    low = prompt.lower()
    assert "never expand or invent" in low
    assert "morgan ka" in low  # the worked example that anchors the rule
    # The worked example maps the Vancouver initials verbatim (no first name).
    assert "Porto JR*Morgan KA*Hecht CJ*Burkhart RJ*Liu RW" in prompt


def test_extraction_prompt_keeps_the_existing_rules_and_examples():
    prompt = LLMProviderMixin._get_system_prompt(None)
    assert "'Last, First' becomes 'First Last', separate with *" in prompt
    assert "5. Faithfully include all authors" in prompt
    assert "Mark Chen*Jerry Tworek*Heewoo Jun*Qiming Yuan*et al." in prompt
