"""Per-reference full text for grounded chat and claim checks.

``get_reference_fulltext(reference)`` returns the text of an open-access copy
of a cited work. The search itself is the shared cascade in
:mod:`refchecker.retrieval`; this module adds what its callers rely on:

* Only real fetched text is returned: ``(text, 'pdf')`` for any full text
  (PDF or article XML), else ``(None, 'tldr')`` so the caller keeps its
  TL;DR disclaimer. It never raises.
* The text is cut at the chat budget, and the cut is logged. Callers that need
  the whole text use :func:`refchecker.retrieval.find_full_text`.
* Answers are cached per identity for 12 hours. A miss is cached only when
  every source gave a real answer, so a timeout or rate limit can be retried.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# Below this many extracted chars we don't trust the PDF as real full text
# (a cover page, a paywall stub, or a failed extraction). Treat as a miss and
# fall back to the TL;DR rather than ground on a near-empty document.
_MIN_FULLTEXT_CHARS = 1500

# Cap the returned text so a 60-page paper can't blow the chat context budget.
# In ref-mode the fetched full text rides into the chat as a *message-history*
# turn (``ArticleAssistant.groundingPreamble``), NOT through the ``grounding``
# parameter — so the backend's only length guard,
# ``article_chat.MAX_GROUNDING_CHARS`` (applied solely in
# ``_build_document_block`` to the host-paper grounding), never truncates it.
# This cap is therefore the REAL bound on the per-reference payload, kept in
# lockstep with that chat grounding budget so the reference body + the always-
# injected host-paper grounding stay within the model context window (and don't
# silently inflate cost). It also bounds the cache entry size.
_MAX_FULLTEXT_CHARS = 48_000  # == backend.article_chat.MAX_GROUNDING_CHARS

# Per-identity TTL cache: {identity_key: (monotonic_ts, full_text_or_None)}.
# A ``None`` value is cached too (negative cache) so a known-miss reference
# isn't re-fetched on every chat open within the TTL.
_FULLTEXT_CACHE: Dict[str, Tuple[float, Optional[str]]] = {}
_FULLTEXT_TTL_SECONDS = 12 * 60 * 60  # 12 hours
_FULLTEXT_CACHE_LOCK = threading.Lock()

# Bound simultaneous retrievals. Cache hits never touch it.
_FULLTEXT_MAX_CONCURRENCY = 4
_FULLTEXT_SEMAPHORE = threading.BoundedSemaphore(_FULLTEXT_MAX_CONCURRENCY)

# Working time for one reference, without the waits that rate limits require.
_FULLTEXT_BUDGET_SECONDS = 45.0


def _clean_doi(raw: Any) -> Optional[str]:
    """Normalise to a bare lowercased DOI (10.xxxx/…) or None.

    Reuses the same resolver-prefix stripping + DOI-shape guard as the
    enrichment backfill so we never issue a bogus lookup.
    """
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    for prefix in (
        "https://doi.org/", "http://doi.org/",
        "https://dx.doi.org/", "http://dx.doi.org/", "doi:",
    ):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
            break
    s = s.strip().rstrip("/")
    low = s.lower()
    if not low.startswith("10.") or "/" not in low:
        return None
    return low


def _identity_key(reference: Dict[str, Any]) -> Optional[str]:
    """A stable cache key for a reference, in resolution priority order.

    arXiv id > DOI > lowercased title. Returns None when the reference has no
    usable identity (so we won't attempt retrieval or cache a useless key).
    """
    arxiv_id = (reference.get("arxiv_id") or "").strip()
    if arxiv_id:
        return f"arxiv:{arxiv_id.lower()}"
    doi = _clean_doi(reference.get("doi") or reference.get("verified_doi"))
    if doi:
        return f"doi:{doi}"
    title = (reference.get("title") or "").strip().lower()
    if title:
        return f"title:{title}"
    return None


def _held_oa_url(reference: Dict[str, Any]) -> str:
    """The open-access PDF link already on the reference's enrichment, or ''."""
    enrichment = reference.get("enrichment")
    if not isinstance(enrichment, dict):
        return ""
    links = enrichment.get("links")
    for value in (enrichment.get("oa_pdf_url"), links.get("oa_pdf") if isinstance(links, dict) else None):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _find(reference: Dict[str, Any]) -> Any:
    """Run the shared cascade for one reference, without supplementary files."""
    from refchecker.core.corpus import _contact_email, _ncbi_api_key
    from refchecker.retrieval import FinderOptions, find_full_text
    from refchecker.retrieval.identify import ids_from_reference

    options = FinderOptions(contact_email=_contact_email(), ncbi_api_key=_ncbi_api_key(), supplements=False,
                            budget_seconds=_FULLTEXT_BUDGET_SECONDS)
    return find_full_text(ids_from_reference(reference), options=options, held_url=_held_oa_url(reference))


def _retrieve(reference: Dict[str, Any]) -> Tuple[Optional[str], bool]:
    """``(text, settled)``. *settled* is False when a source did not answer."""
    if not _FULLTEXT_SEMAPHORE.acquire(timeout=_FULLTEXT_BUDGET_SECONDS):
        return None, False
    try:
        result = _find(reference)
    finally:
        _FULLTEXT_SEMAPHORE.release()
    if result.document is None:
        return None, result.status not in ("could_not_check", "cancelled")
    text = result.document.plain_text(page_markers=False)
    if len(text) < _MIN_FULLTEXT_CHARS:
        return None, True
    if len(text) > _MAX_FULLTEXT_CHARS:
        logger.info("reference full text cut from %d to %d characters for the caller's budget",
                    len(text), _MAX_FULLTEXT_CHARS)
        text = text[:_MAX_FULLTEXT_CHARS]
    return text, True


def get_reference_fulltext(reference: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """Retrieve a reference's REAL OA full text for grounded chat.

    Returns ``(full_text, 'pdf')`` when a genuine open-access copy was fetched
    and read, else ``(None, 'tldr')`` — the caller then keeps the TL;DR /
    metadata grounding and its existing disclaimer verbatim. Never raises:
    every failure mode soft-fails to the TL;DR fallback.

    Cached per identity (arXiv id / DOI / title) with a TTL, including misses
    that every source confirmed.
    """
    if not isinstance(reference, dict):
        return None, "tldr"
    key = _identity_key(reference)
    if not key:
        return None, "tldr"

    now = time.monotonic()
    with _FULLTEXT_CACHE_LOCK:
        cached = _FULLTEXT_CACHE.get(key)
        if cached and (now - cached[0]) < _FULLTEXT_TTL_SECONDS:
            text = cached[1]
            return (text, "pdf") if text else (None, "tldr")

    try:
        text, settled = _retrieve(reference)
    except Exception as exc:  # retrieval must never raise into the request path
        logger.debug("reference-fulltext retrieval errored for %s: %s", key, exc)
        text, settled = None, False

    if settled:
        with _FULLTEXT_CACHE_LOCK:
            _FULLTEXT_CACHE[key] = (now, text)

    return (text, "pdf") if text else (None, "tldr")


def clear_cache() -> None:
    """Drop the full-text cache (used by tests to isolate runs)."""
    with _FULLTEXT_CACHE_LOCK:
        _FULLTEXT_CACHE.clear()
