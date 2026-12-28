"""Ask OpenAI whether pictures in a PDF carry OpenAI's own marks.

Uses the public Content Provenance API
(https://developers.openai.com/api/docs/guides/content-provenance): one picture
per request, answered for two marks, a C2PA Content Credential and the SynthID
image watermark. It recognises OpenAI's marks only, and pictures only: the
documentation offers no text check, and none is attempted.

Opt-in. **Only the pictures are sent, never the PDF or its text**, and only
with the user's own API key and explicit agreement. Pictures smaller than
``MIN_SIDE`` pixels (logos, icons) are left out and at most ``MAX_PICTURES``
are sent.
"""

import hashlib
import io
import logging
import os
import time
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

API_URL = "https://api.openai.com/v1/content_provenance_checks"
MAX_PICTURES = 20
MIN_SIDE = 128
_MAX_BYTES = 50 * 1024 * 1024          # documented request limit
_MAX_PIXELS = 50_000_000               # more is not decoded
_MAX_RETRY_WAIT = 30
_TIMEOUT = 60

LABEL = "OpenAI marks in the pictures"
NOTE = (
    "A mark means OpenAI's tools made or processed that picture. It says nothing about the "
    "text. No mark does not mean no AI: marks can be lost, and other companies' pictures "
    "are not recognised."
)


def _url() -> str:
    # Overridable so tests and proxies can point elsewhere.
    return os.environ.get("REFCHECKER_OPENAI_PROVENANCE_URL") or API_URL


def _pictures(pdf_path: str) -> Tuple[List[Dict[str, object]], int, int, int]:
    """``(pictures to send, how many too small, how many unreadable, how many over the limit)``."""
    from pypdf import PdfReader

    from .content_credentials import iter_image_objects, jpeg_bytes

    out: List[Dict[str, object]] = []
    seen, small, unreadable, over = set(), 0, 0, 0
    for page, obj in iter_image_objects(PdfReader(pdf_path)):
        try:
            width, height = int(obj.get("/Width") or 0), int(obj.get("/Height") or 0)
            if min(width, height) < MIN_SIDE:
                small += 1
                continue
            if len(out) >= MAX_PICTURES:      # counted, not decoded: a PDF can hold thousands
                over += 1
                continue
            if width * height > _MAX_PIXELS:
                unreadable += 1
                continue
            data, mime = jpeg_bytes(obj), "image/jpeg"
            if data is None:
                buffer = io.BytesIO()
                obj.decode_as_image().convert("RGB").save(buffer, "PNG")
                data, mime = buffer.getvalue(), "image/png"
        except Exception as exc:  # noqa: BLE001 — unusual encodings
            logger.debug("OpenAI provenance: picture skipped (%s)", type(exc).__name__)
            unreadable += 1
            continue
        digest = hashlib.sha256(data).digest()
        if digest in seen:
            continue
        seen.add(digest)
        if len(data) > _MAX_BYTES:
            unreadable += 1
            continue
        out.append({"page": page, "data": data, "mime": mime})
    return out, small, unreadable, over


class _Stop(Exception):
    """No point in sending further pictures."""


def _ask(session, picture: Dict[str, object], api_key: str, sleep) -> Dict[str, object]:
    ext = "png" if picture["mime"] == "image/png" else "jpg"
    for attempt in range(2):
        response = session.post(
            _url(), headers={"Authorization": f"Bearer {api_key}"}, timeout=_TIMEOUT,
            files={"file": (f"picture.{ext}", picture["data"], picture["mime"])})
        code = response.status_code
        if code == 429 and attempt == 0:
            try:
                wait = float(response.headers.get("Retry-After") or 5)
            except ValueError:
                wait = 5.0
            if wait <= _MAX_RETRY_WAIT:
                sleep(max(0.0, wait))
                continue
        break
    if code == 401:
        raise _Stop("OpenAI did not accept the API key.")
    if code in (403, 404):
        raise _Stop("This OpenAI account does not have access to the provenance check.")
    if code == 429:
        raise _Stop("OpenAI's usage limit was reached. Try again later.")
    if code >= 500:
        raise _Stop("OpenAI's service had an error. Try again later.")
    if code != 200:
        return {"status": "not_checkable", "detail": "OpenAI could not read this picture."}
    results = response.json().get("results")
    if not isinstance(results, list) or not results:
        return {"status": "not_checkable", "detail": "OpenAI's answer had an unexpected form."}
    marks = [{"type": str(r.get("type")), "validation_state": r.get("validation_state"),
              "issuer": r.get("issuer"), "model": r.get("model"),
              "generated_at": r.get("generated_at")}
             for r in results if isinstance(r, dict) and r.get("outcome") == "detected"]
    return {"status": "detected" if marks else "not_detected", "marks": marks}


def check_pdf(pdf_path: Optional[str], api_key: Optional[str], *, session=None,
              sleep=time.sleep) -> Dict[str, object]:
    """Check the PDF's pictures. ``status`` is ``detected``, ``not_detected`` or
    ``not_checkable`` (with ``detail``). Never raises."""
    base: Dict[str, object] = {"label": LABEL, "status": "not_checkable", "items": [], "note": NOTE}
    if not pdf_path:
        return dict(base, reason="no_pdf", detail="This check has no PDF file.")
    if not api_key:
        return dict(base, reason="api_key_missing", detail="No OpenAI API key was given.")
    try:
        pictures, small, unreadable, over = _pictures(pdf_path)
    except Exception as exc:  # noqa: BLE001
        return dict(base, reason="unreadable_pdf", detail=f"The PDF could not be read ({type(exc).__name__}).")
    base.update(too_small=small, unreadable=unreadable, over_limit=over)
    if not pictures:
        return dict(base, reason="no_pictures", detail="The PDF has no picture large enough to check.")

    import requests
    own = session is None
    session = session or requests.Session()
    items: List[Dict[str, object]] = []
    stopped = None
    try:
        for picture in pictures:
            try:
                items.append(dict(_ask(session, picture, api_key, sleep), page=picture["page"]))
            except _Stop as exc:
                stopped = str(exc)
                break
            except (requests.RequestException, ValueError) as exc:
                logger.warning("OpenAI provenance check failed: %s", type(exc).__name__)
                stopped = "OpenAI could not be reached, or its answer could not be read."
                break
    finally:
        if own:
            session.close()
    base["items"] = items
    checked = [i for i in items if i["status"] != "not_checkable"]
    base["checked"] = len(checked)
    if stopped:
        base["detail"] = stopped
    if any(i["status"] == "detected" for i in checked):
        base["status"] = "detected"
    elif checked and not stopped:
        base["status"] = "not_detected"
    elif not stopped:
        base["detail"] = "OpenAI could not read any of the pictures."
    return base


def describe_lines(result: Dict[str, object]) -> List[str]:
    status = result.get("status")
    head = result.get("label") or LABEL
    if status == "not_checkable":
        return [f"{head}: not checked. {result.get('detail') or ''}".strip()]
    n = result.get("checked") or 0
    lines = [f"{head}: {'FOUND' if status == 'detected' else 'none found'} "
             f"({n} picture{'s' if n != 1 else ''} checked)"]
    for item in result.get("items") or []:  # type: ignore[union-attr]
        for mark in item.get("marks") or []:
            name = "SynthID watermark" if mark.get("type") == "synthid" else "Content Credential"
            extra = ", ".join(str(v) for v in (mark.get("issuer"), mark.get("model")) if v)
            state = mark.get("validation_state")
            if state and state != "trusted":
                extra = ", ".join(filter(None, (extra, f"signature {state}")))
            lines.append(f"  picture on page {item.get('page')}: {name}" + (f" ({extra})" if extra else ""))
    left = [f"{result[k]} {words}" for k, words in (
        ("too_small", "too small"), ("unreadable", "unreadable"), ("over_limit", f"over the limit of {MAX_PICTURES}"))
        if result.get(k)]
    if left:
        lines.append("  not sent: " + ", ".join(left))
    if result.get("detail"):
        lines.append(f"  stopped early: {result['detail']}")
    lines.append(f"  {result.get('note')}")
    return lines
