"""Regression tests for verification/matching accuracy.

Every case here reproduces a false finding measured on a labelled set of
real references (correct citations reported as errors, wrong candidate
records, API failures reported as "not found").  No network access: the
records are small fixtures shaped like the real API answers.
"""

import threading
from unittest.mock import MagicMock, patch

import pytest

from refchecker.checkers.crossref import CrossRefReferenceChecker
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.checkers.openalex import OpenAlexReferenceChecker
from refchecker.checkers.semantic_scholar import NonArxivReferenceChecker
from refchecker.utils.error_utils import known_version_years, validate_year
from refchecker.utils.text_utils import (
    _deglue_concatenated_author_names,
    are_venues_substantially_different,
    calculate_title_similarity,
    compare_authors,
    find_best_match,
    is_derivative_work_title,
    is_name_match,
    is_placeholder_title,
    parse_authors_with_initials,
    repair_author_name_encoding,
)

SIMILARITY_THRESHOLD = 0.8


# --------------------------------------------------------------------------
# Candidate selection
# --------------------------------------------------------------------------

class TestDerivativeWorkTitles:
    @pytest.mark.parametrize('found', [
        'Correction: Initial sequencing and analysis of the human genome',
        'Erratum: Initial sequencing and analysis of the human genome',
        'Review of "Initial sequencing and analysis of the human genome"',
        'Comment on "Initial sequencing and analysis of the human genome"',
        'Initial sequencing and analysis of the human genome (Corrigendum)',
    ])
    def test_notice_about_the_cited_work_is_derivative(self, found):
        cited = 'Initial sequencing and analysis of the human genome'
        assert is_derivative_work_title(cited, found)

    def test_same_title_is_not_derivative(self):
        cited = 'Initial sequencing and analysis of the human genome'
        assert not is_derivative_work_title(cited, cited)

    def test_citation_of_the_notice_itself_is_not_derivative(self):
        title = 'Correction: Initial sequencing and analysis of the human genome'
        assert not is_derivative_work_title(title, title)

    def test_review_of_in_cited_title_is_respected(self):
        # A paper legitimately titled "A review of ..." cited as such.
        title = 'A review of deep learning for medical imaging'
        assert not is_derivative_work_title(title, title)


class TestFindBestMatch:
    def test_original_preferred_over_correction(self):
        cited = 'Initial sequencing and analysis of the human genome'
        correction = {
            'title': 'Correction: Initial sequencing and analysis of the human genome',
            'publication_year': 2001,
            'author': [{'given': 'Eric S.', 'family': 'Lander'}],
        }
        original = {
            'title': 'Initial sequencing and analysis of the human genome',
            'publication_year': 2001,
            'author': [{'given': 'Eric S.', 'family': 'Lander'}],
        }
        best, _score = find_best_match([correction, original], cited, 2001, ['Lander, Eric S.'])
        assert best is original

    def test_lone_correction_is_not_accepted_as_the_cited_work(self):
        cited = 'Initial sequencing and analysis of the human genome'
        correction = {
            'title': 'Correction: Initial sequencing and analysis of the human genome',
            'publication_year': 2001,
        }
        _best, score = find_best_match([correction], cited, 2001, ['Lander, Eric S.'])
        assert score < SIMILARITY_THRESHOLD

    def test_exact_title_and_first_author_survive_large_year_gap(self):
        # A reprint / later edition, or a citation with a badly wrong year:
        # the work is found and the YEAR is reported, instead of "not found".
        cited = 'A mathematical theory of communication'
        record = {
            'title': 'A Mathematical Theory of Communication',
            'publication_year': 1948,
            'authorships': [{'author': {'display_name': 'Claude E. Shannon'}}],
        }
        best, score = find_best_match([record], cited, 1963, ['Shannon, Claude E.'])
        assert best is record
        assert score >= SIMILARITY_THRESHOLD

    def test_large_year_gap_without_author_agreement_still_penalised(self):
        cited = 'A mathematical theory of communication'
        record = {
            'title': 'A Mathematical Theory of Communication',
            'publication_year': 1948,
            'authorships': [{'author': {'display_name': 'Someone Else'}}],
        }
        _best, score = find_best_match([record], cited, 1990, ['Shannon, Claude E.'])
        assert score < SIMILARITY_THRESHOLD


def test_same_words_in_different_order_is_not_a_title_match():
    # Bag-of-words overlap made these two different books a 0.85 "match",
    # and the textbook was then reported with the other book's authors.
    score = calculate_title_similarity(
        'Reinforcement Learning: An Introduction',
        'An Introduction to Deep Reinforcement Learning',
    )
    assert score < SIMILARITY_THRESHOLD


def test_reordered_subtitle_still_matches():
    score = calculate_title_similarity(
        'Attention is all you need',
        'Attention Is All You Need.',
    )
    assert score >= 0.95


# --------------------------------------------------------------------------
# Author comparison
# --------------------------------------------------------------------------

class TestGluedAuthorNames:
    GLUED = ['PedregosaFabian', 'VaroquauxGaël', 'GramfortAlexandre', 'MichelVincent']

    def test_deglue_restores_given_family_order(self):
        assert _deglue_concatenated_author_names(self.GLUED)[:2] == [
            'Fabian Pedregosa', 'Gaël Varoquaux',
        ]

    def test_ordinary_camel_case_surnames_untouched(self):
        names = ['Yann LeCun', 'Ryan McDonald', 'Geoffrey Hinton']
        assert _deglue_concatenated_author_names(names) == names

    def test_short_lists_untouched(self):
        names = ['LeCun', 'McDonald']
        assert _deglue_concatenated_author_names(names) == names

    def test_compare_authors_accepts_glued_record(self):
        cited = ['Pedregosa, Fabian', 'Varoquaux, Gael', 'Gramfort, Alexandre', 'Michel, Vincent']
        match, message = compare_authors(cited, [{'name': n} for n in self.GLUED])
        assert match, message


# --------------------------------------------------------------------------
# Year: any known version of the matched work
# --------------------------------------------------------------------------

RESNET_S2 = {
    'title': 'Deep Residual Learning for Image Recognition',
    'year': 2015,
    'publicationDate': '2015-12-10',
    'venue': 'Computer Vision and Pattern Recognition',
    'externalIds': {'ArXiv': '1512.03385', 'DOI': '10.1109/cvpr.2016.90'},
}
VIT_S2 = {
    'title': 'An Image is Worth 16x16 Words',
    'year': 2020,
    'publicationDate': '2020-10-22',
    'venue': 'International Conference on Learning Representations',
    'externalIds': {'ArXiv': '2010.11929'},
}


class TestKnownVersionYears:
    def test_doi_year_and_preprint_year(self):
        years = known_version_years(RESNET_S2, 'CVPR')
        assert {2015, 2016} <= years

    def test_published_year_after_preprint_needs_published_citation(self):
        assert 2021 in known_version_years(VIT_S2, 'ICLR')
        assert 2021 not in known_version_years(VIT_S2, 'arXiv preprint arXiv:2010.11929')
        assert 2021 not in known_version_years(VIT_S2, None)

    def test_unrelated_number_in_doi_is_not_a_year(self):
        record = {'year': 2015, 'externalIds': {'DOI': '10.1000/abc.1999.123'}}
        assert known_version_years(record) == {2015}

    def test_non_record_input(self):
        assert known_version_years(None) == set()

    def test_published_year_of_preprint_dated_record_is_not_flagged(self):
        context = {'record': RESNET_S2, 'cited_venue': 'CVPR'}
        assert validate_year(2016, 2015, use_flexible_validation=True, context=context) is None

    def test_year_outside_every_version_still_flagged(self):
        context = {'record': RESNET_S2, 'cited_venue': 'CVPR'}
        warning = validate_year(2019, 2015, use_flexible_validation=True, context=context)
        assert warning is not None
        assert warning.get('warning_type') == 'year'
        assert '2019' in warning['warning_details'] and '2015' in warning['warning_details']

    def test_without_record_a_two_year_gap_still_warns(self):
        warning = validate_year(2017, 2015, use_flexible_validation=True, context={})
        assert warning is not None and warning.get('warning_type') == 'year'

    def test_one_year_gap_is_accepted_for_every_source(self):
        # Semantic Scholar uses flexible validation; CrossRef/OpenAlex the
        # plain tolerance. Both now accept +/-1 year.
        assert validate_year(2016, 2015, use_flexible_validation=True, context={}) is None
        assert validate_year(2014, 2015, use_flexible_validation=True, context={}) is None
        assert validate_year(2016, 2015) is None


# --------------------------------------------------------------------------
# A failed lookup is "could not check", never "not found"
# --------------------------------------------------------------------------

REFERENCE = {
    'title': 'A mathematical theory of communication',
    'authors': ['Shannon, Claude E.'],
    'year': 1963,
}

OPENALEX_WORK = {
    'id': 'https://openalex.org/W1',
    'doi': None,
    'title': 'A Mathematical Theory of Communication',
    'display_name': 'A Mathematical Theory of Communication',
    'publication_year': 1948,
    'authorships': [{'author': {'display_name': 'Claude E. Shannon'}}],
    'primary_location': {
        'landing_page_url': 'https://example.org/shannon',
        'source': {'display_name': 'Bell System Technical Journal'},
    },
    'open_access': {'is_oa': False},
    'locations': [],
    'ids': {'openalex': 'https://openalex.org/W1'},
}

CROSSREF_WORK = {
    'DOI': '10.1002/j.1538-7305.1948.tb01338.x',
    'title': ['A Mathematical Theory of Communication'],
    'author': [{'given': 'Claude E.', 'family': 'Shannon'}],
    'container-title': ['Bell System Technical Journal'],
    'published-print': {'date-parts': [[1948, 7]]},
    'URL': 'https://doi.org/10.1002/j.1538-7305.1948.tb01338.x',
    'type': 'journal-article',
}


class TestOpenAlexLookup:
    def test_failed_search_is_reported_as_api_failure(self, monkeypatch):
        checker = OpenAlexReferenceChecker()

        def failing_search(query, year=None, limit=5):
            checker._note_lookup_failure('title search: rate limited or unavailable')
            return []

        monkeypatch.setattr(checker, '_search_works_uncached', failing_search)
        data, errors, url = checker.verify_reference(dict(REFERENCE))
        assert data is None and url is None
        assert [e.get('error_type') for e in errors] == ['api_failure']
        assert 'OpenAlex API failed' in errors[0]['error_details']

    def test_empty_answer_is_plain_not_found(self, monkeypatch):
        checker = OpenAlexReferenceChecker()
        monkeypatch.setattr(checker, '_search_works_uncached', lambda *a, **k: [])
        assert checker.verify_reference(dict(REFERENCE)) == (None, [], None)

    def test_failed_search_is_not_cached_as_no_results(self, monkeypatch):
        checker = OpenAlexReferenceChecker()
        checker.cache_dir = '/nonexistent-cache-dir'
        stored = []

        def failing_search(query, year=None, limit=5):
            checker._note_lookup_failure('title search: rate limited or unavailable')
            return []

        monkeypatch.setattr(checker, '_search_works_uncached', failing_search)
        monkeypatch.setattr('refchecker.utils.cache_utils.cached_api_response', lambda *a, **k: None)
        monkeypatch.setattr('refchecker.utils.cache_utils.cache_api_response', lambda *a, **k: stored.append(a))
        assert checker.search_works('some title', 2020) == []
        assert stored == []

        monkeypatch.setattr(checker, '_search_works_uncached', lambda *a, **k: [])
        assert checker.search_works('some title', 2020) == []
        assert len(stored) == 1

    def test_failure_state_is_per_thread(self):
        checker = OpenAlexReferenceChecker()
        checker._reset_lookup_failures()
        worker = threading.Thread(target=lambda: checker._note_lookup_failure('other reference'))
        worker.start()
        worker.join()
        assert checker._lookup_failure_count() == 0

    def test_title_search_retried_without_year_filter(self, monkeypatch):
        checker = OpenAlexReferenceChecker()
        calls = []

        def search(query, year=None, limit=5):
            calls.append(year)
            return [] if year else [dict(OPENALEX_WORK)]

        monkeypatch.setattr(checker, 'search_works', search)
        data, errors, _url = checker.verify_reference(dict(REFERENCE))
        assert calls == [1963, None]
        assert data is not None
        # The wrong year is REPORTED (with both years) instead of hiding the work.
        year_notes = [e for e in errors if e.get('warning_type') == 'year']
        assert len(year_notes) == 1
        assert '1963' in year_notes[0]['warning_details'] and '1948' in year_notes[0]['warning_details']
        assert not [e for e in errors if e.get('error_type')]

    def test_match_exposes_common_record_fields(self, monkeypatch):
        checker = OpenAlexReferenceChecker()
        monkeypatch.setattr(checker, 'search_works', lambda *a, **k: [dict(OPENALEX_WORK)])
        reference = dict(REFERENCE, year=1948)
        data, errors, _url = checker.verify_reference(reference)
        assert errors == []
        assert data['authors'] == [{'name': 'Claude E. Shannon'}]
        assert data['year'] == 1948
        assert data['venue'] == 'Bell System Technical Journal'


class TestCrossRefLookup:
    def test_failed_search_is_reported_as_api_failure(self, monkeypatch):
        checker = CrossRefReferenceChecker()

        def failing_search(*args, **kwargs):
            checker._note_lookup_failure('title search: rate limited or unavailable')
            return []

        monkeypatch.setattr(checker, '_search_works_uncached', failing_search)
        monkeypatch.setattr(checker, '_search_works_bibliographic_uncached', failing_search)
        data, errors, url = checker.verify_reference(dict(REFERENCE))
        assert data is None and url is None
        assert [e.get('error_type') for e in errors] == ['api_failure']
        assert 'CrossRef API failed' in errors[0]['error_details']

    def test_empty_answer_is_plain_not_found(self, monkeypatch):
        checker = CrossRefReferenceChecker()
        monkeypatch.setattr(checker, '_search_works_uncached', lambda *a, **k: [])
        monkeypatch.setattr(checker, '_search_works_bibliographic_uncached', lambda *a, **k: [])
        assert checker.verify_reference(dict(REFERENCE)) == (None, [], None)

    def test_title_search_retried_without_year_filter(self, monkeypatch):
        checker = CrossRefReferenceChecker()
        calls = []

        def search(query, year=None, limit=5):
            calls.append(year)
            return [] if year else [dict(CROSSREF_WORK)]

        monkeypatch.setattr(checker, 'search_works', search)
        data, errors, _url = checker.verify_reference(dict(REFERENCE))
        assert calls[:2] == [1963, None]
        assert data is not None and data.get('year') == 1948
        assert 'year' in [e.get('warning_type') for e in errors]
        assert not [e for e in errors if e.get('error_type')]


# --------------------------------------------------------------------------
# Semantic Scholar: per-thread failure flags, suspect single-record matches
# --------------------------------------------------------------------------

GAN_REFERENCE = {
    'title': 'Generative adversarial nets',
    'authors': ['Goodfellow, Ian', 'Pouget-Abadie, Jean', 'Mirza, Mehdi'],
    'year': 2014,
    'venue': 'Advances in Neural Information Processing Systems',
}
GAN_JUNK_RECORD = {
    'paperId': 'junk',
    'title': 'Generative adversarial nets',
    'year': 2018,
    'venue': '',
    'authors': [{'name': 'A. Unrelated'}, {'name': 'B. Person'}],
    'externalIds': {'CorpusId': 1},
    'url': 'https://www.semanticscholar.org/paper/junk',
}
GAN_REAL_RECORD = {
    'paperId': 'real',
    'title': 'Generative Adversarial Nets',
    'year': 2014,
    'venue': 'Neural Information Processing Systems',
    'authors': [
        {'name': 'I. Goodfellow'}, {'name': 'Jean Pouget-Abadie'}, {'name': 'Mehdi Mirza'},
    ],
    'externalIds': {'CorpusId': 2},
    'url': 'https://www.semanticscholar.org/paper/real',
}


class TestSemanticScholarMatching:
    def test_failure_flags_are_per_thread(self):
        checker = NonArxivReferenceChecker()
        checker._api_failed = False
        checker._failure_reason = None

        def other_reference():
            checker._api_failed = True
            checker._failure_reason = 'rate_limited_or_timeout'

        worker = threading.Thread(target=other_reference)
        worker.start()
        worker.join()
        assert checker._api_failed is False
        assert checker._failure_reason is None

    def test_no_cited_author_in_record(self):
        check = NonArxivReferenceChecker._no_cited_author_in_record
        assert check(['Goodfellow, Ian'], [{'name': 'A. Unrelated'}])
        assert not check(['Goodfellow, Ian'], [{'name': 'I. Goodfellow'}])
        # Nothing to compare: not evidence of a wrong record.
        assert not check([], [{'name': 'A. Unrelated'}])
        assert not check(['et al'], [{'name': 'A. Unrelated'}])
        assert not check(['Goodfellow, Ian'], [])

    def test_title_match_by_other_authors_replaced_by_search_result(self, monkeypatch):
        checker = NonArxivReferenceChecker()
        monkeypatch.setattr(checker, 'match_paper_by_title', lambda *_a, **_k: dict(GAN_JUNK_RECORD))
        monkeypatch.setattr(
            checker, 'search_paper',
            lambda *_a, **_k: [dict(GAN_JUNK_RECORD), dict(GAN_REAL_RECORD)],
        )
        data, errors, _url = checker.verify_reference(dict(GAN_REFERENCE))
        assert data is not None and data.get('paperId') == 'real'
        assert not [e for e in errors if e.get('error_type') == 'author']
        assert not [e for e in errors if e.get('warning_type') == 'year']

    def test_title_match_kept_when_search_has_nothing_better(self, monkeypatch):
        checker = NonArxivReferenceChecker()
        monkeypatch.setattr(checker, 'match_paper_by_title', lambda *_a, **_k: dict(GAN_JUNK_RECORD))
        monkeypatch.setattr(checker, 'search_paper', lambda *_a, **_k: [dict(GAN_JUNK_RECORD)])
        data, errors, _url = checker.verify_reference(dict(GAN_REFERENCE))
        # A genuinely wrong author list is still reported.
        assert data is not None and data.get('paperId') == 'junk'
        assert [e for e in errors if e.get('error_type') == 'author']


# --------------------------------------------------------------------------
# Hybrid checker: second opinion, wrong-paper guard, OpenReview failures
# --------------------------------------------------------------------------

class _Stub:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def verify_reference(self, reference):
        self.calls += 1
        return self.result


def _hybrid(**checkers):
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        checker = EnhancedHybridReferenceChecker(
            enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False,
        )
    for name in ('local_db', 'semantic_scholar', 'crossref', 'openalex', 'dblp',
                 'acl_anthology', 'paperclip', 'openreview', 'arxiv_citation',
                 'official_proceedings', 'institutional_reports'):
        setattr(checker, name, checkers.get(name))
    return checker


ATLAS_REFERENCE = {
    'title': 'Observation of a new particle in the search for the Standard Model Higgs boson '
             'with the ATLAS detector at the LHC',
    'authors': ['Aad, G.', 'et al'],
    'year': 2012,
    'venue': 'Physics Letters B',
}
ATLAS_DISPUTED = (
    {'title': ATLAS_REFERENCE['title'], 'year': 2012, 'paperId': 'partial',
     'authors': [{'name': 'R. Aben'}, {'name': 'L. J. Beemster'}]},
    [{'error_type': 'author', 'error_details': 'Author 1 mismatch',
      'ref_authors_correct': 'R. Aben, L. J. Beemster'}],
    'https://www.semanticscholar.org/paper/partial',
)
ATLAS_AGREEING = (
    {'title': ATLAS_REFERENCE['title'], 'year': 2012, 'doi': '10.1016/j.physletb.2012.08.020',
     'authors': [{'name': 'G. Aad'}, {'name': 'T. Abajyan'}]},
    [],
    'https://doi.org/10.1016/j.physletb.2012.08.020',
)


def _classic(year, venue, errors):
    title = 'Imaginary structure of an example acid'
    return ({'title': title, 'year': year, 'venue': venue, 'authors': [{'name': 'Jane Roe'}, {'name': 'John Doe'}]}, errors, f'https://example.org/{year}')


CLASSIC_REFERENCE = {'title': 'Imaginary structure of an example acid', 'authors': ['Roe, Jane', 'Doe, John'], 'year': 1953, 'venue': 'J Example Stud'}
_OTHER_VENUE = {'warning_type': 'venue', 'warning_details': 'Venue mismatch:\n cited: J Example Stud\n actual: Annals of Examples'}


def _other_year(year):
    return {'warning_type': 'year', 'warning_details': 'Year mismatch', 'ref_year_correct': str(year)}


class TestHybridSecondOpinion:
    @pytest.mark.parametrize('found', [
        _classic(1956, 'Annals of Examples', [_other_year(1956), _OTHER_VENUE]),   # a reprint
        _classic(1953, 'J Exampel Stud', [_OTHER_VENUE]),                          # misspelled in one index
        _classic(1956, 'J Example Stud', [_other_year(1956)]),                     # wrong year in one index
    ])
    def test_a_reprint_or_index_fault_is_not_held_against_a_correct_citation(self, found):
        agreeing = _classic(1953, 'J Example Stud', [])
        checker = _hybrid(semantic_scholar=_Stub(found), openalex=_Stub(agreeing))
        result, _incomplete = checker._verify_non_arxiv_parallel(dict(CLASSIC_REFERENCE), [], [])
        assert result == agreeing
        # Nobody holds an agreeing record: the difference is reported.
        checker = _hybrid(semantic_scholar=_Stub(found), openalex=_Stub((None, [], None)))
        assert checker._verify_non_arxiv_parallel(dict(CLASSIC_REFERENCE), [], [])[0] == found

    def test_a_year_one_off_does_not_ask_further_sources(self):
        found, other = _classic(1954, 'J Example Stud', [_other_year(1954)]), _Stub(None)
        checker = _hybrid(semantic_scholar=_Stub(found), openalex=other)
        assert checker._verify_non_arxiv_parallel(dict(CLASSIC_REFERENCE), [], [])[0] == found
        assert other.calls == 0

    def test_agreeing_source_wins_over_disputed_first_match(self):
        checker = _hybrid(semantic_scholar=_Stub(ATLAS_DISPUTED), openalex=_Stub(ATLAS_AGREEING))
        result, _incomplete = checker._verify_non_arxiv_parallel(dict(ATLAS_REFERENCE), [], [])
        data, errors, url = result
        assert errors == []
        assert url == ATLAS_AGREEING[2]

    def test_disputed_match_reported_when_no_source_agrees(self):
        checker = _hybrid(semantic_scholar=_Stub(ATLAS_DISPUTED), openalex=_Stub((None, [], None)))
        result, _incomplete = checker._verify_non_arxiv_parallel(dict(ATLAS_REFERENCE), [], [])
        data, errors, url = result
        assert url == ATLAS_DISPUTED[2]
        assert [e.get('error_type') for e in errors] == ['author']

    def test_clean_first_match_does_not_consult_other_sources(self):
        openalex = _Stub(ATLAS_DISPUTED)
        checker = _hybrid(semantic_scholar=_Stub(ATLAS_AGREEING), openalex=openalex)
        result, _incomplete = checker._verify_non_arxiv_parallel(dict(ATLAS_REFERENCE), [], [])
        assert result[1] == []
        assert openalex.calls == 0

    def test_identifier_anchored_dispute_is_reported_directly(self):
        # The citation's own DOI selected the record: the author error stands.
        reference = dict(ATLAS_REFERENCE, doi='10.1016/j.physletb.2012.08.020')
        anchored = (
            dict(ATLAS_DISPUTED[0], externalIds={'DOI': '10.1016/j.physletb.2012.08.020'}),
            ATLAS_DISPUTED[1],
            ATLAS_DISPUTED[2],
        )
        openalex = _Stub(ATLAS_AGREEING)
        checker = _hybrid(semantic_scholar=_Stub(anchored), openalex=openalex)
        result, _incomplete = checker._verify_non_arxiv_parallel(reference, [], [])
        assert [e.get('error_type') for e in result[1]] == ['author']
        assert openalex.calls == 0


def test_wrong_paper_guard_counts_non_latin_author_names():
    checker = _hybrid()
    record = {'title': 'GAN（Generative Adversarial Nets）', 'year': 2017,
              'authors': [{'name': '柴田 淳司'}]}
    assert checker._is_wrong_paper_match(dict(GAN_REFERENCE), record, [], 'openalex')


def test_wrong_paper_guard_keeps_matching_record():
    checker = _hybrid()
    assert not checker._is_wrong_paper_match(dict(GAN_REFERENCE), dict(GAN_REAL_RECORD), [], 'semantic_scholar')


class _OpenReviewStub:
    def __init__(self, result):
        self.result = result

    def verify_reference_by_search(self, reference):
        return self.result


def test_unreadable_openreview_search_hit_is_a_failed_lookup_not_a_verdict():
    result = (None, [{'error_type': 'unverified', 'error_details': 'Paper not found on OpenReview'}],
              'https://openreview.net/forum?id=abc')
    checker = _hybrid(openreview=_OpenReviewStub(result))
    data, errors, url, success, failure_type, detail = checker._try_openreview_search(dict(GAN_REFERENCE))
    assert not success
    assert data is None and errors == [] and url is None
    assert failure_type == 'other'
    assert 'could not be retrieved' in detail


def test_openreview_search_match_still_returned():
    result = ({'title': 'Generative adversarial nets'}, [], 'https://openreview.net/forum?id=abc')
    checker = _hybrid(openreview=_OpenReviewStub(result))
    data, errors, url, success, failure_type, _detail = checker._try_openreview_search(dict(GAN_REFERENCE))
    assert success and data and failure_type == 'none'


# --------------------------------------------------------------------------
# Venue comparison
# --------------------------------------------------------------------------

NAACL_FULL = 'North American Chapter of the Association for Computational Linguistics'
EMNLP_FULL = 'Conference on Empirical Methods in Natural Language Processing'


@pytest.mark.parametrize('cited, actual', [
    ('Proceedings of the 2019 Conference of the North American Chapter of the Association for '
     'Computational Linguistics: Human Language Technologies, Volume 1 (Long and Short Papers)', NAACL_FULL),
    ('NAACL-HLT', NAACL_FULL),
    ('NAACL', NAACL_FULL),
    ('EMNLP', EMNLP_FULL),
    ('Proc. EMNLP', EMNLP_FULL),
    ('LICS', 'Logic in Computer Science'),
    ('ICML', 'International Conference on Machine Learning'),
    ('CVPR', 'IEEE Conference on Computer Vision and Pattern Recognition'),
    ('The Lancet', 'Lancet'),
    ('Lancet (London, England)', 'The Lancet'),
    ('Bioinformatics', 'Bioinformatics (Oxford, England)'),
    ('Neurocomputing', 'Neurocomputing Journal'),
    ('Proceedings of the National Academy of Sciences',
     'Proceedings of the National Academy of Sciences of the United States of America'),
    # Journal abbreviations (order, initials, run-together words, qualifiers).
    ('Br J Surg', 'Journal of British Surgery'),
    ('Ann NY Acad Sci', 'Annals of the New York Academy of Sciences'),
    ('J Neurooncol', 'Journal of Neuro-Oncology'),
    ('Spine (Phila Pa 1976)', 'Spine'),
    ('ScientificWorldJournal', 'Scientific World Journal'),
    ('Am J Hosp Palliat Care', 'American Journal of Hospice and Palliative Medicine®'),
    ('J R Stat Soc Ser C Appl Stat', 'Applied Statistics'),
])
def test_same_venue_named_differently_is_not_a_mismatch(cited, actual):
    assert not are_venues_substantially_different(cited, actual)


@pytest.mark.parametrize('cited, actual', [
    # A shared capitalised first word is not a shared acronym.
    ('Nature', 'Nature Methods'),
    ('Nature', 'Nature Communications'),
    ('Science', 'Science Advances'),
    ('Cell', 'Cell Reports'),
    ('Circulation', 'Circulation Research'),
    ('Neural Computation', 'Neural Networks'),
    ('Annals of Statistics', 'Annals of Probability'),
    # ... and neither is a shared publisher prefix.
    ('IEEE Transactions on Robotics', 'IEEE Transactions on Automatic Control'),
    ('ACM Computing Surveys', 'ACM Transactions on Graphics'),
    ('Mind', 'The Philosophy of Artificial Intelligence'),
    # ... and an abbreviation that leaves a word of the other name uncovered.
    ('J Am Coll Radiol', 'Radiology'),
    ('Ann Surg', 'Ann Surg Oncol'),
    ('Lancet', 'Lancet Oncol'),
    ('JAMA', 'JAMA Surg'),
    ('Cardiovasc Intervent Radiol', 'J Am Coll Radiol'),
])
def test_different_venues_are_reported(cited, actual):
    assert are_venues_substantially_different(cited, actual)


# --------------------------------------------------------------------------
# Group-only authorship
# --------------------------------------------------------------------------

MEMBER_LIST = [{'name': 'Theo Vos'}, {'name': 'Amanuel Alemu Abajobir'}, {'name': 'Christopher J L Murray'}]


@pytest.mark.parametrize('group', [
    'ATLAS Collaboration',
    'GBD 2016 Disease and Injury Incidence and Prevalence Collaborators',
    'The Cancer Genome Atlas Research Network',
])
def test_group_only_citation_is_not_an_author_mismatch(group):
    match, message = compare_authors([group], MEMBER_LIST)
    assert match, message


def test_individual_author_still_compared_against_member_list():
    assert not compare_authors(['John Smith'], MEMBER_LIST)[0]
    # A two-word personal name that merely ends in a group-like word.
    assert not compare_authors(['Jane Network'], MEMBER_LIST)[0]


def test_different_group_names_still_mismatch():
    assert not compare_authors(['CMS Collaboration'], [{'name': 'ATLAS Collaboration'}])[0]


# --------------------------------------------------------------------------
# Spelling-only differences (capitals, diacritics, hyphens, country suffix)
# --------------------------------------------------------------------------

@pytest.mark.parametrize('cited, actual', [
    ('Proc Natl Acad Sci U S A', 'Proceedings of the National Academy of Sciences'),
    ('Proc Natl Acad Sci USA', 'Proceedings of the National Academy of Sciences'),
    ('Endocrinologia, diabetes y nutricion', 'Endocrinología, Diabetes y Nutrición'),
    ('Laryngorhinootologie', 'Laryngo-Rhino-Otologie'),
    ('Zeitschrift fur Physik', 'Zeitschrift für Physik'),
])
def test_venue_spelling_variants_are_not_a_mismatch(cited, actual):
    assert not are_venues_substantially_different(cited, actual)


def test_country_suffix_does_not_hide_a_different_venue():
    assert are_venues_substantially_different('Annalen der Physik', 'Annalen der Chemie')
    assert are_venues_substantially_different(
        'Proc Natl Acad Sci U S A', 'Journal of the American Chemical Society')


def test_record_names_in_capitals_match_the_cited_names():
    cited = ['Louis K.C. Chan', 'Narasimhan Jegadeesh', 'Josef Lakonishok']
    record = [{'name': 'LOUIS K. C. CHAN'}, {'name': 'NARASIMHAN JEGADEESH'}, {'name': 'JOSEF LAKONISHOK'}]
    match, message = compare_authors(cited, record)
    assert match, message


def test_record_names_in_capitals_still_detect_a_wrong_author():
    cited = ['Robert Shiller', 'Narasimhan Jegadeesh', 'Josef Lakonishok']
    record = [{'name': 'LOUIS K. C. CHAN'}, {'name': 'NARASIMHAN JEGADEESH'}, {'name': 'JOSEF LAKONISHOK'}]
    assert not compare_authors(cited, record)[0]


def test_short_given_name_with_omitted_middle_initial_matches():
    assert is_name_match('Christopher M. Bishop', 'Chris Bishop')
    assert is_name_match('Chris Bishop', 'Christopher M. Bishop')
    match, message = compare_authors(['Bishop, Christopher M.'], [{'name': 'Chris Bishop'}])
    assert match, message


def test_different_given_name_with_middle_initial_still_differs():
    assert not is_name_match('Christopher M. Bishop', 'Carl Bishop')
    assert not is_name_match('Christopher M. Bishop', 'Christine Bishop')


# --------------------------------------------------------------------------
# Placeholder titles, damaged names, list conjunctions
# --------------------------------------------------------------------------

@pytest.mark.parametrize('title', ['Unknown Title', 'Title Unknown', 'Untitled', 'N/A', '[No title]'])
def test_placeholder_titles_are_recognised(title):
    assert is_placeholder_title(title)


@pytest.mark.parametrize('title', ['Unknown Pleasures of Deep Learning', 'Attention is all you need', 'Untitled Goose Game: a study'])
def test_real_titles_are_not_placeholders(title):
    assert not is_placeholder_title(title)


def test_placeholder_title_never_matches_a_record():
    assert calculate_title_similarity('Unknown Title', 'Title Unknown') == 0.0
    assert calculate_title_similarity('Unknown Title', 'Unknown Title') == 0.0
    record = {'title': 'Title Unknown', 'publication_year': 2020}
    assert find_best_match([record], 'Unknown Title', 2020, []) == (None, 0)


def test_html_entities_and_mojibake_in_names_are_repaired():
    assert repair_author_name_encoding('Marco d&apos;Amore') == "Marco d'Amore"
    assert repair_author_name_encoding('J\u00c3\u00bcrgen M\u00c3\u00bcller') == 'J\u00fcrgen M\u00fcller'
    # Correct names are left alone.
    assert repair_author_name_encoding('Fran\u00e7ois Chollet') == 'Fran\u00e7ois Chollet'
    match, message = compare_authors(['Marco d&apos;Amore', 'Jane Roe'], [{'name': "Marco d'Amore"}, {'name': 'Jane Roe'}])
    assert match, message
    match, message = compare_authors(['J\u00c3\u00bcrgen M\u00c3\u00bcller'], [{'name': 'J\u00fcrgen M\u00fcller'}])
    assert match, message


def test_list_conjunction_is_not_part_of_the_last_author():
    assert parse_authors_with_initials('Yan Liu, Wei Zhang, and Shuo Shang') == ['Yan Liu', 'Wei Zhang', 'Shuo Shang']
    assert parse_authors_with_initials('Andy Anderson, and Andrew Ng') == ['Andy Anderson', 'Andrew Ng']


# --------------------------------------------------------------------------
# Non-paper-source detection must not key on a word in the title
# --------------------------------------------------------------------------

def _entry(title, venue='', url='', error_type='unverified'):
    return {
        'error_type': error_type,
        'error_details': 'Paper not found by any checker',
        'ref_title': title,
        'ref_venue_cited': venue,
        'ref_url_cited': url,
        'original_reference': {'title': title, 'venue': venue, 'url': url},
    }


@pytest.mark.parametrize('title, venue', [
    ('MedQA: A dataset for medical question answering', 'Applied Sciences'),
    ('ACID: Aerial-captured image dataset for scene understanding', 'CVPR'),
    ('SoftwareKG: a knowledge graph of software mentions', ''),
    ('Architectural Styles and the Design of Network-based Software Architectures', ''),
    ('A survey of documentation practices in machine learning', 'NeurIPS'),
])
def test_marker_word_in_a_paper_title_is_not_a_non_paper_source(title, venue):
    from refchecker.core.hallucination_policy import _detect_non_paper_source
    assert _detect_non_paper_source(_entry(title, venue)) is None


def test_paper_with_repository_link_and_academic_venue_is_still_a_paper():
    from refchecker.core.hallucination_policy import _detect_non_paper_source
    entry = _entry('MedQA: A dataset for medical question answering', 'Applied Sciences',
                   'https://github.com/someone/medqa')
    assert _detect_non_paper_source(entry) is None


@pytest.mark.parametrize('title, venue, url', [
    ('Some model weights and dataset release', '', 'https://huggingface.co/datasets/org/name'),
    ('fastlib: software release v2', 'GitHub repository', 'https://github.com/org/fastlib'),
    ('Adult census income', 'UCI Machine Learning Repository', ''),
])
def test_actual_resources_are_still_recognised(title, venue, url):
    from refchecker.core.hallucination_policy import _detect_non_paper_source
    result = _detect_non_paper_source(_entry(title, venue, url))
    assert result is not None and result['verdict'] == 'UNLIKELY'


# --------------------------------------------------------------------------
# OpenReview: blocked lookup vs. missing forum
# --------------------------------------------------------------------------

class _Resp:
    def __init__(self, status_code, payload=None, text=''):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = {}

    def json(self):
        return self._payload


OPENREVIEW_REFERENCE = {
    'title': 'An Adaptive Half-Space Projection Method',
    'authors': ['Yutong Dai'],
    'year': 2023,
    'url': 'https://openreview.net/forum?id=KBhSyBBeeO',
}


def _openreview_checker(monkeypatch, responder):
    from refchecker.checkers.openreview_checker import OpenReviewReferenceChecker
    checker = OpenReviewReferenceChecker()
    monkeypatch.setattr(checker, '_respectful_request', lambda url, **_k: responder(url))
    return checker


def test_blocked_openreview_lookup_is_an_api_failure_not_a_missing_paper(monkeypatch):
    checker = _openreview_checker(monkeypatch, lambda url: _Resp(403))
    data, errors, url = checker.verify_reference(dict(OPENREVIEW_REFERENCE))
    assert data is None and url is None
    assert [e['error_type'] for e in errors] == ['api_failure']


def test_browser_verification_page_is_an_api_failure(monkeypatch):
    challenge = '<html><head><title>Verifying your browser</title></head><body></body></html>'

    def responder(url):
        if 'api' in url:
            return _Resp(403)
        return _Resp(200, text=challenge)

    checker = _openreview_checker(monkeypatch, responder)
    _data, errors, _url = checker.verify_reference(dict(OPENREVIEW_REFERENCE))
    assert [e['error_type'] for e in errors] == ['api_failure']


def test_unreachable_openreview_is_an_api_failure(monkeypatch):
    checker = _openreview_checker(monkeypatch, lambda url: None)
    _data, errors, _url = checker.verify_reference(dict(OPENREVIEW_REFERENCE))
    assert [e['error_type'] for e in errors] == ['api_failure']


def test_forum_id_that_does_not_exist_is_still_reported(monkeypatch):
    def responder(url):
        if 'api' in url:
            return _Resp(200, payload={'notes': []})
        return _Resp(404)

    checker = _openreview_checker(monkeypatch, responder)
    data, errors, url = checker.verify_reference(dict(OPENREVIEW_REFERENCE))
    assert data is None
    assert errors == [{'error_type': 'unverified', 'error_details': 'Paper not found on OpenReview'}]
    assert url == OPENREVIEW_REFERENCE['url']


def test_hybrid_treats_blocked_openreview_search_as_failed_lookup():
    result = (None, [{'error_type': 'api_failure', 'error_details': 'OpenReview lookup was blocked'}], None)
    checker = _hybrid(openreview=_OpenReviewStub(result))
    data, errors, url, success, failure_type, _detail = checker._try_openreview_search(dict(GAN_REFERENCE))
    assert not success and data is None and errors == [] and failure_type == 'other'


class TestTitleWordingWarning:
    """A swapped title word is reported; formatting differences are not."""

    @pytest.mark.parametrize('cited,matched,expected', [
        ('A* Search and Bound-Sensitive Heuristics towards Oversubscription Planning',
         'A* Search and Bound-Sensitive Heuristics for Oversubscription Planning',
         [('towards', 'for')]),
        ('Multi-Instance Causal Representation Learning for Instance Label Estimation',
         'Multi-Instance Causal Representation Learning for Instance Label Prediction',
         [('estimation', 'prediction')]),
        ('Person Re-Identification With Heterogeneous Local Graph Attention Networks',
         'Person Re-identification using Heterogeneous Local Graph Attention Networks',
         [('with', 'using')]),
    ])
    def test_substitution_is_found(self, cited, matched, expected):
        from refchecker.utils.text_utils import find_title_word_substitutions
        assert find_title_word_substitutions(cited, matched) == expected

    @pytest.mark.parametrize('cited,matched', [
        ('Attention is all you need', 'Attention Is All You Need.'),
        ('Deep learning: a review of methods', 'Deep learning'),
        ('Deep learning', 'Deep learning: a review of methods'),
        ('Pre-training of data sets for modelling', 'Pretraining of datasets for modeling'),
        ('Search with s = 8 $$ sqrts=8 $$ TeV pp collisions', 'Search with s = 8 TeV pp collisions'),
        ('{PyTorch} documentation', 'Redirecting'),
        ('Graph neural network for molecules', 'Graph neural networks for molecules'),
    ])
    def test_formatting_and_omissions_are_not_substitutions(self, cited, matched):
        from refchecker.utils.text_utils import find_title_word_substitutions
        assert find_title_word_substitutions(cited, matched) == []

    def _warn(self, cited, matched, errors):
        from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
        EnhancedHybridReferenceChecker._add_title_wording_warning(
            {'title': matched}, errors, {'title': cited})
        return errors

    def test_hybrid_adds_a_warning_not_an_error(self):
        errors = self._warn(
            'A* Search and Bound-Sensitive Heuristics towards Oversubscription Planning',
            'A* Search and Bound-Sensitive Heuristics for Oversubscription Planning', [])
        assert len(errors) == 1
        assert errors[0]['warning_type'] == 'title'
        assert 'error_type' not in errors[0]
        assert "'towards' vs 'for'" in errors[0]['warning_details']

    def test_hybrid_does_not_duplicate_an_existing_title_finding(self):
        existing = [{'error_type': 'title', 'error_details': 'Title mismatch'}]
        errors = self._warn(
            'A* Search and Bound-Sensitive Heuristics towards Oversubscription Planning',
            'A* Search and Bound-Sensitive Heuristics for Oversubscription Planning', list(existing))
        assert errors == existing

    def test_hybrid_is_silent_for_an_identical_title(self):
        assert self._warn('Attention is all you need', 'Attention Is All You Need', []) == []


class TestCitedDoiIdentity:
    """The cited DOI is checked even when the title matched somewhere."""

    def _run(self, verified, errors, reference, unregistered=False):
        from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
        checker = EnhancedHybridReferenceChecker.__new__(EnhancedHybridReferenceChecker)
        with patch('refchecker.utils.doi_utils.doi_is_unregistered',
                   return_value=unregistered) as lookup:
            checker._add_cited_doi_identity_error(verified, errors, reference)
        return errors, lookup

    def test_doi_of_another_work_is_an_identifier_error(self):
        errors, lookup = self._run(
            {'title': 'DenseCLIP: Language-Guided Dense Prediction', 'DOI': '10.1109/CVPR52688.2022.01755'},
            [{'error_type': 'title', 'error_details': 'Title mismatch'},
             {'error_type': 'author', 'error_details': 'no matching authors'}],
            {'title': 'Structure-Aware Transformer for Graph Representation Learning',
             'doi': '10.1109/cvpr52688.2022.01755'})
        doi_errors = [e for e in errors if e.get('error_type') == 'doi']
        assert len(doi_errors) == 1
        assert 'belongs to a different work' in doi_errors[0]['error_details']
        assert 'DenseCLIP' in doi_errors[0]['error_details']
        lookup.assert_not_called()

    @pytest.mark.parametrize('cited_title,matched_title,errors', [
        # a typo in the title: same work
        ('Observation of Grvaitational Waves from a Binary Black Hole Merger',
         'Observation of Gravitational Waves from a Binary Black Hole Merger',
         [{'error_type': 'title', 'error_details': 'Title mismatch'}]),
        # a translated title with the right authors: same work
        ('Critical Discourse Analysis and Social Thought',
         'El analisis critico del discurso y el pensamiento social',
         [{'error_type': 'title', 'error_details': 'Title mismatch'}]),
        # right title, wrong authors: an author problem, not a DOI problem
        ('Robust Dynamic Radiance Fields', 'Robust Dynamic Radiance Fields',
         [{'error_type': 'author', 'error_details': 'no matching authors'}]),
    ])
    def test_same_work_under_the_cited_doi_is_not_a_doi_error(self, cited_title, matched_title, errors):
        before = list(errors)
        result, lookup = self._run(
            {'title': matched_title, 'DOI': '10.1103/physrevlett.116.061102'},
            errors, {'title': cited_title, 'doi': '10.1103/PhysRevLett.116.061102'})
        assert result == before
        lookup.assert_not_called()

    def test_confirmed_doi_adds_nothing(self):
        errors, lookup = self._run(
            {'title': 'Deep learning', 'externalIds': {'DOI': '10.1038/NATURE14539'}},
            [], {'title': 'Deep learning', 'doi': '10.1038/nature14539'})
        assert errors == []
        lookup.assert_not_called()

    def test_made_up_doi_is_reported_when_the_record_cannot_confirm_it(self):
        errors, lookup = self._run(
            {'title': 'Maximum Spatial Perturbation Consistency', 'externalIds': {'ArXiv': '2203.12707'}},
            [], {'title': 'Maximum Spatial Perturbation Consistency',
                 'url': 'https://doi.org/10.8888/conf/2839881'}, unregistered=True)
        assert [e.get('error_type') for e in errors] == ['doi']
        assert 'does not exist' in errors[0]['error_details']
        lookup.assert_called_once_with('10.8888/conf/2839881')

    def test_resolvable_or_uncheckable_doi_is_not_reported(self):
        errors, _ = self._run(
            {'title': 'Some paper', 'externalIds': {'ArXiv': '2203.12707'}},
            [], {'title': 'Some paper', 'doi': '10.1109/cvpr.2022.1'}, unregistered=False)
        assert errors == []

    def test_existing_doi_finding_and_unverified_are_left_alone(self):
        for existing in ([{'warning_type': 'doi', 'warning_details': 'x'}],
                         [{'error_type': 'unverified', 'error_details': 'x'}]):
            errors, lookup = self._run(
                {'title': 'Some paper'}, list(existing),
                {'title': 'Some paper', 'doi': '10.8888/conf/2839881'}, unregistered=True)
            assert errors == existing
            lookup.assert_not_called()

    def test_arxiv_doi_is_left_to_the_arxiv_checks(self):
        errors, lookup = self._run(
            {'title': 'Some paper'}, [],
            {'title': 'Some paper', 'doi': '10.48550/arXiv.2203.12707'}, unregistered=True)
        assert errors == []
        lookup.assert_not_called()

    def test_only_a_definitive_404_counts_as_unregistered(self):
        from refchecker.utils import doi_utils
        doi_utils._UNREGISTERED_DOI_CACHE.clear()
        response = MagicMock()
        for status, expected in ((404, True), (302, False), (429, False), (503, False)):
            doi_utils._UNREGISTERED_DOI_CACHE.clear()
            response.status_code = status
            with patch('requests.head', return_value=response):
                assert doi_utils.doi_is_unregistered('10.8888/conf/2839881') is expected
        doi_utils._UNREGISTERED_DOI_CACHE.clear()
        with patch('requests.head', side_effect=OSError('network down')):
            assert doi_utils.doi_is_unregistered('10.8888/conf/2839881') is False
        doi_utils._UNREGISTERED_DOI_CACHE.clear()

