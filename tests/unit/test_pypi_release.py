"""Exercise the release workflow's version writes against local Git remotes."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[2]
VERSION_FILE = Path("src") / "refchecker" / "__version__.py"


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=True,
    ).stdout.strip()


def write_version(repo, version):
    path = repo / VERSION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'__version__ = "{version}"\n', encoding="utf-8")


@pytest.mark.parametrize("scenario,expected", [
    ("stale_checkout", "3.1.17"),
    ("file_ahead_of_tag", "3.1.18"),
    ("tag_ahead_of_file", "3.1.18"),
    ("competing_push", "3.1.18"),
])
def test_version_writes_refresh_stale_checkouts_and_retry_competing_pushes(
    tmp_path, scenario, expected,
):
    git_bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
    bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
    if not bash:
        pytest.skip("Bash is required to execute the release workflow")

    remote = tmp_path / "remote.git"
    producer = tmp_path / "producer"
    runner = tmp_path / "runner"
    git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    git(tmp_path, "clone", str(remote), str(producer))
    git(producer, "config", "user.name", "Release test")
    git(producer, "config", "user.email", "release-test@example.invalid")
    write_version(producer, "3.1.15")
    git(producer, "add", ".")
    git(producer, "commit", "-m", "Initial version")
    git(producer, "tag", "v3.1.15")
    git(producer, "push", "--tags", "origin", "main")
    git(tmp_path, "clone", str(remote), str(runner))

    current = "3.1.17" if scenario == "file_ahead_of_tag" else "3.1.16"
    write_version(producer, current)
    (producer / "concurrent.txt").write_text("Concurrent source change\n", encoding="utf-8")
    git(producer, "add", ".")
    git(producer, "commit", "-m", "Advance main after runner checkout")
    tag = "v3.1.17" if scenario == "tag_ahead_of_file" else "v3.1.16"
    git(producer, "tag", tag)
    git(producer, "push", "--tags", "origin", "main")

    competing_sha = ""
    if scenario == "competing_push":
        write_version(producer, "3.1.17")
        git(producer, "add", ".")
        git(producer, "commit", "-m", "Competing release")
        competing_sha = git(producer, "rev-parse", "HEAD")
        git(producer, "push", "origin", "HEAD:refs/heads/competing")

    git(runner, "fetch", "origin", "--tags")
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    version_section = workflow.split("    - name: Configure git\n", 1)[1]
    version_section = version_section.split("    - name: Run build script\n", 1)[0]
    scripts = re.findall(
        r"(?ms)^      run: \|\n(.*?)(?=^    - name:|\Z)", version_section,
    )
    assert scripts
    race_hook = textwrap.dedent(r"""
        git() {
          if [ "$1" = "push" ] && [ -n "$COMPETING_SHA" ] && [ ! -f race-fired ]; then
            touch race-fired
            command git --git-dir="$TEST_REMOTE" update-ref refs/heads/main "$COMPETING_SHA"
            command git --git-dir="$TEST_REMOTE" tag v3.1.17 "$COMPETING_SHA"
          fi
          command git "$@"
        }
    """)
    output = tmp_path / "github-output"
    outputs = {}
    stdout = ""
    for script in scripts:
        script = textwrap.dedent(script)
        for key, value in outputs.items():
            script = script.replace("${{ steps.increment_version.outputs." + key + " }}", value)
        result = subprocess.run(
            [bash, "--noprofile", "--norc", "-eo", "pipefail"],
            input=race_hook + "\n" + script,
            cwd=runner, text=True, capture_output=True,
            env={
                **os.environ,
                "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                "GITHUB_REF_NAME": "main",
                "GITHUB_OUTPUT": str(output),
                "TEST_REMOTE": str(remote),
                "COMPETING_SHA": competing_sha,
                "GIT_TERMINAL_PROMPT": "0",
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        stdout += result.stdout
        if output.exists():
            outputs.update(line.split("=", 1) for line in output.read_text().splitlines())

    assert outputs["new_version"] == expected
    previous = "3.1.16" if scenario == "stale_checkout" else "3.1.17"
    assert outputs["current_version"] == previous
    version = git(tmp_path, "--git-dir", str(remote), "show", "main:src/refchecker/__version__.py")
    assert version == f'__version__ = "{expected}"'
    assert git(tmp_path, "--git-dir", str(remote), "show", "main:concurrent.txt") == "Concurrent source change"
    if scenario == "competing_push":
        assert "attempt 2" in stdout


def test_hand_made_minor_bump_is_released_as_is(tmp_path):
    """3.3.0 in the version file after tag v3.2.1 is released as v3.3.0."""
    bash = shutil.which("bash")
    if not bash or os.name == "nt":
        pytest.skip("Bash is required to execute the release workflow")
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    git(tmp_path, "clone", str(remote), str(work))
    git(work, "config", "user.name", "Release test")
    git(work, "config", "user.email", "release-test@example.invalid")
    write_version(work, "3.2.1")
    git(work, "add", ".")
    git(work, "commit", "-m", "Initial version")
    git(work, "tag", "v3.2.1")
    write_version(work, "3.3.0")
    git(work, "add", ".")
    git(work, "commit", "-m", "Release 3.3.0")
    git(work, "push", "--tags", "origin", "main")

    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    section = workflow.split("    - name: Commit version bump\n", 1)[1].split("    - name:", 1)[0]
    script = textwrap.dedent(section.split("run: |\n", 1)[1])
    output = tmp_path / "github-output"
    env = dict(os.environ, GITHUB_REF_NAME="main", GITHUB_OUTPUT=str(output))
    subprocess.run([bash, "-c", script], cwd=work, env=env, check=True, capture_output=True, text=True)
    values = dict(line.split("=", 1) for line in output.read_text().splitlines() if "=" in line)
    assert values["new_version"] == "3.3.0"
    assert values["current_version"] == "3.2.1"


def test_release_tag_is_created_at_the_released_commit_and_checked():
    """Without --target GitHub tags the default branch, so `pip install git+...@vX.Y.Z` got another version."""
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / '.github' / 'workflows' / 'release.yml').read_text(encoding='utf-8'))
    steps = [step for job in workflow['jobs'].values() for step in job.get('steps', [])]
    by_name = {step.get('name'): step for step in steps}
    bump = by_name['Commit version bump']['run']
    assert 'release_sha=$(git rev-parse HEAD)' in bump
    create = by_name['Create GitHub Release']
    assert '--target "$RELEASE_SHA"' in create['run']
    assert create['env']['RELEASE_SHA'] == '${{ steps.commit_version.outputs.release_sha }}'
    names = [step.get('name') for step in steps]
    check = by_name['Check the tag installs the released version']
    assert names.index('Check the tag installs the released version') == names.index('Create GitHub Release') + 1
    assert '$tag_version' in check['run'] and 'exit 1' in check['run']
