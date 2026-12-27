"""Find full text for a list of papers and write the files with a manifest.

Used by the ``--find-full-text`` command and by the web UI, so both write the
same folder::

    <folder>/manifest.json      every paper: status, trace, files, licences
    <folder>/manifest.csv       one line per paper
    <folder>/papers/0001_<id>/  main file, supplements and fulltext.txt
"""

from __future__ import annotations

import csv
import json
import os
import re
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence

from refchecker.__version__ import __version__
from refchecker.retrieval import models as m
from refchecker.retrieval.cascade import FinderOptions, UploadedFile, find_full_text
from refchecker.retrieval.documents import KIND_EXTENSIONS
from refchecker.retrieval.fetch import utc_now
from refchecker.retrieval.models import FullTextResult

MANIFEST_VERSION = 1

LIMITS = (
    'Open-access copies only. Paywalls, logins and bot checks are not bypassed.',
    'A miss means that the sources tried had no open copy, not that none exists.',
    'Scanned pages have no text layer and are not read; there is no OCR.',
    'Free to read is not the same as an open licence; check the licence before reuse.',
)


def write_json(path: str, payload: Any) -> None:
    """Write JSON through a temporary file, so a stop never leaves half a file."""
    temporary = f'{path}.{uuid.uuid4().hex[:8]}.tmp'
    with open(temporary, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    os.replace(temporary, path)


def safe_name(text: str, limit: int = 60) -> str:
    return re.sub(r'[^A-Za-z0-9._-]+', '_', text or '').strip('._')[:limit] or 'file'


def spreadsheet_text(value: Any) -> Any:
    """Text that a spreadsheet would run as a formula, made inert with a leading quote."""
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def write_paper(folder: str, index: int, spec: str, result: FullTextResult) -> Dict[str, Any]:
    """Store one paper's files and return its manifest record."""
    ids = result.ids
    name = f'{index:04d}_{safe_name(ids.doi or ids.pmcid or ids.arxiv_id or ids.pmid or ids.title or spec)}'
    record = result.to_dict(include_document=False)
    record.update(index=index, requested=spec, folder='')
    if result.document is not None:
        directory = os.path.join(folder, 'papers', name)
        os.makedirs(directory, exist_ok=True)
        record['folder'] = f'papers/{name}'
        for number, info in enumerate(record['files']):
            extension = KIND_EXTENSIONS.get(info['kind'], '.bin')
            base, suffix = os.path.splitext(info['name'])
            # An arXiv id such as 2101.00001 has a dot but no extension.
            stem = safe_name(info['name'] if suffix[1:].isdigit() else base)
            stored = f'{stem}{extension}' if info['role'] == 'main' else f'supplement_{number:02d}_{stem}{extension}'
            with open(os.path.join(directory, stored), 'wb') as handle:
                handle.write(result.contents[info['file_id']])
            info['path'] = f"{record['folder']}/{stored}"
        with open(os.path.join(directory, 'fulltext.txt'), 'w', encoding='utf-8') as handle:
            handle.write(result.document.plain_text() + '\n')
        record['text_path'] = f"{record['folder']}/fulltext.txt"
    return record


def build_manifest(papers: Sequence[Dict[str, Any]], *, started: str, requested: int, supplements: bool,
                   finished: Optional[str] = None) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for paper in papers:
        counts[paper['status']] = counts.get(paper['status'], 0) + 1
    return {
        'manifest_version': MANIFEST_VERSION, 'app_version': __version__,
        'text_layer_version': m.TEXT_LAYER_VERSION, 'started_utc': started, 'finished_utc': finished,
        'supplements_requested': supplements, 'requested': requested, 'counts': counts,
        'limits': list(LIMITS), 'papers': list(papers),
    }


_CSV_COLUMNS = ('index', 'requested', 'status', 'message', 'title', 'doi', 'pmid', 'pmcid', 'arxiv_id', 'source', 'url',
                'version', 'version_note', 'license', 'pages', 'characters', 'supplements_read', 'supplements_listed',
                'notice', 'path')


def _csv_row(paper: Dict[str, Any]) -> List[Any]:
    main = next((item for item in paper['files'] if item['role'] == 'main'), {})
    ids = paper['ids']
    values = {
        'index': paper['index'], 'requested': paper['requested'], 'status': paper['status'], 'message': paper['message'],
        'title': ids['title'], 'doi': ids['doi'], 'pmid': ids['pmid'], 'pmcid': ids['pmcid'], 'arxiv_id': ids['arxiv_id'],
        'source': main.get('source', ''), 'url': main.get('url', ''), 'version': main.get('version', ''),
        'version_note': main.get('version_note', ''),
        'license': (main.get('license') or 'not stated') if main else '', 'pages': main.get('pages') or '',
        'characters': paper['total_chars'] or '',
        'supplements_read': sum(1 for item in paper['supplements'] if item['status'] == 'fetched'),
        'supplements_listed': len(paper['supplements']), 'notice': paper['notice'] if main else '',
        'path': main.get('path', ''),
    }
    return [spreadsheet_text(values[column]) for column in _CSV_COLUMNS]


def write_manifest(folder: str, manifest: Dict[str, Any]) -> None:
    write_json(os.path.join(folder, 'manifest.json'), manifest)
    temporary = os.path.join(folder, f'manifest.csv.{uuid.uuid4().hex[:8]}.tmp')
    with open(temporary, 'w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(_CSV_COLUMNS)
        for paper in manifest['papers']:
            writer.writerow(_csv_row(paper))
    os.replace(temporary, os.path.join(folder, 'manifest.csv'))


def find_many(specs: Sequence[str], folder: str, *, options: Optional[FinderOptions] = None,
              uploads: Optional[Dict[str, Sequence[UploadedFile]]] = None,
              progress: Optional[Callable[[Dict[str, Any]], None]] = None,
              should_stop: Optional[Callable[[], bool]] = None,
              finder: Callable[..., FullTextResult] = find_full_text) -> Dict[str, Any]:
    """Search papers one after another, writing the manifest after each one."""
    options = options or FinderOptions()
    stop = should_stop or (lambda: False)
    os.makedirs(folder, exist_ok=True)
    started = utc_now()
    papers: List[Dict[str, Any]] = []
    total = len(specs)

    def tell(**values: Any) -> None:
        if progress is not None:
            progress({'completed': len(papers), 'total': total, **values})

    for index, spec in enumerate(specs, start=1):
        if stop():
            result = FullTextResult(m.RESULT_CANCELLED, 'Stopped before this paper was searched.', m.PaperIds(spec=spec))
        else:
            tell(current=spec, step='')
            result = finder(spec, options=options, uploads=(uploads or {}).get(spec, ()), should_stop=stop,
                            on_step=lambda source, spec=spec: tell(current=spec, step=source))
        papers.append(write_paper(folder, index, spec, result))
        write_manifest(folder, build_manifest(papers, started=started, requested=total, supplements=options.supplements))
        tell(current=spec, step='', paper=papers[-1])
    manifest = build_manifest(papers, started=started, requested=total, supplements=options.supplements, finished=utc_now())
    write_manifest(folder, manifest)
    return manifest
