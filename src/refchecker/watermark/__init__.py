"""Watermark and provenance checks.

What this package can and cannot tell you
-----------------------------------------
* ``synthid-keyed`` tests a text for a SynthID-Text watermark **using
  watermarking keys you supply**. It only applies to models you (or someone
  who gave you the keys) run with the open-source SynthID-Text scheme. It
  cannot detect the watermark in text from Gemini, Claude, ChatGPT or any other
  hosted product: those use private keys (and, for Gemini, a different hash
  function than the open-source one).
* The vendor detectors (Google SynthID Detector, Anthropic, OpenAI) are listed
  as providers so the limitation is visible, but they are disabled: detection
  access is granted by each vendor and is not publicly available.
* PDF provenance metadata (producer / creator tool, XMP, a C2PA manifest) is
  read as-is. It is trivially removed or forged, so it is context, never
  evidence.

"Not detected" never means "written by a human": most AI text carries no
watermark this package can test for, and watermarks do not survive heavy
editing, paraphrasing or translation.
"""

from typing import Dict, List, Optional

from .providers import (PROVIDERS, VENDOR_ACCESS_MESSAGE, STATUS_DETECTED,
                        STATUS_DISABLED, STATUS_NOT_CHECKABLE,
                        STATUS_NOT_DETECTED, list_providers)

DISCLAIMER = (
    "Watermark and provenance checks are advisory. A watermark can only be "
    "tested with the keys it was made with, so this cannot check text from "
    "Gemini, Claude, ChatGPT or other hosted models. 'Not detected' does not "
    "mean the text is human-written, and a detection is statistical evidence "
    "about the text, not about who wrote it."
)


def run_watermark_checks(text: Optional[str], *, profile: Optional[str] = None,
                         pdf_path: Optional[str] = None,
                         provenance_metadata: bool = False) -> Optional[Dict[str, object]]:
    """Run the requested watermark / provenance checks on one document.

    ``profile`` is the name of a stored SynthID key profile or a path to a
    profile JSON file; when given, the keyed watermark test runs on ``text``.
    ``provenance_metadata`` reads the PDF at ``pdf_path`` (when there is one).
    Returns ``None`` when nothing was requested. Never raises: a check that
    cannot run reports ``not_checkable`` with the reason.
    """
    if not profile and not provenance_metadata:
        return None

    checks: List[Dict[str, object]] = []
    if profile:
        from . import synthid_keyed
        checks.append(synthid_keyed.check_text(text or "", profile))

    result: Dict[str, object] = {
        "checks": checks,
        # Named so every report can say what was NOT checked, and why.
        "not_checked": [
            {"provider": key, "label": p["label"], "reason": VENDOR_ACCESS_MESSAGE}
            for key, p in PROVIDERS.items() if not p["available"]
        ],
        "disclaimer": DISCLAIMER,
    }
    if provenance_metadata:
        from . import provenance
        result["pdf_metadata"] = provenance.read_pdf_provenance(pdf_path)
    return result


def summary_lines(result: Optional[Dict[str, object]]) -> List[str]:
    """Plain-text lines describing a result, shared by every text report
    (CLI, markdown and text exports) so they all say the same thing."""
    if not isinstance(result, dict):
        return []
    lines: List[str] = []
    for check in result.get("checks") or []:  # type: ignore[union-attr]
        label = check.get("label") or check.get("provider")
        profile = (check.get("profile") or {}).get("name")
        head = f"{label}" + (f" [profile {profile}]" if profile else "")
        status = check.get("status")
        if status == STATUS_DETECTED:
            lines.append(f"{head}: DETECTED (p = {check.get('p_value'):.3g}, "
                         f"mean g {check.get('mean_g')} vs {check.get('expected_mean_g')} expected, "
                         f"{check.get('scored_tokens')} tokens scored)")
            excerpt = (check.get("best_window") or {}).get("excerpt")
            if excerpt:
                lines.append(f"  strongest passage: \"{excerpt[:200]}\"")
        elif status == STATUS_NOT_DETECTED:
            lines.append(f"{head}: not detected (p = {check.get('p_value'):.3g}, "
                         f"{check.get('scored_tokens')} tokens scored). Not evidence of human authorship.")
        else:
            lines.append(f"{head}: not checkable — {check.get('detail') or check.get('reason')}")
    not_checked = result.get("not_checked") or []
    if not_checked:
        names = ", ".join(str(n.get("label")) for n in not_checked)  # type: ignore[union-attr]
        lines.append(f"Not checked: {names} — {VENDOR_ACCESS_MESSAGE}")
    meta = result.get("pdf_metadata")
    if isinstance(meta, dict):
        if not meta.get("available"):
            lines.append(f"PDF metadata: not available ({meta.get('detail') or meta.get('reason')})")
        else:
            tools = [str(v) for v in (meta.get("creator"), meta.get("producer"),
                                      meta.get("xmp_creator_tool")) if v]
            lines.append("PDF metadata: " + ("; ".join(dict.fromkeys(tools)) or "no producer/creator recorded"))
            for m in meta.get("ai_tool_mentions") or []:
                lines.append(f"  names an AI tool in {m.get('field')}: {m.get('value')}")
            if meta.get("declares_algorithmic_source"):
                lines.append(f"  declared digital source type: {meta.get('digital_source_type')}")
            if (meta.get("c2pa") or {}).get("present"):
                lines.append("  C2PA manifest marker present (signature not validated)")
            lines.append(f"  {meta.get('note')}")
    if result.get("disclaimer"):
        lines.append(str(result["disclaimer"]))
    return lines


__all__ = [
    "summary_lines",
    "DISCLAIMER", "PROVIDERS", "VENDOR_ACCESS_MESSAGE",
    "STATUS_DETECTED", "STATUS_NOT_DETECTED", "STATUS_NOT_CHECKABLE",
    "STATUS_DISABLED", "list_providers", "run_watermark_checks",
]
