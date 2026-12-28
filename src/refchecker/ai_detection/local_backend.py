"""Local calibrated detector backend (default engine).

Runs the desklib ``ai-text-detector-v1.01`` model (DeBERTa-v3, MIT) entirely
offline.  The default model ships **safetensors**, so it runs via
``transformers`` + ``torch``; the ``onnxruntime`` path is used only when a
``model.onnx`` (with a classifier head) is present.  All ML imports are lazy
and wrapped — a missing dependency or un-downloaded model yields an
"unavailable" result, never a crash.

Scoring is windowed (>= ~350-word windows, 50 % overlap).  The document score
is the **mean** of window probabilities (a conservative aggregate — taking the
max over many windows would inflate false positives).  A span is surfaced only
when it AND an overlapping neighbour both clear the high threshold, so single
noisy windows never produce an accusation.
"""

from __future__ import annotations

import logging
import threading
from typing import Dict, List, Optional

from .base import (
    AIDetectionResult,
    DetectionBackend,
    SuspectSpan,
    BAND_MEDIUM,
    HIGH_THRESHOLD,
    OPERATING_POINT,
    DISCLAIMER,
    BAND_HIGH,
    UNCALIBRATED_NOTE,
    band_for_threshold,
    band_from_probability,
    band_rank,
    operating_point_text,
    is_english,
    iter_windows,
    make_inconclusive,
    make_unavailable,
    prepared_text,
    record_detection_usage,
    should_abstain,
    truncate_quote,
)
from . import model_manager

logger = logging.getLogger(__name__)

_MAX_TOKENS = 768  # per-window truncation for the encoder

# Module-level model cache so we load weights once per process. Guarded by a
# lock because concurrent batch checks call _get_engine() from multiple
# asyncio.to_thread worker threads.
_engine = None
_engine_lock = threading.Lock()

# Per-detector engine cache for the multi-detector (R61) path. Keyed by
# detector key; the default 'desklib' key shares the legacy ``_engine`` above
# so an already-loaded default model is reused. Same double-checked-locking
# discipline as _get_engine to avoid loading the same weights twice under a
# cold-start batch.
_engines: Dict[str, object] = {}


def _ai_positive_index(id2label: Optional[Dict]) -> Optional[int]:
    """Pick the logit index whose label denotes AI/generated text.

    Returns the index, or None if it cannot be determined unambiguously (e.g.
    ``LABEL_0``/``LABEL_1``). Callers MUST abstain rather than guess when this
    returns None — guessing can invert the score and flag human text as AI,
    the worst possible honesty failure for this feature.
    """
    if not id2label:
        return None
    keys = ("fake", "generated", "machine", "llm", "gpt", "synthetic", "chatgpt")
    matches = []
    for idx, label in id2label.items():
        lab = str(label).strip().lower()
        if lab == "ai" or lab.startswith(("ai-", "ai_", "ai ")) or any(k in lab for k in keys):
            matches.append(int(idx))
    return matches[0] if len(matches) == 1 else None


def _human_index(id2label: Optional[Dict]) -> Optional[int]:
    """Index of the single class that denotes human-written text, or None.

    Used for >2-class detectors (human / ai / ai-edited / humanized …), whose
    headline score is ``1 − P(human)``. Like :func:`_ai_positive_index` this
    returns None rather than guess when the labels are not explicit.
    """
    if not id2label:
        return None
    matches = []
    for idx, label in id2label.items():
        lab = str(label).strip().lower().replace("-", "_").replace(" ", "_")
        if lab in ("human", "human_written", "real", "human_text"):
            matches.append(int(idx))
    return matches[0] if len(matches) == 1 else None


def _token_budget(config, hint=None) -> int:
    """Per-window token cap that this encoder can actually accept.

    The default 768-token window overflows encoders with 512 learned positions
    (RoBERTa reports 514 and reserves two), which raises an index error inside
    the embedding layer. Clamp to the model's own limit; an explicit registry
    ``max_tokens`` wins when it is smaller.
    """
    budget = _MAX_TOKENS
    max_pos = getattr(config, "max_position_embeddings", None)
    if isinstance(max_pos, int) and max_pos > 0:
        model_type = str(getattr(config, "model_type", "") or "").lower()
        reserved = 2 if model_type in ("roberta", "xlm-roberta", "longformer", "camembert") else 0
        budget = min(budget, max_pos - reserved)
    if isinstance(hint, int) and hint > 0:
        budget = min(budget, hint)
    return max(16, budget)


class NotEnoughMemory(MemoryError):
    """The detector's model would not fit in the memory that is free."""


def available_memory_mb() -> Optional[int]:
    """Free memory in MB, or None when the system does not tell us cheaply."""
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            free = next(int(line.split()[1]) // 1024 for line in fh if line.startswith("MemAvailable"))
        try:                                    # a container may be allowed less
            with open("/sys/fs/cgroup/memory.max", encoding="ascii") as fh:
                limit = fh.read().strip()
            with open("/sys/fs/cgroup/memory.current", encoding="ascii") as fh:
                used = int(fh.read())
            if limit != "max":
                free = min(free, max(0, int(limit) - used) // (1024 * 1024))
        except (OSError, ValueError):
            pass
        return free
    except (OSError, ValueError, StopIteration):
        pass
    try:
        import ctypes

        class _Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in
                ("total", "avail", "total_page", "avail_page", "total_virt", "avail_virt", "avail_ext")]

        status = _Status(length=ctypes.sizeof(_Status))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return int(status.avail // (1024 * 1024))
    except Exception:  # noqa: BLE001 — not Windows
        pass
    return None


def _needed_memory_mb(model_dir) -> int:
    """Rough need: the checkpoint is held twice while it is copied into the
    model, plus working room."""
    from pathlib import Path as _Path
    sizes = [p.stat().st_size for name in ("model.onnx", "model.safetensors", "pytorch_model.bin")
             if (p := _Path(str(model_dir)) / name).is_file()]
    return int(max(sizes) / (1024 * 1024) * 2) + 400 if sizes else 0


def _make_room(key: str, model_dir) -> None:
    """Refuse to load a model that will not fit, because running out of memory
    ends the whole program. Other loaded detectors are dropped first."""
    global _engine
    need = _needed_memory_mb(model_dir)
    free = available_memory_mb()
    if free is None or need <= free:
        return
    if _engines or _engine is not None:         # caller holds _engine_lock
        import gc
        _engines.clear()
        _engine = None
        gc.collect()
        free = available_memory_mb() or free
    if need > free:
        raise NotEnoughMemory(
            f"{key} needs about {need / 1024:.1f} GB of free memory and {free / 1024:.1f} GB is free. "
            "Close other programs, or pick a smaller detector.")


def failure_reason(exc: BaseException, default: str) -> str:
    """``not_enough_memory`` for every way a model runs out of memory."""
    text = str(exc).lower()
    if isinstance(exc, MemoryError) or "not enough memory" in text or "out of memory" in text:
        return "not_enough_memory"
    return default


def wrong_language(entry: Optional[Dict], body: str) -> bool:
    """The built-in detectors were trained on English only. What a user-added
    detector was trained on is not known here, so it is allowed to run."""
    return not (entry or {}).get("custom") and not is_english(body)


class LocalDetectorBackend(DetectionBackend):
    name = "local"

    def __init__(self, check_id=None, detector: Optional[str] = None):
        # ``detector`` selects WHICH installed local detector runs: a built-in
        # registry key or a user-added ``hf:<repo>`` one. Unknown keys are kept
        # so detect() can report them honestly instead of silently running the
        # default model under another name.
        requested = (detector or "").strip()
        entry = model_manager.get_detector(requested) if requested else None
        if requested and entry is None:
            self.detector_key = requested.lower()
            self._entry: Optional[Dict] = None
        else:
            self._entry = entry or model_manager.get_detector(model_manager.DEFAULT_DETECTOR)
            self.detector_key = str(self._entry["key"])
        repo = (self._entry or {}).get("repo") or self.detector_key
        self.model_version = f"local:{repo}"
        self.check_id = check_id

    def _installed(self) -> bool:
        if self._entry is None or not self._entry.get("installable"):
            return False
        return model_manager.is_detector_installed(self.detector_key)

    @property
    def available(self) -> bool:
        return self._installed() and model_manager.deps_available()

    def detect(self, text: str, *, title: Optional[str] = None) -> AIDetectionResult:
        body, wc = prepared_text(text)
        if self._entry is None:
            return make_unavailable("unknown_detector", self.name, wc,
                                    detail=f"No such detector: {self.detector_key}")
        if not self._entry.get("installable"):
            return make_unavailable("detector_not_runnable", self.name, wc)
        if not self._installed():
            return make_unavailable("model_not_installed", self.name, wc)
        if not model_manager.deps_available():
            return make_unavailable("deps_not_installed", self.name, wc)
        reason = should_abstain(body)
        if not reason and wrong_language(self._entry, body):
            reason = "unsupported_language"
        if reason:
            return make_inconclusive(reason, self.name, wc)

        # This detector's own "high" cut: a user calibration, else a model-card
        # low-FPR operating point, else None → uncalibrated, capped at medium.
        eff = model_manager.effective_threshold(self.detector_key)
        high_cut = eff["high"]

        try:
            engine = (_get_engine() if self.detector_key == model_manager.DEFAULT_DETECTOR
                      else load(self.detector_key))
        except Exception as exc:  # noqa: BLE001
            detail = _format_load_error(exc)
            logger.warning("Local detector load failed: %s", detail)
            try:
                from . import diagnostics
                diagnostics.record({"event": "model_load_failed", "detail": detail})
            except Exception:  # noqa: BLE001
                pass
            return make_unavailable(failure_reason(exc, "model_load_failed"), self.name, wc,
                                    detail=str(exc) if isinstance(exc, NotEnoughMemory) else detail)

        # Only score windows that independently clear the SAME reliability
        # floors the document had to clear (>= MIN_WORDS prose, non-prose
        # fraction <= the abstain threshold). This prevents an equation- /
        # citation-dense window inside an otherwise-prose manuscript from
        # being scored and surfaced as a flagged passage — detectors are
        # documented as unreliable on exactly that terrain.
        # Keep each retained window's ORIGINAL position so span corroboration
        # can require *physical* adjacency (overlap), not just list adjacency
        # after non-prose windows were dropped.
        kept = [(i, w) for i, w in enumerate(iter_windows(body)) if should_abstain(w) is None]
        if not kept:
            return make_inconclusive("insufficient_signal", self.name, wc)
        orig_idx = [i for i, _ in kept]
        windows = [w for _, w in kept]
        try:
            probs = [engine.score(w) for w in windows]
        except Exception as exc:  # noqa: BLE001
            detail = _format_load_error(exc)
            logger.warning("Local detector inference failed: %s", detail)
            return make_unavailable(failure_reason(exc, "inference_failed"), self.name, wc, detail=detail)

        doc_score = round(sum(probs) / len(probs), 3)
        raw_band = band_for_threshold(doc_score, high_cut)
        band = raw_band
        # Did the "no calibrated threshold" cap hold this result at medium?
        # (It would have been 'high' under the old shared heuristic cut.)
        capped_uncalibrated = (
            high_cut is None and doc_score >= HIGH_THRESHOLD and len(windows) >= 2
        )
        # A standalone 'high' document band requires >= 2 assessable windows
        # (the mean already needed broad agreement to clear HIGH_THRESHOLD). A
        # lone high-scoring window stays advisory — cap it at medium so a single
        # noisy window never drives a 'high' verdict. (Span surfacing applies a
        # stricter physical-adjacency rule on top of this; see _agreeing_spans.)
        if band == BAND_HIGH and len(windows) < 2:
            band = BAND_MEDIUM
        # When that cap lowered the band, suppress the surfaced score so the UI
        # never shows "Medium · score 90" — reading a number higher than the
        # (capped) band is confusing dissonance. Mirrors the LLM backend.
        surfaced_score = None if band_rank(band) < band_rank(raw_band) else doc_score

        # Local inference is free and is NOT an LLM call. Do not record the
        # processed word count as input_tokens — doing so inflated the usage
        # meter (e.g. "13k tokens · 2 LLM calls · $0.0000"), which read as paid
        # API usage that should match a provider console but never would. The
        # AI-detection result panel already surfaces that the local model ran;
        # the cost/token meter is for PAID LLM work only.

        # Passages are surfaced against the detector's own cut when it has
        # one; an uncalibrated detector falls back to the shared heuristic for
        # passage highlighting only (the document band stays capped).
        span_cut = high_cut if high_cut is not None else HIGH_THRESHOLD
        spans = (_agreeing_spans(windows, probs, orig_idx, span_cut)
                 if band_rank(band) >= band_rank(BAND_MEDIUM) else [])

        # Descriptive visualisation payloads (donut distribution, per-page
        # bands, representative sentences). Best-effort — never fail the result.
        dist = per_page = top_ai = top_human = None
        try:
            dist, per_page, top_ai, top_human = _viz_payloads(engine, body, windows, probs, orig_idx)
        except Exception as exc:  # noqa: BLE001
            logger.debug("AI-detection viz payload skipped: %s", exc)

        return AIDetectionResult(
            band=band,
            overall_score=surfaced_score,
            confidence="medium",
            summary=_summary(band, surfaced_score, len(windows))
            + (" " + UNCALIBRATED_NOTE if high_cut is None else ""),
            spans=spans,
            backend_used=self.name,
            model_version=self.model_version,
            operating_point=operating_point_text(high_cut, eff["source"]),
            word_count=wc,
            disclaimer=DISCLAIMER,
            probability_distribution=dist,
            per_page_scores=per_page,
            top_ai_sentences=top_ai,
            top_human_sentences=top_human,
            detector_key=self.detector_key,
            calibrated=bool(eff["calibrated"]),
            high_threshold=high_cut,
            threshold_source=eff["source"],
            band_capped=capped_uncalibrated,
        )


def _agreeing_spans(windows: List[str], probs: List[float],
                    orig_idx: List[int],
                    high_cut: float = HIGH_THRESHOLD) -> List[SuspectSpan]:
    """Surface windows above the high threshold that have a high neighbour.

    Corroboration requires a neighbour that is BOTH list-adjacent AND
    physically adjacent in the document (original window index differs by 1, so
    the two windows actually overlap). A dropped non-prose window between two
    retained ones breaks the chain — preventing a spurious "agreement" drawn
    from two passages that don't actually border each other.
    """
    spans: List[SuspectSpan] = []
    n = len(windows)
    for i, p in enumerate(probs):
        if p < high_cut:
            continue
        left_high = (i > 0 and probs[i - 1] >= high_cut and orig_idx[i] - orig_idx[i - 1] == 1)
        right_high = (i < n - 1 and probs[i + 1] >= high_cut and orig_idx[i + 1] - orig_idx[i] == 1)
        if not (left_high or right_high):
            continue
        agree = int(bool(left_high)) + int(bool(right_high))
        score = round(float(p), 3)
        spans.append(SuspectSpan(
            quote=truncate_quote(windows[i]),
            reason=(
                f"Model score {score:.2f} for this window, corroborated by "
                f"{agree} adjacent passage{'s' if agree != 1 else ''} above the "
                "high-likelihood threshold."
            ),
            confidence="medium",
            model_score=score,
            neighbour_agreement_count=agree,
            confidence_method="multi_window_agreement",
        ))
        if len(spans) >= 6:
            break
    return spans


def _viz_payloads(engine, body: str, windows: List[str], probs: List[float],
                  orig_idx: List[int]):
    """Build the descriptive visualisation payloads from the windowed scores.

    Returns (probability_distribution, per_page_scores, top_ai_sentences,
    top_human_sentences). Everything here DESCRIBES the model's windowed
    outputs — none of it is a probability that a human wrote the text.
    """
    import re as _re

    n = len(probs)
    if not n:
        return None, None, None, None

    # 1) Distribution over windows by band (donut + pills).
    hi = sum(1 for p in probs if band_from_probability(p) == BAND_HIGH)
    med = sum(1 for p in probs if band_from_probability(p) == BAND_MEDIUM)
    low = n - hi - med
    dist = {"AI": round(hi / n, 3), "Mixed": round(med / n, 3), "Human": round(low / n, 3)}

    # 2) Per heuristic ~500-word page. Window position is approximated from its
    #    original (pre-filter) index order — windows are emitted in reading
    #    order with 50% overlap, so order tracks position well enough for a bar.
    PAGE_WORDS = 500
    total_words = max(1, len(body.split()))
    num_pages = max(1, (total_words + PAGE_WORDS - 1) // PAGE_WORDS)
    max_idx = max(orig_idx) if orig_idx else 1
    page_probs = {}
    page_wins = {}
    for i, p in enumerate(probs):
        frac = (orig_idx[i] / max_idx) if max_idx else 0.0
        pg = min(num_pages - 1, int(frac * num_pages))
        page_probs.setdefault(pg, []).append(p)
        page_wins.setdefault(pg, []).append(i)

    def _sentences(w):
        out = []
        for s in _re.split(r"(?<=[.!?])\s+", w):
            s = s.strip()
            if 40 <= len(s) <= 320:
                out.append(s)
            if len(out) >= 4:
                break
        return out

    # 3) Per-PAGE sentence scoring. For each page, re-score a handful of real
    #    sentences from that page's windows (highest-scoring windows first so
    #    flagged sentences surface) — giving genuine per-sentence model scores,
    #    not the window aggregate. A global budget caps total inferences so a
    #    long document can't explode the cost; local inference is free but
    #    serialized, so we keep it bounded.
    sent_seen = set()
    sent_budget = [160]

    def _score_page_sentences(win_indices, cap=4):
        out = []
        for i in sorted(win_indices, key=lambda j: probs[j], reverse=True):
            for s in _sentences(windows[i]):
                if s in sent_seen or sent_budget[0] <= 0:
                    continue
                sent_seen.add(s)
                sent_budget[0] -= 1
                try:
                    sc = float(engine.score(s))
                except Exception:
                    continue
                out.append({"text": s, "score": round(sc, 3),
                            "band": band_from_probability(sc),
                            "is_flagged": band_from_probability(sc) == BAND_HIGH})
                if len(out) >= cap:
                    return out
        return out

    per_page = []
    all_sentences = []
    for pg in range(num_pages):
        ps = page_probs.get(pg)
        if not ps:
            continue
        score = round(sum(ps) / len(ps), 3)
        psent = _score_page_sentences(page_wins.get(pg, []), cap=4)
        all_sentences.extend(psent)
        per_page.append({
            "page": pg + 1,
            "score": score,
            "band": band_from_probability(score),
            "window_count": len(ps),
            # Per-sentence scores for this page (dotted breakdown) + this page's
            # most-AI / most-human sentences.
            "sentences": psent,
            "top_ai": sorted(psent, key=lambda x: x["score"], reverse=True)[:2],
            "top_human": sorted(psent, key=lambda x: x["score"])[:2],
        })

    # Document-level top AI/Human derived from the union of per-page sentences.
    top_ai = sorted(all_sentences, key=lambda x: x["score"], reverse=True)[:6]
    top_human = sorted(all_sentences, key=lambda x: x["score"])[:6]
    return dist, per_page, top_ai, top_human


def _summary(band: str, score, n_windows: int) -> str:
    base = {
        "low": "Little in this text looks like AI text to this detector. That does not show a person wrote it.",
        "medium": "Some passages look like AI text to this detector; not conclusive.",
        "high": "Much of this text looks like AI text to this detector. That is NOT proof of AI authorship.",
    }.get(band, "")
    if score is None:
        return f"{base} (assessed {n_windows} text window{'s' if n_windows != 1 else ''})"
    return f"{base} (model score {score:.2f} over {n_windows} text windows)"


# ── Inference engine (lazy) ───────────────────────────────────────────────

def _format_load_error(exc: Exception) -> str:
    """Compact, user-actionable one-liner for a load/inference exception.

    Includes the exception type and message, and — for the common
    'model directory not found / missing config.json' case — the resolved
    model path so a path mismatch is immediately obvious in the UI.
    """
    msg = f"{type(exc).__name__}: {exc}".strip()
    try:
        p = model_manager.model_path()
        if isinstance(exc, (FileNotFoundError, OSError)) or "config.json" in msg or "does not appear" in msg:
            msg = f"{msg} (model path: {p})"
    except Exception:  # noqa: BLE001
        pass
    return msg[:500]


def _build_engine_at(model_dir_path, head: Optional[str] = None,
                     hints: Optional[Dict] = None):
    """Construct an inference engine for the weights at ``model_dir_path``.

    ``head`` is the registry's per-arch head hint ('custom_mean_pool' for
    desklib's bespoke 1-logit head, 'sequence_classification' for the standard
    RoBERTa/e5/Longformer ``AutoModelForSequenceClassification`` heads). The
    engines auto-detect the right path from the checkpoint regardless (so the
    hint is advisory), but it is threaded through for clarity and future arch
    branches. Prefers an ONNX runtime when a ``model.onnx`` with a head is
    present, else torch.
    """
    from pathlib import Path as _Path
    p = _Path(str(model_dir_path))
    path = str(p)
    onnx_file = p / "model.onnx"
    built = None
    if onnx_file.is_file():
        try:
            built = _OnnxEngine(path, str(onnx_file), hints)
        except Exception as exc:  # noqa: BLE001
            logger.warning("ONNX engine unavailable, falling back to torch: %s", exc)
    if built is None:
        built = _TorchEngine(path, hints)
    return built


def _entry_hints(entry: Optional[Dict]) -> Dict:
    """The registry fields an engine needs (class orientation, token cap)."""
    entry = entry or {}
    return {k: entry[k] for k in ("ai_index", "human_index", "max_tokens")
            if entry.get(k) is not None}


def _get_engine():
    global _engine
    if _engine is not None:
        return _engine
    # Double-checked locking: under a cold-start batch, several worker threads
    # can reach here at once; without the lock each would load DeBERTa weights
    # (hundreds of MB) in parallel — a memory spike that defeats "load once".
    with _engine_lock:
        if _engine is not None:
            return _engine
        # Defensive: make the pip-installed runtime importable even if detect()
        # was reached without a prior deps_available() call (e.g. a fresh worker
        # thread). deps_available() also does this, but calling it here too is
        # idempotent and closes the "runtime not on sys.path at load time" gap.
        try:
            from . import runtime_manager
            runtime_manager.ensure_on_path()
        except Exception as exc:  # noqa: BLE001
            logger.debug("ensure_on_path before engine load failed: %s", exc)
        _make_room(model_manager.DEFAULT_DETECTOR, model_manager.model_path())
        _engine = _build_engine_at(model_manager.model_path(), head="custom_mean_pool")
        return _engine


def load(detector_key: str):
    """Load (and cache) the inference engine for a given detector ``key``.

    Per-arch head selection is driven by the registry entry's ``head`` field
    and the engine's own checkpoint introspection. The default ``desklib`` key
    reuses the legacy process-wide engine (``_get_engine``) so an already-loaded
    default model is not re-loaded. Raises if the detector is unknown,
    not installable (Tier-2 heavy), or not installed — callers MUST treat a
    raise as "abstain", never fabricate a score.
    """
    entry = model_manager.get_detector(detector_key)
    if not entry:
        raise ValueError(f"unknown detector: {detector_key!r}")
    key = str(entry["key"])
    if not entry.get("installable"):
        raise ValueError(f"detector {key!r} is not runnable in this build")
    if key == model_manager.DEFAULT_DETECTOR:
        return _get_engine()
    cached = _engines.get(key)
    if cached is not None:
        return cached
    with _engine_lock:
        cached = _engines.get(key)
        if cached is not None:
            return cached
        if not model_manager.is_detector_installed(key):
            raise FileNotFoundError(f"detector {key!r} is not installed")
        try:
            from . import runtime_manager
            runtime_manager.ensure_on_path()
        except Exception as exc:  # noqa: BLE001
            logger.debug("ensure_on_path before engine load failed: %s", exc)
        _make_room(key, model_manager.detector_dir(key))
        built = _build_engine_at(model_manager.detector_dir(key),
                                 head=str(entry.get("head")),
                                 hints=_entry_hints(entry))
        _engines[key] = built
        return built


def unload(detector_key: str) -> None:
    """Drop a cached engine (after its weights are removed or re-registered)."""
    global _engine
    key = (detector_key or "").strip().lower()
    with _engine_lock:
        _engines.pop(key, None)
        if key == model_manager.DEFAULT_DETECTOR:
            _engine = None


def _load_checkpoint_state_dict(model_dir: str):
    """Load a checkpoint's tensors directly (safetensors preferred, then .bin).

    Returns a state-dict mapping or None if no weight file is present. Avoids
    the version-sensitive ``from_pretrained`` path so the desklib model loads
    consistently across transformers releases.
    """
    import os
    st = os.path.join(model_dir, "model.safetensors")
    if os.path.isfile(st):
        from safetensors.torch import load_file
        return load_file(st)
    for fname in ("pytorch_model.bin", "model.bin"):
        binp = os.path.join(model_dir, fname)
        if os.path.isfile(binp):
            import torch
            # weights_only: a .bin checkpoint is a pickle. Never unpickle
            # arbitrary objects from a downloaded model file.
            return torch.load(binp, map_location="cpu", weights_only=True)
    return None


def _bare_roberta(model_dir: str):
    """``(config, tokenizer)`` for a checkpoint that ships its own small config
    without a model type: a RoBERTa encoder with one linear layer, ``dense``, on
    the first token (SuperAnnotate/ai-detector; its published class is
    ``RobertaClassifier`` in superannotateai/generated_text_detector). ``None``
    for every other checkpoint. The encoder's size is read from the weights."""
    import json
    import os
    try:
        with open(os.path.join(model_dir, "config.json"), encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("model_type") or "roberta" not in str(raw.get("pretrain_checkpoint")).lower():
        return None
    from transformers import RobertaConfig, RobertaTokenizerFast
    state = _load_checkpoint_state_dict(model_dir) or {}
    if "dense.weight" not in state or "roberta.embeddings.word_embeddings.weight" not in state:
        return None
    vocab, hidden = state["roberta.embeddings.word_embeddings.weight"].shape
    layers = {k.split(".")[3] for k in state if k.startswith("roberta.encoder.layer.")}
    config = RobertaConfig(
        vocab_size=vocab, hidden_size=hidden, num_hidden_layers=len(layers),
        num_attention_heads=hidden // 64,
        intermediate_size=state["roberta.encoder.layer.0.intermediate.dense.weight"].shape[0],
        max_position_embeddings=state["roberta.embeddings.position_embeddings.weight"].shape[0],
        type_vocab_size=state["roberta.embeddings.token_type_embeddings.weight"].shape[0],
        layer_norm_eps=1e-5, pad_token_id=1, bos_token_id=0, eos_token_id=2)
    return config, RobertaTokenizerFast.from_pretrained(model_dir, local_files_only=True)


class _TorchEngine:
    """transformers + torch runtime: desklib-style mean-pool heads and
    standard ``*ForSequenceClassification`` heads.

    ``hints`` carries the registry entry's ``ai_index`` / ``human_index`` /
    ``max_tokens`` so class orientation and the token budget never have to be
    guessed from the checkpoint.
    """

    def __init__(self, model_dir: str, hints: Optional[Dict] = None):
        import os
        import warnings
        import torch
        from transformers import AutoTokenizer, AutoConfig, AutoModel
        import torch.nn as nn

        self.torch = torch
        # One core stays free: with every core taken, torch's threads wait on
        # each other and both the check and the app slow to a crawl.
        if not os.environ.get("OMP_NUM_THREADS"):
            torch.set_num_threads(max(1, (os.cpu_count() or 2) - 1))
        # The engine is a process-wide singleton (see _get_engine), so during a
        # BATCH run several worker threads call score() on the SAME tokenizer +
        # model at once. The HF fast tokenizer is a Rust object that raises
        # "RuntimeError: Already borrowed" when borrowed concurrently, and torch
        # CPU inference isn't guaranteed thread-safe either — serialise both.
        self._infer_lock = threading.Lock()
        # Suppress warnings around EVERY transformers call below. A warning
        # emitted while a frame of THIS module is on the stack makes the warnings
        # formatter read this file's source; in a PyInstaller bundle that read
        # used to raise FileNotFoundError (see the longer note below). The
        # tokenizer/config loads warn too, so they must be wrapped as well — not
        # just model construction. (Source is also now shipped in the bundle as a
        # second layer of defence; see the spec's `.py` datas block.)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # local_files_only: the model is verified installed on disk before
            # we ever build an engine (LocalDetectorBackend.detect guards on
            # is_model_installed). Forcing offline here means from_pretrained can
            # NEVER reach out to the Hugging Face hub to "check for a newer
            # revision" — a network call that, on a flaky connection, could hang
            # this load far past the AI-detection budget. Belt to the existing
            # asyncio.wait_for(480) suspenders: load is purely local I/O now.
            bare = _bare_roberta(model_dir)
            self.tokenizer = bare[1] if bare else AutoTokenizer.from_pretrained(
                model_dir, local_files_only=True)

        # Plain nn.Module — deliberately NOT a transformers PreTrainedModel.
        # Subclassing PreTrainedModel dragged in its version-fragile construction
        # surface (init_weights/tie_weights → `all_tied_weights_keys`,
        # `_tied_weights_keys`, post_init, ignore_mismatched_sizes …), which
        # breaks differently on every transformers release the user happens to
        # have pip-installed into the runtime. We only need an encoder + a linear
        # head + forward, and we load the weights ourselves with
        # load_state_dict(strict=False) — so a bare nn.Module is both sufficient
        # and immune to that API drift (verified: identical scores).
        class _DesklibModel(nn.Module):
            def __init__(self, config, n_out=1):
                super().__init__()
                self.model = AutoModel.from_config(config)
                self.classifier = nn.Linear(config.hidden_size, n_out)

            def forward(self, input_ids, attention_mask=None, **_):
                outputs = self.model(input_ids, attention_mask=attention_mask)
                last_hidden = outputs[0]
                mask = attention_mask.unsqueeze(-1).expand(last_hidden.size()).float()
                summed = torch.sum(last_hidden * mask, 1)
                counts = torch.clamp(mask.sum(1), min=1e-9)
                pooled = summed / counts
                return self.classifier(pooled)

        class _FirstTokenModel(nn.Module):
            def __init__(self, config, n_out=1):
                super().__init__()
                self.roberta = AutoModel.from_config(config, add_pooling_layer=False)
                self.dense = nn.Linear(config.hidden_size, n_out)

            def forward(self, input_ids, attention_mask=None, **_):
                return self.dense(self.roberta(input_ids, attention_mask=attention_mask)[0][:, 0, :])

        hints = hints or {}
        # Explicit class orientation from the registry entry (a built-in entry
        # whose repo has no usable id2label, or a user-supplied override).
        self._ai_index: Optional[int] = (
            int(hints["ai_index"]) if hints.get("ai_index") is not None else None)
        self._human_index: Optional[int] = (
            int(hints["human_index"]) if hints.get("human_index") is not None else None)
        self._n_out = 1
        self._std = None
        self._max_tokens = _MAX_TOKENS

        # Load the desklib checkpoint by building the architecture and loading
        # the weights DIRECTLY from the checkpoint file — version-robust.
        #
        # The HF `from_pretrained` dance fails on some transformers versions and
        # silently falls back to a sequence-classification head whose
        # [num_labels, hidden] classifier mismatches the desklib [1, hidden]
        # head — producing the "You set ignore_mismatched_sizes to False"
        # RuntimeError users hit. Loading the state dict ourselves and applying
        # it with strict=False sidesteps that machinery entirely (verified to
        # produce scores identical to a successful from_pretrained load).
        # Build + load INSIDE catch_warnings. A warning emitted from a frame in
        # this module (e.g. transformers' weight-init notice during
        # `_DesklibModel.__init__`) makes the warnings machinery read this file's
        # SOURCE to format the message. In a PyInstaller bundle the `.py` source
        # is not extracted, so that read raises
        # `FileNotFoundError: …/_MEIxxxx/refchecker/ai_detection/local_backend.py`
        # which surfaced as "model failed to load". Suppressing warnings here
        # removes the source-format step entirely (we do our own strict checks).
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            config = bare[0] if bare else AutoConfig.from_pretrained(model_dir, local_files_only=True)
        self._max_tokens = _token_budget(config, hints.get("max_tokens"))
        state_dict = _load_checkpoint_state_dict(model_dir)

        # A desklib-style checkpoint is recognised by its top-level
        # ``classifier.weight`` over a ``model.*`` encoder. Standard
        # ``*ForSequenceClassification`` checkpoints (RoBERTa, ModernBERT, …)
        # also have ``classifier.*`` keys, but their encoder lives under the
        # architecture's own prefix (``roberta.``, ``model.`` + ``head.``), and
        # they must go through the transformers head below.
        archs = [str(a) for a in (getattr(config, "architectures", None) or [])]
        declares_std_head = any(a.endswith("ForSequenceClassification") for a in archs)
        is_mean_pool = (
            state_dict is not None
            and not declares_std_head
            and "classifier.weight" in state_dict
            and any(k.startswith("model.") for k in state_dict)
        )
        if bare:
            model = _FirstTokenModel(config, int(state_dict["dense.weight"].shape[0]))
            missing = model.load_state_dict(state_dict, strict=False).missing_keys
            if missing:
                raise ValueError(f"{len(missing)} weights are missing; refusing to score with a "
                                 "partially-initialised model.")
            model.eval()
            self.model = model
        elif is_mean_pool:
            n_out = int(state_dict["classifier.weight"].shape[0])
            if n_out > 1:
                # Multi-class mean-pool head (e.g. human / ai / ai_edited /
                # humanized): the score is 1 − P(human) when the human class
                # is known, else P(ai). Never guess the orientation.
                labels = getattr(config, "id2label", None)
                if self._human_index is None and self._ai_index is None:
                    self._ai_index = _ai_positive_index(labels)
                    if self._ai_index is None:
                        self._human_index = _human_index(labels)
                if self._human_index is None and self._ai_index is None:
                    raise ValueError(
                        f"Cannot determine which of the {n_out} output classes "
                        "is 'human' or 'AI' for this detector; refusing to "
                        "guess. Set the AI class index explicitly.")
            self._n_out = n_out
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                model = _DesklibModel(config, n_out)
                result = model.load_state_dict(state_dict, strict=False)
            missing = list(getattr(result, "missing_keys", []) or [])
            missing_clf = [k for k in missing if k.startswith("classifier")]
            missing_enc = [k for k in missing if k.startswith("model.")]
            # Refuse to score with a partially-random model (a random classifier
            # head could band human text high).
            if missing_clf or missing_enc:
                raise ValueError(
                    "desklib weights did not load cleanly (missing classifier="
                    f"{missing_clf}, missing {len(missing_enc)} encoder tensors); "
                    "refusing to score with a partially-initialised model."
                )
            model.eval()
            self.model = model
        else:
            # Not the desklib checkpoint — try a standard sequence-classification
            # head (e.g. a user-supplied alternative detector model).
            from transformers import AutoModelForSequenceClassification
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                self._std = AutoModelForSequenceClassification.from_pretrained(
                    model_dir, local_files_only=True
                )
            self.model = None
            self._std.eval()
            num_labels = int(getattr(self._std.config, "num_labels", 1) or 1)
            for name, idx in (("ai_index", self._ai_index), ("human_index", self._human_index)):
                if idx is not None and not (0 <= int(idx) < max(num_labels, 1)):
                    raise ValueError(
                        f"{name}={idx} is outside this model's {num_labels} classes.")
            if num_labels > 1 and self._ai_index is None and self._human_index is None:
                labels = getattr(self._std.config, "id2label", None)
                self._ai_index = _ai_positive_index(labels)
                if self._ai_index is None and num_labels > 2:
                    self._human_index = _human_index(labels)
                if self._ai_index is None and self._human_index is None:
                    # Refuse to guess which class is "AI" — guessing can invert
                    # the score and flag human text as AI.
                    raise ValueError(
                        "Cannot determine the AI-positive class from the model's "
                        "id2label; refusing to guess. Use a single-logit detector "
                        "or a model with clearly labelled classes."
                    )

    def score(self, text: str) -> float:
        import warnings
        torch = self.torch
        # Same frozen-bundle guard as __init__: a warning emitted from the
        # tokenizer or from `_DesklibModel.forward` (this module) would try to
        # read the missing source file. Suppress so inference never raises
        # FileNotFoundError. The lock serialises concurrent batch threads
        # (fixes "RuntimeError: Already borrowed" on the shared tokenizer).
        with self._infer_lock, warnings.catch_warnings(), torch.no_grad():
            warnings.simplefilter("ignore")
            enc = self.tokenizer(
                text, truncation=True, max_length=self._max_tokens, return_tensors="pt"
            )
            if self.model is not None:
                out = self.model(enc["input_ids"], attention_mask=enc["attention_mask"])
                if self._n_out == 1:
                    return float(torch.sigmoid(out).squeeze().item())
            else:
                out = self._std(**enc).logits
                if out.shape[-1] == 1:
                    return float(torch.sigmoid(out).squeeze().item())
            probs = torch.softmax(out, dim=-1).reshape(-1)
            if self._human_index is not None:
                return float(1.0 - probs[self._human_index].item())
            return float(probs[self._ai_index].item())


class _OnnxEngine:
    """onnxruntime runtime (used only if a model.onnx with a head exists)."""

    def __init__(self, model_dir: str, onnx_path: str, hints: Optional[Dict] = None):
        import warnings
        hints = hints or {}
        import onnxruntime as ort
        from transformers import AutoTokenizer, AutoConfig
        import numpy as np

        self.np = np
        # Serialise concurrent batch threads on the shared tokenizer/session
        # (see _TorchEngine note — fixes "Already borrowed").
        self._infer_lock = threading.Lock()
        # Same frozen-bundle guard as _TorchEngine: suppress warnings around the
        # transformers calls so the formatter never reads this module's source.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # local_files_only: the model dir is verified-installed before any
            # engine is built; never let from_pretrained hit the network (see
            # the _TorchEngine note — avoids a hung hub call past the budget).
            self.tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
        self.session = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.session.get_inputs()}
        # Resolve the AI-positive class index from the config for multi-class
        # heads (single-logit heads use sigmoid and ignore this).
        self._ai_index: Optional[int] = (
            int(hints["ai_index"]) if hints.get("ai_index") is not None else None)
        self._human_index: Optional[int] = (
            int(hints["human_index"]) if hints.get("human_index") is not None else None)
        self._max_tokens = _MAX_TOKENS
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                cfg = AutoConfig.from_pretrained(model_dir, local_files_only=True)
            self._max_tokens = _token_budget(cfg, hints.get("max_tokens"))
            labels = getattr(cfg, "id2label", None)
            if (self._ai_index is None and self._human_index is None
                    and int(getattr(cfg, "num_labels", 1) or 1) > 1):
                self._ai_index = _ai_positive_index(labels)
                if self._ai_index is None and len(labels or {}) > 2:
                    self._human_index = _human_index(labels)
        except Exception:  # noqa: BLE001
            pass

    def score(self, text: str) -> float:
        np = self.np
        with self._infer_lock:
            enc = self.tokenizer(
                text, truncation=True, max_length=self._max_tokens, return_tensors="np"
            )
            feeds = {k: v for k, v in enc.items() if k in self.input_names}
            out = self.session.run(None, feeds)[0]
        arr = np.asarray(out).reshape(-1)
        if arr.size == 1:
            return float(1.0 / (1.0 + np.exp(-arr[0])))
        if self._ai_index is None and self._human_index is None:
            raise ValueError(
                "Multi-class ONNX detector has no resolvable AI-positive class; "
                "refusing to guess which logit means 'AI'."
            )
        e = np.exp(arr - arr.max())
        probs = e / e.sum()
        if self._human_index is not None:
            return float(1.0 - probs[self._human_index])
        return float(probs[self._ai_index])
