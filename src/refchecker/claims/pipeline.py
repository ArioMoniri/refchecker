"""The citation check itself: one implementation for the CLIs, bulk runs and the web app.

``scan`` is free and deterministic. ``run_citation_check`` splits cited
sentences into claims, reads the cited works, and asks the configured model
about each claim. It never raises for a problem with one claim: every claim
ends with a verdict or with a reason why there is none.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Collection, Dict, List, Optional, Sequence, Tuple

from . import labels as L
from .budget import Budget, BudgetReached, price_basis
from .cache import SHARED, AnswerCache, make_key
from .document import Document, Sentence, SentenceLocator, build_sentences
from .judge import cuts_negation, decide, verify_quotes
from .llm_json import AnswerError, UnfaithfulClaim, dropped_hedge, dropped_negation, negation_outside, read_judgement, read_split
from .markers import CitationScan, Mention, cited_fields, find_mentions, fold
from .model import CallFailed, ClaimModel, RunFailed, Stopped
from .passages import PARAMETERS, content_words
from .prompts import judge_prompt, repair_prompt, split_prompt
from .quotes import normalise
from .sources import Source, fetch_source, utc_now
from .tiers import citation_line, existence_row, tier_counts
from .versions import (JUDGE_PROMPT_VERSION, NORMALISER_VERSION, RETRIEVAL_VERSION, RULES_VERSION, SEGMENT_VERSION,
                       SPLIT_PROMPT_VERSION, versions)

logger = logging.getLogger(__name__)

DEFAULT_MAX_CLAIMS = 50
MAX_CLAIMS_LIMIT = 1000
CALLS_PER_CLAIM = 4
MODEL_WORKERS = 3
SOURCE_WORKERS = 2

RUNNING = 'running'
COMPLETE = 'complete'
PARTIAL = 'partial'
CANCELLED = 'cancelled'
FAILED = 'failed'
ABSTAINED = 'abstained'


@dataclass
class Options:
    max_claims: int = DEFAULT_MAX_CLAIMS
    max_calls: Optional[int] = None
    max_tokens: Optional[int] = None
    max_usd: Optional[float] = None
    use_cache: bool = True
    cache_dir: Optional[str] = None
    workers: int = MODEL_WORKERS

    def validate(self, basis: str = 'table') -> None:
        """Raise ``ValueError`` with a message for the user."""
        if not 1 <= int(self.max_claims) <= MAX_CLAIMS_LIMIT:
            raise ValueError(f'The claim limit must be between 1 and {MAX_CLAIMS_LIMIT}.')
        for name, value in (('call', self.max_calls), ('token', self.max_tokens)):
            if value is not None and int(value) < 1:
                raise ValueError(f'The {name} limit must be at least 1.')
        if self.max_usd is not None:
            if not (math.isfinite(float(self.max_usd)) and float(self.max_usd) > 0):
                raise ValueError('The spending limit must be a number greater than 0.')
            if basis == 'unknown':
                raise ValueError('The price of this model is not known, so a spending limit cannot be kept. '
                                 'Set a limit on calls or tokens instead.')

    def call_limit(self) -> int:
        return int(self.max_calls) if self.max_calls else CALLS_PER_CLAIM * int(self.max_claims)


@dataclass
class _Unit:
    """One sentence with the citations printed in it."""
    sentence: Sentence
    mentions: List[Mention]


@dataclass
class _Claim:
    row: Dict[str, Any]
    ref: int
    unit: _Unit


@dataclass
class ScanResult:
    citations: CitationScan
    units: List[_Unit]
    references: List[Dict[str, Any]]
    unresolved: List[Dict[str, Any]]
    not_covered: int
    in_tables: int = 0
    raw_references: List[Dict[str, Any]] = field(default_factory=list)


def _sha(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode('utf-8', 'replace')).hexdigest()


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

def reference_identity(reference: Dict[str, Any]) -> str:
    """Stable id of a cited work within a paper, independent of its position."""
    fields = cited_fields(reference)
    title = fold(fields.get('title') or reference.get('title'))
    if title:
        key = ['title', title, str(fields.get('year') or '')]
    else:
        key = ['other', fold(fields.get('raw_text') or ''), str(reference.get('doi') or reference.get('cited_url') or '')]
    return _sha(key)[:12]


def reference_rows(references: Sequence[Dict[str, Any]], is_complete: bool = True) -> List[Dict[str, Any]]:
    """Identity, cited text and existence tier of every reference, in list order."""
    rows, seen = [], {}
    for position, reference in enumerate(references):
        fields = cited_fields(reference)
        identity = reference_identity(reference)
        seen[identity] = seen.get(identity, 0) + 1
        if seen[identity] > 1:
            identity = f'{identity}-{seen[identity]}'
        authors = fields.get('authors') or reference.get('authors') or []
        if isinstance(authors, str):
            authors = [authors]
        authors = [str(a.get('name') if isinstance(a, dict) else a) for a in authors if a]
        cited = {'authors': authors, 'year': fields.get('year') or reference.get('year'), 'title': fields.get('title') or reference.get('title'),
                 'venue': fields.get('venue') or fields.get('journal'), 'doi': fields.get('doi'),
                 'url': fields.get('cited_url') or fields.get('url')}
        rows.append({
            'ref_id': identity, 'position': position, 'number': reference.get('index') or position + 1,
            'title': cited['title'] or '', 'authors': authors, 'year': cited['year'],
            'doi': reference.get('doi') or cited['doi'], 'cited_text': fields.get('raw_text') or citation_line(cited),
            **existence_row(reference, is_complete),
        })
    return rows


def references_hash(references: Sequence[Dict[str, Any]]) -> str:
    """Changes when a reference or its verification result changes."""
    return _sha([[row['ref_id'], row['tier']] for row in reference_rows(references)])[:16]


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------

def scan(document: Document, references: Sequence[Dict[str, Any]], is_complete: bool = True) -> ScanResult:
    """Cited sentences and the references they point to. No model, no network."""
    references = [reference for reference in references if isinstance(reference, dict)]
    rows = reference_rows(references, is_complete)
    citations = find_mentions(document, references)
    units: List[_Unit] = []
    unresolved: List[Dict[str, Any]] = []
    not_covered = in_tables = 0
    if not citations.abstained:
        sentences = build_sentences(document, [(mention.start, mention.end) for mention in citations.mentions])
        pointer = 0
        for mention in citations.mentions:
            while pointer < len(sentences) - 1 and sentences[pointer].end <= mention.start:
                pointer += 1
            sentence = sentences[pointer]
            if _is_table_text(sentence.text):
                in_tables += 1
                continue
            if units and units[-1].sentence.id == sentence.id:
                units[-1].mentions.append(mention)
            else:
                units.append(_Unit(sentence, [mention]))
            for item in mention.unresolved:
                unresolved.append({'sentence_id': sentence.id, 'sentence': sentence.text, 'sentence_start': sentence.start,
                                   'sentence_end': sentence.end, 'marker': mention.marker, 'token': item['token'],
                                   'reason': item['reason'], 'reason_text': L.UNRESOLVED_TEXT[item['reason']],
                                   'page': document.page_at(mention.start, mention.end)})
        if citations.style in ('bracket', 'alpha-key'):
            not_covered = len(_NUMBERED_MARK.findall(document.after_references))
            in_tables += sum(len(_NUMBERED_MARK.findall(text)) for text in document.excluded)
        if citations.numbering == 'printed':
            from .markers import printed_numbers
            for number, positions in sorted((printed_numbers(document, references) or {}).items(), reverse=True):
                for position in positions:
                    rows[position]['number'] = number
    return ScanResult(citations, units, rows, unresolved, not_covered, in_tables, references)


_NUMBERED_MARK = re.compile(r'\[[A-Za-z]{0,4}\+?\d[\d,;\s\u2013-]*[a-z]?\]')


def _is_table_text(text: str) -> bool:
    """A run without a full stop that holds several numbers is a table row read as text."""
    if re.search(r'[.!?:;]["\')\]\u201d\u2019]*[\s\d\u00b9\u00b2\u00b3\u2070-\u2079,\u2013\[\]-]*$', text):
        return False
    return len(re.findall(r'(?<![\w.])\d+(?:[.,]\d+)*(?!\w)', _NUMBERED_MARK.sub(' ', text))) >= 2


def _pairs(unit: _Unit) -> List[Tuple[int, int]]:
    return [(index, ref) for index, mention in enumerate(unit.mentions) for ref in mention.refs]


def needs_file(row: Dict[str, Any], uploads: Collection[str] = ()) -> bool:
    """Nothing is fetched for this reference, because the text could be from another work."""
    return row['tier'] in (L.TIER_MAJOR, L.TIER_COULD_NOT_CHECK) and row['ref_id'] not in uploads


def scan_summary(result: ScanResult, options: Optional[Options] = None, uploads: Collection[str] = ()) -> Dict[str, Any]:
    """Counts for the start form, and an upper bound on calls. Costs nothing. *uploads*: ids of references with a file."""
    options = options or Options()
    citations = result.citations
    minimum = sum(len(_pairs(unit)) for unit in result.units)
    blocked = {row['position'] for row in result.references if needs_file(row, uploads)}
    open_units = [unit for unit in result.units if any(ref not in blocked for _, ref in _pairs(unit))]
    split_calls = sum(1 for unit in open_units if _needs_model_split(unit))
    claims = min(sum(1 for unit in open_units for _, ref in _pairs(unit) if ref not in blocked), options.max_claims)
    cited = {ref for unit in result.units for _, ref in _pairs(unit)}
    return {
        'style': citations.style, 'confidence': citations.confidence, 'abstained': citations.abstained,
        'reason': citations.reason, 'reason_text': L.ABSTAIN_TEXT.get(citations.reason or ''),
        'sentences': len(result.units), 'claims_at_least': minimum,
        'references_cited': len(cited), 'references_need_file': len(cited & blocked), 'sentences_open': len(open_units),
        'numbering': citations.numbering, 'numbering_text': L.NUMBERING_NOTICE if citations.numbering == 'position' else None,
        'references': len(result.references), 'unresolved': len(result.unresolved),
        'calls_at_most': min(options.call_limit(), 2 * split_calls + CALLS_PER_CLAIM * claims),
    }


# ---------------------------------------------------------------------------
# Claims of one sentence
# ---------------------------------------------------------------------------

_SPLIT_WORDS = re.compile(r';|\b(?:whereas|but|while|although|however|and)\b', re.I)
_CREDIT_WORDS = re.compile(r'\b(?:we|was|were)\b.{0,80}\b(?:used|using|applied|adopted|performed|implemented|analy[sz]ed|'
                           r'calculated|computed|assessed|followed|software|package|library|dataset|toolkit)\b', re.I)
_POINTER_LEFT = re.compile(r'(?:^|[(;,.])\s*(?:please\s+)?(?:see|cf\.?|reviewed\s+(?:in|by)|for\s+(?:a\s+)?(?:recent\s+)?reviews?,?(?:\s+see)?|'
                           r'for\s+(?:more\s+)?details?,?(?:\s+see)?)\s*(?:also\s+)?(?:refs?\.?|references?)?\s*$', re.I)
_POINTER_MARKER = re.compile(r'^[(\[]\s*(?:see|cf\.?|reviewed\s+(?:in|by)|for\s+(?:a\s+)?reviews?)\b', re.I)


def _needs_model_split(unit: _Unit) -> bool:
    text = unit.sentence.text
    if not any(mention.refs for mention in unit.mentions):
        return False
    return len(unit.mentions) > 1 or len(text.split()) > 30 or bool(_SPLIT_WORDS.search(text)) or bool(_CREDIT_WORDS.search(text))


def _without_markers(document: Document, unit: _Unit, start: int, end: int) -> str:
    """The wording between two offsets with the citations taken out."""
    pieces, position = [], start
    for mention in unit.mentions:
        if mention.end <= start or mention.start >= end:
            continue
        low = max(mention.start, position)
        # "Roe et al. (2020) found ..." keeps its subject.
        opening = re.search(r'\s*[(\[]', mention.marker)
        if mention.style == 'author-year' and opening and opening.start() > 0:
            low = max(position, mention.start + opening.start())
        pieces.append(document.text[position:low])
        position = max(position, min(mention.end, end))
    pieces.append(document.text[position:end])
    text = re.sub(r'\s+', ' ', ' '.join(piece.strip() for piece in pieces if piece.strip()))
    return _tidy(text)


_LEFT_OPEN = re.compile(r'[(\[]\s*(?:(?:please\s+)?(?:see|cf\.?|e\.\s?g\.?|i\.\s?e\.?|reviewed\s+(?:in|by)|for\s+(?:a\s+)?reviews?|also|refs?\.?|'
                        r'references?|and)\b\.?[\s,;]*)*[\s,;]*(?:[)\]]|$)', re.I)


def _tidy(text: str) -> str:
    """Remove what a citation leaves behind: "()", "(e.g.,)", "(see" and a bracket without its other half."""
    text = _LEFT_OPEN.sub(' ', text)
    open_at: List[int] = []
    single = set()
    for index, char in enumerate(text):
        if char in '([':
            open_at.append(index)
        elif char in ')]':
            if open_at:
                open_at.pop()
            else:
                single.add(index)
    single.update(open_at)
    text = ''.join(' ' if index in single else char for index, char in enumerate(text))
    return re.sub(r'\s+([.,;:)\]])', r'\1', re.sub(r'\s+', ' ', text)).strip(' ,;')


def _segment(document: Document, unit: _Unit, index: int) -> Tuple[int, int, bool]:
    """Part of the sentence one citation covers when the model did not say: ``(start, end, whole)``."""
    sentence, mentions = unit.sentence, unit.mentions
    if len(mentions) == 1:
        return sentence.start, sentence.end, True
    start = mentions[index - 1].end if index else sentence.start
    end = mentions[index].start
    if len(content_words(_without_markers(document, unit, start, end))) < 2:
        start = mentions[index].start
        end = mentions[index + 1].start if index + 1 < len(mentions) else sentence.end
    return start, end, False


def _says_see(document: Document, unit: _Unit, mention: Mention) -> bool:
    """The citation is introduced with "see", "cf." or "for a review"."""
    left = document.text[unit.sentence.start:mention.start]
    return bool(_POINTER_MARKER.match(mention.marker) or _POINTER_LEFT.search(left))


def _is_pointer(document: Document, unit: _Unit, mention: Mention) -> bool:
    if _says_see(document, unit, mention):
        return True
    return len(content_words(_without_markers(document, unit, unit.sentence.start, unit.sentence.end))) < 2


def _fallback_claims(document: Document, unit: _Unit, indexes: Sequence[int]) -> List[Dict[str, Any]]:
    out = []
    for index in indexes:
        mention = unit.mentions[index]
        start, end, _whole = _segment(document, unit, index)
        pointer = _is_pointer(document, unit, mention)
        text = _without_markers(document, unit, start, end)
        if pointer or not content_words(text):
            # Nothing to check, or no words of its own: the sentence is shown as it is.
            start, end = unit.sentence.start, unit.sentence.end
            text = _without_markers(document, unit, start, end) or unit.sentence.text
        out.append({'mention': index, 'kind': 'pointer' if pointer else 'finding', 'text': text, 'start': start, 'end': end,
                    'split': 'whole_sentence'})
    return out


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

#: Claims that need no call, so they do not use up the claim limit.
_NOT_COUNTED = (L.R_NO_CHECKABLE_CLAIM, L.R_REFERENCE_NOT_CONFIRMED)


class _NoAnswer(Exception):
    pass


class CitationCheck:
    """One run. Use :func:`run_citation_check`."""

    def __init__(self, document: Document, references: Sequence[Dict[str, Any]], model: Optional[ClaimModel], options: Options,
                 *, uploads: Optional[Dict[str, Source]] = None, previous: Optional[Dict[str, Any]] = None,
                 on_update: Optional[Callable[[Dict[str, Any]], None]] = None, should_stop: Optional[Callable[[], bool]] = None,
                 tracker_id: Optional[str] = None, fetch: Optional[Callable] = None, viewer: Optional[Document] = None,
                 run_id: Optional[str] = None, cache_scope: str = SHARED, is_complete: bool = True,
                 cache: Optional[AnswerCache] = None):
        self.document = document
        self.model = model
        self.options = options
        self.uploads = uploads or {}
        self.previous = {row['id']: row for row in (previous or {}).get('claims') or []}
        self._previous_run = previous or {}
        self.on_update = on_update
        self.should_stop = should_stop or (lambda: False)
        self.fetch = fetch
        self.cache = cache or AnswerCache(options.cache_dir)
        self.cache_scope = cache_scope
        self.scan = scan(document, references, is_complete)
        self.viewer = viewer
        self._lock = threading.RLock()
        self._sources: Dict[int, 'Future[Source]'] = {}
        self._claims: List[_Claim] = []
        self._blocked = {row['position'] for row in self.scan.references if needs_file(row, self.uploads)}
        self._unsplit = 0          # sentences the model has not split, each counted once per cited reference
        self._update_failed = False
        run_id = run_id or uuid.uuid4().hex
        basis = price_basis(model.provider, model.model) if model else 'unknown'
        options.validate(basis)
        self.budget = Budget(str(tracker_id) if tracker_id is not None else f'claims:{run_id}', max_calls=options.call_limit(),
                             max_tokens=options.max_tokens, max_usd=options.max_usd, basis=basis,
                             model=model.model if model else None)
        citations = self.scan.citations
        self.run: Dict[str, Any] = {
            'schema': versions()['schema'], 'run_id': run_id, 'state': RUNNING, 'stop_reason': None,
            'started_at': utc_now(), 'finished_at': None,
            'provider': model.provider if model else None, 'model': model.model if model else None,
            'temperature': model.temperature_record() if model else None,
            'versions': versions(), 'retrieval_parameters': dict(PARAMETERS),
            'limits': {'max_claims': options.max_claims, 'max_calls': options.call_limit(), 'max_tokens': options.max_tokens,
                       'max_usd': options.max_usd, 'selection': 'document order'},
            'document': {'sha256': document.sha256, 'chars': len(document.text), 'pages': document.pages, 'read_as': document.kind,
                         'warnings': list(document.warnings), 'excluded_blocks': len(document.excluded),
                         'citations_after_reference_list': self.scan.not_covered, 'citations_in_tables': self.scan.in_tables},
            'references_hash': _sha([[row['ref_id'], row['tier']] for row in self.scan.references])[:16],
            'style': {'name': citations.style, 'confidence': citations.confidence, 'abstained': citations.abstained,
                      'reason': citations.reason, 'reason_text': L.ABSTAIN_TEXT.get(citations.reason or ''),
                      'numbering': citations.numbering,
                      'numbering_text': L.NUMBERING_NOTICE if citations.numbering == 'position' and not citations.abstained else None},
            'references': self.scan.references, 'sentences': self._sentence_rows(), 'claims': [],
            'unresolved': self.scan.unresolved, 'counts': {}, 'usage': self.budget.usage(),
            'notice': L.NOTICE_MODEL, 'limits_text': L.LIMITS,
        }

    # -- setup ---------------------------------------------------------------

    def _sentence_rows(self) -> List[Dict[str, Any]]:
        locator = SentenceLocator(self.viewer) if self.viewer is not None and self.viewer.boxes else None
        rows = []
        for unit in self.scan.units:
            sentence = unit.sentence
            if locator:
                page, rects = locator.locate(sentence.text)
            else:
                page, rects = sentence.page, self.document.rects(sentence.start, sentence.end)
            rows.append({
                'id': sentence.id, 'text': sentence.text, 'start': sentence.start, 'end': sentence.end,
                'before': sentence.before, 'after': sentence.after, 'page': page, 'rects': rects,
                'markers': [{'text': mention.marker, 'start': mention.start - sentence.start, 'end': mention.end - sentence.start}
                            for mention in unit.mentions],
            })
        return rows

    # -- results -------------------------------------------------------------

    def _counts(self) -> Dict[str, Any]:
        counts: Dict[str, Any] = {verdict: 0 for verdict in L.VERDICTS}
        pending = 0
        reasons: Dict[str, int] = {}
        for claim in self._claims:
            verdict = claim.row['verdict']
            if verdict is None:
                pending += 1
                continue
            counts[verdict] += 1
            if claim.row['reason']:
                reasons[claim.row['reason']] = reasons.get(claim.row['reason'], 0) + 1
        total = len(self._claims)
        return {**counts, 'pending': pending, 'unresolved': len(self.scan.unresolved),
                'claims': total, 'total': total + len(self.scan.unresolved),
                'checked': total - pending - counts[L.NOT_CHECKED], 'reasons': reasons,
                # More claims can appear when the remaining sentences are split.
                'total_is_lower_bound': self._unsplit > 0, 'sentences_not_split': self._unsplit,
                'earlier_kept': sum(1 for claim in self._claims if 'earlier_result_kept' in claim.row['flags']),
                'tiers': tier_counts(self.scan.references)}

    def _publish(self) -> None:
        with self._lock:
            self.run['claims'] = [claim.row for claim in self._claims]
            self.run['counts'] = self._counts()
            self.run['usage'] = self.budget.usage()
            if self.model:
                self.run['temperature'] = self.model.temperature_record()
            if not self.on_update:
                return
            try:
                self.on_update(self.run)
            except Exception as error:  # noqa: BLE001 - showing progress must not cost a paid result
                if self.run['state'] != RUNNING:
                    raise
                if not self._update_failed:
                    self._update_failed = True
                    logger.error('citation check: progress could not be saved (%s)', type(error).__name__)

    def _set(self, claim: _Claim, verdict: str, reason: Optional[str] = None, **values: Any) -> None:
        with self._lock:
            row = claim.row
            row.update(values)
            row['verdict'], row['reason'] = verdict, reason
            row['label'] = L.VERDICT_LABELS[verdict]
            row['reason_text'] = L.REASON_TEXT.get(reason) if reason else None
            row['result_hash'] = _sha([verdict, reason, [item['quote'] for item in row['evidence']]])[:16]
        self._publish()

    def _skip(self, claim: _Claim, reason: str) -> None:
        if not self._keep_earlier(claim):
            self._set(claim, L.NOT_CHECKED, reason)

    def _same_setup(self) -> bool:
        """The previous run asked the same model the same way about the same text."""
        before, now = self._previous_run.get('versions') or {}, self.run['versions']
        names = ('segment', 'split_prompt', 'judge_prompt', 'retrieval', 'normaliser', 'rules')
        return (all(self._previous_run.get(name) == self.run[name] for name in ('provider', 'model'))
                and all(before.get(name) == now[name] for name in names)
                and (self._previous_run.get('document') or {}).get('sha256') == self.document.sha256)

    def _keep_earlier(self, claim: _Claim) -> bool:
        """A call that failed does not erase the result it was meant to renew."""
        earlier = self.previous.get(claim.row['id'])
        if not earlier or earlier.get('verdict') in (None, L.NOT_CHECKED) or not self._same_setup():
            return False
        source, upload = earlier.get('source') or {}, self.uploads.get(claim.row['ref_id'])
        if (upload.sha256 != source.get('sha256')) if upload else (source.get('kind') == L.BASIS_UPLOAD or claim.ref in self._blocked):
            return False
        keep = {name: earlier.get(name) for name in ('evidence', 'missing', 'model_note', 'dropped_quotes', 'judge_key', 'judged_at', 'rules',
                                                     'second_reading_at', 'source', 'passages_read', 'passages_total')}
        flags = [*[flag for flag in earlier.get('flags') or [] if flag != 'earlier_result_kept'], 'earlier_result_kept']
        self._set(claim, earlier['verdict'], earlier.get('reason'), from_cache=True, flags=flags, **keep)
        return True

    # -- step 1: claims ------------------------------------------------------

    def _ask(self, step: str, prompt: str, read: Callable[[str], Any]) -> Any:
        """One call and at most one repair."""
        assert self.model is not None
        problem: Optional[AnswerError] = None
        for attempt in range(2):
            text = self.model.call(step, repair_prompt(prompt, str(problem)) if problem else prompt, self.budget, self.should_stop)
            if not text.strip():
                raise _NoAnswer()
            try:
                return read(text)
            except AnswerError as error:
                problem = error
        raise problem  # type: ignore[misc]

    def _split_unit(self, unit: _Unit) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """``(claims, failure)`` of one sentence; *failure* is a not-checked reason."""
        indexes = self._linked(unit)
        if not _needs_model_split(unit) or self._nothing_to_read(unit):
            # Without a text to compare, a split would cost a call and lead nowhere.
            return self._whole(unit), None
        sentence = unit.sentence
        pointers = [index for index in indexes if _says_see(self.document, unit, unit.mentions[index])]
        cites = {f'C{index + 1}': index for index in indexes if index not in pointers}
        if not cites:
            return self._whole(unit), None
        context = f'{sentence.before} {sentence.after}'
        key = make_key('split', {**self._model_key(), 'prompt': SPLIT_PROMPT_VERSION, 'input': SEGMENT_VERSION, 'rules': RULES_VERSION,
                                 'sentence': normalise(sentence.text)[0], 'context': _sha(context),
                                 'cites': [[cite, unit.mentions[index].marker] for cite, index in cites.items()]})
        cached = self.cache.get(key) if self.options.use_cache else None
        if cached:
            answer = cached['answer']
        else:
            prompt = split_prompt(sentence.text, sentence.before, sentence.after,
                                  [{'cite': cite, 'marker': unit.mentions[index].marker} for cite, index in cites.items()])
            try:
                answer = self._ask('split', prompt, lambda text: read_split(text, sentence.text, context, list(cites)))
            except UnfaithfulClaim:
                return self._whole(unit), L.R_CLAIM_NOT_FAITHFUL
            except AnswerError:
                return self._whole(unit), L.R_INVALID_OUTPUT
            except _NoAnswer:
                return self._whole(unit), L.R_MODEL_NO_ANSWER
            except CallFailed:
                return self._whole(unit), L.R_MODEL_ERROR
            self.cache.put(key, {'answer': answer, 'at': utc_now()})
        claims = [{'mention': cites[item['cite']], 'kind': item['kind'], 'text': item['text'], 'start': sentence.start + item['start'],
                   'end': sentence.start + item['end'], 'split': 'model'} for item in answer]
        covered = {claim['mention'] for claim in claims}
        # A citation the model left out keeps its part of the sentence, unless that part loses a "not".
        for part in _fallback_claims(self.document, unit, [index for index in indexes if index not in covered]):
            if part['kind'] != 'pointer' and dropped_negation(part['text'], sentence.text, part['start'] - sentence.start, part['end'] - sentence.start):
                part['failure'] = L.R_CLAIM_NOT_FAITHFUL
            claims.append(part)
        claims.sort(key=lambda claim: (claim['mention'], claim['start']))
        return claims, None

    @staticmethod
    def _linked(unit: _Unit) -> List[int]:
        return [index for index, mention in enumerate(unit.mentions) if mention.refs]

    def _nothing_to_read(self, unit: _Unit) -> bool:
        return all(ref in self._blocked for _, ref in _pairs(unit))

    def _whole(self, unit: _Unit) -> List[Dict[str, Any]]:
        return _fallback_claims(self.document, unit, self._linked(unit))

    def _earlier_parts(self, unit: _Unit) -> List[Dict[str, Any]]:
        """The split of this sentence in the previous run, for when it cannot be asked for now."""
        if not self._same_setup():
            return []
        parts: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
        for row in self._previous_run.get('claims') or []:
            if row.get('sentence_id') != unit.sentence.id:
                continue
            mention = int(str(row['group_id']).rsplit(':', 1)[-1])
            if mention >= len(unit.mentions) or row['ref_id'] not in {self.scan.references[ref]['ref_id'] for ref in unit.mentions[mention].refs}:
                return []
            parts[(mention, row['text'], row['start'], row['end'])] = {
                'mention': mention, 'kind': row['kind'], 'text': row['text'], 'start': row['start'], 'end': row['end'], 'split': row['split']}
        found = list(parts.values())
        return found if any(part['split'] == 'model' for part in found) else []

    def _add_claims(self, unit: _Unit, parts: Sequence[Dict[str, Any]], failure: Optional[str], occurrences: Dict[str, int]) -> None:
        sentence_key = normalise(unit.sentence.text)[0]
        for part in parts:
            mention = unit.mentions[part['mention']]
            for ref in mention.refs:
                reference = self.scan.references[ref]
                base = _sha([sentence_key, reference['ref_id'], normalise(part['text'])[0]])
                occurrences[base] = occurrences.get(base, 0) + 1
                flags = []
                if len(mention.refs) > 1:
                    flags.append('grouped_citation')
                if part['kind'] not in ('pointer', 'credit'):
                    if part['split'] == 'whole_sentence' and len(unit.mentions) > 1:
                        flags.append('not_split')
                    place = (part['text'], unit.sentence.text, part['start'] - unit.sentence.start, part['end'] - unit.sentence.start)
                    if part['split'] == 'model' and dropped_hedge(*place):
                        flags.append('hedge_dropped')
                    if negation_outside(*place):
                        flags.append('negation_outside_claim')
                row = {
                    'id': _sha([base, occurrences[base]])[:16], 'sentence_id': unit.sentence.id, 'ref_id': reference['ref_id'],
                    'ref_position': ref, 'ref_number': reference['number'],
                    'group_id': f"{unit.sentence.id}:{part['mention']}", 'group_size': len(mention.refs), 'marker': mention.marker,
                    'text': part['text'], 'start': part['start'], 'end': part['end'], 'kind': part['kind'], 'split': part['split'],
                    'verdict': None, 'label': None, 'reason': None, 'reason_text': None, 'evidence': [], 'missing': None,
                    'model_note': None, 'dropped_quotes': 0, 'flags': flags, 'source': None, 'passages_read': None,
                    'passages_total': None, 'judge_key': None, 'from_cache': False, 'judged_at': None, 'second_reading_at': None,
                    'result_hash': None, 'rules': None,
                }
                claim = _Claim(row, ref, unit)
                self._claims.append(claim)
                if part['kind'] in ('pointer', 'credit'):
                    self._mark(claim, L.R_NO_CHECKABLE_CLAIM)
                elif ref in self._blocked:
                    row['source'] = Source(basis=None, reason=L.R_REFERENCE_NOT_CONFIRMED).public()
                    self._mark(claim, L.R_REFERENCE_NOT_CONFIRMED)
                elif part.get('failure') or failure:
                    reason = part.get('failure') or failure
                    if reason in (L.R_OVER_LIMIT, L.R_CLAIM_NOT_FAITHFUL) or not self._keep_earlier(claim):
                        self._mark(claim, reason)

    def _mark(self, claim: _Claim, reason: str) -> None:
        row = claim.row
        row.update(verdict=L.NOT_CHECKED, reason=reason, label=L.VERDICT_LABELS[L.NOT_CHECKED], reason_text=L.REASON_TEXT[reason],
                   result_hash=_sha([L.NOT_CHECKED, reason, []])[:16])

    def _collect_claims(self) -> Optional[str]:
        """Split sentences in document order until the claim limit. Returns a stop reason, if any."""
        units = [unit for unit in self.scan.units if self._linked(unit)]
        occurrences: Dict[str, int] = {}
        cursor, stop = 0, None
        with ThreadPoolExecutor(max_workers=max(1, self.options.workers), thread_name_prefix='claims-split') as pool:
            while cursor < len(units) and stop is None:
                used = sum(1 for claim in self._claims if claim.row['reason'] not in _NOT_COUNTED)
                if used >= self.options.max_claims:
                    break
                batch, expected = [], used
                while cursor < len(units) and expected < self.options.max_claims:
                    batch.append(units[cursor])
                    expected += sum(1 for _, ref in _pairs(units[cursor]) if ref not in self._blocked)
                    cursor += 1
                futures = [pool.submit(self._split_unit, unit) for unit in batch]
                for unit, future in zip(batch, futures):
                    try:
                        parts, failure = future.result()
                    except (Stopped, BudgetReached, RunFailed) as error:
                        stop = stop or self._stop_reason(error)
                        parts, failure = self._whole(unit), stop
                    except Exception as error:  # noqa: BLE001 - one sentence must not end the run
                        logger.error('citation check: a sentence could not be split (%s)', type(error).__name__, exc_info=True)
                        parts, failure = self._whole(unit), L.R_MODEL_ERROR
                    self._add_unit(unit, parts, failure, occurrences)
                self._publish()
        for unit in units[cursor:]:
            self._add_unit(unit, self._whole(unit), stop or L.R_OVER_LIMIT, occurrences)
        kept = 0
        for claim in self._claims:
            if claim.row['reason'] in _NOT_COUNTED:
                continue
            kept += 1
            if kept > self.options.max_claims and claim.row['verdict'] is None:
                self._mark(claim, L.R_OVER_LIMIT)
        return stop

    def _add_unit(self, unit: _Unit, parts: List[Dict[str, Any]], failure: Optional[str], occurrences: Dict[str, int]) -> None:
        if failure and failure not in (L.R_OVER_LIMIT, L.R_CLAIM_NOT_FAITHFUL) and _needs_model_split(unit):
            earlier = self._earlier_parts(unit)
            if earlier:
                self._add_claims(unit, earlier, failure, occurrences)
                return
        if _needs_model_split(unit) and (failure or self._nothing_to_read(unit)):
            self._unsplit += 1
        self._add_claims(unit, parts, failure, occurrences)

    def _stop_reason(self, error: BaseException) -> str:
        if isinstance(error, Stopped):
            return L.R_CANCELLED
        if isinstance(error, BudgetReached):
            with self._lock:
                self.run['stop_reason'] = {'code': 'limit', 'limit': error.limit, 'message': L.REASON_TEXT[L.R_BUDGET]}
            return L.R_BUDGET
        assert isinstance(error, RunFailed)
        with self._lock:
            self.run['stop_reason'] = {'code': error.code, 'message': error.message}
        return L.R_RUN_STOPPED

    # -- step 2: sources -----------------------------------------------------

    def _read_source(self, ref: int) -> Source:
        if self.should_stop():
            raise Stopped()
        return fetch_source(self.scan.raw_references[ref], self.fetch)

    def _start_sources(self, pool: ThreadPoolExecutor, claims: Sequence[_Claim]) -> None:
        for claim in claims:
            ref = claim.ref
            if ref in self._sources:
                continue
            upload = self.uploads.get(self.scan.references[ref]['ref_id'])
            if upload is not None:
                future: 'Future[Source]' = Future()
                future.set_result(upload)
            else:
                future = pool.submit(self._read_source, ref)
            self._sources[ref] = future

    # -- step 3: judgement ---------------------------------------------------

    def _model_key(self) -> Dict[str, Any]:
        assert self.model is not None
        return {'provider': self.model.provider, 'endpoint': self.model.endpoint, 'model': self.model.model,
                'temperature': self.model.temperature_record()['requested']}

    def judge_key(self, claim: _Claim, source: Source) -> str:
        sentence = claim.unit.sentence
        return make_key('judge', {
            **self._model_key(), 'prompt': JUDGE_PROMPT_VERSION, 'claim': normalise(claim.row['text'])[0],
            'context': _sha([sentence.text, sentence.before, sentence.after]), 'source': source.sha256, 'basis': source.basis,
            'selector': RETRIEVAL_VERSION, 'segment': SEGMENT_VERSION, 'normaliser': NORMALISER_VERSION, 'passages': PARAMETERS,
            'scope': self.cache_scope if source.basis == L.BASIS_UPLOAD else SHARED,
        })

    def _ask_judgement(self, claim: _Claim, source: Source, passages: Sequence[Any]) -> Dict[str, Any]:
        """A validated answer. An answer whose quotes are not in the passages is asked for once more."""
        prompt = judge_prompt(claim.row['text'], passages, source.basis == L.BASIS_ABSTRACT)
        ids = [passage.id for passage in passages]
        kept: List[Dict[str, Any]] = []

        def read(text: str) -> Dict[str, Any]:
            answer = read_judgement(text, ids)
            if kept:
                return answer
            found, dropped = verify_quotes(answer['evidence'], passages)
            if dropped:
                kept.append(answer)
                raise AnswerError('a quote was not found word for word in the passage, or was shorter than 5 words.')
            if answer['verdict'] != L.INCONCLUSIVE and cuts_negation(found, source.document):
                kept.append(answer)
                raise AnswerError('a quote left out a "not" that belongs to it in the sentence. Copy the whole sentence.')
            return answer

        try:
            return self._ask('judge', prompt, read)
        except (AnswerError, _NoAnswer):
            if kept:
                return kept[0]
            raise

    def _judge(self, claim: _Claim) -> None:
        source = self._sources[claim.ref].result()
        claim.row['source'] = source.public()
        base_flags = [*claim.row['flags'], *[flag for flag in source.flags if flag not in claim.row['flags']]]
        if not source.usable:
            self._set(claim, L.NOT_CHECKED, source.reason or L.R_NO_SOURCE_TEXT, flags=base_flags)
            return
        assert source.document is not None and source.basis is not None
        passages = source.index.select(claim.row['text'])
        common = {'passages_read': len(passages), 'passages_total': source.index.total}
        if not passages:
            self._set(claim, L.INCONCLUSIVE, L.R_TEXT_TRUNCATED if source.truncated and source.basis != L.BASIS_ABSTRACT
                      else L.R_NO_RELEVANT_PASSAGE, flags=base_flags, judged_at=utc_now(), **common)
            return
        key = self.judge_key(claim, source)
        earlier = self.previous.get(claim.row['id'])
        if self.options.use_cache and earlier and earlier.get('judge_key') == key and earlier.get('verdict') not in (None, L.NOT_CHECKED) \
                and earlier.get('rules') == versions()['rules']:
            keep = {name: earlier.get(name) for name in ('evidence', 'missing', 'model_note', 'dropped_quotes', 'judged_at', 'second_reading_at', 'rules')}
            flags = [flag for flag in earlier.get('flags') or [] if flag != 'earlier_result_kept']
            self._set(claim, earlier['verdict'], earlier.get('reason'), judge_key=key, from_cache=True, flags=flags, **common, **keep)
            return
        cached = self.cache.get(key) if self.options.use_cache else None
        entry = cached or {'answer': self._ask_judgement(claim, source, passages), 'at': utc_now()}
        answer = entry['answer']
        keep_answer = not verify_quotes(answer['evidence'], passages)[1]
        if not cached and keep_answer:
            self.cache.put(key, entry)
        result = decide(answer, claim.row['text'], passages, source.document, source.basis, source.truncated)
        second_at = None
        if result['verdict'] == L.CONTRADICTED:
            if not entry.get('second'):
                entry = {**entry, 'second': self._ask_judgement(claim, source, passages), 'second_at': utc_now()}
                if keep_answer:
                    self.cache.put(key, entry)
            second_at = entry.get('second_at')
            second = decide(entry['second'], claim.row['text'], passages, source.document, source.basis, source.truncated)
            if second['verdict'] != L.CONTRADICTED:
                result['verdict'], result['reason'] = L.INCONCLUSIVE, L.R_CONTRADICTION_NOT_CONFIRMED
        flags = [*base_flags, *[flag for flag in result['flags'] if flag not in base_flags]]
        self._set(claim, result['verdict'], result['reason'], evidence=result['evidence'], missing=result['missing'],
                  model_note=result['model_note'], dropped_quotes=result['dropped_quotes'], flags=flags, judge_key=key,
                  from_cache=bool(cached), judged_at=entry.get('at'), second_reading_at=second_at, rules=versions()['rules'], **common)

    def _judge_safely(self, claim: _Claim) -> Optional[str]:
        """Judge one claim; returns the stop reason when the run should end."""
        try:
            if self.should_stop():
                raise Stopped()
            self._judge(claim)
            return None
        except (Stopped, BudgetReached, RunFailed) as error:
            reason = self._stop_reason(error)
            self._skip(claim, reason)
            return reason
        except CallFailed:
            self._skip(claim, L.R_MODEL_ERROR)
        except _NoAnswer:
            self._skip(claim, L.R_MODEL_NO_ANSWER)
        except AnswerError:
            self._skip(claim, L.R_INVALID_OUTPUT)
        except Exception as error:  # noqa: BLE001 - one claim must not end the run
            logger.error('citation check: a claim could not be judged (%s)', type(error).__name__, exc_info=True)
            self._skip(claim, L.R_MODEL_ERROR)
        return None

    # -- all -----------------------------------------------------------------

    def execute(self) -> Dict[str, Any]:
        if self.scan.citations.abstained:
            return self._finish(ABSTAINED)
        self._publish()
        if self.model is None:
            raise ValueError('Checking claims needs a language model.')
        stop = self._collect_claims()
        self._publish()
        waiting = [claim for claim in self._claims if claim.row['verdict'] is None]
        with ThreadPoolExecutor(max_workers=SOURCE_WORKERS, thread_name_prefix='claims-source') as sources, \
                ThreadPoolExecutor(max_workers=max(1, self.options.workers), thread_name_prefix='claims-judge') as judges:
            self._start_sources(sources, waiting)
            for reason in judges.map(self._judge_safely, waiting):
                stop = stop or reason
        if stop == L.R_CANCELLED:
            state = CANCELLED
        elif stop == L.R_RUN_STOPPED:
            state = FAILED
        elif self._incomplete() or stop == L.R_BUDGET or any(claim.row['reason'] == L.R_OVER_LIMIT for claim in self._claims):
            state = PARTIAL
        else:
            state = COMPLETE
        return self._finish(state)

    def _incomplete(self) -> bool:
        """Whether claims failed for a reason a second attempt can put right; says so in the stop reason."""
        reasons = [claim.row['reason'] for claim in self._claims]
        model = sum(1 for reason in reasons if reason in L.MODEL_FAILURES)
        source = sum(1 for reason in reasons if reason == L.R_SOURCE_UNAVAILABLE)
        kept = sum(1 for claim in self._claims if 'earlier_result_kept' in claim.row['flags'])
        name = self.model.provider if self.model else 'the model'
        parts = []
        if model:
            parts.append(f"{model} {'claim' if model == 1 else 'claims'} could not be checked because {name} gave no usable answer.")
        if source:
            parts.append(f"{source} {'claim' if source == 1 else 'claims'} could not be checked because the source did not respond.")
        if kept:
            parts.append(f"{kept} {'claim keeps its' if kept == 1 else 'claims keep their'} earlier result because {name} gave no usable answer.")
        if parts and self.run['stop_reason'] is None:
            self.run['stop_reason'] = {'code': 'incomplete', 'message': ' '.join(parts) + ' Try again.', 'model': model, 'source': source,
                                       'kept': kept}
        return bool(parts)

    def _finish(self, state: str) -> Dict[str, Any]:
        with self._lock:
            self.run['state'] = state
            self.run['finished_at'] = utc_now()
        self._publish()
        return self.run


def run_citation_check(document: Document, references: Sequence[Dict[str, Any]], model: Optional[ClaimModel],
                       options: Optional[Options] = None, **kwargs: Any) -> Dict[str, Any]:
    """Run the check and return the full record (see docs/CITATION_CHECK.md).

    Keyword arguments: ``uploads`` (ref id -> :class:`Source`), ``previous`` (an
    earlier run whose unchanged results are kept), ``on_update``,
    ``should_stop``, ``tracker_id`` (usage meter key), ``fetch`` (source
    reader), ``viewer`` (the PDF shown to the user when the text was read from
    another file), ``cache_scope`` (user id for uploaded files).
    """
    return CitationCheck(document, references, model, options or Options(), **kwargs).execute()
