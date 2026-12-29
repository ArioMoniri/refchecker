"""Safe, throttled HTTP for the full-text finder.

* Only http(s). The host is resolved and every address must be public, before
  the first request and again for each redirect. Without a proxy the check runs
  a second time on the address the socket connects to, so a name that changes
  between the check and the connection is refused. With an HTTP(S) proxy the
  proxy opens the connection and that second check is not possible.
* Bodies are streamed with a byte cap and a time cap.
* The tool identifies itself. A 401, 402, 403 or a bot check is reported after
  one attempt; only 429, 5xx, timeouts and network errors are retried.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from refchecker.retrieval import models as m
from refchecker.utils.http_throttle import HOST_THROTTLE, retry_delay

USER_AGENT = 'RefChecker (https://github.com/markrussinovich/refchecker)'
MAX_REDIRECTS = 5
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 30.0
MAX_ATTEMPTS = 3
MAX_METADATA_BYTES = 10 * 1024 * 1024
MAX_PDF_BYTES = 60 * 1024 * 1024
MAX_XML_BYTES = 30 * 1024 * 1024
MAX_SUPPLEMENT_BYTES = 50 * 1024 * 1024
MAX_PAPER_BYTES = 200 * 1024 * 1024
CACHE_TTL_SECONDS = 7 * 24 * 3600
CACHE_MAX_BYTES = 1024 * 1024 * 1024

#: Seconds between requests to one host.
_INTERVALS = {
    'arxiv.org': 3.0, 'export.arxiv.org': 3.0,
    'eutils.ncbi.nlm.nih.gov': 0.34, 'pmc.ncbi.nlm.nih.gov': 0.34,
    'api.openalex.org': 0.11, 'api.crossref.org': 0.2, 'api.unpaywall.org': 0.2,
    'www.ebi.ac.uk': 0.2, 'api.biorxiv.org': 0.5,
    'pmc-oa-opendata.s3.amazonaws.com': 0.2,
}
_DEFAULT_INTERVAL = 1.0
_PORTS = frozenset({None, 80, 443, 8080, 8443})
_PRIVATE_PARAMS = frozenset({'email', 'mailto', 'api_key', 'tool', 'key', 'token'})

_BOT_MARKERS = re.compile(
    r'captcha|cf-challenge|cf_chl_|challenge-platform|just a moment|are you a robot|not a robot|'
    r'verify (?:that )?you are (?:a )?human|enable javascript and cookies', re.IGNORECASE)
_ACCESS_MARKERS = re.compile(
    r'purchase (?:access|article|pdf)|buy (?:this )?article|get access|log ?in to (?:your|access|continue)|'
    r'sign in to (?:your|access|continue)|institutional (?:login|access)|subscribe to (?:read|access|view)',
    re.IGNORECASE)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def public_url(url: str) -> str:
    """*url* without contact details, keys or signatures, for traces and manifests."""
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if key.lower() not in _PRIVATE_PARAMS and not key.lower().startswith('x-amz-')]
    host = parts.hostname or ''
    if parts.port:
        host = f'{host}:{parts.port}'
    return urlunsplit((parts.scheme, host, parts.path, urlencode(query), ''))


def _without_own_details(url: str) -> str:
    """*url* without the contact address, tool name and keys that :meth:`Fetcher._prepare` adds."""
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if host in ('api.crossref.org', 'api.openalex.org', 'api.unpaywall.org') or host.endswith('ncbi.nlm.nih.gov'):
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                 if key not in ('mailto', 'email', 'tool', 'api_key')]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ''))


class FetchError(Exception):
    """A request that gave no usable answer. ``status`` is a trace status."""

    def __init__(self, status: str, reason: str = '', http_status: Optional[int] = None, url: str = '') -> None:
        super().__init__(reason or status)
        self.status = status
        self.reason = reason
        self.http_status = http_status
        self.url = url


@dataclass
class Fetched:
    url: str
    status: int
    body: bytes
    headers: Dict[str, str] = field(default_factory=dict)
    cached: bool = False
    seconds: float = 0.0

    def json(self) -> Dict[str, Any]:
        """The JSON object in the answer. Every source answers with one; anything else is no usable answer."""
        try:
            data = json.loads(self.body.decode('utf-8', errors='replace'))
        except (ValueError, RecursionError) as exc:
            raise FetchError(m.UNAVAILABLE, 'the source returned data that is not JSON', self.status, self.url) from exc
        if not isinstance(data, dict):
            raise FetchError(m.UNAVAILABLE, 'the source returned data in an unexpected form', self.status, self.url)
        return data


class ResponseCache:
    """On-disk cache of successful answers and of 404s. Failures are never stored."""

    def __init__(self, directory: str, ttl: float = CACHE_TTL_SECONDS, max_bytes: int = CACHE_MAX_BYTES) -> None:
        self.directory = directory
        self.ttl = ttl
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        os.makedirs(directory, exist_ok=True)

    def _paths(self, url: str) -> tuple:
        # Keyed by the address without the details this tool adds itself. Every other
        # parameter names a different file, also one called "key" or "token".
        key = hashlib.sha256(_without_own_details(url).encode('utf-8')).hexdigest()
        base = os.path.join(self.directory, key)
        return base + '.json', base + '.body'

    def get(self, url: str) -> Optional[Fetched]:
        meta_path, body_path = self._paths(url)
        try:
            with open(meta_path, 'r', encoding='utf-8') as handle:
                meta = json.load(handle)
            if time.time() - float(meta['time']) > self.ttl:
                return None
            with open(body_path, 'rb') as handle:
                body = handle.read()
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if hashlib.sha256(body).hexdigest() != meta.get('sha256'):
            return None
        return Fetched(url=meta.get('url') or public_url(url), status=int(meta['status']), body=body,
                       headers=meta.get('headers') or {}, cached=True)

    def put(self, url: str, answer: Fetched) -> None:
        meta_path, body_path = self._paths(url)
        meta = {'time': time.time(), 'status': answer.status, 'url': public_url(answer.url),
                'headers': answer.headers, 'sha256': hashlib.sha256(answer.body).hexdigest()}
        try:
            with self._lock:
                for path, data in ((body_path, answer.body), (meta_path, json.dumps(meta).encode('utf-8'))):
                    temporary = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
                    with open(temporary, 'wb') as handle:
                        handle.write(data)
                    os.replace(temporary, path)
                self._prune()
        except OSError:
            return

    def _prune(self) -> None:
        entries = []
        total = 0
        for entry in os.scandir(self.directory):
            info = entry.stat()
            total += info.st_size
            entries.append((info.st_mtime, info.st_size, entry.path))
        for _mtime, size, path in sorted(entries):
            if total <= self.max_bytes:
                return
            os.unlink(path)
            total -= size


def _pinned_session() -> Any:
    import requests

    return pin_session(requests.Session())


def pin_session(session: Any) -> Any:
    """Make the sockets of a requests session connect only to public addresses."""
    import socket

    from requests.adapters import HTTPAdapter
    from urllib3.connection import HTTPConnection, HTTPSConnection
    from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
    from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

    from refchecker.utils.url_utils import _ensure_public_ip

    def connect(connection: Any) -> Any:
        host = connection.host.strip('[]')
        timeout = connection.timeout if isinstance(connection.timeout, (int, float)) else CONNECT_TIMEOUT
        try:
            infos = socket.getaddrinfo(host, connection.port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise NewConnectionError(connection, f'could not resolve {host}') from exc
        for info in infos:
            try:
                _ensure_public_ip(info[4][0])
            except ValueError as exc:
                raise FetchError(m.ADDRESS_NOT_ALLOWED, 'the host resolves to a non-public address') from exc
        last: Optional[Exception] = None
        for family, kind, proto, _name, address in infos:
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(timeout)
                sock.connect(address)
                return sock
            except OSError as exc:
                sock.close()
                last = exc
        if isinstance(last, TimeoutError):
            raise ConnectTimeoutError(connection, f'connection to {host} timed out') from last
        raise NewConnectionError(connection, f'could not connect to {host}') from last

    class PinnedHTTPConnection(HTTPConnection):
        def _new_conn(self) -> Any:
            return connect(self)

    class PinnedHTTPSConnection(HTTPSConnection):
        def _new_conn(self) -> Any:
            return connect(self)

    class PinnedHTTPPool(HTTPConnectionPool):
        ConnectionCls = PinnedHTTPConnection

    class PinnedHTTPSPool(HTTPSConnectionPool):
        ConnectionCls = PinnedHTTPSConnection

    class PinnedAdapter(HTTPAdapter):
        def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
            super().init_poolmanager(*args, **kwargs)
            self.poolmanager.pool_classes_by_scheme = {'http': PinnedHTTPPool, 'https': PinnedHTTPSPool}

    session.mount('http://', PinnedAdapter(max_retries=0))
    session.mount('https://', PinnedAdapter(max_retries=0))
    return session


class Fetcher:
    """Requests for one paper: one time budget, one byte budget, one session.

    ``session`` and ``validate`` are injectable so tests run without a network.
    """

    def __init__(self, *, session: Any = None, cache: Optional[ResponseCache] = None,
                 budget_seconds: float = 180.0, contact_email: Optional[str] = None,
                 ncbi_api_key: Optional[str] = None,
                 should_stop: Optional[Callable[[], bool]] = None,
                 validate: Optional[Callable[[str], str]] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._session = session
        self.cache = cache
        self.contact_email = contact_email or None
        self.ncbi_api_key = ncbi_api_key or None
        self.should_stop = should_stop or (lambda: False)
        self._validate = validate
        self._sleep = sleep
        self._clock = clock
        self._budget = float(budget_seconds)
        self._used = 0.0
        self.bytes_left = MAX_PAPER_BYTES

    @property
    def seconds_left(self) -> float:
        """Budget left. Waiting for a host's turn is not charged."""
        return max(0.0, self._budget - self._used)

    def close(self) -> None:
        if self._session is not None and hasattr(self._session, 'close'):
            self._session.close()

    def _check_address(self, url: str) -> None:
        try:
            port = urlsplit(url).port
        except ValueError:
            port = 0
        if port not in _PORTS:
            raise FetchError(m.ADDRESS_NOT_ALLOWED, 'the address uses a port that is not a web port', url=url)
        validate = self._validate
        if validate is None:
            from refchecker.utils.url_utils import validate_remote_fetch_url
            validate = validate_remote_fetch_url
        try:
            validate(url)
        except ValueError as exc:
            text = str(exc)
            if 'resolve' in text.lower():
                raise FetchError(m.UNAVAILABLE, 'the host name could not be resolved', url=url) from exc
            raise FetchError(m.ADDRESS_NOT_ALLOWED, text, url=url) from exc

    def _prepare(self, url: str, params: Optional[Dict[str, Any]]) -> str:
        host = (urlsplit(url).hostname or '').lower()
        query = dict(params or {})
        if host in ('api.crossref.org', 'api.openalex.org') and self.contact_email:
            query['mailto'] = self.contact_email
        if host == 'api.openalex.org' and os.getenv('OPENALEX_API_KEY'):
            query['api_key'] = os.environ['OPENALEX_API_KEY']
        if host.endswith('ncbi.nlm.nih.gov'):
            query['tool'] = 'refchecker'
            if self.contact_email:
                query['email'] = self.contact_email
            if self.ncbi_api_key and host == 'eutils.ncbi.nlm.nih.gov':
                query['api_key'] = self.ncbi_api_key
        if not query:
            return url
        return url + ('&' if '?' in url else '?') + urlencode(query)

    def get(self, url: str, params: Optional[Dict[str, Any]] = None, *, max_bytes: int = MAX_METADATA_BYTES,
            accept: str = 'application/json', step_seconds: float = 60.0) -> Fetched:
        """GET with the checks above.

        Returns answers with status 200, 404, 410 and 422 and raises
        :class:`FetchError` for everything else.
        """
        full_url = self._prepare(url, params)
        if self.cache is not None:
            hit = self.cache.get(full_url)
            if hit is not None and len(hit.body) <= max_bytes:
                return hit
        error: Optional[FetchError] = None
        for attempt in range(MAX_ATTEMPTS):
            if self.should_stop():
                raise FetchError(m.CANCELLED, url=public_url(full_url))
            if self.seconds_left <= 0:
                raise error or FetchError(m.TIMEOUT, 'the time limit for this paper was reached', url=public_url(full_url))
            started = self._clock()
            retry_after = None
            try:
                answer = self._get_once(full_url, max_bytes, accept, min(step_seconds, self.seconds_left))
            except FetchError as exc:
                error = exc
                retry_after = getattr(exc, 'retry_after', None)
            else:
                answer.seconds = round(self._clock() - started, 2)
                if self.cache is not None and answer.status in (200, 404, 410):
                    self.cache.put(full_url, answer)
                return answer
            finally:
                self._used += self._clock() - started
            error.url = error.url or public_url(full_url)
            if error.status not in (m.RATE_LIMITED, m.UNAVAILABLE, m.TIMEOUT) or attempt + 1 >= MAX_ATTEMPTS:
                raise error
            delay = retry_delay(attempt, retry_after, base=1.0, cap=30.0)
            host = (urlsplit(full_url).hostname or '').lower()
            if retry_after is not None:
                HOST_THROTTLE.defer(host, delay)
            if delay >= self.seconds_left:
                raise error
            self._used += delay
            self._sleep(delay)
        raise error or FetchError(m.UNAVAILABLE, url=public_url(full_url))

    def _wait_turn(self, host: str) -> float:
        """Wait for *host*'s next free slot. The wait is not charged to the budget."""
        started = self._clock()
        if host == 'arxiv.org' or host.endswith('.arxiv.org'):
            from refchecker.utils.arxiv_rate_limiter import ArXivRateLimiter
            ArXivRateLimiter.get_instance().wait()
        else:
            HOST_THROTTLE.wait(host, _INTERVALS.get(host, _DEFAULT_INTERVAL))
        waited = self._clock() - started
        self._used -= waited
        return waited

    def _get_once(self, url: str, max_bytes: int, accept: str, seconds: float) -> Fetched:
        import requests

        if self._session is None:
            self._session = _pinned_session()
        max_bytes = min(max_bytes, self.bytes_left)
        current = url
        deadline = None
        for _hop in range(MAX_REDIRECTS + 1):
            self._check_address(current)
            waited = self._wait_turn((urlsplit(current).hostname or '').lower())
            deadline = self._clock() + seconds if deadline is None else deadline + waited
            left = deadline - self._clock()
            if left <= 0:
                raise FetchError(m.TIMEOUT, f'no answer within {seconds:.0f} s', url=public_url(current))
            try:
                response = self._session.get(
                    current, headers={'User-Agent': USER_AGENT, 'Accept': accept}, stream=True,
                    allow_redirects=False, timeout=(min(CONNECT_TIMEOUT, left), min(READ_TIMEOUT, left)),
                )
            except requests.exceptions.Timeout as exc:
                raise FetchError(m.TIMEOUT, f'no answer within {min(READ_TIMEOUT, left):.0f} s', url=public_url(current)) from exc
            except requests.exceptions.RequestException as exc:
                raise FetchError(m.UNAVAILABLE, f'network error ({type(exc).__name__})', url=public_url(current)) from exc
            try:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get('Location') or response.headers.get('location')
                    if not location:
                        raise FetchError(m.UNAVAILABLE, 'redirect without a target', response.status_code, public_url(current))
                    current = urljoin(current, location)
                    continue
                return self._read(response, current, max_bytes, deadline, seconds)
            finally:
                response.close()
        raise FetchError(m.UNAVAILABLE, 'too many redirects', url=public_url(url))

    def _read(self, response: Any, url: str, max_bytes: int, deadline: float, seconds: float) -> Fetched:
        import requests

        code = response.status_code
        shown = public_url(url)
        headers = {key.lower(): value for key, value in response.headers.items()}
        if code in (401, 402):
            raise FetchError(m.PAYWALLED, f'the server asked for a login or payment (HTTP {code})', code, shown)
        if code == 429:
            error = FetchError(m.RATE_LIMITED, '', code, shown)
            error.retry_after = headers.get('retry-after')  # type: ignore[attr-defined]
            raise error
        if code >= 500 and headers.get('cf-mitigated') != 'challenge':
            error = FetchError(m.UNAVAILABLE, '', code, shown)
            error.retry_after = headers.get('retry-after')  # type: ignore[attr-defined]
            raise error
        limit = max_bytes if code == 200 else min(max_bytes, 512 * 1024)
        declared = headers.get('content-length') or ''
        if code == 200 and declared.isdigit() and int(declared) > limit:
            raise FetchError(m.TOO_LARGE, f'{_mb(int(declared))}; the limit is {_mb(limit)}', code, shown)
        chunks = []
        size = 0
        try:
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > limit:
                    if code != 200:
                        break
                    raise FetchError(m.TOO_LARGE, f'more than {_mb(limit)}', code, shown)
                if self._clock() > deadline:
                    raise FetchError(m.TIMEOUT, f'the download did not finish within {seconds:.0f} s', code, shown)
                if self.should_stop():
                    raise FetchError(m.CANCELLED, '', code, shown)
                chunks.append(chunk)
        except requests.exceptions.RequestException as exc:
            raise FetchError(m.UNAVAILABLE, f'the download was cut off ({type(exc).__name__})', code, shown) from exc
        body = b''.join(chunks)
        self.bytes_left = max(0, self.bytes_left - len(body))
        if code in (200, 404, 410, 422):
            return Fetched(url=shown, status=code, body=body, headers={
                key: headers[key] for key in ('content-type', 'content-disposition') if key in headers})
        if headers.get('cf-mitigated') == 'challenge' or _BOT_MARKERS.search(body[:200_000].decode('utf-8', 'replace')):
            raise FetchError(m.BOT_CHECK, '', code, shown)
        if code == 403:
            raise FetchError(m.REFUSED, '', code, shown)
        raise FetchError(m.UNAVAILABLE, '', code, shown)


def _mb(size: int) -> str:
    return f'{size / (1024 * 1024):.1f} MB'


def sniff(body: bytes) -> str:
    """``pdf``, ``xml``, ``zip``, ``html`` or ``other``, from the bytes alone."""
    head = body[:1024]
    if b'%PDF-' in head:
        return 'pdf'
    if head.startswith(b'PK\x03\x04'):
        return 'zip'
    text = head.lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    if text.startswith((b'<!doctype html', b'<html')) or b'<html' in text:
        return 'html'
    if text.startswith((b'<?xml', b'<!doctype', b'<article', b'<pmc-articleset')):
        return 'xml'
    return 'other'


def web_page_error(answer: Fetched) -> FetchError:
    """The step result for a web page served in place of a document."""
    text = answer.body[:400_000].decode('utf-8', 'replace')
    if _BOT_MARKERS.search(text):
        return FetchError(m.BOT_CHECK, '', answer.status, answer.url)
    if _ACCESS_MARKERS.search(text):
        return FetchError(m.PAYWALLED, 'the server returned an access page', answer.status, answer.url)
    return FetchError(m.WRONG_TYPE, 'the server returned a web page', answer.status, answer.url)
