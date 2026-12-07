"""Manual-validation workflow for corpus audits.

Automated flags are candidates. Published audits all validate a sample by
hand and report precision with a confidence interval and inter-rater
agreement. This module provides the two mechanical halves of that:

1. :func:`write_validation_sample` draws a reproducible stratified sample of
   flagged *and* unflagged references from a research export and writes a
   blinded rater sheet (no verdicts) plus a separate key file.
2. :func:`score_validation` reads completed rater sheets and reports the
   precision of flags, the false-omission rate among unflagged references,
   Wilson 95% intervals, and Cohen's / Fleiss' kappa.

Rater labels (column ``rater_label``), case-insensitive:

``exists``      the cited work exists (metadata errors do not matter here)
``fabricated``  no such work can be found after a real search
``unsure``      could not decide (left blank counts as not rated)
"""

from __future__ import annotations

import csv
import json
import math
import os
import random
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

LABEL_EXISTS = 'exists'
LABEL_FABRICATED = 'fabricated'
LABEL_UNSURE = 'unsure'
LABELS = (LABEL_EXISTS, LABEL_FABRICATED, LABEL_UNSURE)

_LABEL_ALIASES = {
    'exists': LABEL_EXISTS, 'exist': LABEL_EXISTS, 'real': LABEL_EXISTS, 'valid': LABEL_EXISTS,
    'found': LABEL_EXISTS, 'exists_with_errors': LABEL_EXISTS, 'e': LABEL_EXISTS, '1': LABEL_EXISTS,
    'fabricated': LABEL_FABRICATED, 'fake': LABEL_FABRICATED, 'hallucinated': LABEL_FABRICATED,
    'nonexistent': LABEL_FABRICATED, 'non-existent': LABEL_FABRICATED, 'not_found': LABEL_FABRICATED,
    'f': LABEL_FABRICATED, '0': LABEL_FABRICATED,
    'unsure': LABEL_UNSURE, 'unclear': LABEL_UNSURE, 'uncertain': LABEL_UNSURE, 'u': LABEL_UNSURE, '?': LABEL_UNSURE,
}

SHEET_COLUMNS = [
    'sample_id', 'paper_title', 'paper_url', 'ref_index', 'raw_text', 'ref_title', 'ref_authors',
    'ref_year', 'ref_venue', 'ref_doi', 'ref_url', 'rater_label', 'rater_notes',
]

STRATUM_FLAGGED = 'flagged'
STRATUM_UNFLAGGED = 'unflagged_verified'


def normalize_label(value: Any) -> Optional[str]:
    """Map a rater's entry to a canonical label; blank → None; unknown → ValueError."""
    text = str(value or '').strip().lower()
    if not text:
        return None
    if text not in _LABEL_ALIASES:
        raise ValueError(f"Unrecognised rater label '{value}'. Use one of: exists, fabricated, unsure")
    return _LABEL_ALIASES[text]


def wilson_interval(successes: int, total: int, z: float = 1.959964) -> Tuple[Optional[float], Optional[float]]:
    """Wilson score interval for a binomial proportion (95% by default)."""
    if total <= 0:
        return None, None
    p = successes / total
    denominator = 1 + z * z / total
    centre = p + z * z / (2 * total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    low = max(0.0, (centre - margin) / denominator)
    high = min(1.0, (centre + margin) / denominator)
    return round(low, 6), round(high, 6)


def cohen_kappa(labels_a: Sequence[str], labels_b: Sequence[str]) -> Optional[float]:
    """Cohen's kappa for two raters over the same items."""
    if len(labels_a) != len(labels_b):
        raise ValueError('Both raters must label the same items')
    n = len(labels_a)
    if n == 0:
        return None
    observed = sum(1 for a, b in zip(labels_a, labels_b) if a == b) / n
    count_a, count_b = Counter(labels_a), Counter(labels_b)
    expected = sum((count_a[label] / n) * (count_b[label] / n) for label in set(count_a) | set(count_b))
    if expected >= 1.0:
        return 1.0
    return round((observed - expected) / (1 - expected), 6)


def fleiss_kappa(ratings: Sequence[Sequence[str]]) -> Optional[float]:
    """Fleiss' kappa. *ratings* is a list of items, each a list of rater labels.

    Every item must have the same number of ratings (>= 2).
    """
    if not ratings:
        return None
    n_raters = len(ratings[0])
    if n_raters < 2 or any(len(item) != n_raters for item in ratings):
        raise ValueError('Fleiss kappa needs the same number (>= 2) of ratings for every item')
    categories = sorted({label for item in ratings for label in item})
    n_items = len(ratings)
    totals = Counter()
    agreement_sum = 0.0
    for item in ratings:
        counts = Counter(item)
        totals.update(counts)
        agreement_sum += (sum(count * count for count in counts.values()) - n_raters) / (n_raters * (n_raters - 1))
    observed = agreement_sum / n_items
    expected = sum((totals[category] / (n_items * n_raters)) ** 2 for category in categories)
    if expected >= 1.0:
        return 1.0
    return round((observed - expected) / (1 - expected), 6)


# ---------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------

def draw_validation_sample(
    rows: Sequence[Dict[str, Any]],
    n: int,
    seed: int = 0,
    flagged_fraction: float = 0.5,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Pick rows for manual validation.

    Two strata: flagged references, and unflagged references the tool marked
    verified (for a false-negative estimate). Indeterminate and unchecked
    references are excluded and counted in the returned frame description.
    If one stratum is too small the remainder goes to the other.
    """
    if n <= 0:
        raise ValueError('--validation-sample must be a positive integer')
    if not 0.0 <= flagged_fraction <= 1.0:
        raise ValueError('--validation-flagged-fraction must be between 0 and 1')
    flagged = [row for row in rows if row.get('flagged')]
    unflagged = [row for row in rows if not row.get('flagged') and row.get('outcome') == 'verified']
    excluded = len(rows) - len(flagged) - len(unflagged)

    want_flagged = min(len(flagged), int(round(n * flagged_fraction)))
    want_unflagged = min(len(unflagged), n - want_flagged)
    shortfall = n - want_flagged - want_unflagged
    if shortfall > 0:
        want_flagged = min(len(flagged), want_flagged + shortfall)

    rng = random.Random(seed)
    key = lambda row: (str(row.get('input_spec')), int(row.get('ref_index') or 0))  # noqa: E731
    chosen_flagged = rng.sample(sorted(flagged, key=key), want_flagged)
    chosen_unflagged = rng.sample(sorted(unflagged, key=key), want_unflagged)
    sample = [(STRATUM_FLAGGED, row) for row in chosen_flagged] + [(STRATUM_UNFLAGGED, row) for row in chosen_unflagged]
    rng.shuffle(sample)  # raters must not infer the stratum from the order

    frame = {
        'seed': seed,
        'requested': n,
        'flagged_fraction': flagged_fraction,
        'population': {STRATUM_FLAGGED: len(flagged), STRATUM_UNFLAGGED: len(unflagged)},
        'sampled': {STRATUM_FLAGGED: want_flagged, STRATUM_UNFLAGGED: want_unflagged},
        'excluded_indeterminate_or_unchecked': excluded,
    }
    items = []
    for position, (stratum, row) in enumerate(sample, 1):
        item = dict(row)
        item['sample_id'] = f'S{position:05d}'
        item['validation_stratum'] = stratum
        items.append(item)
    return items, frame


def write_validation_sample(
    rows: Sequence[Dict[str, Any]],
    prefix: str,
    n: int,
    seed: int = 0,
    flagged_fraction: float = 0.5,
) -> Dict[str, Any]:
    """Write ``PREFIX.validation_sheet.csv`` (blinded) and ``PREFIX.validation_key.json``."""
    items, frame = draw_validation_sample(rows, n, seed=seed, flagged_fraction=flagged_fraction)
    sheet_path = prefix + '.validation_sheet.csv'
    key_path = prefix + '.validation_key.json'
    with open(sheet_path, 'w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=SHEET_COLUMNS, extrasaction='ignore')
        writer.writeheader()
        for item in items:
            authors = item.get('ref_authors') or []
            writer.writerow({
                'sample_id': item['sample_id'],
                'paper_title': item.get('paper_title', ''),
                'paper_url': item.get('paper_url', ''),
                'ref_index': item.get('ref_index', ''),
                'raw_text': item.get('raw_text', ''),
                'ref_title': item.get('ref_title', ''),
                'ref_authors': '; '.join(authors) if isinstance(authors, list) else authors,
                'ref_year': item.get('ref_year') or '',
                'ref_venue': item.get('ref_venue', ''),
                'ref_doi': item.get('ref_doi', ''),
                'ref_url': item.get('ref_url', ''),
                'rater_label': '',
                'rater_notes': '',
            })
    key = {
        'frame': frame,
        'labels': list(LABELS),
        'items': {
            item['sample_id']: {
                'input_spec': item.get('input_spec'),
                'paper_id': item.get('paper_id'),
                'ref_index': item.get('ref_index'),
                'stratum': item['validation_stratum'],
                'flagged': bool(item.get('flagged')),
                'flag_basis': item.get('flag_basis', ''),
                'outcome': item.get('outcome', ''),
                'verdict': item.get('verdict', ''),
                'reference_type': item.get('reference_type', ''),
                'extraction_method': item.get('extraction_method', ''),
            }
            for item in items
        },
    }
    with open(key_path, 'w', encoding='utf-8') as handle:
        json.dump(key, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    return {'sheet': sheet_path, 'key': key_path, 'frame': frame}


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def read_rater_sheet(path: str) -> Dict[str, str]:
    """Return ``{sample_id: label}`` for the rated rows of one sheet."""
    labels: Dict[str, str] = {}
    with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or 'sample_id' not in reader.fieldnames or 'rater_label' not in reader.fieldnames:
            raise ValueError(f"{path}: expected columns 'sample_id' and 'rater_label'")
        for line_number, row in enumerate(reader, 2):
            sample_id = (row.get('sample_id') or '').strip()
            if not sample_id:
                continue
            try:
                label = normalize_label(row.get('rater_label'))
            except ValueError as exc:
                raise ValueError(f'{path}, line {line_number}: {exc}') from None
            if label is not None:
                labels[sample_id] = label
    return labels


def _consensus(labels: Sequence[str]) -> str:
    counts = Counter(labels)
    top = counts.most_common()
    if len(top) > 1 and top[0][1] == top[1][1]:
        return LABEL_UNSURE
    return top[0][0]


def _proportion(successes: int, total: int) -> Dict[str, Any]:
    low, high = wilson_interval(successes, total)
    return {
        'numerator': successes,
        'denominator': total,
        'estimate': round(successes / total, 6) if total else None,
        'wilson_95_low': low,
        'wilson_95_high': high,
    }


def score_validation(key_path: str, sheet_paths: Sequence[str]) -> Dict[str, Any]:
    """Score completed rater sheets against the sample key."""
    if not sheet_paths:
        raise ValueError('At least one completed rater sheet is required')
    with open(key_path, 'r', encoding='utf-8') as handle:
        key = json.load(handle)
    items: Dict[str, Dict[str, Any]] = key.get('items') or {}
    raters = [read_rater_sheet(path) for path in sheet_paths]
    unknown = sorted({sample_id for rater in raters for sample_id in rater if sample_id not in items})
    if unknown:
        raise ValueError(f'Rater sheet contains sample ids missing from the key: {", ".join(unknown[:5])}')

    consensus: Dict[str, str] = {}
    for sample_id in items:
        given = [rater[sample_id] for rater in raters if sample_id in rater]
        if given:
            consensus[sample_id] = _consensus(given)

    def _stratum(name: str) -> List[str]:
        return [sample_id for sample_id, item in items.items() if item.get('stratum') == name and sample_id in consensus]

    flagged_ids = _stratum(STRATUM_FLAGGED)
    unflagged_ids = _stratum(STRATUM_UNFLAGGED)
    flagged_decisive = [sample_id for sample_id in flagged_ids if consensus[sample_id] != LABEL_UNSURE]
    unflagged_decisive = [sample_id for sample_id in unflagged_ids if consensus[sample_id] != LABEL_UNSURE]
    true_positive = sum(1 for sample_id in flagged_decisive if consensus[sample_id] == LABEL_FABRICATED)
    false_negative = sum(1 for sample_id in unflagged_decisive if consensus[sample_id] == LABEL_FABRICATED)

    precision = _proportion(true_positive, len(flagged_decisive))
    false_omission = _proportion(false_negative, len(unflagged_decisive))

    by_basis: Dict[str, Dict[str, Any]] = {}
    grouped: Dict[str, List[str]] = defaultdict(list)
    for sample_id in flagged_decisive:
        grouped[items[sample_id].get('flag_basis') or ''].append(sample_id)
    for basis, sample_ids in sorted(grouped.items()):
        by_basis[basis] = _proportion(
            sum(1 for sample_id in sample_ids if consensus[sample_id] == LABEL_FABRICATED), len(sample_ids),
        )
    by_method: Dict[str, Dict[str, Any]] = {}
    grouped = defaultdict(list)
    for sample_id in flagged_decisive:
        grouped[items[sample_id].get('extraction_method') or ''].append(sample_id)
    for method, sample_ids in sorted(grouped.items()):
        by_method[method] = _proportion(
            sum(1 for sample_id in sample_ids if consensus[sample_id] == LABEL_FABRICATED), len(sample_ids),
        )

    agreement: Dict[str, Any] = {'raters': len(raters)}
    if len(raters) >= 2:
        common = [sample_id for sample_id in items if all(sample_id in rater for rater in raters)]
        agreement['items_rated_by_all'] = len(common)
        if common:
            matrix = [[rater[sample_id] for rater in raters] for sample_id in common]
            agreement['percent_agreement'] = round(
                sum(1 for labels in matrix if len(set(labels)) == 1) / len(matrix), 6,
            )
            agreement['fleiss_kappa'] = fleiss_kappa(matrix)
            if len(raters) == 2:
                agreement['cohen_kappa'] = cohen_kappa([labels[0] for labels in matrix], [labels[1] for labels in matrix])

    frame = key.get('frame') or {}
    population = frame.get('population') or {}
    estimate = None
    n_flagged, n_unflagged = population.get(STRATUM_FLAGGED), population.get(STRATUM_UNFLAGGED)
    if (precision['estimate'] is not None and false_omission['estimate'] is not None
            and n_flagged is not None and n_unflagged is not None and (n_flagged + n_unflagged) > 0):
        fabricated = n_flagged * precision['estimate'] + n_unflagged * false_omission['estimate']
        estimate = {
            'estimated_fabricated_references': round(fabricated, 2),
            'population_checked': n_flagged + n_unflagged,
            'estimated_rate': round(fabricated / (n_flagged + n_unflagged), 6),
            'note': 'Stratum-weighted point estimate over references the tool could check; '
                    'indeterminate and unchecked references are outside this population.',
        }

    return {
        'sheets': [os.path.basename(path) for path in sheet_paths],
        'frame': frame,
        'rated': {STRATUM_FLAGGED: len(flagged_ids), STRATUM_UNFLAGGED: len(unflagged_ids)},
        'unsure': {
            STRATUM_FLAGGED: len(flagged_ids) - len(flagged_decisive),
            STRATUM_UNFLAGGED: len(unflagged_ids) - len(unflagged_decisive),
        },
        'flag_precision': precision,
        'false_omission_rate_unflagged': false_omission,
        'flag_precision_by_basis': by_basis,
        'flag_precision_by_extraction_method': by_method,
        'agreement': agreement,
        'population_estimate': estimate,
        'consensus_rule': 'majority label per item; ties count as unsure; unsure items are excluded from proportions',
    }


def format_score(score: Dict[str, Any]) -> List[str]:
    """Human-readable lines for the console."""
    def _line(label: str, value: Dict[str, Any]) -> str:
        if value.get('estimate') is None:
            return f'{label}: no decisive ratings'
        return (
            f"{label}: {value['numerator']}/{value['denominator']} = {value['estimate']:.3f} "
            f"(Wilson 95% {value['wilson_95_low']:.3f}-{value['wilson_95_high']:.3f})"
        )
    lines = [
        'VALIDATION RESULT',
        '-' * 60,
        _line('Flag precision (flagged refs judged fabricated)', score['flag_precision']),
        _line('False-omission rate (unflagged refs judged fabricated)', score['false_omission_rate_unflagged']),
    ]
    for basis, value in (score.get('flag_precision_by_basis') or {}).items():
        lines.append(_line(f'  precision [{basis or "unspecified"}]', value))
    agreement = score.get('agreement') or {}
    if agreement.get('raters', 0) >= 2:
        lines.append(
            f"Raters: {agreement['raters']}  items rated by all: {agreement.get('items_rated_by_all', 0)}  "
            f"agreement: {agreement.get('percent_agreement')}  Fleiss kappa: {agreement.get('fleiss_kappa')}"
            + (f"  Cohen kappa: {agreement.get('cohen_kappa')}" if 'cohen_kappa' in agreement else '')
        )
    else:
        lines.append('Raters: 1 (inter-rater agreement needs at least two completed sheets)')
    estimate = score.get('population_estimate')
    if estimate:
        lines.append(
            f"Stratum-weighted estimate: {estimate['estimated_fabricated_references']} fabricated of "
            f"{estimate['population_checked']} checked references ({estimate['estimated_rate']:.4%})"
        )
    return lines
