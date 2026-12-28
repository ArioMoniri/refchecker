"""Read provenance metadata from a PDF.

Reports what the file says about the software that produced it: the document
information dictionary (Producer / Creator / dates), the XMP packet
(creator tool, IPTC digital-source type) and whether a C2PA manifest appears
to be embedded (``content_credentials`` validates it).

Everything here is strippable and forgeable. Re-saving, printing to PDF or a
metadata editor removes or replaces it. Treat the output as context for a human
reader, never as evidence of how a text was written.
Author names and other personal fields are deliberately not read.
"""

import logging
import re
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

STRIPPABLE_NOTE = (
    "PDF metadata is easily removed or forged (re-saving or printing to PDF "
    "replaces it). It shows what the file claims, not how the text was written; "
    "missing metadata means nothing."
)

#: Substrings that, in a producer / creator-tool field, name a generative-AI
#: product. A match is reported verbatim as "the metadata names X".
_AI_TOOL_MARKERS = (
    "chatgpt", "openai", "gpt-4", "gpt-5", "claude", "anthropic", "gemini",
    "bard", "copilot", "deepseek", "mistral", "llama", "perplexity", "grok",
)
#: IPTC digital-source-type terms that declare algorithmic generation.
_AI_SOURCE_TYPES = (
    "trainedalgorithmicmedia", "compositewithtrainedalgorithmicmedia",
    "algorithmicmedia",
)
_C2PA_MARKERS = (b"C2PA_Manifest", b"application/x-c2pa-manifest-store",
                 b"application/c2pa", b"c2pa.manifest")
_MAX_SCAN_BYTES = 64 * 1024 * 1024
_FIELD_MAX = 200


def _clean(value) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text[:_FIELD_MAX] or None


def _xmp_fields(xml: str) -> Dict[str, Optional[str]]:
    def grab(tag: str) -> Optional[str]:
        m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", xml, flags=re.S | re.I)
        if m:
            return _clean(re.sub(r"<[^>]+>", " ", m.group(1)))
        m = re.search(rf'{tag}\s*=\s*"([^"]*)"', xml, flags=re.I)
        return _clean(m.group(1)) if m else None

    return {
        "creator_tool": grab("xmp:CreatorTool"),
        "producer": grab("pdf:Producer"),
        "digital_source_type": grab("Iptc4xmpExt:DigitalSourceType"),
    }


def read_pdf_provenance(pdf_path: Optional[str]) -> Dict[str, object]:
    """Provenance metadata for the PDF at ``pdf_path``.

    Always returns a dict with ``available`` and the ``note`` that the data is
    strippable. ``available`` is False (with ``reason``) when there is no PDF
    or it cannot be read.
    """
    base: Dict[str, object] = {"available": False, "note": STRIPPABLE_NOTE}
    if not pdf_path:
        return dict(base, reason="no_pdf",
                    detail="This check has no PDF file (text, LaTeX or BibTeX input).")
    try:
        from pypdf import PdfReader
    except Exception:  # noqa: BLE001
        return dict(base, reason="pypdf_missing")

    info: Dict[str, Optional[str]] = {}
    xmp: Dict[str, Optional[str]] = {}
    try:
        reader = PdfReader(pdf_path)
        meta = reader.metadata
        if meta:
            info = {
                "producer": _clean(meta.get("/Producer")),
                "creator": _clean(meta.get("/Creator")),
                "creation_date": _clean(meta.get("/CreationDate")),
                "mod_date": _clean(meta.get("/ModDate")),
            }
        try:
            root = reader.trailer["/Root"]
            md = root.get("/Metadata") if hasattr(root, "get") else None
            if md is not None:
                raw = md.get_object().get_data()
                xmp = _xmp_fields(raw.decode("utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001 — XMP is optional
            logger.debug("PDF provenance: no readable XMP (%s)", type(exc).__name__)
    except Exception as exc:  # noqa: BLE001
        return dict(base, reason="unreadable_pdf", detail=type(exc).__name__)

    c2pa_markers: List[str] = []
    try:
        with open(pdf_path, "rb") as fh:
            blob = fh.read(_MAX_SCAN_BYTES)
        c2pa_markers = [m.decode("ascii") for m in _C2PA_MARKERS if m in blob]
    except OSError:
        pass

    tool_fields = {
        "producer": info.get("producer"), "creator": info.get("creator"),
        "xmp_creator_tool": xmp.get("creator_tool"), "xmp_producer": xmp.get("producer"),
    }
    mentions: List[Dict[str, str]] = []
    for field, value in tool_fields.items():
        low = (value or "").lower()
        for marker in _AI_TOOL_MARKERS:
            # A name of its own: "Lombard Press" does not name Bard.
            if re.search(rf"(?<![a-z]){re.escape(marker)}" + ("" if marker.startswith("gpt") else "(?![a-z])"), low):
                mentions.append({"field": field, "value": value or "", "matched": marker})
                break
    source_type = xmp.get("digital_source_type")
    declares_ai = bool(source_type) and any(
        t in source_type.lower().replace(" ", "") for t in _AI_SOURCE_TYPES)  # type: ignore[union-attr]

    return {
        "available": True,
        "note": STRIPPABLE_NOTE,
        "producer": info.get("producer"),
        "creator": info.get("creator"),
        "creation_date": info.get("creation_date"),
        "mod_date": info.get("mod_date"),
        "xmp_creator_tool": xmp.get("creator_tool"),
        "xmp_producer": xmp.get("producer"),
        "digital_source_type": source_type,
        "declares_algorithmic_source": declares_ai,
        "ai_tool_mentions": mentions,
        "c2pa": {
            "present": bool(c2pa_markers),
            "markers": c2pa_markers,
            "validated": False,
            "note": ("A C2PA manifest appears to be embedded. Its signature was "
                     "not validated here." if c2pa_markers else
                     "No C2PA manifest found."),
        },
    }
