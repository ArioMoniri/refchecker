"""Shared severity policy: future years and same-kind venue mismatches are
errors; everything else stays a warning. Applied identically on every path."""

import datetime

from refchecker.utils.error_utils import (
    apply_severity_policy,
    classify_venue_kind,
    create_venue_warning,
    create_year_warning,
)
from refchecker.utils.text_utils import are_venues_substantially_different


def _policy(errors, **ref):
    return apply_severity_policy(list(errors), ref)


def test_future_year_becomes_error():
    future = datetime.date.today().year + 2
    out = _policy([create_year_warning(future, 2020)], year=future)
    assert out[0]['error_type'] == 'year'
    assert 'future' in out[0]['error_details']
    assert out[0]['ref_year_correct'] == 2020


def test_past_year_mismatch_stays_warning():
    out = _policy([create_year_warning(2015, 2019)], year=2015)
    assert out[0]['warning_type'] == 'year'


def test_journal_vs_journal_is_error():
    out = _policy([create_venue_warning('Journal of Finance', 'Annals of Statistics')],
                  venue='Journal of Finance')
    assert out[0]['error_type'] == 'venue'
    assert out[0]['ref_venue_correct'] == 'Annals of Statistics'


def test_conference_vs_conference_is_error():
    out = _policy([create_venue_warning('CVPR', 'International Conference on Machine Learning')],
                  venue='CVPR')
    assert out[0]['error_type'] == 'venue'


def test_conference_matched_to_journal_version_stays_warning():
    out = _policy([create_venue_warning('Neural Information Processing Systems',
                                        'Communications of the ACM')],
                  venue='Neural Information Processing Systems')
    assert out[0]['warning_type'] == 'venue'


def test_preprint_and_book_series_stay_warnings():
    out = _policy([create_venue_warning('Cell', 'bioRxiv')], venue='Cell')
    assert out[0]['warning_type'] == 'venue'
    out = _policy([create_venue_warning('Informatik aktuell', 'DAGM-Symposium')],
                  venue='Informatik aktuell')
    assert out[0]['warning_type'] == 'venue'


def test_missing_venue_stays_warning():
    out = _policy([create_venue_warning('', 'Nature')], venue='')
    assert out[0]['warning_type'] == 'venue'


def test_policy_is_idempotent():
    errors = [create_venue_warning('Journal of Finance', 'Annals of Statistics')]
    once = _policy(errors, venue='Journal of Finance')
    twice = apply_severity_policy(list(once), {'venue': 'Journal of Finance'})
    assert once == twice


def test_journal_style_proceedings_are_journals():
    assert classify_venue_kind('Proceedings of the National Academy of Sciences') == 'journal'
    assert classify_venue_kind('Proceedings of the IEEE') == 'journal'
    assert classify_venue_kind('Proceedings of the AAAI Conference') == 'conference'


def test_html_entities_and_damaged_characters_are_not_venue_mismatches():
    assert not are_venues_substantially_different('Ciência \\& Educação', 'Ciência &amp; Educação')
    assert not are_venues_substantially_different('Zeitschrift für Rheumatologie',
                                                   'Zeitschrift f�r Rheumatologie')
    assert are_venues_substantially_different('Zeitschrift für Rheumatologie',
                                              'Zeitschrift f�r Kardiologie')
