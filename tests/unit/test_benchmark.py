"""Unit tests for the labelled-reference benchmark (no network)."""

import json

import pytest

from refchecker.core import benchmark as bm
from refchecker.core.benchmark import (
    STATE_EXTRACTION_FAILED,
    STATE_INDETERMINATE,
    STATE_SCORED,
    BenchmarkItem,
    BenchmarkOutcome,
    evaluate_item,
    item_to_bibtex,
    load_benchmark,
    run_benchmark,
    sample_items,
    summarize,
    wilson_interval,
)


class FakeChecker:
    """Stands in for ArxivReferenceChecker: scripted verify_reference results."""

    report_builder = None

    def __init__(self, results=None, parsed=None):
        self.results = results or {}
        self.parsed = parsed
        self.fatal_error = False
        self.fatal_error_message = None
        self.calls = []

    def parse_references(self, text):
        self.fatal_error = True  # the real checker sets this when it has no LLM
        return []

    def _parse_references_regex(self, text):
        if self.parsed is None:
            return []
        return [dict(self.parsed, raw_text=text)]

    def verify_reference(self, paper, reference):
        self.calls.append(reference['title'])
        result = self.results.get(reference['title'], (None, 'https://example.org/x', {'title': reference['title']}))
        if isinstance(result, Exception):
            raise result
        return result


def _item(title, fabricated, **extra):
    return BenchmarkItem(item_id=title, fabricated=fabricated,
                         fields={'title': title, 'author': 'Ada Lovelace and Alan Turing', 'year': '2020'}, **extra)


NOT_FOUND = ([{'error_type': 'unverified', 'error_details': 'Paper not found by any checker',
               'sources_checked': 4, 'sources_negative': 4}], None, None)
NOT_FOUND_ONE_FAILED = ([{'error_type': 'unverified',
                          'error_details': 'Paper not found by any checker; no match in CrossRef; '
                                           'checker failures: DBLP API request failed',
                          'sources_checked': 4, 'sources_negative': 3}], None, None)
ALL_FAILED = ([{'error_type': 'unverified',
                'error_details': 'All available checkers failed: Semantic Scholar rate limited',
                'sources_checked': 3, 'sources_negative': 0}], None, None)
YEAR_ERROR = ([{'error_type': 'year', 'error_details': 'Year mismatch: cited 2020, actual 2019'}],
              'https://example.org/p', {'title': 'x', '_matched_database': 'CrossRef'})
VENUE_WARNING = ([{'warning_type': 'venue', 'warning_details': 'Venue missing'}],
                 'https://example.org/p', {'title': 'x', '_matched_database': 'OpenAlex'})


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def test_load_csv_with_raw_text_and_autodetected_columns(tmp_path):
    path = tmp_path / 'b.csv'
    path.write_text(
        'document_id,reference,manual_label\n'
        'P1,"A. Author. A real paper title. Venue, 2020",verified\n'
        'P1,"B. Author. An invented paper title. Venue, 2021",problematic\n',
        encoding='utf-8')
    items = load_benchmark(str(path), group_column='document_id')
    assert [i.fabricated for i in items] == [False, True]
    assert items[0].raw_text.startswith('A. Author')
    assert items[0].fields == {}
    assert items[0].group == 'P1'


def test_load_jsonl_with_nested_bibtex_fields(tmp_path):
    path = tmp_path / 'b.jsonl'
    rows = [
        {'bibtex_key': 'k1', 'bibtex_type': 'inproceedings', 'label': 'VALID',
         'fields': {'title': 'Real Title Here', 'author': 'A B and C D', 'year': '2019', 'booktitle': 'ICML'}},
        {'bibtex_key': 'k2', 'bibtex_type': 'article', 'label': 'HALLUCINATED', 'hallucination_type': 'future_date',
         'fields': {'title': 'Fake Title Here', 'author': 'E F', 'year': '2031'}},
    ]
    path.write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf-8')
    items = load_benchmark(str(path), group_column='hallucination_type')
    assert [(i.item_id, i.fabricated, i.entry_type) for i in items] == [
        ('k1', False, 'inproceedings'), ('k2', True, 'article')]
    assert items[0].fields['booktitle'] == 'ICML'
    assert items[1].group == 'future_date'


def test_load_json_boolean_ground_truth_and_custom_values(tmp_path):
    path = tmp_path / 'b.json'
    path.write_text(json.dumps({'meta': {}, 'data': [
        {'citation': 'X. Real. Some real work. 2020.', 'GT': True},
        {'citation': 'Y. Fake. Some fake work. 2020.', 'GT': False},
    ]}), encoding='utf-8')
    items = load_benchmark(str(path))
    assert [i.fabricated for i in items] == [False, True]

    custom = tmp_path / 'c.csv'
    custom.write_text('title,verdict\nSome title one,ghost\nSome title two,fine\n', encoding='utf-8')
    items = load_benchmark(str(custom), label_column='verdict', fabricated_values=['ghost'])
    assert [i.fabricated for i in items] == [True, False]


def test_load_rejects_unmappable_labels(tmp_path):
    path = tmp_path / 'b.csv'
    path.write_text('title,label\nSome title,maybe\n', encoding='utf-8')
    with pytest.raises(ValueError, match='maybe'):
        load_benchmark(str(path))
    with pytest.raises(ValueError, match='not found'):
        load_benchmark(str(path), label_column='nope')


def test_sample_is_deterministic_and_keeps_every_stratum():
    items = [BenchmarkItem(item_id=f'v{i}', fabricated=False, raw_text='x') for i in range(80)]
    items += [BenchmarkItem(item_id=f'f{i}', fabricated=True, raw_text='x', group='common') for i in range(18)]
    items += [BenchmarkItem(item_id=f'r{i}', fabricated=True, raw_text='x', group='rare') for i in range(2)]
    first = sample_items(items, 20, seed=3)
    assert [i.item_id for i in first] == [i.item_id for i in sample_items(items, 20, seed=3)]
    assert [i.item_id for i in first] != [i.item_id for i in sample_items(items, 20, seed=4)]
    assert {(i.fabricated, i.group) for i in first} == {(False, ''), (True, 'common'), (True, 'rare')}
    assert 18 <= len(first) <= 22
    assert sample_items(items, None) == items
    assert sample_items(items, 500) == items


# ---------------------------------------------------------------------------
# Reference construction
# ---------------------------------------------------------------------------

def test_structured_item_goes_through_the_core_bibtex_parser():
    item = BenchmarkItem(item_id='a', fabricated=False, entry_type='inproceedings', fields={
        'title': 'Attention Is All You Need', 'author': ['Ashish Vaswani', 'Noam Shazeer'],
        'year': 2017, 'booktitle': 'NeurIPS', 'eprint': '1706.03762'})
    bibtex = item_to_bibtex(item)
    assert bibtex.startswith('@inproceedings{bench,')
    assert 'author = {Ashish Vaswani and Noam Shazeer}' in bibtex
    assert 'url = {https://arxiv.org/abs/1706.03762}' in bibtex
    reference = bm.build_reference(FakeChecker(), item)
    assert reference['title'] == 'Attention Is All You Need'
    assert len(reference['authors']) == 2
    assert str(reference['year']) == '2017'


def test_unbalanced_braces_do_not_break_the_entry():
    item = BenchmarkItem(item_id='a', fabricated=False,
                         fields={'title': 'A {Broken title with a brace', 'year': '2020'})
    reference = bm.build_reference(FakeChecker(), item)
    assert reference is not None and 'Broken title' in reference['title']


def test_raw_text_falls_back_to_regex_parser_and_restores_fatal_flag():
    checker = FakeChecker(parsed={'title': 'Parsed Title', 'authors': ['A B'], 'year': 2020, 'url': ''})
    item = BenchmarkItem(item_id='a', fabricated=False, raw_text='A B. Parsed Title. Venue, 2020.')
    outcome = evaluate_item(checker, item)
    assert outcome.state == STATE_SCORED
    assert outcome.parsed['title'] == 'Parsed Title'
    assert checker.fatal_error is False


def test_unparseable_row_is_extraction_failed_not_flagged():
    outcome = evaluate_item(FakeChecker(parsed=None), BenchmarkItem(item_id='a', fabricated=True, raw_text='???'))
    assert outcome.state == STATE_EXTRACTION_FAILED
    summary = summarize([outcome])
    assert summary['extraction_failed'] == 1 and summary['scored'] == 0
    assert summary['rules']['strict']['tp'] == 0 and summary['rules']['strict']['fn'] == 0


# ---------------------------------------------------------------------------
# Verdict mapping
# ---------------------------------------------------------------------------

def test_clean_verification_is_not_flagged_under_any_rule():
    outcome = evaluate_item(FakeChecker(), _item('A perfectly real paper', False))
    assert outcome.state == STATE_SCORED
    assert not any(rule(outcome) for rule in bm.RULES.values())


def test_year_error_is_flagged_by_strict_rule_only():
    outcome = evaluate_item(FakeChecker({'Year drift paper': YEAR_ERROR}), _item('Year drift paper', False))
    assert outcome.error_types == ['year'] and outcome.matched_checker == 'CrossRef'
    assert bm.RULES['strict'](outcome) is True
    assert bm.RULES['identity'](outcome) is False
    assert bm.RULES['hallucination'](outcome) is False


def test_warning_only_is_not_flagged():
    outcome = evaluate_item(FakeChecker({'Venue warning paper': VENUE_WARNING}), _item('Venue warning paper', False))
    assert outcome.warning_types == ['venue'] and outcome.error_types == []
    assert bm.RULES['strict'](outcome) is False


def test_not_found_by_all_sources_is_flagged_by_strict_and_identity():
    outcome = evaluate_item(FakeChecker({'An invented paper title': NOT_FOUND}), _item('An invented paper title', True))
    assert outcome.state == STATE_SCORED and outcome.unverified
    assert bm.RULES['strict'](outcome) and bm.RULES['identity'](outcome)


def test_api_failure_is_indeterminate_never_fabricated_or_verified():
    checker = FakeChecker({'Rate limited one': ALL_FAILED, 'One source down': NOT_FOUND_ONE_FAILED,
                           'Crashing one': RuntimeError('boom')})
    outcomes = [evaluate_item(checker, _item(t, f)) for t, f in
                [('Rate limited one', False), ('One source down', True), ('Crashing one', True)]]
    assert [o.state for o in outcomes] == [STATE_INDETERMINATE] * 3
    assert [o.failed_sources for o in outcomes[:2]] == [3, 1]

    summary = summarize(outcomes)
    assert summary['indeterminate'] == 3 and summary['scored'] == 0
    for rule in summary['rules'].values():
        assert (rule['tp'], rule['fp'], rule['fn'], rule['tn']) == (0, 0, 0, 0)
    assert summary['source_failures'] == {'DBLP API request failed': 1}

    # Tolerating one failed source trusts the 3-of-4 "no match" answer only.
    tolerant = summarize(outcomes, max_failed_sources=1)
    assert tolerant['indeterminate'] == 2 and tolerant['scored'] == 1
    assert tolerant['rules']['identity']['tp'] == 1
    assert tolerant['not_found_with_failed_source'] == 3


def test_single_source_failure_text_is_indeterminate():
    limited = ([{'error_type': 'unverified', 'error_details': 'Source API rate limit exceeded'}],
               None, None)
    outcome = evaluate_item(FakeChecker({'A rate limited lookup': limited}), _item('A rate limited lookup', False))
    assert outcome.state == STATE_INDETERMINATE and outcome.failed_sources == 1
    plain = ([{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}], None, None)
    outcome = evaluate_item(FakeChecker({'A plain missing work': plain}), _item('A plain missing work', True))
    assert outcome.state == STATE_SCORED


def test_hallucination_policy_verdict_is_used(monkeypatch):
    monkeypatch.setattr(bm, 'run_hallucination_check', lambda entry, **kw: {'verdict': 'LIKELY'})
    author_error = ([{'error_type': 'author', 'error_details': 'Author mismatch',
                      'ref_authors_correct': 'Someone Else'}], 'https://example.org/p', {'title': 'x'})
    outcome = evaluate_item(FakeChecker({'Chimeric paper title': author_error}), _item('Chimeric paper title', True))
    assert outcome.verdict == 'LIKELY'
    assert all(rule(outcome) for rule in bm.RULES.values())


def test_unlikely_verdict_resolves_a_bare_unverified(monkeypatch):
    monkeypatch.setattr(bm, 'run_hallucination_check', lambda entry, **kw: {'verdict': 'UNLIKELY'})
    outcome = evaluate_item(FakeChecker({'Some software page': NOT_FOUND_ONE_FAILED}), _item('Some software page', False))
    assert outcome.state == STATE_SCORED and not outcome.unverified
    assert not bm.RULES['strict'](outcome)


def test_policy_suppression_of_not_found_is_recorded():
    # The shared policy treats a cited resource (here a GitHub repository URL with no
    # academic venue) as a non-paper source and downgrades the "not found"; the
    # benchmark records that it happened. A single title word such as
    # "dataset" is not enough on its own.
    item = BenchmarkItem(item_id='res', fabricated=True,
                         fields={'title': 'A benchmark dataset for parsing',
                                 'author': 'Ada Lovelace and Alan Turing', 'year': '2020',
                                 'url': 'https://github.com/example/parser',
                                 'howpublished': 'GitHub repository'})
    outcome = evaluate_item(FakeChecker({'A benchmark dataset for parsing': NOT_FOUND}), item)
    assert outcome.verdict == 'UNLIKELY'
    assert outcome.unverified is False and outcome.not_found_suppressed is True
    assert not bm.RULES['identity'](outcome)
    summary = summarize([outcome])
    assert summary['not_found_suppressed_by_policy'] == {'fabricated': 1, 'valid': 0}


def test_url_references_paper_note_is_not_an_error():
    note = ([{'error_type': 'url', 'error_details': 'URL references paper: https://example.org'}],
            'https://example.org', {'title': 'x'})
    outcome = evaluate_item(FakeChecker({'Paper cited by url': note}), _item('Paper cited by url', False))
    assert outcome.error_types == [] and not bm.RULES['strict'](outcome)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def test_wilson_interval_known_values():
    low, high = wilson_interval(0, 10)
    assert low == 0.0 and round(high, 3) == 0.278
    low, high = wilson_interval(8, 10)
    assert (round(low, 3), round(high, 3)) == (0.490, 0.943)
    assert wilson_interval(0, 0) == (None, None)


def test_summary_confusion_matrix_and_breakdowns():
    def outcome(i, fabricated, **kw):
        return BenchmarkOutcome(item_id=str(i), fabricated=fabricated, **kw)

    outcomes = [
        outcome(1, True, unverified=True, group='fabricated_doi'),                       # TP strict+identity
        outcome(2, True, error_types=['author'], verdict='LIKELY', group='swapped'),      # TP all rules
        outcome(3, True, group='near_miss'),                                              # FN all rules
        outcome(4, True, error_types=['year'], group='future_date'),                      # TP strict, FN identity
        outcome(5, False),                                                                # TN
        outcome(6, False, error_types=['year', 'venue'], matched_checker='CrossRef'),     # FP strict
        outcome(7, False, unverified=True),                                               # FP strict+identity
        outcome(8, False, warning_types=['venue']),                                       # TN
    ]
    summary = summarize(outcomes)
    strict, identity, halluc = (summary['rules'][k] for k in ('strict', 'identity', 'hallucination'))
    assert (strict['tp'], strict['fp'], strict['fn'], strict['tn']) == (3, 2, 1, 2)
    assert (identity['tp'], identity['fp'], identity['fn'], identity['tn']) == (2, 1, 2, 3)
    assert (halluc['tp'], halluc['fp'], halluc['fn'], halluc['tn']) == (1, 0, 3, 4)
    assert strict['precision']['value'] == pytest.approx(0.6)
    assert strict['recall']['value'] == pytest.approx(0.75)
    assert strict['false_positive_rate']['value'] == pytest.approx(0.5)
    assert strict['false_positives_by_error_type'] == {'year': 1, 'venue': 1, 'unverified': 1}
    assert strict['false_positives_by_checker'] == {'CrossRef': 1, '(no match)': 1}
    assert identity['flagged_by_group']['future_date'] == {'flagged': 0, 'n': 1}
    assert halluc['precision']['n'] == 1 and halluc['false_positive_rate']['value'] == 0
    text = bm.format_summary(summary)
    assert "Rule 'identity'" in text and 'TP 2   FP 1   FN 2   TN 3' in text


def test_run_benchmark_writes_results_and_resumes(tmp_path):
    items = [_item('First real paper', False), _item('Second fake paper', True), _item('Third flaky paper', True)]
    prefix = str(tmp_path / 'out' / 'run')
    checker = FakeChecker({'Second fake paper': NOT_FOUND, 'Third flaky paper': ALL_FAILED})
    outcomes, summary = run_benchmark(checker, items, output_prefix=prefix)
    assert [o.state for o in outcomes] == [STATE_SCORED, STATE_SCORED, STATE_INDETERMINATE]
    assert summary['rules']['identity']['tp'] == 1 and summary['indeterminate'] == 1
    assert json.load(open(prefix + '.summary.json'))['total'] == 3

    # Second run: finished rows are reused, the indeterminate row is retried.
    retry = FakeChecker({'Third flaky paper': NOT_FOUND})
    outcomes, summary = run_benchmark(retry, items, output_prefix=prefix)
    assert retry.calls == ['Third flaky paper']
    assert summary['indeterminate'] == 0 and summary['rules']['identity']['tp'] == 2
    lines = [json.loads(l) for l in open(prefix + '.results.jsonl')]
    assert sorted(l['item_id'] for l in lines) == sorted(i.item_id for i in items)


def test_run_benchmark_parallel_keeps_input_order(tmp_path):
    items = [_item(f'Paper number {i:02d}', i % 3 == 0) for i in range(24)]
    checker = FakeChecker({i.item_id: NOT_FOUND for i in items if i.fabricated})
    prefix = str(tmp_path / 'par')
    outcomes, summary = run_benchmark(checker, items, output_prefix=prefix, max_workers=6)
    assert [o.item_id for o in outcomes] == [i.item_id for i in items]
    assert summary['rules']['identity']['tp'] == 8 and summary['rules']['identity']['tn'] == 16
    assert len(open(prefix + '.results.jsonl').read().splitlines()) == 24


def test_cli_benchmark_mode(tmp_path, monkeypatch, capsys):
    from refchecker.core import refchecker as cli

    path = tmp_path / 'b.csv'
    path.write_text('title,author,year,label\n'
                    'A perfectly real paper,Ada Lovelace,2020,valid\n'
                    'An invented paper title,Alan Turing,2021,fabricated\n', encoding='utf-8')
    fake = FakeChecker({'An invented paper title': NOT_FOUND})
    monkeypatch.setattr(cli, 'ArxivReferenceChecker', lambda **kwargs: fake)
    monkeypatch.setattr('sys.argv', ['refchecker', '--benchmark', str(path),
                                     '--benchmark-output', str(tmp_path / 'run')])
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert 'TP 1   FP 0   FN 0   TN 1' in out
    assert (tmp_path / 'run.results.jsonl').exists()

    monkeypatch.setattr('sys.argv', ['refchecker', '--benchmark', str(path), '--paper', '1706.03762'])
    assert cli.main() == 1
    monkeypatch.setattr('sys.argv', ['refchecker', '--benchmark', str(tmp_path / 'missing.csv')])
    assert cli.main() == 1


def test_truncated_author_list_is_rendered_as_others():
    item = BenchmarkItem(item_id='t', fabricated=False,
                         fields={'title': 'A Paper', 'author': ['Wenke Huang', 'et al.']})
    assert 'author = {Wenke Huang and others}' in item_to_bibtex(item)
