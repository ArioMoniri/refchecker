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

STRATUM_INDETERMINATE = 'indeterminate'
STRATUM_METADATA = 'metadata_discrepancy'
#: Strata a sample can be drawn from, in membership order: a row belongs to
#: the first stratum (of those requested) it qualifies for, so strata are
#: disjoint and inclusion probabilities are well defined.
STRATA = (STRATUM_FLAGGED, STRATUM_INDETERMINATE, STRATUM_METADATA, STRATUM_UNFLAGGED)
DEFAULT_STRATA = (STRATUM_FLAGGED, STRATUM_UNFLAGGED)
#: Error codes that make a verified reference a metadata discrepancy.
_DISCREPANCY_EXCLUDED_CODES = frozenset({'unverified'})


def parse_strata(value: Any) -> Tuple[Tuple[str, ...], Dict[str, int]]:
    """``--validation-strata``: ``"flagged,indeterminate"`` or ``"flagged=100,metadata_discrepancy=40"``.

    Returns the stratum names (in :data:`STRATA` order) and any explicit
    counts. Raises ``ValueError`` naming an unknown stratum or bad count.
    """
    if value is None or value == '':
        return DEFAULT_STRATA, {}
    items = value.split(',') if isinstance(value, str) else list(value)
    names: List[str] = []
    counts: Dict[str, int] = {}
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        name, _, count = text.partition('=')
        name = name.strip().lower().replace('-', '_')
        if name == 'unflagged':
            name = STRATUM_UNFLAGGED
        if name not in STRATA:
            raise ValueError(f"--validation-strata: unknown stratum '{name}'. Use: {', '.join(STRATA)}")
        if count.strip():
            try:
                counts[name] = int(count)
            except ValueError:
                raise ValueError(f"--validation-strata: '{text}' needs a whole number after '='") from None
            if counts[name] < 0:
                raise ValueError(f"--validation-strata: '{text}' must not be negative")
        if name not in names:
            names.append(name)
    if not names:
        return DEFAULT_STRATA, {}
    if counts and len(counts) != len(names):
        raise ValueError('--validation-strata: give a count for every stratum, or for none')
    return tuple(name for name in STRATA if name in names), counts


def _has_discrepancy(row: Dict[str, Any]) -> bool:
    return any(code not in _DISCREPANCY_EXCLUDED_CODES for code in row.get('error_codes') or [])


def assign_stratum(row: Dict[str, Any], strata: Sequence[str]) -> Optional[str]:
    """The stratum (of *strata*) *row* belongs to, or None when it is outside the frame."""
    if row.get('flagged'):
        return STRATUM_FLAGGED if STRATUM_FLAGGED in strata else None
    outcome = row.get('outcome')
    if outcome == 'indeterminate':
        return STRATUM_INDETERMINATE if STRATUM_INDETERMINATE in strata else None
    if outcome != 'verified':
        return None
    if STRATUM_METADATA in strata and _has_discrepancy(row):
        return STRATUM_METADATA
    return STRATUM_UNFLAGGED if STRATUM_UNFLAGGED in strata else None


def _allocate(total: int, sizes: Dict[str, int]) -> Dict[str, int]:
    """Largest-remainder proportional allocation of *total* over groups, capped at their sizes."""
    allocation = {name: 0 for name in sizes}
    remaining = min(total, sum(sizes.values()))
    while remaining > 0:
        open_groups = {name: size - allocation[name] for name, size in sizes.items() if size > allocation[name]}
        if not open_groups:
            break
        weight = sum(open_groups.values())
        shares = {name: remaining * size / weight for name, size in open_groups.items()}
        given = 0
        for name, share in shares.items():
            take = min(int(share), open_groups[name])
            allocation[name] += take
            given += take
        if given == 0:
            name = max(open_groups, key=lambda key: (shares[key] - int(shares[key]), open_groups[key], key))
            allocation[name] += 1
            given = 1
        remaining -= given
    return allocation


def _cell_value(row: Dict[str, Any], by: Optional[str]) -> str:
    if not by:
        return ''
    value = row.get(by)
    if value in (None, '') and not by.startswith('stratum_'):
        value = row.get(f'stratum_{by}')
    return '' if value is None else str(value)


def draw_validation_sample(
    rows: Sequence[Dict[str, Any]],
    n: int,
    seed: int = 0,
    flagged_fraction: float = 0.5,
    strata: Any = None,
    by: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Pick rows for manual validation.

    By default two strata: flagged references, and unflagged references the
    tool marked verified (for a false-negative estimate). *strata* adds
    ``indeterminate`` (unmatched, a source failed) and
    ``metadata_discrepancy`` (verified with an error), and may give each a
    count. Without counts the flagged stratum gets *flagged_fraction* of *n*
    and the others share the rest equally. A stratum too small for its share
    passes the remainder on. *by* names a row column (for example
    ``paper_year`` or a paper-list column such as ``period``): each stratum
    is then split into cells by its value, with proportional allocation, so
    every cell's inclusion probability is recorded. Rows outside the
    requested strata are excluded and counted.
    """
    if n <= 0:
        raise ValueError('--validation-sample must be a positive integer')
    if not 0.0 <= flagged_fraction <= 1.0:
        raise ValueError('--validation-flagged-fraction must be between 0 and 1')
    names, counts = parse_strata(strata)
    members: Dict[str, List[Dict[str, Any]]] = {name: [] for name in names}
    excluded = 0
    excluded_outcomes: Dict[str, int] = defaultdict(int)
    for row in rows:
        stratum = assign_stratum(row, names)
        if stratum is None:
            excluded += 1
            excluded_outcomes[str(row.get('outcome') or '')] += 1
        else:
            members[stratum].append(row)

    if counts:
        want = {name: min(counts[name], len(members[name])) for name in names}
    else:
        want = {name: 0 for name in names}
        rest = n
        if STRATUM_FLAGGED in names:
            share = n if len(names) == 1 else int(round(n * flagged_fraction))
            want[STRATUM_FLAGGED] = min(len(members[STRATUM_FLAGGED]), share)
            rest = n - want[STRATUM_FLAGGED]
        others = [name for name in names if name != STRATUM_FLAGGED]
        # Equal shares for the other strata; what one cannot fill passes on.
        while rest > 0 and others:
            open_names = [name for name in others if len(members[name]) > want[name]]
            if not open_names:
                break
            each = max(1, rest // len(open_names))
            for name in open_names:
                take = min(each, len(members[name]) - want[name], rest)
                want[name] += take
                rest -= take
                if rest <= 0:
                    break
        if rest > 0 and STRATUM_FLAGGED in names:
            extra = min(rest, len(members[STRATUM_FLAGGED]) - want[STRATUM_FLAGGED])
            want[STRATUM_FLAGGED] += extra

    rng = random.Random(seed)
    key = lambda row: (str(row.get('input_spec')), int(row.get('ref_index') or 0))  # noqa: E731
    sample: List[Tuple[str, str, Dict[str, Any]]] = []
    cells: Dict[str, Dict[str, Any]] = {}
    for name in names:
        groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for row in members[name]:
            groups[_cell_value(row, by)].append(row)
        allocation = _allocate(want[name], {value: len(group) for value, group in groups.items()})
        for value in sorted(groups):
            chosen = rng.sample(sorted(groups[value], key=key), allocation[value])
            cell = f'{name}|{value}' if by else name
            population = len(groups[value])
            cells[cell] = {
                'stratum': name, 'value': value, 'population': population, 'sampled': len(chosen),
                'inclusion_probability': round(len(chosen) / population, 8) if population else None,
            }
            sample.extend((name, cell, row) for row in chosen)
    rng.shuffle(sample)  # raters must not infer the stratum from the order

    frame = {
        'seed': seed,
        'requested': n,
        'flagged_fraction': flagged_fraction,
        'strata': list(names),
        'stratum_counts': counts or None,
        'by': by or None,
        'population': {name: len(members[name]) for name in names},
        'sampled': {name: sum(1 for stratum, _cell, _row in sample if stratum == name) for name in names},
        'cells': cells,
        'excluded_indeterminate_or_unchecked' if names == DEFAULT_STRATA else 'excluded_outside_strata': excluded,
        'excluded_by_outcome': dict(sorted(excluded_outcomes.items())),
    }
    items = []
    for position, (stratum, cell, row) in enumerate(sample, 1):
        item = dict(row)
        item['sample_id'] = f'S{position:05d}'
        item['validation_stratum'] = stratum
        item['validation_cell'] = cell
        item['inclusion_probability'] = cells[cell]['inclusion_probability']
        items.append(item)
    return items, frame


def write_validation_sample(
    rows: Sequence[Dict[str, Any]],
    prefix: str,
    n: int,
    seed: int = 0,
    flagged_fraction: float = 0.5,
    strata: Any = None,
    by: Optional[str] = None,
    mask_citing_paper: bool = False,
) -> Dict[str, Any]:
    """Write ``PREFIX.validation_sheet.csv`` (blinded) and ``PREFIX.validation_key.json``.

    *mask_citing_paper* leaves the citing paper's title and link off the
    sheet, so raters cannot tell its year or period (the key keeps them).
    """
    items, frame = draw_validation_sample(rows, n, seed=seed, flagged_fraction=flagged_fraction,
                                          strata=strata, by=by)
    frame['citing_paper_masked'] = bool(mask_citing_paper)
    sheet_path = prefix + '.validation_sheet.csv'
    key_path = prefix + '.validation_key.json'
    with open(sheet_path, 'w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=SHEET_COLUMNS, extrasaction='ignore')
        writer.writeheader()
        for item in items:
            authors = item.get('ref_authors') or []
            writer.writerow({
                'sample_id': item['sample_id'],
                'paper_title': '' if mask_citing_paper else item.get('paper_title', ''),
                'paper_url': '' if mask_citing_paper else item.get('paper_url', ''),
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
                'cell': item['validation_cell'],
                'inclusion_probability': item['inclusion_probability'],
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
        try:
            key = json.load(handle)
        except ValueError:
            key = None
    if not isinstance(key, dict) or not isinstance(key.get('items'), dict):
        raise ValueError(f'{key_path} is not a validation key. Give the .validation_key.json file first, then the completed sheets')
    items: Dict[str, Dict[str, Any]] = key['items']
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

    def _share(sample_ids: Sequence[str]) -> Dict[str, Any]:
        decisive = [sample_id for sample_id in sample_ids if consensus[sample_id] != LABEL_UNSURE]
        result = _proportion(sum(1 for sample_id in decisive if consensus[sample_id] == LABEL_FABRICATED), len(decisive))
        result['unsure'] = len(sample_ids) - len(decisive)
        rated = len(sample_ids)
        fabricated = result['numerator']
        # Bounds over every rated item: unsure as existing / as non-locatable.
        result['share_if_unsure_exist'] = round(fabricated / rated, 6) if rated else None
        result['share_if_unsure_non_locatable'] = round((fabricated + result['unsure']) / rated, 6) if rated else None
        return result

    by_stratum: Dict[str, Dict[str, Any]] = {}
    by_cell: Dict[str, Dict[str, Any]] = {}
    grouped = defaultdict(list)
    cell_groups = defaultdict(list)
    for sample_id, item in items.items():
        if sample_id in consensus:
            grouped[item.get('stratum') or ''].append(sample_id)
            cell_groups[item.get('cell') or item.get('stratum') or ''].append(sample_id)
    for name, sample_ids in sorted(grouped.items()):
        by_stratum[name] = _share(sample_ids)
    for name, sample_ids in sorted(cell_groups.items()):
        by_cell[name] = _share(sample_ids)

    estimate = None
    cells = frame.get('cells') or {}
    custom = bool(cells) and (frame.get('by') or list(frame.get('strata') or DEFAULT_STRATA) != list(DEFAULT_STRATA))
    n_flagged, n_unflagged = population.get(STRATUM_FLAGGED), population.get(STRATUM_UNFLAGGED)
    if cells:
        groups = [(name, int(cell.get('population') or 0), by_cell.get(name) or {}) for name, cell in cells.items()]
    else:  # keys written before cells were recorded
        groups = [(name, int(population.get(name) or 0), by_stratum.get(name) or {})
                  for name in (STRATUM_FLAGGED, STRATUM_UNFLAGGED) if population.get(name) is not None]
    total = sum(size for _name, size, _share in groups)
    point = low = high = 0.0
    missing = []
    for name, size, share in groups:
        if not size:
            continue
        if share.get('share_if_unsure_exist') is None:
            # Nothing rated in this cell: it can hold anything from none to all.
            missing.append(name)
            high += size
            continue
        low += size * share['share_if_unsure_exist']
        high += size * share['share_if_unsure_non_locatable']
        if share.get('estimate') is not None:
            point += size * share['estimate']
        else:
            missing.append(name)
    bounds = {
        'unsure_as_existing': round(low, 2),
        'unsure_as_non_locatable': round(high, 2),
        'rate_unsure_as_existing': round(low / total, 6) if total else None,
        'rate_unsure_as_non_locatable': round(high / total, 6) if total else None,
    }
    unsure_handling = ('The point estimate leaves unsure ratings out (treated as missing at random). The bounds '
                       'count every unsure item as existing, then as non-locatable; a cell with no rating at all '
                       'counts as none, then as all.')
    if custom and total:
        estimate = {
            'estimated_non_locatable_references': round(point, 2),
            'estimated_fabricated_references': round(point, 2),
            'population_checked': total,
            'estimated_rate': round(point / total, 6),
            'bounds': bounds,
            'unsure_handling': unsure_handling,
            'cells_without_decisive_ratings': missing,
            'note': 'Stratified estimate over the sampled strata (population x rated share per cell); '
                    'cells without decisive ratings add nothing to the point estimate and are listed. References '
                    'outside the strata are outside this population. Raters can establish that a work cannot be '
                    'found, not that it was fabricated.',
        }
    elif (not custom and precision['estimate'] is not None and false_omission['estimate'] is not None
            and n_flagged is not None and n_unflagged is not None and (n_flagged + n_unflagged) > 0):
        fabricated = n_flagged * precision['estimate'] + n_unflagged * false_omission['estimate']
        estimate = {
            'estimated_non_locatable_references': round(fabricated, 2),
            'estimated_fabricated_references': round(fabricated, 2),
            'population_checked': n_flagged + n_unflagged,
            'estimated_rate': round(fabricated / (n_flagged + n_unflagged), 6),
            'bounds': bounds,
            'unsure_handling': unsure_handling,
            'note': 'Stratum-weighted point estimate over references the tool could check; '
                    'indeterminate and unchecked references are outside this population. Raters can establish '
                    'that a work cannot be found, not that it was fabricated.',
        }

    return {
        'sheets': [os.path.basename(path) for path in sheet_paths],
        'frame': frame,
        'rated': {STRATUM_FLAGGED: len(flagged_ids), STRATUM_UNFLAGGED: len(unflagged_ids),
                  **{name: len(ids) for name, ids in grouped.items() if name not in (STRATUM_FLAGGED, STRATUM_UNFLAGGED)}},
        'unsure': {
            STRATUM_FLAGGED: len(flagged_ids) - len(flagged_decisive),
            STRATUM_UNFLAGGED: len(unflagged_ids) - len(unflagged_decisive),
        },
        'flag_precision': precision,
        'false_omission_rate_unflagged': false_omission,
        'flag_precision_by_basis': by_basis,
        'flag_precision_by_extraction_method': by_method,
        'non_locatable_share_by_stratum': by_stratum,
        'non_locatable_share_by_cell': by_cell,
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
