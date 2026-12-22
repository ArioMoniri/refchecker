"""Extended validation sampler: strata, cells, inclusion probabilities, masking.

Synthetic export rows only.
"""

import csv
import json

import pytest

from refchecker.core import validation as v


def _row(index, *, flagged=False, outcome='verified', errors=(), period='early', spec='doi:10.5555/p'):
    return {
        'input_spec': f'{spec}{index // 10}', 'paper_id': f'p{index // 10}', 'ref_index': index,
        'paper_title': f'Citing paper {index // 10}', 'paper_url': f'https://example.org/p{index // 10}',
        'paper_year': 2019 if period == 'early' else 2024, 'stratum_period': period,
        'raw_text': f'Synthetic reference {index}', 'ref_title': f'Synthetic title {index}',
        'ref_authors': ['A Roe'], 'ref_year': 2010, 'ref_venue': 'J Example Stud', 'ref_doi': '', 'ref_url': '',
        'flagged': flagged, 'flag_basis': 'not_found' if flagged else '', 'outcome': outcome,
        'verdict': outcome, 'error_codes': list(errors), 'reference_type': 'paper', 'extraction_method': 'jats',
    }


def _rows():
    rows = []
    index = 0
    for period in ('early', 'late'):
        for _ in range(10):
            rows.append(_row(index, flagged=True, outcome='not_found', period=period)); index += 1
        for _ in range(8):
            rows.append(_row(index, outcome='indeterminate', period=period)); index += 1
        for _ in range(12):
            rows.append(_row(index, errors=('year',), period=period)); index += 1
        for _ in range(40):
            rows.append(_row(index, period=period)); index += 1
        rows.append(_row(index, outcome='not_checked', period=period)); index += 1
    return rows


def test_default_sampler_is_unchanged():
    items, frame = v.draw_validation_sample(_rows(), 20, seed=4)
    assert frame['population'] == {'flagged': 20, 'unflagged_verified': 104}
    assert frame['sampled'] == {'flagged': 10, 'unflagged_verified': 10}
    assert frame['excluded_indeterminate_or_unchecked'] == 18
    assert {item['validation_stratum'] for item in items} == {'flagged', 'unflagged_verified'}
    again, _ = v.draw_validation_sample(_rows(), 20, seed=4)
    assert [item['ref_index'] for item in again] == [item['ref_index'] for item in items]


def test_strata_are_disjoint_and_follow_membership_order():
    strata = ('flagged', 'indeterminate', 'metadata_discrepancy', 'unflagged_verified')
    assert v.assign_stratum(_row(0, flagged=True, outcome='not_found'), strata) == 'flagged'
    assert v.assign_stratum(_row(0, outcome='indeterminate'), strata) == 'indeterminate'
    assert v.assign_stratum(_row(0, errors=('venue',)), strata) == 'metadata_discrepancy'
    assert v.assign_stratum(_row(0, errors=('venue',)), ('flagged', 'unflagged_verified')) == 'unflagged_verified'
    assert v.assign_stratum(_row(0), strata) == 'unflagged_verified'
    assert v.assign_stratum(_row(0, outcome='not_checked'), strata) is None


def test_explicit_counts_and_equal_shares():
    _items, frame = v.draw_validation_sample(
        _rows(), 0 + 1, seed=1, strata='flagged=6,indeterminate=4,metadata_discrepancy=5,unflagged_verified=5')
    assert frame['sampled'] == {'flagged': 6, 'indeterminate': 4, 'metadata_discrepancy': 5, 'unflagged_verified': 5}
    assert frame['population'] == {'flagged': 20, 'indeterminate': 16, 'metadata_discrepancy': 24,
                                   'unflagged_verified': 80}
    assert frame['excluded_outside_strata'] == 2
    _items, frame = v.draw_validation_sample(_rows(), 40, seed=1,
                                             strata='flagged,indeterminate,metadata_discrepancy,unflagged_verified')
    assert frame['sampled']['flagged'] == 20
    assert sum(frame['sampled'].values()) == 40


def test_a_short_stratum_passes_its_share_on():
    _items, frame = v.draw_validation_sample(_rows(), 60, seed=2, strata='indeterminate,unflagged_verified')
    assert frame['sampled'] == {'indeterminate': 16, 'unflagged_verified': 44}


def test_cells_split_each_stratum_proportionally_with_inclusion_probabilities():
    items, frame = v.draw_validation_sample(_rows(), 20, seed=3, strata='flagged=10,unflagged_verified=10',
                                            by='period')
    cells = frame['cells']
    assert set(cells) == {'flagged|early', 'flagged|late', 'unflagged_verified|early', 'unflagged_verified|late'}
    assert cells['flagged|early']['sampled'] == cells['flagged|late']['sampled'] == 5
    assert cells['flagged|early']['inclusion_probability'] == 0.5
    for item in items:
        cell = cells[item['validation_cell']]
        assert item['inclusion_probability'] == cell['inclusion_probability']
        assert item['stratum_period'] == cell['value']


def test_allocation_never_exceeds_a_group():
    assert v._allocate(10, {'a': 2, 'b': 100}) == {'a': 0, 'b': 10}
    allocation = v._allocate(50, {'a': 3, 'b': 4})
    assert allocation == {'a': 3, 'b': 4}


@pytest.mark.parametrize('value, message', [
    ('flagged,nonsense', "unknown stratum 'nonsense'"),
    ('flagged=x', 'needs a whole number'),
    ('flagged=10,indeterminate', 'give a count for every stratum'),
    ('flagged=-1', 'must not be negative'),
])
def test_bad_strata_are_rejected(value, message):
    with pytest.raises(ValueError, match=message):
        v.parse_strata(value)


def test_masked_sheet_hides_the_citing_paper_and_key_keeps_weights(tmp_path):
    prefix = str(tmp_path / 'audit')
    result = v.write_validation_sample(_rows(), prefix, 10, seed=5, strata='flagged=5,unflagged_verified=5',
                                       by='period', mask_citing_paper=True)
    with open(result['sheet'], encoding='utf-8') as handle:
        sheet = list(csv.DictReader(handle))
    assert all(row['paper_title'] == '' and row['paper_url'] == '' for row in sheet)
    assert all(row['ref_title'] for row in sheet)
    key = json.load(open(result['key']))
    assert key['frame']['citing_paper_masked'] is True
    assert all(item['inclusion_probability'] and item['cell'] for item in key['items'].values())


def _rate(path, sheet_path, label_for):
    with open(sheet_path, encoding='utf-8') as handle:
        rows = list(csv.DictReader(handle))
    with open(path, 'w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(row, rater_label=label_for(row)))


def test_stratified_score_weights_each_cell_by_its_population(tmp_path):
    prefix = str(tmp_path / 'audit')
    result = v.write_validation_sample(_rows(), prefix, 20, seed=6, strata='flagged=10,unflagged_verified=10',
                                       by='period')
    key = json.load(open(result['key']))
    by_index = {item_id: item for item_id, item in key['items'].items()}
    sheet = str(tmp_path / 'rater.csv')
    # Every sampled flagged reference in the late period is fabricated; nothing else.
    _rate(sheet, result['sheet'],
          lambda row: 'fabricated' if by_index[row['sample_id']]['cell'] == 'flagged|late' else 'exists')
    score = v.score_validation(result['key'], [sheet])
    assert score['non_locatable_share_by_cell']['flagged|late']['estimate'] == 1.0
    assert score['non_locatable_share_by_cell']['flagged|early']['estimate'] == 0.0
    estimate = score['population_estimate']
    # 10 late-period flagged references in the population, all fabricated.
    assert estimate['estimated_fabricated_references'] == 10.0
    assert estimate['population_checked'] == 124
    assert estimate['cells_without_decisive_ratings'] == []
    assert score['non_locatable_share_by_stratum']['flagged']['denominator'] == 10


def test_masked_sheet_carries_no_cue_to_period_verdict_or_stratum(tmp_path):
    rows = _rows()
    for row in rows:
        row['paper_doi'] = row['input_spec']
    prefix = str(tmp_path / 'audit')
    result = v.write_validation_sample(rows, prefix, 20, seed=8, strata='flagged=10,unflagged_verified=10',
                                       by='period', mask_citing_paper=True)
    text = open(result['sheet'], encoding='utf-8').read()
    for cue in ('early', 'late', 'flagged', 'unflagged', 'not_found', 'verified', 'doi:10.5555/p', 'Citing paper',
                'example.org/p', '2019', '2024', 'period', '|'):
        assert cue not in text, cue
    with open(result['sheet'], encoding='utf-8') as handle:
        assert list(csv.DictReader(handle).fieldnames) == v.SHEET_COLUMNS
    # Order does not follow stratum or cell.
    key = json.load(open(result['key']))
    cells = [key['items'][sample_id]['cell'] for sample_id in sorted(key['items'])]
    assert cells != sorted(cells)


def test_unsure_ratings_are_bounded(tmp_path):
    prefix = str(tmp_path / 'audit')
    result = v.write_validation_sample(_rows(), prefix, 20, seed=9, strata='flagged=10,unflagged_verified=10')
    key = json.load(open(result['key']))
    flagged_ids = sorted(sample_id for sample_id, item in key['items'].items() if item['stratum'] == 'flagged')
    labels = {sample_id: 'exists' for sample_id in key['items']}
    labels.update({flagged_ids[0]: 'fabricated', flagged_ids[1]: 'fabricated'})
    labels.update({sample_id: 'unsure' for sample_id in flagged_ids[2:6]})
    sheet = str(tmp_path / 'rater.csv')
    _rate(sheet, result['sheet'], lambda row: labels[row['sample_id']])
    score = v.score_validation(result['key'], [sheet])
    flagged = score['non_locatable_share_by_stratum']['flagged']
    assert (flagged['numerator'], flagged['denominator'], flagged['unsure']) == (2, 6, 4)
    assert flagged['share_if_unsure_exist'] == 0.2 and flagged['share_if_unsure_non_locatable'] == 0.6
    estimate = score['population_estimate']
    # 20 flagged in the population; nothing unflagged was rated non-locatable.
    assert estimate['estimated_non_locatable_references'] == round(20 * 2 / 6, 2)
    assert estimate['bounds']['unsure_as_existing'] == 4.0
    assert estimate['bounds']['unsure_as_non_locatable'] == 12.0
    assert 'missing at random' in estimate['unsure_handling']
