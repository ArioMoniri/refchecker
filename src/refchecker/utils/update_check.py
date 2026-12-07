"""Shared "is there a newer RefChecker release?" check.

One implementation used by every path that can tell the user about an update:

* the CLI (``academic-refchecker`` / ``run_refchecker.py`` and
  ``refchecker-webui check|serve``) prints a single dim line on stderr, and
  ``--check-update`` prints the full release notes;
* the backend exposes the result at ``GET /api/update`` so the Web UI can show
  an update banner with the release notes.

(The desktop app's own installer channel is driven by the Tauri updater
manifest; the ``desktop`` channel here reads the matching ``desktop-v*``
GitHub releases so the same data is available to Python callers too.)

Design rules:

* **Never raises.** Every failure becomes ``update_available=False`` with
  ``error`` set.
* **Never slow.** All network calls share a single ``timeout`` budget; the
  PyPI fallback only gets what is left of it.
* **Cached on disk** for 12 hours (failures for 1 hour) under the existing
  RefChecker cache directory (``$REFCHECKER_CACHE_DIR`` or
  ``~/.cache/refchecker``), so at most one network round trip per half-day.
* **Opt-out**: ``REFCHECKER_NO_UPDATE_CHECK=1`` (or any truthy value) and the
  ``CI`` environment variable disable it. The CLI additionally skips the
  check when stderr is not an interactive terminal.
* ``REFCHECKER_UPDATE_REPO=owner/name`` points the check at a fork.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_REPO = "markrussinovich/refchecker"
PYPI_PACKAGE = "academic-refchecker"
DOCKER_IMAGE = "ghcr.io/markrussinovich/refchecker:latest"

CACHE_TTL_SECONDS = 12 * 60 * 60
ERROR_CACHE_TTL_SECONDS = 60 * 60
CACHE_FILENAME = "update-check.json"
MAX_NOTES_CHARS = 20000

CHANNELS = ("python", "desktop")
_TAG_PATTERNS = {
    "python": re.compile(r"^v(\d+(?:\.\d+){1,3})$"),
    "desktop": re.compile(r"^desktop-v(\d+(?:\.\d+){1,3})$"),
}
_TRUTHY = {"1", "true", "yes", "on"}

_GITHUB_API = "https://api.github.com/repos/{repo}/releases?per_page=50"
_PYPI_JSON = "https://pypi.org/pypi/{package}/json"
_USER_AGENT = "refchecker-update-check"


# ---------------------------------------------------------------------------
# Opt-out / environment
# ---------------------------------------------------------------------------

def _env_truthy(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in _TRUTHY


def update_check_disabled_reason() -> Optional[str]:
    """Return why the update check is disabled by the environment, or None."""
    if _env_truthy("REFCHECKER_NO_UPDATE_CHECK"):
        return "disabled by REFCHECKER_NO_UPDATE_CHECK"
    ci = (os.environ.get("CI") or "").strip().lower()
    if ci and ci not in ("0", "false", "no", "off"):
        return "disabled in CI"
    return None


def get_update_repo(repo: Optional[str] = None) -> str:
    """The GitHub ``owner/name`` to check (env override for forks)."""
    candidate = (repo or os.environ.get("REFCHECKER_UPDATE_REPO") or DEFAULT_REPO).strip()
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", candidate):
        return DEFAULT_REPO
    return candidate


def get_cache_dir() -> Path:
    """The RefChecker cache directory: ``$REFCHECKER_CACHE_DIR`` or
    ``~/.cache/refchecker``. Shared with the crash reporter
    (``refchecker.utils.crash_report``) and mirrored by the desktop shell."""
    env = os.environ.get("REFCHECKER_CACHE_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".cache" / "refchecker"


_cache_dir = get_cache_dir


# ---------------------------------------------------------------------------
# Version helpers
# ---------------------------------------------------------------------------

def parse_version(value: Any):
    """Parse ``value`` into a comparable version, or None if it is not one.

    Uses :mod:`packaging.version` when installed (proper PEP 440 ordering,
    pre-release detection); falls back to a numeric tuple otherwise.
    """
    if value is None:
        return None
    text = str(value).strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    if not text:
        return None
    try:
        from packaging.version import InvalidVersion, Version
        try:
            return Version(text)
        except InvalidVersion:
            return None
    except ImportError:  # pragma: no cover - packaging is nearly always present
        if not re.match(r"^\d+(\.\d+)*$", text):
            return None
        return tuple(int(p) for p in text.split("."))


def _is_prerelease(version) -> bool:
    return bool(getattr(version, "is_prerelease", False))


def is_newer(latest: Any, current: Any) -> bool:
    lv, cv = parse_version(latest), parse_version(current)
    if lv is None or cv is None:
        return False
    try:
        return lv > cv
    except TypeError:
        return False


# ---------------------------------------------------------------------------
# Remote sources
# ---------------------------------------------------------------------------

def _http_get_json(url: str, timeout: float) -> Any:
    import requests  # local import: keep module import cheap

    resp = requests.get(
        url,
        timeout=timeout,
        headers={"Accept": "application/vnd.github+json", "User-Agent": _USER_AGENT},
    )
    resp.raise_for_status()
    return resp.json()


def _latest_from_github(repo: str, channel: str, timeout: float) -> Dict[str, Any]:
    data = _http_get_json(_GITHUB_API.format(repo=repo), timeout)
    if not isinstance(data, list):
        raise ValueError("unexpected GitHub releases payload")
    pattern = _TAG_PATTERNS[channel]
    best: Optional[Tuple[Any, Dict[str, Any]]] = None
    for rel in data:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        m = pattern.match(str(rel.get("tag_name") or ""))
        if not m:
            continue
        ver = parse_version(m.group(1))
        if ver is None or _is_prerelease(ver):
            continue
        if best is None or ver > best[0]:
            best = (ver, rel)
    if best is None:
        raise ValueError(f"no {channel} release found on GitHub")
    ver, rel = best
    return {
        "latest": str(ver),
        "published_at": rel.get("published_at") or rel.get("created_at"),
        "notes_markdown": str(rel.get("body") or "")[:MAX_NOTES_CHARS],
        "url": rel.get("html_url") or f"https://github.com/{repo}/releases/tag/{rel.get('tag_name')}",
        "source": "github",
    }


def _latest_from_pypi(repo: str, timeout: float) -> Dict[str, Any]:
    data = _http_get_json(_PYPI_JSON.format(package=PYPI_PACKAGE), timeout)
    info = (data or {}).get("info") or {}
    ver = parse_version(info.get("version"))
    if ver is None or _is_prerelease(ver):
        raise ValueError("no usable version on PyPI")
    published_at = None
    files = ((data or {}).get("releases") or {}).get(str(info.get("version"))) or []
    for f in files:
        if isinstance(f, dict) and f.get("upload_time_iso_8601"):
            published_at = f["upload_time_iso_8601"]
            break
    return {
        "latest": str(ver),
        "published_at": published_at,
        "notes_markdown": "",
        "url": f"https://github.com/{repo}/releases/tag/v{ver}",
        "source": "pypi",
    }


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def _cache_key(channel: str, repo: str) -> str:
    return f"{channel}:{repo}"


def _read_cache(path: Path) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_cache(path: Path, key: str, entry: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _read_cache(path)
        data[key] = entry
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".update-check-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 - cache is best effort
        pass


def _fresh(entry: Dict[str, Any], now: float) -> bool:
    try:
        fetched = float(entry.get("fetched_at", 0))
    except (TypeError, ValueError):
        return False
    ttl = ERROR_CACHE_TTL_SECONDS if entry.get("error") else CACHE_TTL_SECONDS
    return 0 <= now - fetched < ttl


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _result(current, channel, *, latest=None, published_at=None, notes="", url=None,
            checked_at=None, error=None, source=None) -> Dict[str, Any]:
    return {
        "current": str(current) if current is not None else None,
        "latest": latest,
        "update_available": bool(latest) and not error and is_newer(latest, current),
        "published_at": published_at,
        "notes_markdown": notes or "",
        "url": url,
        "channel": channel,
        "checked_at": checked_at,
        "error": error,
        "source": source,
    }


def check_for_update(
    current_version: str,
    channel: str = "python",
    repo: Optional[str] = None,
    timeout: float = 3,
    *,
    use_cache: bool = True,
    force: bool = False,
    cache_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Return whether a newer release than ``current_version`` exists.

    Result keys: ``current, latest, update_available, published_at,
    notes_markdown, url, channel, checked_at, error`` (plus ``source``:
    ``github``/``pypi``/``cache`` for diagnostics).

    ``force=True`` (used by an explicit ``--check-update``) ignores the
    environment opt-outs and the cache. Never raises.
    """
    try:
        if channel not in CHANNELS:
            return _result(current_version, channel, error=f"unknown channel {channel!r}")
        if not force:
            reason = update_check_disabled_reason()
            if reason:
                return _result(current_version, channel, error=reason)

        repo = get_update_repo(repo)
        key = _cache_key(channel, repo)
        path = cache_path or (get_cache_dir() / CACHE_FILENAME)
        now = time.time()

        if use_cache and not force:
            entry = _read_cache(path).get(key)
            if isinstance(entry, dict) and _fresh(entry, now):
                return _result(
                    current_version, channel,
                    latest=entry.get("latest"),
                    published_at=entry.get("published_at"),
                    notes=entry.get("notes_markdown"),
                    url=entry.get("url"),
                    checked_at=_iso(float(entry["fetched_at"])),
                    error=entry.get("error"),
                    source="cache",
                )

        deadline = time.monotonic() + max(0.1, float(timeout))
        errors: List[str] = []
        info: Optional[Dict[str, Any]] = None
        try:
            info = _latest_from_github(repo, channel, max(0.1, float(timeout)))
        except Exception as e:  # noqa: BLE001
            errors.append(f"GitHub: {type(e).__name__}: {e}"[:300])

        if info is None and channel == "python":
            remaining = deadline - time.monotonic()
            if remaining > 0.2:
                try:
                    info = _latest_from_pypi(repo, remaining)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"PyPI: {type(e).__name__}: {e}"[:300])
            else:
                errors.append("PyPI: skipped (timeout budget exhausted)")

        entry = {"fetched_at": now}
        if info is None:
            entry["error"] = "; ".join(errors) or "update check failed"
        else:
            entry.update({k: info.get(k) for k in ("latest", "published_at", "notes_markdown", "url")})
        if use_cache:
            _write_cache(path, key, entry)

        if info is None:
            return _result(current_version, channel, checked_at=_iso(now), error=entry["error"])
        return _result(
            current_version, channel,
            latest=info["latest"], published_at=info.get("published_at"),
            notes=info.get("notes_markdown"), url=info.get("url"),
            checked_at=_iso(now), source=info.get("source"),
        )
    except Exception as e:  # noqa: BLE001 - absolutely never raise
        return _result(current_version, channel, error=f"{type(e).__name__}: {e}"[:300])


# ---------------------------------------------------------------------------
# Install method / upgrade instructions
# ---------------------------------------------------------------------------

def detect_install_method() -> str:
    """Best-effort guess at how this RefChecker is deployed.

    Returns ``desktop`` (PyInstaller sidecar), ``docker``, ``pip`` or
    ``unknown``.
    """
    try:
        if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
            return "desktop"
        explicit = (os.environ.get("REFCHECKER_DEPLOYMENT") or "").strip().lower()
        if explicit in ("docker", "pip", "desktop", "source"):
            return explicit
        if os.path.exists("/.dockerenv"):
            return "docker"
        here = Path(__file__).resolve()
        if "site-packages" in here.parts or "dist-packages" in here.parts:
            return "pip"
        return "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def upgrade_commands(method: Optional[str] = None) -> List[str]:
    """Shell commands that upgrade a ``method`` install (both if unknown)."""
    method = method or detect_install_method()
    pip_cmd = f"pip install -U {PYPI_PACKAGE}"
    docker_cmd = f"docker pull {DOCKER_IMAGE}"
    if method == "docker":
        return [docker_cmd]
    if method == "pip":
        return [pip_cmd]
    if method == "source":
        return ["git pull", pip_cmd]
    return [pip_cmd, docker_cmd]


# ---------------------------------------------------------------------------
# CLI presentation helpers (shared by core/refchecker.py and backend/cli.py)
# ---------------------------------------------------------------------------

def _stream_is_tty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:  # noqa: BLE001
        return False


def format_cli_notice(result: Dict[str, Any]) -> Optional[str]:
    """The one-line CLI notice, or None when there is nothing to say."""
    if not result or not result.get("update_available"):
        return None
    line = (
        f"Update available: v{result['latest']} (you have v{result['current']})"
        f" — pip install -U {PYPI_PACKAGE}"
    )
    if result.get("url"):
        line += f" · release notes: {result['url']}"
    return line


def maybe_print_cli_update_notice(current_version: str, stream=None, timeout: float = 2) -> Optional[Dict[str, Any]]:
    """Print the dim one-line update notice on ``stream`` (stderr).

    Skipped entirely (no network) when the stream is not an interactive
    terminal, or when disabled via ``REFCHECKER_NO_UPDATE_CHECK`` / ``CI``.
    Never raises; returns the result (or None when skipped).
    """
    out = stream or sys.stderr
    try:
        if not _stream_is_tty(out) or update_check_disabled_reason():
            return None
        result = check_for_update(current_version, channel="python", timeout=timeout)
        line = format_cli_notice(result)
        if line:
            use_color = not os.environ.get("NO_COLOR")
            print(f"\033[90m{line}\033[0m" if use_color else line, file=out)
        return result
    except Exception:  # noqa: BLE001
        return None


def format_full_report(result: Dict[str, Any]) -> str:
    """Multi-line text for ``--check-update``."""
    lines: List[str] = []
    cur = result.get("current")
    if result.get("update_available"):
        date = (result.get("published_at") or "")[:10]
        lines.append(
            f"RefChecker v{result['latest']} is available (you have v{cur})"
            + (f" · released {date}" if date else "")
        )
        if result.get("url"):
            lines.append(f"Release: {result['url']}")
        lines.append("Upgrade: " + "  |  ".join(upgrade_commands()))
        notes = (result.get("notes_markdown") or "").strip()
        lines.append("")
        lines.append("What's new:")
        lines.append(notes if notes else "(no release notes were published for this release)")
    elif result.get("error"):
        lines.append(f"Could not check for updates: {result['error']}")
        lines.append(f"You have RefChecker v{cur}.")
    else:
        lines.append(f"RefChecker v{cur} is up to date" + (f" (latest: v{result['latest']})." if result.get("latest") else "."))
    return "\n".join(lines)


def run_check_update_command(current_version: str, stream=None, timeout: float = 5) -> int:
    """Implementation of ``--check-update``: print the full notes, return exit code.

    Exit code: 0 = up to date or update shown, 1 = the check failed.
    """
    out = stream or sys.stdout
    result = check_for_update(current_version, channel="python", timeout=timeout, force=True)
    print(format_full_report(result), file=out)
    return 1 if result.get("error") else 0
