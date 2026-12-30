#!/usr/bin/env python3
"""Detection regression set: run it, record it, and compare a live run with the pass marks.

    python scripts/detection_regression.py offline           # what the test suite runs, as a table
    python scripts/detection_regression.py record            # ask the sources for requests not recorded yet
    python scripts/detection_regression.py record --all      # record everything again
    python scripts/detection_regression.py check PREFIX      # score a live --benchmark run against the live marks

The set, its limits and how to change the marks are described in
tests/fixtures/detection_regression/README.md.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

SET = ROOT / 'tests' / 'fixtures' / 'detection_regression'
REFERENCES = SET / 'references.jsonl'
ANSWERS = SET / 'source_answers.jsonl.gz'
MARKS = SET / 'pass_marks.json'


def load_marks() -> Dict[str, Any]:
    return json.loads(MARKS.read_text(encoding='utf-8'))


def run_set() -> List[Any]:
    """Every reference of the set, one after the other (the order is part of the recording)."""
    from refchecker.checkers.dblp import DBLPReferenceChecker
    from refchecker.core.benchmark import load_benchmark, run_benchmark
    from refchecker.core.refchecker import ArxivReferenceChecker
    from refchecker.utils.http_throttle import HOST_THROTTLE
    DBLPReferenceChecker._note_json()  # forget refusals of an earlier run in this process
    HOST_THROTTLE.reset()
    checker = ArxivReferenceChecker(semantic_scholar_api_key=os.getenv('SEMANTIC_SCHOLAR_API_KEY'), llm_config={'disabled': True})
    try:
        return run_benchmark(checker, load_benchmark(str(REFERENCES), group_column='kind'))[0]
    finally:
        DBLPReferenceChecker._note_json()


def run_offline() -> Tuple[List[Any], List[str]]:
    """Outcomes from the recorded answers, and the requests that have none."""
    from tests.http_replay import Recording
    with Recording.load(str(ANSWERS)).replay() as recording:
        outcomes = run_set()
    return outcomes, recording.missing


def decisions(outcomes: List[Any], rule: str, max_failed_sources: int) -> Dict[str, List[str]]:
    """Ids of the references a rule missed, flagged wrongly, or could not decide."""
    from refchecker.core.benchmark import RULES, STATE_SCORED, effective_state
    scored = [item for item in outcomes if effective_state(item, max_failed_sources) == STATE_SCORED]
    return {
        'missed': sorted(item.item_id for item in scored if item.fabricated and not RULES[rule](item)),
        'false_alarms': sorted(item.item_id for item in scored if not item.fabricated and RULES[rule](item)),
        'undecided': sorted(item.item_id for item in outcomes if item not in scored),
    }


def report_line(outcomes: List[Any], rule: str, found: Dict[str, List[str]]) -> str:
    """One line for the release notes."""
    undecided = set(found['undecided'])
    bad = [item for item in outcomes if item.fabricated and item.item_id not in undecided]
    good = [item for item in outcomes if not item.fabricated and item.item_id not in undecided]
    return (f"{rule}: {len(bad) - len(found['missed'])} of {len(bad)} invented or altered references flagged, "
            f"{len(found['false_alarms'])} of {len(good)} correct ones flagged, {len(undecided)} undecided")


def record(everything: bool) -> int:
    from tests.http_replay import Recording
    recording = Recording() if everything or not ANSWERS.exists() else Recording.load(str(ANSWERS))
    try:
        with recording.record(only_missing=True):
            run_set()
        recording.entries = {key: entry for key, entry in recording.entries.items() if key in recording.used}
    finally:
        recording.save(str(ANSWERS))
    unanswered = sorted(key for key, entry in recording.entries.items() if entry['status'] == 429 or entry['status'] >= 500)
    print(f'{len(recording.entries)} answers in {ANSWERS.relative_to(ROOT)} ({ANSWERS.stat().st_size // 1024} KB)')
    if unanswered:
        print(f'{len(unanswered)} requests got no answer (rate limit or outage). Run "record" again:')
        print('\n'.join('  ' + key[:160] for key in unanswered[:20]))
        return 1
    missing = run_offline()[1]  # a source that was paused was not asked everything
    if missing:
        print(f'{len(missing)} requests are still missing. Run "record" again.')
        return 1
    print('Complete.')
    return 0


def show(outcomes: List[Any], max_failed_sources: int) -> None:
    from refchecker.core.benchmark import RULES
    for rule in RULES:
        found = decisions(outcomes, rule, max_failed_sources)
        print(report_line(outcomes, rule, found))
        for name in ('missed', 'false_alarms', 'undecided'):
            if found[name]:
                print(f'  {name}: {", ".join(found[name])}')


def check_live(prefix: str) -> int:
    from refchecker.core.benchmark import _load_previous_outcomes
    marks = load_marks()['live']
    outcomes = list(_load_previous_outcomes(f'{prefix}.results.jsonl').values())
    expected = {json.loads(line)['id'] for line in REFERENCES.read_text(encoding='utf-8').splitlines()}
    if {item.item_id for item in outcomes} != expected:
        print(f'{prefix}.results.jsonl does not hold the whole set ({len(outcomes)} of {len(expected)} references)')
        return 1
    show(outcomes, marks['max_failed_sources'])
    problems = []
    for rule, mark in marks['rules'].items():
        found = decisions(outcomes, rule, marks['max_failed_sources'])
        for name in ('missed', 'false_alarms', 'undecided'):
            limit = mark.get(f'max_{name}')
            if limit is not None and len(found[name]) > limit:
                problems.append(f'{rule}: {len(found[name])} {name.replace("_", " ")}, the mark allows {limit}')
    print('\nPASS' if not problems else '\nFAIL\n' + '\n'.join(problems))
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('offline', help='run the set on the recorded answers')
    recorder = commands.add_parser('record', help='ask the sources and keep their answers')
    recorder.add_argument('--all', action='store_true', help='record every answer again')
    checker = commands.add_parser('check', help='compare a live benchmark run with the live marks')
    checker.add_argument('prefix', help='the --benchmark-output of the run')
    args = parser.parse_args()
    if args.command == 'record':
        return record(args.all)
    if args.command == 'check':
        return check_live(args.prefix)
    outcomes, missing = run_offline()
    show(outcomes, load_marks()['offline']['max_failed_sources'] if MARKS.exists() else 1)
    if missing:
        print(f'\n{len(missing)} requests are not recorded; run "record" first:')
        print('\n'.join('  ' + key[:160] for key in missing[:20]))
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main())
