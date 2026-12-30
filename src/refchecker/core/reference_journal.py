"""Results of single references, kept until a run over a list of papers is complete.

The checkpoint of a run records finished papers. This file records every
reference as soon as it is looked up, so a run that is stopped, killed or
crashes continues an unfinished paper where it was.

What is stored is the result of the lookup (the arguments every later step
starts from), not the exported row: rows, flags and reports are built from it
exactly as in a run that was never stopped.

A stored result is used only when

* the settings that can change a result, and the verification logic version,
  are those it was made with (first line of the file), and
* the reference list of the paper is the same, entry by entry.

Otherwise the reference is looked up again. The file is deleted when the run
is complete. It holds no key and no address.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

FORMAT = 1
_FSYNC_SECONDS = 1.0
_ENTRY_KEYS = {'spec', 'list', 'total', 'position', 'reference', 'result', 'at'}
_TUPLE, _SET, _DICT = '~tuple', '~set', '~dict'

#: Options in ``ResearchRun.config`` that cannot change the result of a lookup:
#: which papers, how fast, where the output goes. An option that is not named
#: here counts as one that can, so a new one is safe by default.
_NEUTRAL_OPTIONS = frozenset({
    'paper_list', 'paper', 'openreview', 'sample', 'sample_stratify_by', 'max_workers', 'disable_parallel',
    'cache_dir', 'database_dir', 'semantic_scholar_api_key', 'semantic_scholar_rate', 'contact_email_set',
    'ncbi_api_key_set', 'report_file', 'report_format', 'command_line', 'local_databases',
})
_NEUTRAL_LLM_OPTIONS = frozenset({'parallel_chunks', 'max_chunk_workers'})


class NotStorable(ValueError):
    """The value would not be read back as it was."""


def encode(value: Any) -> Any:
    """*value* for JSON, so that :func:`decode` gives it back unchanged. Raises :class:`NotStorable`."""
    if value is None or type(value) in (str, int, float, bool):
        return value
    if type(value) is list:
        return [encode(item) for item in value]
    if type(value) is tuple:
        return {_TUPLE: [encode(item) for item in value]}
    if type(value) is set:
        return {_SET: sorted((encode(item) for item in value), key=repr)}
    if isinstance(value, dict):
        if all(type(key) is str and not key.startswith('~') for key in value):
            return {key: encode(item) for key, item in value.items()}
        return {_DICT: [[encode(key), encode(item)] for key, item in value.items()]}
    raise NotStorable(type(value).__name__)


def decode(value: Any) -> Any:
    if isinstance(value, list):
        return [decode(item) for item in value]
    if isinstance(value, dict):
        if len(value) == 1:
            (key, item), = value.items()
            if key == _TUPLE:
                return tuple(decode(part) for part in item)
            if key == _SET:
                return {decode(part) for part in item}
            if key == _DICT:
                return {decode(name): decode(part) for name, part in item}
        return {key: decode(item) for key, item in value.items()}
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode('utf-8', 'replace')).hexdigest()


def settings_key(checker: Any, research_run: Any) -> str:
    """Identifies everything that can make the same lookup give another result."""
    from refchecker.core.research_export import redact_config
    from refchecker.core.verification_logic_version import VERIFICATION_LOGIC_VERSION

    config = dict(getattr(research_run, 'config', None) or {})
    llm = getattr(checker, 'llm_config_override', None) or config.get('llm') or {}
    config['llm'] = {key: value for key, value in llm.items() if key not in _NEUTRAL_LLM_OPTIONS and value is not None}
    # Without options the model can come from the configuration or the environment.
    extractor = getattr(getattr(checker, 'llm_extractor', None), 'llm_provider', None)
    verifier = getattr(getattr(checker, 'report_builder', None), 'llm_verifier', None)
    models = [str(getattr(part, name, None) or '') for part in (extractor, verifier) for name in ('provider', 'model')]
    databases = {}
    paths = getattr(checker, 'db_paths', None) or {'s2': getattr(checker, 'db_path', None)}
    for name, path in paths.items():
        if path:
            try:
                info = os.stat(path)
                databases[name] = [os.path.abspath(path), info.st_size, info.st_mtime_ns]
            except OSError:
                databases[name] = [str(path)]
    return _digest({
        'verification_logic_version': VERIFICATION_LOGIC_VERSION,
        'options': redact_config({key: value for key, value in config.items() if key not in _NEUTRAL_OPTIONS and value}),
        'databases': databases,
        'models': models,
        'extra_sources': sorted(getattr(checker, 'extra_sources', None) or ()),
        'structured_sources': list(getattr(research_run, 'structured_sources', None) or ()),
        'not_found': [getattr(research_run, 'min_negative_sources', 0), sorted(getattr(research_run, 'not_found_sources', None) or ())],
        'no_llm': bool(getattr(research_run, 'no_llm', False)),
    })


class PaperJournal:
    """The stored results of one paper that is being checked."""

    def __init__(self, journal: 'ReferenceJournal', spec: str, references: Sequence[Dict[str, Any]]) -> None:
        self.spec = spec
        self.list_key = _digest(list(references))
        self._journal = journal
        self._total = len(references)
        self._positions = {id(reference): position for position, reference in enumerate(references)}
        #: id(reference) -> (result, when it was looked up)
        self.results: Dict[int, Tuple[tuple, str]] = {}
        saved = journal.unfinished.pop(spec, None)
        if saved is None or saved['list'] != self.list_key:
            return
        for reference, position in ((ref, self._positions[id(ref)]) for ref in references):
            entry = saved['entries'].get(position)
            if entry is not None:
                # The lookup also corrects fields of the reference and notes the sources asked.
                reference.clear()
                reference.update(decode(entry['reference']))
                self.results[id(reference)] = (decode(entry['result']), entry['at'])

    def save(self, reference: Dict[str, Any], result: tuple) -> None:
        position = self._positions.get(id(reference))
        if position is not None:
            self._journal.append(self.spec, self.list_key, self._total, position, reference, result)


class ReferenceJournal:
    def __init__(self, path: str, key: str) -> None:
        self.path = path
        self.key = key
        #: spec -> {'list': key of the reference list, 'total': its length, 'entries': {position: entry}}
        self.unfinished: Dict[str, Dict[str, Any]] = {}
        #: Stored results that could not be used because the settings or the version changed.
        self.outdated = 0
        self._lock = threading.Lock()
        self._handle: Optional[Any] = None
        self._synced = 0.0
        self._closed = False

    @staticmethod
    def _read(path: str) -> Iterator[Tuple[bytes, Optional[Dict[str, Any]]]]:
        """Each line with its entry; None for a line cut off by a kill."""
        with open(path, 'rb') as handle:
            for line in handle:
                entry = None
                if line.endswith(b'\n'):
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        pass
                yield line, entry if isinstance(entry, dict) else None

    def start(self, finished_specs: Sequence[str], on_finished: Callable[[Dict[str, Any], tuple], None]) -> None:
        """Load what an earlier session left and open the file for writing.

        *on_finished* gets each reference and result of a finished paper: it may
        answer the same citation in another paper, as it would have without the stop.
        """
        done = set(finished_specs)
        damaged = False
        header: Optional[Dict[str, Any]] = None
        if os.path.exists(self.path):
            try:
                for number, (_line, entry) in enumerate(self._read(self.path)):
                    if number == 0:
                        header = entry
                        continue
                    if entry is None or not _ENTRY_KEYS <= entry.keys():
                        damaged = True
                        continue
                    if not header or header.get('format') != FORMAT or header.get('settings') != self.key:
                        self.outdated += 1
                        continue
                    if entry['spec'] in done:
                        on_finished(decode(entry['reference']), decode(entry['result']))
                        continue
                    saved = self.unfinished.get(entry['spec'])
                    if saved is None or saved['list'] != entry['list']:
                        saved = self.unfinished[entry['spec']] = {'list': entry['list'], 'total': entry['total'], 'entries': {}}
                    saved['entries'][entry['position']] = entry
            except OSError as exc:
                logger.warning('Could not read %s: %s', self.path, exc)
                header = None
        usable = bool(header) and header.get('format') == FORMAT and header.get('settings') == self.key
        try:
            if not usable:
                self._rewrite([])
            elif damaged:
                self._rewrite(line for line, entry in itertools.islice(self._read(self.path), 1, None)
                              if entry is not None and _ENTRY_KEYS <= entry.keys())
            self._handle = open(self.path, 'ab', buffering=0)
        except OSError as exc:
            self._give_up(exc)

    def _rewrite(self, lines: Any) -> None:
        temporary = self.path + '.tmp'
        with open(temporary, 'wb') as handle:
            handle.write(json.dumps({'format': FORMAT, 'settings': self.key}).encode() + b'\n')
            handle.writelines(lines)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)

    def _give_up(self, exc: OSError) -> None:
        """Without the file the run goes on; only a stop would cost more."""
        logger.error('Results of single references cannot be saved in %s (%s). If the run stops, '
                     'unfinished papers start again.', self.path, exc)
        self._closed = True

    def counts(self) -> Mapping[str, Tuple[int, int]]:
        """``{spec: (references stored, length of the list)}`` of unfinished papers."""
        return {spec: (len(saved['entries']), saved['total']) for spec, saved in self.unfinished.items()}

    def append(self, spec: str, list_key: str, total: int, position: int, reference: Dict[str, Any], result: tuple) -> None:
        from refchecker.core.research_export import utc_now
        try:
            line = json.dumps({'spec': spec, 'list': list_key, 'total': total, 'position': position, 'at': utc_now(),
                               'reference': encode(reference), 'result': encode(result)})
        except NotStorable as exc:
            logger.debug('Result not stored (%s): looked up again if the run stops', exc)
            return
        with self._lock:
            if self._closed or self._handle is None:
                return
            try:
                self._handle.write(line.encode() + b'\n')
                now = time.monotonic()
                if now - self._synced >= _FSYNC_SECONDS:
                    os.fsync(self._handle.fileno())
                    self._synced = now
            except OSError as exc:
                self._give_up(exc)

    def close(self, delete: bool = False) -> None:
        """No result is written after this, also not by a lookup that is still under way."""
        with self._lock:
            self._closed = True
            if self._handle is not None:
                self._handle.close()
                self._handle = None
            if delete:
                try:
                    os.remove(self.path)
                except OSError:
                    pass
