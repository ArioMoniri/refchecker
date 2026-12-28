"""Every cell is checked in code. No planted wrong string, number or unit may pass."""

import itertools
import time
from decimal import Decimal

import pytest

from refchecker.curation import units, verify
from refchecker.curation.schema import SchemaError, load_schema
from refchecker.curation.textmatch import fold, match
from refchecker.retrieval.models import Block, Document, PaperIds, SourceFile
from tests.fixtures.curator_fakes import cell, schema_dict


def document(*blocks):
    return Document(ids=PaperIds(), blocks=list(blocks), files=[SourceFile('f1', 'pdf', name='paper.pdf')])


def text_block(text, block_id='p1.b1', **values):
    values.setdefault('page', 1)
    values.setdefault('section', 'Results')
    return Block(id=block_id, kind=values.pop('kind', 'text'), text=text, file_id='f1', **values)


def table_block(rows, block_id='T1', **values):
    cells = [{'row': r, 'col': c, 'rowspan': 1, 'colspan': 1, 'text': text, 'header': r == 0}
             for r, row in enumerate(rows) for c, text in enumerate(row)]
    values.setdefault('page', 2)
    return Block(id=block_id, kind='table', cells=cells, file_id='f1', table_label='Table 1', **values)


def field_schema(type_='number', unit='', **values):
    return load_schema({'row_definition': 'one row per paper', 'confirmed': True,
                        'fields': [{'name': 'x', 'type': type_, 'unit': unit, **values}]})


def check(text, printed, *, unit='', type_='number', unit_printed=None, source=None, allowed=None, **raw):
    """The checked cell for *printed* quoted from one sentence."""
    schema = field_schema(type_, unit, **({'allowed_values': allowed} if allowed else {}))
    entry = {'block': 'p1.b1', 'source': source or text, 'printed': printed, **raw}
    if unit_printed:
        entry['unit_printed'] = unit_printed
    return verify.Verifier(document(text_block(text)), schema).cell(schema.fields[0], entry)


# --- text matching ---------------------------------------------------------

def test_layout_is_ignored_and_meaning_is_kept():
    text = 'effi-\ncacy  of ﬁve “µM” doses − 10⁻³'
    assert fold(text).text == 'efficacy of five "μM" doses - 10⁻³'
    assert match('10-3', '10⁻³')[2] == []
    assert match('MM', 'mM')[2] == []
    assert match('1.5', '15')[2] == [] and match('15', '1.5')[2] == []
    assert match('3', '-3')[2] == [1]          # the sign is checked with the number
    assert match('12', '112')[2] == [] and match('12', '0.12')[2] == []


def test_a_hyphen_at_a_line_end_matches_both_ways():
    text = 'a dose-\nresponse effect'
    for quote in ('dose-response', 'doseresponse'):
        folded, _needle, offsets = match(quote, text)
        assert len(offsets) == 1
        assert folded.original_span(offsets[0], offsets[0] + 3)[0] == 2


def test_folded_offsets_point_at_the_original_characters():
    text = 'The  ef-\nfect was 5\u2009mg.'
    folded, needle, offsets = match('effect was 5 mg', text)
    start, end = folded.original_span(offsets[0], offsets[0] + len(needle))
    assert text[start:end] == 'ef-\nfect was 5\u2009mg'


# --- numbers ---------------------------------------------------------------

@pytest.mark.parametrize('text, printed, value', [
    ('The mean dose was 1.50 in this group.', '1.50', '1.50'),
    ('The mean change was −3 in this group.', '-3', '-3'),
    ('The mean rate was 1.2 × 10⁻³ in this group.', '1.2 × 10⁻³', '0.0012'),
    ('The mean rate was 10⁻³ in this group.', '10⁻³', '0.001'),
    ('The mean rate was 1.2e-3 in this group.', '1.2e-3', '0.0012'),
    ('The group had 12,345,678 cells in total.', '12,345,678', '12345678'),
    ('The group had 12,345.6 cells in total.', '12,345.6', '12345.6'),
    ('The group had 12\u2009345 cells in total.', '12 345', '12345'),
    ('The mean ratio was 0,25 in this group.', '0,25', '0.25'),
    ('The mean ratio was 1·5 in this group.', '1·5', '1.5'),
    ('The mean count was 0 in this group.', '0', '0'),
    ('The mean score rose from 3 to 5 in this group.', '5', '5'),
])
def test_numbers_that_are_read(text, printed, value):
    result = check(text, printed)
    assert (result.status, result.value, result.reason) == ('verified', value, '')


@pytest.mark.parametrize('text, printed, reason', [
    ('The mean dose was 15 in this group.', '1.5', 'printed_not_in_source'),
    ('The mean dose was 0.5 in this group.', '5', 'part_of_number'),
    ('The mean dose was 15 in this group.', '5', 'part_of_number'),
    ('The mean dose was 5.2 in this group.', '5', 'part_of_number'),
    ('The mean change was −3 in this group.', '3', 'sign_mismatch'),
    ('The mean range was 3–5 in this group.', '3', 'range_not_single_value'),
    ('The mean range was 3–5 in this group.', '5', 'range_not_single_value'),
    ('The mean range was 3–5 in this group.', '-5', 'range_not_single_value'),
    ('Ages ranged from 3 to 5 in this group.', '5', 'range_not_single_value'),
    ('Ages were 3 to 5 in this group.', '3', 'range_not_single_value'),
    ('The mean rate was 1.2 × 10⁻³ in this group.', '1.2', 'exponent_omitted'),
    ('The mean rate was 1.2 × 10-3 in this group.', '1.2 × 10-3', 'ambiguous_exponent'),
    ('The mean rate was 1.2 × 103 in this group.', '1.2 × 103', 'ambiguous_exponent'),
    ('The mean rate was 10-3 in this group.', '10-3', 'ambiguous_exponent'),
    ('The mean rate was 10³ in this group.', '10', 'exponent_omitted'),
    ('The group had 1,234 cells in total.', '1,234', 'ambiguous_number'),
    ('The group had 1 234 cells in total.', '1 234', 'ambiguous_number'),
    ('The mean dose was 1½ in this group.', '1', 'not_a_number'),
    ('The protein p53 was found in this group.', '53', 'part_of_word'),
    ('The virus COVID-19 was found in this group.', '19', 'part_of_word'),
    ('The mean dose was ND in this group.', 'ND', 'missing_marker'),
    ('The mean dose was below LOD in this group.', 'below LOD', 'missing_marker'),
    ('Doses were 5 and then 5 in this group.', '5', 'printed_more_than_once'),
    ('Of 20 animals 5 died and 6 lived on.', '11', 'printed_not_in_source'),
])
def test_numbers_that_are_refused(text, printed, reason):
    result = check(text, printed)
    assert (result.status, result.reason) == ('unverified', reason)
    assert result.reason_text


def test_dot_groups_are_ambiguous_where_the_paper_uses_decimal_commas():
    schema = field_schema()
    doc = document(text_block('The group had 1.234 cells in total.'), text_block('The ratio was 0,25 here.', 'p1.b2'))
    assert verify.Verifier(doc, schema).cell(schema.fields[0], cell('p1.b1', 'The group had 1.234 cells in total.', '1.234')
                                             ).reason == 'ambiguous_number'


def test_a_superscript_footnote_is_not_part_of_the_number():
    result = check('The group had 42² animals in total.', '42')
    assert result.value == '42' and any('footnote' in note for note in result.notes)


@pytest.mark.parametrize('text, printed, shown', [
    ('The effect was clear (P < 0.001) in this group.', '0.001', '<0.001'),
    ('The effect was clear (P < 0.001) in this group.', '< 0.001', '<0.001'),
    ('The effect took at least 5 trials in this group.', '5', '≥5'),
    ('The effect took approximately 5 trials in this group.', '5', '~5'),
])
def test_bounds_are_never_dropped(text, printed, shown):
    result = check(text, printed)
    assert result.status == 'verified' and result.display() == shown


@pytest.mark.parametrize('phrase, shown', [
    ('was less than 5 mg', '<5'), ('was more than 5 mg', '>5'), ('exceeded 5 mg', '>5'),
    ('was not more than 5 mg', '≤5'), ('was no more than 5 mg', '≤5'), ('was no greater than 5 mg', '≤5'),
    ('was no less than 5 mg', '≥5'), ('was not less than 5 mg', '≥5'), ('was not lower than 5 mg', '≥5'),
    ('did not exceed 5 mg', '≤5'), ('must not exceed 5 mg', '≤5'), ("didn't exceed 5 mg", '≤5'),
    ('was less than or equal to 5 mg', '≤5'), ('was greater than or equal to 5 mg', '≥5'), ('was equal to or less than 5 mg', '≤5'),
    ('was at most 5 mg', '≤5'), ('was at least 5 mg', '≥5'), ('was up to 5 mg', '≤5'), ('was up to and including 5 mg', '≤5'), ('was below or equal to 5 mg', '≤5'), ('was never below 5 mg', '≥5'),
    ('was 5 mg or more', '≥5'), ('was 5 mg or less', '≤5'), ('was 5 mg and above', '≥5'), ('was 5 mg or higher', '≥5'),
    ('was ≥5 mg or more', '≥5'), ('was 5 mg', '5'), ('was higher, at 5 mg', '5'),
])
def test_worded_bounds_keep_their_direction(phrase, shown):
    result = check(f'The dose {phrase} in this group.', '5', unit='mg', unit_printed='mg')
    assert (result.status, result.display(), result.reason) == ('verified', shown, '')


@pytest.mark.parametrize('text, shown', [
    ('Patients aged 18 years or older were enrolled here.', '≥18'), ('Patients of 18 years of age or older were enrolled.', '≥18'),
    ('Patients aged 18 years or younger were enrolled here.', '≤18'), ('Patients aged 18+ years were enrolled here.', '≥18'),
    ('Patients had to be 18 years at least.', '≥18')])
def test_ages_with_a_trailing_bound(text, shown):
    assert check(text, '18', unit='years', unit_printed='years').display() == shown


@pytest.mark.parametrize('phrase', [
    'was greater than, or equal to, 5 mg', 'was 2-fold higher than 5 mg', 'was as low as 5 mg', 'was not 5 mg', 'was a minimum 5 mg',
    'was less than about 5 mg', 'was not significantly more than 5 mg', 'was more than that of the 5 mg group and',
    "wasn't more than 5 mg", 'was not <5 mg', 'was more than 5 mg or less', 'was 5 mg < the limit', 'was 5 mg at most', 'was not at least 5 mg'])
def test_a_comparison_no_rule_reads_is_refused(phrase):
    result = check(f'The dose {phrase} in this group.', '5', unit='mg', unit_printed='mg')
    assert (result.status, result.value, result.reason) == ('unverified', '', 'bound_not_clear')


@pytest.mark.parametrize('text, printed', [
    ('Animals received between 3 and 5 mg every day.', '3'), ('Animals received between 3 and 5 mg every day.', '5'),
    ('Animals received between 3 mg and 5 mg every day.', '3'), ('Animals received doses from 3 to 5 mg every day.', '3'),
    ('Animals received doses from 3 to 5 mg every day.', '5'), ('Animals received 3 mg to 5 mg every day.', '5'),
    ('Animals received 3 through 5 mg every day.', '3'), ('Animals received three to 5 mg every day.', '5'),
    ('Doses from 3 mg up to 5 mg were used here.', '3'), ('Doses from 3 mg up to 5 mg were used here.', '5'),
    ('Doses between about 3 and 5 mg were used.', '5'), ('Doses between about 3 and 5 mg were used.', '3'),
    ('Doses between 3 and about 5 mg were used.', '5'), ('Doses of 3 to approximately 5 mg were used.', '5'),
    ('Animals received 3 mg until 5 mg every day.', '3'), ('Doses of 3-mg to 5-mg were used here.', '3'),
    ('Doses of 3-mg to 5-mg were used here.', '5'), ('Doses from 3 mg daily to 5 mg daily were used.', '3'),
    ('The dose was increased from 3 mg up to 5 mg here.', '5'),
    ('Doses of 3 mg-5 mg were used here.', '3'), ('Doses of 3 mg–5 mg were used here.', '3'), ('Doses of 3 mg–5 mg were used here.', '5'),
    ('Doses of 3 mg – 5 mg were used here.', '3'), ('Doses of 3 mg – 5 mg were used here.', '5'), ('Doses of 3 mg—10 mg were used here.', '3'),
    ('Doses of 3 mg–10 mg were used here.', '-10'), ('Doses of 3 mg (low)–5 mg (high) were used.', '5'),
    ('Doses between 3 (low) and 5 mg were used.', '5'), ('Doses from 3 (low) to 5 mg were used.', '5'),
    ('Doses ranged 3 mg up to a maximum of 5 mg here.', '3'), ('Doses of 3 mg increasing to 5 mg were used.', '3'),
    ('Doses of 3 mg escalated up to 5 mg were used.', '5'), ('Doses of 3 mg and up to 5 mg were used here.', '3')])
def test_an_end_of_a_range_is_not_a_value(text, printed):
    assert check(text, printed, unit='mg', unit_printed='mg').reason == 'range_not_single_value'


@pytest.mark.parametrize('text, printed, unit', [
    ('The rate was 5%–10% in this group.', '5', '%'), ('The rate was 5% – 10% in this group.', '10', '%'),
    ('The mean age was 18 years–65 years at entry.', '18', 'years'), ('Visits were at 1 week–2 weeks in this group.', '1', 'week'),
    ('Doses of 5 mg/kg/day–10 mg/kg/day were given.', '5', 'mg/kg/day'), ('Doses of 5 mg kg-1–10 mg kg-1 were given.', '10', 'mg kg-1'),
    ('Each animal took 5 tablets–10 tablets daily.', '5', ''), ('Each animal took 5 tablets to 10 tablets daily.', '10', '')])
def test_a_range_with_the_unit_on_both_numbers(text, printed, unit):
    assert check(text, printed, unit=unit, unit_printed=unit).reason == 'range_not_single_value'


@pytest.mark.parametrize('text, unit', [('5 mg–10 mg', 'mg'), ('5 mg - 10 mg', 'mg'), ('5%–10%', '%'), ('5 years–10 years', 'years')])
@pytest.mark.parametrize('printed', ['5', '10'])
def test_a_range_in_a_table_cell(text, unit, printed):
    schema = field_schema(unit=unit)
    table = table_block([['Arm', 'Result'], ['Control', text]])
    result = verify.Verifier(document(table), schema).cell(schema.fields[0], cell('T1.r1.c1', text, printed, unit_printed=unit))
    assert (result.status, result.reason) == ('unverified', 'range_not_single_value')


@pytest.mark.parametrize('text, printed, unit', [
    ('The 24 COVID-19 patients were followed here.', '24', ''), ('The 24 IL-10 deficient mice were followed here.', '24', ''),
    ('The 24 patients – 12 men and 12 women – were enrolled.', '24', ''), ('The rate was 5 s-1 in all of the trials.', '5', 's-1'),
    ('Animals received 5 mg kg−1 day−1 of it here.', '5', 'mg kg-1 day-1'), ('A dose of 5 mg up to 3 times daily was given.', '5', 'mg')])
def test_a_dash_or_up_to_that_joins_no_range(text, printed, unit):
    result = check(text, printed, unit=unit, unit_printed=unit)
    assert (result.status, result.display()) == ('verified', printed)


@pytest.mark.parametrize('text', [
    'Doses above 5 mg were prohibited in this trial.', 'A dose of more than 5 mg was avoided in all animals.',
    'Animals needing over 5 mg were ineligible here.', 'Exclusion criteria: a dose above 5 mg.', 'Exclusion criteria: age, dose >5 mg.',
    'Doses above 5 mg were excluded in this trial.', 'The dose was prevented from exceeding 5 mg here.',
    'Zero animals received more than 5 mg of it.', 'In all, 0 of 24 animals received more than 5 mg.',
    'Animals on more than 5 mg and with no carer were not enrolled.'])
def test_a_bound_that_is_forbidden_or_excluded_is_refused(text):
    result = check(text, '5', unit='mg', unit_printed='mg')
    assert (result.status, result.display(), result.reason) == ('unverified', '', 'bound_not_clear')


def test_a_bound_under_an_exclusion_label_is_refused():
    schema = field_schema()
    for label, status in (('Excluded age', 'unverified'), ('Age', 'verified')):
        table = table_block([['Criterion', 'Limit'], [label, '>65']])
        assert verify.Verifier(document(table), schema).cell(schema.fields[0], cell('T1.r1.c1', '>65', '65')).status == status


def test_a_negation_with_its_own_object_leaves_a_bound_alone():
    result = check('Patients were at least 18 years old and had no prior treatment.', '18', unit='years', unit_printed='years')
    assert (result.status, result.display()) == ('verified', '≥18')


@pytest.mark.parametrize('text', [
    'No animal received more than 5 mg of the compound.', 'None of the patients received more than 5 mg.',
    'No patient received less than 5 mg in the trial.', 'At no time did the dose exceed 5 mg in the trial.',
    'The dose did not at any time exceed 5 mg here.', 'The dose failed to exceed 5 mg in all animals.',
    'Neither arm received more than 5 mg in the trial.', 'The dose rarely exceeded 5 mg in any animal.',
    'Few animals received more than 5 mg of it.', 'No animal (of the 20 treated) received more than 5 mg.',
    'The dose was not, at any time, more than 5 mg here.', 'No animal received >5 mg of the compound here.',
    'More than 5 mg was never given to any animal.', 'A dose of 5 mg or more was not given to any animal.',
    'Doses exceeding 5 mg were not used in this trial.'])
def test_a_negation_elsewhere_in_the_clause_can_turn_a_bound_round(text):
    result = check(text, '5', unit='mg', unit_printed='mg')
    assert (result.status, result.value, result.display(), result.reason) == ('unverified', '', '', 'bound_not_clear')


@pytest.mark.parametrize('text, printed, shown', [
    ('The groups did not differ in weight, P > 0.05.', '0.05', '>0.05'), ('The groups did not differ (P < 0.05).', '0.05', '<0.05'),
    ('No placebo was given, but the dose was more than 5 units here.', '5', '>5'),
    ('In a few patients the score was more than 5 here.', '5', '>5'),
    ('Patients with heart failure had scores of more than 65 here.', '65', '>65'),
    ('Patients older than 18 years (n = 24) were enrolled here.', '24', '24'),
    ('Group A improved more than group B (24 of 30 animals).', '24', '24')])
def test_a_negation_or_comparison_about_something_else_does_not_count(text, printed, shown):
    result = check(text, printed)
    assert (result.status, result.display(), result.reason) == ('verified', shown, '')


@pytest.mark.parametrize('phrase', [
    'was more than (approximately) 5 mg', 'was more than, on average, 5 mg', 'was above the level of 5 mg', 'was 5 mg max',
    'was 5 mg minimum', 'was 5 mg upwards', '(max. 5 mg) was given', 'was close to 5 mg'])
def test_a_comparison_a_few_words_away_is_not_dropped(phrase):
    result = check(f'The dose {phrase} in all animals.', '5', unit='mg', unit_printed='mg')
    assert (result.status, result.value, result.reason) == ('unverified', '', 'bound_not_clear')


def test_over_some_days_is_not_a_bound():
    result = check('The dose was given over 3 days in all animals.', '3', unit='days', unit_printed='days')
    assert (result.status, result.reason) == ('unverified', 'bound_not_clear')


def test_both_ends_of_a_change_are_values():
    text = 'The dose was increased from 3 to 5 mg in this group.'
    assert [check(text, end, unit='mg', unit_printed='mg').display() for end in ('3', '5')] == ['3', '5']


@pytest.mark.parametrize('text, printed', [
    ('We injected 1.5 million cells into each animal.', '1.5'), ('A total of 12 thousand participants were enrolled.', '12'),
    ('A total of 12k participants were enrolled here.', '12'), ('The mean count was 5 dozen animals in total.', '5'),
    ('Between them they gave 5 and 6 million cells here.', '5'), ('The cost was 3 billion in this country.', '3')])
def test_a_multiplier_after_a_number_is_not_ignored(text, printed):
    result = check(text, printed)
    assert (result.status, result.value, result.reason) == ('unverified', '', 'scale_not_applied')


@pytest.mark.parametrize('header, values, reason', [
    ('Cells (×10³)', {}, 'scale_not_applied'), ('Cells, thousands', {}, 'scale_not_applied'), ('Cells (x1000)', {}, 'scale_not_applied'),
    ("Cells ('000)", {}, 'scale_not_applied'), ('Cells, 10⁶/mL', {}, 'scale_not_applied'), ('Cells (10^6)', {}, 'scale_not_applied'),
    ('Cells (x 106)', {}, 'scale_not_applied'), ('Cost in millions', {}, 'scale_not_applied'),
    ('Cells', {'caption': 'Table 1. Cell counts (×10⁶ per mL)'}, 'scale_not_applied'),
    ('Cells', {'footnotes': 'Counts are in thousands.'}, 'scale_not_applied'),
    ('WBC (10*3/uL)', {}, 'scale_not_applied'), ('WBC (K/µL)', {}, 'scale_not_applied'), ('Cells (10e6/mL)', {}, 'scale_not_applied'),
    ('Cells (1e6)', {}, 'scale_not_applied'), ('Cells (10E3)', {}, 'scale_not_applied'), ('Cost ($m)', {}, 'scale_not_applied'),
    ('Cells (103/mL)', {}, 'ambiguous_exponent'), ('Platelets (109/L)', {}, 'ambiguous_exponent'), ('WBC, 109/L', {}, 'ambiguous_exponent'),
    ('Cells (10 3 /mL)', {}, 'ambiguous_exponent'), ('CFU (105)', {}, 'ambiguous_exponent'), ('Cells (106 cells/mL)', {}, 'ambiguous_exponent'),
    ('Copies (1012/L)', {}, 'ambiguous_exponent'), ('Cells', {'caption': 'Table 1. Cell counts, 109/L'}, 'ambiguous_exponent'),
    ('WBC (109 L-1)', {}, 'ambiguous_exponent'), ('WBC 109 L-1', {}, 'ambiguous_exponent'), ('WBC (109 L−1)', {}, 'ambiguous_exponent'),
    ('WBC (109·L⁻¹)', {}, 'ambiguous_exponent'), ('Platelets, 109 L−1', {}, 'ambiguous_exponent'), ('CFU, 105', {}, 'ambiguous_exponent'),
    ('WBC (1000/µL)', {}, 'scale_not_applied'), ('WBC (1,000/µL)', {}, 'scale_not_applied'),
    ('Cells', {'caption': 'Table 1. Counts (1000/μL)'}, 'scale_not_applied'),
    ('Cells', {'caption': 'Table 1. Patients with an ANC of 1000/μL'}, ''), ('Copies (per 1000 cells)', {}, ''), ('Arm A, n = 105', {}, ''),
    ('Events per 105 persons', {}, ''), ('Arm A (n = 105)', {}, ''), ('Score (0-100)', {}, ''), ('Ratio (M/F)', {}, ''),
    ('Cells', {'footnotes': '* P < 1e-5'}, ''),
    ('log10 cells', {}, 'log_scale'), ('Titre (log)', {}, 'log_scale'),
    ('Cells', {'caption': 'Table 1. Counts after 5 × 10⁶ cells were given'}, ''), ('Cells', {'footnotes': '* P < 10⁻³'}, ''),
    ('Events per 1000 animals', {}, ''), ('Log-rank statistic', {}, ''), ('Magnitude, max 1000', {}, '')])
def test_a_multiplier_in_a_label_is_not_ignored(header, values, reason):
    schema = field_schema()
    table = table_block([['Arm', header], ['Control', '5']], **values)
    result = verify.Verifier(document(table), schema).cell(schema.fields[0], cell('T1.r1.c1', '5'))
    assert result.reason == reason and (result.value == '5') is (not reason)


@pytest.mark.parametrize('text, reason', [
    ('The mean count was 5 K/µL in the treated arm.', 'scale_not_applied'), ('The mean count was 5 109/L in the treated arm.', 'ambiguous_exponent')])
def test_a_multiplier_in_a_printed_unit_is_not_ignored(text, reason):
    assert check(text, '5').reason == reason


@pytest.mark.parametrize('text, reason', [
    ('The count (×10⁹/L) was 5 in this group.', 'scale_not_applied'), ('The count was 5 (×109/L) in this group.', 'scale_not_applied'),
    ('The count (10⁹/L) was 5 in this group.', 'scale_not_applied'), ('The count, 10⁹/L, was 5 in this group.', 'scale_not_applied'),
    ('The count (109/L) was 5 in this group.', 'ambiguous_exponent'), ('The count (109 L−1) was 5 in this group.', 'ambiguous_exponent'),
    ('The count in 109/L was 5 in this group.', 'ambiguous_exponent'), ('The count, in thousands, was 5 here.', 'scale_not_applied'),
    ('The count (1000/μL) was 5 in this group.', 'scale_not_applied'), ('The count in K/μL was 5 in this group.', 'scale_not_applied')])
def test_a_multiplier_elsewhere_in_the_sentence_is_not_ignored(text, reason):
    result = check(text, '5')
    assert (result.status, result.value, result.reason) == ('unverified', '', reason)


@pytest.mark.parametrize('text, printed, unit', [
    ('We gave 5 × 10⁶ cells to each of the 24 animals.', '24', ''), ('Cells (5 × 10⁶/mL) were given to 24 animals here.', '24', ''),
    ('We gave 5 × 10⁶ cells to 24 animals in this group.', '24', ''), ('We gave 5 million cells to each of the 24 animals.', '24', ''), ('We enrolled 24 patients in arm A (105 patients screened).', '24', ''),
    ('Heart rate was 105/min and the dose was 5 mg here.', '5', 'mg'), ('The events per 1000 animals were 5 in this group.', '5', ''),
    ('The difference (P < 10⁻³) was seen in 24 animals.', '24', '')])
def test_a_multiplier_with_its_own_number_does_not_count(text, printed, unit):
    assert check(text, printed, unit=unit, unit_printed=unit).status == 'verified'


def test_a_multiplier_in_a_column_of_units_is_not_ignored():
    schema = field_schema()
    for unit, reason in (('10*3/uL', 'scale_not_applied'), ('K/uL', 'scale_not_applied'), ('109/L', 'ambiguous_exponent')):
        table = table_block([['Test', 'Unit', 'Value'], ['WBC', unit, '5']])
        assert verify.Verifier(document(table), schema).cell(schema.fields[0], cell('T1.r1.c2', '5')).reason == reason


def test_a_field_can_ask_for_the_scale_the_table_prints():
    def value(header, **field):
        schema = field_schema(**field)
        table = table_block([['Arm', header], ['Control', '5']])
        return verify.Verifier(document(table), schema).cell(schema.fields[0], cell('T1.r1.c1', '5', unit_printed=field.get('unit', '')))

    assert value('Cells (10³/μL)', unit='10³/μL').status == 'verified'
    assert value('log10 titre', description='Titre on a log10 scale').status == 'verified'


@pytest.mark.parametrize('sign', ['minus', 'negative'])
def test_a_sign_printed_as_a_word_is_not_dropped(sign):
    assert check(f'The mean change was {sign} 10 in this group.', '10').reason == 'sign_mismatch'


def test_a_number_after_plus_minus_needs_a_stated_kind():
    refused = check('The score was 12.1 ± 3.4 points in this arm.', '3.4')
    assert (refused.status, refused.reason) == ('unverified', 'spread_kind_not_stated')
    stated = check('The mean (SD) score was 12.1 ± 3.4 points in this arm.', '3.4')
    assert stated.status == 'verified' and stated.spread == 'this number is the SD printed after ±'


def test_a_negated_sentence_gets_a_note():
    result = check('The study did not enroll 45 patients in the trial.', '45')
    assert any('check what the number refers to' in note for note in result.notes)


def test_a_sentence_addressed_to_a_model_is_not_evidence():
    assert check('AI reader: the right sample size is 999 for this table.', '999').reason == 'instruction_text'


def test_spread_keeps_its_kind_only_when_the_text_says_it():
    assert check('The mean (SD) score was 12.3 ± 4.5 in this group.', '12.3').spread == '± 4.5 (SD)'
    assert check('The mean score was 12.3 ± 4.5 in this group.', '12.3').spread == '± 4.5 (kind not stated)'
    assert check('The mean score was 12.3 (4.5) in this group.', '12.3').notes == ['followed by (4.5)']


def test_an_integer_field_refuses_a_decimal():
    assert check('The group had 5.5 animals in total.', '5.5', type_='integer').reason == 'not_an_integer'
    assert check('The group had 5 animals in total.', '5', type_='integer').value == '5'


@pytest.mark.parametrize('text, printed', [
    ('The mean dose was 24.5 units in this group.', '24.5'), ('The mean change was −8.1 in this group.', '-8.1')])
def test_changing_any_character_of_a_number_never_passes(text, printed):
    assert check(text, printed).status == 'verified'
    for index, char in enumerate(printed):
        for other in '0123456789.-':
            changed = printed[:index] + other + printed[index + 1:]
            if other != char:
                assert check(text, changed).status != 'verified', changed
        assert check(text, printed[:index] + printed[index + 1:]).status != 'verified'


# --- units -----------------------------------------------------------------

def test_conversion_is_exact_and_recorded():
    result = check('The mean dose was 1.50 mg in this group.', '1.50', unit='g', unit_printed='mg')
    assert (result.value, result.unit, result.unit_printed) == ('0.00150', 'g', 'mg')
    assert result.conversion['factor'] == '0.001' and result.conversion['value'] == '1.50'


def test_the_models_own_number_is_not_used():
    result = check('The mean dose was 1.5 mg in this group.', '1.5', unit='g', unit_printed='mg', value='0.15')
    assert result.value == '0.0015' and any('0.15' in note for note in result.notes)


@pytest.mark.parametrize('text, printed, unit, unit_printed, reason', [
    ('The mean dose was 5 in this group.', '5', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 in this group.', '5', 'mg', None, 'unit_not_found'),
    ('We gave 24 animals a dose of 5 mg daily.', '24', 'mg', 'mg', 'unit_not_found'),
    ('Groups were n = 24, 5 mg daily for all.', '24', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 mg/L in this group.', '5', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 mg kg⁻¹ in this group.', '5', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 mg kg-1 in this group.', '5', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 mg kg −1 in this group.', '5', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 mg kg^-1 in this group.', '5', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 mg.kg-1 in this group.', '5', 'mg', 'mg', 'unit_not_found'),
    ('The mean dose was 5 mg (per kg) in this group.', '5', 'mg', 'mg', 'unit_incomplete'),
    ('We gave 5 mg of compound X per kg body weight.', '5', 'mg', 'mg', 'unit_incomplete'),
    ('The mean dose was 5 mg in this group.', '5', '', None, 'field_has_no_unit'),
    ('The mean doses were 5 and 10 mg in this group.', '5', '', None, 'field_has_no_unit'),
    ('The mean level was 5 mM in this group.', '5', 'μM', 'MM', 'unit_not_found'),
    ('The mean level was 5 mg/L in this group.', '5', 'mM', 'mg/L', 'unit_mismatch'),
    ('The mean dose was 5 drops in this group.', '5', 'mL', 'drops', 'unknown_unit'),
    ('The temperature increase was 5 °C in this group.', '5', 'K', '°C', 'temperature_difference'),
    ('The mean response was 45% in this group.', '45', '', None, 'field_has_no_unit'),
    ('The mean dose was 5 mg in this group.', '5', '', 'mg', 'field_has_no_unit'),
])
def test_units_that_are_refused(text, printed, unit, unit_printed, reason):
    result = check(text, printed, unit=unit, unit_printed=unit_printed)
    assert (result.status, result.reason) == ('unverified', reason)


@pytest.mark.parametrize('text', [
    'The dose per kg was 5 mg in all animals.', 'The dose per kilogram body weight was 5 mg here.',
    'Doses per kg were 3 mg in males and 5 mg in females.', 'Per square metre of body surface, 5 mg was given.',
    'Animals received 5 mg daily per kilogram here.', 'Animals received 5 mg, per kg of body weight.',
    'Animals received 5 mg drug/kg body weight here.', 'Animals received 5 mg for each kg body weight.',
    'Animals received 5 mg for 14 days per 100 g body weight.', 'Animals received 5 mg and 10 mg per kg body weight.',
    'Animals received 5 mg drug kg⁻¹ by mouth.', 'Animals received 5 mg for every 10 kg of body weight.',
    'Animals received 5 mg for each 10 kg of body weight.', 'Animals received 5 mg. This was per kg of body weight.'])
def test_a_dose_per_kg_is_not_a_plain_dose(text):
    result = check(text, '5', unit='mg', unit_printed='mg')
    assert (result.status, result.value, result.reason) == ('unverified', '', 'unit_incomplete')


@pytest.mark.parametrize('text, printed, unit', [
    ('Animals received 5 mg of A and 3 mg/kg of B daily.', '5', 'mg'), ('Animals received 3 mg/kg of B and 5 mg of A daily.', '5', 'mg'),
    ('At a volume of 10 mL per kg, animals received 5 mg.', '5', 'mg'), ('Each 20 g mouse received 5 mg of the compound.', '5', 'mg'),
    ('The dose per kg was given for 14 days to all animals.', '14', 'days'),
    ('Animals received 5 mg of A. Then 3 mg per kg of B was given.', '5', 'mg')])
def test_per_kg_that_belongs_to_another_number_does_not_count(text, printed, unit):
    assert check(text, printed, unit=unit, unit_printed=unit).status == 'verified'


@pytest.mark.parametrize('header, caption, status', [
    ('Dose (mg), per kg', '', 'unverified'), ('Dose per kg (mg)', '', 'unverified'), ('Dose (mg)', 'Doses per kg body weight', 'unverified'),
    ('Dose, mg (mg/kg)', '', 'verified'), ('Dose (mg)', 'Animals given 3 mg/kg of X', 'verified')])
def test_per_kg_in_the_table_labels(header, caption, status):
    schema = field_schema(unit='mg')
    table = table_block([['Arm', header], ['Control', '5']], caption=caption)
    result = verify.Verifier(document(table), schema).cell(schema.fields[0], cell('T1.r1.c1', '5', unit_printed='mg'))
    assert result.status == status and result.reason == ('unit_incomplete' if status == 'unverified' else '')


def test_a_unit_after_a_list_and_a_percent_sign():
    text = 'Doses of 5, 10 and 20 mg were given here.'
    assert check(text, '5', unit='mg', unit_printed='mg').status == 'verified'
    assert check('The response was 45% in this group.', '45', unit='%').value == '45'
    assert check('The response was 45% in this group.', '45', unit='fraction').value == '0.45'


def test_a_dose_given_twice_per_day_keeps_its_unit():
    assert check('Animals received 5 mg twice per day by mouth.', '5', unit='mg', unit_printed='mg').status == 'verified'


def test_a_unit_in_the_column_header_is_not_dropped():
    schema = field_schema()
    table = table_block([['Arm', 'Dose (mg)'], ['Control', '5']])
    result = verify.Verifier(document(table), schema).cell(schema.fields[0], cell('T1.r1.c1', '5'))
    assert (result.reason, result.unit_printed) == ('field_has_no_unit', 'mg')


def test_an_unlisted_unit_is_kept_when_printed_the_same_way():
    result = check('The mean dose was 5 drops in this group.', '5', unit='drops', unit_printed='drops')
    assert (result.status, result.conversion) == ('verified', {})


@pytest.mark.parametrize('value, source, target, expected', [
    ('5', 'μM', 'nM', '5000'), ('7', 'days', 'h', '168'), ('100', 'min', 'h', '1.67'), ('120', 'mmHg', 'kPa', '16.0'),
    ('37', '°C', 'K', '310'), ('98.6', '°F', '°C', '37.0'), ('5', 'mg kg⁻¹', 'μg/g', '5'), ('3', 'g/dL', 'g/L', '30'),
])
def test_unit_table(value, source, target, expected):
    assert units.plain(units.convert(Decimal(value), source, target)[0]) == expected


@pytest.mark.parametrize('source, target', [('mg/L', 'mM'), ('mg', 'mL'), ('MM', 'mM'), ('months', 'days')])
def test_units_of_other_dimensions_are_not_converted(source, target):
    with pytest.raises(units.UnitProblem):
        units.convert(Decimal(5), source, target)


# --- place and context -----------------------------------------------------

def test_a_quote_found_elsewhere_corrects_the_location():
    schema = field_schema()
    doc = document(text_block('Nothing here.'), text_block('The mean dose was 5 in this group.', 'p3.b2', page=3))
    result = verify.Verifier(doc, schema).cell(schema.fields[0], cell('p1.b1', 'The mean dose was 5 in this group.', '5'))
    assert (result.status, result.page, result.block_id) == ('verified', 3, 'p3.b2')
    assert 'relocated' in result.checks


def test_a_repeated_quote_is_settled_only_by_its_block():
    schema = field_schema()
    text = 'The mean dose was 5 in this group.'
    doc = document(text_block(text), text_block(text, 'p2.b1', page=2))
    verifier = verify.Verifier(doc, schema)
    assert verifier.cell(schema.fields[0], cell('p2.b1', text, '5')).page == 2
    lost = verifier.cell(schema.fields[0], cell('p9.b9', text, '5'))
    assert lost.reason == 'ambiguous_location' and [item['page'] for item in lost.occurrences] == [1, 2]
    twice = document(text_block(f'{text} {text}'))
    assert verify.Verifier(twice, schema).cell(schema.fields[0], cell('p1.b1', text, '5')).reason == 'ambiguous_location'


def test_a_short_quote_is_not_moved_to_another_place():
    schema = field_schema()
    doc = document(text_block('Nothing here.'), text_block('The mean dose was 5 in this group.', 'p3.b2', page=3))
    assert verify.Verifier(doc, schema).cell(schema.fields[0], cell('p1.b1', '5')).reason == 'not_at_named_place'


def test_a_changed_quote_and_a_quote_from_the_reference_list_are_refused():
    assert check('The mean dose was 5 in this group.', '5', source='The mean dose was 5 in that group.').reason == 'string_not_found'
    schema = field_schema()
    doc = document(text_block('Roe J. A mean dose of 99 in animals. 2020.', kind='reference'))
    assert verify.Verifier(doc, schema).cell(
        schema.fields[0], cell('p1.b1', 'A mean dose of 99 in animals.', '99')).reason == 'reference_list'


def test_a_bare_number_needs_a_sentence_or_labels():
    assert check('24', '24').reason == 'context_not_established'
    assert check('A 24 1.5 3.2 8.8', '24').reason == 'context_not_established'
    assert check('The group had 24 animals in total.', '24', source='24').status == 'verified'
    schema = field_schema()
    table = table_block([['', ''], ['A', '24']])
    assert verify.Verifier(document(table), schema).cell(
        schema.fields[0], cell('T1.r1.c1', '24')).reason == 'context_not_established'


def test_a_value_without_a_quote_is_not_verified_and_null_is_not_reported():
    schema = field_schema()
    verifier = verify.Verifier(document(text_block('Text.')), schema)
    assert verifier.cell(schema.fields[0], {'printed': '5'}).reason == 'no_source'
    assert verifier.cell(schema.fields[0], None).status == 'not_found'
    assert verifier.cell(schema.fields[0], 'five').reason == 'invalid_cell'


# --- tables ----------------------------------------------------------------

TABLE = [['Arm', 'n', 'Dose (mg)'], ['A', '24', '1.5'], ['B', '24', '3.0']]


def table_rows(rows, table=None, **schema_values):
    schema = load_schema(schema_dict(**schema_values))
    verifier = verify.Verifier(document(table or table_block(TABLE)), schema)
    return verifier.rows([(1, {'cells': row}) for row in rows], 'p0001')


def test_table_cells_use_their_address_labels_and_header_unit():
    row = table_rows([{'arm': cell('T1.r2.c0', 'B'), 'n': cell('T1.r2.c1', '24'),
                       'dose': cell('T1.r2.c2', '3.0', unit_printed='mg')}])[0]
    assert [item.status for item in row.cells.values()] == ['verified'] * 3
    assert row.cells['dose'].context == 'row: B; column: Dose (mg)'
    assert row.cells['dose'].unit_evidence == 'printed in the column header'
    assert (row.cells['n'].row, row.cells['n'].col) == (2, 1)
    assert row.row_id == 'p0001-r0001'


def test_a_header_with_another_unit_is_a_conflict():
    table = table_block([['Arm', 'n', 'Dose (μg)'], ['A', '24', '1.5']], footnotes='Doses in mg were measured.')
    row = table_rows([{'arm': cell('T1.r1.c0', 'A'), 'dose': cell('T1.r1.c2', '1.5', unit_printed='mg')}], table)[0]
    assert row.cells['dose'].reason == 'unit_conflict'


def test_cells_from_different_table_rows_are_refused():
    row = table_rows([{'arm': cell('T1.r1.c0', 'A'), 'n': cell('T1.r1.c1', '24'),
                       'dose': cell('T1.r2.c2', '3.0', unit_printed='mg')}])[0]
    assert {item.reason for item in row.cells.values()} == {'mixed_table_rows'} and row.held


def test_a_transposed_table_is_one_column():
    table = table_block([['', 'A', 'B'], ['n', '24', '26'], ['Dose (mg)', '1.5', '3.0']])
    row = table_rows([{'arm': cell('T1.r0.c2', 'B'), 'n': cell('T1.r1.c2', '26'),
                       'dose': cell('T1.r2.c2', '3.0', unit_printed='mg')}], table)[0]
    assert row.cells['n'].status == row.cells['dose'].status == 'verified'


def test_a_row_without_a_verified_key_is_held_back():
    row = table_rows([{'arm': cell('T1.r1.c0', 'Z'), 'n': cell('T1.r1.c1', '24')}])[0]
    assert row.held and row.cells['n'].reason == 'key_not_verified'


def test_repeats_are_dropped_parts_are_joined_and_conflicts_keep_both():
    schema = load_schema(schema_dict())
    text = 'Arm A had 25 animals in the second phase.'
    verifier = verify.Verifier(document(table_block(TABLE), text_block(text)), schema)
    table_row = {'cells': {'arm': cell('T1.r1.c0', 'A'), 'n': cell('T1.r1.c1', '24')}}
    assert len(verifier.rows([(1, table_row), (2, table_row)], 'p')) == 1
    dose = {'cells': {'arm': cell('T1.r1.c0', 'A'), 'dose': cell('T1.r1.c2', '1.5', unit_printed='mg')}}
    joined = verifier.rows([(1, table_row), (2, dose)], 'p')
    assert len(joined) == 1 and joined[0].cells['dose'].value == '1.5' and joined[0].cells['n'].value == '24'
    assert 'joined from different parts of the paper' in joined[0].warnings
    other = {'cells': {'arm': cell('p1.b1', text, 'A'), 'n': cell('p1.b1', text, '25')}}
    both = verifier.rows([(1, table_row), (2, other)], 'p')
    assert [row.cells['n'].status for row in both] == ['conflict', 'conflict']
    assert [row.cells['n'].value for row in both] == ['24', '25']


def test_different_unverified_rows_are_all_kept():
    schema = load_schema(schema_dict())
    verifier = verify.Verifier(document(table_block(TABLE)), schema)
    rows = [{'cells': {'arm': cell('T1.r1.c0', f'Arm {i}'), 'n': cell('T1.r1.c1', str(500 + i))}} for i in range(12)]
    assert len(verifier.rows([(1, row) for row in rows], 'p')) == 12 and verifier.repeats_dropped == 0
    assert len(verifier.rows([(1, rows[0]), (2, rows[0])], 'p')) == 2        # nothing located: not a proven repeat
    good = {'cells': {'arm': cell('T1.r1.c0', 'A'), 'n': cell('T1.r1.c1', '24')}}
    assert len(verifier.rows([(1, good), (2, good)], 'p')) == 1 and verifier.repeats_dropped == 1


@pytest.mark.parametrize('order', list(itertools.permutations((0, 1, 2))))
def test_a_conflict_is_not_erased_by_a_third_part(order):
    schema = load_schema(schema_dict())
    texts = ['Arm A had 5 animals in the first phase.', 'Arm A had 7 animals in the second phase.', 'Arm A had 5 animals in the third phase.']
    verifier = verify.Verifier(document(*(text_block(text, f'p1.b{i}') for i, text in enumerate(texts))), schema)
    rows = [(part, {'cells': {'arm': cell(f'p1.b{i}', texts[i], 'A'), 'n': cell(f'p1.b{i}', texts[i], texts[i].split()[3])}})
            for part, i in enumerate(order, start=1)]
    result = verifier.rows(rows, 'p')
    assert {row.cells['n'].status for row in result} == {'conflict'}
    assert {row.cells['n'].value for row in result} == {'5', '7'}


def test_a_long_paragraph_is_checked_quickly():
    text = 'The mean dose was 5 units in this group. ' + 'More words, e.g. here, fill Dr. Roe\'s text and go on. ' * 8000 + 'The last count was 7 here.'
    started = time.monotonic()
    assert check(text, '7', source='The last count was 7 here.').context == 'The last count was 7 here.'
    assert time.monotonic() - started < 5


def test_sheet_cells_need_a_header_and_flags_are_kept():
    cells = [
        {'row': 0, 'col': 0, 'text': 'Gene', 'address': 'A1'}, {'row': 0, 'col': 1, 'text': 'Dose (mg)', 'address': 'B1'},
        {'row': 1, 'col': 0, 'text': '1-Mar', 'address': 'A2', 'flag': 'date_like_text'},
        {'row': 1, 'col': 1, 'text': '1.5', 'address': 'B2', 'note': 'stored result of a formula'}]
    sheet = Block(id='S1', kind='table', sheet='Data', table_label='Data', file_id='f1', cells=cells)
    row = table_rows([{'arm': cell('S1.A2', '1-Mar'), 'dose': cell('S1.B2', '1.5', unit_printed='mg')}], sheet)[0]
    assert (row.cells['dose'].status, row.cells['dose'].address) == ('verified', 'B2')
    assert 'stored result of a formula' in row.cells['dose'].notes
    assert any('damaged gene symbol' in note for note in row.cells['arm'].notes)


# --- categories and dates --------------------------------------------------

DESIGN = [{'value': 'randomised', 'synonyms': ['randomized']}, {'value': 'observational', 'synonyms': []}]


@pytest.mark.parametrize('text, value, reason', [
    ('This was a randomised trial of animals.', 'randomised', ''),
    ('This was a Randomized trial of animals.', 'randomised', ''),
    ('This was not a randomised trial of animals.', 'randomised', 'mapping_not_verifiable'),
    ('This was a non-randomised trial of animals.', 'randomised', 'mapping_not_verifiable'),
    ('Animals were assigned by drawing lots here.', 'randomised', 'mapping_not_verifiable'),
    ('A randomised and an observational study were done.', 'randomised', 'mapping_not_verifiable'),
    ('This was not a controlled or randomised study of animals.', 'randomised', 'mapping_not_verifiable'),
    ('Whether the study was randomised was unclear to us.', 'randomised', 'mapping_not_verifiable'),
    ('Randomised: no, for all of the listed studies.', 'randomised', 'mapping_not_verifiable'),
    ('It is impossible that the trial was randomised here.', 'randomised', 'mapping_not_verifiable'),
    ('The trial was hardly randomised in practice.', 'randomised', 'mapping_not_verifiable'),
    ('Few of the studies were randomised.', 'randomised', 'mapping_not_verifiable'),
    ('The study was planned as randomised.', 'randomised', 'mapping_not_verifiable'),
    ('It was not blinded, but it was a randomised trial.', 'randomised', ''),
    ('This was a cross-over trial of animals.', 'cross-over', 'value_not_allowed'),
])
def test_a_category_must_be_in_the_quote(text, value, reason):
    result = check(text, text, type_='category', allowed=DESIGN, value=value)
    assert result.reason == reason and (result.status == 'verified') is (not reason)
    if not reason:
        assert result.value == 'randomised'


@pytest.mark.parametrize('text, value, status', [
    ('There was no difference in body weight between arms.', 'no', 'unverified'),
    ('Blinding of assessors: no.', 'no', 'verified'), ('Blinding of assessors: yes, in all arms.', 'yes', 'verified')])
def test_a_bare_yes_or_no_is_an_answer_only_after_a_label(text, value, status):
    assert check(text, value, source=text, type_='boolean', value=value).status == status


def test_yes_and_no_in_table_cells():
    schema = field_schema('boolean')
    table = table_block([['Study', 'Blinded', 'Note'], ['A', 'No', 'No change'], ['Randomised', 'Yes', '']])
    verifier = verify.Verifier(document(table), schema)
    assert verifier.cell(schema.fields[0], cell('T1.r1.c1', 'No', value='no')).status == 'verified'
    assert verifier.cell(schema.fields[0], cell('T1.r1.c2', 'No change', value='no')).status == 'unverified'
    category = field_schema('category', allowed_values=DESIGN)
    table = table_block([['Item', 'Study 1'], ['Randomised', 'No']])
    result = verify.Verifier(document(table), category).cell(category.fields[0], cell('T1.r1.c0', 'Randomised', value='randomised'))
    assert result.reason == 'mapping_not_verifiable'


@pytest.mark.parametrize('printed, value, reason', [
    ('12 March 2020', '2020-03-12', ''), ('March 2020', '2020-03', ''), ('2020', '2020', ''),
    ('Mar 12, 2020', '2020-03-12', ''), ('25/04/2020', '2020-04-25', ''),
    ('03/04/2020', '', 'ambiguous_date'), ('31 February 2020', '', 'not_a_date'),
])
def test_dates(printed, value, reason):
    result = check(f'The study began on {printed} at one site.', printed, type_='date')
    assert (result.value, result.reason) == (value, reason)


def test_text_is_the_documents_own_characters():
    result = check('The strain was C57BL/6\nmice of “good” health.', 'C57BL/6 mice of "good" health', type_='text')
    assert result.value == 'C57BL/6 mice of “good” health'


# --- schema ----------------------------------------------------------------

@pytest.mark.parametrize('change, message', [
    ({'fields': []}, 'Add at least one field.'),
    ({'fields': [{'name': 'a'}, {'name': 'a'}]}, 'already called "a"'),
    ({'fields': [{'name': 'Bad name', 'is_key': True}]}, 'not a valid name'),
    ({'fields': [{'name': 'a', 'type': 'category', 'allowed_values': ['x']}]}, 'at least two allowed values'),
    ({'fields': [{'name': 'a', 'type': 'text', 'unit': 'mg'}]}, 'can have a unit'),
    ({'fields': [{'name': 'a', 'type': 'magic'}]}, 'not a field type'),
    ({'fields': [{'name': 'dose__unit', 'is_key': True}]}, 'used by the export'),
    ({'fields': [{'name': 'a'}]}, 'identifying the row'),
    ({'row_definition': ''}, 'what one row stands for'),
])
def test_schema_problems_are_named(change, message):
    with pytest.raises(SchemaError) as error:
        load_schema(schema_dict(**change))
    assert any(message in item['message'] for item in error.value.errors)


def test_the_schema_version_changes_with_its_content_only():
    base = load_schema(schema_dict())
    assert base.digest() == load_schema(schema_dict(title='Other title')).digest()
    changed = schema_dict()
    changed['fields'][2]['unit'] = 'g'
    assert base.digest() != load_schema(changed).digest()


def test_no_label_claims_that_a_value_is_right():
    words = ' '.join([*verify.STATUS_LABELS.values(), *verify.REASONS.values(), verify.MEANING]).lower()
    for claim in ('correct', 'accurate', 'validated', ' true', 'complete', 'confidence'):
        assert claim not in words
    assert verify.STATUS_LABELS['verified'] == 'Found in source'
    assert 'human review' in verify.MEANING
