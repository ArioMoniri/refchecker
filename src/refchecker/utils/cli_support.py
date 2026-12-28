"""Small helpers shared by ``academic-refchecker`` and ``refchecker-webui``.

Results go to stdout; errors, progress and logs go to stderr. A usage error
exits with 1 (``extraction_status`` holds the full table), because 2 means that
some papers of a research run failed.
"""

import argparse
import os
import sys
import tempfile
from typing import Any, Callable, IO, Optional

from refchecker.utils.extraction_status import EXIT_CODE_ERROR


class CliParser(argparse.ArgumentParser):
    """ArgumentParser whose usage errors exit with 1 and point to ``--help``."""

    def error(self, message: str) -> None:  # type: ignore[override]
        # Not the usage line: with this many options it would hide the message.
        self.exit(EXIT_CODE_ERROR, f"Error: {message}\nRun '{self.prog} --help' for the options.\n")


#: The last message given to :func:`print_error`, for the JSON document of a failed run.
last_error = ''


def print_error(message: Any) -> None:
    global last_error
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


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = 0.0
    if not 0 < number < float('inf'):
        raise argparse.ArgumentTypeError(f'{value!r} is not a number above 0')
    return number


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


def write_file_atomically(path: str, write: Callable[[IO], None], **open_options: Any) -> None:
    """Call *write* on a temporary file and move it to *path* when it is complete.

    A failed or interrupted write leaves an earlier file as it was.
    """
    target = os.path.realpath(path)
    if os.path.exists(target) and not os.path.isfile(target):  # a device or a pipe, e.g. /dev/stdout
        with open(path, 'w', encoding='utf-8', **open_options) as handle:
            write(handle)
        return
    handle_id, temporary = tempfile.mkstemp(prefix='.refchecker-', suffix='.tmp', dir=os.path.dirname(target))
    try:
        with os.fdopen(handle_id, 'w', encoding='utf-8', **open_options) as handle:
            write(handle)
        if os.path.exists(target):
            mode = os.stat(target).st_mode & 0o777
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def save_stdin_document(data: Optional[bytes] = None) -> str:
    """Store the document piped to ``--paper -`` in a temporary file and return its path.

    The type is read from the content: PDF, BibTeX, LaTeX, else a plain list of
    references. The caller's run deletes nothing: the folder is removed at exit.
    """
    import atexit
    import re
    import shutil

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
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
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
