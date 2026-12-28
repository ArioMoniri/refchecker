"""HTTP transport for the full-text finder and the dataset curator.

Uploads, ownership, live progress and downloads only. The work is done by the
shared core (``refchecker.retrieval`` and ``refchecker.curation``), the same
functions the command line calls. Runs are stored per user::

    <data dir>/curation_runs/<owner>/<run_id>/
        meta.json      owner, kind, status, progress
        run.json ...   dataset runs: see refchecker.curation.run
        manifest.json  full-text runs: see refchecker.retrieval.manifest
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import research_runs as rr
from .auth import UserInfo, get_user_id_filter, require_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/api/curation', tags=['curation'])

KIND_DATASET = 'dataset'
KIND_FULLTEXT = 'fulltext'
KINDS = (KIND_DATASET, KIND_FULLTEXT)
MAX_PAPERS = int(os.environ.get('MAX_CURATION_PAPERS', '200'))
_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
_MEDIA = {'.pdf': 'application/pdf', '.xlsx': _XLSX, '.csv': 'text/csv', '.xml': 'application/xml', '.txt': 'text/plain; charset=utf-8'}


# ---------------------------------------------------------------------------
# Storage and ownership
# ---------------------------------------------------------------------------

def _run_dir(user_id: Optional[int], run_id: str) -> Path:
    from .database import get_data_dir
    if not rr.valid_run_id(run_id):
        raise HTTPException(status_code=404, detail='Run not found')
    return get_data_dir() / 'curation_runs' / rr.owner_key(user_id) / run_id


def _create(user_id: Optional[int], kind: str, label: str) -> Tuple[str, Path]:
    run_id = uuid.uuid4().hex
    directory = _run_dir(user_id, run_id)
    directory.mkdir(parents=True)
    rr.write_meta(directory, {
        'run_id': run_id, 'kind': kind, 'user_id': user_id, 'label': label.strip()[:200], 'status': rr.STATUS_DRAFT,
        'created_at': time.time(), 'progress': {}, 'error': None})
    return run_id, directory


def _owned(run_id: str, user: UserInfo, kind: Optional[str] = None) -> Tuple[Path, Dict[str, Any]]:
    from . import main as app_main

    user_id = get_user_id_filter(user)
    directory = _run_dir(user_id, run_id)
    meta = rr.read_meta(directory)
    if not meta or meta.get('user_id') != user_id or (kind and meta.get('kind') != kind):
        raise HTTPException(status_code=404, detail='Run not found')
    return directory, _live(app_main, run_id, rr.reconcile_status(directory, meta, list(app_main.active_checks)))


def _live(app_main: Any, run_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """*meta* with the newest progress of a running job; the stored one is written at most once a second."""
    progress = (app_main.active_checks.get(run_id) or {}).get('progress')
    return {**meta, 'progress': progress} if progress else meta


async def _uploads(files: List[UploadFile]) -> List[Any]:
    """Uploaded files in memory, within the app's per-file and per-request limits."""
    from refchecker.retrieval import UploadedFile

    from . import main as app_main

    result = []
    total = 0
    for upload in files:
        limit = app_main.MAX_UPLOAD_FILE_BYTES
        data = await upload.read(limit + 1)
        name = os.path.basename((upload.filename or 'file').replace('\\', '/'))
        if len(data) > limit:
            raise HTTPException(status_code=413, detail=f'{name}: larger than the {limit // (1024 * 1024)} MB limit.')
        total += len(data)
        if total > app_main.MAX_BATCH_UPLOAD_TOTAL_BYTES:
            raise HTTPException(status_code=413, detail='The files are too large together. Add fewer files.')
        result.append(UploadedFile(name, data))
    return result


def _lines(text: Optional[str]) -> List[str]:
    lines = (line.strip() for line in (text or '').splitlines())
    return list(dict.fromkeys(line for line in lines if line and not line.startswith('#')))


def _check_count(count: int) -> None:
    if count > MAX_PAPERS:
        raise HTTPException(status_code=400, detail=f'The list has {count} papers; the limit here is {MAX_PAPERS}. '
                                                    'Use the command line for larger lists.')


def _finder_options(contact_email: Optional[str], ncbi_api_key: Optional[str], supplements: bool) -> Any:
    from refchecker.retrieval import FinderOptions

    from .database import get_data_dir
    return FinderOptions(
        contact_email=(contact_email or '').strip() or os.getenv('REFCHECKER_CONTACT_EMAIL') or None,
        ncbi_api_key=(ncbi_api_key or '').strip() or os.getenv('NCBI_API_KEY') or None,
        supplements=supplements, cache_dir=str(get_data_dir() / 'fulltext_cache'))


async def _provider(user_id: Optional[int], llm_config_id: Optional[Union[int, str]], llm_provider: Optional[str],
                    llm_model: Optional[str], api_key: Optional[str]) -> Tuple[Any, bool]:
    """The user's model, resolved exactly as for a normal check. Returns ``(provider, custom_endpoint)``."""
    from refchecker.llm.base import create_llm_provider

    from . import main as app_main

    if not (llm_config_id or llm_provider):
        raise HTTPException(status_code=400, detail='Extraction needs a language model. Choose one in Settings.')
    name, model, key, endpoint = await app_main._resolve_llm_config_for_request(
        user_id=user_id, use_llm=True, llm_config_id=llm_config_id, llm_provider=llm_provider, llm_model=llm_model,
        api_key=api_key)
    config = {'model': model, 'api_key': key, 'endpoint': endpoint}
    if name == 'chatgpt':
        config['credential_owner'] = app_main._chatgpt_credential_owner(user_id)
    provider = await asyncio.to_thread(create_llm_provider, name, config) if name else None
    if provider is None or not provider.is_available():
        if name in ('vllm', 'litellm') or (endpoint and not key):
            raise HTTPException(status_code=400, detail='The model server at the configured address did not answer. '
                                                        'Check that it is running and that its address in Settings is right.')
        raise HTTPException(status_code=400, detail='The chosen language model is not available. Check its API key in Settings.')
    return provider, bool(endpoint)


# ---------------------------------------------------------------------------
# Runs of both kinds
# ---------------------------------------------------------------------------

def _public(meta: Dict[str, Any]) -> Dict[str, Any]:
    return {key: meta.get(key) for key in ('run_id', 'kind', 'label', 'status', 'created_at', 'updated_at', 'started_at',
                                           'finished_at', 'progress', 'error', 'papers_total', 'outcome')}


@router.get('/runs')
async def list_runs(kind: Optional[str] = None, user: UserInfo = Depends(require_user)):
    """The current user's runs, newest first."""
    from . import main as app_main
    from .database import get_data_dir

    if kind and kind not in KINDS:
        raise HTTPException(status_code=400, detail='Unknown run kind')
    user_id = get_user_id_filter(user)
    base = get_data_dir() / 'curation_runs' / rr.owner_key(user_id)
    runs = []
    for entry in base.iterdir() if base.is_dir() else []:
        meta = rr.read_meta(entry) if entry.is_dir() and rr.valid_run_id(entry.name) else None
        if meta and meta.get('user_id') == user_id and (not kind or meta.get('kind') == kind):
            runs.append(_public(_live(app_main, entry.name, rr.reconcile_status(entry, meta, list(app_main.active_checks)))))
    return {'runs': sorted(runs, key=lambda item: item['created_at'] or 0, reverse=True)}


@router.post('/runs/{run_id}/cancel')
async def cancel_run(run_id: str, user: UserInfo = Depends(require_user)):
    """Ask a run to stop. The request in flight finishes; finished papers are kept."""
    from . import main as app_main

    _owned(run_id, user)
    active = app_main.active_checks.get(run_id)
    if not active:
        raise HTTPException(status_code=409, detail='This run is not in progress')
    active['cancel_event'].set()
    return {'message': 'Stopping'}


@router.delete('/runs/{run_id}')
async def delete_run(run_id: str, user: UserInfo = Depends(require_user)):
    from . import main as app_main

    directory, _meta = _owned(run_id, user)
    if run_id in app_main.active_checks or run_id in _preparing:
        raise HTTPException(status_code=409, detail='Stop the run before deleting it')
    await asyncio.to_thread(shutil.rmtree, directory, True)
    return {'message': 'Deleted'}


# ---------------------------------------------------------------------------
# Full text
# ---------------------------------------------------------------------------

@router.post('/fulltext')
async def start_fulltext(identifiers: str = Form(''), files: List[UploadFile] = File(default=[]),
                         supplements: bool = Form(True), contact_email: Optional[str] = Form(None),
                         ncbi_api_key: Optional[str] = Form(None), user: UserInfo = Depends(require_user)):
    """Search open-access copies for one or many papers (``--find-full-text``).

    The contact e-mail is used for this run only; it is never stored or returned.
    """
    from refchecker.retrieval.manifest import find_many

    from . import main as app_main

    specs = _lines(identifiers)
    everything = [('', [upload]) for upload in await _uploads(files)] + [(spec, []) for spec in specs]
    if not everything:
        raise HTTPException(status_code=400, detail='Enter at least one DOI, PMID, PMCID, arXiv ID or title.')
    _check_count(len(everything))
    user_id = get_user_id_filter(user)
    first = everything[0][0] or everything[0][1][0].name
    label = first if len(everything) == 1 else f'{first} and {len(everything) - 1} more'
    run_id, directory = _create(user_id, KIND_FULLTEXT, label)
    rr.update_meta(directory, papers_total=len(everything))
    options = _finder_options(contact_email, ncbi_api_key, supplements)

    def work(progress, should_stop):
        find_many(everything, str(directory), options=options, progress=_steps_only(progress), should_stop=should_stop)
        return 0

    await _launch(app_main, user_id, run_id, directory, KIND_FULLTEXT, work)
    return _fulltext_payload(directory, rr.read_meta(directory))


def _steps_only(progress: Any) -> Any:
    return lambda event: progress({key: event.get(key) for key in ('completed', 'total', 'current', 'step')})


class SearchAgainBody(BaseModel):
    spec: str
    supplements: bool = True
    contact_email: Optional[str] = None
    ncbi_api_key: Optional[str] = None


@router.post('/fulltext/{run_id}/papers/{index}/search')
async def search_paper_again(run_id: str, index: int, body: SearchAgainBody, user: UserInfo = Depends(require_user)):
    """Repeat one paper of a search, or search it as the candidate the user chose. The other results stay."""
    from refchecker.retrieval.manifest import search_again

    from . import main as app_main

    directory, _meta = _owned(run_id, user, KIND_FULLTEXT)
    manifest = rr.load_json(directory / 'manifest.json') or {}
    paper = next((item for item in manifest.get('papers', []) if item['index'] == index), None)
    if paper is None:
        raise HTTPException(status_code=404, detail='Paper not found')
    spec = body.spec.strip()
    if spec not in {paper['requested'], paper.get('searched_as'),
                    *(item['spec'] for item in paper['candidates'] + paper.get('choices', []))}:
        raise HTTPException(status_code=400, detail='That is not a candidate for this paper. Start a new search for it.')
    options = _finder_options(body.contact_email, body.ncbi_api_key, body.supplements)

    def work(progress, should_stop):
        search_again(str(directory), index, spec, options=options, progress=_steps_only(progress), should_stop=should_stop)
        return 0

    await _launch(app_main, get_user_id_filter(user), run_id, directory, KIND_FULLTEXT, work, delete_on_refusal=False)
    return _fulltext_payload(directory, rr.read_meta(directory))


#: Runs a resume request is preparing. A run is in ``active_checks`` only from the moment it is launched.
_preparing: set = set()
_preparing_lock = threading.Lock()


@contextmanager
def _reserved(app_main: Any, run_id: str) -> Iterator[None]:
    """Keep a run for one request until it is launched or refused. Raises 409 when another request has it."""
    with _preparing_lock:
        if run_id in _preparing or run_id in app_main.active_checks:
            raise HTTPException(status_code=409, detail='This run is still in progress')
        _preparing.add(run_id)
    try:
        yield
    finally:
        with _preparing_lock:
            _preparing.discard(run_id)


async def _launch(app_main: Any, user_id: Optional[int], run_id: str, directory: Path, kind: str, work: Any,
                  delete_on_refusal: bool = True) -> None:
    try:
        await app_main._launch_run(user_id=user_id, run_id=run_id, directory=directory, kind=kind, work=work)
    except HTTPException:
        if delete_on_refusal:
            shutil.rmtree(directory, ignore_errors=True)
        raise


def _fulltext_payload(directory: Path, meta: Dict[str, Any]) -> Dict[str, Any]:
    manifest = rr.load_json(directory / 'manifest.json')
    return {**_public(meta), 'manifest': manifest}


@router.get('/fulltext/{run_id}')
async def get_fulltext(run_id: str, user: UserInfo = Depends(require_user)):
    return _fulltext_payload(*_owned(run_id, user, KIND_FULLTEXT))


def _attachment(name: str) -> Dict[str, str]:
    from . import main as app_main
    safe = re.sub(r'[^A-Za-z0-9._-]+', '_', name)[:120] or 'file'
    return app_main._private_artifact_headers({'Content-Disposition': f'attachment; filename="{safe}"',
                                               'X-Content-Type-Options': 'nosniff'})


@router.get('/fulltext/{run_id}/papers/{index}/files/{name}')
async def download_fulltext_file(run_id: str, index: int, name: str, user: UserInfo = Depends(require_user)):
    """One stored file: *name* is its SHA-256 as listed in the manifest, or ``text``."""
    directory, _meta = _owned(run_id, user, KIND_FULLTEXT)
    manifest = rr.load_json(directory / 'manifest.json') or {}
    paper = next((item for item in manifest.get('papers', []) if item['index'] == index), None)
    if paper is None:
        raise HTTPException(status_code=404, detail='File not found')
    path = paper.get('text_path') if name == 'text' else next(
        (item['path'] for item in paper['files'] if item['file_id'] == name), None)
    if not path or not (directory / path).is_file():
        raise HTTPException(status_code=404, detail='File not found')
    media = _MEDIA.get(os.path.splitext(path)[1], 'application/octet-stream')
    return FileResponse(directory / path, media_type=media, headers=_attachment(f"{paper['index']:04d}_{os.path.basename(path)}"))


@router.get('/fulltext/{run_id}/download')
async def download_fulltext(run_id: str, user: UserInfo = Depends(require_user)):
    """All files of a search and its manifest as a ZIP."""
    directory, _meta = _owned(run_id, user, KIND_FULLTEXT)
    if not (directory / 'manifest.json').is_file():
        raise HTTPException(status_code=409, detail='Nothing has been found yet')

    def build() -> Path:
        target = directory / 'download.zip'
        temporary = directory / f'download.{uuid.uuid4().hex[:6]}.tmp'
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in ('manifest.json', 'manifest.csv'):
                archive.write(directory / name, name)
            for path in sorted((directory / 'papers').rglob('*')):
                if path.is_file():
                    archive.write(path, path.relative_to(directory).as_posix())
        os.replace(temporary, target)
        return target

    return FileResponse(await asyncio.to_thread(build), media_type='application/zip', headers=_attachment('full_text.zip'))


# ---------------------------------------------------------------------------
# Fields
# ---------------------------------------------------------------------------

class SchemaBody(BaseModel):
    table: Dict[str, Any]


class ProposalBody(BaseModel):
    request: str
    llm_config_id: Optional[Union[int, str]] = None
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    api_key: Optional[str] = None


def _schema_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    from refchecker.curation.schema import SchemaError, load_schema

    try:
        schema = load_schema(data)
    except SchemaError as exc:
        return {'valid': False, 'errors': exc.errors, 'unknown_units': [], 'schema': None}
    return {'valid': True, 'errors': [], 'unknown_units': schema.unknown_units(), 'schema': schema.to_dict()}


@router.post('/schema/validate')
async def validate_schema(body: SchemaBody, user: UserInfo = Depends(require_user)):
    """Check a table definition with the same rules the command line uses."""
    return _schema_payload(body.table)


@router.post('/schema/propose')
async def propose_schema(body: ProposalBody, user: UserInfo = Depends(require_user)):
    """A draft table definition from a plain request. The user edits and confirms it."""
    from refchecker.curation import run as runner

    provider, _endpoint = await _provider(get_user_id_filter(user), body.llm_config_id, body.llm_provider, body.llm_model,
                                          body.api_key)
    try:
        schema, usage = await asyncio.to_thread(runner.propose_schema, provider, body.request)
    except runner.RunError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {'schema': schema.to_dict(), 'unknown_units': schema.unknown_units(), 'usage': usage}


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------

def _folder(directory: Path) -> Any:
    from refchecker.curation.run import RunFolder
    return RunFolder(str(directory))


def _dataset_payload(directory: Path, meta: Dict[str, Any]) -> Dict[str, Any]:
    """The run without its rows; rows are fetched per paper."""
    from refchecker.curation import export

    folder = _folder(directory)
    config = folder.config
    papers = []
    attached = {entry['paper_id']: [item['name'] for item in entry['files']] for entry in config['papers']}
    for paper in export.papers_of(folder):
        main = next((item for item in paper['files'] if item['role'] == 'main'), None)
        papers.append({
            **{key: paper.get(key) for key in ('paper_id', 'spec', 'label', 'title', 'status', 'reason', 'warnings', 'notice',
                                               'trace', 'supplements', 'candidates', 'parts', 'entered', 'choices')},
            'upload_names': attached[paper['paper_id']], 'rows': len(paper['rows']), 'source': (main or {}).get('source', ''), 'license': (main or {}).get('license', ''),
            'version_note': (main or {}).get('version_note', '')})
    return {
        **_public(meta), 'schema': config['schema'], 'schema_version': config['schema_version'], 'options': config['options'],
        'provider': config['provider'], 'model': config['model'], 'papers': papers, 'summary': export.summary(folder),
        'meaning': export.MEANING, 'state': folder.state(),
    }


def _dataset_work(directory: Path, provider: Any, options: Any, retry_failed: bool) -> Any:
    from refchecker.curation import export, run as runner

    def work(progress, should_stop):
        state = runner.CurationRun(_folder(directory), provider, finder_options=options, on_event=progress,
                                   should_stop=should_stop).run(retry_failed=retry_failed)
        rr.update_meta(directory, outcome=export.summary(_folder(directory))['outcome'])
        if state['status'] in (runner.RUN_FAILED, runner.RUN_BUDGET):
            raise RuntimeError(state['reason'])
        return 0

    return work


@router.post('/datasets')
async def start_dataset(table: str = Form(...), papers: str = Form(...), files: List[UploadFile] = File(default=[]),
                        title: str = Form(''), supplements: bool = Form(True),
                        max_input_chars: Optional[int] = Form(None), max_calls_per_paper: Optional[int] = Form(None),
                        max_tokens_per_run: Optional[int] = Form(None), max_usd_per_run: Optional[float] = Form(None),
                        contact_email: Optional[str] = Form(None), ncbi_api_key: Optional[str] = Form(None),
                        llm_config_id: Optional[Union[int, str]] = Form(None), llm_provider: Optional[str] = Form(None),
                        llm_model: Optional[str] = Form(None), api_key: Optional[str] = Form(None),
                        user: UserInfo = Depends(require_user)):
    """Start an extraction (``--curate``).

    *table* is the confirmed schema as JSON. *papers* is a JSON list of
    ``{"spec": "10.5555/x", "files": [0, 2]}``, where the numbers index *files*.
    Keys and the contact e-mail are used for this run only and are not stored.
    """
    from refchecker.curation import run as runner
    from refchecker.curation.schema import SchemaError, load_schema
    from refchecker.llm import completion

    from . import main as app_main

    try:
        schema = load_schema(json.loads(table))
        listed = json.loads(papers)
    except SchemaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail='The table or the paper list is not valid JSON') from exc
    uploads = await _uploads(files)
    try:
        inputs = [runner.PaperInput(str(item.get('spec') or ''), [uploads[int(index)] for index in item.get('files') or []
                                                                  if int(index) >= 0]) for item in listed]
    except (AttributeError, IndexError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail='The paper list does not match the uploaded files') from exc
    _check_count(len(inputs))
    user_id = get_user_id_filter(user)
    provider, endpoint = await _provider(user_id, llm_config_id, llm_provider, llm_model, api_key)
    limits = {key: value for key, value in (
        ('max_input_chars', max_input_chars), ('max_calls_per_paper', max_calls_per_paper),
        ('max_tokens_per_run', max_tokens_per_run), ('max_usd_per_run', max_usd_per_run)) if value is not None}
    name = title.strip() or schema.title or 'Dataset'
    run_id, directory = _create(user_id, KIND_DATASET, name)
    try:
        folder = await asyncio.to_thread(
            runner.create_run, str(directory), schema, inputs, provider=completion.provider_id(provider),
            model=completion.model_id(provider), options=runner.RunOptions(supplements=supplements, **limits), title=name,
            custom_endpoint=endpoint)
    except ValueError as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    rr.update_meta(directory, papers_total=len(folder.config['papers']))
    work = _dataset_work(directory, provider, _finder_options(contact_email, ncbi_api_key, supplements), False)
    await _launch(app_main, user_id, run_id, directory, KIND_DATASET, work)
    return _dataset_payload(directory, rr.read_meta(directory))


class ChoiceBody(BaseModel):
    paper_id: str
    spec: str


class ResumeBody(BaseModel):
    retry_failed: bool = False
    choose: Optional[ChoiceBody] = None
    max_tokens_per_run: Optional[int] = None
    max_usd_per_run: Optional[float] = None
    max_calls_per_paper: Optional[int] = None
    contact_email: Optional[str] = None
    ncbi_api_key: Optional[str] = None
    llm_config_id: Optional[Union[int, str]] = None
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    api_key: Optional[str] = None


@router.post('/datasets/{run_id}/resume')
async def resume_dataset(run_id: str, body: ResumeBody, user: UserInfo = Depends(require_user)):
    """Continue a run, with new limits if given (0 removes one). Finished papers and stored replies are not repeated."""
    from refchecker.curation import run as runner
    from refchecker.llm import completion

    from . import main as app_main

    directory, _meta = _owned(run_id, user, KIND_DATASET)
    with _reserved(app_main, run_id):
        user_id = get_user_id_filter(user)
        provider, _endpoint = await _provider(user_id, body.llm_config_id, body.llm_provider, body.llm_model, body.api_key)
        config = _folder(directory).config
        if (completion.provider_id(provider), completion.model_id(provider)) != (config['provider'], config['model']):
            raise HTTPException(status_code=409, detail=f"This run was started with {config['provider']} {config['model']}. "
                                                        'Choose that model in Settings, or start a new run.')
        options = _finder_options(body.contact_email, body.ncbi_api_key, config['options']['supplements'])

        def prepare() -> None:
            runner.prepare_resume(
                _folder(directory), provider, retry_failed=body.retry_failed,
                choose=(body.choose.paper_id, body.choose.spec) if body.choose else None,
                limits={'max_tokens_per_run': body.max_tokens_per_run, 'max_usd_per_run': body.max_usd_per_run,
                        'max_calls_per_paper': body.max_calls_per_paper})

        try:
            await asyncio.to_thread(prepare)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        work = _dataset_work(directory, provider, options, body.retry_failed)
        await _launch(app_main, user_id, run_id, directory, KIND_DATASET, work, delete_on_refusal=False)
    return _dataset_payload(directory, rr.read_meta(directory))


@router.get('/datasets/{run_id}')
async def get_dataset(run_id: str, user: UserInfo = Depends(require_user)):
    directory, meta = _owned(run_id, user, KIND_DATASET)
    return await asyncio.to_thread(_dataset_payload, directory, meta)


@router.get('/datasets/{run_id}/rows')
async def get_rows(run_id: str, paper_id: Optional[str] = None, user: UserInfo = Depends(require_user)):
    """Table rows of the run, or of one paper."""
    from refchecker.curation import export

    directory, _meta = _owned(run_id, user, KIND_DATASET)
    papers = await asyncio.to_thread(export.papers_of, _folder(directory))
    keep = ('field', 'status', 'status_label', 'display', 'unit', 'printed', 'reason', 'reason_text')
    return {'papers': [{
        'paper_id': paper['paper_id'],
        'rows': [{'row_id': row['row_id'], 'held': row['held'], 'warnings': row['warnings'],
                  'cells': {name: {key: cell[key] for key in keep} for name, cell in row['cells'].items()}}
                 for row in paper['rows']],
    } for paper in papers if not paper_id or paper['paper_id'] == paper_id]}


def _paper_or_404(directory: Path, paper_id: str) -> Dict[str, Any]:
    record = _folder(directory).paper(paper_id) if re.fullmatch(r'p\d{4,6}', paper_id) else None
    if record is None:
        raise HTTPException(status_code=404, detail='Paper not found')
    return record


@router.get('/datasets/{run_id}/papers/{paper_id}/evidence')
async def get_evidence(run_id: str, paper_id: str, row_id: str, field: str, user: UserInfo = Depends(require_user)):
    """The source of one cell: page and rectangles, or the passage or sheet around it."""
    from refchecker.curation import evidence

    directory, _meta = _owned(run_id, user, KIND_DATASET)
    record = _paper_or_404(directory, paper_id)
    cell = evidence.find_cell(record, row_id, field)
    if cell is None:
        raise HTTPException(status_code=404, detail='Cell not found')
    return await asyncio.to_thread(evidence.cell_evidence, _folder(directory), record, cell)


@router.get('/datasets/{run_id}/papers/{paper_id}/files/{file_id}')
async def get_source_file(run_id: str, paper_id: str, file_id: str, user: UserInfo = Depends(require_user)):
    """The exact file a paper was read from. Refused when it is gone or was changed."""
    from refchecker.retrieval.documents import KIND_EXTENSIONS
    from refchecker.retrieval.models import SourceFile

    directory, _meta = _owned(run_id, user, KIND_DATASET)
    record = _paper_or_404(directory, paper_id)
    info = next((SourceFile.from_dict(item) for item in record['files'] if item['file_id'] == file_id), None)
    data = await asyncio.to_thread(_folder(directory).read_source, info) if info else None
    if data is None:
        raise HTTPException(status_code=404, detail='The source file is no longer stored')
    extension = KIND_EXTENSIONS.get(info.kind, '.bin')
    return Response(data, media_type=_MEDIA.get(extension, 'application/octet-stream'),
                    headers=_attachment(f'{paper_id}_{os.path.splitext(info.name)[0]}{extension}'))


@router.get('/datasets/{run_id}/export')
async def export_dataset(run_id: str, format: str = 'xlsx', include_unverified: bool = False,
                         user: UserInfo = Depends(require_user)):
    """The dataset as a workbook, or as CSV files in a ZIP."""
    from refchecker.curation import export

    if format not in ('xlsx', 'csv'):
        raise HTTPException(status_code=400, detail='Choose xlsx or csv')
    directory, meta = _owned(run_id, user, KIND_DATASET)

    def build() -> bytes:
        built = export.build(_folder(directory), include_unverified=include_unverified)
        return export.xlsx(built) if format == 'xlsx' else export.csv_zip(built)

    data = await asyncio.to_thread(build)
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', meta.get('label') or 'dataset')[:60]
    if format == 'xlsx':
        return Response(data, media_type=_XLSX, headers=_attachment(f'{name}.xlsx'))
    return Response(data, media_type='application/zip', headers=_attachment(f'{name}_csv.zip'))
