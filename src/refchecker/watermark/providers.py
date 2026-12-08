"""The watermark provider roster: only detectors that can actually run.

Vendor detectors (Google SynthID Detector, Anthropic, OpenAI) are not listed.
Their detection access is granted by each vendor and is not public, so there
is nothing to call; the shared disclaimer says so in words instead.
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
            "Gemini or any other hosted product."),
    },
}


def list_providers() -> List[Dict[str, object]]:
    """Provider roster for the CLI / API / UI."""
    return [{"key": key, "label": p["label"], "available": bool(p["available"]),
             "description": p["description"]}
            for key, p in PROVIDERS.items()]
