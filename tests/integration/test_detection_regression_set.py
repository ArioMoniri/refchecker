"""The detection regression set on recorded source answers (tests/fixtures/detection_regression/README.md)."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location('detection_regression', ROOT / 'scripts' / 'detection_regression.py')
regression = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(regression)
MARKS = regression.load_marks()


@pytest.fixture(scope='module')
def run():
    return regression.run_offline()


def test_every_request_is_recorded(run):
    _outcomes, missing = run
    assert not missing, (
        f'{len(missing)} requests changed and have no recorded answer. Run "python scripts/detection_regression.py record", '
        'then look at what changed:\n' + '\n'.join(missing[:10]))


@pytest.mark.parametrize('rule', sorted(MARKS['offline']['rules']))
def test_the_pass_mark(run, rule):
    """Exactly the known misses and false alarms: a new one fails, and so does a stale entry."""
    outcomes, _missing = run
    found = regression.decisions(outcomes, rule, MARKS['offline']['max_failed_sources'])
    mark = MARKS['offline']['rules'][rule]
    for name in ('missed', 'false_alarms', 'undecided'):
        worse, better = sorted(set(found[name]) - set(mark[name])), sorted(set(mark[name]) - set(found[name]))
        assert not worse, f'{rule}: new {name.replace("_", " ")}: {worse}'
        assert not better, f'{rule}: no longer {name.replace("_", " ")}: {better}. Remove them from pass_marks.json'


def test_the_live_marks_stay_close_to_the_offline_ones():
    offline = MARKS['offline']['rules']
    for rule, mark in MARKS['live']['rules'].items():
        assert mark['max_missed'] <= len(offline[rule]['missed']) + 2
        assert mark['max_false_alarms'] <= len(offline[rule]['false_alarms']) + 2


def test_the_set_says_what_is_real():
    rows = [json.loads(line) for line in regression.REFERENCES.read_text(encoding='utf-8').splitlines()]
    assert {(row['label'], row['work']) for row in rows} == {('valid', 'real'), ('fabricated', 'altered'), ('fabricated', 'invented')}
    assert min(sum(row['label'] == label for row in rows) for label in ('valid', 'fabricated')) >= 30


def test_the_recording_holds_no_key_or_address():
    from tests.http_replay import PRIVATE_PARAMS, Recording
    for key, entry in Recording.load(str(regression.ANSWERS)).entries.items():
        assert set(entry) == {'status', 'headers', 'body'} and set(entry['headers']) <= {'Content-Type', 'Location'}
        assert not any(f'{name}=' in key.split('?', 1)[-1].lower() for name in PRIVATE_PARAMS if name != 'key'), key
