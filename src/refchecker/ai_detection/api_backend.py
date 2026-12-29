"""External-API detection backend (Pangram / GPTZero / AssetFeed / Sapling).

Opt-in only: it sends the (possibly unpublished) manuscript body to a third
party, so it requires BOTH an API key AND an explicit consent flag.  Adapters
are intentionally defensive about response shapes and degrade to "unavailable"
on any error — a flaky external service must never break the citation check.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from .base import (
    AIDetectionResult,
    DetectionBackend,
    SuspectSpan,
    BAND_MEDIUM,
    HIGH_THRESHOLD,
    MEDIUM_THRESHOLD,
    DISCLAIMER,
    band_from_probability,
    band_rank,
    count_words,
    estimate_api_cost,
    make_inconclusive,
    make_unavailable,
    prepared_text,
    record_detection_usage,
    should_abstain,
    truncate_quote,
)

logger = logging.getLogger(__name__)

#: Pangram's current async inference API (docs.pangram.com/api-reference/
#: ai-detection): POST /task → poll GET /task/{id} until STAGE_SUCCESS. The
#: older synchronous root endpoint (text.api.pangram.com) is deprecated.
_PANGRAM_BASE = "https://text.external-api.pangram.com"
_PANGRAM_POLL_SECONDS = 2.0
_PANGRAM_MAX_WAIT_SECONDS = 240
_GPTZERO_URL = "https://api.gptzero.me/v2/predict/text"
_ASSETFEED_URL = "https://api.assetfeed.com/api/v1/ai-detector/checks"
#: Sapling AI detector (sapling.ai/docs/api/detector): one POST, key in body.
_SAPLING_URL = "https://api.sapling.ai/api/v1/aidetect"
_TIMEOUT = 60
_MAX_CHARS = 60_000

#: Services this backend can call. The service value may carry a model
#: selector after a colon (``pangram:pangram-4``) so every path — CLI flag,
#: API field, bulk form — can choose a model without a separate option.
SUPPORTED_SERVICES = ("pangram", "gptzero", "assetfeed", "sapling")


def split_service(service: Optional[str]):
    """``"pangram:pangram-4"`` → ``("pangram", "pangram-4")``."""
    raw = (service or "pangram").strip()
    name, _, model = raw.partition(":")
    return name.strip().lower() or "pangram", (model.strip() or None)
# Minimum words for an externally-supplied span to be surfaced. The package's
# stance is "never per-sentence" (single sentences fall below the reliability
# floor); this filters out one-liner highlights from sentence-level APIs.
_MIN_SPAN_WORDS = 25


_OPERATING_POINT = (
    f"The service's own score, with RefChecker's general cut points (medium≥{MEDIUM_THRESHOLD:.2f}, "
    f"high≥{HIGH_THRESHOLD:.2f}). RefChecker has not measured how often this service is wrong."
)


class ApiBackend(DetectionBackend):
    name = "api"

    def __init__(self, service: str = "pangram", api_key: Optional[str] = None,
                 consent: bool = False, check_id=None, model: Optional[str] = None):
        self.service, inline_model = split_service(service)
        # Model/version selector for services that expose one (Pangram's
        # ``model``, GPTZero's ``version``). An explicit ``model`` wins over a
        # ``service:model`` suffix.
        self.model = (model or inline_model or None)
        self.api_key = api_key
        self.consent = bool(consent)
        self.check_id = check_id
        self.model_version = f"api:{self.service}" + (f":{self.model}" if self.model else "")
        self._sleep = None  # injectable for tests (defaults to time.sleep)

    @property
    def available(self) -> bool:
        return bool(self.api_key) and self.consent

    def detect(self, text: str, *, title: Optional[str] = None) -> AIDetectionResult:
        body, wc = prepared_text(text)
        if not self.api_key:
            return make_unavailable("api_key_missing", self.name, wc)
        if not self.consent:
            return make_unavailable("consent_required", self.name, wc)
        reason = should_abstain(body)
        if reason:
            return make_inconclusive(reason, self.name, wc)

        try:
            import requests
        except Exception:  # noqa: BLE001
            return make_unavailable("requests_missing", self.name, wc)

        if self.service not in SUPPORTED_SERVICES:
            # Never silently send a manuscript to a different vendor than the
            # one the user named.
            return make_unavailable(
                "unknown_service", self.name, wc,
                detail=f"Unknown detection service '{self.service}'. Supported: "
                       + ", ".join(SUPPORTED_SERVICES))

        sent = body[:_MAX_CHARS]
        sent_words = count_words(sent)
        self._note = ""
        try:
            if self.service == "gptzero":
                score, spans = self._gptzero(requests, sent)
            elif self.service == "assetfeed":
                score, spans = self._assetfeed(requests, sent)
            elif self.service == "sapling":
                score, spans = self._sapling(requests, sent)
            else:
                score, spans = self._pangram(requests, sent)
        except Exception as exc:  # noqa: BLE001
            logger.warning("API detection (%s) failed: %s", self.service, _safe_error(exc))
            return make_unavailable("api_call_failed", self.name, wc,
                                    detail=_safe_error(exc))

        # The request billed regardless of the score parsed: record the words
        # sent and the estimated USD cost for the usage meter.
        record_detection_usage(
            self.check_id, self.model_version,
            input_tokens=sent_words,
            cost_usd=estimate_api_cost(self.service, sent_words, chars=len(sent)),
        )

        if score is None:
            return make_inconclusive("insufficient_signal", self.name, wc)

        band = band_from_probability(score)
        if band_rank(band) < band_rank(BAND_MEDIUM):
            spans = []
        summary = f"{self.service} score {score:.2f}."
        if self._note:
            summary += " " + self._note
        if self.service == "assetfeed":
            summary += (
                " Overall score covers at most approximately the first 3,000"
                " words, not necessarily the full manuscript."
            )
        return AIDetectionResult(
            band=band,
            overall_score=round(float(score), 3),
            confidence="medium",
            summary=summary,
            spans=spans[:8],
            backend_used=self.name,
            model_version=self.model_version,
            operating_point=_OPERATING_POINT,
            word_count=wc,
            disclaimer=DISCLAIMER,
        )

    # -- service adapters ---------------------------------------------------

    def _pangram(self, requests, body: str):
        """Pangram async inference API: create a task, poll until it finishes.

        The document score is ``fraction_ai`` — the fraction of the text
        Pangram classifies as AI-written. ``fraction_ai_assisted`` (human text
        polished with AI) is reported in the summary but deliberately NOT
        added to the score: AI-assisted editing is not AI authorship.
        """
        import time
        headers = {"x-api-key": self.api_key, "Content-Type": "application/json"}
        payload = {"text": body, "public_dashboard_link": False}
        if self.model:
            # Omitted → Pangram's current default model; list_service_models()
            # returns the names this key may request.
            payload["model"] = self.model
        resp = requests.post(f"{_PANGRAM_BASE}/task", headers=headers,
                             json=payload, timeout=_TIMEOUT)
        resp.raise_for_status()
        task_id = (resp.json() or {}).get("task_id")
        if not task_id:
            raise RuntimeError("Pangram did not return a task_id")

        sleep = self._sleep or time.sleep
        deadline = time.monotonic() + _PANGRAM_MAX_WAIT_SECONDS
        data = {}
        while True:
            poll = requests.get(f"{_PANGRAM_BASE}/task/{task_id}",
                                headers={"x-api-key": self.api_key}, timeout=_TIMEOUT)
            poll.raise_for_status()
            data = poll.json() or {}
            stage = data.get("stage")
            if stage == "STAGE_FAILED":
                raise RuntimeError("Pangram task failed")
            # A completed result carries the authorship fractions; ``stage`` is
            # STAGE_SUCCESS on completion.
            if stage == "STAGE_SUCCESS" or data.get("fraction_ai") is not None:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Pangram task did not finish in time")
            sleep(_PANGRAM_POLL_SECONDS)

        version = data.get("version")
        if version:
            self.model_version = f"api:pangram:{version}"
        score = _coerce_score(data.get("fraction_ai"))
        assisted = _coerce_score(data.get("fraction_ai_assisted"))
        if assisted is not None and assisted > 0:
            self._note = (f"A further {assisted:.0%} of the text was classified "
                          "as AI-assisted (human writing edited with AI), which "
                          "is not counted in the score.")
        spans: List[SuspectSpan] = []
        for win in (data.get("windows") or []):
            text = (win.get("text") or "").strip()
            if (win.get("label") or "").strip().lower() != "ai-generated":
                continue
            if str(win.get("confidence") or "").strip().lower() == "low":
                continue
            if text and count_words(text) >= _MIN_SPAN_WORDS:
                reason = "Classified by Pangram as AI-generated."
                if win.get("is_humanized"):
                    reason += " Pangram also flagged this passage as humanized."
                spans.append(SuspectSpan(
                    quote=truncate_quote(text),
                    reason=reason,
                    confidence="medium",
                ))
        return score, spans

    def _sapling(self, requests, body: str):
        """Sapling AI detector: one POST, key in the JSON body.

        ``score`` is the document-level AI likelihood; ``segments`` are runs of
        consecutive sentences scoring >= 0.5 (character offsets into ``text``).
        """
        resp = requests.post(
            _SAPLING_URL,
            json={"key": self.api_key, "text": body, "sent_scores": False},
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json() or {}
        if data.get("verdict") == "insufficient_text":
            return None, []
        score = _coerce_score(data.get("score"))
        ai_fraction = _coerce_score(data.get("ai_fraction"))
        notes = []
        if ai_fraction is not None:
            notes.append(f"Sapling reads {ai_fraction:.0%} of the text as AI-generated.")
        if data.get("low_confidence"):
            reasons = ", ".join(str(r) for r in (data.get("low_confidence_reasons") or []))
            notes.append("Sapling marked this result low-confidence"
                         + (f" ({reasons})." if reasons else "."))
        self._note = " ".join(notes)
        returned_text = data.get("text") if isinstance(data.get("text"), str) else body
        spans: List[SuspectSpan] = []
        for seg in (data.get("segments") or []):
            sscore = _coerce_score(seg.get("score"))
            try:
                start, end = int(seg.get("start")), int(seg.get("end"))
            except (TypeError, ValueError):
                continue
            quote = returned_text[start:end].strip()
            if (sscore is not None and sscore >= HIGH_THRESHOLD
                    and quote and count_words(quote) >= _MIN_SPAN_WORDS):
                spans.append(SuspectSpan(
                    quote=truncate_quote(quote),
                    reason="Flagged by Sapling as likely AI-generated.",
                    confidence="low" if data.get("low_confidence") else "medium",
                ))
        return score, spans

    def _gptzero(self, requests, body: str):
        payload = {"document": body}
        if self.model:
            payload["version"] = self.model
        resp = requests.post(
            _GPTZERO_URL, headers={"x-api-key": self.api_key},
            json=payload, timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        docs = data.get("documents") or []
        if not docs:
            return None, []
        doc = docs[0]
        score = doc.get("completely_generated_prob")
        if score is None:
            cp = doc.get("class_probabilities") or {}
            score = cp.get("ai")
        score = _coerce_score(score)
        spans: List[SuspectSpan] = []
        for sent in (doc.get("sentences") or []):
            sscore = _coerce_score(sent.get("generated_prob"))
            if sent.get("highlight_sentence_for_ai") and sscore is not None and sscore >= HIGH_THRESHOLD:
                quote = (sent.get("sentence") or "").strip()
                # Respect the package's "never per-sentence" floor: only surface
                # substantial highlighted passages, not one-liners.
                if quote and count_words(quote) >= _MIN_SPAN_WORDS:
                    spans.append(SuspectSpan(
                        quote=truncate_quote(quote),
                        reason="Flagged by GPTZero as likely AI-generated.",
                        confidence="low",
                    ))
        return score, spans

    def _assetfeed(self, requests, body: str):
        # English text of 50+ words only; any other status carries no score.
        resp = requests.post(
            _ASSETFEED_URL,
            headers={"Authorization": f"Bearer {self.api_key}",
                     "User-Agent": "refchecker-ai-detection"},
            json={"text": body}, timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        if data.get("status") != "ok":
            return None, []
        # Segment results carry paragraph indexes and scores, not text, so no spans.
        return _coerce_score(data.get("ai_fraction")), []


def _safe_error(exc: Exception) -> str:
    """Short failure reason for the UI: exception type + HTTP status only.

    The exception text is NOT passed through — request errors can embed the
    URL or body, and Sapling's key travels in the request body.
    """
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return type(exc).__name__ + (f" (HTTP {status})" if status else "")


def list_service_models(service: str, api_key: str, requests=None) -> List[str]:
    """Model selectors a detection service offers this API key.

    Only Pangram exposes a discovery endpoint (``GET /models``); for the other
    services this returns an empty list rather than a guessed roster.
    """
    name, _ = split_service(service)
    if name != "pangram" or not api_key:
        return []
    if requests is None:
        import requests  # type: ignore[no-redef]
    resp = requests.get(f"{_PANGRAM_BASE}/models",
                        headers={"x-api-key": api_key}, timeout=_TIMEOUT)
    resp.raise_for_status()
    models = (resp.json() or {}).get("models") or []
    return [str(m) for m in models if isinstance(m, str)]


def _coerce_score(value) -> Optional[float]:
    """Coerce to a probability in [0, 1]; None on malformed/out-of-range.

    Out-of-range values (e.g. a 0-100 scale, or a malformed > 1 number) are
    rejected rather than guessed — banding them would fabricate a false
    "high" AI-likelihood, the worst-case honesty failure. The caller treats
    None as insufficient_signal / inconclusive.
    """
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if 0.0 <= v <= 1.0 else None
