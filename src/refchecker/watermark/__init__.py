"""Checks for marks and traces that AI tools leave, as opposed to guessing from style.

What this package can and cannot tell you
-----------------------------------------
* ``chatbot_traces`` looks for leftover chatbot text (citation codes, tracking
  links, "As an AI language model, I ...") and quotes it. Local.
* ``content_credentials`` validates C2PA Content Credentials in the PDF and in
  its JPEG pictures and names the signer. Local.
* ``openai_provenance`` asks OpenAI, with the user's own key and agreement,
  whether *pictures* in the PDF carry OpenAI's marks. The text is never sent.
* ``synthid_keyed`` tests a text for a SynthID-Text watermark **using
  watermarking keys you supply**, so only for a model you run yourself.
* ``provenance`` reads the PDF's producer / creator tool and XMP as-is.
* The *text* watermarks of Claude, ChatGPT and Gemini cannot be checked: each
  company keeps its detector private. ``providers.CANNOT_CHECK`` says why and
  where to ask for access.

A mark means "was probably processed by", never "was written by". Finding none
never means "written by a human".
"""

from typing import Dict, List, Optional

from .providers import (CANNOT_CHECK, PROVIDERS, STATUS_DETECTED, STATUS_NOT_CHECKABLE,
                        STATUS_NOT_DETECTED, list_cannot_check, list_providers)

DISCLAIMER = (
    "These checks are advisory. This program cannot check the invisible text "
    "watermarks of Claude, ChatGPT or Gemini: only the companies can read them. "
    "Finding nothing does not mean the text is human-written. A mark means a "
    "text or picture was probably processed by a tool, which can be "
    "proofreading or translation; it does not show who wrote it or whether AI "
    "use was allowed."
)


def run_watermark_checks(text: Optional[str], *, profile: Optional[str] = None,
                         pdf_path: Optional[str] = None,
                         provenance_metadata: bool = False,
                         chatbot_traces: bool = False,
                         openai_provenance: bool = False,
                         openai_api_key: Optional[str] = None) -> Optional[Dict[str, object]]:
    """Run the requested checks on one document.

    ``profile`` is the name of a stored SynthID key profile or a path to a
    profile JSON file; when given, the keyed watermark test runs on ``text``.
    ``provenance_metadata`` reads the PDF at ``pdf_path`` (when there is one)
    and validates its Content Credentials. ``openai_provenance`` is the user's
    agreement to send the PDF's pictures to OpenAI. ``chatbot_traces`` searches
    the text for leftover chatbot wording; it also runs with any other check,
    because it is local and quick. Returns ``None`` when nothing was requested.
    Never raises: a check that cannot run says so and why.
    """
    if not (profile or provenance_metadata or chatbot_traces or openai_provenance):
        return None

    from . import chatbot_traces as traces
    result: Dict[str, object] = {
        "chatbot_traces": traces.check_document(text, pdf_path),
        "checks": [],
        "cannot_check": list_cannot_check(),
        "disclaimer": DISCLAIMER,
    }
    if profile:
        from . import synthid_keyed
        result["checks"] = [synthid_keyed.check_text(text or "", profile)]
    if provenance_metadata:
        from . import content_credentials, provenance
        result["pdf_metadata"] = provenance.read_pdf_provenance(pdf_path)
        credentials = content_credentials.check_pdf(pdf_path)
        for item in credentials["items"]:  # type: ignore[union-attr]
            item["text"] = content_credentials.describe_item(item)
        result["content_credentials"] = credentials
    if openai_provenance:
        from . import openai_provenance as openai_check
        result["openai_provenance"] = openai_check.check_pdf(pdf_path, openai_api_key)
    return result


def _credential_lines(cc: Dict[str, object]) -> List[str]:
    if not cc.get("available"):
        return [f"Content Credentials (C2PA): not checked. {cc.get('detail') or ''}".strip()]
    images = cc.get("images") or {}
    items = cc.get("items") or []
    checked = images.get("checked", 0)  # type: ignore[union-attr]
    scope = f"the PDF and {checked} JPEG picture{'' if checked == 1 else 's'}"
    lines = [f"Content Credentials (C2PA): {len(items) or 'none'} found in {scope}"]  # type: ignore[arg-type]
    lines += [f"  {item.get('text')}" for item in items]  # type: ignore[union-attr]
    if images.get("not_checkable"):  # type: ignore[union-attr]
        lines.append(f"  {images['not_checkable']} other picture(s) cannot carry one: "  # type: ignore[index]
                     "making a PDF removes it from every format except JPEG.")
    lines.append(f"  {cc.get('note')}")
    return lines


def summary_lines(result: Optional[Dict[str, object]]) -> List[str]:
    """Plain-text lines describing a result, shared by every text report
    (CLI, markdown and text exports) so they all say the same thing."""
    if not isinstance(result, dict):
        return []
    lines: List[str] = []
    if isinstance(result.get("chatbot_traces"), dict):
        from .chatbot_traces import describe_lines as trace_lines
        lines += trace_lines(result["chatbot_traces"])  # type: ignore[arg-type]
    if isinstance(result.get("content_credentials"), dict):
        lines += _credential_lines(result["content_credentials"])  # type: ignore[arg-type]
    if isinstance(result.get("openai_provenance"), dict):
        from .openai_provenance import describe_lines as openai_lines
        lines += openai_lines(result["openai_provenance"])  # type: ignore[arg-type]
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
            # Results stored before credentials were validated.
            if (meta.get("c2pa") or {}).get("present") and not result.get("content_credentials"):
                lines.append("  C2PA manifest marker present (signature not validated)")
            lines.append(f"  {meta.get('note')}")
    if result.get("cannot_check"):
        lines.append("Cannot be checked: " + "; ".join(
            str(row.get("label")) for row in result["cannot_check"]) + ".")  # type: ignore[union-attr]
    if result.get("disclaimer"):
        lines.append(str(result["disclaimer"]))
    return lines


__all__ = [
    "summary_lines",
    "CANNOT_CHECK", "DISCLAIMER", "PROVIDERS",
    "STATUS_DETECTED", "STATUS_NOT_DETECTED", "STATUS_NOT_CHECKABLE",
    "list_cannot_check", "list_providers", "run_watermark_checks",
]
