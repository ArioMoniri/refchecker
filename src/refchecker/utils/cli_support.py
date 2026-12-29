"""Small helpers shared by ``academic-refchecker`` and ``refchecker-webui``.

Results go to stdout; errors, progress and logs go to stderr. A usage error
exits with 1 (``extraction_status`` holds the full table), because 2 means that
some papers of a research run failed.
"""

import argparse
import atexit
import contextlib
import importlib.util
import os
import shutil
import sys
import tempfile
from typing import Any, Callable, IO, List, NoReturn, Optional

from refchecker.utils.extraction_status import EXIT_CODE_ERROR, EXIT_CODE_INTERRUPTED, EXIT_CODE_STOPPED


class CliParser(argparse.ArgumentParser):
    """ArgumentParser whose usage errors exit with 1 and point to ``--help``."""

    def error(self, message: str) -> None:  # type: ignore[override]
        # Not the usage line: with this many options it would hide the message.
        self.exit(EXIT_CODE_ERROR, f"Error: {message}\nRun '{self.prog} --help' for the options.\n")


#: The last message given to :func:`print_error`, for the JSON document of a failed run.
last_error = ''


def print_error(message: Any) -> None:
    global last_error
    if isinstance(message, OSError) and message.filename and message.strerror:
        message = f'{message.filename}: {message.strerror}'
    last_error = str(message)
    print(f'Error: {message}', file=sys.stderr)


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f'{value!r} is not a whole number of 1 or more')
    return number


def duration(value: str) -> float:
    """Seconds in a time such as 2h, 90m or 1h30m, for an option."""
    from refchecker.core.run_control import parse_duration
    try:
        return parse_duration(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = 0.0
    if not 0 < number < float('inf'):
        raise argparse.ArgumentTypeError(f'{value!r} is not a number above 0')
    return number


def database_path_error(args: Any) -> Optional[str]:
    """Why a --database-dir or per-database option cannot be used, else None."""
    if args.database_dir and not os.path.isdir(os.path.expanduser(args.database_dir)):
        return f'--database-dir {args.database_dir}: no such folder'
    for name in ('s2_db', 'db_path', 'openalex_db', 'crossref_db', 'dblp_db', 'acl_db'):
        path = getattr(args, name, None)
        if path and not os.path.exists(os.path.expanduser(path)):
            return (f"--{name.replace('_', '-')} {path}: no such file. "
                    'academic-refchecker --update-databases creates it')
    return None


#: The package each model provider is called through, and the extra that installs it.
_PROVIDER_PACKAGES = {
    'openai': ('openai', 'llm'), 'chatgpt': ('openai', 'llm'), 'azure': ('openai', 'llm'), 'vllm': ('openai', 'llm'),
    'anthropic': ('anthropic', 'llm'), 'google': ('google.genai', 'llm'), 'litellm': ('litellm', 'litellm'),
}


def provider_package_error(*providers: Optional[str]) -> Optional[str]:
    """How to install the package a chosen provider needs, or None when it is there."""
    for provider in providers:
        package, extra = _PROVIDER_PACKAGES.get(provider or '', (None, None))
        if package is None or package in sys.modules:
            continue
        try:
            found = importlib.util.find_spec(package) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            return (f"the {provider} provider needs the {package.replace('.', '-')} package. "
                    f"Install it with: pip install 'academic-refchecker[{extra}]'")
    return None


def output_path_error(path: Optional[str]) -> Optional[str]:
    """Why *path* cannot be written, checked before a long run. Creates its folder."""
    if not path or path == '-':
        return None
    folder = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        return f'cannot create the folder for {path}: {exc.strerror or exc}'
    if os.path.isdir(path):
        return f'{path} is a folder; give a file name'
    if not os.access(path if os.path.exists(path) else folder, os.W_OK):
        return f'{path} is not writable'
    return None


def write_file_atomically(path: str, write: Callable[[IO], None], *, binary: bool = False,
                          **open_options: Any) -> None:
    """Call *write* on a temporary file and move it to *path* when it is complete.

    A failed or interrupted write leaves an earlier file as it was.
    """
    mode = 'wb' if binary else 'w'
    if not binary:
        open_options.setdefault('encoding', 'utf-8')
    target = os.path.realpath(path)
    if os.path.exists(target) and not os.path.isfile(target):  # a device or a pipe, e.g. /dev/stdout
        with open(path, mode, **open_options) as handle:
            write(handle)
        return
    handle_id, temporary = tempfile.mkstemp(prefix='.refchecker-', suffix='.tmp', dir=os.path.dirname(target))
    try:
        with os.fdopen(handle_id, mode, **open_options) as handle:
            write(handle)
        if os.path.exists(target):
            permissions = os.stat(target).st_mode & 0o777
        else:
            umask = os.umask(0)
            os.umask(umask)
            permissions = 0o666 & ~umask
        os.chmod(temporary, permissions)
        os.replace(temporary, target)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


_temporary_folders: List[str] = []


def _remove_temporary_folders() -> None:
    while _temporary_folders:
        shutil.rmtree(_temporary_folders.pop(), ignore_errors=True)


def leave(exit_code: Optional[int]) -> NoReturn:
    """End the program with *exit_code*.

    After Ctrl-C or a stop the interpreter would first wait for every open request and go
    on checking queued references for up to minutes. The results are written
    by then, so the program ends at once.
    """
    if exit_code in (EXIT_CODE_INTERRUPTED, EXIT_CODE_STOPPED):
        _remove_temporary_folders()
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.flush()
        os._exit(exit_code)
    sys.exit(exit_code)


def save_stdin_document(data: Optional[bytes] = None) -> str:
    """Store the document piped to ``--paper -`` in a temporary file and return its path.

    The type is read from the content: PDF, BibTeX, LaTeX, else a plain list of
    references. The caller's run deletes nothing: the folder is removed at exit.
    """
    import re

    if data is None:
        data = sys.stdin.buffer.read()
    if not data.strip():
        raise ValueError('nothing was piped to --paper -')
    head = data[:20000]
    if head.lstrip().startswith(b'%PDF'):
        extension = '.pdf'
    else:
        from refchecker.utils.text_files import decode_text
        text = decode_text(data)
        if re.search(r'^\s*@\s*\w+\s*[{(]', text, re.MULTILINE):
            extension = '.bib'
        elif re.search(r'\\(documentclass|bibitem|begin\s*\{)', text):
            extension = '.tex'
        else:
            extension = '.txt'
    folder = tempfile.mkdtemp(prefix='refchecker-stdin-')
    _temporary_folders.append(folder)
    atexit.register(_remove_temporary_folders)
    path = os.path.join(folder, f'stdin{extension}')
    with open(path, 'wb') as handle:
        handle.write(data)
    return path


class ResultStream:
    """The real stdout while a run's own messages go to stderr; knows whether a result was written."""

    def __init__(self, stream: IO) -> None:
        self.stream = stream
        self.used = False

    def write(self, text: str) -> int:
        self.used = True
        return self.stream.write(text)

    def flush(self) -> None:
        self.stream.flush()
