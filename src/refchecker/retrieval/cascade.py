"""The ordered open-access cascade for one paper.

Order: the user's own file, a link already held, arXiv, PubMed Central (XML,
then PDF), Europe PMC, Unpaywall, OpenAlex, bioRxiv/medRxiv, and the
publisher's PDF link when some source states the article is open access.
Every step appears in the trace, including those not needed.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote, urlsplit

from refchecker.retrieval import jats, models as m, sheets
from refchecker.retrieval.documents import add_data_file, build_main, detect_kind, source_file
from refchecker.retrieval.fetch import (
    MAX_PDF_BYTES, MAX_SUPPLEMENT_BYTES, MAX_XML_BYTES, Fetcher, FetchError, ResponseCache, public_url, sniff,
    utc_now, web_page_error,
)
from refchecker.retrieval.identify import MALFORMED, IdentifierConflict, NotIdentified, complete_ids, parse_spec, search_title
from refchecker.retrieval.models import Document, FullTextResult, PaperIds, SourceFile, StepTrace, Supplement

logger = logging.getLogger(__name__)

PMC_BUCKET = 'https://pmc-oa-opendata.s3.amazonaws.com/'
_PREPRINT_SUFFIX = re.compile(r'^10\.\d{4,9}/(?:\d{4}\.\d{2}\.\d{2}\.\d{6,8}|\d{6})$')
MAX_LOCATIONS = 4
MAX_SUPPLEMENTS = 40

STEP_LABELS = {
    'upload': 'Your file', 'held_link': 'Open-access link on record', 'identify': 'Identifier lookup',
    'arxiv': 'arXiv', 'pmc_xml': 'PubMed Central XML', 'pmc_pdf': 'PubMed Central PDF', 'europe_pmc': 'Europe PMC',
    'unpaywall': 'Unpaywall', 'openalex': 'OpenAlex', 'biorxiv': 'bioRxiv/medRxiv', 'publisher': 'Publisher',
}
STEP_ORDER = ('upload', 'held_link', 'arxiv', 'pmc_xml', 'pmc_pdf', 'europe_pmc', 'unpaywall', 'openalex',
              'biorxiv', 'publisher')


@dataclass
class UploadedFile:
    """A file the user supplied for a paper."""

    name: str
    data: bytes


@dataclass
class FinderOptions:
    contact_email: Optional[str] = None
    ncbi_api_key: Optional[str] = None
    supplements: bool = True
    budget_seconds: float = 180.0
    cache_dir: Optional[str] = None


@dataclass
class _Context:
    ids: PaperIds
    fetcher: Fetcher
    options: FinderOptions
    work: Optional[Dict[str, Any]] = None
    held_url: str = ''
    pmc: Dict[str, Any] = field(default_factory=dict)
    europe: Dict[str, Any] = field(default_factory=dict)
    open_access_stated: bool = False
    tried: set = field(default_factory=set)
    contents: Dict[str, bytes] = field(default_factory=dict)


class _Skip(Exception):
    """The step does not apply to this paper."""


_VERSIONS = {'publishedversion': 'published', 'acceptedversion': 'accepted', 'submittedversion': 'preprint'}


def _version(value: Any) -> str:
    return _VERSIONS.get(str(value or '').lower(), 'unknown')


def _version_note(ids: PaperIds, version: str, detail: str = '') -> str:
    parts = [detail] if detail else []
    if version == 'preprint' and ids.doi and not _is_preprint_doi(ids.doi):
        parts.append(f'Preprint of the article with DOI {ids.doi}; its values may differ from the published article')
    elif version == 'accepted':
        parts.append('Accepted manuscript; the published article may differ')
    return '. '.join(parts)


def _is_preprint_doi(doi: str) -> bool:
    return bool(_PREPRINT_SUFFIX.match(doi)) or doi.startswith('10.48550/')


def _download(context: _Context, url: str, *, source: str, max_bytes: int, accept: str, license_: str = '',
              version: str = 'unknown', detail: str = '', md5: str = '') -> Document:
    """Fetch one main file and turn it into a checked document."""
    context.tried.add(public_url(url))
    answer = context.fetcher.get(url, max_bytes=max_bytes, accept=accept)
    if answer.status != 200:
        raise FetchError(m.NO_RECORD, 'the file is not there', answer.status, answer.url)
    if md5 and hashlib.md5(answer.body, usedforsecurity=False).hexdigest() != md5:
        raise FetchError(m.UNAVAILABLE, 'the file does not match the checksum the source lists', answer.status, answer.url)
    if sniff(answer.body) == 'html':
        raise web_page_error(answer)
    info = source_file(answer.body, kind='', source=source, url=answer.url, license=license_,
                       license_source=source if license_ else '', version=version,
                       name=os.path.basename(urlsplit(answer.url).path)[:120])
    try:
        document = build_main(answer.body, context.ids, info)
    except FetchError as exc:
        exc.http_status, exc.url = answer.status, answer.url
        raise
    note = _version_note(context.ids, version, '; '.join(part for part in (detail, info.version_note) if part))
    info.version_note = note
    context.contents[info.file_id] = answer.body
    document._fetched = answer  # type: ignore[attr-defined]
    return document


# ---------------------------------------------------------------------------
# Steps. Each returns a Document, raises _Skip, or raises FetchError.
# ---------------------------------------------------------------------------

def _step_held_link(context: _Context) -> Document:
    if not context.held_url:
        raise _Skip('no link on record')
    return _download(context, context.held_url, source=STEP_LABELS['held_link'], max_bytes=MAX_PDF_BYTES,
                     accept='application/pdf')


def _step_arxiv(context: _Context) -> Document:
    if not context.ids.arxiv_id:
        raise _Skip('no arXiv ID for this paper')
    return _download(context, f'https://arxiv.org/pdf/{context.ids.arxiv_id}', source='arXiv', max_bytes=MAX_PDF_BYTES,
                     accept='application/pdf', version='preprint')


def _s3_url(value: str) -> Tuple[str, str]:
    """``(https url, md5)`` of an ``s3://pmc-oa-opendata/key?md5=...`` value."""
    match = re.match(r'^s3://pmc-oa-opendata/([^?]+)(?:\?md5=([0-9a-f]{32}))?', value or '')
    return (PMC_BUCKET + quote(match.group(1)), match.group(2) or '') if match else ('', '')


def _load_pmc(context: _Context) -> Dict[str, Any]:
    """Metadata of the best version in the PMC open-data bucket."""
    if context.pmc:
        return context.pmc
    pmcid = context.ids.pmcid
    listing = context.fetcher.get(PMC_BUCKET, {'list-type': '2', 'prefix': f'{pmcid}.', 'delimiter': '/'},
                                  accept='application/xml')
    try:
        root = ET.fromstring(listing.body)
    except ET.ParseError as exc:
        raise FetchError(m.UNAVAILABLE, 'the listing could not be read', listing.status, listing.url) from exc
    numbers = sorted({int(match.group(1)) for node in root.iter()
                      for match in [re.fullmatch(re.escape(pmcid) + r'\.(\d+)/', node.text or '')] if match}, reverse=True)
    if not numbers:
        raise FetchError(m.NO_RECORD, f'{pmcid} is not in the open-data set', listing.status, listing.url)
    records = []
    last = listing
    for number in numbers[:5]:
        answer = context.fetcher.get(f'{PMC_BUCKET}metadata/{pmcid}.{number}.json')
        last = answer
        if answer.status == 200:
            records.append(answer.json())
    if not records:
        raise FetchError(m.NO_RECORD, 'no metadata for this article', last.status, last.url)
    context.pmc = next((item for item in records if not item.get('is_manuscript')), records[0])
    if context.pmc.get('is_pmc_openaccess'):
        context.open_access_stated = True
    return context.pmc


def _pmc_file(context: _Context, key: str, max_bytes: int, accept: str) -> Document:
    if not context.ids.pmcid:
        raise _Skip('no PMCID for this paper')
    record = _load_pmc(context)
    url, md5 = _s3_url(record.get(key) or '')
    if not url:
        raise FetchError(m.NO_FULL_TEXT, 'the article is listed without this file')
    version = 'accepted' if record.get('is_manuscript') else 'published'
    document = _download(context, url, source='PubMed Central', max_bytes=max_bytes, accept=accept, md5=md5,
                         license_=str(record.get('license_code') or ''), version=version,
                         detail=f"PMC version {record.get('version')}" if record.get('version') else '')
    if record.get('is_retracted'):
        document.notices.append('PubMed Central marks this article as retracted')
    return document


def _step_pmc_xml(context: _Context) -> Document:
    return _pmc_file(context, 'xml_url', MAX_XML_BYTES, 'application/xml')


def _step_pmc_pdf(context: _Context) -> Document:
    return _pmc_file(context, 'pdf_url', MAX_PDF_BYTES, 'application/pdf')


def _step_europe_pmc(context: _Context) -> Document:
    ids = context.ids
    if ids.pmcid:
        query = f'PMCID:{ids.pmcid}'
    elif ids.doi:
        query = f'DOI:"{ids.doi}"'
    elif ids.pmid:
        query = f'EXT_ID:{ids.pmid} AND SRC:MED'
    else:
        raise _Skip('no DOI, PMID or PMCID for this paper')
    base = 'https://www.ebi.ac.uk/europepmc/webservices/rest/'
    answer = context.fetcher.get(base + 'search', {'query': query, 'resultType': 'core', 'format': 'json', 'pageSize': 1})
    results = (answer.json().get('resultList') or {}).get('result') or []
    if not results:
        raise FetchError(m.NO_RECORD, '', answer.status, answer.url)
    record = context.europe = results[0]
    if record.get('isOpenAccess') != 'Y':
        raise FetchError(m.NOT_OPEN_ACCESS, '', answer.status, answer.url)
    context.open_access_stated = True
    license_ = str(record.get('license') or '')
    version = 'preprint' if record.get('source') == 'PPR' else 'accepted' if record.get('authMan') == 'Y' else 'published'
    error: Optional[FetchError] = None
    attempts: List[Tuple[str, int, str]] = []
    identifier = record.get('pmcid') or (record.get('id') if record.get('source') == 'PPR' else '')
    if identifier:
        attempts.append((f'{base}{quote(str(identifier))}/fullTextXML', MAX_XML_BYTES, 'application/xml'))
    for link in ((record.get('fullTextUrlList') or {}).get('fullTextUrl') or []):
        if link.get('availabilityCode') == 'OA' and link.get('documentStyle') == 'pdf' and link.get('url'):
            attempts.append((link['url'], MAX_PDF_BYTES, 'application/pdf'))
    for url, limit, accept in attempts[:MAX_LOCATIONS]:
        if public_url(url) in context.tried:
            continue
        try:
            return _download(context, url, source='Europe PMC', max_bytes=limit, accept=accept, license_=license_,
                             version=version)
        except FetchError as exc:
            error = _worse(error, exc)
    raise error or FetchError(m.NO_FULL_TEXT, 'open access, but no file is offered', answer.status, answer.url)


def _worse(current: Optional[FetchError], new: FetchError) -> FetchError:
    """Keep the error that leaves the question open, so a miss is not overstated."""
    if new.status == m.CANCELLED:
        raise new
    if current is None or (new.status in m.NO_ANSWER and current.status not in m.NO_ANSWER):
        return new
    return current


def _try_locations(context: _Context, locations: Iterable[Dict[str, Any]], source: str) -> Document:
    """Try up to four distinct open-access PDF links a directory lists."""
    error: Optional[FetchError] = None
    count = 0
    for location in locations:
        url = str(location.get('url') or '')
        if not url or public_url(url) in context.tried or count >= MAX_LOCATIONS:
            continue
        count += 1
        try:
            return _download(context, url, source=source, max_bytes=MAX_PDF_BYTES, accept='application/pdf',
                             license_=str(location.get('license') or ''), version=_version(location.get('version')))
        except FetchError as exc:
            error = _worse(error, exc)
    if error is not None:
        if count > 1:
            error.reason = f'{count} open-access links tried' + (f'; {error.reason}' if error.reason else '')
        raise error
    raise FetchError(m.NO_FULL_TEXT, 'open access, but no PDF link that was not already tried')


def _step_unpaywall(context: _Context) -> Document:
    if not context.ids.doi:
        raise _Skip('no DOI for this paper')
    email = context.options.contact_email
    if not email:
        raise _Skip('no contact e-mail set')
    answer = context.fetcher.get(f'https://api.unpaywall.org/v2/{quote(context.ids.doi, safe="/")}', {'email': email})
    if answer.status == 422:
        raise FetchError(m.UNAVAILABLE, 'Unpaywall did not accept the contact e-mail or DOI', 422, answer.url)
    if answer.status != 200:
        raise FetchError(m.NO_RECORD, '', answer.status, answer.url)
    record = answer.json()
    if not record.get('is_oa'):
        raise FetchError(m.NOT_OPEN_ACCESS, '', answer.status, answer.url)
    context.open_access_stated = True
    listed = [record.get('best_oa_location')] + list(record.get('oa_locations') or [])
    return _try_locations(context, [
        {'url': item.get('url_for_pdf'), 'license': item.get('license'), 'version': item.get('version')}
        for item in listed if isinstance(item, dict)], 'Unpaywall')


def _step_openalex(context: _Context) -> Document:
    if not context.ids.has_identifier():
        raise _Skip('no identifier for this paper')
    if context.work is None:
        from refchecker.retrieval.identify import openalex_work
        context.work = openalex_work(context.fetcher, context.ids)
    work = context.work
    asked = 'https://api.openalex.org/works/' + (str((work or {}).get('id') or '').rsplit('/', 1)[-1] or f'doi:{context.ids.doi}')
    if not work:
        raise FetchError(m.NO_RECORD, url=asked)
    listed = [work.get('best_oa_location')] + [item for item in work.get('locations') or [] if item and item.get('is_oa')]
    if not (work.get('open_access') or {}).get('is_oa'):
        raise FetchError(m.NOT_OPEN_ACCESS, url=asked)
    listed_doi = re.sub(r'^https?://doi\.org/', '', str(work.get('doi') or ''), flags=re.I).lower()
    if context.ids.doi and listed_doi and listed_doi != context.ids.doi:
        # The record is of another version of the work: use only copies of the one asked for.
        listed = [item for item in listed if item and context.ids.doi in
                  f"{item.get('landing_page_url')} {item.get('pdf_url')}".lower()]
    context.open_access_stated = True
    return _try_locations(context, [
        {'url': item.get('pdf_url'), 'license': item.get('license'), 'version': item.get('version')}
        for item in listed if isinstance(item, dict)], 'OpenAlex')


def _step_biorxiv(context: _Context) -> Document:
    ids = context.ids
    venue = ids.venue.lower()
    if not ids.doi or not (_PREPRINT_SUFFIX.match(ids.doi) or 'biorxiv' in venue or 'medrxiv' in venue):
        raise _Skip('not a bioRxiv or medRxiv DOI')
    servers = ('medrxiv', 'biorxiv') if 'medrxiv' in venue else ('biorxiv', 'medrxiv')
    answer = None
    versions: List[Dict[str, Any]] = []
    for server in servers:
        answer = context.fetcher.get(f'https://api.biorxiv.org/details/{server}/{quote(ids.doi, safe="/")}/na/json')
        versions = answer.json().get('collection') or [] if answer.status == 200 else []
        if versions:
            break
    if not versions:
        raise FetchError(m.NO_RECORD, '', answer.status if answer else None, answer.url if answer else '')
    context.open_access_stated = True
    newest = max(versions, key=lambda item: int(item.get('version') or 0))
    number = newest.get('version')
    ids.title = ids.title or str(newest.get('title') or '')
    error: Optional[FetchError] = None
    attempts = [(str(newest.get('jatsxml') or ''), MAX_XML_BYTES, 'application/xml'),
                (f'https://www.{server}.org/content/{ids.doi}v{number}.full.pdf', MAX_PDF_BYTES, 'application/pdf')]
    for url, limit, accept in attempts:
        if not url or public_url(url) in context.tried:
            continue
        try:
            return _download(context, url, source='medRxiv' if server == 'medrxiv' else 'bioRxiv', max_bytes=limit,
                             accept=accept, license_=str(newest.get('license') or ''), version='preprint',
                             detail=f'version {number}')
        except FetchError as exc:
            error = _worse(error, exc)
    raise error or FetchError(m.NO_FULL_TEXT)


def _step_publisher(context: _Context) -> Document:
    if not context.ids.doi:
        raise _Skip('no DOI for this paper')
    if not context.open_access_stated:
        raise _Skip('no source states that this article is open access')
    answer = context.fetcher.get(f'https://api.crossref.org/works/{quote(context.ids.doi, safe="/")}')
    if answer.status != 200:
        raise FetchError(m.NO_RECORD, '', answer.status, answer.url)
    message = answer.json().get('message') or {}
    licenses = [str(item.get('URL') or '') for item in message.get('license') or [] if item.get('content-version') == 'vor']
    links = []
    for link in message.get('link') or []:
        url = str(link.get('URL') or '')
        if link.get('content-type') == 'application/pdf' or urlsplit(url).path.lower().endswith('.pdf'):
            version = {'vor': 'publishedVersion', 'am': 'acceptedVersion'}.get(str(link.get('content-version')), '')
            links.append({'url': url, 'version': version, 'license': licenses[0] if licenses else ''})
    if not links:
        raise FetchError(m.NO_FULL_TEXT, 'the publisher registers no PDF link', answer.status, answer.url)
    return _try_locations(context, links, 'Publisher')


_STEPS: Dict[str, Callable[[_Context], Document]] = {
    'held_link': _step_held_link, 'arxiv': _step_arxiv, 'pmc_xml': _step_pmc_xml, 'pmc_pdf': _step_pmc_pdf,
    'europe_pmc': _step_europe_pmc, 'unpaywall': _step_unpaywall, 'openalex': _step_openalex,
    'biorxiv': _step_biorxiv, 'publisher': _step_publisher,
}


# ---------------------------------------------------------------------------
# Supplements
# ---------------------------------------------------------------------------

_SUPPLEMENT_KINDS = ('.xlsx', '.csv', '.tsv', '.pdf')


def _attach(document: Document, contents: Dict[str, bytes], name: str, data: bytes, *, url: str, source: str,
            license_: str, prefix: str) -> SourceFile:
    kind = detect_kind(name, data)
    info = source_file(data, kind=kind, role='supplement', name=os.path.basename(name)[:120], url=url, source=source,
                       license=license_, license_source=source if license_ else '')
    add_data_file(document, data, info, prefix)
    contents[info.file_id] = data
    return info


def _fetch_supplements(context: _Context, document: Document) -> None:
    """Fetch the supplementary files the article XML lists, where openly available."""
    main = document.main_file()
    if main is None or main.kind != 'jats':
        if context.pmc.get('media_urls'):
            document.warnings.append('Supplementary files are only read when the article XML is available')
        return
    article = jats.parse_xml(context.contents[main.file_id])
    listed = jats.supplement_names(article)
    media = {}
    for value in context.pmc.get('media_urls') or []:
        url, md5 = _s3_url(str(value))
        if url:
            media[os.path.basename(urlsplit(url).path).lower()] = (url, md5)
    archive = None
    archive_error = ''
    archive_asked = False
    for number, item in enumerate(listed, start=1):
        name = item['name']
        base = os.path.basename(urlsplit(name).path) or name
        extension = os.path.splitext(base.lower())[1]
        entry = Supplement(name=base, status='failed', label=item['label'])
        document.supplements.append(entry)
        if not context.options.supplements:
            entry.status, entry.reason = 'not_requested', 'supplementary files were switched off'
            continue
        if number > MAX_SUPPLEMENTS:
            entry.reason = f'only the first {MAX_SUPPLEMENTS} supplementary files are read'
            continue
        if extension not in _SUPPLEMENT_KINDS:
            entry.status = 'unsupported_type'
            entry.reason = f'{extension or "this type of"} file is not read'
            continue
        url, md5 = media.get(base.lower(), ('', ''))
        if not url and name.lower().startswith(('http://', 'https://')):
            url = name
        try:
            if url:
                entry.url = public_url(url)
                answer = context.fetcher.get(url, max_bytes=MAX_SUPPLEMENT_BYTES, accept='*/*')
                if answer.status != 200:
                    raise FetchError(m.NO_RECORD, 'the file is not there', answer.status)
                if sniff(answer.body) == 'html':
                    raise web_page_error(answer)
                if md5 and hashlib.md5(answer.body, usedforsecurity=False).hexdigest() != md5:
                    raise FetchError(m.UNAVAILABLE, 'the file does not match its checksum')
                data, source = answer.body, main.source
            else:
                if not archive_asked:
                    archive_asked = True
                    archive, archive_error = _europe_pmc_archive(context)
                if archive is None:
                    entry.status, entry.reason = 'not_open', archive_error or 'no open link to this file'
                    continue
                data = _archive_member(archive, base)
                source = 'Europe PMC'
                if data is None:
                    entry.status, entry.reason = 'not_open', 'no open link to this file'
                    continue
            info = _attach(document, context.contents, base, data, url=entry.url, source=source,
                           license_=main.license, prefix=f'F{number}.')
        except FetchError as exc:
            if exc.status == m.CANCELLED:
                raise
            entry.status = 'too_large' if exc.status == m.TOO_LARGE else 'failed'
            entry.reason = m.describe_step(StepTrace('', '', exc.status, exc.reason, http_status=exc.http_status))
        except ValueError as exc:
            entry.status = 'unsupported_type'
            entry.reason = str(exc)
        except Exception as exc:  # a malformed supplement must not cost the article
            logger.exception('full-text finder: a supplementary file could not be read')
            entry.reason = f'the file could not be read ({type(exc).__name__})'
        else:
            entry.status, entry.file_id = 'fetched', info.file_id
    if archive is not None:
        archive.close()
    unread = [item for item in document.supplements if item.status != 'fetched']
    if unread:
        document.warnings.append(f'{len(unread)} of {len(document.supplements)} supplementary files were not read')


def _europe_pmc_archive(context: _Context) -> Tuple[Any, str]:
    """The article's supplement archive at Europe PMC, checked before it is opened."""
    pmcid = context.ids.pmcid
    if not pmcid or context.europe.get('isOpenAccess', 'Y') != 'Y' or not context.open_access_stated:
        return None, ''
    try:
        answer = context.fetcher.get(
            f'https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/supplementaryFiles',
            max_bytes=MAX_SUPPLEMENT_BYTES, accept='application/zip', step_seconds=40.0)
        if answer.status != 200 or sniff(answer.body) != 'zip':
            return None, ''
        return sheets.check_zip(answer.body, max_members=200), ''
    except FetchError as exc:
        if exc.status == m.CANCELLED:
            raise
        return None, 'the supplement archive could not be fetched: ' + m.describe_step(
            StepTrace('', '', exc.status, exc.reason, http_status=exc.http_status))
    except sheets.UnsupportedSheet as exc:
        return None, str(exc)


def _archive_member(archive: Any, name: str) -> Optional[bytes]:
    for info in archive.infolist():
        path = info.filename.replace('\\', '/')
        if path.startswith('/') or '..' in path.split('/') or re.match(r'^[A-Za-z]:', path) or info.is_dir():
            continue
        if os.path.basename(path).lower() == name.lower():
            if info.file_size > MAX_SUPPLEMENT_BYTES:
                raise FetchError(m.TOO_LARGE)
            with archive.open(info) as handle:
                data = handle.read(MAX_SUPPLEMENT_BYTES + 1)
            if len(data) > MAX_SUPPLEMENT_BYTES:
                raise FetchError(m.TOO_LARGE)
            return data
    return None


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def _from_uploads(ids: PaperIds, uploads: Sequence[UploadedFile], trace: List[StepTrace],
                  contents: Dict[str, bytes]) -> Tuple[Optional[Document], List[Tuple[SourceFile, bytes]]]:
    """Use the user's files: the first PDF or XML is the paper, the rest are data files."""
    document: Optional[Document] = None
    extra: List[Tuple[SourceFile, bytes]] = []
    for upload in uploads:
        name = os.path.basename(upload.name) or 'file'
        step = StepTrace('upload', STEP_LABELS['upload'], m.FOUND, name, bytes=len(upload.data), time_utc=utc_now())
        trace.append(step)
        try:
            kind = detect_kind(name, upload.data)
            info = source_file(upload.data, kind=kind, name=name[:120], source='Supplied by the user',
                               identity_check='user_supplied')
            if document is None and kind in ('pdf', 'jats'):
                document = build_main(upload.data, ids, info, uploaded=True)
                contents[info.file_id] = upload.data
            else:
                info.role = 'supplement'
                extra.append((info, upload.data))
        except FetchError as exc:
            step.status, step.reason = exc.status, f'{name}: {exc.reason}' if exc.reason else name
        except ValueError as exc:
            step.status, step.reason = m.WRONG_TYPE, f'{name}: {exc}'
    return document, extra


def _add_uploads(document: Document, extra: List[Tuple[SourceFile, bytes]], contents: Dict[str, bytes]) -> None:
    for number, (info, data) in enumerate(extra, start=1):
        try:
            add_data_file(document, data, info, f'U{number}.')
        except ValueError as exc:
            document.warnings.append(f'{info.name} could not be read: {exc}')
            document.supplements.append(Supplement(name=info.name, status='failed', reason=str(exc)))
        else:
            contents[info.file_id] = data
            document.supplements.append(Supplement(name=info.name, status='fetched', file_id=info.file_id,
                                                   reason='supplied by the user'))


def find_full_text(spec: Union[str, PaperIds], *, uploads: Sequence[UploadedFile] = (),
                   options: Optional[FinderOptions] = None, fetcher: Optional[Fetcher] = None,
                   held_url: str = '', on_step: Optional[Callable[[str], None]] = None,
                   should_stop: Optional[Callable[[], bool]] = None) -> FullTextResult:
    """Find the open-access full text of one paper. Never raises for a paper that cannot be found."""
    options = options or FinderOptions()
    notify = on_step or (lambda _source: None)
    trace: List[StepTrace] = []
    own_fetcher = fetcher is None
    if fetcher is None:
        fetcher = Fetcher(cache=ResponseCache(options.cache_dir) if options.cache_dir else None,
                          budget_seconds=options.budget_seconds, contact_email=options.contact_email,
                          ncbi_api_key=options.ncbi_api_key, should_stop=should_stop)
    try:
        if isinstance(spec, PaperIds):
            ids = spec
        elif not (spec or '').strip() and uploads:
            ids = PaperIds(spec=os.path.basename(uploads[0].name))
        else:
            try:
                ids = parse_spec(spec)
            except NotIdentified as exc:
                return FullTextResult(m.RESULT_INVALID, f'Not searched: {exc}.', PaperIds(spec=str(spec)), trace=trace)
        return _find(ids, uploads, options, fetcher, held_url, notify, trace)
    except FetchError as exc:
        if exc.status != m.CANCELLED:
            raise
        return FullTextResult(m.RESULT_CANCELLED, 'Stopped before this paper was finished.', ids, trace=trace)
    finally:
        if own_fetcher:
            fetcher.close()


def _find(ids: PaperIds, uploads: Sequence[UploadedFile], options: FinderOptions, fetcher: Fetcher, held_url: str,
          notify: Callable[[str], None], trace: List[StepTrace]) -> FullTextResult:
    contents: Dict[str, bytes] = {}
    document, extra = _from_uploads(ids, uploads, trace, contents)
    if document is None and extra and not (ids.has_identifier() or ids.title):
        # Only data files were supplied: they are the source.
        document = Document(ids=ids, extraction_method='data files')
    if document is None and uploads and not (ids.has_identifier() or ids.title or extra):
        return FullTextResult(m.RESULT_INVALID, f'The uploaded file could not be used. {m.describe_step(trace[-1])}.', ids, trace=trace)
    if document is not None:
        _add_uploads(document, extra, contents)
        if not document.blocks:
            why = ''.join(f' {warning}.' for warning in document.warnings[:3])
            return FullTextResult(m.RESULT_NOT_FOUND, f'The uploaded files have no readable content.{why}', ids, trace=trace)
        ids.title = ids.title or (os.path.splitext(os.path.basename(uploads[0].name))[0] if uploads else '')
        _finish_trace(trace, 'upload')
        return _found(ids, document, trace, contents, None)

    if not ids.has_identifier():
        notify('Crossref and OpenAlex')
        match, candidates, unanswered = search_title(fetcher, ids)
        if match is None:
            trace.append(StepTrace(
                'identify', 'Title search',
                m.UNCONFIRMED if candidates else m.UNAVAILABLE if unanswered else m.NO_RECORD,
                f'{len(candidates)} {"work has" if len(candidates) == 1 else "works have"} a similar title, but the first author and '
                'year are not known to agree' if candidates else 'no single work has this title and the same first author or year',
                time_utc=utc_now()))
            if candidates:
                return FullTextResult(
                    m.RESULT_NEEDS_CONFIRMATION, 'Candidates found, not confirmed. Choose the right paper, or add the '
                    'first author or year: title | author | year.', ids, trace=trace, candidates=candidates)
            if unanswered:
                return FullTextResult(m.RESULT_COULD_NOT_CHECK, 'Could not check: the title search did not answer.',
                                      ids, trace=trace)
            return FullTextResult(m.RESULT_NOT_FOUND, 'No work with this title was found by the sources tried.', ids, trace=trace)
        ids.doi, ids.pmid = match['doi'], match['pmid']
        ids.resolved_by = f"title and first author or year, {match['source']}"
        trace.append(StepTrace('identify', 'Title search', m.FOUND, f"matched to {match['spec']}", time_utc=utc_now()))

    notify(STEP_LABELS['identify'])
    try:
        work, problems = complete_ids(fetcher, ids)
    except IdentifierConflict as exc:
        trace.append(StepTrace('identify', STEP_LABELS['identify'], m.ID_CONFLICT, str(exc), time_utc=utc_now()))
        return FullTextResult(m.RESULT_CONFLICT, f'Identifiers do not agree: {exc}', ids, trace=trace)
    for problem in problems:
        trace.append(StepTrace('identify', STEP_LABELS['identify'], m.UNAVAILABLE, problem, time_utc=utc_now()))

    context = _Context(ids=ids, fetcher=fetcher, options=options, work=work, held_url=held_url, contents=contents)
    trace.append(StepTrace('upload', STEP_LABELS['upload'], m.SKIPPED, 'no file supplied'))
    for step in STEP_ORDER[1:]:
        entry = StepTrace(step, STEP_LABELS[step], m.FOUND, time_utc=utc_now())
        if step == 'held_link' and not held_url:
            continue
        trace.append(entry)
        notify(STEP_LABELS[step])
        before = fetcher.seconds_left
        try:
            document = _STEPS[step](context)
        except _Skip as exc:
            entry.status, entry.reason, entry.time_utc = m.SKIPPED, str(exc), ''
            continue
        except FetchError as exc:
            entry.status, entry.reason, entry.http_status = exc.status, exc.reason, exc.http_status
            entry.url = exc.url
            entry.seconds = round(max(0.0, before - fetcher.seconds_left), 2)
            if exc.status == m.CANCELLED:
                raise
            continue
        except MALFORMED:
            logger.warning('full-text finder: %s gave an answer in an unexpected form', STEP_LABELS[step], exc_info=True)
            entry.status, entry.reason = m.UNAVAILABLE, 'the source returned data in an unexpected form'
            continue
        answer = document._fetched  # type: ignore[attr-defined]
        del document._fetched  # type: ignore[attr-defined]
        entry.url, entry.http_status, entry.bytes = answer.url, answer.status, len(answer.body)
        entry.cached, entry.seconds = answer.cached, round(max(0.0, before - fetcher.seconds_left), 2)
        break
    if document is None:
        return _not_found(ids, trace)
    _finish_trace(trace, trace[-1].step)
    notify('supplementary files')
    _fetch_supplements(context, document)
    _add_uploads(document, extra, contents)
    return _found(ids, document, trace, contents, work)


def _finish_trace(trace: List[StepTrace], reached: str) -> None:
    """List the steps that were not needed."""
    for step in STEP_ORDER[STEP_ORDER.index(reached) + 1:]:
        if step != 'held_link':
            trace.append(StepTrace(step, STEP_LABELS[step], m.SKIPPED, 'found in an earlier step'))


def _found(ids: PaperIds, document: Document, trace: List[StepTrace], contents: Dict[str, bytes],
           work: Optional[Dict[str, Any]]) -> FullTextResult:
    if work and work.get('is_retracted'):
        document.notices.append('OpenAlex marks this article as retracted')
    main = document.main_file()
    where = main.source if main else ''
    used = {item.file_id for item in document.files}
    return FullTextResult(
        m.RESULT_FOUND, f'Full text found: {where}.' if where else 'Full text found.', ids, document, trace,
        notice='; '.join(document.notices) or m.NO_NOTICE, contents={key: contents[key] for key in contents if key in used})


def _not_found(ids: PaperIds, trace: List[StepTrace]) -> FullTextResult:
    asked = [step for step in trace if step.status != m.SKIPPED and step.step not in ('identify', 'upload')]
    silent = [step for step in trace if step.status in m.NO_ANSWER]
    if silent:
        names = list(dict.fromkeys(step.source for step in silent))
        return FullTextResult(
            m.RESULT_COULD_NOT_CHECK,
            f'Could not check: {len(names)} {"source" if len(names) == 1 else "sources"} did not give an answer '
            f'({", ".join(names)}). An open copy may exist.', ids, trace=trace)
    if not asked:
        return FullTextResult(m.RESULT_NOT_FOUND, 'No source could be asked for this paper; see the steps.', ids, trace=trace)
    if all(step.status == m.NO_RECORD and not step.reason for step in asked):
        return FullTextResult(m.RESULT_NOT_FOUND, f'No record of this identifier in the sources tried ({len(asked)}). '
                              'Check it for typing errors.', ids, trace=trace)
    return FullTextResult(
        m.RESULT_NOT_FOUND, f'No open copy found by the sources tried ({len(asked)}).', ids, trace=trace)
