"""SynthID key profiles.

A profile describes one watermarking configuration::

    {
      "name": "my-model",
      "tokenizer": "org/model",          # Hugging Face id or a local directory
      "keys": [654, 400, 836, ...],      # one per tournament layer (the depth)
      "ngram_len": 5,
      "context_history_size": 1024,      # optional
      "sampling_table_size": 65536,      # optional
      "sampling_table_seed": 0,          # optional
      "alpha": 0.001                     # optional significance level
    }

The keys are the secret: anyone holding them can both detect and forge the
watermark. Profiles are stored as owner-readable files and their keys are
never returned by the API, printed, or logged — only a short fingerprint is.
"""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

DEFAULT_ALPHA = 1e-3
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_MAX_KEYS = 64


class ProfileError(ValueError):
    """A key profile is missing, unreadable or invalid."""


def profiles_dir() -> Path:
    env = os.environ.get("REFCHECKER_WATERMARK_PROFILE_DIR")
    if env:
        return Path(env)
    cache = os.environ.get("REFCHECKER_CACHE_DIR")
    if cache:
        return Path(cache) / "watermark-profiles"
    return Path.home() / ".cache" / "refchecker" / "watermark-profiles"


def _int_field(data: Dict, name: str, default: Optional[int], lo: int, hi: int) -> int:
    value = data.get(name, default)
    if value is None:
        raise ProfileError(f"'{name}' is required.")
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileError(f"'{name}' must be an integer.")
    if not lo <= value <= hi:
        raise ProfileError(f"'{name}' must be between {lo} and {hi}.")
    return value


def validate_profile(data: object, *, name: Optional[str] = None) -> Dict[str, object]:
    """Return a normalised copy of ``data`` or raise :class:`ProfileError`."""
    if not isinstance(data, dict):
        raise ProfileError("A profile must be a JSON object.")
    tokenizer = data.get("tokenizer")
    if not isinstance(tokenizer, str) or not tokenizer.strip():
        raise ProfileError("'tokenizer' (a Hugging Face id or local path) is required.")
    keys = data.get("keys")
    if (not isinstance(keys, list) or not keys or len(keys) > _MAX_KEYS
            or any(isinstance(k, bool) or not isinstance(k, int) for k in keys)):
        raise ProfileError(f"'keys' must be a list of 1–{_MAX_KEYS} integers (one per layer).")
    if any(not -(2 ** 63) <= k < 2 ** 63 for k in keys):
        raise ProfileError("'keys' must fit in 64-bit integers.")
    alpha = data.get("alpha", DEFAULT_ALPHA)
    if isinstance(alpha, bool) or not isinstance(alpha, (int, float)) or not 0 < alpha < 0.5:
        raise ProfileError("'alpha' must be a number between 0 and 0.5.")
    profile_name = str(name or data.get("name") or "").strip()
    if not _NAME_RE.match(profile_name):
        raise ProfileError("A profile needs a 'name' of letters, digits, '.', '_' or '-'.")
    return {
        "name": profile_name,
        "tokenizer": tokenizer.strip(),
        "keys": [int(k) for k in keys],
        "ngram_len": _int_field(data, "ngram_len", None, 2, 16),
        "context_history_size": _int_field(data, "context_history_size", 1024, 1, 65536),
        "sampling_table_size": _int_field(data, "sampling_table_size", 2 ** 16, 2, 2 ** 24),
        "sampling_table_seed": _int_field(data, "sampling_table_seed", 0, 0, 2 ** 63 - 1),
        "alpha": float(alpha),
    }


def fingerprint(profile: Dict[str, object]) -> str:
    """Short, non-reversible id of a profile's watermarking parameters."""
    material = json.dumps([profile["keys"], profile["ngram_len"],
                           profile["sampling_table_size"], profile["sampling_table_seed"]])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def public_view(profile: Dict[str, object]) -> Dict[str, object]:
    """What may be shown about a profile — everything except the keys."""
    return {
        "name": profile["name"],
        "tokenizer": profile["tokenizer"],
        "ngram_len": profile["ngram_len"],
        "depth": len(profile["keys"]),  # type: ignore[arg-type]
        "context_history_size": profile["context_history_size"],
        "sampling_table_size": profile["sampling_table_size"],
        "alpha": profile["alpha"],
        "fingerprint": fingerprint(profile),
    }


def _path_for(name: str) -> Path:
    if not _NAME_RE.match(name or ""):
        raise ProfileError("Invalid profile name.")
    return profiles_dir() / f"{name}.json"


def load_profile(ref: str) -> Dict[str, object]:
    """Load a profile by stored name, or from a path to a JSON file.

    A bare name always means a stored profile; a path must contain a directory
    separator or end in ``.json`` (so ``./lab.json``, never a file that merely
    shares a stored profile's name).
    """
    ref = (ref or "").strip()
    if not ref:
        raise ProfileError("No watermark profile given.")
    candidate = Path(os.path.expanduser(ref))
    looks_like_path = os.sep in ref or "/" in ref or ref.lower().endswith(".json")
    if _NAME_RE.match(ref) and not looks_like_path:
        path, name = _path_for(ref), ref
    else:
        path, name = candidate, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProfileError(f"Watermark profile not found: {ref}") from None
    except (OSError, ValueError) as exc:
        raise ProfileError(f"Could not read watermark profile {ref}: {type(exc).__name__}") from None
    if name is None and isinstance(data, dict) and not data.get("name"):
        stem = re.sub(r"[^A-Za-z0-9._\-]+", "-", path.stem).strip("-.") or "profile"
        data = dict(data, name=stem[:64])
    return validate_profile(data, name=name)


def save_profile(data: object, *, name: Optional[str] = None) -> Dict[str, object]:
    """Validate and store a profile; returns its public view."""
    profile = validate_profile(data, name=name)
    path = _path_for(str(profile["name"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(profile, fh, indent=2)
    os.replace(tmp, path)
    return public_view(profile)


def delete_profile(name: str) -> bool:
    path = _path_for(name)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def list_profiles() -> List[Dict[str, object]]:
    """Public views of every stored, valid profile."""
    out: List[Dict[str, object]] = []
    try:
        files = sorted(profiles_dir().glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            out.append(public_view(load_profile(f.stem)))
        except ProfileError:
            continue
    return out
