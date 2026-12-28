"""Retraction signal for cited references, from OpenAlex's real `is_retracted`.

Honesty rules (no fabricated retractions):
  * A reference is flagged "retracted" ONLY when OpenAlex reports
    is_retracted == true for its DOI.
  * No DOI            -> "no_doi"  (cannot be checked).
  * DOI not in OpenAlex -> "unknown" (absence of evidence, never "clean").
  * DOI present, not retracted -> "clean".
  * OpenAlex did not answer for the DOI -> "unknown", with the reason in
    ``lookup_failed`` (a failed lookup is not "not in OpenAlex").

The HTTP fetch is injectable so the assembly logic is unit-tested without
network. DOIs are looked up in batches; one malformed DOI does not cost the
others their answer.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from refchecker.utils.doi_batch import lookup_dois, openalex_record, openalex_records
from refchecker.utils.doi_utils import normalize_doi as _normalize_doi


def normalize_doi(raw: Any) -> Optional[str]:
    if not raw:
        return None
    text = str(raw).strip().lower()
    start = text.find("10.")
    doi = _normalize_doi(text[start:]) if start >= 0 else ""
    return doi if re.match(r"10\.\d{4,9}/.", doi) else None


def _default_fetch(dois: List[str]) -> Dict[str, Dict[str, Any]]:
    """Batch-query OpenAlex for is_retracted.

    Returns ``{doi: {is_retracted, title}}``, and ``{doi: {error: reason}}``
    for a DOI that got no answer.
    """
    fields = "doi,is_retracted,display_name"
    result = lookup_dois(dois, lambda chunk: openalex_records(chunk, fields), single=lambda doi: openalex_record(doi, fields))
    out: Dict[str, Dict[str, Any]] = {
        doi: {"is_retracted": bool(work.get("is_retracted")), "title": work.get("display_name")}
        for doi, work in result.found.items()
    }
    out.update({doi: {"error": reason} for doi, reason in result.failed.items()})
    return out


def check_retractions(references: Any,
                      fetch: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None) -> Dict[str, Any]:
    fetch = fetch or _default_fetch
    refs = references if isinstance(references, list) else []
    items: List[Dict[str, Any]] = []
    for idx, ref in enumerate(refs):
        if not isinstance(ref, dict):
            continue
        doi = normalize_doi(ref.get("doi") or ref.get("verified_doi"))
        items.append({
            "index": ref.get("index") or ref.get("ref_num") or (idx + 1),
            "title": ref.get("title") or "",
            "doi": doi,
            "status": "no_doi",
        })
    dois = list(dict.fromkeys(it["doi"] for it in items if it["doi"]))
    lookup = fetch(dois) if dois else {}
    retracted = 0
    for it in items:
        d = it["doi"]
        if not d:
            it["status"] = "no_doi"
        elif "error" in (lookup.get(d) or {}):
            it["status"] = "unknown"
            it["lookup_failed"] = lookup[d]["error"]
        elif d in lookup:
            is_ret = bool(lookup[d].get("is_retracted"))
            it["status"] = "retracted" if is_ret else "clean"
            if is_ret:
                retracted += 1
                if lookup[d].get("title"):
                    it["openalex_title"] = lookup[d]["title"]
        else:
            it["status"] = "unknown"
    return {
        "checked": len(items),
        "with_doi": len(dois),
        "retracted": retracted,
        "lookup_failed": sum(1 for it in items if it.get("lookup_failed")),
        "results": items,
        "source": "openalex",
    }
