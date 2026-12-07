"""Per-detector threshold calibration on known human-written text.

A detector's raw score is not comparable across models, so a single shared
"high" cut (the old uniform 0.85) is meaningless: on the same human text one
model may sit at 0.02 and another at 0.99. The defensible way to set a cut is
to fix a **false-positive rate on human text from the user's own domain** and
read the threshold off the score distribution.

:func:`calibrate_detector` scores a user-supplied corpus of known-human text
(ideally prose written before 2022, from the same field and genre as the
manuscripts being checked) and stores the score thresholds at 1 % and 0.1 %
false-positive rate, with provenance, next to the downloaded weights.
:func:`model_manager.effective_threshold` then prefers that calibration over
any model-card value.

What calibration does and does not establish:

* It bounds how often this detector flags **human text like the calibration
  corpus** at the "high" band. It says nothing about how much AI text the
  detector catches.
* A threshold at false-positive rate ``f`` needs at least ``1 / f`` samples to
  be estimable at all (100 for 1 %, 1000 for 0.1 %). Below that the threshold
  is left unset rather than extrapolated.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence

from .base import iter_windows, prepared_text, should_abstain

logger = logging.getLogger(__name__)

_CALIBRATION_FILENAME = "detector_calibration.json"
_TEXT_SUFFIXES = (".txt", ".md", ".text")
_lock = threading.Lock()

#: Minimum number of human samples needed to estimate a threshold at each
#: false-positive rate (``1 / fpr``).
MIN_SAMPLES_FPR_1 = 100
MIN_SAMPLES_FPR_0_1 = 1000


class CalibrationError(ValueError):
    """Calibration could not be performed (bad corpus, too few samples…)."""


def calibration_path() -> Path:
    from . import model_manager
    return model_manager.model_storage_dir() / _CALIBRATION_FILENAME


def load_calibrations() -> Dict[str, Dict[str, object]]:
    try:
        data = json.loads(calibration_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    cals = data.get("calibrations") if isinstance(data, dict) else None
    return cals if isinstance(cals, dict) else {}


def get_calibration(key: str) -> Optional[Dict[str, object]]:
    cal = load_calibrations().get((key or "").strip().lower())
    return cal if isinstance(cal, dict) else None


def _save(cals: Dict[str, Dict[str, object]]) -> None:
    path = calibration_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "calibrations": cals}, indent=2),
                   encoding="utf-8")
    os.replace(tmp, path)


def save_calibration(key: str, calibration: Dict[str, object]) -> None:
    with _lock:
        cals = load_calibrations()
        cals[(key or "").strip().lower()] = calibration
        _save(cals)


def clear_calibration(key: str) -> bool:
    k = (key or "").strip().lower()
    with _lock:
        cals = load_calibrations()
        if k not in cals:
            return False
        del cals[k]
        _save(cals)
    return True


# ── Corpus reading ────────────────────────────────────────────────────────

def read_corpus(paths: Sequence[str]) -> List[str]:
    """Read known-human documents from files and/or directories.

    A directory is walked recursively for ``.txt`` / ``.md`` files (one
    document each). A ``.jsonl`` file contributes one document per line, read
    from its ``text`` field. Any other file is read as one plain-text document.
    """
    docs: List[str] = []
    for raw in paths or []:
        p = Path(os.path.expanduser(str(raw)))
        if p.is_dir():
            files = sorted(f for f in p.rglob("*")
                           if f.is_file() and f.suffix.lower() in _TEXT_SUFFIXES + (".jsonl",))
        elif p.is_file():
            files = [p]
        else:
            raise CalibrationError(f"No such file or directory: {raw}")
        for f in files:
            try:
                content = f.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                raise CalibrationError(f"Cannot read {f}: {exc}") from exc
            if f.suffix.lower() == ".jsonl":
                for line in content.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    text = row.get("text") if isinstance(row, dict) else None
                    if isinstance(text, str) and text.strip():
                        docs.append(text)
            elif content.strip():
                docs.append(content)
    return docs


# ── Threshold maths ───────────────────────────────────────────────────────

def threshold_at_fpr(scores: Sequence[float], fpr: float) -> Optional[float]:
    """Smallest cut ``t`` such that at most ``fpr`` of ``scores`` are ``>= t``.

    Returns ``None`` when there are too few samples to estimate that rate
    (fewer than ``1 / fpr``). The cut is placed just above the score of the
    highest sample that must NOT be flagged, so the empirical false-positive
    rate on the calibration set is ``<= fpr`` even with ties.
    """
    n = len(scores)
    if n == 0 or fpr <= 0 or n < math.ceil(1.0 / fpr):
        return None
    ordered = sorted(float(s) for s in scores)
    allowed = int(math.floor(fpr * n))          # samples permitted above the cut
    # The (n - allowed)-th smallest score is the highest one that must stay
    # below the threshold.
    boundary = ordered[n - allowed - 1]
    cut = math.nextafter(boundary, math.inf)
    return min(cut, 1.0) if boundary < 1.0 else None


def _document_units(text: str) -> List[str]:
    body, _wc = prepared_text(text)
    if should_abstain(body):
        return []
    return [w for w in iter_windows(body) if should_abstain(w) is None]


def calibrate_scores(document_scores: Sequence[float],
                     window_scores: Sequence[float]) -> Dict[str, object]:
    """Turn human-text scores into thresholds, choosing the sampling unit.

    Document-level mean scores are what the detector's band is computed from,
    so they are preferred when there are enough documents. Otherwise the
    individual window scores are used: a single window varies more than a
    document mean, so a window-level cut is the more conservative of the two.
    """
    if len(document_scores) >= MIN_SAMPLES_FPR_1:
        unit, scores = "document", list(document_scores)
    elif len(window_scores) >= MIN_SAMPLES_FPR_1:
        unit, scores = "window", list(window_scores)
    else:
        raise CalibrationError(
            f"Need at least {MIN_SAMPLES_FPR_1} assessable human samples to "
            f"estimate a 1% false-positive threshold; got "
            f"{len(document_scores)} documents / {len(window_scores)} text "
            "windows (each window needs ~300+ words of prose).")
    t1 = threshold_at_fpr(scores, 0.01)
    t01 = threshold_at_fpr(scores, 0.001)
    ordered = sorted(scores)
    return {
        "unit": unit,
        "n_samples": len(scores),
        "n_documents": len(document_scores),
        "n_windows": len(window_scores),
        "threshold_fpr_1": t1,
        "threshold_fpr_0_1": t01,
        "human_score_median": ordered[len(ordered) // 2],
        "human_score_max": ordered[-1],
    }


def calibrate_detector(key: str, paths: Sequence[str], *,
                       scorer: Optional[Callable[[str], float]] = None,
                       corpus_note: Optional[str] = None,
                       progress: Optional[Callable[[int, int], None]] = None,
                       save: bool = True) -> Dict[str, object]:
    """Calibrate detector ``key`` on the known-human corpus at ``paths``.

    ``scorer`` (text → score in [0, 1]) is injectable for tests; by default the
    installed detector's own engine is used. Returns the stored calibration
    record. Raises :class:`CalibrationError` when the corpus is unusable.
    """
    from . import model_manager

    entry = model_manager.get_detector(key)
    if not entry:
        raise CalibrationError(f"Unknown detector: {key}")
    k = str(entry["key"])
    docs = read_corpus(paths)
    if not docs:
        raise CalibrationError("The calibration corpus contains no text.")

    if scorer is None:
        if not entry.get("installable"):
            raise CalibrationError(f"Detector {k!r} is not runnable in this build.")
        if not model_manager.is_detector_installed(k):
            raise CalibrationError(f"Detector {k!r} is not installed.")
        from . import local_backend
        engine = local_backend.load(k)
        scorer = engine.score

    units_per_doc = [_document_units(d) for d in docs]
    total = sum(len(u) for u in units_per_doc)
    done = 0
    doc_scores: List[float] = []
    window_scores: List[float] = []
    for units in units_per_doc:
        if not units:
            continue
        scores = []
        for w in units:
            scores.append(float(scorer(w)))
            done += 1
            if progress:
                progress(done, total)
        window_scores.extend(scores)
        doc_scores.append(sum(scores) / len(scores))

    stats = calibrate_scores(doc_scores, window_scores)
    record: Dict[str, object] = {
        "detector": k,
        "repo": entry.get("repo"),
        "revision": entry.get("sha") or entry.get("revision"),
        "calibrated_at": datetime.now(timezone.utc).isoformat(),
        "corpus": corpus_note or ", ".join(str(p) for p in paths),
        "documents_read": len(docs),
        **stats,
    }
    if record["threshold_fpr_1"] is None:
        raise CalibrationError(
            "Every calibration sample scored at the maximum; this detector "
            "cannot separate this corpus at a 1% false-positive rate.")
    if save:
        save_calibration(k, record)
    return record


def describe(calibration: Dict[str, object]) -> str:
    """One-line provenance string for a calibration record."""
    return (f"calibrated at 1% FPR on {calibration.get('n_samples')} human "
            f"{calibration.get('unit')}s, {str(calibration.get('calibrated_at'))[:10]}")
