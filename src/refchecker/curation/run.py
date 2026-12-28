"""Run a dataset extraction over a list of papers.

One engine for the command line, bulk runs and the web UI. Everything a run
needs to stop, resume and be exported is in its folder::

    run.json            schema, papers, options, provider and model
    state.json          status and times
    papers/<id>.json    one finished (or failed) paper: rows, parts, trace, usage
    documents/<id>.json the text a paper was read from
    replies/<id>-*.json every model reply, so nothing is paid for twice
    sources/<sha256>.*  the exact files that were read
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from refchecker.__version__ import __version__
from refchecker.curation import prompts, units, verify
from refchecker.curation.pricing import call_cost
from refchecker.curation.schema import Schema, SchemaError, load_schema
from refchecker.curation.textmatch import NORMALIZER_VERSION
from refchecker.llm import completion, usage_tracker
from refchecker.retrieval import FinderOptions, UploadedFile, find_full_text, models as rm
from refchecker.retrieval.documents import detect_kind, sha256, stored_name
from refchecker.retrieval.fetch import utc_now
from refchecker.retrieval.manifest import write_json
from refchecker.retrieval.models import Block, Document, FullTextResult
from refchecker.utils.http_throttle import retry_delay

logger = logging.getLogger(__name__)

RUN_FORMAT = 1

# Paper states. Their counts always add up to the number of papers.
QUEUED = 'queued'
DONE = 'done'
PARTLY_READ = 'partly_read'
FAILED = 'failed'
NO_TEXT = 'no_text'
CANCELLED = 'cancelled'
PAPER_STATES = (DONE, PARTLY_READ, FAILED, NO_TEXT, CANCELLED)
_FINISHED = (DONE, PARTLY_READ, FAILED, NO_TEXT)

# Run states.
RUN_DRAFT = 'draft'
RUN_RUNNING = 'running'
RUN_COMPLETED = 'completed'
RUN_CANCELLED = 'cancelled'
RUN_FAILED = 'failed'
RUN_BUDGET = 'budget_reached'

MIN_PART_CHARS = 8000
MAX_PROVIDER_ATTEMPTS = 4
BIG_SHEET_ROWS = 200
MAX_SHEET_ROWS = 2000
SHEET_SAMPLE_ROWS = 20
STOP_GRACE_SECONDS = 5.0


class RunError(ValueError):
    """The run cannot start or continue. The message is for the user."""


class _Stopped(Exception):
    """The user stopped the run."""


@dataclass
class RunOptions:
    supplements: bool = True
    max_input_chars: int = 120_000
    max_output_tokens: int = 8000
    max_calls_per_paper: int = 20
    max_tokens_per_run: Optional[int] = None
    max_usd_per_run: Optional[float] = None
    paper_workers: int = 3
    llm_workers: int = 2

    def validate(self) -> None:
        if self.max_input_chars < MIN_PART_CHARS:
            raise RunError(f'The part size must be at least {MIN_PART_CHARS} characters.')
        if min(self.max_calls_per_paper, self.paper_workers, self.llm_workers, self.max_output_tokens) < 1:
            raise RunError('Limits and worker counts must be at least 1.')
        for value in (self.max_tokens_per_run, self.max_usd_per_run):
            if value is not None and not (math.isfinite(value) and value > 0):
                raise RunError('A run limit must be a number greater than 0.')


#: Limits that can be changed when a run is resumed; they do not change what is asked or read.
LIMIT_NAMES = ('max_tokens_per_run', 'max_usd_per_run', 'max_calls_per_paper')


def limit_reached(options: RunOptions, usage: Dict[str, Any]) -> str:
    """Why the run may not make another call, or ''. An unknown figure stops the run, because the limit cannot be kept."""
    used = usage['input_tokens'] + usage['output_tokens']
    if options.max_tokens_per_run:
        if used >= options.max_tokens_per_run:
            return f'This run has used {used:,} tokens and its limit is {options.max_tokens_per_run:,} tokens.'
        if usage['calls_without_tokens']:
            return 'The provider does not report token counts, so the token limit cannot be kept. Set it to 0 to go on without it.'
    if options.max_usd_per_run:
        if usage['cost_usd'] is None:
            return ('The cost of this model is not known, so the cost limit cannot be kept. Set it to 0 to go on without it, '
                    'or use a token limit.')
        if usage['cost_usd'] >= options.max_usd_per_run:
            return f"This run has cost about ${usage['cost_usd']:.4f} and its limit is ${options.max_usd_per_run:g}."
    return ''


@dataclass
class PaperInput:
    """One paper: an identifier or title, files, or both."""

    spec: str = ''
    files: List[UploadedFile] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Run folder
# ---------------------------------------------------------------------------

def _read(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


class RunFolder:
    """Reads and writes the files of one run. No path ever comes from a paper or a model."""

    def __init__(self, path: str) -> None:
        self.path = path

    def _file(self, *parts: str) -> str:
        return os.path.join(self.path, *parts)

    @property
    def config(self) -> Dict[str, Any]:
        config = _read(self._file('run.json'))
        if config is None:
            raise RunError('This folder does not hold a dataset run.')
        return config

    def exists(self) -> bool:
        return os.path.isfile(self._file('run.json'))

    @property
    def schema(self) -> Schema:
        return load_schema(self.config['schema'])

    def state(self) -> Dict[str, Any]:
        return _read(self._file('state.json')) or {'status': RUN_DRAFT}

    def write_state(self, **values: Any) -> Dict[str, Any]:
        state = {**self.state(), **values}
        write_json(self._file('state.json'), state)
        return state

    def paper(self, paper_id: str) -> Optional[Dict[str, Any]]:
        return _read(self._file('papers', f'{paper_id}.json'))

    def write_paper(self, record: Dict[str, Any]) -> None:
        write_json(self._file('papers', f"{record['paper_id']}.json"), record)

    def document(self, paper_id: str) -> Optional[Document]:
        data = _read(self._file('documents', f'{paper_id}.json'))
        return Document.from_dict(data['document']) if data else None

    def write_document(self, paper_id: str, document: Document) -> None:
        write_json(self._file('documents', f'{paper_id}.json'), {'document': document.to_dict()})

    def source_path(self, info: rm.SourceFile) -> str:
        return self._file('sources', stored_name(info))

    def write_source(self, info: rm.SourceFile, data: bytes) -> None:
        path = self.source_path(info)
        if not os.path.isfile(path):
            temporary = f'{path}.{threading.get_ident()}.tmp'
            with open(temporary, 'wb') as handle:
                handle.write(data)
            os.replace(temporary, path)

    def read_source(self, info: rm.SourceFile) -> Optional[bytes]:
        """The stored file, or None when it is gone or is no longer the same file."""
        try:
            with open(self.source_path(info), 'rb') as handle:
                data = handle.read()
        except OSError:
            return None
        return data if sha256(data) == info.file_id else None

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the run, so that two processes or two requests never work on it at once.

        The system releases the lock when the process ends, also after a crash.
        """
        with open(self._file('run.lock'), 'a+b') as handle:
            try:
                if os.name == 'nt':
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RunError('This run is already in progress.') from exc
            yield

    def write_config(self, config: Dict[str, Any]) -> None:
        write_json(self._file('run.json'), config)

    def forget_paper(self, paper_id: str) -> None:
        """Drop the result and the text of one paper. Its model replies stay, so their cost is still counted."""
        for name in (f'documents/{paper_id}.meta.json', f'documents/{paper_id}.json', f'papers/{paper_id}.json'):
            try:
                os.unlink(self._file(*name.split('/')))
            except FileNotFoundError:
                pass

    def reply_path(self, paper_id: str, key: str, suffix: str = '') -> str:
        return self._file('replies', f'{paper_id}-{key}{suffix}.json')

    def replies(self, paper_id: str) -> List[Dict[str, Any]]:
        found = (_read(path) for path in sorted(glob.glob(glob.escape(self._file('replies')) + f'/{paper_id}-*.json')))
        return [item for item in found if item]


def with_limits(config: Dict[str, Any], limits: Dict[str, Optional[float]]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """*config* with new limits, and the changes. None keeps a limit and 0 removes it."""
    options = dict(config['options'])
    changes = []
    for name in LIMIT_NAMES:
        value = limits.get(name)
        if value is None:
            continue
        new = None if value == 0 and name != 'max_calls_per_paper' else value
        if new != options.get(name):
            changes.append({'time_utc': utc_now(), 'limit': name, 'from': options.get(name), 'to': new})
            options[name] = new
    RunOptions(**options).validate()
    if not changes:
        return config, changes
    return {**config, 'options': options, 'limit_changes': [*config.get('limit_changes', []), *changes]}, changes


def with_choice(config: Dict[str, Any], record: Optional[Dict[str, Any]], paper_id: str, spec: str) -> Dict[str, Any]:
    """*config* with an unconfirmed title replaced by one of the candidates found for it.

    The candidates stay with the paper, so another one can be chosen later.
    """
    entry = next((item for item in config['papers'] if item['paper_id'] == paper_id), None)
    candidates = (entry or {}).get('candidates') or (record or {}).get('candidates') or []
    if entry is None or spec not in {item['spec'] for item in candidates}:
        raise RunError('That paper is not one of the candidates found.')
    if any(item is not entry and item['spec'].lower() == spec.lower() for item in config['papers']):
        raise RunError('That paper is already in this dataset.')
    chosen = {**entry, 'requested': entry.get('requested') or entry['spec'], 'spec': spec, 'candidates': candidates}
    return {**config, 'papers': [chosen if item is entry else item for item in config['papers']]}


def prepare_resume(folder: RunFolder, provider: Any, *, limits: Optional[Dict[str, Optional[float]]] = None,
                   choose: Optional[Tuple[str, str]] = None, retry_failed: bool = False) -> List[Dict[str, Any]]:
    """Set new limits, or choose a candidate as ``(paper id, identifier)``, before a run goes on.

    Returns the changed limits. Nothing is saved when the run cannot go on: :class:`RunError` says why.
    """
    with folder.lock():
        config = folder.config
        if choose:
            config = with_choice(config, folder.paper(choose[0]), *choose)
        config, changes = with_limits(config, limits or {})
        CurationRun(folder, provider, config=config).plan(retry_failed=retry_failed)
        if choose or changes:
            folder.write_config(config)
        if choose:
            folder.forget_paper(choose[0])
    return changes


def paper_label(entry: Dict[str, Any]) -> str:
    return entry['spec'] or ', '.join(item['name'] for item in entry['files'])


def _entries(papers: Sequence[PaperInput]) -> Tuple[List[Dict[str, Any]], Dict[str, bytes]]:
    """The paper list of a run, with duplicates merged, and the attached files by SHA-256."""
    entries: List[Dict[str, Any]] = []
    contents: Dict[str, bytes] = {}
    seen: Dict[str, int] = {}
    for paper in papers:
        files = []
        for upload in paper.files:
            digest = sha256(upload.data)
            detect_kind(upload.name, upload.data)  # raises ValueError with the reason
            contents[digest] = upload.data
            files.append({'name': os.path.basename(upload.name)[:200], 'sha256': digest, 'size': len(upload.data)})
        identity = paper.spec.strip().lower() or '|'.join(sorted(item['sha256'] for item in files))
        if not identity:
            continue
        if identity in seen:
            known = entries[seen[identity]]
            known['files'].extend(item for item in files if item['sha256'] not in {f['sha256'] for f in known['files']})
            continue
        seen[identity] = len(entries)
        entries.append({'paper_id': f'p{len(entries) + 1:04d}', 'spec': paper.spec.strip(), 'files': files})
    return entries, contents


def same_papers(config: Dict[str, Any], papers: Sequence[PaperInput]) -> bool:
    """Whether *papers* are the ones a run was started with: the same identifiers and the same file contents."""
    def content(entries: Sequence[Dict[str, Any]]) -> List[Any]:
        return [((entry.get('requested') or entry['spec']).lower(), sorted(item['sha256'] for item in entry['files']))
                for entry in entries]

    return content(config['papers']) == content(_entries(papers)[0])


def can_retry(record: Dict[str, Any]) -> bool:
    """Whether repeating a paper can change its result. The same unreadable file gives the same answer again."""
    if record['status'] == NO_TEXT:
        return bool(record['spec']) and not record.get('candidates')
    if record['status'] == PARTLY_READ:
        return any(part['status'] in ('failed', 'skipped') for part in record.get('parts') or [])
    return record['status'] == FAILED


def create_run(path: str, schema: Schema, papers: Sequence[PaperInput], *, provider: str, model: str,
               options: Optional[RunOptions] = None, title: str = '', custom_endpoint: bool = False) -> RunFolder:
    """Write a new run folder. Duplicate papers are merged. Raises :class:`RunError`."""
    options = options or RunOptions()
    options.validate()
    if not schema.confirmed:
        raise RunError('Check the fields and confirm them before extraction starts.')
    folder = RunFolder(path)
    if folder.exists():
        raise RunError('This folder already holds a run. Resume it, or choose another folder.')
    entries, contents = _entries(papers)
    if not entries:
        raise RunError('Add at least one paper.')
    for name in ('papers', 'documents', 'replies', 'sources', 'uploads'):
        os.makedirs(os.path.join(path, name), exist_ok=True)
    for digest, data in contents.items():
        with open(os.path.join(path, 'uploads', digest), 'wb') as handle:
            handle.write(data)
    write_json(os.path.join(path, 'run.json'), {
        'run_format': RUN_FORMAT, 'app_version': __version__, 'git_revision': app_revision(), 'created_utc': utc_now(),
        'title': title or schema.title or 'Dataset', 'schema': schema.to_dict(), 'schema_version': schema.digest(),
        'papers': entries, 'options': asdict(options), 'provider': provider, 'model': model,
        'custom_endpoint': bool(custom_endpoint), 'salt': secrets.token_hex(16),
    })
    folder.write_state(status=RUN_DRAFT)
    return folder


@lru_cache(maxsize=1)
def app_revision() -> str:
    from refchecker.core.research_export import git_revision
    return git_revision() or 'not known'


def versions() -> Dict[str, int]:
    return {
        'text_layer': rm.TEXT_LAYER_VERSION, 'extract_prompt': prompts.EXTRACT_PROMPT_VERSION,
        'sheet_prompt': prompts.SHEET_PROMPT_VERSION, 'normalizer': NORMALIZER_VERSION,
        'verifier': verify.VERIFIER_VERSION, 'units': units.UNITS_VERSION,
    }


_CHECK_VERSIONS = ('normalizer', 'verifier', 'units')


def sum_usage(replies: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Tokens and cost over stored replies. A missing figure makes the total unknown, never 0."""
    total: Dict[str, Any] = {'calls': len(replies), 'input_tokens': 0, 'output_tokens': 0, 'cost_usd': 0.0,
                             'calls_without_tokens': 0}
    for reply in replies:
        if reply.get('input_tokens') is None or reply.get('output_tokens') is None:
            total['calls_without_tokens'] += 1
        total['input_tokens'] += reply.get('input_tokens') or 0
        total['output_tokens'] += reply.get('output_tokens') or 0
        total['cost_usd'] = usage_tracker.add_cost_usd(total['cost_usd'], reply.get('cost_usd'))
    return total


def add_usage(parts: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    total = sum_usage([])
    for part in parts:
        for key in ('calls', 'input_tokens', 'output_tokens', 'calls_without_tokens'):
            total[key] += part.get(key) or 0
        total['cost_usd'] = usage_tracker.add_cost_usd(total['cost_usd'], part.get('cost_usd'))
    return total


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

_CONTEXT_LENGTH = re.compile(r'context (?:length|window)|maximum context|too many tokens|prompt is too long|input is too long|'
                             r'exceeds? the (?:maximum|limit).{0,40}tokens|input token count', re.I)


class CurationRun:
    """Runs or resumes the papers of one run folder."""

    def __init__(self, folder: RunFolder, provider: Any, *, config: Optional[Dict[str, Any]] = None, finder_options: Optional[FinderOptions] = None,
                 on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
                 should_stop: Optional[Callable[[], bool]] = None,
                 finder: Callable[..., FullTextResult] = find_full_text,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.folder = folder
        self.provider = provider
        self.config = config or folder.config
        self.schema = folder.schema
        self.options = RunOptions(**self.config['options'])
        self.finder_options = finder_options or FinderOptions()
        self.finder_options.supplements = self.options.supplements
        self.finder = finder
        self._sleep = sleep
        self._user_stop = should_stop or (lambda: False)
        self._on_event = on_event or (lambda _event: None)
        self._fatal: Optional[str] = None
        self._budget_reached = ''
        self._lock = threading.Lock()
        self._llm_slots = threading.BoundedSemaphore(self.options.llm_workers)
        self._steps: Dict[str, str] = {}
        self._calls: Dict[str, int] = {}
        self._usage: Dict[str, Dict[str, Any]] = {}
        self._records: Dict[str, Dict[str, Any]] = {}

    # -- control -----------------------------------------------------------

    def _halted(self) -> bool:
        return bool(self._fatal or self._budget_reached or self._user_stop())

    def _check_stop(self) -> None:
        if self._halted():
            raise _Stopped

    def _step(self, paper_id: str, step: str) -> None:
        with self._lock:
            self._steps[paper_id] = step
        self._emit()

    def _emit(self, finished_paper: str = '') -> None:
        with self._lock:
            done = sum(1 for record in self._records.values() if record['status'] in _FINISHED)
            event = {
                'completed': done, 'total': len(self.config['papers']),
                'working': [{'paper_id': key, 'step': step} for key, step in sorted(self._steps.items())],
                'usage': add_usage(list(self._usage.values())), 'finished_paper': finished_paper,
            }
        self._on_event(event)

    def _fingerprint(self, entry: Dict[str, Any]) -> str:
        current = versions()
        content = [current['text_layer'], current['extract_prompt'], current['sheet_prompt'], self.config['schema_version'],
                   self.config['provider'], self.config['model'], entry['spec'], [item['sha256'] for item in entry['files']],
                   self.options.supplements, self.options.max_input_chars, self.options.max_output_tokens]
        return hashlib.sha256(json.dumps(content).encode('utf-8')).hexdigest()

    # -- run ---------------------------------------------------------------

    def plan(self, *, retry_failed: bool = False) -> List[Dict[str, Any]]:
        """The papers still to be processed. Raises :class:`RunError` when the run cannot go on."""
        name = completion.provider_id(self.provider)
        model = completion.model_id(self.provider)
        if (name, model) != (self.config['provider'], self.config['model']):
            raise RunError(f"This run was started with {self.config['provider']} {self.config['model']}. "
                           'Start a new run to use another model.')
        if self.config['schema_version'] != self.schema.digest():
            raise RunError('The fields of this run were changed after it started. Start a new run.')
        waiting: List[Dict[str, Any]] = []
        for entry in self.config['papers']:
            record = self.folder.paper(entry['paper_id'])
            same = record is not None and record.get('fingerprint') == self._fingerprint(entry)
            if same and record['status'] in _FINISHED and not (retry_failed and can_retry(record)):
                self._records[entry['paper_id']] = record
                self._usage[entry['paper_id']] = record['usage']
            else:
                self._usage[entry['paper_id']] = sum_usage(self.folder.replies(entry['paper_id']))
                waiting.append(entry)
        reached = limit_reached(self.options, add_usage(list(self._usage.values()))) if waiting else ''
        if reached:
            raise RunError(f'{reached} Set a higher limit to continue.' if 'its limit is' in reached else reached)
        return waiting

    def run(self, *, retry_failed: bool = False) -> Dict[str, Any]:
        """Process every paper without a finished result. Returns the final state."""
        with self.folder.lock():
            return self._run(self.plan(retry_failed=retry_failed))

    def _run(self, waiting: List[Dict[str, Any]]) -> Dict[str, Any]:
        current = versions()
        for paper_id, record in self._records.items():
            if record.get('raw_rows') is not None and any(record['versions'].get(key) != current[key] for key in _CHECK_VERSIONS):
                self._records[paper_id] = self.check_again(record)
        state = self.folder.state()
        self.folder.write_state(status=RUN_RUNNING, started_utc=state.get('started_utc') or utc_now(), finished_utc=None,
                                reason='')
        self._emit()
        try:
            with ThreadPoolExecutor(max_workers=self.options.paper_workers, thread_name_prefix='curation') as pool:
                futures = [pool.submit(self._work, entry) for entry in waiting]
                for future in as_completed(futures):
                    future.result()
        except BaseException:
            self._fatal = self._fatal or 'the app stopped'
            self.folder.write_state(status=RUN_FAILED, finished_utc=utc_now(), reason='The run ended unexpectedly.')
            raise
        if self._budget_reached:  # calls under way have finished since: state what the run used in the end
            self._budget_reached = limit_reached(self.options, add_usage(list(self._usage.values()))) or self._budget_reached
        status, reason = RUN_COMPLETED, ''
        if self._fatal:
            status, reason = RUN_FAILED, self._fatal
        elif self._budget_reached:
            status, reason = RUN_BUDGET, self._budget_reached
        elif any(record['status'] == CANCELLED for record in self._records.values()):
            status = RUN_CANCELLED
        self._emit()
        return self.folder.write_state(status=status, reason=reason, finished_utc=utc_now())

    def _work(self, entry: Dict[str, Any]) -> None:
        paper_id = entry['paper_id']
        previous = usage_tracker.get_current_check()
        usage_tracker.set_current_check(f'curation:{os.path.basename(self.folder.path)}')
        try:
            record = self._paper(entry)
        except _Stopped:
            reason = self._fatal or self._budget_reached or 'Stopped before this paper was finished.'
            if 'its limit is' in reason:  # calls under way still add to the count; the run states it once they have ended
                reason = 'The limit of the run was reached.'
            record = self._record(entry, CANCELLED, reason=reason)
        except Exception as exc:  # one paper must not end the run
            logger.exception('dataset curator: paper %s failed', paper_id)
            record = self._record(entry, FAILED, reason=f'Unexpected error ({type(exc).__name__}). See the log.')
        finally:
            usage_tracker.set_current_check(previous)
        self.folder.write_paper(record)
        with self._lock:
            self._records[paper_id] = record
            self._usage[paper_id] = record['usage']
            self._steps.pop(paper_id, None)
        self._emit(finished_paper=paper_id)

    def _record(self, entry: Dict[str, Any], status: str, *, reason: str = '', **values: Any) -> Dict[str, Any]:
        record = {
            'paper_id': entry['paper_id'], 'spec': entry['spec'], 'label': paper_label(entry), 'status': status,
            'entered': entry.get('requested', ''), 'reason': reason, 'fingerprint': self._fingerprint(entry), 'versions': versions(), 'app_version': __version__,
            'git_revision': app_revision(), 'finished_utc': utc_now(),
            'schema_version': self.config['schema_version'], 'title': '', 'ids': {}, 'files': [], 'supplements': [],
            'warnings': [], 'notice': '', 'trace': [], 'candidates': [], 'parts': [], 'rows': [], 'raw_rows': None,
            'unknown_fields': 0, 'repeats_dropped': 0, 'rows_joined': 0, 'usage': sum_usage(self.folder.replies(entry['paper_id'])),
            'models_returned': sorted({item['model'] for item in self.folder.replies(entry['paper_id']) if item.get('model')}),
            'temperature': sorted({item['temperature'] for item in self.folder.replies(entry['paper_id']) if item.get('temperature')}),
        }
        record.update(values)
        return record

    def check_again(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Repeat the checks on stored replies. The model is not called."""
        document = self.folder.document(record['paper_id'])
        if document is None:
            return record
        verifier = verify.Verifier(document, self.schema)
        rows = verifier.rows([(part, row) for part, row in record['raw_rows']], record['paper_id'])
        # The replies keep the prompt versions they were made with; only the checks are new.
        current = versions()
        record = {**record, 'rows': [row.to_dict() for row in rows], 'repeats_dropped': verifier.repeats_dropped,
                  'rows_joined': verifier.rows_joined,
                  'versions': {**record['versions'], **{key: current[key] for key in _CHECK_VERSIONS}}}
        self.folder.write_paper(record)
        return record

    # -- one paper ---------------------------------------------------------

    def _load_document(self, entry: Dict[str, Any]) -> Tuple[Optional[Document], Dict[str, Any]]:
        """The stored text when its files are intact, else a new search."""
        paper_id = entry['paper_id']
        meta = _read(os.path.join(self.folder.path, 'documents', f'{paper_id}.meta.json'))
        document = self.folder.document(paper_id) if meta and meta.get('spec', entry['spec']) == entry['spec'] else None
        if document is not None and document.text_layer_version == rm.TEXT_LAYER_VERSION and all(
                self.folder.read_source(info) is not None for info in document.files):
            return document, meta
        uploads = []
        for item in entry['files']:
            with open(os.path.join(self.folder.path, 'uploads', item['sha256']), 'rb') as handle:
                uploads.append(UploadedFile(item['name'], handle.read()))
        self._step(paper_id, 'finding full text')
        result = self.finder(entry['spec'], uploads=uploads, options=self.finder_options, should_stop=self._halted)
        if result.status == rm.RESULT_CANCELLED:
            raise _Stopped
        payload = result.to_dict(include_document=False)
        meta = {key: payload[key] for key in ('status', 'message', 'trace', 'candidates', 'notice', 'ids', 'warnings',
                                              'supplements', 'files')}
        meta['spec'] = entry['spec']
        if result.document is None:
            return None, meta
        for info in result.document.files:
            self.folder.write_source(info, result.contents[info.file_id])
        self.folder.write_document(paper_id, result.document)
        write_json(os.path.join(self.folder.path, 'documents', f'{paper_id}.meta.json'), meta)
        return result.document, meta

    def _paper(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        self._check_stop()
        paper_id = entry['paper_id']
        document, meta = self._load_document(entry)
        found = {'title': meta['ids'].get('title') or paper_label(entry), 'ids': meta['ids'], 'files': meta['files'],
                 'supplements': meta['supplements'], 'warnings': list(meta['warnings']), 'notice': meta['notice'],
                 'trace': meta['trace'], 'candidates': meta['candidates']}
        if document is None:
            return self._record(entry, NO_TEXT, reason=meta['message'], **found)
        self._check_stop()
        self._step(paper_id, 'extracting')
        raw_rows: List[Tuple[int, Dict[str, Any]]] = []
        parts: List[Dict[str, Any]] = []
        self._calls[paper_id] = 0
        unknown = 0
        big = [block for block in document.blocks if block.sheet and len({cell['row'] for cell in block.cells}) > BIG_SHEET_ROWS]
        names = {block.id for block in big}
        lines = [line for line in prompts.render(document) if line.block_id not in names]
        windows = prompts.split_lines(lines, self.options.max_input_chars)
        tag = hashlib.sha256((self.config['salt'] + (document.files[0].file_id if document.files else '')).encode()).hexdigest()[:12]
        number = 0
        for window in windows:
            number += 1
            for outcome in self._window(entry, window, tag, number, len(windows)):
                rows = outcome.pop('rows')
                unknown += outcome.pop('unknown', 0)
                parts.append({'part': len(parts) + 1, 'kind': 'text', 'rows': len(rows), **outcome})
                raw_rows.extend((len(parts), row) for row in rows)
        for block in big:
            outcome = self._sheet(entry, block, tag)
            rows = outcome.pop('rows')
            parts.append({'part': len(parts) + 1, 'kind': 'sheet', 'rows': len(rows), **outcome})
            raw_rows.extend((len(parts), row) for row in rows)
        self._step(paper_id, 'checking values')
        verifier = verify.Verifier(document, self.schema)
        started = time.monotonic()

        def before_row() -> None:
            # The checks of a paid-for answer normally take well under a second and are finished; only a long one is ended.
            if self._user_stop() and time.monotonic() - started > STOP_GRACE_SECONDS:
                raise _Stopped

        checked = verifier.rows(raw_rows, paper_id, before_row=before_row)
        read = [part for part in parts if part['status'] in ('read', 'not_used')]
        missing = [part for part in parts if part not in read]
        # A sheet the model did not match was only sampled: say so wherever the paper is shown.
        sheet_notes = [part['reason'] for part in parts if part['status'] == 'not_used']
        found['warnings'].extend(sheet_notes)
        reason = ''
        if parts and not read:
            status = FAILED
            reason = parts[0]['reason']
        elif missing or document.truncated:
            status = PARTLY_READ
            reason = (f'{len(missing)} of {len(parts)} parts were not read: {missing[0]["reason"]}' if missing
                      else 'The file is longer than this tool reads.')
        else:
            status = DONE
            if not checked:
                reason = ' '.join(['No rows extracted from the text that was read.', *(f'{note}.' for note in sheet_notes)])
        left_out = [block for block in document.blocks if block.kind == 'reference']
        if left_out:
            pages = sorted({block.page for block in left_out if block.page})
            where = f' (PDF pages {pages[0]} to {pages[-1]})' if len(pages) > 1 else f' (PDF page {pages[0]})' if pages else ''
            found['warnings'].append(f'The reference list was left out{where}')
        return self._record(entry, status, reason=reason, parts=parts, unknown_fields=unknown,
                            repeats_dropped=verifier.repeats_dropped, rows_joined=verifier.rows_joined,
                            raw_rows=[list(item) for item in raw_rows], rows=[row.to_dict() for row in checked],
                            characters=document.total_chars, extraction_method=document.extraction_method, **found)

    def _window(self, entry: Dict[str, Any], lines: List[prompts.Line], tag: str, part: int, parts: int) -> List[Dict[str, Any]]:
        """Ask for the rows of one part; split it when the answer or the input is too long."""
        chars = sum(len(line.text) + 1 for line in lines)
        base = {'characters': chars, 'from': lines[0].block_id, 'to': lines[-1].block_id, 'rows': []}
        system, user = prompts.extraction_prompt(self.schema, lines, tag, part, parts)
        try:
            parsed = self._ask(entry['paper_id'], system, user, lambda text: prompts.parse_rows(text, self.schema))
        except _TooLong as exc:
            halves = prompts.split_lines(lines, max(chars // 2, 1)) if chars > MIN_PART_CHARS else []
            if len(halves) < 2:
                return [{**base, 'status': 'failed', 'reason': str(exc)}]
            return [outcome for half in halves for outcome in self._window(entry, half, tag, part, max(parts, 2))]
        except _PartFailed as exc:
            return [{**base, 'status': exc.status, 'reason': str(exc)}]
        return [{**base, 'status': 'read', 'reason': '', 'rows': parsed.rows, 'unknown': parsed.unknown_fields}]

    def _sheet(self, entry: Dict[str, Any], block: Block, tag: str) -> Dict[str, Any]:
        """A large sheet: the model names the columns, code reads every row."""
        numbers = sorted({cell['row'] for cell in block.cells})
        outcome: Dict[str, Any] = {'from': block.id, 'to': block.id, 'sheet': block.sheet, 'sheet_rows': len(numbers), 'rows': [],
                                   'characters': 0}
        sample = Block.from_dict({**block.to_dict(), 'cells': [c for c in block.cells if c['row'] in set(numbers[:SHEET_SAMPLE_ROWS])]})
        lines = prompts.render_block(sample, {}, False)
        system, user = prompts.sheet_prompt(self.schema, lines, len(numbers), tag)
        try:
            found = self._ask(entry['paper_id'], system, user, lambda text: prompts.parse_sheet_map(text, self.schema))
        except (_PartFailed, _TooLong) as exc:
            return {**outcome, 'status': getattr(exc, 'status', 'failed'), 'reason': str(exc)}
        outcome['columns'] = {name: item['column'] for name, item in found.columns.items()}
        if not found.matches or not found.columns:
            looked_at = min(len(numbers), SHEET_SAMPLE_ROWS)
            return {**outcome, 'status': 'not_used',
                    'reason': f'Sheet {block.sheet}: the first {looked_at} of {len(numbers):,} rows were looked at and the model '
                              'found no matching columns; the other rows were not read'}
        at = {cell['address']: cell for cell in block.cells}
        data_rows = [row + 1 for row in numbers if row + 1 >= found.first_data_row]
        for row in data_rows[:MAX_SHEET_ROWS]:
            cells: Dict[str, Any] = {}
            for name, item in found.columns.items():
                cell = at.get(f"{item['column']}{row}")
                if cell is None or not cell['text']:
                    cells[name] = None
                    continue
                cells[name] = {'block': f"{block.id}.{item['column']}{row}", 'source': cell['text'], 'printed': cell['text'],
                               'unit_printed': item['unit_printed']}
                field_type = self.schema.field(name).type  # type: ignore[union-attr]
                if field_type in ('category', 'boolean'):
                    cells[name]['value'] = cell['text']
            if any(cells.values()):
                outcome['rows'].append({'cells': cells})
        if len(data_rows) > MAX_SHEET_ROWS:
            return {**outcome, 'status': 'cut', 'reason': f'only the first {MAX_SHEET_ROWS} of {len(data_rows)} rows of sheet '
                                                          f'{block.sheet} were read'}
        return {**outcome, 'status': 'read', 'reason': ''}

    # -- model calls -------------------------------------------------------

    def _ask(self, paper_id: str, system: str, user: str, parse: Callable[[str], Any]) -> Any:
        """One question with at most one repair. Usable replies are stored and used again."""
        key = hashlib.sha256('\x00'.join((
            self.config['provider'], self.config['model'], str(self.options.max_output_tokens), system, user)).encode('utf-8')).hexdigest()[:32]
        stored = _read(self.folder.reply_path(paper_id, key))
        if stored is not None:
            return parse(stored['text'])
        if os.path.isfile(self.folder.reply_path(paper_id, key, '-length')):
            raise _TooLong('the model\'s answer was cut off at its length limit')
        question, errors = user, []
        for attempt in range(2):
            reply = self._call(paper_id, system, question, key)
            if reply.finish_reason == completion.LENGTH:
                raise _TooLong('the model\'s answer was cut off at its length limit')
            if reply.finish_reason in (completion.REFUSAL, completion.FILTERED):
                raise _PartFailed('failed', 'the model declined to answer')
            try:
                if not reply.text.strip():
                    raise prompts.BadModelOutput(['the answer was empty'])
                value = parse(reply.text)
            except prompts.BadModelOutput as exc:
                errors = exc.errors
                question = prompts.repair_prompt(user, errors)
                self._rename_reply(paper_id, key, f'-bad{attempt + 1}')
                continue
            self._rename_reply(paper_id, key, '')
            return value
        raise _PartFailed('failed', f'the model did not return usable rows ({errors[0]})')

    def _rename_reply(self, paper_id: str, key: str, suffix: str) -> None:
        """The usable reply gets the plain name a resumed run looks for."""
        source = self.folder.reply_path(paper_id, key, '-new')
        target = self.folder.reply_path(paper_id, key, suffix)
        if suffix and os.path.exists(target):
            target = self.folder.reply_path(paper_id, key, f'{suffix}-{secrets.token_hex(3)}')
        os.replace(source, target)

    def _reserve_call(self, paper_id: str) -> None:
        self._check_stop()
        with self._lock:
            if self._calls[paper_id] >= self.options.max_calls_per_paper:
                raise _PartFailed('skipped', f'the limit of {self.options.max_calls_per_paper} model calls for one paper was reached')
            self._check_budget()
            self._calls[paper_id] += 1

    def _check_budget(self) -> None:
        """Stop when a limit is reached. The caller holds the lock."""
        self._budget_reached = self._budget_reached or limit_reached(self.options, add_usage(list(self._usage.values())))
        if self._budget_reached:
            raise _Stopped

    def _call(self, paper_id: str, system: str, user: str, key: str) -> completion.LLMReply:
        for attempt in range(MAX_PROVIDER_ATTEMPTS):
            if attempt == 0:
                self._reserve_call(paper_id)
            else:
                self._check_stop()
            try:
                with self._llm_slots:
                    self._check_stop()
                    with self._lock:  # another call can have used up the limit while this one waited
                        self._check_budget()
                    reply = completion.complete(self.provider, system, user, max_tokens=self.options.max_output_tokens)
            except _Stopped:
                raise
            except completion.ProviderUnavailable as exc:
                self._fatal = f'{exc}.'
                raise _Stopped from exc
            except Exception as exc:  # each SDK has its own error types
                code = completion.error_status(exc)
                kind = type(exc).__name__.lower()
                text = str(exc)
                if code in (401, 403) or 'authentication' in kind or 'permissiondenied' in kind or 'chatgptauth' in kind:
                    self._fatal = f'The provider refused the API key or account ({_short(exc, code)}). Finished papers are kept.'
                    raise _Stopped from exc
                if code in (400, 413, 422) or 'badrequest' in kind:
                    if _CONTEXT_LENGTH.search(text) or code == 413:
                        raise _TooLong('the text is longer than the model accepts') from exc
                    raise _PartFailed('failed', f'the provider rejected the request ({_short(exc, code)})') from exc
                if code == 404 or 'notfound' in kind:
                    self._fatal = f'The provider does not offer the model {self.config["model"]} ({_short(exc, code)}).'
                    raise _Stopped from exc
                transient = code == 429 or (code or 0) >= 500 or 'timeout' in kind or 'connection' in kind or 'unavailable' in kind
                if not transient or attempt + 1 >= MAX_PROVIDER_ATTEMPTS:
                    raise _PartFailed('failed', f'the provider did not answer ({_short(exc, code)})') from exc
                headers = getattr(getattr(exc, 'response', None), 'headers', None) or {}
                self._pause(retry_delay(attempt, headers.get('retry-after'), base=2.0, cap=60.0))
                continue
            cost = call_cost(self.config['model'], reply.input_tokens, reply.output_tokens, reply.cost_usd)
            stored = {**asdict(reply), 'cost_usd': cost, 'paper_id': paper_id, 'time_utc': utc_now(),
                      'finish_reason': reply.finish_reason}
            with self._lock:
                self._usage[paper_id] = add_usage([self._usage.get(paper_id) or sum_usage([]), sum_usage([stored])])
            suffix = '-new'
            if reply.finish_reason == completion.LENGTH:
                suffix = '-length'
            elif reply.finish_reason in (completion.REFUSAL, completion.FILTERED):
                suffix = f'-{reply.finish_reason}-{secrets.token_hex(3)}'
            write_json(self.folder.reply_path(paper_id, key, suffix), stored)
            self._emit()
            return reply
        raise _PartFailed('failed', 'the provider did not answer')

    def _pause(self, seconds: float) -> None:
        left = seconds
        while left > 0:
            self._check_stop()
            self._sleep(min(1.0, left))
            left -= 1.0


class _TooLong(Exception):
    """The part must be split."""


class _PartFailed(Exception):
    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def _short(error: Exception, code: Optional[int]) -> str:
    """Error class and status only: provider messages can repeat keys and prompts."""
    return f'HTTP {code}' if code else type(error).__name__


# ---------------------------------------------------------------------------
# Schema proposal
# ---------------------------------------------------------------------------

def propose_schema(provider: Any, request: str) -> Tuple[Schema, Dict[str, Any]]:
    """A draft schema from a plain request, and the usage of the call.

    The draft is never confirmed; the user edits and confirms it. Raises
    :class:`RunError` when the model gives nothing usable after one repair.
    """
    if not request.strip():
        raise RunError('Describe the table first.')
    if len(request.strip()) > prompts.MAX_REQUEST_CHARS:
        raise RunError(f'The description is longer than {prompts.MAX_REQUEST_CHARS} characters. Shorten it.')
    system, user = prompts.schema_prompt(request, secrets.token_hex(6))
    question, reason = user, ''
    replies = []
    for _attempt in range(2):
        try:
            reply = completion.complete(provider, system, question, max_tokens=4000)
        except completion.ProviderUnavailable as exc:
            raise RunError(f'{exc}.') from exc
        except Exception as exc:  # each SDK has its own error types
            raise RunError(f'The provider did not answer ({_short(exc, completion.error_status(exc))}).') from exc
        replies.append({**asdict(reply), 'cost_usd': call_cost(completion.model_id(provider), reply.input_tokens,
                                                               reply.output_tokens, reply.cost_usd)})
        try:
            if reply.finish_reason == completion.LENGTH:
                raise prompts.BadModelOutput(['the answer was cut off'])
            if reply.finish_reason in (completion.REFUSAL, completion.FILTERED):
                raise prompts.BadModelOutput(['the model declined to answer'])
            schema = load_schema(prompts.parse_object(reply.text), origin='proposed')
        except (prompts.BadModelOutput, SchemaError) as exc:
            errors = exc.errors
            messages = [item['message'] if isinstance(item, dict) else item for item in errors]
            reason = messages[0]
            question = prompts.repair_prompt(user, messages)
            continue
        schema.confirmed = False
        return schema, sum_usage(replies)
    raise RunError(f'The model did not return usable fields: {reason}')
