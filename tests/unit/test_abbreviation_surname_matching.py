"""Journal abbreviations, bare surnames and wrong candidate matches.

Regression tests for reported false positives on publisher-deposited
references: deposits give the first author's surname only, the year, the
journal name (often its NLM abbreviation) and the DOI, sometimes the article
title.  Each "should match" case below was reported as a false venue or
author error; each "must not match" case is a genuinely different journal,
person or work that must keep being reported.
"""

from unittest.mock import patch

import pytest

from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.core import research_export as rx
from refchecker.core.corpus import _crossref_reference
from refchecker.utils.error_utils import apply_severity_policy, is_spelling_only_title_difference
from refchecker.utils.text_utils import (
    are_venues_substantially_different,
    compare_authors,
    enhanced_name_match,
)
from refchecker.utils.venue_abbreviations import venue_abbreviation_covers


# --------------------------------------------------------------------------
# (a) Venue abbreviations
# --------------------------------------------------------------------------

SAME_VENUE = [
    # Renamed journal: the NLM abbreviation keeps the former name.
    ('Br J Surg', 'Journal of British Surgery'),
    ('Br J Surg', 'British Journal of Surgery'),
    # 'NY' is the initials of 'New York'.
    ('Ann NY Acad Sci', 'Annals of the New York Academy of Sciences'),
    ('Ann N Y Acad Sci', 'Annals of the New York Academy of Sciences'),
    # Hyphenated words written together.
    ('J Neurooncol', 'Journal of Neuro-Oncology'),
    # Place/edition qualifier.
    ('Spine (Phila Pa 1976)', 'Spine'),
    ('Cancers (Basel)', 'Cancers'),
    # Words run together, with or without a leading article.
    ('ScientificWorldJournal', 'Scientific World Journal'),
    ('ScientificWorldJournal', 'The Scientific World Journal'),
    # Renamed journal plus a registered-trademark sign.
    ('Am J Hosp Palliat Care', 'American Journal of Hospice and Palliative Medicine®'),
    # Series subtitle named alone by the record.
    ('J R Stat Soc Ser C Appl Stat', 'Applied Statistics'),
    # Order-insensitive token-prefix coverage.
    ('Med Sci Monit', 'Medical Science Monitor'),
    ('Eur J Radiol', 'European Journal of Radiology'),
]

DIFFERENT_VENUE = [
    ('Nature', 'Nature Communications'),
    ('J Am Coll Radiol', 'Radiology'),
    ('Ann Surg', 'Ann Surg Oncol'),
    ('Ann Surg', 'Annals of Surgical Oncology'),
    ('Lancet', 'Lancet Oncol'),
    ('Lancet', 'The Lancet Oncology'),
    ('JAMA', 'JAMA Surg'),
    ('JAMA', 'JAMA Surgery'),
    ('Cardiovasc Intervent Radiol', 'J Am Coll Radiol'),
    ('Br J Surg', 'British Journal of Sports Medicine'),
    ('J R Stat Soc Ser B Stat Methodol', 'Applied Statistics'),
    ('Am J Med Genet A', 'American Journal of Medical Genetics Part B'),
    ('Cochrane Collaboration', 'International Coaching Psychology Review'),
    ('Kidney Med', 'Medical Science Monitor'),
]


@pytest.mark.parametrize('cited, actual', SAME_VENUE)
def test_abbreviated_venue_is_not_a_mismatch(cited, actual):
    assert not are_venues_substantially_different(cited, actual)
    assert not are_venues_substantially_different(actual, cited)


@pytest.mark.parametrize('cited, actual', DIFFERENT_VENUE)
@pytest.mark.parametrize('style', [None, 'vancouver'])
def test_different_journal_is_still_a_mismatch(cited, actual, style):
    assert are_venues_substantially_different(cited, actual, style)
    assert are_venues_substantially_different(actual, cited, style)


def test_abbreviation_coverage_needs_every_full_word():
    assert venue_abbreviation_covers('Br J Surg', 'Journal of British Surgery')
    assert venue_abbreviation_covers('J Neurooncol', 'Journal of Neuro-Oncology')
    assert not venue_abbreviation_covers('Ann Surg', 'Annals of Surgical Oncology')
    assert not venue_abbreviation_covers('Cancer', 'Cancers')
    assert not venue_abbreviation_covers('J Am Coll Radiol', 'Radiology')
    assert not venue_abbreviation_covers('Radiology', 'J Am Coll Radiol')
    # Lower-case 'ny' is not read as initials.
    assert not venue_abbreviation_covers('ann ny acad sci', 'Annals of the New York Academy of Sciences')


# --------------------------------------------------------------------------
# (b) Bare surnames
# --------------------------------------------------------------------------

@pytest.mark.parametrize('cited, actual', [
    ('Ruiz Santiago', 'Fernando Ruiz Santiago'),
    ('Ruiz Santiago', 'Ruiz Santiago, Fernando'),
    ('Ruiz Santiago', 'Ruiz Santiago F'),
    ('Ruiz-Santiago', 'Fernando Ruiz Santiago'),
    ('Toh Yoon', 'Ezekiel Wong Toh Yoon'),
    ('Abu Elyazed', 'MohamedM Abu Elyazed'),
    ('Von Elm', 'Erik von Elm'),
    ('von Elm', 'Erik von Elm'),
    ('Luscher', 'Thomas F. Lüscher'),
    ('Luscher', 'Lüscher TF'),
    ('Makuuchi', 'M. Maku-uchi'),
    ('Makuuchi', 'Maku-uchi, M.'),
])
def test_bare_surname_matches_the_full_name(cited, actual):
    assert enhanced_name_match(cited, actual)
    assert enhanced_name_match(actual, cited)
    match, message = compare_authors([cited, 'et al.'], [{'name': actual}, {'name': 'A. N. Other'}])
    assert match, message


@pytest.mark.parametrize('cited, actual', [
    ('Smith', 'Smyth'),
    ('Smith', 'John Smyth'),
    ('Lee', 'Hyun Li'),
    ('Lee', 'Li'),
    ('Zheng', 'Zhengdong Cai'),
    ('Wang', 'Wei Wong'),
    ('Santiago Ruiz', 'Fernando Ruiz Santiago'),
    ('Ruiz Santiago', 'Fernando Ruiz Sanchez'),
    ('Toh Yoon', 'Ezekiel Wong Toh'),
    ('Makuuchi', 'M. Maku-ichi'),
])
def test_different_people_stay_different(cited, actual):
    assert not enhanced_name_match(cited, actual)
    match, _message = compare_authors([cited, 'et al.'], [{'name': actual}])
    assert not match


# --------------------------------------------------------------------------
# (c) A journal name is not a title
# --------------------------------------------------------------------------

class _Stub:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def verify_reference(self, reference):
        self.calls += 1
        return self.result


class _MustNotBeAsked:
    def verify_reference(self, reference):
        raise AssertionError('an untitled reference was searched by metadata')


def _hybrid(**checkers):
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        checker = EnhancedHybridReferenceChecker(
            enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False,
        )
    for name in ('local_db', 'semantic_scholar', 'crossref', 'openalex', 'dblp', 'acl_anthology',
                 'paperclip', 'openreview', 'arxiv_citation', 'official_proceedings',
                 'institutional_reports', 'datacite'):
        setattr(checker, name, checkers.get(name))
    return checker


JOURNAL_ONLY_DEPOSIT = {
    'key': 'ref12', 'author': 'Bruix', 'year': '2015', 'volume': '61',
    'first-page': '1', 'journal-title': 'Hepatology', 'DOI': '10.1002/hep.12345',
}


@pytest.mark.parametrize('journal', ['Hepatology', 'Lancet Oncol'])
def test_journal_name_does_not_become_the_title(journal):
    reference = _crossref_reference(dict(JOURNAL_ONLY_DEPOSIT, **{'journal-title': journal}))
    assert reference['title'] == ''
    assert reference['venue'] == journal

    record = {
        'title': 'Management of hepatocellular carcinoma', 'DOI': '10.1002/hep.12345',
        'authors': [{'name': 'Jordi Bruix'}], 'year': 2015, 'venue': journal,
    }
    crossref = _Stub((record, [], 'https://doi.org/10.1002/hep.12345'))
    checker = _hybrid(crossref=crossref, semantic_scholar=_MustNotBeAsked(), openalex=_MustNotBeAsked())
    data, errors, _url = checker._verify_reference_core(reference)
    assert data is record
    assert not [e for e in errors if e.get('error_type') == 'title']


def test_journal_only_deposit_without_doi_is_not_checked_and_never_searched():
    deposit = {k: v for k, v in JOURNAL_ONLY_DEPOSIT.items() if k != 'DOI'}
    reference = _crossref_reference(deposit)
    assert reference['title'] == '' and reference['doi'] == '' and reference['url'] == ''
    assert reference['raw_text_synthesized'] is True

    checker = _hybrid(crossref=_MustNotBeAsked(), semantic_scholar=_MustNotBeAsked(),
                      openalex=_MustNotBeAsked())
    data, errors, _url = checker._verify_reference_core(reference)
    assert data is None

    row = rx.build_reference_row({}, 1, reference, errors, None, None)
    assert row['outcome'] == rx.OUTCOME_NOT_CHECKED


# --------------------------------------------------------------------------
# (d) Candidate records that are other works
# --------------------------------------------------------------------------

CITED = {
    'title': 'Advanced image-guided percutaneous technique versus laparoscopic surgical '
             'technique for peritoneal dialysis catheter placement',
    'authors': ['Zheng', 'et al.'],
    'year': '2023',
    'venue': 'Kidney Med',
    'journal': 'Kidney Med',
}
OTHER_WORK = {
    'title': 'A preliminary study of radiofrequency ablation with percutaneous kyphoplasty '
             'for vertebral metastatic tumor treatment',
    'authors': [{'name': 'Zhengdong Cai'}],
    'year': 2023,
    'venue': 'Medical Science Monitor',
}
CITED_WORK = {
    'title': CITED['title'],
    'authors': [{'name': 'Sijie Zheng'}, {'name': 'T. Drasin'}],
    'year': 2023,
    'venue': 'Kidney Medicine',
}


def test_record_disagreeing_on_title_first_author_and_venue_is_rejected():
    checker = _hybrid()
    assert checker._is_wrong_paper_match(dict(CITED), dict(OTHER_WORK), [], 'semantic_scholar')


def test_rejected_candidate_falls_through_to_the_next_source():
    other = _Stub((dict(OTHER_WORK), [{'error_type': 'author'}, {'error_type': 'venue'}], 'https://x/other'))
    right = _Stub((dict(CITED_WORK), [], 'https://x/right'))
    checker = _hybrid(semantic_scholar=other, openalex=right)
    result, _incomplete = checker._verify_non_arxiv_parallel(dict(CITED), [], [])
    data, errors, url = result
    assert url == 'https://x/right'
    assert errors == []


def test_rejected_candidate_alone_leaves_the_reference_unverified():
    other = _Stub((dict(OTHER_WORK), [{'error_type': 'author'}, {'error_type': 'venue'}], 'https://x/other'))
    checker = _hybrid(semantic_scholar=other)
    data, _errors, url, success, failure, _detail = checker._try_api('semantic_scholar', other, dict(CITED))
    assert data is None and not success and failure == 'not_found'


@pytest.mark.parametrize('record', [
    # Exact title with a wrong author list: a real author error.
    dict(OTHER_WORK, title=CITED['title']),
    # Weak title but the cited first author is on the record.
    dict(OTHER_WORK, authors=[{'name': 'Sijie Zheng'}]),
    # Weak title and another author, but the same journal.
    dict(OTHER_WORK, venue='Kidney Medicine'),
    # The citation's own DOI selected the record.
    dict(OTHER_WORK, doi='10.1000/cited'),
])
def test_candidates_sharing_an_identity_signal_are_kept(record):
    reference = dict(CITED)
    if record.get('doi'):
        reference['doi'] = record['doi']
    checker = _hybrid()
    assert not checker._is_wrong_paper_match(reference, record, [], 'semantic_scholar')


# --------------------------------------------------------------------------
# (e) Spelling-only title differences are minor errors
# --------------------------------------------------------------------------

@pytest.mark.parametrize('cited, actual', [
    ('Colour Doppler imaging of the liver', 'Color Doppler imaging of the liver'),
    ('Embolization with 500 micron particles', 'Embolization with 500 μm particles'),
    ('Tumour size and survival', 'TUMOR SIZE AND SURVIVAL'),
    ('Haemorrhage after biopsy: a randomised trial', 'Hemorrhage after biopsy - a randomized trial'),
])
def test_spelling_only_title_error_is_marked_minor(cited, actual):
    assert is_spelling_only_title_difference(cited, actual)
    errors = [{'error_type': 'title', 'error_details': 'Title mismatch', 'ref_title_correct': actual}]
    apply_severity_policy(errors, {'title': cited})
    assert errors[0]['error_type'] == 'title' and errors[0]['minor'] is True

    row = rx.build_reference_row({}, 1, {'title': cited}, errors, None, {'title': actual})
    assert row['error_codes'] == ['title']
    assert row['minor_error_codes'] == ['title']
    assert row['verdict'] == 'verified_with_errors'


@pytest.mark.parametrize('cited, actual', [
    ('Colour Doppler imaging of the liver', 'Power Doppler imaging of the liver'),
    ('Embolization with 500 micron particles', 'Embolization with 700 μm particles'),
])
def test_substantive_title_error_is_not_minor(cited, actual):
    assert not is_spelling_only_title_difference(cited, actual)
    errors = [{'error_type': 'title', 'error_details': 'Title mismatch', 'ref_title_correct': actual}]
    apply_severity_policy(errors, {'title': cited})
    assert 'minor' not in errors[0]
    row = rx.build_reference_row({}, 1, {'title': cited}, errors, None, {'title': actual})
    assert row['minor_error_codes'] == []
