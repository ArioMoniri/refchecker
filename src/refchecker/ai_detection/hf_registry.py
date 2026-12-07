"""User-added Hugging Face detectors: ``hf:<repo_id>[@revision]``.

The built-in :data:`model_manager.DETECTOR_REGISTRY` is a curated list that
goes stale as new detectors are published. This module lets a user point the
local backend at ANY Hugging Face text-classification detector by repo id,
without waiting for a release:

* :func:`search` — find candidate detectors on the Hub.
* :func:`inspect_model` — read a repo's metadata + ``config.json`` and decide
  whether it can be loaded safely with the existing engines.
* :func:`register_custom` / :func:`unregister_custom` — persist the detector in
  a per-user registry file next to the downloaded weights, so it is available
  identically to the CLI, the bulk runner and the WebUI.

Safety / honesty rules enforced here:

* **Never ``trust_remote_code``.** A repo that needs custom Python
  (``auto_map`` in its config) is refused; only architectures built into
  ``transformers`` (``*ForSequenceClassification``) or the known desklib-style
  mean-pool head are accepted.
* **Never guess which class means "AI".** A multi-class head whose labels do
  not identify the AI class unambiguously is refused unless the user states
  the index explicitly (``ai_index`` or ``human_index``).
* A user-added detector has **no calibrated threshold**: it is reported as
  uncalibrated and capped at the "medium" band until calibrated locally.
* Network access is limited to ``huggingface.co`` metadata endpoints and uses
  only the standard library. A token is read from ``HF_TOKEN`` /
  ``HUGGING_FACE_HUB_TOKEN`` for gated or private repos and is never stored.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

HF_PREFIX = "hf:"
HF_ENDPOINT = "https://huggingface.co"
_USER_REGISTRY_FILENAME = "user_detectors.json"
_HTTP_TIMEOUT = 20

# owner/name — the Hub's own charset for both parts.
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,95}/[A-Za-z0-9][A-Za-z0-9._\-]{0,95}$")
_REVISION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/]{0,127}$")

_WEIGHT_PRIORITY = ("model.safetensors", "pytorch_model.bin", "model.onnx",
                    "onnx/model.onnx")

_lock = threading.Lock()


class HFDetectorError(ValueError):
    """A Hugging Face detector could not be inspected or registered.

    ``code`` is a short machine-readable reason (``not_found``, ``gated``,
    ``needs_remote_code``, ``unsupported_architecture``, ``no_weights``,
    ``ambiguous_labels``, ``invalid_spec``, ``network_error``).
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ── Spec parsing ──────────────────────────────────────────────────────────

def is_hf_key(key: str) -> bool:
    return (key or "").strip().lower().startswith(HF_PREFIX)


def parse_spec(spec: str) -> Tuple[str, Optional[str]]:
    """Split ``hf:<owner>/<name>[@revision]`` into ``(repo_id, revision)``.

    The ``hf:`` prefix is optional here (a bare ``owner/name`` is accepted) so
    the same parser serves the CLI flag, the API body and the UI field.
    """
    raw = (spec or "").strip()
    if raw.lower().startswith(HF_PREFIX):
        raw = raw[len(HF_PREFIX):]
    # Tolerate a pasted model URL.
    raw = re.sub(r"^https?://huggingface\.co/", "", raw, flags=re.IGNORECASE).strip("/")
    revision: Optional[str] = None
    if "@" in raw:
        raw, revision = raw.split("@", 1)
        revision = revision.strip() or None
    repo = raw.strip()
    if not _REPO_RE.match(repo):
        raise HFDetectorError(
            "invalid_spec",
            f"'{spec}' is not a Hugging Face model id. Use hf:<owner>/<name> "
            "optionally followed by @<revision>.")
    if revision is not None and not _REVISION_RE.match(revision):
        raise HFDetectorError("invalid_spec", f"Invalid revision: {revision!r}")
    return repo, revision


def key_for(repo: str, revision: Optional[str] = None) -> str:
    """Registry key for a custom detector (lower-cased, like built-in keys)."""
    key = f"{HF_PREFIX}{repo.lower()}"
    if revision:
        key += f"@{revision.lower()}"
    return key


def normalize_key(spec: str) -> str:
    """Canonical registry key for any accepted spelling of a custom spec."""
    repo, revision = parse_spec(spec)
    return key_for(repo, revision)


def _dirname_for(repo: str, revision: Optional[str]) -> str:
    safe = re.sub(r"[^A-Za-z0-9._\-]+", "--", repo)
    if revision:
        safe += "@" + re.sub(r"[^A-Za-z0-9._\-]+", "-", revision)
    return "hf--" + safe


# ── HTTP (stdlib only) ────────────────────────────────────────────────────

def hf_token() -> Optional[str]:
    """Token for gated/private repos, from the environment only."""
    return (os.environ.get("HF_TOKEN")
            or os.environ.get("HUGGING_FACE_HUB_TOKEN")
            or None)


def _http_get_json(url: str, token: Optional[str] = None):
    """GET ``url`` and decode JSON. Raises :class:`HFDetectorError`."""
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "refchecker-ai-detection",
    })
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:  # noqa: S310
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            # The Hub answers 401 both for gated/private repos and — without a
            # token — for repos that do not exist, so the two cannot be told
            # apart here.
            if token:
                raise HFDetectorError(
                    "gated",
                    "Hugging Face refused access with the configured HF_TOKEN. "
                    "Accept the model's terms on huggingface.co first.") from exc
            raise HFDetectorError(
                "not_found",
                "Model not found on Hugging Face, or it is gated/private. "
                "Check the id; for a gated model accept its terms on "
                "huggingface.co and set HF_TOKEN.") from exc
        if exc.code == 404:
            raise HFDetectorError("not_found", "Model not found on Hugging Face.") from exc
        raise HFDetectorError("network_error", f"Hugging Face returned HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HFDetectorError("network_error", f"Could not reach Hugging Face: {exc}") from exc
    except ValueError as exc:
        raise HFDetectorError("network_error", "Hugging Face returned a non-JSON response.") from exc


# ── Search ────────────────────────────────────────────────────────────────

def _license_from_tags(tags) -> Optional[str]:
    for t in tags or []:
        if isinstance(t, str) and t.startswith("license:"):
            return t.split(":", 1)[1]
    return None


def search(query: str, limit: int = 20) -> List[Dict[str, object]]:
    """Search the Hub for text-classification models matching ``query``.

    Results are candidates only — nothing here says a model is a good (or
    even a real) AI-text detector. Each row is what the Hub reports.
    """
    q = (query or "").strip()
    if not q:
        return []
    limit = max(1, min(int(limit or 20), 50))
    params = urllib.parse.urlencode({
        "search": q,
        "filter": "text-classification",
        "sort": "downloads",
        "direction": "-1",
        "limit": str(limit),
    })
    data = _http_get_json(f"{HF_ENDPOINT}/api/models?{params}", hf_token())
    rows: List[Dict[str, object]] = []
    for m in data if isinstance(data, list) else []:
        repo = m.get("id") or m.get("modelId")
        if not repo:
            continue
        rows.append({
            "repo": repo,
            "key": key_for(repo),
            "downloads": m.get("downloads"),
            "likes": m.get("likes"),
            "last_modified": m.get("lastModified") or m.get("createdAt"),
            "gated": bool(m.get("gated")),
            "license": _license_from_tags(m.get("tags")),
            "pipeline_tag": m.get("pipeline_tag"),
            "library": m.get("library_name"),
        })
    return rows


# ── Inspection ────────────────────────────────────────────────────────────

def _infer_head(architectures: List[str]) -> Optional[str]:
    for arch in architectures or []:
        a = str(arch)
        if a.startswith("DesklibAIDetectionModel"):
            return "custom_mean_pool"
        if a.endswith("ForSequenceClassification"):
            return "sequence_classification"
    return None


def _label_orientation(id2label) -> Tuple[Optional[int], Optional[int], int]:
    """Return ``(ai_index, human_index, num_labels)`` inferred from labels.

    ``ai_index`` is set only when exactly one label clearly denotes AI text.
    ``human_index`` is set when exactly one label clearly denotes human text
    (used for >2-class heads, scored as ``1 − P(human)``).
    """
    if not isinstance(id2label, dict) or not id2label:
        return None, None, 0
    from .local_backend import _ai_positive_index
    try:
        norm = {int(k): str(v) for k, v in id2label.items()}
    except (TypeError, ValueError):
        return None, None, len(id2label)
    human = [i for i, lab in norm.items()
             if lab.strip().lower() in ("human", "human-written", "human_written", "real")]
    return (_ai_positive_index(norm),
            human[0] if len(human) == 1 else None,
            len(norm))


def inspect_model(spec: str) -> Dict[str, object]:
    """Fetch a repo's Hub metadata + config and describe how it would load.

    Returns a dict with the surfaced metadata (license, gated, size,
    last-modified, revision sha, architecture, labels) plus ``loadable`` and a
    ``problems`` list of ``{code, message}`` explaining anything that blocks
    registration. Raises :class:`HFDetectorError` only when the repo cannot be
    read at all (not found / gated without token / network).
    """
    repo, revision = parse_spec(spec)
    token = hf_token()
    quoted = urllib.parse.quote(repo, safe="/")
    url = f"{HF_ENDPOINT}/api/models/{quoted}"
    if revision:
        url += f"/revision/{urllib.parse.quote(revision, safe='')}"
    meta = _http_get_json(url + "?blobs=true", token)
    repo = meta.get("id") or repo  # canonical casing from the Hub

    siblings = meta.get("siblings") or []
    files = {s.get("rfilename"): (s.get("size") or 0) for s in siblings if s.get("rfilename")}
    weight_file = next((f for f in _WEIGHT_PRIORITY if f in files), None)
    total_bytes = sum(int(v or 0) for v in files.values())
    has_python = any(str(f).endswith(".py") for f in files)

    ref = urllib.parse.quote(revision or meta.get("sha") or "main", safe="")
    config: Dict[str, object] = {}
    try:
        cfg = _http_get_json(f"{HF_ENDPOINT}/{quoted}/resolve/{ref}/config.json", token)
        if isinstance(cfg, dict):
            config = cfg
    except HFDetectorError as exc:
        if exc.code != "not_found":
            raise

    architectures = [str(a) for a in (config.get("architectures") or [])]
    head = _infer_head(architectures)
    ai_index, human_index, num_labels = _label_orientation(config.get("id2label"))
    max_pos = config.get("max_position_embeddings")
    card = meta.get("cardData") or {}
    lic = card.get("license") if isinstance(card, dict) else None
    if isinstance(lic, list):
        lic = ", ".join(str(x) for x in lic)
    lic = lic or _license_from_tags(meta.get("tags"))

    problems: List[Dict[str, str]] = []
    if not config:
        problems.append({"code": "no_config", "message": "The repo has no config.json."})
    if config.get("auto_map"):
        problems.append({
            "code": "needs_remote_code",
            "message": "This model needs custom Python from its repo "
                       "(auto_map). RefChecker never runs remote code, so it "
                       "cannot be loaded."})
    if config and head is None:
        problems.append({
            "code": "unsupported_architecture",
            "message": "Unsupported architecture "
                       f"{architectures or '(none declared)'}; only "
                       "*ForSequenceClassification models are supported."})
    if weight_file is None:
        problems.append({
            "code": "no_weights",
            "message": "No model.safetensors / pytorch_model.bin / model.onnx "
                       "file found in the repo."})
    if meta.get("pipeline_tag") not in (None, "text-classification"):
        problems.append({
            "code": "not_text_classification",
            "message": f"Hub pipeline tag is '{meta.get('pipeline_tag')}', "
                       "not text-classification."})

    # Label orientation: single-logit heads need none. Anything else must
    # resolve from id2label or be stated by the user.
    needs_label_choice = False
    if head == "sequence_classification":
        if num_labels != 1 and ai_index is None and human_index is None:
            needs_label_choice = True
    warnings: List[str] = []
    if weight_file == "pytorch_model.bin":
        warnings.append("Weights are a pickle (.bin) file, loaded in "
                        "weights-only mode; a safetensors file is safer.")
    if has_python:
        warnings.append("The repo contains Python files; they are never "
                        "downloaded or executed.")
    if meta.get("pipeline_tag") is None:
        warnings.append("The repo declares no pipeline tag; it may not be a "
                        "text classifier.")

    blocking = [p for p in problems if p["code"] != "not_text_classification"] \
        if head else problems
    return {
        "repo": repo,
        "revision": revision,
        "key": key_for(repo, revision),
        "sha": meta.get("sha"),
        "pipeline_tag": meta.get("pipeline_tag"),
        "license": lic,
        "gated": bool(meta.get("gated")),
        "private": bool(meta.get("private")),
        "last_modified": meta.get("lastModified"),
        "downloads": meta.get("downloads"),
        "size_mb": int(round(total_bytes / (1024 * 1024))) if total_bytes else None,
        "weight_file": weight_file,
        "architectures": architectures,
        "model_type": config.get("model_type"),
        "id2label": config.get("id2label"),
        "num_labels": num_labels or None,
        "max_position_embeddings": max_pos if isinstance(max_pos, int) else None,
        "head": head,
        "ai_index": ai_index,
        "human_index": human_index,
        "needs_label_choice": needs_label_choice,
        "problems": problems,
        "warnings": warnings,
        "loadable": not blocking,
    }


# ── Per-user registry ─────────────────────────────────────────────────────

def user_registry_path() -> Path:
    from . import model_manager
    return model_manager.model_storage_dir() / _USER_REGISTRY_FILENAME


def load_user_registry() -> Dict[str, Dict[str, object]]:
    """Read the per-user detector registry (``{}`` when absent or corrupt)."""
    path = user_registry_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    detectors = data.get("detectors") if isinstance(data, dict) else None
    if not isinstance(detectors, dict):
        return {}
    return {str(k).lower(): v for k, v in detectors.items() if isinstance(v, dict)}


def _save_user_registry(detectors: Dict[str, Dict[str, object]]) -> None:
    path = user_registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "detectors": detectors}, indent=2),
                   encoding="utf-8")
    os.replace(tmp, path)


def get_custom(key: str) -> Optional[Dict[str, object]]:
    k = (key or "").strip().lower()
    if not k.startswith(HF_PREFIX):
        return None
    return load_user_registry().get(k)


def _max_tokens_for(info: Dict[str, object]) -> Optional[int]:
    """Usable token budget from the position-embedding size.

    RoBERTa-family models reserve two positions, so 514 → 512. Models with a
    large context keep the engine's default window cap.
    """
    mp = info.get("max_position_embeddings")
    if not isinstance(mp, int) or mp <= 0:
        return None
    if str(info.get("model_type") or "").lower() in ("roberta", "xlm-roberta", "longformer"):
        mp -= 2
    return mp if mp < 768 else None


def register_custom(spec: str, *, ai_index: Optional[int] = None,
                    human_index: Optional[int] = None,
                    label: Optional[str] = None,
                    info: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    """Validate ``spec`` against the Hub and persist it in the user registry.

    ``ai_index`` / ``human_index`` are the explicit class-orientation
    overrides (mutually exclusive). Raises :class:`HFDetectorError` with a
    specific ``code`` when the model cannot be used. Returns the stored
    registry entry.
    """
    if ai_index is not None and human_index is not None:
        raise HFDetectorError("invalid_spec",
                              "Give either ai_index or human_index, not both.")
    info = info or inspect_model(spec)
    blocking = [p for p in info["problems"]
                if not (p["code"] == "not_text_classification" and info.get("head"))]
    if blocking:
        raise HFDetectorError(blocking[0]["code"], blocking[0]["message"])

    num_labels = info.get("num_labels") or 0
    resolved_ai = ai_index if ai_index is not None else info.get("ai_index")
    resolved_human = human_index
    if resolved_ai is None and resolved_human is None:
        resolved_human = info.get("human_index") if num_labels and num_labels > 2 else None
    for name, idx in (("ai_index", ai_index), ("human_index", human_index)):
        if idx is None:
            continue
        if idx < 0 or (num_labels and idx >= num_labels):
            raise HFDetectorError(
                "invalid_spec", f"{name}={idx} is outside this model's "
                                f"{num_labels} classes.")
    if info.get("needs_label_choice") and resolved_ai is None and resolved_human is None:
        raise HFDetectorError(
            "ambiguous_labels",
            "Cannot tell which output class means 'AI-generated' from this "
            f"model's labels ({info.get('id2label') or 'none declared'}). "
            "Check the model card and pass the AI class index explicitly.")

    repo = str(info["repo"])
    revision = info.get("revision")
    key = key_for(repo, revision if isinstance(revision, str) else None)
    entry: Dict[str, object] = {
        "key": key,
        "repo": repo,
        "revision": revision,
        "sha": info.get("sha"),
        "arch": info.get("model_type") or "unknown",
        "head": info.get("head"),
        "size_mb": info.get("size_mb"),
        "tier": 1,
        "threshold": None,
        "threshold_source": None,
        "license": info.get("license") or "not declared",
        "raid_note": "User-added from Hugging Face — not reviewed by "
                     "RefChecker; uncalibrated until you calibrate it.",
        "installable": True,
        "heavy": False,
        "legacy": False,
        "custom": True,
        "gated": bool(info.get("gated")),
        "last_modified": info.get("last_modified"),
        "label": (label or repo),
        "dirname": _dirname_for(repo, revision if isinstance(revision, str) else None),
    }
    if resolved_ai is not None:
        entry["ai_index"] = int(resolved_ai)
    if resolved_human is not None:
        entry["human_index"] = int(resolved_human)
    mt = _max_tokens_for(info)
    if mt:
        entry["max_tokens"] = mt

    with _lock:
        detectors = load_user_registry()
        detectors[key] = entry
        _save_user_registry(detectors)
    return entry


def unregister_custom(key: str) -> bool:
    """Remove a custom detector from the user registry. True if it existed."""
    k = (key or "").strip().lower()
    with _lock:
        detectors = load_user_registry()
        if k not in detectors:
            return False
        del detectors[k]
        _save_user_registry(detectors)
    return True
