"""Citation check: reading documents, linking citations, passages and quotes."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'fixtures'))

from claims_support import MANUSCRIPT, SOURCES, TITLES, make_pdf, references  # noqa: E402
from refchecker.claims import tiers  # noqa: E402
from refchecker.claims.document import SentenceLocator, build_sentences, document_from_pdf, document_from_text  # noqa: E402
from refchecker.claims.markers import find_mentions  # noqa: E402
from refchecker.claims.passages import PassageIndex  # noqa: E402
from refchecker.claims.quotes import find_quote  # noqa: E402

REFS = [
    {'title': 'Synthetic study number one of outcomes', 'authors': ['Jane Roe', 'Max Doe', 'Ann Poe'], 'year': 2020},
    {'title': 'Synthetic study number two of outcomes', 'authors': ['Max Doe'], 'year': 2021},
    {'title': 'Synthetic study number three of outcomes', 'authors': ['Roe J'], 'year': 2020},
    {'title': 'Synthetic study number four of outcomes', 'authors': ['van der Berg, K', 'Doe M'], 'year': 2019},
    {'title': 'Synthetic study number five of outcomes', 'authors': ['Ann Poe'], 'year': '2018a'},
    {'title': 'Synthetic study number six of outcomes', 'authors': ['Ann Poe'], 'year': '2018b'},
]


def linked(text, refs=REFS):
    document = document_from_text(text)
    scan = find_mentions(document, refs)
    return scan, [(mention.marker, mention.refs, [item['reason'] for item in mention.unresolved]) for mention in scan.mentions]


def sentences(text, refs=REFS):
    document = document_from_text(text)
    scan = find_mentions(document, refs)
    return [s.text for s in build_sentences(document, [(m.start, m.end) for m in scan.mentions])]


# --- citations -------------------------------------------------------------

def test_bracket_lists_ranges_and_spans():
    scan, found = linked('Mortality fell in adults [1,2]. It rose [1]\u2013[3] again. Then it fell [4-6] and rose [2, 5].')
    assert scan.style == 'bracket'
    assert [row[1] for row in found] == [[0, 1], [0, 1, 2], [3, 4, 5], [1, 4]]


def test_bracket_ignores_intervals_equations_and_entries_beyond_the_list():
    _scan, found = linked('Scores in [0, 1] rose [1]. See Eq. [4] too. The 95% CI [2, 5] held in men [2]. Others agree [3] and [9].')
    assert [row[0] for row in found] == ['[1]', '[2]', '[3]', '[9]']
    assert found[-1][1:] == ([], ['no_entry'])


def test_superscripts_after_the_full_stop_and_exponents():
    scan, found = linked('Mortality fell.\u2074,\u2075 It rose\u00b9\u207b\u00b3 in 10\u2076 cells of 5 cm\u00b2 and x\u00b2 each. Then it stopped.\u2076 Next.')
    assert scan.style == 'superscript'
    assert [row[1] for row in found] == [[3, 4], [0, 1, 2], [5]]


def test_paren_style_skips_enumerations_equations_and_statistics():
    scan, found = linked('(1) We propose a method. Mortality fell (1) in men (2, 3) and women (4). It rose (5) too (6). '
                         'Eq. (3) holds. The value 3.4 (2) was low (4) here.')
    assert scan.style == 'paren'
    assert [row[0] for row in found] == ['(1)', '(2, 3)', '(4)', '(5)', '(6)', '(4)']


def test_author_year_groups_narratives_and_ambiguity():
    scan, found = linked('Mortality fell (Roe et al., 2020; Doe, 2021). See (e.g., van der Berg & Doe, 2019). Per Poe (2018a, b) it rose. '
                         'In (March 2020) nothing. Poe (2018) said so. As Smith et al. (2020) put it, no.')
    assert scan.style == 'author-year'
    assert [(row[1], row[2]) for row in found] == [([0, 1], []), ([3], []), ([4, 5], []), ([], ['ambiguous']), ([], ['no_entry'])]


def test_alpha_keys_are_exact_or_unresolved():
    scan, found = linked('Fell [Roe20], [RDP20] and [BD19]. Later [Doe21] and [Poe18a]. More [Poe18].')
    assert scan.style == 'alpha-key'
    assert [row[1] for row in found] == [[2], [0], [3], [1], [4], []]
    assert found[-1][2] == ['ambiguous']


def test_latex_keys():
    refs = [{**ref, 'bibtex_key': f'k{index}'} for index, ref in enumerate(REFS)]
    text = ('\\documentclass{article}\\begin{document}\n\\section{Introduction}\nMortality fell~\\cite{k0,k2}. '
            'It rose \\citep[see][p.~2]{k1}. Nothing \\cite{missing}.\n\\begin{table}x \\cite{k3}\\end{table}\n\\end{document}')
    scan, found = linked(text, refs)
    assert scan.style == 'latex-key'
    assert [(row[1], row[2]) for row in found] == [([0, 2], []), ([1], []), ([], ['no_entry'])]


@pytest.mark.parametrize('text, reason', [
    ('', 'no_text'),
    ('A paper without any citation at all, only prose.', 'no_citations'),
    ('Mortality fell [1]. It rose [2].', 'too_few'),
    ('A [1] b [2] c [3] d [4]. Roe (2020) e. Doe (2021) f. Berg (2019) g.', 'mixed'),
])
def test_abstains_with_a_reason_and_no_links(text, reason):
    scan, found = linked(text)
    assert (scan.abstained, scan.reason, found) == (True, reason, [])


def test_numbers_follow_the_printed_list_when_an_entry_is_missing():
    # The checker merged or missed entry 2; positions alone would link [3] to the wrong work.
    refs = [ref for index, ref in enumerate(references()) if index != 1]
    document = document_from_text(MANUSCRIPT)
    scan = find_mentions(document, refs)
    assert scan.numbering == 'printed'
    by_marker = {mention.marker: mention for mention in scan.mentions}
    assert by_marker['[3]'].refs == [1] and refs[1]['title'] == TITLES[2]
    assert by_marker['[2]'].refs == [] and by_marker['[2]'].unresolved[0]['reason'] == 'no_entry'


# --- sentences and geometry ------------------------------------------------

def test_sentence_boundaries():
    assert sentences('Mortality fell in adults.[3] It rose by 1.5 mg, i.e. slightly, see Fig. 2 and Roe et al. [1]. Dr. J. Roe agreed. '
                     'Well. [2] The end [4].') == [
        'Mortality fell in adults.[3]', 'It rose by 1.5 mg, i.e. slightly, see Fig. 2 and Roe et al. [1].', 'Dr. J. Roe agreed.',
        'Well. [2]', 'The end [4].']


def test_contents_page_does_not_cut_the_body():
    text = ('Contents\nIntroduction\nReferences\n\nIntroduction\nMortality fell [1]. It rose [2]. It stopped [3].\n' + 'More prose here. ' * 30
            + '\nReferences\n[1] Roe J. One. 2020.\n[2] Doe M. Two. 2021.\n[3] Roe J. Three. 2020.\n')
    document = document_from_text(text)
    assert 'It stopped [3].' in document.text and 'Doe M. Two' not in document.text
    assert [number for number, _ in document.entries] == [1, 2, 3]


def test_tables_and_captions_are_left_out():
    document = document_from_text('Results\nMortality fell [1].\n\nTable 1. Values cited in [2].\n\nA 1.2 (0.3) 4 5.6 7\n\nFigure 2 shows that it rose [3].')
    assert '[2]' not in document.text and '5.6' not in document.text
    assert 'Figure 2 shows that it rose [3].' in document.text


def test_pdf_superscripts_headers_and_rectangles():
    pages = [['Introduction', 'Mortality fell in adults^1,2^ and the rate', 'rose again.^3^ The next sen-',
              'tence is here^1-3^ and', 'it ends on'],
             ['the next page^4^ now. Mortality fell in adults once more.'],
             ['Last page.']]
    data = make_pdf(pages)
    # Place the header line in the page margin.
    import pymupdf
    pdf = pymupdf.open(stream=data, filetype='pdf')
    for page in pdf:
        page.insert_text((72, 30), 'J Example Stud 2020 page %d' % (page.number + 1), fontsize=8)
    document = document_from_pdf(pdf.tobytes())
    assert 'J Example Stud 2020' not in document.text
    scan = find_mentions(document, references())
    assert scan.style == 'superscript'
    assert [mention.refs for mention in scan.mentions] == [[0, 1], [2], [0, 1, 2], [3]]
    found = [s for s in build_sentences(document) if s.text.startswith('The next sentence')][0]
    rects = document.rects(found.start, found.end)
    assert {rect['page'] for rect in rects} == {1, 2}
    assert all(0 <= rect['x0'] < rect['x1'] <= 1 and 0 <= rect['y0'] < rect['y1'] <= 1 for rect in rects)
    # Two sentences with the same opening words have their own rectangles.
    first, second = [s for s in build_sentences(document) if s.text.startswith('Mortality fell in adults')]
    assert document.rects(first.start, first.end)[0]['page'] == 1
    assert document.rects(second.start, second.end)[0]['page'] == 2


def test_locator_accepts_exact_matches_only():
    pdf = document_from_pdf(make_pdf([['Mortality fell in adults with sepsis.', 'It rose in children.']]))
    locator = SentenceLocator(pdf)
    page, rects = locator.locate('It rose in children.')
    assert page == 1 and rects
    assert locator.locate('Mortality fell in adults with sepsis after treatment.') == (None, [])
    assert locator.locate('It rose in children.') == (None, [])   # there is no second occurrence


# --- passages --------------------------------------------------------------

def test_passages_are_deterministic_and_leave_out_the_reference_list():
    document = document_from_text(SOURCES[1])
    first = PassageIndex(document).select('Alpha lowered 30-day mortality')
    second = PassageIndex(document_from_text(SOURCES[1])).select('Alpha lowered 30-day mortality')
    assert first == second
    assert any('Alpha lowered 30-day mortality' in passage.text for passage in first)
    assert not any('Another synthetic work' in passage.text for passage in first)
    assert [passage.start for passage in first] == sorted(passage.start for passage in first)
    assert all(document.text[p.start:p.end] == p.text for p in first)


def test_a_shared_number_raises_a_passage_and_ties_go_to_the_earlier_one():
    text = '\n\n'.join(f'Results\nDose response was seen at {dose} mg in the group. ' + 'Filler words follow here. ' * 40 for dose in (10, 20, 20, 30))
    index = PassageIndex(document_from_text(text))
    passages = index.select('Dose response at 20 mg')
    best = max(passages, key=lambda passage: (passage.score, -passage.start))
    assert '20 mg' in best.text
    ties = [p for p in passages if '20 mg' in p.text]
    assert len({p.score for p in ties}) == 1 and best == ties[0]


def test_no_shared_word_gives_no_passage():
    assert PassageIndex(document_from_text(SOURCES[1])).select('Quantum chromodynamics 30') == []


# --- quotes ----------------------------------------------------------------

SOURCE = ('In adults, mortality was not lower (HR 0.95, 95% CI 0.80 to 1.12, p < 0.05) with a mortal-\nity change of \u22123 points at 10\u00b2 units. '
          'The e\ufb00ect was 1.5 mg per day \u2014 \u201csmall\u201d by any measure.')


@pytest.mark.parametrize('quote', [
    'mortality was not lower (HR 0.95, 95% CI 0.80', 'with a mortality change of -3 points at 10^2', 'The effect was 1.5 mg per day',
    '1.5 mg per day - "small" by any measure', 'IN ADULTS, MORTALITY WAS NOT LOWER',
])
def test_quotes_found_despite_typography(quote):
    span = find_quote(quote, SOURCE)
    assert span is not None
    assert SOURCE[span[0]:span[1]]


@pytest.mark.parametrize('quote', [
    'mortality was lower (HR 0.95, 95% CI',            # dropped "not"
    '95% CI 0.80 to 1.12, p > 0.05',                   # other comparator
    '95% CI 0.80 to 1.12, p < 005',                    # lost decimal point
    'The effect was 15 mg per day',                    # lost decimal point
    'with a mortality change of 3 points',             # lost sign
    '3 points at 10^2 units. The',                     # sign cut off at the edge
    'change of -3 points at 102 units',                # exponent read as digits
    'mortality was not ... 95% CI 0.80 to 1.12',       # ellipsis
    'was not lower (HR',                               # too short
    'In adults, mortality was not low',                # ends inside a word
    'In adults, mortality was not lower than expected',  # prefix match only
    'lower (HR 0.95, 95% CI 0.80 to 1',                # ends inside a number
])
def test_quotes_that_must_not_match(quote):
    assert find_quote(quote, SOURCE) is None


# --- tiers -----------------------------------------------------------------

with open(os.path.join(os.path.dirname(__file__), '..', 'fixtures', 'citation_tiers.json'), encoding='utf-8') as _handle:
    TIER_CASES = json.load(_handle)


@pytest.mark.parametrize('case', TIER_CASES, ids=[case['name'] for case in TIER_CASES])
def test_tiers_follow_the_status_the_app_shows(case):
    row = tiers.existence_row(case['reference'], True)
    assert (row['status'], row['tier'], row['reason']) == (case['status'], case['tier'], case.get('reason'))


def test_tier_rows_list_differences_and_the_existing_correction_only():
    reference = {'title': 'Synthetic wrk', 'authors': ['Jane Roe'], 'year': 2020, 'status': 'error', 'matched_database': 'Crossref',
                 'errors': [{'error_type': 'title', 'error_details': 'Title mismatch', 'cited_value': 'Synthetic wrk',
                             'actual_value': 'Synthetic work', 'ref_title_correct': 'Synthetic work'}]}
    row = tiers.existence_row(reference)
    assert row['issues'] == [{'severity': 'error', 'field': 'title', 'detail': 'Title mismatch', 'cited': 'Synthetic wrk', 'found': 'Synthetic work'}]
    assert row['database'] == 'Crossref' and row['corrected']['title'] == 'Synthetic work' and row['corrected']['changed'] == ['title']
    assert tiers.existence_row({'status': 'unverified', 'errors': [{'error_type': 'unverified'}]})['corrected'] is None
    assert row['retracted'] is None      # not checked is not "not retracted"


def test_a_name_and_year_before_a_number_is_not_a_second_style():
    text = ('Roe et al. (2020) [1] found less. Doe et al. (2021) [2] found more. Poe et al. (2018) [5] agreed. Mortality fell [1]. '
            'It rose [2]. It stopped [3].')
    scan, found = linked(text)
    assert scan.style == 'bracket' and [row[1] for row in found] == [[0], [1], [4], [0], [1], [2]]


def test_table_rows_read_as_text_are_counted_not_checked():
    from refchecker.claims.pipeline import scan as scan_paper
    text = 'Mortality fell [1]. It rose [2]. It stopped [3].\n\nMethod A [4] 24.6 39.9 and more words here\n\nTable 1. Values from [5].\n\nThe rate was 0.5 (0.3 to 0.9) and 3.4 in [6].'
    result = scan_paper(document_from_text(text), REFS)
    assert len(result.units) == 4 and result.in_tables == 2


def test_prose_with_many_numbers_is_kept():
    text = 'Results\nThe odds were\n0.5 (0.3 to 0.9), 0.7 (0.4 to 1.1) and 3.4 (2.2 to 5.0)\nin the three groups [1].'
    assert '0.7 (0.4 to 1.1) and 3.4' in document_from_text(text).text
