"""Which watermark checks can run, and which cannot and why.

``PROVIDERS`` lists only checks that can actually run. ``CANNOT_CHECK`` says,
for each company, what it marks and why this program cannot read the mark. No
address is ever guessed: a company appears in ``PROVIDERS`` only when it has
published how its detector is called.

Sources (read December 2026):
  Claude    https://support.claude.com/en/articles/16266773-how-claude-marks-ai-generated-content
  OpenAI    https://developers.openai.com/api/docs/guides/content-provenance
            https://help.openai.com/en/articles/8912793-provenance-signals-in-content-processed-by-openai-tools
  Google    https://docs.cloud.google.com/gemini/platform/models/safety/verify-ai
"""

from typing import Dict, List

STATUS_DETECTED = "detected"
STATUS_NOT_DETECTED = "not_detected"
STATUS_NOT_CHECKABLE = "not_checkable"

PROVIDERS: Dict[str, Dict[str, object]] = {
    "synthid-keyed": {
        "label": "SynthID-Text (your own keys)",
        "available": True,
        "description": (
            "Tests text for the open-source SynthID-Text watermark using a key "
            "profile you supply (tokenizer, keys, n-gram length). Applies only "
            "to models watermarked with those keys — for example a model you "
            "host yourself. It does not detect the watermark in text from "
            "Gemini, Claude or any other hosted product."),
    },
    "openai-images": {
        "label": "OpenAI marks in pictures (your own OpenAI key)",
        "available": True,
        "description": (
            "Sends the pictures in the PDF, never its text, to OpenAI's Content "
            "Provenance API, which looks for OpenAI's Content Credential and "
            "SynthID image watermark. Needs your OpenAI API key and agreement."),
    },
}

#: What a reader might expect this program to check, and why it cannot.
CANNOT_CHECK: List[Dict[str, str]] = [
    {
        "key": "claude-text",
        "label": "Claude's text watermark",
        "reason": (
            "Text from current Claude models carries an invisible watermark. Only Anthropic can "
            "read it. Its detector is in private preview for approved organisations, such as "
            "educational organisations, media and independent researchers, and how to call it is not published."),
        "link": "https://support.claude.com/en/articles/16266773-how-claude-marks-ai-generated-content",
        "link_label": "Request access from Anthropic",
    },
    {
        "key": "openai-text",
        "label": "ChatGPT's text watermark",
        "reason": (
            "ChatGPT marks its text only in the EU, and other OpenAI customers can switch marking on. "
            "OpenAI gives its text detector only to approved research and academic organisations."),
        "link": "https://help.openai.com/en/articles/8912793-provenance-signals-in-content-processed-by-openai-tools",
        "link_label": "Request access from OpenAI",
    },
    {
        "key": "gemini-text",
        "label": "Gemini's text watermark (SynthID)",
        "reason": (
            "Google marks text from the Gemini app, but its public SynthID Detector accepts "
            "pictures, video and audio only, not text."),
        "link": "https://synthid.com",
        "link_label": "About SynthID Detector",
    },
]


def list_providers() -> List[Dict[str, object]]:
    """Provider roster for the CLI / API / UI."""
    return [{"key": key, "label": p["label"], "available": bool(p["available"]),
             "description": p["description"]}
            for key, p in PROVIDERS.items()]


def list_cannot_check() -> List[Dict[str, str]]:
    return [dict(row) for row in CANNOT_CHECK]
