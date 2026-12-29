"""Validate C2PA Content Credentials in a PDF and in the pictures inside it.

A Content Credential is a signed note in a file that says which tool made or
edited it. This module validates the signature with the C2PA project's own
library (``c2pa-python``) and reports, for each credential, who signed it and
whether that holds up:

``trusted``     signature valid and the signer is on the C2PA trust list
``valid``       signature valid, file unchanged, but the signer is not on that
                list, so the *name* is only what the certificate says
``invalid``     the file was changed after signing, or the signature is broken
``unverified``  a credential is there but could not be validated (library not
                installed, or the credential is stored on a website)

Nothing here uses the network: remote manifests and online revocation checks
are switched off, and the trust list is bundled (see ``data/*.pem``).

Pictures: only JPEG figures are looked at, because a PDF stores those bytes
unchanged. Other formats are re-encoded when a PDF is made, which removes any
credential.
"""

import hashlib
import io
import json
import logging
import re
from importlib import resources
from typing import Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

STATE_TRUSTED = "trusted"
STATE_VALID = "valid"
STATE_INVALID = "invalid"
STATE_UNVERIFIED = "unverified"

NOTE = (
    "A Content Credential describes the file it is attached to (this PDF, or one "
    "picture in it), not the text. It is lost when a file is re-saved, converted "
    "or screenshotted, so finding none means nothing."
)

_INSTALL_HINT = ("The C2PA library is not installed, so its signature was not checked. "
                 "Install it with: pip install c2pa-python")

#: Bytes that every embedded C2PA manifest store contains.
_JUMBF_MARKER = b"c2pa"
_PDF_MARKERS = (b"C2PA_Manifest", b"application/x-c2pa-manifest-store",
                b"application/c2pa", b"c2pa.manifest")
_MAX_FILE_BYTES = 256 * 1024 * 1024
_MAX_IMAGES = 2000
_MAX_CREDENTIALS = 50
_FIELD_MAX = 120

#: IPTC digital source types that declare generative AI, in plain words.
_AI_SOURCE_TYPES = {
    "trainedalgorithmicmedia": "made with generative AI",
    "compositewithtrainedalgorithmicmedia": "partly made with generative AI",
}
#: Signers / tools whose credential by itself says an AI service handled the
#: file. Anthropic's credential carries no digital source type.
_AI_SERVICES = (("anthropic", "Claude"), ("openai", "OpenAI"), ("chatgpt", "OpenAI"))
#: Counts only as the name of the tool: the signer can be a person called Claude.
_CLAUDE_TOOL = re.compile(r"claude(?:\b.*\b(?:ai|code|api|cowork)\b|[\s/.\d]*$)", re.IGNORECASE)


def library_available() -> bool:
    try:
        import c2pa  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 — a broken native library counts as absent
        return False


def _trust_anchors() -> str:
    base = resources.files("refchecker") / "data"
    return "\n".join((base / name).read_text(encoding="utf-8")
                     for name in ("c2pa-trust-list.pem", "c2pa-tsa-trust-list.pem"))


def _context():
    from c2pa import Context
    return Context.from_dict({
        "verify": {"remote_manifest_fetch": False, "ocsp_fetch": False, "verify_trust": True},
        "trust": {"trust_anchors": _trust_anchors()},
    })


def _short(value) -> Optional[str]:
    text = " ".join(str(value).split()) if value is not None else ""
    return text[:_FIELD_MAX] or None


def _actions(manifest: Dict) -> Iterator[Dict]:
    for assertion in manifest.get("assertions") or []:
        if str(assertion.get("label", "")).startswith("c2pa.actions"):
            data = assertion.get("data")
            for action in (data.get("actions") if isinstance(data, dict) else None) or []:
                if isinstance(action, dict):
                    yield action


def _agent_name(action: Dict) -> Optional[str]:
    agent = action.get("softwareAgent")
    return _short(agent.get("name") if isinstance(agent, dict) else agent)


def _ai_use(manifest: Dict, signer: Optional[str], generator: Optional[str]) -> Optional[str]:
    """What the credential itself says about AI, or None when it says nothing."""
    tool = None
    for action in _actions(manifest):
        tool = tool or _agent_name(action)
        kind = str(action.get("digitalSourceType") or "").rstrip("/").rsplit("/", 1)[-1].lower()
        if kind in _AI_SOURCE_TYPES:
            return _AI_SOURCE_TYPES[kind] + (f" ({_agent_name(action) or tool})" if tool else "")
    names = " ".join(filter(None, (signer, generator, tool))).lower()
    for marker, label in _AI_SERVICES:
        if re.search(rf"\b{marker}", names):       # not "Philanthropic"
            return f"made or processed with {label}"
    if any(_CLAUDE_TOOL.match(name) for name in (generator, tool) if name):
        return "made or processed with Claude"
    return None


def _describe(store: Dict, state: str) -> Dict[str, object]:
    manifests = store.get("manifests") or {}
    active = manifests.get(store.get("active_manifest")) or {}
    sig = active.get("signature_info") or {}
    signer = _short(sig.get("issuer") or sig.get("common_name"))
    gen_info = active.get("claim_generator_info") or []
    generator = _short((gen_info[0].get("name") if gen_info and isinstance(gen_info[0], dict) else None)
                       or active.get("claim_generator"))
    ai = _ai_use(active, signer, generator)
    earlier = None
    if not ai:
        # An AI picture edited afterwards keeps its first credential inside.
        for key, manifest in manifests.items():
            if key == store.get("active_manifest"):
                continue
            s = manifest.get("signature_info") or {}
            earlier = _ai_use(manifest, _short(s.get("issuer")), _short(manifest.get("claim_generator")))
            if earlier:
                break
    problems = [str(s.get("code")) for s in store.get("validation_status") or []
                if s.get("code") and s.get("code") != "signingCredential.untrusted"]
    return {
        "state": {"Trusted": STATE_TRUSTED, "Valid": STATE_VALID}.get(state, STATE_INVALID),
        "signer": signer,
        "generator": generator,
        "signed_at": _short(sig.get("time")),
        "ai_use": ai,
        "earlier_ai_use": earlier,
        "problems": problems[:5],
    }


def check_bytes(data: bytes, mime: str) -> Optional[Dict[str, object]]:
    """The credential in one file, or None when it carries none."""
    if not library_available():
        return {"state": STATE_UNVERIFIED, "reason": "library_missing", "detail": _INSTALL_HINT}
    from c2pa import Reader
    try:
        reader = Reader(mime, io.BytesIO(data), context=_context())
        return _describe(json.loads(reader.json()), str(reader.get_validation_state()))
    except Exception as exc:  # noqa: BLE001 — the library raises its own family of errors
        text = f"{type(exc).__name__} {exc}"
        if "ManifestNotFound" in text or "no JUMBF" in text:
            return None
        if "remote" in text.lower():
            return {"state": STATE_UNVERIFIED, "reason": "remote",
                    "detail": "The credential is stored on a website, not in the file. It was not "
                              "downloaded, because this check does not use the network."}
        logger.debug("C2PA: unreadable credential (%s)", type(exc).__name__)
        return {"state": STATE_UNVERIFIED, "reason": "unreadable",
                "detail": "The credential could not be read."}


def _filters(obj) -> List[str]:
    f = obj.get("/Filter")
    f = f.get_object() if hasattr(f, "get_object") else f
    return [str(x) for x in f] if isinstance(f, (list, tuple)) else ([str(f)] if f else [])


def iter_image_objects(reader) -> Iterator[Tuple[int, object]]:
    """``(page number, image object)`` for every distinct picture in a PDF,
    including pictures nested in form objects."""
    seen = set()

    def walk(resources_obj, page_no, depth):
        if depth > 6 or resources_obj is None:
            return
        res = resources_obj.get_object()
        xobjects = res.get("/XObject") if hasattr(res, "get") else None
        if xobjects is None:
            return
        for ref in list(xobjects.get_object().values()):
            key = getattr(ref, "idnum", None) or id(ref)
            if key in seen:
                continue
            seen.add(key)
            obj = ref.get_object()
            subtype = obj.get("/Subtype") if hasattr(obj, "get") else None
            if subtype == "/Image":
                yield page_no, obj
            elif subtype == "/Form":
                yield from walk(obj.get("/Resources"), page_no, depth + 1)

    for number, page in enumerate(reader.pages, start=1):
        try:
            yield from walk(page.get("/Resources"), number, 0)
        except Exception as exc:  # noqa: BLE001 — one odd page must not hide the others
            logger.debug("C2PA: page %s skipped (%s)", number, type(exc).__name__)


def jpeg_bytes(obj) -> Optional[bytes]:
    """The original JPEG file bytes of a picture object, or None."""
    filters = _filters(obj)
    if not filters or filters[-1] != "/DCTDecode":
        return None
    data = obj._data if len(filters) == 1 else obj.get_data()
    return data if isinstance(data, bytes) and data[:2] == b"\xff\xd8" else None


def check_pdf(pdf_path: Optional[str]) -> Dict[str, object]:
    """Every Content Credential in the PDF and its JPEG pictures.

    Always returns a dict; ``available`` is False (with ``detail``) when there
    is no readable PDF.
    """
    result: Dict[str, object] = {"available": False, "items": [], "note": NOTE,
                                 "library": library_available()}
    if not pdf_path:
        return dict(result, reason="no_pdf", detail="This check has no PDF file.")
    try:
        with open(pdf_path, "rb") as fh:
            blob = fh.read(_MAX_FILE_BYTES + 1)
        if len(blob) > _MAX_FILE_BYTES:
            return dict(result, reason="too_large", detail="The PDF is too large for this check.")
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(blob))
        images = list(_take(iter_image_objects(reader), _MAX_IMAGES))
    except Exception as exc:  # noqa: BLE001
        return dict(result, reason="unreadable_pdf", detail=f"The PDF could not be read ({type(exc).__name__}).")

    items: List[Dict[str, object]] = []
    if any(m in blob for m in _PDF_MARKERS):
        found = check_bytes(blob, "application/pdf")
        if found:
            items.append(dict(found, where="pdf", location="the PDF file itself"))

    jpegs, seen = 0, set()
    for page, obj in images:
        try:
            data = jpeg_bytes(obj)
        except Exception:  # noqa: BLE001
            data = None
        if data is None:
            continue
        jpegs += 1
        digest = hashlib.sha256(data).digest()
        if _JUMBF_MARKER not in data or digest in seen or len(items) >= _MAX_CREDENTIALS:
            continue
        seen.add(digest)
        found = check_bytes(data, "image/jpeg")
        if found:
            items.append(dict(found, where="image", page=page, location=f"a picture on page {page}"))
    return dict(result, available=True, items=items,
                images={"total": len(images), "checked": jpegs, "not_checkable": len(images) - jpegs})


def _take(iterator, limit):
    for i, item in enumerate(iterator):
        if i >= limit:
            return
        yield item


def describe_item(item: Dict[str, object]) -> str:
    """One plain sentence for one credential, used by every report and the UI."""
    where = str(item.get("location") or "the file")
    where = where[0].upper() + where[1:]
    signer = str(item.get("signer") or "an unnamed signer").rstrip(".")
    state = item.get("state")
    if state == STATE_TRUSTED:
        text = f"{where} is signed by {signer}. The signature is valid and the signer is on the C2PA trust list."
    elif state == STATE_VALID:
        text = (f"{where} carries a signature in the name of {signer}. The file is unchanged since "
                "signing, but the signer is not on the C2PA trust list, so the name itself is not confirmed.")
        if re.search(r"\banthropic\b", signer, re.IGNORECASE):
            text += (" Anthropic is not on that list; its own checker at claude.com/check-files can "
                     "confirm the original picture file.")
    elif state == STATE_INVALID:
        text = (f"{where} carries a Content Credential that does not check out: the file was changed "
                "after signing or the signature is broken. Do not rely on what it says.")
    else:
        return f"{where} carries a Content Credential that was not validated. {item.get('detail') or ''}".strip()
    if state != STATE_INVALID:
        if item.get("ai_use"):
            text += f" It says: {item['ai_use']}."
        elif item.get("earlier_ai_use"):
            text += f" An earlier version inside it says: {item['earlier_ai_use']}."
        else:
            text += " It does not mention AI."
    return text
