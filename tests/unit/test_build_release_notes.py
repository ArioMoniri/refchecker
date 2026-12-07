"""scripts/build_release_notes.py — release notes for python + desktop releases."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_release_notes.py"
_spec = importlib.util.spec_from_file_location("build_release_notes", _SCRIPT)
brn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(brn)


NOTES_MD = """# Release Notes

## Latest release highlights

- **v0.9.22** — **Layout fixes.** Buttons in a grid.
- **v0.9.2** — Old thing.
- **v0.9.21** — **Progress.** No more 122%.

## v3.1.19 — Update banner

The app now tells you about new releases.

- banner
- CLI notice

### Details
More detail.

## v3.1.18

Older.
"""


def test_bullet_entry_exact_version():
    assert brn.extract_version_section(NOTES_MD, "0.9.22") == "**Layout fixes.** Buttons in a grid."
    assert brn.extract_version_section(NOTES_MD, "0.9.2") == "Old thing."
    assert brn.extract_version_section(NOTES_MD, "v0.9.21").startswith("**Progress.**")


def test_heading_section_runs_to_next_same_level_heading():
    text = brn.extract_version_section(NOTES_MD, "3.1.19")
    assert text.startswith("The app now tells you")
    assert "- CLI notice" in text
    assert "### Details" in text and "More detail." in text
    assert "Older." not in text


def test_missing_version_returns_empty():
    assert brn.extract_version_section(NOTES_MD, "9.9.9") == ""
    assert brn.extract_version_section("", "1.0.0") == ""


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "commit.gpgsign", "false")

    def commit(msg):
        (tmp_path / "f.txt").write_text(msg)
        _git(tmp_path, "add", "f.txt")
        _git(tmp_path, "commit", "-q", "-m", msg)

    commit("Initial")
    _git(tmp_path, "tag", "v3.1.9")
    commit("Bump version to 3.1.10")
    _git(tmp_path, "tag", "v3.1.10")
    _git(tmp_path, "tag", "desktop-v0.9.21")
    commit("Add update banner")
    commit("Fix CLI notice on pipes")
    commit("Bump version to 3.1.11")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "RELEASE-NOTES.md").write_text(NOTES_MD)
    return tmp_path


def test_previous_tag_detection_is_numeric_and_per_channel(repo):
    assert brn.find_previous_tag("v", "3.1.11", cwd=str(repo)) == "v3.1.10"
    assert brn.find_previous_tag("v", "3.1.10", cwd=str(repo)) == "v3.1.9"
    assert brn.find_previous_tag("desktop-v", "0.9.22", cwd=str(repo)) == "desktop-v0.9.21"
    assert brn.find_previous_tag("v", "1.0.0", cwd=str(repo)) is None


def test_python_release_notes_list_commits_without_bumps(repo):
    notes = brn.build_notes("3.1.11", tag_prefix="v", repo="owner/name", cwd=str(repo))
    assert "## Changes since v3.1.10" in notes
    assert "- Add update banner (" in notes
    assert "- Fix CLI notice on pipes (" in notes
    assert "Bump version" not in notes
    assert "Initial" not in notes
    assert "https://github.com/owner/name/compare/v3.1.10...v3.1.11" in notes
    assert "## Highlights" not in notes  # no RELEASE-NOTES entry for 3.1.11


def test_release_notes_include_highlights_when_present(repo):
    notes = brn.build_notes("0.9.22", tag_prefix="desktop-v", repo="owner/name", cwd=str(repo))
    assert notes.startswith("## Highlights\n\n**Layout fixes.**")
    assert "## Changes since desktop-v0.9.21" in notes
    assert "compare/desktop-v0.9.21...desktop-v0.9.22" in notes


def test_cli_writes_output_file(repo, monkeypatch):
    monkeypatch.chdir(repo)
    out = repo / "notes.md"
    assert brn.main(["--version", "3.1.11", "--output", str(out)]) == 0
    assert "Add update banner" in out.read_text()


def test_workflows_publish_the_generated_notes():
    root = Path(__file__).resolve().parents[2] / ".github" / "workflows"
    py = (root / "release.yml").read_text(encoding="utf-8")
    assert "scripts/build_release_notes.py" in py
    assert "--notes-file release-notes.md" in py
    assert "Automated release v" not in py

    desk = (root / "desktop-release.yml").read_text(encoding="utf-8")
    assert "scripts/build_release_notes.py" in desk
    assert "--tag-prefix desktop-v" in desk
    # latest.json notes (shown by the Tauri updater / in-app banner) carry the human notes.
    assert "--rawfile notes release-notes.md" in desk
    assert "notes: $notes" in desk
    assert "body_path: release-notes.md" in desk
    assert "cat release-notes.md" in desk  # desktop-latest channel notes
