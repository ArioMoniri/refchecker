"""The watermark provider roster.

Vendor providers are listed so their absence is explicit. They have no
adapter and no endpoint here: detection access is granted by each vendor and
nothing about it is public, so there is nothing honest to call.
"""

from typing import Dict, List

STATUS_DETECTED = "detected"
STATUS_NOT_DETECTED = "not_detected"
STATUS_NOT_CHECKABLE = "not_checkable"
STATUS_DISABLED = "disabled"

VENDOR_ACCESS_MESSAGE = "requires vendor-approved access — not publicly available"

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
    "google-synthid": {
        "label": "Google SynthID Detector (Gemini text)",
        "available": False,
        "description": (
            "Google's detector for text watermarked by its own products. "
            "The keys are private and the hosted detector is access-limited."),
    },
    "anthropic": {
        "label": "Anthropic (Claude text)",
        "available": False,
        "description": "No publicly available watermark or provenance detection API.",
    },
    "openai": {
        "label": "OpenAI (ChatGPT text)",
        "available": False,
        "description": "No publicly available text-watermark detection API.",
    },
}


def list_providers() -> List[Dict[str, object]]:
    """Provider roster for the CLI / API / UI.

    Unavailable providers carry ``status: disabled`` and the exact reason.
    """
    rows = []
    for key, p in PROVIDERS.items():
        row = {"key": key, "label": p["label"], "available": bool(p["available"]),
               "description": p["description"]}
        if not p["available"]:
            row["status"] = STATUS_DISABLED
            row["reason"] = VENDOR_ACCESS_MESSAGE
        rows.append(row)
    return rows
