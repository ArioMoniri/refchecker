#!/usr/bin/env python3
"""Build human-readable release notes for a GitHub release / Tauri latest.json.

Used by .github/workflows/release.yml (python ``vX.Y.Z`` releases) and
.github/workflows/desktop-release.yml (``desktop-vX.Y.Z`` releases) so both
channels publish the same kind of notes, which the in-app update banner and
``academic-refchecker --check-update`` then show to users.

The notes are:

1. the section for this version from docs/RELEASE-NOTES.md, if present
   (a ``## vX.Y.Z`` heading section or a ``- **vX.Y.Z** — ...`` bullet);
2. the list of commit subjects since the previous tag of the same channel,
   excluding automated "Bump version" commits and merges;
3. a compare link.

Usage:
    python scripts/build_release_notes.py --version 3.1.19 --tag-prefix v \\
        --repo owner/name > notes.md
    python scripts/build_release_notes.py --version 0.9.23 --tag-prefix desktop-v ...

Stdlib only; safe to run on any CI runner with git available.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

MAX_COMMITS = 60
EXCLUDE_SUBJECT = re.compile(r"^(Bump version\b|Merge (pull request|branch|remote-tracking)\b)", re.IGNORECASE)


def _version_key(text: str) -> Tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", text))


def extract_version_section(markdown: str, version: str) -> str:
    """Return the notes for ``version`` from a RELEASE-NOTES markdown file.

    Matches either a heading (``## v1.2.3`` / ``### 1.2.3 — title``) whose
    section runs to the next heading of the same or higher level, or a bullet
    ``- **v1.2.3** — ...`` including its indented continuation lines. The
    version must match exactly (``v0.9.2`` does not match ``v0.9.22``).
    """
    if not markdown or not version:
        return ""
    v = re.escape(version.lstrip("vV"))
    lines = markdown.replace("\r\n", "\n").split("\n")
    heading_re = re.compile(rf"^(#{{1,6}})\s+.*\bv?{v}(?![\d.]*\d)")
    bullet_re = re.compile(rf"^(\s*)[-*+]\s+\*\*v?{v}\*\*")

    for i, line in enumerate(lines):
        h = heading_re.match(line)
        if h:
            level = len(h.group(1))
            body: List[str] = []
            for nxt in lines[i + 1:]:
                m = re.match(r"^(#{1,6})\s", nxt)
                if (m and len(m.group(1)) <= level) or nxt.strip() == "---":
                    break
                body.append(nxt)
            return "\n".join(body).strip()
        b = bullet_re.match(line)
        if b:
            indent = len(b.group(1))
            body = [line.strip()]
            for nxt in lines[i + 1:]:
                if nxt.strip() and (len(nxt) - len(nxt.lstrip())) > indent:
                    body.append(nxt.strip())
                else:
                    break
            text = " ".join(body)
            # Drop the leading "- **vX.Y.Z** — " so the notes read as prose.
            text = re.sub(rf"^[-*+]\s+\*\*v?{v}\*\*\s*[—–:-]?\s*", "", text)
            return text.strip()
    return ""


def _git(args: Sequence[str], cwd: Optional[str] = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout


def find_previous_tag(tag_prefix: str, version: str, cwd: Optional[str] = None) -> Optional[str]:
    """Highest ``<prefix>X.Y.Z`` tag strictly lower than ``version``."""
    try:
        tags = _git(["tag", "--list", f"{tag_prefix}[0-9]*"], cwd=cwd).split()
    except Exception:  # noqa: BLE001
        return None
    pat = re.compile(rf"^{re.escape(tag_prefix)}(\d+(?:\.\d+)*)$")
    target = _version_key(version)
    best = None
    for tag in tags:
        m = pat.match(tag)
        if not m:
            continue
        key = _version_key(m.group(1))
        if key < target and (best is None or key > best[0]):
            best = (key, tag)
    return best[1] if best else None


def commit_subjects(since: Optional[str], ref: str = "HEAD", cwd: Optional[str] = None) -> List[str]:
    rng = f"{since}..{ref}" if since else ref
    try:
        out = _git(["log", "--no-merges", f"--max-count={MAX_COMMITS * 2}", "--format=%s%x09%h", rng], cwd=cwd)
    except Exception:  # noqa: BLE001
        return []
    items: List[str] = []
    for line in out.splitlines():
        subject, _, sha = line.partition("\t")
        subject = subject.strip()
        if not subject or EXCLUDE_SUBJECT.match(subject):
            continue
        items.append(f"- {subject} ({sha})" if sha else f"- {subject}")
        if len(items) >= MAX_COMMITS:
            break
    return items


def build_notes(
    version: str,
    tag_prefix: str = "v",
    notes_file: Optional[str] = "docs/RELEASE-NOTES.md",
    previous_tag: Optional[str] = None,
    repo: Optional[str] = None,
    ref: str = "HEAD",
    cwd: Optional[str] = None,
) -> str:
    version = version.lstrip("vV")
    new_tag = f"{tag_prefix}{version}"
    parts: List[str] = []

    highlights = ""
    if notes_file:
        path = Path(cwd or ".") / notes_file
        try:
            highlights = extract_version_section(path.read_text(encoding="utf-8"), version)
        except OSError:
            highlights = ""
    if highlights:
        parts.append("## Highlights\n\n" + highlights)

    prev = previous_tag or find_previous_tag(tag_prefix, version, cwd=cwd)
    commits = commit_subjects(prev, ref=ref, cwd=cwd)
    if commits:
        header = f"## Changes since {prev}" if prev else "## Changes"
        parts.append(header + "\n\n" + "\n".join(commits))

    if repo and prev:
        parts.append(f"**Full changelog**: https://github.com/{repo}/compare/{prev}...{new_tag}")
    if not parts:
        parts.append(f"RefChecker {new_tag}.")
    return "\n\n".join(parts) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--version", required=True, help="New version, e.g. 3.1.19")
    p.add_argument("--tag-prefix", default="v", help="Tag prefix of this channel (v or desktop-v)")
    p.add_argument("--notes-file", default="docs/RELEASE-NOTES.md")
    p.add_argument("--previous-tag", default=None, help="Override the auto-detected previous tag")
    p.add_argument("--repo", default=None, help="owner/name for the compare link")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--output", default=None, help="Write to this file instead of stdout")
    args = p.parse_args(argv)
    notes = build_notes(
        args.version, tag_prefix=args.tag_prefix, notes_file=args.notes_file,
        previous_tag=args.previous_tag, repo=args.repo, ref=args.ref,
    )
    if args.output:
        Path(args.output).write_text(notes, encoding="utf-8")
    else:
        sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
