#!/usr/bin/env python3
"""Write src/refchecker/_build_info.py with the commit SHA being built.

An installed wheel has no .git directory, so the research manifest's
``git_sha`` would be empty. Run this before ``python -m build`` (build.sh,
build_package.py and the release workflow do) to embed the SHA;
``refchecker.core.research_export.git_revision`` reads it and falls back to
git for a source checkout. The generated file is gitignored.

Usage:
    python scripts/write_build_info.py            # SHA from GITHUB_SHA or git
    python scripts/write_build_info.py --sha SHA  # explicit SHA
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / 'src' / 'refchecker' / '_build_info.py'


def resolve_sha(explicit: str | None = None) -> str:
    """The explicit SHA, else ``git rev-parse HEAD``, else ``GITHUB_SHA``, else ''."""
    candidates = [explicit]
    try:
        result = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'],
                                capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            candidates.append(result.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    candidates.append(os.environ.get('GITHUB_SHA'))
    for candidate in candidates:
        if candidate and re.fullmatch(r'[0-9a-fA-F]{7,64}', candidate.strip()):
            return candidate.strip().lower()
    return ''


def write_build_info(sha: str, target: Path = TARGET) -> Path:
    built_at = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    target.write_text(
        '"""Generated at build time by scripts/write_build_info.py. Do not edit or commit."""\n\n'
        f'GIT_SHA = {sha!r}\n'
        f'BUILT_AT = {built_at!r}\n',
        encoding='utf-8',
    )
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--sha', help='Commit SHA to embed (default: git rev-parse HEAD, then GITHUB_SHA)')
    args = parser.parse_args(argv)
    sha = resolve_sha(args.sha)
    if not sha:
        print('write_build_info: no commit SHA found; writing an empty one', file=sys.stderr)
    path = write_build_info(sha)
    print(f'write_build_info: {path.relative_to(ROOT)} GIT_SHA={sha or "<empty>"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
