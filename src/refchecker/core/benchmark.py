"""Benchmark RefChecker against a labelled set of real / fabricated references.

A benchmark file is a CSV, JSONL or JSON list in which every row is one
reference with a ground-truth label saying whether the reference is valid or
fabricated.  Each reference is pushed through the *same* shared code the CLI,
bulk and WebUI paths use:

* structured rows are rendered as BibTeX and parsed by the core BibTeX parser,
  raw citation strings go through ``checker.parse_references`` (LLM extraction
  when an LLM is configured, the deterministic parser otherwise);
* ``checker.verify_reference`` produces the verifier errors;
* ``build_hallucination_error_entry`` + ``run_hallucination_check`` produce the
  hallucination verdict.

The rich per-reference result is then mapped to a binary "flagged" decision
under several explicit rules (see :data:`RULES`) and scored against the
labels.  Two kinds of outcome are never counted as either flagged or
verified:

* ``indeterminate`` -- the reference could not be found, but at least one
  checker *failed* (rate limit, timeout, outage) rather than answering "no
  match".  A failed lookup is not evidence of fabrication.
* ``extraction_failed`` -- the row could not be parsed into a reference.

Both are reported as separate counts.
"""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import random
import re
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from refchecker.core.hallucination_policy import (
    build_hallucination_error_entry,
    count_raw_errors,
    run_hallucination_check,
)

logger = logging.getLogger(__name__)

LABEL_COLUMN_CANDIDATES = ('label', 'manual_label', 'gt', 'ground_truth', 'gold')
TEXT_COLUMN_CANDIDATES = ('reference', 'citation', 'raw_text', 'raw', 'text')
DEFAULT_FABRICATED_VALUES = frozenset({
    'hallucinated', 'fabricated', 'problematic', 'fake', 'invalid', 'false', '0', 'no',
})
DEFAULT_VALID_VALUES = frozenset({
    'valid', 'verified', 'real', 'true', '1', 'yes',
})

#: Outcome states that are excluded from the confusion matrix.
STATE_SCORED = 'scored'
STATE_INDETERMINATE = 'indeterminate'
STATE_EXTRACTION_FAILED = 'extraction_failed'

_LOOKUP_FAILURE_RE = re.compile(
    r'checker failures:|All available checkers failed|rate limit|rate-limit|timed out|timeout|'
    r'request failed|temporarily unavailable|HTTP (?:403|429|5\d\d)',
    re.IGNORECASE,
)

_BIBTEX_FIELD_ALIASES = {
    'authors': 'author',
    'venue': 'journal',
    'arxiv_id': 'eprint',
}
_BIBTEX_FIELDS = (
    'author', 'title', 'year', 'journal', 'booktitle', 'volume', 'number',
    'pages', 'publisher', 'doi', 'url', 'eprint', 'note', 'howpublished',
    'institution', 'school', 'editor', 'series', 'archiveprefix',
)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class BenchmarkItem:
    """One labelled reference."""

    item_id: str
    fabricated: bool
    fields: Dict[str, Any] = field(default_factory=dict)
    raw_text: str = ''
    group: str = ''
    entry_type: str = 'misc'


@dataclass
class BenchmarkOutcome:
    """The tool's result for one labelled reference."""

    item_id: str
    fabricated: bool
    state: str = STATE_SCORED
    group: str = ''
    error_types: List[str] = field(default_factory=list)
    warning_types: List[str] = field(default_factory=list)
    unverified: bool = False
    failed_sources: int = 0
    processing_failed: bool = False
    not_found_suppressed: bool = False
    verdict: str = ''
    matched_checker: str = ''
    verified_url: str = ''
    details: List[str] = field(default_factory=list)
    parsed: Dict[str, Any] = field(default_factory=dict)
    matched: Dict[str, Any] = field(default_factory=dict)
    raw_text: str = ''

    def to_json(self) -> Dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> 'BenchmarkOutcome':
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


# ---------------------------------------------------------------------------
# Decision rules: rich verdict -> binary "flagged"
# ---------------------------------------------------------------------------

def _rule_strict(outcome: BenchmarkOutcome) -> bool:
    """Flag when the tool reports any error (including "could not verify")."""
    return bool(outcome.error_types) or outcome.unverified


def _rule_identity(outcome: BenchmarkOutcome) -> bool:
    """Flag only identity-level failures.

    The work was not found by any source, or the deterministic hallucination
    policy judged the reference LIKELY fabricated (which is how a substantial
    author-list mismatch surfaces).  Year / venue / title-wording / URL drift
    on a work that was found is not flagged.  This mirrors the definition used
    in "Phantom References" (arXiv:2607.00738).
    """
    return outcome.unverified or outcome.verdict == 'LIKELY'


def _rule_hallucination(outcome: BenchmarkOutcome) -> bool:
    """Flag only when the hallucination policy returned LIKELY."""
    return outcome.verdict == 'LIKELY'


RULES: Dict[str, Callable[[BenchmarkOutcome], bool]] = {
    'strict': _rule_strict,
    'identity': _rule_identity,
    'hallucination': _rule_hallucination,
}


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _read_rows(path: str) -> List[Dict[str, Any]]:
    lower = path.lower()
    if lower.endswith('.jsonl') or lower.endswith('.ndjson'):
        rows = []
        with open(path, 'r', encoding='utf-8-sig') as handle:
            for line in handle:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return rows
    if lower.endswith('.json'):
        with open(path, 'r', encoding='utf-8-sig') as handle:
            payload = json.load(handle)
        if isinstance(payload, dict):
            for key in ('data', 'items', 'references', 'records', 'entries'):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
        if not isinstance(payload, list):
            raise ValueError('JSON benchmark must be a list of records (or a dict with a "data" list)')
        return [row for row in payload if isinstance(row, dict)]
    with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _pick_column(rows: Sequence[Dict[str, Any]], explicit: Optional[str], candidates: Sequence[str], what: str,
                 required: bool = True) -> Optional[str]:
    keys: List[str] = []
    for row in rows[:50]:
        for key in row:
            if key not in keys:
                keys.append(key)
    if explicit:
        if explicit not in keys:
            raise ValueError(f'{what} column {explicit!r} not found; available columns: {", ".join(keys)}')
        return explicit
    lowered = {key.lower(): key for key in keys}
    for candidate in candidates:
        if candidate in lowered:
            return lowered[candidate]
    if required:
        raise ValueError(f'Could not find a {what} column; pass it explicitly. Available columns: {", ".join(keys)}')
    return None


def _parse_label(value: Any, fabricated_values: Iterable[str], valid_values: Iterable[str]) -> Optional[bool]:
    text = str(value).strip().lower() if value is not None else ''
    if text in fabricated_values:
        return True
    if text in valid_values:
        return False
    return None


def load_benchmark(
    path: str,
    label_column: Optional[str] = None,
    text_column: Optional[str] = None,
    group_column: Optional[str] = None,
    id_column: Optional[str] = None,
    fabricated_values: Optional[Iterable[str]] = None,
    valid_values: Optional[Iterable[str]] = None,
) -> List[BenchmarkItem]:
    """Load a labelled benchmark file into :class:`BenchmarkItem` objects.

    Structured columns (``title``, ``author``/``authors``, ``year``,
    ``venue``/``journal``/``booktitle``, ``doi``, ``url``, ``arxiv_id`` ...) are
    used when a ``title`` is present -- either at the top level or nested
    under a ``fields`` dict (the HALLMARK layout).  Otherwise the raw citation
    string in *text_column* is used.
    """
    rows = _read_rows(path)
    if not rows:
        raise ValueError(f'Benchmark file {path} contains no records')

    label_column = _pick_column(rows, label_column, LABEL_COLUMN_CANDIDATES, 'label')
    fabricated_set = {str(v).strip().lower() for v in (fabricated_values or DEFAULT_FABRICATED_VALUES)}
    valid_set = {str(v).strip().lower() for v in (valid_values or DEFAULT_VALID_VALUES)}
    if fabricated_values and not valid_values:
        valid_set = None  # anything not listed as fabricated is valid

    items: List[BenchmarkItem] = []
    unknown: Counter = Counter()
    text_column_resolved = _pick_column(rows, text_column, TEXT_COLUMN_CANDIDATES, 'reference text', required=False)

    for index, row in enumerate(rows):
        label_text = str(row.get(label_column, '')).strip().lower()
        if valid_set is None:
            fabricated: Optional[bool] = label_text in fabricated_set
        else:
            fabricated = _parse_label(row.get(label_column), fabricated_set, valid_set)
        if fabricated is None:
            unknown[str(row.get(label_column))] += 1
            continue

        nested = row.get('fields') if isinstance(row.get('fields'), dict) else None
        source = nested if nested is not None else row
        structured: Dict[str, Any] = {}
        for key, value in source.items():
            name = _BIBTEX_FIELD_ALIASES.get(str(key).lower(), str(key).lower())
            if name in _BIBTEX_FIELDS and value not in (None, '', [], {}):
                structured[name] = value
        raw_text = str(row.get(text_column_resolved) or '').strip() if text_column_resolved else ''
        if not structured.get('title'):
            structured = {}
        if not structured and not raw_text:
            unknown['<no title or reference text>'] += 1
            continue

        item_id = str(row.get(id_column) if id_column else (
            row.get('citation_id') or row.get('bibtex_key') or row.get('id') or f'row{index + 1}'))
        items.append(BenchmarkItem(
            item_id=item_id,
            fabricated=bool(fabricated),
            fields=structured,
            raw_text=raw_text,
            group=str(row.get(group_column) or '') if group_column else '',
            entry_type=str(row.get('bibtex_type') or row.get('entry_type') or 'misc'),
        ))

    if unknown:
        logger.warning('Skipped %d benchmark rows with unusable labels/content: %s',
                       sum(unknown.values()), dict(unknown.most_common(8)))
    if not items:
        raise ValueError(
            f'No usable rows in {path}: label values seen in column {label_column!r} were '
            f'{dict(unknown.most_common(8))}. Use --benchmark-fabricated-values to map them.'
        )

    seen: Counter = Counter()
    for item in items:
        seen[item.item_id] += 1
        if seen[item.item_id] > 1:
            item.item_id = f'{item.item_id}#{seen[item.item_id]}'
    return items


def parse_fabricated_values(value: Optional[str]) -> Optional[List[str]]:
    """Parse a comma-separated ``--benchmark-fabricated-values`` string (None = defaults)."""
    if not value:
        return None
    values = [part.strip() for part in str(value).split(',') if part.strip()]
    return values or None


def inspect_benchmark(path: str, max_label_values: int = 50) -> Dict[str, Any]:
    """Describe a benchmark file before running it: columns and what would be auto-detected.

    Returns the column names, the row count, the label / text columns that
    :func:`load_benchmark` would pick, the distinct values of the label column
    (with counts) and which of them the defaults treat as fabricated or valid.
    Raises ``ValueError`` for an empty or unreadable file.
    """
    rows = _read_rows(path)
    if not rows:
        raise ValueError(f'Benchmark file {path} contains no records')
    columns: List[str] = []
    for row in rows[:50]:
        for key in row:
            if key not in columns:
                columns.append(key)
    label_column = _pick_column(rows, None, LABEL_COLUMN_CANDIDATES, 'label', required=False)
    text_column = _pick_column(rows, None, TEXT_COLUMN_CANDIDATES, 'reference text', required=False)
    has_structured_title = any(
        isinstance(row.get('fields'), dict) and row['fields'].get('title') or row.get('title')
        for row in rows[:50]
    )

    def _values(column: Optional[str]) -> List[Dict[str, Any]]:
        if not column:
            return []
        counts: Counter = Counter(str(row.get(column, '')).strip() for row in rows)
        return [{'value': value, 'count': count} for value, count in counts.most_common(max_label_values)]

    label_values = _values(label_column)
    return {
        'columns': columns,
        'rows': len(rows),
        'label_column': label_column,
        'text_column': text_column,
        'has_structured_title': bool(has_structured_title),
        'label_values': label_values,
        'default_fabricated_values': sorted(DEFAULT_FABRICATED_VALUES),
        'default_valid_values': sorted(DEFAULT_VALID_VALUES),
        'detected_fabricated_values': [
            item['value'] for item in label_values if item['value'].lower() in DEFAULT_FABRICATED_VALUES
        ],
    }


def sample_items(items: Sequence[BenchmarkItem], sample_size: Optional[int], seed: int = 0) -> List[BenchmarkItem]:
    """Deterministic sample stratified by (label, group).

    Every stratum keeps its share of the sample (at least one item) so rare
    fabrication types are not lost.
    """
    if not sample_size or sample_size >= len(items):
        return list(items)
    strata: Dict[Tuple[bool, str], List[BenchmarkItem]] = defaultdict(list)
    for item in items:
        strata[(item.fabricated, item.group)].append(item)
    rng = random.Random(seed)
    chosen: List[BenchmarkItem] = []
    for key in sorted(strata, key=lambda k: (k[0], k[1])):
        bucket = sorted(strata[key], key=lambda it: it.item_id)
        take = max(1, round(sample_size * len(bucket) / len(items)))
        rng.shuffle(bucket)
        chosen.extend(bucket[:take])
    order = {item.item_id: position for position, item in enumerate(items)}
    chosen.sort(key=lambda it: order[it.item_id])
    return chosen


# ---------------------------------------------------------------------------
# Reference construction (shared parsers)
# ---------------------------------------------------------------------------

def _bibtex_value(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        names = []
        for entry in value:
            if isinstance(entry, dict):
                entry = entry.get('name') or ' '.join(
                    str(entry.get(part) or '') for part in ('given', 'family')).strip()
            if entry:
                # BibTeX spells a truncated author list "and others".
                if re.fullmatch(r'et\.?\s*al\.?', str(entry).strip(), re.IGNORECASE):
                    entry = 'others'
                names.append(str(entry))
        value = ' and '.join(names)
    text = str(value).replace('\r', ' ').replace('\n', ' ')
    # Keep the entry well-formed: unbalanced braces would swallow later fields.
    if text.count('{') != text.count('}'):
        text = text.replace('{', '').replace('}', '')
    return text.strip()


def item_to_bibtex(item: BenchmarkItem) -> str:
    """Render a structured benchmark item as one BibTeX entry."""
    entry_type = re.sub(r'[^A-Za-z]', '', item.entry_type or '') or 'misc'
    fields = dict(item.fields)
    eprint = str(fields.get('eprint') or '').strip()
    if eprint and not fields.get('url') and re.match(r'^\d{4}\.\d{4,5}(v\d+)?$', eprint):
        fields['url'] = f'https://arxiv.org/abs/{eprint}'
    lines = [f'@{entry_type}{{bench,']
    for name in _BIBTEX_FIELDS:
        if name in fields:
            value = _bibtex_value(fields[name])
            if value:
                lines.append(f'  {name} = {{{value}}},')
    lines.append('}')
    return '\n'.join(lines)


def _parse_raw_citation(checker: Any, raw_text: str) -> List[Dict[str, Any]]:
    """Parse one raw citation string with the shared parsers.

    ``checker.parse_references`` is tried first (LLM extraction when an LLM is
    configured).  Without an LLM it cannot handle a bare citation string, so
    the checker's deterministic regex parser is used as the fallback.  The
    checker's ``fatal_error`` flag is restored afterwards: a row that cannot
    be parsed must not abort the rest of the benchmark.
    """
    fatal_before = getattr(checker, 'fatal_error', False)
    fatal_message_before = getattr(checker, 'fatal_error_message', None)
    try:
        references = checker.parse_references(raw_text) or []
        if not references and hasattr(checker, '_parse_references_regex'):
            references = checker._parse_references_regex(raw_text) or []
    finally:
        checker.fatal_error = fatal_before
        checker.fatal_error_message = fatal_message_before
    return references


def build_reference(checker: Any, item: BenchmarkItem) -> Optional[Dict[str, Any]]:
    """Turn a benchmark item into a reference dict using the shared parsers."""
    try:
        if item.fields:
            from refchecker.utils.bibtex_parser import parse_bibtex_references
            references = parse_bibtex_references(item_to_bibtex(item))
        else:
            references = _parse_raw_citation(checker, item.raw_text)
    except Exception as exc:  # parser bugs must not abort a long run
        logger.warning('Could not parse benchmark item %s: %s', item.item_id, exc)
        return None
    if not references:
        return None
    reference = references[0]
    if not (reference.get('title') or '').strip():
        return None
    reference.setdefault('raw_text', item.raw_text or item_to_bibtex(item))
    reference.setdefault('authors', [])
    reference.setdefault('url', '')
    reference.setdefault('year', None)
    return reference


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _issue_type(error: Dict[str, Any]) -> Tuple[str, str]:
    if 'error_type' in error:
        return 'error', str(error.get('error_type') or '')
    if 'warning_type' in error:
        return 'warning', str(error.get('warning_type') or '')
    return 'info', str(error.get('info_type') or '')


def evaluate_item(checker: Any, item: BenchmarkItem) -> BenchmarkOutcome:
    """Run one labelled reference through the shared verification path."""
    outcome = BenchmarkOutcome(item_id=item.item_id, fabricated=item.fabricated, group=item.group,
                               raw_text=item.raw_text or '')
    reference = build_reference(checker, item)
    if reference is None:
        outcome.state = STATE_EXTRACTION_FAILED
        return outcome
    outcome.parsed = {
        'title': reference.get('title', ''),
        'authors': list(reference.get('authors') or []),
        'year': reference.get('year'),
        'venue': reference.get('venue') or reference.get('journal') or '',
        'doi': reference.get('doi', ''),
        'url': reference.get('url', ''),
    }

    try:
        errors, verified_url, verified_data = checker.verify_reference(None, reference)
    except Exception as exc:
        logger.warning('Verification crashed for %s: %s', item.item_id, exc)
        outcome.state = STATE_INDETERMINATE
        outcome.processing_failed = True
        outcome.details.append(f'processing_failed: {exc}')
        return outcome
    errors = list(errors or [])
    outcome.verified_url = verified_url or ''

    if isinstance(verified_data, dict):
        outcome.matched_checker = str(
            verified_data.get('_matched_database') or verified_data.get('_matched_checker') or '')
        authors = verified_data.get('authors') or []
        outcome.matched = {
            'title': verified_data.get('title', ''),
            'authors': [a.get('name', '') if isinstance(a, dict) else str(a) for a in authors][:12],
            'year': verified_data.get('year'),
            'venue': verified_data.get('venue') or '',
        }

    for error in errors:
        kind, name = _issue_type(error)
        detail = (error.get('error_details') or error.get('warning_details')
                  or error.get('info_details') or '')
        if kind == 'error' and name == 'unverified':
            outcome.unverified = True
            checked = error.get('sources_checked')
            negative = error.get('sources_negative')
            if isinstance(checked, int) and isinstance(negative, int):
                outcome.failed_sources = max(outcome.failed_sources, checked - negative)
            elif _LOOKUP_FAILURE_RE.search(detail):
                # Single-source verifiers (repository, web page) report
                # failures as free text without source counts.
                outcome.failed_sources = max(outcome.failed_sources, 1)
        elif kind == 'error' and name == 'processing_failed':
            outcome.processing_failed = True
            outcome.unverified = True
        elif kind == 'error':
            if name == 'url' and 'url references paper' in detail.lower():
                continue
            outcome.error_types.append(name)
        elif kind == 'warning':
            outcome.warning_types.append(name)
        if detail:
            outcome.details.append(f'{name}: {detail}')

    entry = build_hallucination_error_entry(errors, reference, verified_url=verified_url or '')
    if entry is not None:
        report_builder = getattr(checker, 'report_builder', None)
        try:
            assessment = run_hallucination_check(
                entry,
                llm_client=getattr(report_builder, 'llm_verifier', None),
            )
        except Exception as exc:
            logger.warning('Hallucination check failed for %s: %s', item.item_id, exc)
            assessment = None
        if assessment:
            outcome.verdict = str(assessment.get('verdict') or '')
            if outcome.verdict == 'UNLIKELY' and outcome.unverified and not outcome.error_types:
                # The shared policy resolved the "could not verify" (for
                # example a non-paper source whose URL checked out).
                outcome.unverified = False
                outcome.not_found_suppressed = True
                outcome.failed_sources = 0

    if outcome.processing_failed or (
            outcome.unverified and outcome.failed_sources > 0 and outcome.verdict != 'LIKELY'):
        # Not found, but at least one source failed instead of answering.
        outcome.state = STATE_INDETERMINATE
    return outcome


def effective_state(outcome: BenchmarkOutcome, max_failed_sources: int = 0) -> str:
    """State used for scoring.

    A "not found" result is only trusted when at most *max_failed_sources*
    sources failed (rate limit, timeout, outage) while the others answered
    "no match".  The default of 0 is the conservative reading; raising it is
    appropriate when one source is known to be down for the whole run.
    """
    if outcome.state != STATE_INDETERMINATE:
        return outcome.state
    if outcome.processing_failed:
        return STATE_INDETERMINATE
    if 0 < outcome.failed_sources <= max_failed_sources:
        return STATE_SCORED
    return STATE_INDETERMINATE


def wilson_interval(successes: int, total: int, z: float = 1.959964) -> Tuple[Optional[float], Optional[float]]:
    """Wilson score interval for a binomial proportion."""
    if total <= 0:
        return (None, None)
    p = successes / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return (max(0.0, centre - half), min(1.0, centre + half))


def _proportion(successes: int, total: int) -> Dict[str, Any]:
    low, high = wilson_interval(successes, total)
    return {
        'value': (successes / total) if total else None,
        'n': total,
        'ci95': [low, high],
    }


def summarize(outcomes: Sequence[BenchmarkOutcome], max_failed_sources: int = 0) -> Dict[str, Any]:
    """Score outcomes against the labels under every rule in :data:`RULES`."""
    states = {id(o): effective_state(o, max_failed_sources) for o in outcomes}
    scored = [o for o in outcomes if states[id(o)] == STATE_SCORED]
    failure_sources: Counter = Counter()
    for o in outcomes:
        if o.state == STATE_INDETERMINATE:
            for detail in o.details:
                marker = 'checker failures:'
                if marker in detail:
                    for part in detail.split(marker, 1)[1].split(';'):
                        if part.strip():
                            failure_sources[part.strip()] += 1
    summary: Dict[str, Any] = {
        'total': len(outcomes),
        'scored': len(scored),
        'max_failed_sources': max_failed_sources,
        'indeterminate': sum(1 for o in outcomes if states[id(o)] == STATE_INDETERMINATE),
        'not_found_with_failed_source': sum(1 for o in outcomes if o.state == STATE_INDETERMINATE),
        'source_failures': dict(failure_sources.most_common()),
        'extraction_failed': sum(1 for o in outcomes if o.state == STATE_EXTRACTION_FAILED),
        'not_found_suppressed_by_policy': {
            'fabricated': sum(1 for o in outcomes if o.not_found_suppressed and o.fabricated),
            'valid': sum(1 for o in outcomes if o.not_found_suppressed and not o.fabricated),
        },
        'labels': {
            'fabricated': sum(1 for o in outcomes if o.fabricated),
            'valid': sum(1 for o in outcomes if not o.fabricated),
        },
        'excluded_by_label': {
            state: {
                'fabricated': sum(1 for o in outcomes if states[id(o)] == state and o.fabricated),
                'valid': sum(1 for o in outcomes if states[id(o)] == state and not o.fabricated),
            }
            for state in (STATE_INDETERMINATE, STATE_EXTRACTION_FAILED)
        },
        'rules': {},
    }

    for rule_name, rule in RULES.items():
        tp = fp = fn = tn = 0
        fp_by_error: Counter = Counter()
        fp_by_checker: Counter = Counter()
        by_group: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
        for outcome in scored:
            flagged = rule(outcome)
            if outcome.group:
                by_group[outcome.group][1] += 1
                by_group[outcome.group][0] += 1 if flagged else 0
            if outcome.fabricated and flagged:
                tp += 1
            elif outcome.fabricated:
                fn += 1
            elif flagged:
                fp += 1
                reasons = set(outcome.error_types)
                if outcome.unverified:
                    reasons.add('unverified')
                if outcome.verdict == 'LIKELY':
                    reasons.add('hallucination_likely')
                for reason in reasons or {'(none)'}:
                    fp_by_error[reason] += 1
                fp_by_checker[outcome.matched_checker or '(no match)'] += 1
            else:
                tn += 1
        summary['rules'][rule_name] = {
            'description': (rule.__doc__ or '').strip().splitlines()[0],
            'tp': tp, 'fp': fp, 'fn': fn, 'tn': tn,
            'precision': _proportion(tp, tp + fp),
            'recall': _proportion(tp, tp + fn),
            'false_positive_rate': _proportion(fp, fp + tn),
            'false_positives_by_error_type': dict(fp_by_error.most_common()),
            'false_positives_by_checker': dict(fp_by_checker.most_common()),
            'flagged_by_group': {
                group: {'flagged': counts[0], 'n': counts[1]}
                for group, counts in sorted(by_group.items())
            },
        }
    return summary


def _fmt_pct(metric: Dict[str, Any]) -> str:
    if metric['value'] is None:
        return 'n/a'
    low, high = metric['ci95']
    return f"{metric['value'] * 100:5.1f}%  (95% CI {low * 100:.1f}-{high * 100:.1f}, n={metric['n']})"


def format_summary(summary: Dict[str, Any]) -> str:
    """Human-readable benchmark summary."""
    lines = [
        'Benchmark summary',
        f"  references: {summary['total']}  (fabricated {summary['labels']['fabricated']}, "
        f"valid {summary['labels']['valid']})",
        f"  scored: {summary['scored']}",
        f"  indeterminate (a source failed; not counted as flagged or verified): {summary['indeterminate']}",
        f"  extraction failed (not counted): {summary['extraction_failed']}",
    ]
    suppressed = summary.get('not_found_suppressed_by_policy') or {}
    if suppressed.get('fabricated') or suppressed.get('valid'):
        lines.append('  not found, but downgraded to UNLIKELY by the hallucination policy (counted as not flagged): '
                     f"{suppressed.get('fabricated', 0)} fabricated, {suppressed.get('valid', 0)} valid")
    if summary.get('source_failures'):
        lines.append('  source failures behind "not found" results: ' + ', '.join(
            f'{name} x{count}' for name, count in summary['source_failures'].items()))
        lines.append(f"  not-found results are trusted when at most {summary.get('max_failed_sources', 0)} "
                     'source(s) failed (--benchmark-max-failed-sources)')
    for rule_name, result in summary['rules'].items():
        lines += [
            '',
            f"  Rule '{rule_name}': {result['description']}",
            f"    TP {result['tp']}   FP {result['fp']}   FN {result['fn']}   TN {result['tn']}",
            f"    precision            {_fmt_pct(result['precision'])}",
            f"    recall               {_fmt_pct(result['recall'])}",
            f"    false-positive rate  {_fmt_pct(result['false_positive_rate'])}",
        ]
        if result['false_positives_by_error_type']:
            breakdown = ', '.join(f'{k}={v}' for k, v in result['false_positives_by_error_type'].items())
            lines.append(f'    false positives by error type: {breakdown}')
        if result['false_positives_by_checker']:
            breakdown = ', '.join(f'{k}={v}' for k, v in result['false_positives_by_checker'].items())
            lines.append(f'    false positives by checker:    {breakdown}')
        if result['flagged_by_group']:
            lines.append('    flagged by group:')
            for group, counts in result['flagged_by_group'].items():
                lines.append(f"      {group}: {counts['flagged']}/{counts['n']}")
    if summary['indeterminate']:
        share = summary['indeterminate'] / max(1, summary['total'])
        lines += ['', f'  Note: {share * 100:.1f}% of references were indeterminate because a source failed '
                      '(rate limit, timeout or outage). Re-run to resolve them; rates above exclude them.']
    return '\n'.join(lines)


def _load_previous_outcomes(results_path: str) -> Dict[str, BenchmarkOutcome]:
    previous: Dict[str, BenchmarkOutcome] = {}
    if not results_path or not os.path.exists(results_path):
        return previous
    with open(results_path, 'r', encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                outcome = BenchmarkOutcome.from_json(json.loads(line))
            except (ValueError, TypeError):
                continue
            previous[outcome.item_id] = outcome
    return previous


def run_benchmark(
    checker: Any,
    items: Sequence[BenchmarkItem],
    output_prefix: Optional[str] = None,
    retry_indeterminate: bool = True,
    max_failed_sources: int = 0,
    progress: Optional[Callable[[int, int, BenchmarkOutcome], None]] = None,
    max_workers: int = 1,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Tuple[List[BenchmarkOutcome], Dict[str, Any]]:
    """Evaluate *items* and return ``(outcomes, summary)``.

    With *output_prefix*, per-reference outcomes are appended to
    ``<prefix>.results.jsonl`` as they complete and the summary is written to
    ``<prefix>.summary.json``.  An existing results file is used to resume:
    finished references are not re-run (indeterminate ones are retried unless
    *retry_indeterminate* is false).  *max_workers* > 1 verifies references
    concurrently, as the bulk path does; results keep the input order.
    *should_stop* is polled before each reference; once it returns true no new
    reference is started and the summary covers the finished ones (marked
    ``cancelled``). The results file stays resumable.
    """
    results_path = f'{output_prefix}.results.jsonl' if output_prefix else ''
    previous = _load_previous_outcomes(results_path)
    wanted = {item.item_id for item in items}
    kept = {
        item_id: outcome for item_id, outcome in previous.items()
        if item_id in wanted and not (retry_indeterminate and outcome.state == STATE_INDETERMINATE)
    }

    handle = None
    if results_path:
        os.makedirs(os.path.dirname(os.path.abspath(results_path)), exist_ok=True)
        # Rewrite the file with the outcomes being kept so retried rows do not
        # leave stale duplicates behind.
        handle = open(results_path, 'w', encoding='utf-8')
        for outcome in kept.values():
            handle.write(json.dumps(outcome.to_json(), ensure_ascii=False) + '\n')
        handle.flush()

    lock = threading.Lock()
    finished = [0]
    stopped = [False]

    def _evaluate(item: BenchmarkItem) -> Optional[BenchmarkOutcome]:
        outcome = kept.get(item.item_id)
        fresh = outcome is None
        if fresh and should_stop is not None and (stopped[0] or should_stop()):
            stopped[0] = True
            return None
        if fresh:
            outcome = evaluate_item(checker, item)
        with lock:
            if fresh and handle:
                handle.write(json.dumps(outcome.to_json(), ensure_ascii=False) + '\n')
                handle.flush()
            finished[0] += 1
            if progress:
                progress(finished[0], len(items), outcome)
        return outcome

    # As for a paper's reference list: what many references need is fetched in a few requests.
    prefetch = getattr(getattr(checker, 'non_arxiv_checker', None), 'prefetch_dois', None)
    if callable(prefetch):
        ahead = [build_reference(checker, item) for item in items if item.fields and item.item_id not in kept]
        prefetch([reference for reference in ahead if reference])

    try:
        if max_workers and max_workers > 1 and len(items) > 1:
            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='Benchmark') as executor:
                outcomes = list(executor.map(_evaluate, items))
        else:
            outcomes = [_evaluate(item) for item in items]
    finally:
        if handle:
            handle.close()

    outcomes = [outcome for outcome in outcomes if outcome is not None]
    summary = summarize(outcomes, max_failed_sources=max_failed_sources)
    if stopped[0]:
        summary['cancelled'] = True
        summary['planned'] = len(items)
    if output_prefix:
        with open(f'{output_prefix}.summary.json', 'w', encoding='utf-8') as summary_handle:
            json.dump(summary, summary_handle, indent=2, ensure_ascii=False)
    return outcomes, summary


def run_benchmark_file(
    checker: Any,
    path: str,
    *,
    label_column: Optional[str] = None,
    text_column: Optional[str] = None,
    group_column: Optional[str] = None,
    fabricated_values: Optional[Iterable[str]] = None,
    sample_size: Optional[int] = None,
    seed: int = 0,
    max_failed_sources: int = 0,
    output_prefix: Optional[str] = None,
    progress: Optional[Callable[[int, int, BenchmarkOutcome], None]] = None,
    max_workers: int = 1,
    should_stop: Optional[Callable[[], bool]] = None,
    on_loaded: Optional[Callable[[List[BenchmarkItem]], None]] = None,
) -> Tuple[List[BenchmarkItem], List[BenchmarkOutcome], Dict[str, Any]]:
    """Load, sample and run a benchmark file: the one sequence the CLI and web UI share.

    Returns ``(items, outcomes, summary)``. Raises ``ValueError`` / ``OSError``
    when the file cannot be loaded. *on_loaded* is called with the sampled
    items before any reference is checked.
    """
    items = load_benchmark(
        path,
        label_column=label_column,
        text_column=text_column,
        group_column=group_column,
        fabricated_values=list(fabricated_values) if fabricated_values else None,
    )
    items = sample_items(items, sample_size, seed=seed)
    if on_loaded is not None:
        on_loaded(items)
    outcomes, summary = run_benchmark(
        checker, items,
        output_prefix=output_prefix,
        max_failed_sources=max_failed_sources,
        progress=progress,
        max_workers=max_workers,
        should_stop=should_stop,
    )
    return items, outcomes, summary
