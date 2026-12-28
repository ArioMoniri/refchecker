"""Citation check endpoints: storage, ownership, uploads and progress.

Transport only. Tiers, claims, sources, verdicts, wording and exports come from
``refchecker.claims``, the code the CLIs and bulk runs call.

Layout::

    <data dir>/claim_checks/<check id>/
        run.json                  the latest run
        uploads.json, uploads/    full texts the owner supplied, by reference id
        reviews/<owner>.json      review marks, one file per user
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
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel

from refchecker.claims import export, labels
from refchecker.claims.document import Document, document_from_pdf, document_from_text
from refchecker.claims.model import ClaimModel
from refchecker.claims.pipeline import (DEFAULT_MAX_CLAIMS, MAX_CLAIMS_LIMIT, RUNNING, Options, reference_rows, references_hash,
                                        run_citation_check, scan, scan_summary)
from refchecker.claims.sources import (MAX_UPLOAD_BYTES, Source, UploadError, source_from_record, source_from_upload, upload_record,
                                       upload_sha, utc_now)
from refchecker.claims.tiers import tier_counts

from .auth import UserInfo, get_user_id_filter, require_user
from .database import get_data_dir

logger = logging.getLogger(__name__)

router = APIRouter(prefix='/api/check/{check_id}/citation-check', tags=['citation check'])

_REF_ID = re.compile(r'^[0-9a-f]{12}(?:-\d{1,4})?$')
_CLAIM_ID = re.compile(r'^[0-9a-f]{16}$')
_SAVE_SECONDS = 1.0


class _Active:
    """A run in progress in this process."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.payload: Optional[str] = None      # the run as JSON
        self.updates = 0
        self.saved_at = 0.0
        self.task: Optional[asyncio.Task] = None


_active: Dict[int, _Active] = {}
_documents: 'OrderedDict[Tuple[Any, ...], Tuple[Document, Optional[Document]]]' = OrderedDict()
_files_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _root() -> Path:
    return get_data_dir() / 'claim_checks'


def _folder(check_id: int) -> Path:
    return _root() / str(int(check_id))


def _owner(user: UserInfo) -> str:
    user_id = get_user_id_filter(user)
    return 'local' if user_id is None else f'u{int(user_id)}'


def _read(path: Path) -> Any:
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{uuid.uuid4().hex[:6]}.tmp')
    with open(temporary, 'w', encoding='utf-8', errors='replace') as handle:
        handle.write(text)
    os.replace(temporary, path)


def _write(path: Path, value: Any) -> None:
    _write_text(path, json.dumps(value, ensure_ascii=False))


def delete_check_data(check_ids: Iterable[int]) -> None:
    """Remove runs, uploads and marks of deleted checks."""
    for check_id in check_ids:
        active = _active.get(int(check_id))
        if active:
            active.stop.set()
        shutil.rmtree(_folder(check_id), ignore_errors=True)


def delete_all_check_data() -> None:
    for active in list(_active.values()):
        active.stop.set()
    shutil.rmtree(_root(), ignore_errors=True)


def _stored_run(check_id: int) -> Optional[Dict[str, Any]]:
    run = _read(_folder(check_id) / 'run.json')
    if not isinstance(run, dict):
        return None
    if run.get('state') == RUNNING and check_id not in _active:
        # The server stopped while this run was in progress.
        run['state'] = 'interrupted'
        for claim in run.get('claims') or []:
            if claim.get('verdict') is None:
                claim.update(verdict=labels.NOT_CHECKED, label=labels.VERDICT_LABELS[labels.NOT_CHECKED], reason=labels.R_CANCELLED,
                             reason_text=labels.REASON_TEXT[labels.R_CANCELLED])
                run['counts'][labels.NOT_CHECKED] = run['counts'].get(labels.NOT_CHECKED, 0) + 1
        if run.get('counts'):
            run['counts']['pending'] = 0
    return run


def _uploads_meta(check_id: int) -> Dict[str, Dict[str, Any]]:
    value = _read(_folder(check_id) / 'uploads.json')
    return value if isinstance(value, dict) else {}


def _reviews(check_id: int, user: UserInfo) -> Dict[str, Dict[str, Any]]:
    value = _read(_folder(check_id) / 'reviews' / f'{_owner(user)}.json')
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------------------
# The check and its documents
# ---------------------------------------------------------------------------

async def _check(check_id: int, user: UserInfo, *, owned: bool) -> Dict[str, Any]:
    from . import main

    return await (main._get_owned_check_or_404 if owned else main._get_accessible_check_or_404)(check_id, user)


def _references(check: Dict[str, Any]) -> List[Dict[str, Any]]:
    from .export import _as_list

    rows = _as_list(check.get('results')) or _as_list(check.get('references'))
    return [row for row in rows if isinstance(row, dict)]


def _finished(check: Dict[str, Any]) -> bool:
    return str(check.get('status') or 'completed').lower() not in ('in_progress', 'pending', 'queued', 'running')


async def _document(check_id: int, check: Dict[str, Any], user: UserInfo) -> Tuple[Document, Optional[Document]]:
    """``(manuscript, PDF shown in the viewer when that is another file)``."""
    from . import main

    pdf_path: Optional[str] = None
    try:
        pdf_path = getattr(await main.get_paper_pdf(check_id, user), 'path', None)
    except HTTPException:
        pdf_path = await main._resolve_pdf_path_for_check(check, await main._get_configured_cache_dir())
    generated = bool(pdf_path and str(pdf_path).endswith('.gen.pdf'))
    source = str(check.get('paper_source') or '')
    text = ''
    if (generated or not pdf_path) and not source.lower().endswith(('.docx', '.html', '.htm')):
        try:
            text = (await main.get_paper_text(check_id, user)).get('text') or ''
        except HTTPException:
            text = ''
    stamp = os.path.getmtime(pdf_path) if pdf_path and os.path.exists(pdf_path) else 0
    key = (check_id, str(pdf_path), stamp, upload_sha(text.encode('utf-8', 'replace')))

    def read() -> Tuple[Document, Optional[Document]]:
        shown: Optional[Document] = None
        if pdf_path and os.path.exists(pdf_path):
            try:
                with open(pdf_path, 'rb') as handle:
                    shown = document_from_pdf(handle.read())
            except ValueError as exc:
                logger.info('citation check: %s', exc)
                if not text:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
        if text:
            return document_from_text(text), shown
        return shown or document_from_text(''), None

    with _files_lock:
        found = _documents.get(key)
    if found is None:
        found = await asyncio.to_thread(read)
        with _files_lock:
            _documents[key] = found
            while len(_documents) > 4:
                _documents.popitem(last=False)
    return found


def _load_uploads(check_id: int, references: List[Dict[str, Any]]) -> Dict[str, Source]:
    by_id = {row['ref_id']: references[row['position']] for row in reference_rows(references)}
    sources = {}
    folder = _folder(check_id) / 'uploads'
    for ref_id, meta in _uploads_meta(check_id).items():
        if ref_id not in by_id:
            continue
        kept = source_from_record(_read(folder / f'{ref_id}.json'))
        if kept is not None:
            sources[ref_id] = kept
            continue
        try:
            data = (folder / f'{ref_id}.pdf').read_bytes()
            sources[ref_id] = source_from_upload(by_id[ref_id], data, confirmed=bool(meta.get('confirmed')), retrieved_at=meta.get('at'))
            _write(folder / f'{ref_id}.json', upload_record(sources[ref_id]))
        except (OSError, UploadError) as exc:
            logger.info('citation check: an uploaded file could not be read (%s)', type(exc).__name__)
    return sources


def _changed_uploads(run: Optional[Dict[str, Any]], uploads: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """Reference id -> ``removed``, ``replaced`` or ``added``: files that changed after the run read them."""
    changed: Dict[str, str] = {}
    for claim in (run or {}).get('claims') or []:
        source, held = claim.get('source'), uploads.get(claim['ref_id'])
        if not source:
            continue
        if source.get('kind') == labels.BASIS_UPLOAD:
            if held is None:
                changed[claim['ref_id']] = 'removed'
            elif held.get('text_sha256', source.get('sha256')) != source.get('sha256') or held.get('at') != source.get('retrieved_at'):
                changed[claim['ref_id']] = 'replaced'
        elif held is not None:
            changed[claim['ref_id']] = 'added'
    return changed


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

@router.get('')
async def get_citation_check(check_id: int, since: Optional[str] = None, current_user: UserInfo = Depends(require_user)):
    """Reference tiers, the latest run, and the caller's own review marks.

    While a run is active, ``since`` (the ``version`` of the previous answer)
    makes an unchanged answer short.
    """
    active = _active.get(check_id)
    if active and since and since == f'live-{active.updates}':
        await _check(check_id, current_user, owned=False)
        return {'unchanged': True, 'version': since, 'active': True}
    check = await _check(check_id, current_user, owned=False)
    references = _references(check)
    run: Optional[Dict[str, Any]]
    if active:
        with active.lock:
            payload, version = active.payload, f'live-{active.updates}'
        run = await asyncio.to_thread(json.loads, payload) if payload else None
    else:
        run = await asyncio.to_thread(_stored_run, check_id)
        version = f"{(run or {}).get('run_id')}-{(run or {}).get('finished_at')}"
    rows = reference_rows(references, _finished(check))
    user_id = get_user_id_filter(current_user)
    marks = _reviews(check_id, current_user)
    current = export.current_reviews(run or {}, marks)
    uploads = _uploads_meta(check_id)
    return {
        'version': version, 'active': active is not None, 'stopping': bool(active and active.stop.is_set()),
        'can_edit': user_id is None or check.get('user_id') == user_id, 'finished': _finished(check),
        'references': rows, 'tier_counts': tier_counts(rows), 'run': run,
        'stale': bool(run and not active and run.get('references_hash') != references_hash(references)),
        'reviews': {claim_id: {'at': mark.get('at'), 'current': claim_id in current} for claim_id, mark in marks.items()},
        'uploads': {ref_id: {key: meta.get(key) for key in ('filename', 'pages', 'identity', 'confirmed', 'at')}
                    for ref_id, meta in uploads.items()},
        'changed_uploads': {} if active else _changed_uploads(run, uploads),
        'vocabulary': labels.vocabulary(),
        'defaults': {'max_claims': DEFAULT_MAX_CLAIMS, 'max_claims_limit': MAX_CLAIMS_LIMIT, 'max_upload_mb': MAX_UPLOAD_BYTES // (1024 * 1024)},
    }


@router.get('/scan')
async def scan_citations(check_id: int, max_claims: int = DEFAULT_MAX_CLAIMS, provider: Optional[str] = None, model: Optional[str] = None,
                         current_user: UserInfo = Depends(require_user)):
    """Count cited sentences before a run. No model is called."""
    from refchecker.claims.budget import price_basis

    check = await _check(check_id, current_user, owned=True)
    document, _viewer = await _document(check_id, check, current_user)
    options = Options(max_claims=max(1, min(max_claims, MAX_CLAIMS_LIMIT)))
    result = await asyncio.to_thread(scan, document, _references(check), _finished(check))
    return {**scan_summary(result, options, _uploads_meta(check_id)), 'price_known': price_basis(provider, model) != 'unknown' if provider else False}


@router.get('/export')
async def export_citation_check(check_id: int, format: str = 'json', current_user: UserInfo = Depends(require_user)):
    """The audit of the latest run, with the caller's own review marks. Every row, whatever the screen shows."""
    check = await _check(check_id, current_user, owned=False)
    if format not in ('json', 'csv'):
        raise HTTPException(status_code=400, detail='The format must be json or csv.')
    active = _active.get(check_id)
    if active and active.payload:
        run = json.loads(active.payload)
    else:
        run = _stored_run(check_id)
    if not run:
        raise HTTPException(status_code=404, detail='There is no citation check to export yet.')
    marks = _reviews(check_id, current_user)
    if format == 'csv':
        body, media = export.to_csv(run, marks), 'text/csv; charset=utf-8'
    else:
        body = export.to_json(run, marks, {'title': check.get('paper_title'), 'check_id': check_id})
        media = 'application/json'
    return Response(content=body, media_type=media, headers={
        'Content-Disposition': f'attachment; filename="citation-check-{check_id}.{format}"', 'Cache-Control': 'private, no-store'})


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

class _StartRequest(BaseModel):
    llm_config_id: Optional[Union[int, str]] = None
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    api_key: Optional[str] = None
    max_claims: int = DEFAULT_MAX_CLAIMS
    max_calls: Optional[int] = None
    max_tokens: Optional[int] = None
    max_usd: Optional[float] = None
    use_cache: bool = True


@router.post('/start')
async def start_citation_check(check_id: int, req: _StartRequest = Body(...), current_user: UserInfo = Depends(require_user)):
    """Start, continue or repeat the check. Unchanged results of the last run are kept, not asked again."""
    from . import main

    check = await _check(check_id, current_user, owned=True)
    if not _finished(check):
        raise HTTPException(status_code=409, detail='The references are still being checked. Start the citation check when that is done.')
    if check_id in _active:
        raise HTTPException(status_code=409, detail='A citation check is already running for this paper.')
    user_id = get_user_id_filter(current_user)
    provider = model_name = key = endpoint = None
    if req.llm_config_id or req.llm_provider:
        provider, model_name, key, endpoint = await main._resolve_llm_config_for_request(
            user_id=user_id, use_llm=True, llm_config_id=req.llm_config_id, llm_provider=req.llm_provider,
            llm_model=req.llm_model, api_key=req.api_key)
    if not provider:
        raise HTTPException(status_code=400, detail='Checking claims needs a language model. Add one in Settings.')
    options = Options(max_claims=req.max_claims, max_calls=req.max_calls, max_tokens=req.max_tokens, max_usd=req.max_usd,
                      use_cache=req.use_cache, cache_dir=await main._get_configured_cache_dir())
    from refchecker.claims.budget import price_basis
    from refchecker.config.settings import DEFAULT_EXTRACTION_MODELS
    try:
        options.validate(price_basis(provider, model_name or DEFAULT_EXTRACTION_MODELS.get(provider)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if check_id in _active:     # another request was faster
        raise HTTPException(status_code=409, detail='A citation check is already running for this paper.')
    active = _active[check_id] = _Active()
    slot = False
    try:
        slot = await main._acquire_user_check_slot(user_id)
        if not slot:
            raise HTTPException(status_code=429, detail=f'Maximum concurrent checks ({main.MAX_CHECKS_PER_USER}) reached')
        document, viewer = await _document(check_id, check, current_user)
        claim_model = await asyncio.to_thread(ClaimModel, provider, model_name, api_key=key, endpoint=endpoint)
        if not claim_model.available:
            raise HTTPException(status_code=400, detail='The language model is not available. Check its key and settings.')
    except BaseException:
        _active.pop(check_id, None)
        if slot:
            await main._release_user_check_slot(user_id)
        raise
    references = _references(check)
    folder = _folder(check_id)

    def publish(run: Dict[str, Any]) -> None:
        payload = json.dumps(run, ensure_ascii=False)
        with active.lock:
            active.payload = payload
            active.updates += 1
            due = run['state'] != RUNNING or time.monotonic() - active.saved_at > _SAVE_SECONDS
            if due and _active.get(check_id) is active and not (active.stop.is_set() and not folder.exists()):
                active.saved_at = time.monotonic()
                _write_text(folder / 'run.json', payload)

    def work() -> None:
        try:
            run_citation_check(document, references, claim_model, options, uploads=_load_uploads(check_id, references),
                               previous=_stored_run(check_id), on_update=publish, should_stop=active.stop.is_set,
                               tracker_id=str(check_id), viewer=viewer, cache_scope=_owner(current_user))
        finally:
            claim_model.close()

    folder.mkdir(parents=True, exist_ok=True)

    async def runner() -> None:
        try:
            await asyncio.to_thread(work)
        except Exception as exc:  # noqa: BLE001 - recorded for the user
            logger.error('citation check for %s failed: %s', check_id, type(exc).__name__, exc_info=True)
            with active.lock:
                run = json.loads(active.payload) if active.payload else None
            if run and folder.exists():
                run.update(state='failed', finished_at=utc_now(),
                           stop_reason={'code': 'internal', 'message': 'The check stopped because of an unexpected error. See the server log.'})
                _write(folder / 'run.json', run)
        finally:
            _active.pop(check_id, None)
            await main._release_user_check_slot(user_id)

    active.task = asyncio.create_task(runner())
    return {'started': True}


@router.post('/stop')
async def stop_citation_check(check_id: int, current_user: UserInfo = Depends(require_user)):
    """Stop after the calls in progress. Finished results are kept."""
    await _check(check_id, current_user, owned=True)
    active = _active.get(check_id)
    if active:
        active.stop.set()
    return {'stopping': active is not None}


# ---------------------------------------------------------------------------
# Review marks
# ---------------------------------------------------------------------------

class _ReviewRequest(BaseModel):
    reviewed: bool
    result_hash: Optional[str] = None


@router.put('/reviews/{claim_id}')
async def set_review(check_id: int, claim_id: str, req: _ReviewRequest, current_user: UserInfo = Depends(require_user)):
    """The caller's own mark on one result. It never changes the verdict."""
    await _check(check_id, current_user, owned=False)
    if not _CLAIM_ID.match(claim_id):
        raise HTTPException(status_code=400, detail='Unknown claim.')
    active = _active.get(check_id)
    run = json.loads(active.payload) if active and active.payload else _stored_run(check_id)
    claim = next((row for row in (run or {}).get('claims') or [] if row['id'] == claim_id), None)
    if claim is None:
        raise HTTPException(status_code=404, detail='This claim is not in the latest results.')
    if req.reviewed and req.result_hash and req.result_hash != claim.get('result_hash'):
        raise HTTPException(status_code=409, detail='This result has changed since you opened it. Read it again before marking it.')
    path = _folder(check_id) / 'reviews' / f'{_owner(current_user)}.json'
    with _files_lock:
        marks = _reviews(check_id, current_user)
        if req.reviewed:
            marks[claim_id] = {'result_hash': claim.get('result_hash'), 'at': utc_now(), 'by': _owner(current_user)}
        else:
            marks.pop(claim_id, None)
        _write(path, marks)
    mark = marks.get(claim_id)
    return {'claim_id': claim_id, 'review': {'at': mark['at'], 'current': True} if mark else None}


# ---------------------------------------------------------------------------
# Full texts supplied by the user
# ---------------------------------------------------------------------------

def _reference_or_404(check: Dict[str, Any], ref_id: str) -> Dict[str, Any]:
    if _REF_ID.match(ref_id):
        references = _references(check)
        for row in reference_rows(references):
            if row['ref_id'] == ref_id:
                return references[row['position']]
    raise HTTPException(status_code=404, detail='This reference is not in the check.')


@router.post('/references/{ref_id}/fulltext')
async def upload_fulltext(check_id: int, ref_id: str, file: UploadFile = File(...), confirmed: str = Form('false'),
                          current_user: UserInfo = Depends(require_user)):
    """Store a PDF as the text of one reference. It is used for this check only.

    When the title of the reference is not in the file, nothing is stored
    until the caller sends it again with ``confirmed``.
    """
    check = await _check(check_id, current_user, owned=True)
    reference = _reference_or_404(check, ref_id)
    if check_id in _active:
        raise HTTPException(status_code=409, detail='Wait until the citation check has finished, or stop it first.')
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    accept = confirmed.strip().lower() in ('1', 'true', 'yes')
    try:
        source = await asyncio.to_thread(source_from_upload, reference, data, confirmed=accept)
    except UploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if source.identity == 'mismatch':
        return {'stored': False, 'needs_confirmation': True,
                'detail': 'The title of this reference was not found in the file. Check that it is the right paper.'}
    folder = _folder(check_id)
    with _files_lock:
        (folder / 'uploads').mkdir(parents=True, exist_ok=True)
        (folder / 'uploads' / f'{ref_id}.pdf').write_bytes(data)
        uploads = _uploads_meta(check_id)
        uploads[ref_id] = {'filename': os.path.basename(file.filename or 'file.pdf')[:200], 'pages': source.pages, 'sha256': upload_sha(data),
                           'identity': source.identity, 'confirmed': accept, 'at': source.retrieved_at, 'text_sha256': source.sha256}
        _write(folder / 'uploads.json', uploads)
        _write(folder / 'uploads' / f'{ref_id}.json', upload_record(source))
    return {'stored': True, 'needs_confirmation': False, 'pages': source.pages}


@router.delete('/references/{ref_id}/fulltext')
async def remove_fulltext(check_id: int, ref_id: str, current_user: UserInfo = Depends(require_user)):
    """Remove a supplied file. Results based on it stay until the next run, and are reported in ``changed_uploads``."""
    await _check(check_id, current_user, owned=True)
    if not _REF_ID.match(ref_id):
        raise HTTPException(status_code=404, detail='This reference is not in the check.')
    if check_id in _active:
        raise HTTPException(status_code=409, detail='Wait until the citation check has finished, or stop it first.')
    with _files_lock:
        uploads = _uploads_meta(check_id)
        removed = uploads.pop(ref_id, None) is not None
        if removed:
            _write(_folder(check_id) / 'uploads.json', uploads)
        for suffix in ('pdf', 'json'):
            (_folder(check_id) / 'uploads' / f'{ref_id}.{suffix}').unlink(missing_ok=True)
    return {'removed': removed}
