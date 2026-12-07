#!/usr/bin/env python3
"""Point a build's update checks at the repository it is released from.

Release workflows run this before building, so a fork's builds look for
updates in the fork's own releases instead of upstream's:

* ``src/refchecker/utils/update_check.py``: ``DEFAULT_REPO`` and
  ``DOCKER_IMAGE`` (CLI, web UI and Docker update notices)
* ``tauri-app/src-tauri/tauri.conf.json``: the desktop updater endpoint and,
  when given, the updater public key that matches the repository's
  ``TAURI_SIGNING_PRIVATE_KEY``

The files are changed in the working tree only; nothing is committed.

    python scripts/set_update_repo.py --repo owner/name [--pubkey KEY] [--python] [--desktop]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPDATE_CHECK = ROOT / "src" / "refchecker" / "utils" / "update_check.py"
TAURI_CONF = ROOT / "tauri-app" / "src-tauri" / "tauri.conf.json"
REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")


def set_python_repo(repo: str, path: Path = UPDATE_CHECK) -> None:
    text = path.read_text(encoding="utf-8")
    image = f"ghcr.io/{repo.lower()}:latest"
    new, n_repo = re.subn(r'^DEFAULT_REPO = ".*"$', f'DEFAULT_REPO = "{repo}"', text, flags=re.M)
    new, n_image = re.subn(r'^DOCKER_IMAGE = ".*"$', f'DOCKER_IMAGE = "{image}"', new, flags=re.M)
    if n_repo != 1 or n_image != 1:
        raise SystemExit(f"{path}: DEFAULT_REPO / DOCKER_IMAGE not found")
    path.write_text(new, encoding="utf-8")
    print(f"update_check.py -> {repo} ({image})")


def set_desktop_repo(repo: str, pubkey: str | None, path: Path = TAURI_CONF) -> None:
    conf = json.loads(path.read_text(encoding="utf-8"))
    updater = conf.setdefault("plugins", {}).setdefault("updater", {})
    updater["endpoints"] = [
        f"https://github.com/{repo}/releases/download/desktop-latest/latest.json"
    ]
    if pubkey:
        updater["pubkey"] = pubkey.strip()
    path.write_text(json.dumps(conf, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"tauri.conf.json updater -> {repo}" + (" (public key replaced)" if pubkey else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pubkey", default="", help="Tauri updater public key (base64)")
    parser.add_argument("--python", action="store_true", help="update update_check.py")
    parser.add_argument("--desktop", action="store_true", help="update tauri.conf.json")
    args = parser.parse_args(argv)
    if not REPO_RE.match(args.repo):
        parser.error(f"--repo must look like owner/name, got {args.repo!r}")
    if not (args.python or args.desktop):
        args.python = args.desktop = True
    if args.python:
        set_python_repo(args.repo)
    if args.desktop:
        set_desktop_repo(args.repo, args.pubkey or None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
