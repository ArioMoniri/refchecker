"""Local, privacy-respecting crash reports shared by every RefChecker path.

One implementation used by the CLI (``academic-refchecker`` and
``refchecker-webui check``), the bulk/research runner, the FastAPI backend
(and through it the Web UI and the desktop app's frontend). The desktop shell
(``tauri-app/src-tauri/src/main.rs``) writes the same JSON format into the same
directory for Rust panics and unexpected sidecar exits.

Design rules:

* **Local only.** Reports are JSON files on disk. Nothing is ever sent over
  the network; the UI offers a prefilled GitHub issue the user files by hand.
* **Redacted before writing.** API keys and tokens, ``Authorization`` /
  ``Bearer`` values, ``api_key=``/``token=``/``password=``/``secret=`` values,
  JWTs, email addresses and the user's home directory (replaced by ``~``) are
  scrubbed from every string, including the log tail and caller context.
  Request bodies and paper contents are never recorded by the callers.
* **Never crashes the app.** Every public function swallows its own errors and
  falls back to doing nothing (``record_crash`` then returns ``None``).
* **Bounded.** The newest :data:`MAX_REPORTS` reports are kept; identical
  crashes (same source, exception type and top frames) within
  :data:`GROUP_WINDOW_SECONDS` increment ``count`` on the existing report
  instead of writing a new file.
* **Opt-out**: ``REFCHECKER_NO_CRASH_REPORTS=1`` disables recording and the
  hooks. ``REFCHECKER_CRASH_DIR`` overrides the directory (default:
  ``crash-reports`` under the update-check cache dir, i.e.
  ``$REFCHECKER_CACHE_DIR`` or ``~/.cache/refchecker``).
"""

from __future__ import annotations

import collections
import hashlib
import json
import logging
import os
import platform
import re
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

CRASH_DIR_ENV = "REFCHECKER_CRASH_DIR"
DISABLE_ENV = "REFCHECKER_NO_CRASH_REPORTS"
CRASH_DIR_NAME = "crash-reports"
FILE_PREFIX = "crash-"
SCHEMA_VERSION = 1

MAX_REPORTS = 50
GROUP_WINDOW_SECONDS = 60 * 60
LOG_TAIL_LINES = 200
TOP_FRAMES = 5

MAX_MESSAGE_CHARS = 2000
MAX_TRACEBACK_CHARS = 20000
MAX_LOG_LINE_CHARS = 500
MAX_CONTEXT_VALUE_CHARS = 4000
MAX_CONTEXT_KEYS = 20

SOURCES = ("cli", "backend", "web-ui", "desktop", "bulk", "sidecar")
_TRUTHY = {"1", "true", "yes", "on"}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

_write_lock = threading.Lock()
_installed_source: Optional[str] = None

# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

REDACTED = "[REDACTED]"

# Order matters: JWTs and the specific key shapes go before the generic
# ``name=value`` rule, and emails last.
_REDACTION_RULES = [
    # JSON Web Tokens (header.payload.signature, base64url, header starts "eyJ").
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), "[REDACTED_JWT]"),
    # Authorization-style headers: redact the whole value up to end of line / quote.
    (re.compile(
        r"(?i)\b((?:proxy-)?authorization|x-api-key|api-key|x-goog-api-key|cookie|set-cookie)"
        r"(\"?'?\s*[:=]\s*\"?'?)([^\r\n\"']+)"
    ), r"\1\2" + REDACTED),
    # Bearer / Basic / Token schemes appearing anywhere.
    (re.compile(r"(?i)\b(Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{6,}"), r"\1 " + REDACTED),
    # Provider key shapes.
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{6,}"), "sk-ant-" + REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}"), "sk-" + REDACTED),
    (re.compile(r"\b(gh[pousr]|github_pat)_[A-Za-z0-9_]{6,}"), r"\1_" + REDACTED),
    (re.compile(r"\bhf_[A-Za-z0-9]{6,}"), "hf_" + REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{10,}"), "AIza" + REDACTED),
    (re.compile(r"\b(xox[abposr])-[A-Za-z0-9-]{6,}"), r"\1-" + REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{12,}"), "AKIA" + REDACTED),
    # name=value / name: value / 'name': 'value' where the name ends in a
    # secret-ish word (api_key, apikey, access_token, password, client_secret...).
    (re.compile(
        r"(?i)\b([A-Za-z0-9_.-]*(?:api[_-]?key|apikey|access[_-]?key|[_.-]key|\bkey|token|password|passwd|pwd|secret))"
        # The value may already contain a marker from a rule above
        # (``sk-ant-[REDACTED]``): consume it whole so no stray ``]`` is left,
        # and leave a value that is only a marker alone.
        r"(\"?'?\s*[:=]\s*\"?'?)((?!\[REDACTED)(?:\[REDACTED[A-Z_]*\]|[^\s\"'&,;)}\[\]])+)"
    ), r"\1\2" + REDACTED),
    # Email addresses.
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
]

_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|apikey|access[_-]?key|token|password|passwd|secret|authorization|cookie|credential)"
)
# Keys whose values are never recorded at all (request bodies / paper contents).
_DROPPED_KEYS = {"body", "request_body", "content", "paper_text", "text", "pdf", "file", "data"}


def _home_variants() -> List[str]:
    variants: List[str] = []
    try:
        home = str(Path.home())
    except Exception:  # noqa: BLE001
        home = os.environ.get("HOME") or os.environ.get("USERPROFILE") or ""
    for candidate in (home, os.path.realpath(home) if home else ""):
        if candidate and len(candidate) > 1:
            variants.append(candidate)
            if "\\" in candidate:
                variants.append(candidate.replace("\\", "/"))
                variants.append(candidate.replace("\\", "\\\\"))
    # Longest first so a realpath that extends the plain path wins.
    return sorted(set(variants), key=len, reverse=True)


def redact(text: Any) -> str:
    """Return ``text`` with secrets, emails and the home directory scrubbed.

    Never raises; on an internal error it returns a fully redacted marker
    rather than the unredacted text.
    """
    try:
        if text is None:
            return ""
        s = text if isinstance(text, str) else str(text)
        for home in _home_variants():
            s = re.sub(re.escape(home) + r"(?=$|[\\/\s\"':,)\]])", "~", s)
        for pattern, replacement in _REDACTION_RULES:
            s = pattern.sub(replacement, s)
        return s
    except Exception:  # noqa: BLE001
        return REDACTED


def redact_obj(obj: Any, _depth: int = 0) -> Any:
    """Recursively redact strings in dicts/lists; drop values under sensitive keys."""
    try:
        if _depth > 6:
            return REDACTED
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if isinstance(obj, str):
            return redact(obj)
        if isinstance(obj, dict):
            out: Dict[str, Any] = {}
            for key, value in list(obj.items())[:MAX_CONTEXT_KEYS * 5]:
                k = redact(str(key))[:200]
                if str(key).lower() in _DROPPED_KEYS:
                    out[k] = "[OMITTED]"
                elif _SENSITIVE_KEY_RE.search(str(key)) and value not in (None, "", False):
                    out[k] = REDACTED
                else:
                    out[k] = redact_obj(value, _depth + 1)
            return out
        if isinstance(obj, (list, tuple)):
            return [redact_obj(v, _depth + 1) for v in list(obj)[:200]]
        return redact(repr(obj))
    except Exception:  # noqa: BLE001
        return REDACTED


# ---------------------------------------------------------------------------
# In-memory log ring buffer
# ---------------------------------------------------------------------------

class RingBufferHandler(logging.Handler):
    """Keeps the last ``capacity`` formatted log lines in memory."""

    def __init__(self, capacity: int = LOG_TAIL_LINES, level: int = logging.NOTSET):
        super().__init__(level)
        self.buffer: Deque[str] = collections.deque(maxlen=capacity)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:  # pragma: no branch - trivial
        try:
            line = self.format(record)
            self.buffer.append(line[:MAX_LOG_LINE_CHARS * 4])
        except Exception:  # noqa: BLE001 - logging must never raise
            pass

    def lines(self) -> List[str]:
        try:
            return list(self.buffer)
        except Exception:  # noqa: BLE001
            return []


_log_buffer = RingBufferHandler()


def install_log_buffer(logger: Optional[logging.Logger] = None) -> RingBufferHandler:
    """Attach the shared ring buffer to ``logger`` (root by default). Idempotent.

    Safe to call again after code that clears the root handlers (the CLI's
    ``setup_logging`` does), which re-attaches the same buffer.
    """
    try:
        target = logger or logging.getLogger()
        if _log_buffer not in target.handlers:
            target.addHandler(_log_buffer)
    except Exception:  # noqa: BLE001
        pass
    return _log_buffer


def get_log_tail(limit: int = LOG_TAIL_LINES) -> List[str]:
    """The last ``limit`` buffered log lines, redacted and truncated."""
    try:
        lines = _log_buffer.lines()[-limit:]
        return [redact(line)[:MAX_LOG_LINE_CHARS] for line in lines]
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------------------
# Paths / environment
# ---------------------------------------------------------------------------

def crash_reports_disabled() -> bool:
    return (os.environ.get(DISABLE_ENV) or "").strip().lower() in _TRUTHY


def get_crash_dir() -> Path:
    """``$REFCHECKER_CRASH_DIR``, else ``<cache dir>/crash-reports``.

    The cache dir is the update check's (``$REFCHECKER_CACHE_DIR`` or
    ``~/.cache/refchecker``); the desktop shell resolves it the same way.
    """
    env = (os.environ.get(CRASH_DIR_ENV) or "").strip()
    if env:
        return Path(env).expanduser()
    from refchecker.utils.update_check import get_cache_dir
    return get_cache_dir() / CRASH_DIR_NAME


def _version() -> str:
    try:
        from refchecker.__version__ import __version__
        return str(__version__)
    except Exception:  # noqa: BLE001
        return "unknown"


def _os_string() -> str:
    try:
        return platform.platform(terse=False)
    except Exception:  # noqa: BLE001
        return sys.platform


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: Any) -> Optional[float]:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except Exception:  # noqa: BLE001
        return None


def _new_id(now: float) -> str:
    stamp = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:8]}"


def is_valid_report_id(report_id: Any) -> bool:
    return isinstance(report_id, str) and bool(_ID_RE.match(report_id))


# ---------------------------------------------------------------------------
# Normalising the crash input
# ---------------------------------------------------------------------------

_ORIGIN_RE = re.compile(r"(?:https?|tauri|file|ipc)://[^/\s)]*")
_LINECOL_RE = re.compile(r":\d+(?::\d+)?\)?$")


def _normalize_input(exc_or_info: Any) -> Dict[str, Any]:
    """Return ``{type, message, traceback, frames}`` from any supported input.

    Accepts an exception, an ``exc_info`` tuple, a dict (``type``/``name``,
    ``message``, ``stack``/``traceback`` -- the frontend shape) or a string.
    """
    if isinstance(exc_or_info, tuple) and len(exc_or_info) == 3:
        exc_type, exc, tb = exc_or_info
        if exc is None and exc_type is not None:
            exc = exc_type()
        exc_or_info = exc
        if exc is not None and tb is not None and getattr(exc, "__traceback__", None) is None:
            try:
                exc = exc.with_traceback(tb)
                exc_or_info = exc
            except Exception:  # noqa: BLE001
                pass

    if isinstance(exc_or_info, BaseException):
        exc = exc_or_info
        tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        frames: List[str] = []
        try:
            for fs in traceback.extract_tb(exc.__traceback__)[-TOP_FRAMES:]:
                frames.append(f"{os.path.basename(fs.filename)}:{fs.name}:{fs.lineno}")
        except Exception:  # noqa: BLE001
            pass
        exc_type = type(exc)
        type_name = exc_type.__name__
        module = getattr(exc_type, "__module__", "")
        if module and module not in ("builtins", "__main__"):
            type_name = f"{module}.{type_name}"
        return {"type": type_name, "message": str(exc), "traceback": tb_text, "frames": frames}

    if isinstance(exc_or_info, dict):
        type_name = str(exc_or_info.get("type") or exc_or_info.get("name") or "Error")
        message = str(exc_or_info.get("message") or "")
        stack = str(exc_or_info.get("stack") or exc_or_info.get("traceback") or "")
        return {"type": type_name, "message": message, "traceback": stack, "frames": _stack_frames(stack)}

    text = "" if exc_or_info is None else str(exc_or_info)
    return {"type": "Error", "message": text, "traceback": "", "frames": []}


def _stack_frames(stack: str) -> List[str]:
    """Top frames of a text stack (JS or Rust), stripped of origins/ports so the
    desktop app's random sidecar port doesn't defeat grouping."""
    frames: List[str] = []
    for raw in (stack or "").splitlines():
        line = raw.strip()
        if not line or not (line.startswith("at ") or "@" in line or "/" in line or "\\" in line):
            continue
        line = _ORIGIN_RE.sub("", line)
        frames.append(line[:200])
        if len(frames) >= TOP_FRAMES:
            break
    return frames


def _fingerprint(source: str, type_name: str, frames: List[str], message: str) -> str:
    basis = [source, type_name] + list(frames)
    if not frames:
        # No frames to tell crashes apart: fall back to the message's first line,
        # with digits collapsed so ids/ports/counts don't split a group.
        basis.append(re.sub(r"\d+", "#", (message or "").splitlines()[0] if message else "")[:200])
    return hashlib.sha256("\n".join(basis).encode("utf-8", "replace")).hexdigest()[:16]


def _clean_context(context: Any) -> Optional[Dict[str, Any]]:
    if context is None:
        return None
    if not isinstance(context, dict):
        context = {"detail": context}
    cleaned = redact_obj(dict(list(context.items())[:MAX_CONTEXT_KEYS]))
    out: Dict[str, Any] = {}
    for key, value in cleaned.items():
        if isinstance(value, str):
            value = value[:MAX_CONTEXT_VALUE_CHARS]
        else:
            try:
                encoded = json.dumps(value, default=str)
                if len(encoded) > MAX_CONTEXT_VALUE_CHARS:
                    value = encoded[:MAX_CONTEXT_VALUE_CHARS]
            except Exception:  # noqa: BLE001
                value = REDACTED
        out[key] = value
    return out


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _report_files(directory: Path) -> List[Path]:
    try:
        files = [p for p in directory.glob(f"{FILE_PREFIX}*.json") if p.is_file()]
    except Exception:  # noqa: BLE001
        return []

    def mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except Exception:  # noqa: BLE001
            return 0.0

    return sorted(files, key=lambda p: (mtime(p), p.name), reverse=True)


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False, default=str)
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:  # noqa: BLE001
            pass


def _prune(directory: Path, keep: Optional[int] = None) -> None:
    keep = MAX_REPORTS if keep is None else keep
    for old in _report_files(directory)[keep:]:
        try:
            old.unlink()
        except Exception:  # noqa: BLE001
            pass


def _find_group(directory: Path, fingerprint: str, now: float) -> Optional[Path]:
    for path in _report_files(directory)[:MAX_REPORTS]:
        data = _read_json(path)
        if not data or data.get("fingerprint") != fingerprint:
            continue
        last = _parse_iso(data.get("last_seen") or data.get("timestamp"))
        if last is not None and 0 <= now - last <= GROUP_WINDOW_SECONDS:
            return path
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_report(exc_or_info: Any, *, source: str, context: Optional[Dict[str, Any]] = None,
                 now: Optional[float] = None, include_log_tail: bool = True,
                 log_tail: Optional[List[str]] = None) -> Dict[str, Any]:
    """Build a (redacted) report dict without writing it. Raises on bad input;
    :func:`record_crash` is the never-raising wrapper."""
    now = time.time() if now is None else now
    source = source if source in SOURCES else "cli"
    info = _normalize_input(exc_or_info)
    type_name = redact(info["type"])[:200]
    message = redact(info["message"])[:MAX_MESSAGE_CHARS]
    tb_text = redact(info["traceback"])
    if len(tb_text) > MAX_TRACEBACK_CHARS:
        tb_text = "...\n" + tb_text[-MAX_TRACEBACK_CHARS:]
    frames = [redact(f) for f in info["frames"]]
    return {
        "schema_version": SCHEMA_VERSION,
        "id": _new_id(now),
        "timestamp": _iso(now),
        "last_seen": _iso(now),
        "count": 1,
        "source": source,
        "refchecker_version": _version(),
        "python_version": platform.python_version(),
        "os": redact(_os_string()),
        "exception_type": type_name,
        "message": message,
        "traceback": tb_text,
        "context": _clean_context(context),
        "log_tail": _tail(log_tail, include_log_tail),
        "fingerprint": _fingerprint(source, type_name, frames, message),
    }


def _tail(lines: Optional[List[str]], include: bool) -> List[str]:
    if lines is not None:
        # Caller-supplied tail (e.g. the frontend's console ring): redact + bound.
        return [redact(str(line))[:MAX_LOG_LINE_CHARS] for line in list(lines)[-LOG_TAIL_LINES:]]
    return get_log_tail() if include else []


def record_crash(exc_or_info: Any, *, source: str, context: Optional[Dict[str, Any]] = None,
                 include_log_tail: bool = True, log_tail: Optional[List[str]] = None) -> Optional[Path]:
    """Write one redacted JSON crash report and return its path.

    Repeats of the same crash within an hour bump ``count``/``last_seen`` on the
    existing report and return that report's path. Returns ``None`` when crash
    reports are disabled or anything goes wrong. Never raises.
    """
    try:
        if crash_reports_disabled():
            return None
        report = build_report(exc_or_info, source=source, context=context,
                              include_log_tail=include_log_tail, log_tail=log_tail)
        directory = get_crash_dir()
        with _write_lock:
            directory.mkdir(parents=True, exist_ok=True)
            now = time.time()
            existing = _find_group(directory, report["fingerprint"], now)
            if existing is not None:
                data = _read_json(existing)
                if data is not None:
                    try:
                        data["count"] = int(data.get("count") or 1) + 1
                    except (TypeError, ValueError):
                        data["count"] = 2
                    data["last_seen"] = report["last_seen"]
                    _write_json(existing, data)
                    return existing
            path = directory / f"{FILE_PREFIX}{report['id']}.json"
            _write_json(path, report)
            _prune(directory)
            return path
    except Exception:  # noqa: BLE001 - the crash logger must never crash the app
        return None


def list_reports(limit: int = MAX_REPORTS) -> List[Dict[str, Any]]:
    """Summaries of saved reports, newest first. Never raises."""
    out: List[Dict[str, Any]] = []
    try:
        for path in _report_files(get_crash_dir())[:max(0, int(limit))]:
            data = _read_json(path)
            if not data:
                continue
            out.append({
                "id": data.get("id") or path.stem[len(FILE_PREFIX):],
                "timestamp": data.get("timestamp"),
                "last_seen": data.get("last_seen") or data.get("timestamp"),
                "count": data.get("count") or 1,
                "source": data.get("source"),
                "exception_type": data.get("exception_type"),
                "message": (data.get("message") or "")[:300],
                "refchecker_version": data.get("refchecker_version"),
                "path": str(path),
            })
    except Exception:  # noqa: BLE001
        pass
    return out


def _path_for(report_id: str) -> Optional[Path]:
    if not is_valid_report_id(report_id):
        return None
    return get_crash_dir() / f"{FILE_PREFIX}{report_id}.json"


def read_report(report_id: str) -> Optional[Dict[str, Any]]:
    """The full report with ``report_id``, or ``None``. Never raises."""
    try:
        path = _path_for(report_id)
        if path is None or not path.is_file():
            return None
        return _read_json(path)
    except Exception:  # noqa: BLE001
        return None


def delete_report(report_id: str) -> bool:
    """Delete one report. Returns True if a file was removed. Never raises."""
    try:
        path = _path_for(report_id)
        if path is None or not path.is_file():
            return False
        path.unlink()
        return True
    except Exception:  # noqa: BLE001
        return False


def delete_all_reports() -> int:
    """Delete every report; returns how many were removed. Never raises."""
    removed = 0
    try:
        for path in _report_files(get_crash_dir()):
            try:
                path.unlink()
                removed += 1
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return removed


def crash_notice(path: Optional[Path]) -> Optional[str]:
    """The one-line stderr notice every CLI prints after a crash."""
    if not path:
        return None
    return f"RefChecker crashed; a report was saved to {path}"


def print_crash_notice(path: Optional[Path], stream=None) -> None:
    try:
        notice = crash_notice(path)
        if notice:
            print(notice, file=stream or sys.stderr, flush=True)
    except Exception:  # noqa: BLE001
        pass


def format_report_list(reports: List[Dict[str, Any]]) -> str:
    """Plain-text table for ``--crash-reports``."""
    if not reports:
        return f"No crash reports saved in {get_crash_dir()}."
    lines = [f"{len(reports)} crash report(s) in {get_crash_dir()} (newest first):", ""]
    for r in reports:
        when = r.get("last_seen") or r.get("timestamp") or "?"
        count = r.get("count") or 1
        times = f" x{count}" if count and int(count) > 1 else ""
        error = f"{r.get('exception_type') or 'Error'}: {(r.get('message') or '').splitlines()[0] if r.get('message') else ''}"
        lines.append(f"  {when}  [{r.get('source') or '?'}]{times}  {error[:120]}")
        lines.append(f"      {r.get('path')}")
    lines.append("")
    lines.append("Reports stay on this machine; nothing is sent. Review a report before sharing it.")
    return "\n".join(lines)


def run_list_command(stream=None) -> int:
    """Handler for the CLIs' ``--crash-reports`` flag. Returns exit code 0."""
    stream = stream or sys.stdout
    try:
        print(format_report_list(list_reports()), file=stream)
        if crash_reports_disabled():
            print(f"(Recording is disabled by {DISABLE_ENV}.)", file=stream)
    except Exception as e:  # noqa: BLE001
        print(f"Could not list crash reports: {e}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# Hooks
# ---------------------------------------------------------------------------

def _make_excepthook(previous, source: str):
    def hook(exc_type, exc, tb):
        try:
            if exc_type is not None and not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
                path = record_crash((exc_type, exc, tb), source=source)
            else:
                path = None
        except Exception:  # noqa: BLE001
            path = None
        try:
            (previous or sys.__excepthook__)(exc_type, exc, tb)
        except Exception:  # noqa: BLE001
            pass
        print_crash_notice(path)
    hook._refchecker_crash_hook = True  # type: ignore[attr-defined]
    return hook


def _make_threading_hook(previous, source: str):
    def hook(args):
        path = None
        try:
            if args.exc_type is not None and not issubclass(args.exc_type, SystemExit):
                thread_name = getattr(getattr(args, "thread", None), "name", None)
                path = record_crash((args.exc_type, args.exc_value, args.exc_traceback), source=source,
                                    context={"thread": thread_name} if thread_name else None)
        except Exception:  # noqa: BLE001
            path = None
        try:
            if previous is not None:
                previous(args)
        except Exception:  # noqa: BLE001
            pass
        print_crash_notice(path)
    hook._refchecker_crash_hook = True  # type: ignore[attr-defined]
    return hook


def install_asyncio_exception_handler(loop=None, source: Optional[str] = None) -> bool:
    """Record unhandled asyncio task/callback exceptions on ``loop`` (the running
    loop by default), then chain to the previous or default handler."""
    try:
        if crash_reports_disabled():
            return False
        import asyncio
        if loop is None:
            loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()
        if getattr(previous, "_refchecker_crash_hook", False):
            return True
        src = source or _installed_source or "backend"

        def handler(lp, context):
            try:
                exc = context.get("exception")
                if exc is not None and not isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                    record_crash(exc, source=src, context={"asyncio": str(context.get("message") or "")[:300]})
            except Exception:  # noqa: BLE001
                pass
            try:
                if previous is not None:
                    previous(lp, context)
                else:
                    lp.default_exception_handler(context)
            except Exception:  # noqa: BLE001
                pass

        handler._refchecker_crash_hook = True  # type: ignore[attr-defined]
        loop.set_exception_handler(handler)
        return True
    except Exception:  # noqa: BLE001
        return False


def install_crash_handlers(source: str) -> bool:
    """Install ``sys.excepthook``, ``threading.excepthook`` and (if a loop is
    running) an asyncio exception handler that record crash reports.

    Chains to the previously installed hooks, is idempotent, never raises and
    does nothing when ``REFCHECKER_NO_CRASH_REPORTS`` is set. Returns whether
    the handlers are active.
    """
    global _installed_source
    try:
        if crash_reports_disabled():
            return False
        install_log_buffer()
        if not getattr(sys.excepthook, "_refchecker_crash_hook", False):
            sys.excepthook = _make_excepthook(sys.excepthook, source)
        if hasattr(threading, "excepthook") and not getattr(threading.excepthook, "_refchecker_crash_hook", False):
            threading.excepthook = _make_threading_hook(threading.excepthook, source)
        _installed_source = source
        try:
            import asyncio
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            install_asyncio_exception_handler(source=source)
        return True
    except Exception:  # noqa: BLE001
        return False


__all__ = [
    "SOURCES", "MAX_REPORTS", "GROUP_WINDOW_SECONDS",
    "redact", "redact_obj", "RingBufferHandler", "install_log_buffer", "get_log_tail",
    "crash_reports_disabled", "get_crash_dir", "is_valid_report_id",
    "build_report", "record_crash", "list_reports", "read_report", "delete_report",
    "delete_all_reports", "crash_notice", "print_crash_notice", "format_report_list",
    "run_list_command", "install_asyncio_exception_handler", "install_crash_handlers",
]
