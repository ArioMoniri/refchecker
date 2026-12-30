"""Manual-validation workflow: blinded sample, scoring, CLI argument rules."""

import csv
import json
from types import SimpleNamespace

import pytest

from refchecker.core import research_cli, validation
from refchecker.core.research_export import ResearchExport
from refchecker.core.validation import (
    cohen_kappa,
    draw_validation_sample,
    fleiss_kappa,
    normalize_label,
    score_validation,
    wilson_interval,
    write_validation_sample,
)


def _rows():
    rows = []
    for i in range(40):
        flagged = i < 10
        outcome = 'not_found' if flagged else ('verified' if i < 34 else 'indeterminate')
        rows.append({
            'input_spec': f'paper{i % 4}', 'paper_id': f'paper{i % 4}', 'ref_index': i, 'paper_title': 'P',
            'ref_title': f'Title {i}', 'ref_authors': ['A One', 'B Two'], 'ref_year': 2020, 'raw_text': f'raw {i}',
            'flagged': flagged, 'flag_basis': 'not_found' if flagged else '', 'outcome': outcome,
            'verdict': outcome, 'reference_type': 'paper', 'extraction_method': 'pmc_jats',
            'hallucination_verdict': 'LIKELY' if flagged else '',
        })
    return rows


def test_wilson_interval_matches_reference_values():
    assert wilson_interval(0, 0) == (None, None)
    low, high = wilson_interval(8, 10)
    assert (round(low, 3), round(high, 3)) == (0.490, 0.943)
    low, high = wilson_interval(0, 20)
    assert low == 0.0 and round(high, 3) == 0.161
    assert wilson_interval(20, 20)[1] == 1.0


def test_cohen_kappa():
    a = ['exists'] * 20 + ['fabricated'] * 5 + ['exists'] * 10 + ['fabricated'] * 15
    b = ['exists'] * 20 + ['exists'] * 5 + ['fabricated'] * 10 + ['fabricated'] * 15
    assert cohen_kappa(a, b) == pytest.approx(0.4, abs=1e-6)
    assert cohen_kappa(['exists'] * 3, ['exists'] * 3) == 1.0
    assert cohen_kappa([], []) is None
    with pytest.raises(ValueError):
        cohen_kappa(['exists'], [])


def test_fleiss_kappa():
    perfect = [['exists'] * 3, ['fabricated'] * 3, ['exists'] * 3]
    assert fleiss_kappa(perfect) == 1.0
    # Two raters: Fleiss reduces to Scott's pi. 4 items, one disagreement.
    ratings = [['exists', 'exists'], ['exists', 'exists'], ['fabricated', 'fabricated'], ['exists', 'fabricated']]
    expected = (0.75 - (0.625 ** 2 + 0.375 ** 2)) / (1 - (0.625 ** 2 + 0.375 ** 2))
    assert fleiss_kappa(ratings) == pytest.approx(expected, abs=1e-6)
    assert fleiss_kappa([]) is None
    with pytest.raises(ValueError):
        fleiss_kappa([['exists', 'exists'], ['exists']])


def test_normalize_label():
    assert normalize_label(' Fake ') == 'fabricated' and normalize_label('REAL') == 'exists'
    assert normalize_label('?') == 'unsure' and normalize_label('') is None
    with pytest.raises(ValueError):
        normalize_label('maybe')


def test_sample_is_seeded_stratified_and_excludes_uncheckable_rows():
    items, frame = draw_validation_sample(_rows(), 12, seed=5)
    again, _ = draw_validation_sample(_rows(), 12, seed=5)
    assert [item['ref_index'] for item in items] == [item['ref_index'] for item in again]
    assert frame['population'] == {'flagged': 10, 'unflagged_verified': 24}
    assert frame['sampled'] == {'flagged': 6, 'unflagged_verified': 6}
    assert frame['excluded_indeterminate_or_unchecked'] == 6
    assert all(item['outcome'] != 'indeterminate' for item in items)
    assert [item['sample_id'] for item in items] == [f'S{i:05d}' for i in range(1, 13)]
    other, _ = draw_validation_sample(_rows(), 12, seed=6)
    assert [item['ref_index'] for item in other] != [item['ref_index'] for item in items]


def test_sample_fills_from_the_other_stratum_when_one_is_small():
    _items, frame = draw_validation_sample(_rows(), 30, seed=1, flagged_fraction=0.9)
    assert frame['sampled'] == {'flagged': 10, 'unflagged_verified': 20}
    _items, frame = draw_validation_sample(_rows(), 30, seed=1, flagged_fraction=0.0)
    assert frame['sampled'] == {'flagged': 6, 'unflagged_verified': 24}
    with pytest.raises(ValueError):
        draw_validation_sample(_rows(), 0)
    with pytest.raises(ValueError):
        draw_validation_sample(_rows(), 5, flagged_fraction=1.5)


def _sheet_rows(path):
    with open(path, newline='', encoding='utf-8') as handle:
        return list(csv.DictReader(handle))


def _fill(sheet_path, out_path, labeller):
    rows = _sheet_rows(sheet_path)
    for row in rows:
        row['rater_label'] = labeller(row['sample_id'])
    with open(out_path, 'w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return str(out_path)


def test_sheet_is_blinded_and_key_holds_the_tool_verdict(tmp_path):
    result = write_validation_sample(_rows(), str(tmp_path / 'audit'), 12, seed=5)
    rows = _sheet_rows(result['sheet'])
    assert len(rows) == 12 and list(rows[0].keys()) == validation.SHEET_COLUMNS
    blinded = open(result['sheet'], encoding='utf-8').read().lower()
    for leak in ('flagged', 'not_found', 'likely', 'verdict', 'outcome', 'hallucination'):
        assert leak not in blinded
    assert rows[0]['ref_authors'] == 'A One; B Two' and rows[0]['rater_label'] == ''
    key = json.load(open(result['key']))
    assert set(key['items']) == {row['sample_id'] for row in rows}
    assert sum(1 for item in key['items'].values() if item['stratum'] == 'flagged') == 6


def test_scoring_with_two_raters(tmp_path):
    result = write_validation_sample(_rows(), str(tmp_path / 'audit'), 12, seed=5)
    key = json.load(open(result['key']))['items']
    flagged = sorted(sample_id for sample_id, item in key.items() if item['stratum'] == 'flagged')
    unflagged = sorted(sample_id for sample_id, item in key.items() if item['stratum'] != 'flagged')

    def rater_one(sample_id):
        if sample_id in flagged:
            return 'exists' if sample_id == flagged[0] else 'fabricated'  # 5 of 6 true positives
        return 'fake' if sample_id == unflagged[0] else 'real'            # 1 of 6 missed

    def rater_two(sample_id):
        if sample_id == flagged[1]:
            return 'exists'  # disagreement -> tie -> unsure
        return rater_one(sample_id)

    one = _fill(result['sheet'], tmp_path / 'r1.csv', rater_one)
    two = _fill(result['sheet'], tmp_path / 'r2.csv', rater_two)

    single = score_validation(result['key'], [one])
    assert single['flag_precision']['numerator'] == 5 and single['flag_precision']['denominator'] == 6
    assert single['false_omission_rate_unflagged']['numerator'] == 1
    assert single['agreement'] == {'raters': 1}
    estimate = single['population_estimate']
    assert estimate['population_checked'] == 34
    assert estimate['estimated_fabricated_references'] == pytest.approx(10 * 5 / 6 + 24 * 1 / 6, abs=0.01)

    both = score_validation(result['key'], [one, two])
    assert both['unsure'] == {'flagged': 1, 'unflagged_verified': 0}
    assert both['flag_precision']['numerator'] == 4 and both['flag_precision']['denominator'] == 5
    assert both['flag_precision']['wilson_95_low'] < 0.8 < both['flag_precision']['wilson_95_high']
    assert both['agreement']['items_rated_by_all'] == 12
    assert both['agreement']['percent_agreement'] == pytest.approx(11 / 12, abs=1e-6)
    assert 0 < both['agreement']['cohen_kappa'] < 1 and 0 < both['agreement']['fleiss_kappa'] < 1
    assert both['flag_precision_by_basis']['not_found']['denominator'] == 5
    assert both['flag_precision_by_extraction_method']['pmc_jats']['denominator'] == 5
    lines = validation.format_score(both)
    assert any('Flag precision' in line and '4/5' in line for line in lines)
    assert any('Cohen kappa' in line for line in lines)


def test_scoring_rejects_bad_sheets(tmp_path):
    result = write_validation_sample(_rows(), str(tmp_path / 'audit'), 4, seed=1)
    bad_label = _fill(result['sheet'], tmp_path / 'bad.csv', lambda _id: 'perhaps')
    with pytest.raises(ValueError, match='line 2'):
        score_validation(result['key'], [bad_label])
    foreign = tmp_path / 'foreign.csv'
    foreign.write_text('sample_id,rater_label\nS99999,exists\n')
    with pytest.raises(ValueError, match='missing from the key'):
        score_validation(result['key'], [str(foreign)])
    no_columns = tmp_path / 'cols.csv'
    no_columns.write_text('id,label\n1,exists\n')
    with pytest.raises(ValueError, match='expected columns'):
        score_validation(result['key'], [str(no_columns)])
    with pytest.raises(ValueError):
        score_validation(result['key'], [])


# ---------------------------------------------------------------------------
# CLI glue
# ---------------------------------------------------------------------------

def _args(**overrides):
    values = dict(
        no_llm=False, llm_provider=None, hallucination_provider=None, structured_sources=None, sample=None,
        sample_stratify_by=None, paper_list=None, paper=None, openreview=None, validation_sample=None,
        validation_flagged_fraction=0.5, validation_score=None, research_export=None, retry_failed=False,
        not_found_min_sources=0, seed=0, update_databases=False,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize('overrides, fragment', [
    ({'no_llm': True, 'llm_provider': 'openai'}, '--no-llm cannot be combined'),
    ({'structured_sources': 'scopus'}, 'Unknown structured source'),
    ({'sample': 5}, '--sample requires --paper-list'),
    ({'sample': 0, 'paper_list': 'l.txt'}, 'positive integer'),
    ({'sample_stratify_by': 'venue'}, 'requires --sample'),
    ({'validation_sample': 10}, 'requires --research-export'),
    ({'retry_failed': True}, 'requires --research-export'),
    ({'not_found_min_sources': -1}, '>= 0'),
    ({'validation_score': ['key.json']}, 'at least one completed rater sheet'),
])
def test_validate_research_args_rejects(overrides, fragment):
    assert fragment in research_cli.validate_research_args(_args(**overrides))


def test_validate_research_args_accepts_consistent_options():
    assert research_cli.validate_research_args(_args()) is None
    assert research_cli.validate_research_args(_args(
        no_llm=True, paper_list='l.csv', sample=5, sample_stratify_by='venue', research_export='out/a',
        validation_sample=20, retry_failed=True, structured_sources='jats,crossref', not_found_min_sources=3,
    )) is None


def test_prepare_inputs_samples_expands_and_carries_strata(tmp_path, capsys):
    listing = tmp_path / 'list.csv'
    listing.write_text('id,venue,year\n' + ''.join(f'10.1000/p{i},{"A" if i % 2 else "B"},2025\n' for i in range(10)))
    specs, strata = research_cli.prepare_research_inputs(
        _args(paper_list=str(listing), sample=4, seed=2, sample_stratify_by='venue'))
    assert len(specs) == 4 and all(spec.startswith('doi:10.1000/p') for spec in specs)
    assert sorted(meta['venue'] for meta in strata.values()) == ['A', 'A', 'B', 'B']
    assert 'Sampled 4 of 10 papers (seed=2, stratified by venue)' in capsys.readouterr().out
    again, _ = research_cli.prepare_research_inputs(
        _args(paper_list=str(listing), sample=4, seed=2, sample_stratify_by='venue'))
    assert again == specs


def test_build_research_run_only_for_bulk_inputs(tmp_path):
    assert research_cli.build_research_run(_args(), None, None, None) is None
    run = research_cli.build_research_run(
        _args(research_export=str(tmp_path / 'a'), no_llm=True, not_found_min_sources=2, seed=9, structured_sources='all'),
        ['doi:10.1/x'], {'doi:10.1/x': {'venue': 'V'}}, {'disabled': True},
    )
    assert run.export is not None and run.no_llm and run.min_negative_sources == 2 and run.seed == 9
    assert run.structured_sources == (
        'pmc_jats', 'crossref_deposited', 'pubmed_reference_list', 'openalex_referenced_works')
    assert run.strata == {'doi:10.1/x': {'venue': 'V'}} and run.progress_stream is not None
    quiet = research_cli.build_research_run(_args(), ['doi:10.1/x'], None, None)
    assert quiet.export is None and quiet.progress_stream is not None


def test_validation_only_modes(tmp_path, capsys):
    assert research_cli.run_validation_only(_args()) is None
    prefix = str(tmp_path / 'audit')
    # no rows yet -> error
    assert research_cli.run_validation_only(_args(research_export=prefix, validation_sample=5)) == 1
    export = ResearchExport(prefix)
    rows = _rows()
    export.write_paper({'input_spec': 'paper0', 'status': 'ok'}, [row for row in rows if row['input_spec'] == 'paper0'])
    assert research_cli.run_validation_only(_args(research_export=prefix, validation_sample=4, seed=3)) == 0
    # with a paper input the sample is drawn after the run instead
    assert research_cli.run_validation_only(_args(research_export=prefix, validation_sample=4, paper='x.pdf')) is None

    sheet = _fill(prefix + '.validation_sheet.csv', tmp_path / 'r1.csv', lambda _id: 'exists')
    capsys.readouterr()
    code = research_cli.run_validation_only(_args(validation_score=[prefix + '.validation_key.json', sheet]))
    assert code == 0 and 'VALIDATION RESULT' in capsys.readouterr().out
    stored = json.load(open(prefix + '.validation_result.json'))
    assert stored['flag_precision']['numerator'] == 0
    assert research_cli.run_validation_only(_args(validation_score=[str(tmp_path / 'nope.json'), sheet])) == 1


def test_finish_research_run_exit_codes(tmp_path):
    run = research_cli.build_research_run(_args(research_export=str(tmp_path / 'a')), ['x'], None, None)
    run.complete_paper(0, {'input_spec': 'x', 'status': 'failed', 'failure_reason': 'bad id'})
    assert research_cli.finish_research_run(_args(research_export=str(tmp_path / 'a')), run) == 3  # no paper ok
    run.complete_paper(1, {'input_spec': 'y', 'status': 'ok'})  # ok without rows -> extraction_failed
    run.export.write_paper({'input_spec': 'z', 'status': 'ok'}, [{'input_spec': 'z', 'ref_index': 1}])
    assert research_cli.finish_research_run(_args(research_export=str(tmp_path / 'a')), run) == 2  # some ok
    quiet = research_cli.build_research_run(_args(), ['x'], None, None)
    assert research_cli.finish_research_run(_args(), quiet) is None
    quiet.papers_failed = 1
    # without an export the caller applies the shared rule to the checker's records
    assert research_cli.finish_research_run(_args(), quiet) is None
