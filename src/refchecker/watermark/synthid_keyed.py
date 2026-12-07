"""Keyed SynthID-Text watermark test.

SynthID-Text (Dathathri et al., Nature 2024) watermarks a model's output by
biasing token sampling with keyed pseudo-random bits ("g-values"). Each
generated token is preceded by a context of ``ngram_len - 1`` tokens; the
context, the token and one key per tournament layer hash to a bit. A
watermarking sampler prefers tokens whose bits are 1, so watermarked text has
more ones than chance.

This module recomputes those bits for a text and tests whether there are more
ones than chance allows.

Bit-compatibility
~~~~~~~~~~~~~~~~~
The bits must match the generator's exactly, and the reference scheme draws
them from a sampling table produced by a seeded PyTorch generator. Rather
than re-implement that table, the hashing, the table and the repeated-context
mask all come from the reference implementation
(``transformers.SynthIDTextWatermarkLogitsProcessor``) — the same code that
watermarks text at generation time. It is an optional dependency (torch +
transformers, the runtime local detection already uses); without it the check
reports ``not_checkable``.

The test
~~~~~~~~
Under the null hypothesis — the text was not generated with these keys — each
scored bit is an independent draw that is 1 with probability ``p0``, the
fraction of ones in the sampling table (≈0.5). With ``k`` ones among ``n``
scored bits the p-value is the exact binomial tail ``P(X >= k)``. Two
safeguards keep the bits independent: positions whose context repeats are
dropped (the reference mask, which the generator also applies), and each
distinct n-gram is counted once.

A paper is rarely watermarked end to end, so fixed-size token windows are
tested as well as the whole text; the reported p-value is Bonferroni-corrected
for every test made.

This is the frequentist "mean score" detector from the paper, not the trained
Bayesian detector, so it needs no training data.
"""

import logging
import math
import threading
from typing import Dict, List, Optional, Sequence, Tuple

from . import profiles
from .providers import STATUS_DETECTED, STATUS_NOT_CHECKABLE, STATUS_NOT_DETECTED

logger = logging.getLogger(__name__)

PROVIDER = "synthid-keyed"

#: Fewer scored tokens than this cannot support a conclusion either way.
MIN_SCORED_TOKENS = 100
#: Token cap per document (keeps the reference mask loop bounded).
MAX_TOKENS = 20_000
WINDOW_TOKENS = 400
WINDOW_STRIDE = 200

_tokenizers: Dict[str, object] = {}
_tokenizer_lock = threading.Lock()


# ── Statistics ─────────────────────────────────────────────────────────────

def _log_binom_pmf(k: int, n: int, p: float) -> float:
    return (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
            + k * math.log(p) + (n - k) * math.log1p(-p))


def binomial_log_sf(k: int, n: int, p: float) -> float:
    """``log P(X >= k)`` for ``X ~ Binomial(n, p)``, exact and underflow-safe.

    Sums the tail outward from ``k`` (terms shrink geometrically past the
    mean); below the mean it sums the complementary lower tail instead.
    """
    if n <= 0 or k <= 0:
        return 0.0
    if k > n:
        return -math.inf
    if not 0.0 < p < 1.0:
        raise ValueError("p must be in (0, 1)")
    ratio = p / (1.0 - p)
    if k > n * p:
        # Upper tail: pmf(k) * (1 + r_k + r_k r_{k+1} + …), all terms decreasing.
        total, term, i = 1.0, 1.0, k
        while i < n:
            term *= (n - i) / (i + 1) * ratio
            total += term
            i += 1
            if term < total * 1e-17:
                break
        return min(0.0, _log_binom_pmf(k, n, p) + math.log(total))
    # k at or below the mean: P(X >= k) = 1 - P(X <= k - 1), lower tail summed down.
    total, term, i = 1.0, 1.0, k - 1
    while i > 0:
        term *= i / (n - i + 1) / ratio
        total += term
        i -= 1
        if term < total * 1e-17:
            break
    lower = math.exp(_log_binom_pmf(k - 1, n, p) + math.log(total))
    return math.log(max(1.0 - lower, 1e-12))


def score_bits(ones_per_position: Sequence[int], depth: int, p0: float, *,
               window: int = WINDOW_TOKENS, stride: int = WINDOW_STRIDE) -> Dict[str, object]:
    """Test a sequence of per-token one-counts (each out of ``depth`` bits).

    Returns the whole-sequence result, the strongest window, the number of
    tests made and the Bonferroni-corrected ``log_p``.
    """
    n_pos = len(ones_per_position)
    total_ones = int(sum(ones_per_position))
    doc_log_p = binomial_log_sf(total_ones, n_pos * depth, p0)
    tests = 1
    best: Optional[Tuple[float, int, int, int]] = None
    if n_pos > window:
        prefix = [0]
        for v in ones_per_position:
            prefix.append(prefix[-1] + int(v))
        starts = list(range(0, n_pos - window + 1, stride))
        if starts[-1] != n_pos - window:
            starts.append(n_pos - window)
        for s in starts:
            ones = prefix[s + window] - prefix[s]
            lp = binomial_log_sf(ones, window * depth, p0)
            tests += 1
            if best is None or lp < best[0]:
                best = (lp, s, s + window, ones)
    best_lp = min(doc_log_p, best[0]) if best else doc_log_p
    return {
        "scored_tokens": n_pos,
        "bits": n_pos * depth,
        "ones": total_ones,
        "mean_g": (total_ones / (n_pos * depth)) if n_pos else None,
        "document_log_p": doc_log_p,
        "tests": tests,
        "log_p": min(0.0, best_lp + math.log(tests)),
        "best_window": None if best is None else {
            "start": best[1], "end": best[2], "log_p": best[0],
            "mean_g": best[3] / (window * depth),
        },
    }


# ── Reference implementation bridge ────────────────────────────────────────

class RuntimeMissing(RuntimeError):
    """torch / transformers (with SynthID-Text support) are not installed."""


def _reference_processor(profile: Dict[str, object]):
    try:
        try:
            from refchecker.ai_detection import runtime_manager
            runtime_manager.ensure_on_path()
        except Exception:  # noqa: BLE001 — optional helper
            pass
        import torch
        from transformers import SynthIDTextWatermarkLogitsProcessor
    except Exception as exc:  # noqa: BLE001
        raise RuntimeMissing(type(exc).__name__) from exc
    processor = SynthIDTextWatermarkLogitsProcessor(
        ngram_len=int(profile["ngram_len"]),  # type: ignore[arg-type]
        keys=list(profile["keys"]),  # type: ignore[arg-type]
        sampling_table_size=int(profile["sampling_table_size"]),  # type: ignore[arg-type]
        sampling_table_seed=int(profile["sampling_table_seed"]),  # type: ignore[arg-type]
        context_history_size=int(profile["context_history_size"]),  # type: ignore[arg-type]
        device=torch.device("cpu"),
    )
    return torch, processor


def g_value_counts(token_ids: Sequence[int], profile: Dict[str, object]) -> Dict[str, object]:
    """Per-token one-counts for ``token_ids`` under ``profile``.

    Returns ``{"ones": [...], "positions": [...], "depth": d, "p0": p}`` where
    ``positions[i]`` is the index in ``token_ids`` of the i-th scored token.
    """
    torch, processor = _reference_processor(profile)
    n = int(profile["ngram_len"])  # type: ignore[arg-type]
    depth = len(profile["keys"])  # type: ignore[arg-type]
    table = processor.sampling_table
    p0 = float(table.float().mean().item())
    ids = list(token_ids)
    if len(ids) < n:
        return {"ones": [], "positions": [], "depth": depth, "p0": p0}
    tensor = torch.tensor([ids], dtype=torch.long)
    with torch.no_grad():
        g = processor.compute_g_values(tensor)[0]                    # (L - n + 1, depth)
        not_repeated = processor.compute_context_repetition_mask(tensor)[0]
    per_pos = g.sum(dim=1).tolist()
    keep = not_repeated.tolist()
    ones: List[int] = []
    positions: List[int] = []
    seen = set()
    for i, (count, ok) in enumerate(zip(per_pos, keep)):
        if not ok:
            continue
        gram = tuple(ids[i:i + n])
        if gram in seen:        # each distinct n-gram contributes its bits once
            continue
        seen.add(gram)
        ones.append(int(count))
        positions.append(i + n - 1)
    return {"ones": ones, "positions": positions, "depth": depth, "p0": p0}


def _load_tokenizer(tokenizer_id: str):
    with _tokenizer_lock:
        tok = _tokenizers.get(tokenizer_id)
        if tok is not None:
            return tok
        import os
        from transformers import AutoTokenizer
        token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN") or None
        tok = AutoTokenizer.from_pretrained(tokenizer_id, trust_remote_code=False, token=token)
        _tokenizers[tokenizer_id] = tok
        return tok


# ── Public entry point ─────────────────────────────────────────────────────

def _result(status: str, profile_view: Optional[Dict[str, object]] = None,
            **fields) -> Dict[str, object]:
    out: Dict[str, object] = {
        "provider": PROVIDER,
        "label": "SynthID-Text (your own keys)",
        "status": status,
        "profile": profile_view,
    }
    out.update(fields)
    return out


def _p_fields(log_p: float) -> Dict[str, object]:
    return {"p_value": math.exp(log_p) if log_p > -700 else 0.0,
            "log10_p_value": round(log_p / math.log(10), 3)}


def check_text(text: str, profile_ref: str, *, tokenizer=None) -> Dict[str, object]:
    """Test ``text`` for the watermark described by profile ``profile_ref``.

    ``tokenizer`` is injectable for tests (anything with ``encode`` and
    ``decode``); by default the profile's tokenizer is loaded.
    """
    try:
        profile = profiles.load_profile(profile_ref)
    except profiles.ProfileError as exc:
        return _result(STATUS_NOT_CHECKABLE, reason="profile_error", detail=str(exc))
    view = profiles.public_view(profile)

    try:
        _reference_processor(profile)
    except RuntimeMissing:
        return _result(
            STATUS_NOT_CHECKABLE, view, reason="runtime_missing",
            detail="The SynthID-Text reference implementation needs torch and "
                   "transformers (the local-detection runtime). Install it from "
                   "Settings → AI Detection or with `pip install torch transformers`.")

    if tokenizer is None:
        try:
            tokenizer = _load_tokenizer(str(profile["tokenizer"]))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Watermark check: tokenizer load failed (%s)", type(exc).__name__)
            return _result(
                STATUS_NOT_CHECKABLE, view, reason="tokenizer_unavailable",
                detail=f"Could not load tokenizer '{profile['tokenizer']}' "
                       f"({type(exc).__name__}). It must be the tokenizer of the "
                       "watermarked model.")

    try:
        ids = list(tokenizer.encode(text or "", add_special_tokens=False))
    except TypeError:
        ids = list(tokenizer.encode(text or ""))
    truncated = len(ids) > MAX_TOKENS
    ids = ids[:MAX_TOKENS]

    counts = g_value_counts(ids, profile)
    ones: List[int] = counts["ones"]  # type: ignore[assignment]
    if len(ones) < MIN_SCORED_TOKENS:
        return _result(
            STATUS_NOT_CHECKABLE, view, reason="too_short",
            tokens=len(ids), scored_tokens=len(ones),
            detail=f"Only {len(ones)} tokens could be scored; at least "
                   f"{MIN_SCORED_TOKENS} are needed.")

    stats = score_bits(ones, int(counts["depth"]), float(counts["p0"]))  # type: ignore[arg-type]
    alpha = float(profile["alpha"])  # type: ignore[arg-type]
    detected = stats["log_p"] < math.log(alpha)  # type: ignore[operator]

    best = stats["best_window"]
    best_out = None
    if best:
        positions: List[int] = counts["positions"]  # type: ignore[assignment]
        first = positions[best["start"]]  # type: ignore[index]
        last = positions[best["end"] - 1]  # type: ignore[index]
        excerpt = None
        if detected and best["log_p"] <= stats["document_log_p"]:  # type: ignore[operator]
            try:
                excerpt = " ".join(str(tokenizer.decode(ids[first:last + 1])).split())[:400]
            except Exception:  # noqa: BLE001
                excerpt = None
        best_out = {"token_start": first, "token_end": last + 1,
                    "mean_g": round(best["mean_g"], 4),  # type: ignore[arg-type]
                    **_p_fields(best["log_p"]),  # type: ignore[arg-type]
                    "excerpt": excerpt}

    summary = (
        "Watermark detected for this key profile." if detected else
        "No watermark detected for this key profile. This says nothing about "
        "text from other models, and is not evidence of human authorship.")
    return _result(
        STATUS_DETECTED if detected else STATUS_NOT_DETECTED, view,
        **_p_fields(stats["log_p"]),  # type: ignore[arg-type]
        alpha=alpha,
        tokens=len(ids),
        truncated=truncated,
        scored_tokens=stats["scored_tokens"],
        mean_g=round(stats["mean_g"], 4),  # type: ignore[arg-type]
        expected_mean_g=round(float(counts["p0"]), 4),  # type: ignore[arg-type]
        tests=stats["tests"],
        document=_p_fields(stats["document_log_p"]),  # type: ignore[arg-type]
        best_window=best_out,
        method="mean g-value, exact binomial test, Bonferroni-corrected",
        summary=summary,
    )
