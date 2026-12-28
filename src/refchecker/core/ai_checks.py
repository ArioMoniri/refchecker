"""AI-text score, leftover chatbot text, Content Credentials and watermark checks of a manuscript.

One implementation for single papers, list runs and the web app. All of it is
opt-in and advisory, and none of it changes a reference result. The options and
their consent rules are in :mod:`refchecker.ai_detection.cli`.
"""

from __future__ import annotations

import io
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from refchecker.utils.cache_utils import get_cached_artifact_path
from refchecker.utils.text_files import read_text_file

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# The manuscript
# ---------------------------------------------------------------------------

_USER_AGENT = 'RefChecker (https://github.com/markrussinovich/refchecker)'
#: Some publishers answer 403 to a bare agent.
_BROWSER_AGENT = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) '
                  f'Version/17.0 Safari/605.1.15 {_USER_AGENT}')


def open_access_pdf_urls(doi: str) -> List[str]:
    """Addresses of open-access PDFs of *doi*, best first. Never raises.

    Crossref's PDF links first (no key needed), then the best open-access copy
    from Unpaywall (when a contact e-mail is set) or OpenAlex.
    """
    import requests
    from refchecker.core.corpus import _contact_email

    urls: List[str] = []
    try:
        answer = requests.get(f'https://api.crossref.org/works/{doi}', headers={'User-Agent': _USER_AGENT}, timeout=15)
        if answer.status_code == 200:
            for link in ((answer.json() or {}).get('message') or {}).get('link') or []:
                if isinstance(link, dict) and 'pdf' in str(link.get('content-type', '')).lower():
                    urls.append(link.get('URL'))
    except Exception as exc:  # noqa: BLE001
        logger.debug('Crossref PDF-link lookup failed for %s: %s', doi, exc)
    try:
        # Unpaywall wants the e-mail of whoever runs the lookup. Without one,
        # OpenAlex answers the same question.
        email = _contact_email()
        lookup, params, name = (
            (f'https://api.unpaywall.org/v2/{doi}', {'email': email}, 'url_for_pdf') if email
            else (f'https://api.openalex.org/works/doi:{doi}', {'select': 'best_oa_location'}, 'pdf_url'))
        answer = requests.get(lookup, params=params, headers={'User-Agent': _USER_AGENT}, timeout=20)
        if answer.status_code == 200:
            urls.append(((answer.json() or {}).get('best_oa_location') or {}).get(name))
    except Exception as exc:  # noqa: BLE001
        logger.debug('Open-access lookup failed for %s: %s', doi, exc)
    return list(dict.fromkeys(url for url in urls if url))


def download_pdf_file(url: str, cache_dir: Optional[str]) -> Optional[str]:
    """Path of the PDF at *url*, or None when it is not a PDF or cannot be read. Never raises."""
    from refchecker.utils.url_utils import get_public

    try:
        url = str(url or '').strip()
        if not url.lower().startswith(('http://', 'https://')):
            return None
        path = get_cached_artifact_path(cache_dir, url, 'ai_body.pdf', create_dir=True)
        if path and os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        answer = get_public(url, headers={'User-Agent': _BROWSER_AGENT, 'Accept': 'application/pdf,*/*'}, timeout=60)
        content = answer.content or b''
        if answer.status_code != 200 or b'%PDF-' not in content[:1024]:
            return None  # a web page or a paywall
        return _keep(content, path)
    except Exception as exc:  # noqa: BLE001
        logger.warning('The manuscript could not be fetched from %s: %s', url, exc)
        return None


def _keep(content: bytes, path: Optional[str] = None) -> str:
    if path is None:
        handle, path = tempfile.mkstemp(suffix='.pdf', prefix='refchecker-paper-')
        os.close(handle)
    with open(path, 'wb') as out:
        out.write(content)
    return path


def fetch_manuscript(source: Optional[str], cache_dir: Optional[str]) -> Optional[str]:
    """Path of the open PDF of a paper named by an address or a DOI, or None. Never raises.

    For papers whose reference list came from Crossref or another deposit, so
    that no text was read.
    """
    source = str(source or '').strip()
    path = download_pdf_file(source, cache_dir)
    if path:
        return path
    match = re.search(r'10\.\d{4,9}/[^\s?#&]+', source)
    if match:
        for url in open_access_pdf_urls(match.group(0).rstrip('.,;)]}\'"')):
            path = download_pdf_file(url, cache_dir)
            if path:
                return path
    return None


def _manuscript(checker: Any, paper: Any, input_spec: str) -> Tuple[str, Optional[str], bool]:
    """``(text, path of the PDF, whether the PDF is a temporary file)`` of a paper the verifier read."""
    path = getattr(paper, 'file_path', None)
    pdf: Optional[str] = None
    temporary = False
    if path and not getattr(paper, 'is_url', False):
        if path.lower().endswith(('.bib', '.bbl')):
            return '', None, False  # a bibliography file is no manuscript
        if not path.lower().endswith('.pdf'):
            return read_text_file(path), None, False
        pdf = path
    elif hasattr(checker, 'download_pdf') and (path or getattr(paper, 'pdf_url', None)
                                               or re.match(r'^\d{4}\.\d{4,5}', str(paper.get_short_id()))):
        content = checker.download_pdf(paper)
        data = content.getvalue() if content else b''
        if b'%PDF-' in data[:1024]:
            pdf, temporary = _keep(data), True
    if pdf is None:
        pdf = fetch_manuscript(input_spec, checker.cache_dir)
        temporary = bool(pdf) and not checker.cache_dir
    if pdf is None:
        return '', None, False
    with open(pdf, 'rb') as handle:
        return checker.extract_text_from_pdf(io.BytesIO(handle.read())) or '', pdf, temporary


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------

@dataclass
class AIChecks:
    """What to check, and how. ``backend`` is None without ``--ai-detection``."""

    backend: Optional[str] = None
    #: provider, api_key, model and endpoint of the model that judges with ``llm-judge``
    judge: Dict[str, Any] = field(default_factory=dict)
    service: str = 'pangram'
    service_key: Optional[str] = None
    consent: bool = False
    detectors: List[str] = field(default_factory=list)
    watermark_profile: Optional[str] = None
    provenance_metadata: bool = False
    chatbot_traces: bool = False
    openai_provenance: bool = False
    openai_key: Optional[str] = None

    def detect(self, text: Optional[str], title: Optional[str] = None, check_id: Any = None) -> Dict[str, Any]:
        """The score of the chosen engine; with several detectors, that of the first one."""
        from refchecker.ai_detection import run_detection

        options: Dict[str, Any] = {}
        if self.backend in ('llm-judge', 'llm'):
            options = dict(self.judge)
        elif self.backend == 'api':
            options = {'service': self.service, 'api_key': self.service_key, 'consent': self.consent}
        elif self.detectors:
            options = {'detector': self.detectors[0]}
        return run_detection(text or '', title=title, backend=self.backend, check_id=check_id, **options).to_dict()

    @property
    def several_detectors(self) -> bool:
        return self.backend == 'local' and len(self.detectors) > 1

    def compare(self, text: Optional[str]) -> Dict[str, Any]:
        """Every chosen detector side by side; stored under ``multi`` of the result."""
        from refchecker.ai_detection import run_detectors
        return run_detectors(text or '', self.detectors)

    def marks(self, text: Optional[str], pdf_path: Optional[str]) -> Optional[Dict[str, Any]]:
        """Chatbot traces, Content Credentials and watermarks; None when not asked for.

        The text never leaves the computer; the pictures do only with
        ``openai_provenance``. The search for leftover chatbot text also runs
        whenever AI-text detection is on.
        """
        from refchecker.watermark import run_watermark_checks
        return run_watermark_checks(
            text, profile=self.watermark_profile, pdf_path=pdf_path, provenance_metadata=self.provenance_metadata,
            chatbot_traces=self.chatbot_traces or bool(self.backend), openai_provenance=self.openai_provenance,
            openai_api_key=self.openai_key)

    # -- command line --------------------------------------------------------

    @classmethod
    def from_args(cls, args: Any) -> Optional['AIChecks']:
        """The checks the parsed options ask for, or None. ``prepare(args)`` has checked them."""
        from refchecker.ai_detection.cli import openai_key

        checks = cls(
            backend=args.ai_detection, service=args.ai_detection_service, service_key=args.ai_detection_key,
            consent=bool(args.ai_detection_consent), detectors=list(args._selected_detectors),
            watermark_profile=args.watermark_profile, provenance_metadata=args.provenance_metadata,
            chatbot_traces=args.chatbot_traces, openai_provenance=args.openai_provenance, openai_key=openai_key(args))
        wanted = (checks.backend, checks.watermark_profile, checks.provenance_metadata, checks.chatbot_traces,
                  checks.openai_provenance)
        return checks if any(wanted) else None

    def run(self, checker: Any, paper: Any, input_spec: str) -> Dict[str, Any]:
        """``ai_detection`` and ``watermark`` of one paper, in the shape the web app stores.

        A problem is reported in the result and never discards the reference results.
        """
        from refchecker.ai_detection.base import make_unavailable

        text, pdf, temporary = '', None, False
        try:
            text, pdf, temporary = _manuscript(checker, paper, input_spec)
        except Exception as exc:  # noqa: BLE001 - the checks then say that there is no text
            logger.warning('The text of %s could not be read for the AI checks: %s', input_spec, exc)
        result: Dict[str, Any] = {}
        try:
            if self.backend:
                try:
                    result['ai_detection'] = self.detect(text, getattr(paper, 'title', None))
                except Exception as exc:  # noqa: BLE001
                    logger.warning('AI detection failed for %s: %s', input_spec, exc)
                    result['ai_detection'] = make_unavailable('detection_error', self.backend).to_dict()
                if self.several_detectors:
                    try:
                        result['ai_detection']['multi'] = self.compare(text)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning('The comparison of detectors failed for %s: %s', input_spec, exc)
            try:
                marks = self.marks(text, pdf)
                if marks is not None:
                    result['watermark'] = marks
            except Exception as exc:  # noqa: BLE001
                logger.warning('Watermark/provenance check failed for %s: %s', input_spec, type(exc).__name__)
        finally:
            if temporary and pdf:
                os.unlink(pdf)
        return result


def run_for_paper(checks: Optional[AIChecks], checker: Any, paper: Any, input_spec: Optional[str],
                  printer: Callable[[str], None] = print) -> Optional[Dict[str, Any]]:
    """Run the checks of a single paper or list run, print them, and return the entry for the report."""
    if checks is None or paper is None:
        return None
    try:
        source_url = checker._get_source_paper_url(paper)
    except Exception:  # noqa: BLE001 - only a label
        source_url = input_spec or ''
    result = checks.run(checker, paper, input_spec or source_url)
    for line in report_lines(result):
        printer(line)
    return {'source_paper_id': paper.get_short_id(), 'source_title': getattr(paper, 'title', '') or '',
            'source_url': source_url, **result}


# ---------------------------------------------------------------------------
# Text of the results
# ---------------------------------------------------------------------------

#: Why there is no score, with the next step on the command line.
_NO_SCORE = {
    'no_body_text': 'No text of the paper was available: the input is a reference list, or no open PDF was found.',
    'too_short': 'The text is too short to assess (under about 300 words).',
    'technical_section': 'The text is mostly equations, code or citations.',
    'model_not_installed': 'The detector is not installed. --list-detectors shows the detectors; --add-detector KEY installs one.',
    'deps_not_installed': 'The local detectors need two more packages: pip install torch transformers',
    'model_load_failed': 'The detector could not be loaded.',
    'inference_failed': 'The detector failed on this text.',
    'llm_not_configured': 'No usable language model: give --llm-provider and its key.',
    'llm_call_failed': 'The language model did not answer the request.',
    'api_key_missing': 'The detection service needs a key: --ai-detection-key KEY',
    'api_call_failed': 'The detection service did not answer the request.',
    'timeout': 'The detection took too long and was stopped.',
}


def report_lines(result: Dict[str, Any]) -> List[str]:
    """The ``watermark`` and ``ai_detection`` parts of a result as plain text, for every text report."""
    lines: List[str] = []
    wm = result.get("watermark")
    if isinstance(wm, dict):
        from refchecker.watermark import summary_lines
        lines.append("")
        lines.append("AI marks and chatbot traces (advisory)")
        for line in summary_lines(wm):
            lines.append(f"  {line}")

    ai = result.get("ai_detection")
    if ai is not None and isinstance(ai, dict):
        lines.append("")
        band = ai.get("band") or ai.get("label") or "n/a"
        score = ai.get("overall_score", ai.get("score"))
        lines.append(f"AI-text detection (advisory): band={band} score={score} "
              f"backend={ai.get('backend_used') or ai.get('backend')}")
        if ai.get("summary"):
            lines.append(f"  {ai['summary']}")
        from refchecker.ai_detection.base import abstain_note
        if abstain_note(ai):
            lines.append(f"  {abstain_note(ai)}")
        elif ai.get("abstain_reason") in _NO_SCORE:
            lines.append(f"  {_NO_SCORE[ai['abstain_reason']]}")
        if ai.get("calibrated") is False and str(ai.get("backend_used") or "").startswith("local"):
            capped = " — band capped at medium" if ai.get("band_capped") else ""
            lines.append(f"  UNCALIBRATED detector ({ai.get('detector_key') or 'local'}): "
                  f"no low-false-positive operating point{capped}.")
        elif ai.get("calibrated") and ai.get("threshold_source"):
            lines.append(f"  high band at score >= {ai.get('high_threshold')} "
                  f"({ai.get('threshold_source')})")
        # Multi-detector compare (R61): show each detector's OWN verdict — no
        # synthetic ensemble; an uninstalled detector shows no score.
        multi = ai.get("multi")
        if isinstance(multi, dict) and multi.get("detectors"):
            lines.append("  Detectors compared (each verdict shown honestly):")
            for d in multi.get("detectors") or []:
                dscore_raw = d.get("overall_score", d.get("score"))
                dscore = dscore_raw if dscore_raw is not None else "—"
                dband = d.get("band") or "n/a"
                cal = "" if d.get("calibrated") or dscore_raw is None \
                    else " [uncalibrated, capped at medium]"
                lines.append(f"    - {d.get('key')}: band={dband} score={dscore}{cal}")
            comp = multi.get("comparison") or {}
            if comp.get("band_agreement") is not None:
                agree = "agree" if comp.get("band_agreement") else "DISAGREE"
                lines.append(f"    (document-band: {agree})")
    return lines
