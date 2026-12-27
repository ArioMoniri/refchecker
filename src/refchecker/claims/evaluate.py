"""Measure the citation check on claims you labelled yourself.

Labels in; precision, recall and F1 per verdict out. Nothing here ships with
numbers: the app has not been measured. Two ways to use it:

* score only: a labels file, and predictions from an audit export (or a
  ``prediction`` column). No model is called.
* judge and score: rows that carry ``claim`` and ``source_text`` or
  ``source_file`` are judged with the configured model first.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import random
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from refchecker.core.validation import wilson_interval

from . import labels as L
from .document import Sentence, document_from_file, document_from_text
from .pipeline import CitationCheck, Options, _Claim, _Unit
from .sources import Source, utc_now
from .versions import versions

CLASSES = L.MODEL_VERDICTS
UNDECIDED = (L.INCONCLUSIVE, L.NOT_CHECKED)
SMALL_CLASS = 30
BOOTSTRAP_SAMPLES = 2000


class EvaluationError(ValueError):
    """The input cannot be scored; the message names the row."""


def _read_table(path: str) -> List[Dict[str, Any]]:
    with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
        if path.lower().endswith('.csv'):
            return list(csv.DictReader(handle))
        text = handle.read()
    if path.lower().endswith(('.jsonl', '.ndjson')):
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    value = json.loads(text)
    if isinstance(value, dict) and isinstance(value.get('claims'), list):   # an audit export
        return value['claims']
    if isinstance(value, list):
        return value
    raise EvaluationError(f'{os.path.basename(path)}: expected a list of rows or an audit export.')


def read_labels(path: str) -> List[Dict[str, Any]]:
    """Rows with ``id`` and ``label``. Unknown labels and duplicate ids are errors."""
    rows, seen = [], set()
    for number, row in enumerate(_read_table(path), 1):
        identifier = str(row.get('id') or row.get('claim_id') or '').strip()
        label = str(row.get('label') or '').strip().lower().replace(' ', '_')
        if not identifier:
            raise EvaluationError(f'Row {number}: the id is empty.')
        if identifier in seen:
            raise EvaluationError(f'Row {number}: the id "{identifier}" occurs twice.')
        if label not in CLASSES:
            raise EvaluationError(f'Row {number} ("{identifier}"): the label "{row.get("label")}" is not one of {", ".join(CLASSES)}.')
        seen.add(identifier)
        rows.append({**row, 'id': identifier, 'label': label, 'paper_id': str(row.get('paper_id') or '').strip() or None})
    if not rows:
        raise EvaluationError('The label file has no rows.')
    return rows


def read_predictions(path: str) -> Dict[str, Dict[str, Any]]:
    """``id -> {'verdict', 'reason'}`` from an audit export or a CSV/JSONL file."""
    out: Dict[str, Dict[str, Any]] = {}
    for number, row in enumerate(_read_table(path), 1):
        identifier = str(row.get('claim_id') or row.get('id') or '').strip()
        verdict = str(row.get('verdict') or row.get('prediction') or '').strip()
        if not identifier:
            continue            # citations that match no reference have no claim id
        if verdict not in L.VERDICTS:
            raise EvaluationError(f'Prediction row {number} ("{identifier}"): "{verdict}" is not a verdict.')
        if identifier in out:
            raise EvaluationError(f'Prediction row {number}: the id "{identifier}" occurs twice.')
        out[identifier] = {'verdict': verdict, 'reason': row.get('reason') or None}
    return out


def _ratio(numerator: int, denominator: int) -> Dict[str, Any]:
    low, high = wilson_interval(numerator, denominator)
    return {'value': round(numerator / denominator, 6) if denominator else None, 'n': numerator, 'of': denominator,
            'ci95_low': low, 'ci95_high': high}


def _class_counts(pairs: Sequence[Tuple[str, str]], name: str) -> Tuple[int, int, int]:
    tp = sum(1 for gold, predicted in pairs if gold == name and predicted == name)
    fp = sum(1 for gold, predicted in pairs if gold != name and predicted == name)
    fn = sum(1 for gold, predicted in pairs if gold == name and predicted != name)
    return tp, fp, fn


def _f1(tp: int, fp: int, fn: int) -> Optional[float]:
    return round(2 * tp / (2 * tp + fp + fn), 6) if 2 * tp + fp + fn else None


def _bootstrap_f1(groups: Sequence[Sequence[Tuple[str, str]]], name: str, seed: int, samples: int
                  ) -> Tuple[Optional[float], Optional[float]]:
    """95% percentile interval, resampling whole papers."""
    if len(groups) < 2:
        return None, None
    counts = [_class_counts(group, name) for group in groups]
    generator = random.Random(f'{seed}:{name}')
    values = []
    for _ in range(samples):
        drawn = generator.choices(counts, k=len(counts))
        value = _f1(*(sum(column) for column in zip(*drawn)))
        if value is not None:
            values.append(value)
    if len(values) < samples / 2:
        return None, None
    values.sort()
    return values[int(0.025 * (len(values) - 1))], values[int(round(0.975 * (len(values) - 1)))]


def score(rows: Sequence[Dict[str, Any]], predictions: Dict[str, Dict[str, Any]], *, seed: int = 0,
          samples: int = BOOTSTRAP_SAMPLES) -> Dict[str, Any]:
    """Scores of *predictions* against labelled *rows*. Every row is accounted for."""
    missing = [row['id'] for row in rows if row['id'] not in predictions]
    known = {row['id'] for row in rows}
    pairs: List[Tuple[str, str]] = []
    papers: Dict[str, List[Tuple[str, str]]] = {}
    reasons: Dict[str, int] = {}
    for row in rows:
        prediction = predictions.get(row['id'])
        # A label without a prediction is scored as not checked, and listed.
        verdict = prediction['verdict'] if prediction else L.NOT_CHECKED
        pair = (row['label'], verdict)
        pairs.append(pair)
        papers.setdefault(row['paper_id'] or f"row:{row['id']}", []).append(pair)
        if verdict in UNDECIDED:
            reason = (prediction or {}).get('reason') or ('no_prediction' if prediction is None else 'not recorded')
            reasons[reason] = reasons.get(reason, 0) + 1
    decided = [pair for pair in pairs if pair[1] not in UNDECIDED]
    named_papers = {row['paper_id'] for row in rows if row['paper_id']}
    warnings = ['Wilson intervals assume independent claims. Claims from one paper are not independent, so the intervals can be too narrow.']
    if not named_papers:
        warnings.append('The label file has no paper_id, so dependence between claims cannot be taken into account.')
    classes: Dict[str, Any] = {}
    for name in CLASSES:
        tp, fp, fn = _class_counts(pairs, name)
        d_tp, _d_fp, d_fn = _class_counts(decided, name)
        low, high = _bootstrap_f1(list(papers.values()), name, seed, samples)
        classes[name] = {
            'support': tp + fn, 'tp': tp, 'fp': fp, 'fn': fn, 'precision': _ratio(tp, tp + fp),
            'recall': _ratio(tp, tp + fn),
            'recall_decided_only': _ratio(d_tp, d_tp + d_fn) if name not in UNDECIDED else None,
            'f1': {'value': _f1(tp, fp, fn), 'ci95_low': low, 'ci95_high': high, 'method': 'bootstrap by paper' if low is not None else None},
        }
        if 0 < tp + fn < SMALL_CLASS:
            warnings.append(f'Only {tp + fn} claims are labelled {name}. Results for this class are very uncertain.')
    if missing:
        warnings.append(f'{len(missing)} labelled claims have no prediction. They count as not checked.')
    return {
        'claims': len(rows), 'papers': len(named_papers) or None, 'coverage': _ratio(len(decided), len(pairs)),
        'classes': classes,
        'confusion': {gold: {verdict: sum(1 for pair in pairs if pair == (gold, verdict)) for verdict in L.VERDICTS} for gold in CLASSES},
        'undecided_reasons': dict(sorted(reasons.items())), 'missing_predictions': missing,
        'unlabelled_predictions': sorted(set(predictions) - known), 'warnings': warnings, 'seed': seed,
    }


# ---------------------------------------------------------------------------
# Judging labelled claims
# ---------------------------------------------------------------------------

def judge_rows(rows: Sequence[Dict[str, Any]], model: Any, options: Optional[Options] = None, *, base_dir: str = '.',
               should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, Dict[str, Any]]:
    """Run passage selection, the model and the rules on rows with their own source text."""
    options = options or Options(max_claims=max(1, min(len(rows), 1000)))
    check = CitationCheck(document_from_text(''), [], model, options, should_stop=should_stop)
    from concurrent.futures import Future

    claims = []
    for position, row in enumerate(rows):
        text = str(row.get('claim') or '').strip()
        if not text:
            raise EvaluationError(f'"{row["id"]}": the claim text is empty.')
        if str(row.get('source_text') or '').strip():
            document = document_from_text(str(row['source_text']))
        elif str(row.get('source_file') or '').strip():
            path = os.path.join(base_dir, str(row['source_file']))
            try:
                document = document_from_file(path)
            except (OSError, ValueError) as exc:
                raise EvaluationError(f'"{row["id"]}": the source file could not be read ({type(exc).__name__}).') from exc
        else:
            raise EvaluationError(f'"{row["id"]}": there is no prediction, source_text or source_file.')
        basis = L.BASIS_ABSTRACT if str(row.get('basis') or '').strip() == L.BASIS_ABSTRACT else L.BASIS_FULL
        future: 'Future[Source]' = Future()
        future.set_result(Source(basis=basis, document=document, sha256=document.sha256, chars=len(document.text),
                                 origin='label file', identity='not_applicable', retrieved_at=utc_now()))
        check._sources[position] = future
        sentence = Sentence(id=f's{position}', text=text, start=0, end=len(text), paragraph=0)
        claims.append(_Claim({'id': row['id'], 'text': text, 'verdict': None, 'reason': None, 'evidence': [], 'flags': []},
                             position, _Unit(sentence, [])))
    check._claims = claims
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, options.workers)) as pool:
        list(pool.map(check._judge_safely, claims))
    return {claim.row['id']: {'verdict': claim.row['verdict'], 'reason': claim.row['reason']} for claim in claims}


def evaluate(labels_path: str, predictions_path: Optional[str] = None, *, model: Any = None, options: Optional[Options] = None,
             seed: int = 0, repeat: int = 1) -> Dict[str, Any]:
    """Score a label file. Raises :class:`EvaluationError` on unusable input."""
    rows = read_labels(labels_path)
    agreement = None
    if predictions_path:
        predictions = read_predictions(predictions_path)
    elif all(str(row.get('prediction') or '').strip() for row in rows):
        predictions = {}
        for row in rows:
            verdict = str(row['prediction']).strip()
            if verdict not in L.VERDICTS:
                raise EvaluationError(f'"{row["id"]}": "{verdict}" is not a verdict.')
            predictions[row['id']] = {'verdict': verdict, 'reason': row.get('reason') or None}
    elif model is not None:
        base = os.path.dirname(os.path.abspath(labels_path))
        options = options or Options(max_claims=max(1, min(len(rows), 1000)))
        if repeat > 1:
            options.use_cache = False
        runs = [judge_rows(rows, model, options, base_dir=base) for _ in range(max(1, repeat))]
        predictions = runs[0]
        if repeat > 1:
            same = sum(1 for row in rows if len({run[row['id']]['verdict'] for run in runs}) == 1)
            agreement = {'runs': repeat, 'same_verdict_in_all_runs': _ratio(same, len(rows))}
    else:
        raise EvaluationError('Give a predictions file, a "prediction" column, or a language model and a source for each claim.')
    result = score(rows, predictions, seed=seed)
    with open(labels_path, 'rb') as handle:
        result['label_file_sha256'] = hashlib.sha256(handle.read()).hexdigest()
    result.update({'versions': versions(), 'provider': getattr(model, 'provider', None), 'model': getattr(model, 'model', None),
                   'repeat_agreement': agreement, 'created_at': utc_now()})
    return result


def _show(value: Dict[str, Any]) -> str:
    if value['value'] is None:
        return 'not defined'
    interval = f" (95% CI {value['ci95_low']:.3f} to {value['ci95_high']:.3f})" if value.get('ci95_low') is not None else ''
    counts = f" [{value['n']}/{value['of']}]" if 'of' in value else ''
    return f"{value['value']:.3f}{interval}{counts}"


def format_result(result: Dict[str, Any]) -> List[str]:
    lines = [f"Labelled claims: {result['claims']}. Papers: {result['papers'] if result['papers'] else 'not recorded'}.",
             f"Decided (not inconclusive and not unchecked): {_show(result['coverage'])}"]
    for name, row in result['classes'].items():
        lines += ['', f"{name} (labelled: {row['support']}; TP {row['tp']}, FP {row['fp']}, FN {row['fn']})",
                  f"  Precision: {_show(row['precision'])}", f"  Recall, undecided counted as misses: {_show(row['recall'])}"]
        if row['recall_decided_only']:
            lines.append(f"  Recall, undecided left out: {_show(row['recall_decided_only'])}")
        lines.append(f"  F1: {_show(row['f1'])}" + (' bootstrap by paper' if row['f1']['method'] else ''))
    lines += ['', 'Label \\ result: ' + ', '.join(L.VERDICTS)]
    for gold, row in result['confusion'].items():
        lines.append(f"  {gold}: " + ', '.join(str(row[verdict]) for verdict in L.VERDICTS))
    if result['undecided_reasons']:
        lines.append('Undecided: ' + ', '.join(f'{reason} {count}' for reason, count in result['undecided_reasons'].items()))
    if result.get('repeat_agreement'):
        lines.append(f"Same verdict in all {result['repeat_agreement']['runs']} runs: {_show(result['repeat_agreement']['same_verdict_in_all_runs'])}")
    return lines + [''] + [f'Note: {warning}' for warning in result['warnings']]
