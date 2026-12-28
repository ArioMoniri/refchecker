"""Titles read from the record of the cited DOI. All citations are invented."""

from unittest.mock import Mock, patch

import pytest

from refchecker.checkers.crossref import CrossRefReferenceChecker
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.core import research_export as rx
from refchecker.utils.doi_title_repair import (
    MIN_SIMILARITY, NOTE_TEXT, SequenceMatcher, find_title_repair, restore_parsed_fields, wording_differences,
)

DOI = '10.5555/example.1'
TITLE = 'Outcomes of imaginary shunt placement in a fictional cohort'
RAW = f'Alder B, Birch C. {TITLE}. J Example Radiol. 2015;10(2):100-5. doi:{DOI}'


def _record(**changes):
    record = {
        'DOI': DOI, 'title': [TITLE], 'container-title': ['Journal of Example Radiology'],
        'short-container-title': ['J Example Radiol'],
        'author': [{'given': 'Ann B.', 'family': 'Alder'}, {'given': 'C.', 'family': 'Birch'}],
        'issued': {'date-parts': [[2015, 2]]}, 'volume': '10', 'page': '100-105', 'type': 'journal-article',
    }
    record.update(changes)
    return record


def _reference(**changes):
    reference = {'title': 'Alder B, Birch C', 'authors': ['Alder B', 'Birch C'], 'year': 2015, 'venue': 'J Example Radiol',
                 'journal': 'J Example Radiol', 'doi': DOI, 'url': '', 'raw_text': RAW}
    reference.update(changes)
    return reference


def _hybrid(work=None, search=(), **sources):
    with patch.object(EnhancedHybridReferenceChecker, '_initialize_checker', return_value=None):
        checker = EnhancedHybridReferenceChecker(enable_openalex=False, enable_crossref=False, enable_arxiv_citation=False)
    crossref = CrossRefReferenceChecker()
    crossref._get_work_by_doi_uncached = lambda doi: work if doi.lower() == DOI else None
    crossref._search_works_uncached = lambda *args, **kwargs: list(search)
    crossref._search_works_bibliographic_uncached = lambda *args, **kwargs: []
    checker.crossref = crossref
    for name, source in sources.items():
        setattr(checker, name, source)
    return checker


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    # One monkeypatch for all: a test that patches requests.get again is then
    # undone in the right order, and the stand-in never outlives the test.
    monkeypatch.setattr('requests.get', Mock(side_effect=AssertionError('network')))
    monkeypatch.setattr('requests.head', Mock(side_effect=AssertionError('network')))
    monkeypatch.setattr(EnhancedHybridReferenceChecker, '_cross_verify_secondary', Mock())


def _codes(errors):
    return [e.get('error_type') or e.get('warning_type') or e.get('info_type') for e in errors]


def test_a_bad_parse_is_repaired_and_the_title_error_dropped():
    reference = _reference()
    data, errors, _url = _hybrid(_record()).verify_reference(reference)
    assert _codes(errors) == ['title_repaired_from_doi']
    assert errors[0]['info_details'] == NOTE_TEXT and errors[0]['original_title'] == 'Alder B, Birch C'
    assert (reference['title'], reference['title_as_parsed']) == (TITLE, 'Alder B, Birch C')
    assert reference['title_repair_doi'] == DOI and reference['title_repair_match'] == 'exact'
    assert reference['raw_text'] == RAW

    row = rx.build_reference_row({}, 1, reference, errors, None, data, reference['_source_trace'])
    assert (row['outcome'], row['verdict'], row['flagged']) == ('verified', 'verified', False)
    assert (row['ref_title'], row['title_as_parsed'], row['title_repaired_from_doi']) == (TITLE, 'Alder B, Birch C', True)
    assert row['info_codes'] == ['title_repaired_from_doi'] and row['title_similarity'] == 1.0


def test_an_empty_title_is_filled_from_the_record():
    reference = _reference(title='')
    _data, errors, _url = _hybrid(_record()).verify_reference(reference)
    assert _codes(errors) == ['title_repaired_from_doi'] and reference['title'] == TITLE


def test_verifying_twice_gives_the_same_result():
    checker, reference = _hybrid(_record()), _reference()
    first = checker.verify_reference(reference)
    stored = rx.reference_input(reference)
    assert stored['title'] == 'Alder B, Birch C' and 'title_repaired_from_doi' not in stored
    second = checker.verify_reference(reference)
    assert first[1] == second[1]
    replayed = rx.reference_from_row({'reference_input': stored})
    assert checker.verify_reference(replayed)[1] == first[1]
    restore_parsed_fields(reference)
    assert reference['title'] == 'Alder B, Birch C' and 'title_as_parsed' not in reference


def test_other_findings_still_run():
    raw = RAW.replace('Birch C', 'Dogwood X')
    reference = _reference(title='Alder B, Dogwood X', authors=['Alder B', 'Dogwood X'], raw_text=raw)
    _data, errors, _url = _hybrid(_record()).verify_reference(reference)
    assert sorted(_codes(errors)) == ['author', 'title_repaired_from_doi']


def test_authors_spoiled_by_the_parse_are_read_again_from_the_citation():
    reference = _reference(title='shunt placement', authors=['Alder B', 'Birch C. Outcomes of imaginary'],
                           venue='in a fictional cohort. J Example Radiol')
    _data, errors, _url = _hybrid(_record()).verify_reference(reference)
    assert _codes(errors) == ['title_repaired_from_doi']
    assert reference['authors'] == ['Alder B', 'Birch C'] and reference['venue'] == 'J Example Radiol'


def test_a_different_wording_is_still_reported():
    title = 'Heuristics for imaginary shunt placement planning in a large fictional patient cohort study'
    cited = title.replace('Heuristics for', 'Heuristics towards')
    similarity = SequenceMatcher(None, title.lower(), cited.lower(), autojunk=False).ratio()
    assert similarity >= MIN_SIMILARITY
    reference = _reference(raw_text=f'Alder B, Birch C. {cited}. J Example Radiol. 2015;10(2):100-5.')
    _data, errors, _url = _hybrid(_record(title=[title])).verify_reference(reference)
    assert _codes(errors) == ['title_repaired_from_doi', 'title']
    assert 'towards' in errors[1]['warning_details']
    assert reference['title_repair_match'] == 'fuzzy' and reference['title_repair_similarity'] < 1


def _outcome(cited, record_title, parsed=None):
    raw = f'Alder B, Birch C. {cited}. J Example Radiol. 2015;10(2):100-5. doi:{DOI}'
    reference = _reference(title=cited if parsed is None else parsed, raw_text=raw)
    data, errors, _url = _hybrid(_record(title=[record_title])).verify_reference(reference)
    return reference, errors, rx.build_reference_row({}, 1, reference, errors, None, data, reference['_source_trace'])


CHANGED_WORDS = [
    ('Outcomes of imaginary shunt placement in fictional women', 'Outcomes of imaginary shunt placement in fictional men'),
    ('Outcomes of an imaginary shunt in a large invented cohort of adults', 'Outcomes of an imaginary stent in a large invented cohort of adults'),
    ('Outcomes of prednisone in a long fictional cohort of patients', 'Outcomes of prednisolone in a long fictional cohort of patients'),
    ('Efficacy of cefotaxime for imaginary infection after surgery', 'Efficacy of cefuroxime for imaginary infection after surgery'),
    ('Imaginary renal artery stenosis in fictional patients', 'Imaginary renal artery stenoses in fictional patients'),
]


@pytest.mark.parametrize('cited,record_title', CHANGED_WORDS)
def test_a_title_that_was_read_correctly_is_never_replaced(cited, record_title):
    reference, errors, row = _outcome(cited, record_title)
    assert _codes(errors) == ['title'] and 'error_type' in errors[0]
    assert (row['verdict'], row['ref_title'], row['title_repaired_from_doi']) == ('verified_with_errors', cited, False)
    assert reference['title'] == cited


@pytest.mark.parametrize('cited,record_title', CHANGED_WORDS)
def test_every_changed_word_is_reported_after_a_repair(cited, record_title):
    _reference_, errors, row = _outcome(cited, record_title, parsed='Alder B, Birch C')
    if 'title_repaired_from_doi' not in _codes(errors):
        assert row['verdict'] == 'verified_with_errors'
        return
    assert _codes(errors) == ['title_repaired_from_doi', 'title']
    old, new = next((a, b) for a, b in zip(cited.split(), record_title.split()) if a != b)
    assert f"'{old}' vs '{new}'" in errors[1]['warning_details']
    assert row['verdict'] == 'verified_with_warnings' and row['title_similarity'] < 1


def test_a_similar_stretch_holds_no_author_initial():
    title = 'Long imaginary outcomes of fictional shunt placement and embolization in children with disease'
    reference, _errors, _row = _outcome(title.replace('children', 'adults'), title, parsed='Alder B, Birch C')
    assert reference['title_citation_text'].startswith('Long imaginary')


def test_a_very_long_text_is_not_searched():
    assert _refused(raw_text=f'Alder B. {"imaginary words " * 400} {TITLE}. 2015')
    assert _refused(_record(title=['ab ba ' * 3000]), raw_text=RAW)


def _refused(record=None, **changes):
    return find_title_repair(_reference(**changes), record or _record()) is None


def test_the_reference_case_is_accepted():
    assert not _refused()


@pytest.mark.parametrize('title', ['Imaginarily fictionalised', 'Shunts in cohorts x'[:19]])
def test_short_titles_are_not_used(title):
    raw = f'Alder B, Birch C. {title}. J Example Radiol. 2015;10:1.'
    assert len(title.split()) < 3 or len(title) < 20
    assert _refused(_record(title=[title]), raw_text=raw)


def test_no_listed_author_in_the_citation():
    # The rejected shortcut: the right title and year with the wrong authors.
    assert _refused(raw_text=RAW.replace('Alder B, Birch C', 'Dogwood X, Elm Y'))


def test_an_author_name_inside_the_title_or_after_it_does_not_count():
    title = 'The Alder shunt in a fictional cohort of patients'
    record = _record(title=[title])
    assert _refused(record, raw_text=f'Dogwood X, Elm Y. {title}. J Example Radiol. 2015;10:1.')
    assert _refused(record, raw_text=f'Dogwood X, Elm Y. {title}. Alder J Radiol. 2015;10:1.')


def test_volume_page_and_a_coauthor_are_not_enough():
    raw = 'Birch C, Dogwood X. A wholly different invented study of barriers. J Example Radiol. 2015;10(2):100-5.'
    assert _refused(raw_text=raw)


@pytest.mark.parametrize('year,accepted', [(2014, True), (2016, True), (2013, False), (2017, False), (None, False)])
def test_year(year, accepted):
    raw = RAW.replace('2015', str(year)) if year else RAW.replace('2015;', '')
    assert _refused(year=year, raw_text=raw) is not accepted


def test_a_record_without_a_year_or_authors():
    assert _refused(_record(issued={}))
    assert _refused(_record(author=[]))


def test_similarity_boundary():
    # 40 letters in five words; replacing letters lowers the ratio in known steps.
    title = 'abcdefgh ijklmnop qrstuvwx yzabcdef ghijklmn opqrstuv'
    for wrong, accepted in ((4, True), (5, False)):
        words = title.split()
        cited = ' '.join(word[:-1] + '\u00f8' if index < wrong else word for index, word in enumerate(words))
        ratio = SequenceMatcher(None, title, cited, autojunk=False).ratio()
        assert (ratio >= 0.92) is accepted, ratio
        assert _refused(_record(title=[title]), raw_text=f'Alder B. {cited}. J Example. 2015;1:1.') is not accepted


def test_whole_words_only():
    title = 'Results of an invented shunt'
    assert not _refused(_record(title=[title]), raw_text=f'Alder B. {title}. J Example. 2015;1:1.')
    assert _refused(_record(title=[title]), raw_text='Alder B. Results of an invented shunting operation in many fictional people. J Example. 2015;1:1.')


@pytest.mark.parametrize('changes', [
    {'raw_text': ''}, {'raw_text_synthesized': True},
])
def test_only_the_source_text_counts(changes):
    assert _refused(**changes)


@pytest.mark.parametrize('prefix', ['Erratum to: ', 'Correction to ', 'Comment on ', 'Reply to ', 'Re: ',
                                    'Author reply: ', "Authors' reply: ", 'Discussion of: ', 'Late ', 'Long-term '])
def test_notices_about_a_work_are_not_the_work(prefix):
    assert _refused(raw_text=RAW.replace(TITLE, prefix + TITLE))


@pytest.mark.parametrize('record_title,cited', [
    ('A phase 2 trial of imaginary shunts in a fictional cohort', 'A phase 3 trial of imaginary shunts in a fictional cohort'),
    ('Type II imaginary shunts in a large fictional cohort of adults', 'Type III imaginary shunts in a large fictional cohort of adults'),
    ('Imaginary shunts with barrier placement in a large fictional patient cohort',
     'Imaginary shunts without barrier placement in a large fictional patient cohort'),
    ('Portal hypertension after imaginary shunts in a fictional cohort',
     'Portal hypotension after imaginary shunts in a fictional cohort'),
])
def test_a_changed_number_or_negation_is_another_title(record_title, cited):
    assert _refused(_record(title=[record_title]), raw_text=RAW.replace(TITLE, cited))


def test_a_longer_cited_title_is_another_title():
    longer = f'{TITLE}: ten year follow up results'
    assert _refused(title=longer, raw_text=RAW.replace(TITLE, longer))
    for tail in (' after ten years of follow up', ' today', ' II', ': ten-year results of the FABLE trial', '. Part 2'):
        assert _refused(raw_text=RAW.replace(TITLE, TITLE + tail)), tail


def test_a_subtitle_the_record_keeps_apart_is_the_same_title():
    raw = RAW.replace(TITLE, f'{TITLE}: ten-year results')
    assert _refused(raw_text=raw)
    assert not _refused(_record(subtitle=['ten-year results']), raw_text=raw)


def test_the_record_must_be_the_cited_doi():
    # compare_dois() accepts a DOI that is a prefix of the other; a repair does not.
    checker = _hybrid()
    assert not checker.would_repair_title(_reference(doi='10.5555/example'), dict(_record(), doi=DOI))
    assert checker.would_repair_title(_reference(), dict(_record(), doi=DOI))


def test_no_repair_when_the_doi_lookup_fails():
    checker = _hybrid()
    checker.crossref.get_work_by_doi = lambda doi: checker.crossref._note_lookup_failure('DOI lookup: rate limited')
    checker.retry_base_delay = 0
    reference = _reference()
    with patch('refchecker.checkers.enhanced_hybrid_checker.time.sleep'):
        data, errors, _url = checker.verify_reference(reference)
    assert data is None and reference['title'] == 'Alder B, Birch C'
    row = rx.build_reference_row({}, 1, reference, errors, None, data, reference['_source_trace'])
    assert row['outcome'] == 'indeterminate'


@pytest.mark.parametrize('cited,record,differ', [
    ('randomised care of a tumour', 'randomized care of a tumor', []),
    ('placement & care', 'placement and care', []), ('placement and care', 'placement &amp; care', []),
    ('randomised male rats', 'randomized female rats', [('male', 'female')]),
    ('shunt', 'shunts', [('shunt', 'shunts')]), ('four rats', 'for rats', [('four', 'for')]),
    ('shunts and care', 'shunts care', [('and', '')]),
])
def test_spelling_variants_are_not_wording_differences(cited, record, differ):
    assert wording_differences(cited, record) == differ


def test_a_repair_reports_no_spelling_variant():
    cited = 'Outcomes of randomised imaginary shunt placement & care in a fictional tumour cohort'
    record = 'Outcomes of randomized imaginary shunt placement and care in a fictional tumor cohort'
    _data, errors, _url = _hybrid(_record(title=[record])).verify_reference(_reference(raw_text=RAW.replace(TITLE, cited)))
    assert _codes(errors) == ['title_repaired_from_doi']
