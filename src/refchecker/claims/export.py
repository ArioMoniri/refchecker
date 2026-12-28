"""Audit export of a run: JSON (everything) and CSV (one row per claim).

All rows are always written. None or an empty cell means "not recorded".
"""

from __future__ import annotations

import csv
import io
import json
import os
import uuid
from typing import Any, Dict, List, Optional, Sequence

from . import labels as L

CSV_COLUMNS = (
    'run_id', 'run_state', 'claim_id', 'verdict', 'verdict_label', 'reason', 'reason_text', 'claim', 'sentence', 'marker', 'page',
    'sentence_start', 'sentence_end', 'claim_start', 'claim_end', 'group_size', 'reference_number', 'reference_id', 'cited_text', 'reference_tier',
    'reference_tier_reason', 'quotes', 'quote_roles', 'quote_offsets', 'dropped_quotes', 'missing_part', 'flags', 'source_kind', 'source_origin', 'source_url',
    'source_version', 'source_sha256', 'source_retrieved_at', 'source_identity', 'passages_read', 'passages_total',
    'model_note', 'from_cache', 'judged_at', 'second_reading_at', 'reviewed', 'reviewed_by', 'reviewed_at', 'provider', 'model', 'judge_prompt_version',
)


def _completeness(run: Dict[str, Any]) -> str:
    return {'complete': 'complete', 'cancelled': 'cancelled', 'abstained': 'not run'}.get(str(run.get('state')), 'partial')


def current_reviews(run: Dict[str, Any], reviews: Optional[Dict[str, Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    """Review marks that still belong to the result they were given for."""
    hashes = {claim['id']: claim.get('result_hash') for claim in run.get('claims') or []}
    return {claim_id: mark for claim_id, mark in (reviews or {}).items()
            if claim_id in hashes and mark.get('result_hash') == hashes[claim_id]}


def audit(run: Dict[str, Any], reviews: Optional[Dict[str, Dict[str, Any]]] = None,
          paper: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The JSON audit. *reviews* are the marks of the user who exports."""
    marks = current_reviews(run, reviews)
    sentences = {row['id']: row for row in run.get('sentences') or []}
    references = {row['ref_id']: row for row in run.get('references') or []}
    claims = []
    for claim in run.get('claims') or []:
        sentence, reference = sentences.get(claim['sentence_id']) or {}, references.get(claim['ref_id']) or {}
        mark = marks.get(claim['id'])
        claims.append({
            **{key: value for key, value in claim.items() if key not in ('judge_key', 'rules')},
            'sentence': sentence.get('text'), 'sentence_start': sentence.get('start'), 'sentence_end': sentence.get('end'),
            'page': sentence.get('page'),
            'cited_text': reference.get('cited_text'), 'reference_tier': reference.get('tier'),
            'reference_tier_reason': reference.get('reason'),
            'reviewed': bool(mark), 'reviewed_by': mark.get('by') if mark else None, 'reviewed_at': mark.get('at') if mark else None,
        })
    out = {key: value for key, value in run.items() if key not in ('claims', 'sentences')}
    out.update({'completeness': _completeness(run), 'paper': paper or None, 'filtered': False,
                'quote_offsets_refer_to': 'the text read from the source (see source.sha256)',
                'help': L.HELP_SUPPORT, 'claims': claims})
    return out


def to_json(run: Dict[str, Any], reviews: Optional[Dict[str, Dict[str, Any]]] = None,
            paper: Optional[Dict[str, Any]] = None) -> str:
    return json.dumps(audit(run, reviews, paper), ensure_ascii=False, indent=2) + '\n'


def safe_cell(value: Any) -> Any:
    """Stop a spreadsheet from reading text as a formula."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    return "'" + text if text.lstrip()[:1] in ('=', '+', '-', '@') or text[:1] in ('\t', '\r') else text


def csv_rows(run: Dict[str, Any], reviews: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    data = audit(run, reviews)
    rows = []
    for claim in data['claims']:
        source = claim.get('source') or {}
        rows.append({
            'run_id': run.get('run_id'), 'run_state': run.get('state'), 'claim_id': claim['id'],
            'verdict': claim['verdict'], 'verdict_label': claim['label'], 'reason': claim['reason'], 'reason_text': claim['reason_text'],
            'claim': claim['text'], 'sentence': claim['sentence'], 'marker': claim['marker'], 'page': claim['page'],
            'sentence_start': claim['sentence_start'], 'sentence_end': claim['sentence_end'],
            'claim_start': claim['start'], 'claim_end': claim['end'], 'group_size': claim['group_size'],
            'reference_number': claim['ref_number'], 'reference_id': claim['ref_id'], 'cited_text': claim['cited_text'],
            'reference_tier': claim['reference_tier'], 'reference_tier_reason': claim['reference_tier_reason'],
            'quotes': ' | '.join(item['quote'] for item in claim['evidence']),
            'quote_roles': ' | '.join(item.get('role') or '' for item in claim['evidence']),
            'quote_offsets': ' | '.join(f"{item['start']}-{item['end']}" for item in claim['evidence']),
            'dropped_quotes': claim['dropped_quotes'], 'missing_part': claim['missing'], 'flags': '; '.join(claim['flags']),
            'source_kind': source.get('kind'), 'source_origin': source.get('origin'), 'source_url': source.get('url'),
            'source_version': source.get('version'), 'source_sha256': source.get('sha256'),
            'source_retrieved_at': source.get('retrieved_at'), 'source_identity': source.get('identity'),
            'passages_read': claim['passages_read'], 'passages_total': claim['passages_total'], 'model_note': claim['model_note'],
            'from_cache': claim['from_cache'], 'judged_at': claim['judged_at'],
            'second_reading_at': claim.get('second_reading_at'),
            'reviewed': claim['reviewed'], 'reviewed_by': claim['reviewed_by'], 'reviewed_at': claim['reviewed_at'],
            'provider': run.get('provider'), 'model': run.get('model'),
            'judge_prompt_version': (run.get('versions') or {}).get('judge_prompt'),
        })
    # Citations that match no entry are part of the audit too.
    for item in run.get('unresolved') or []:
        rows.append({
            'run_id': run.get('run_id'), 'run_state': run.get('state'), 'verdict': 'unresolved', 'verdict_label': 'Citation not matched',
            'reason': item['reason'], 'reason_text': item['reason_text'], 'sentence': item['sentence'], 'marker': item['marker'],
            'page': item.get('page'), 'sentence_start': item['sentence_start'], 'sentence_end': item['sentence_end'],
        })
    return rows


def to_csv(run: Dict[str, Any], reviews: Optional[Dict[str, Dict[str, Any]]] = None) -> str:
    return rows_to_csv(csv_rows(run, reviews), CSV_COLUMNS)


def rows_to_csv(rows: Sequence[Dict[str, Any]], columns: Sequence[str]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator='\n')
    writer.writerow(columns)
    for row in rows:
        writer.writerow([safe_cell(row.get(column)) for column in columns])
    return buffer.getvalue()


def write_file(path: str, text: str) -> None:
    """Write all of *text* or leave the earlier file as it was."""
    temporary = f'{path}.{uuid.uuid4().hex[:6]}.tmp'
    try:
        with open(temporary, 'w', encoding='utf-8', errors='replace', newline='') as handle:
            handle.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


# ---------------------------------------------------------------------------
# Terminal summary (CLI and bulk)
# ---------------------------------------------------------------------------

def _clip(text: Any, limit: int = 160) -> str:
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + '...'


def headline(run: Dict[str, Any]) -> str:
    """``Checked 40 of 128 claims`` with the counts, or why there are none."""
    counts = run.get('counts') or {}
    if run.get('state') == 'abstained':
        return (run.get('style') or {}).get('reason_text') or 'No claims were checked.'
    parts = [f"{counts.get(verdict, 0)} {L.VERDICT_LABELS[verdict].split(' by ')[0].lower()}" for verdict in L.VERDICTS]
    parts.append(f"{counts.get('unresolved', 0)} citations not matched")
    least = 'at least ' if counts.get('total_is_lower_bound') else ''
    return f"Checked {counts.get('checked', 0)} of {least}{counts.get('claims', 0)} claims: " + ', '.join(parts)


def text_report(run: Dict[str, Any], limit: int = 0) -> List[str]:
    """Plain lines for a terminal. *limit* caps the claims listed (0: all)."""
    tiers = (run.get('counts') or {}).get('tiers') or tier_counts_of(run)
    lines = ['Citation check', '  References: ' + ', '.join(f"{tiers.get(tier, 0)} {L.TIER_LABELS[tier].lower()}" for tier in L.TIERS)]
    lines.append('  ' + headline(run))
    if (run.get('counts') or {}).get('total_is_lower_bound'):
        lines.append(f'  {L.LOWER_BOUND_NOTICE}')
    if (run.get('style') or {}).get('numbering_text'):
        lines.append(f"  {run['style']['numbering_text']}")
    for warning in (run.get('document') or {}).get('warnings') or []:
        if warning.startswith('unreadable: '):
            lines.append(f"  {warning.partition(': ')[2]}")
    if run.get('state') not in ('complete', 'abstained'):
        stop = (run.get('stop_reason') or {}).get('message')
        lines.append(f"  This run is {_completeness(run)}." + (f' {stop}' if stop else ''))
    references = {row['ref_id']: row for row in run.get('references') or []}
    shown = 0
    for claim in run.get('claims') or []:
        if claim['verdict'] == L.NOT_CHECKED:
            continue
        if limit and shown >= limit:
            lines.append('  More claims are in the exported file.')
            break
        shown += 1
        reference = references.get(claim['ref_id']) or {}
        lines.append('')
        lines.append(f"  {claim['label']}: {_clip(claim['text'])}")
        lines.append(f"    Reference {claim['ref_number']}: {_clip(reference.get('title'), 100)} "
                     f"({L.BASIS_LABELS.get((claim['source'] or {}).get('kind'), 'no text')})")
        for item in claim['evidence']:
            lines.append(f"    {L.ROLE_LABELS.get(item.get('role'), 'Quote')}: \"{_clip(item['quote'], 240)}\"")
        if claim['reason_text']:
            lines.append(f"    {claim['reason_text']}")
        for flag in claim['flags']:
            if flag in L.LISTED_FLAGS:
                lines.append(f'    Note: {L.FLAG_TEXT[flag]}')
    reasons = (run.get('counts') or {}).get('reasons') or {}
    skipped = [(reason, count) for reason, count in sorted(reasons.items()) if reason in L.NOT_CHECKED_REASONS]
    if skipped:
        lines += ['', '  Not checked:'] + [f'    {count} - {L.REASON_TEXT[reason]}' for reason, count in skipped]
    document = run.get('document') or {}
    left_out = [f'{document.get(key)} {place}' for key, place in (('citations_in_tables', 'in tables or captions'),
                                                                  ('citations_after_reference_list', 'after the reference list')) if document.get(key)]
    if left_out:
        lines.append(f"  Citations not covered: {', '.join(left_out)}.")
    usage = run.get('usage') or {}
    if usage.get('calls'):
        tokens = 'unknown' if usage.get('input_tokens') is None else f"{usage['input_tokens']} in, {usage['output_tokens']} out"
        cost = 'unknown' if usage.get('cost_usd') is None else f"${usage['cost_usd']:.4f} (estimate)"
        lines += ['', f"  Model: {run.get('provider')} {run.get('model')}. Calls: {usage['calls']}. Tokens: {tokens}. Cost: {cost}."]
        limits = run.get('limits') or {}
        if usage.get('estimated_calls') and (limits.get('max_tokens') or limits.get('max_usd')):
            lines.append(f"  The provider did not report the use of {usage['estimated_calls']} calls. They counted against the limit with an estimate.")
    if (run.get('counts') or {}).get('checked'):
        lines += ['', f'  {L.NOTICE_MODEL}', f'  {L.HELP_SUPPORT}']
    return lines


def tier_counts_of(run: Dict[str, Any]) -> Dict[str, int]:
    from .tiers import tier_counts
    return tier_counts(run.get('references') or [])
