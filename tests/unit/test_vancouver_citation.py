"""Vancouver citation strings: the right title, or none. All citations are invented."""

import time

import pytest

from refchecker.core.bulk_pipeline import _parse_citation_string
from refchecker.utils.plaintext_reference_parser import _strip_outer_quotes, parse_citation_string
from refchecker.utils.reference_fixups import fixup_reference_fields
from refchecker.utils.vancouver_citation import is_author_list, is_group_name, parse_vancouver

TITLE = 'Outcomes of imaginary shunt placement in a fictional cohort'
TAIL = ' J Example Radiol. 2015;10(2):100-5.'
T = f'{TITLE}.{TAIL}'

REPORTED = [
    ('Alder B, Birch C. Response after repeated imaginary therapy performed “on demand” in a fictional cohort.' + TAIL,
     'Response after repeated imaginary therapy performed “on demand” in a fictional cohort', ['Alder B', 'Birch C']),
    ('Alder B. “Post-close” imaginary haemostasis using a fictional device: a prospective audit.' + TAIL,
     '“Post-close” imaginary haemostasis using a fictional device: a prospective audit', ['Alder B']),
    ('Alder B, Birch C, et al. FABLE guidelines: 7. Rating the quality of imaginary evidence.' + TAIL,
     'FABLE guidelines: 7. Rating the quality of imaginary evidence', ['Alder B', 'Birch C', 'et al']),
    ('Alder B, Birch C, For the FABLE Trial Investigators, et al. ' + T, TITLE,
     ['Alder B', 'Birch C', 'FABLE Trial Investigators', 'et al']),
    ('Alder B, Birch Oak C, Cedar D, Fable IVL Collaborators*. ' + T, TITLE,
     ['Alder B', 'Birch Oak C', 'Cedar D', 'Fable IVL Collaborators']),
    ('Alder1 B, Birch C, Cedar3 D. ' + T, TITLE, ['Alder B', 'Birch C', 'Cedar D']),
    ('Alder-Beech F, Birch NB, Cedar DM 3rd, Dogwood GS. ' + T, TITLE,
     ['Alder-Beech F', 'Birch NB', 'Cedar DM 3rd', 'Dogwood GS']),
    ('Alder ML, Birch T, vander Cedar MJ. ' + T, TITLE, ['Alder ML', 'Birch T', 'vander Cedar MJ']),
    ('Alder J-M, Le Birch A, d` Cedar L, Dogwood P, et al. ' + T, TITLE,
     ['Alder J-M', 'Le Birch A', "d' Cedar L", 'Dogwood P', 'et al']),
    ('Alder H, Birch G, Cedar C yong, Dogwood Y yu, Elm Y. ' + T, TITLE,
     ['Alder H', 'Birch G', 'Cedar C yong', 'Dogwood Y yu', 'Elm Y']),
    ('Alder B Birch C Cedar D Outcomes of imaginary shunt placement in a fictional cohort '
     'J Example Radiol 2015 10 2 100 105 10.9999/example.1', TITLE, ['Alder B', 'Birch C', 'Cedar D']),
    ('Alder F Birch M Cedar N [Evaluation of an imaginary barrier for a fictional cohort] '
     'J Example Radiol 2015 10 512 517', 'Evaluation of an imaginary barrier for a fictional cohort',
     ['Alder F', 'Birch M', 'Cedar N']),
    # controls
    ('Alder B, Birch C. ' + T, TITLE, ['Alder B', 'Birch C']),
    ('12. Alder B, Birch C. ' + T + ' Japanese.', TITLE, ['Alder B', 'Birch C']),
    ('Alder B, Birch C (2015) ' + T, TITLE, ['Alder B', 'Birch C']),
]


@pytest.mark.parametrize('text,title,authors', REPORTED, ids=[item[0][:45] for item in REPORTED])
def test_reported_strings(text, title, authors):
    reference = parse_citation_string(text)
    assert reference['title'] == title
    assert reference['authors'] == authors
    assert reference['venue'] == 'J Example Radiol'
    assert reference['year'] == 2015
    assert reference['extraction_confidence'] == 'low'
    # The shared post-parse fixups leave the result alone.
    before = dict(reference)
    fixup_reference_fields(reference)
    assert reference == before


def test_string_without_a_title_gives_no_title_but_keeps_the_doi():
    text = 'Alder D Birch A Cedar J FABLE Group J Example 2010 8 1 18 10.9999/example.2'
    reference = parse_citation_string(text)
    assert reference['title'] == ''
    assert reference['authors'] == ['Alder D', 'Birch A', 'Cedar J', 'FABLE Group']
    assert (reference['doi'], reference['year'], reference['venue']) == ('10.9999/example.2', 2010, 'J Example')

    combined = _parse_citation_string({'raw_text': text, 'title': '', 'authors': [], 'pmid': '1234567'})
    assert (combined['title'], combined['doi'], combined['year']) == ('', '10.9999/example.2', 2010)
    assert combined['pmid'] == '1234567'
    assert combined['extraction_confidence'] == 'low'


@pytest.mark.parametrize('title', [
    'Hepatitis B, protein C and factor V in a fictional cohort',
    'Working group consensus on imaginary shunts',
    'Imaginary shunts, collaborators and group care in a fictional cohort',
    'Imaginary shunts: part 2',
    'Imaginary shunts versus vitamin D: a trial',
    'Do imaginary shunts work? A fictional audit of outcomes',
    'Results of the FABLE Group trial in a fictional cohort',
    'Sepsis', 'Vitamin D', 'The FABLE trial',
])
def test_titles_that_must_survive(title):
    for authors in ('Alder B, Birch C. ', 'Alder B, Birch C, et al. '):
        assert parse_citation_string(authors + title + '.' + TAIL)['title'] == title


def test_quotes_that_hold_the_whole_title():
    assert parse_citation_string(f'Alder B, Birch C. “{TITLE}.”{TAIL}')['title'] == TITLE
    assert parse_citation_string(f'A. Alder, “{TITLE},” J Example Stud, vol. 3, pp. 1-5, 2015.')['title'] == TITLE
    assert parse_citation_string(f'A. Alder and B. Birch, "{TITLE}," in Example Conf, 2015.')['title'] == TITLE


def test_quoted_words_inside_a_title_in_other_layouts():
    reference = parse_citation_string('Alder B, Birch C (2015) “Post-close” haemostasis in a fictional cohort.' + TAIL)
    assert reference['title'] == '“Post-close” haemostasis in a fictional cohort'


@pytest.mark.parametrize('journal', [
    'N Engl J Med', 'Am J Roentgenol', 'AJR Am J Roentgenol', 'Eur J Radiol', 'Br J Surg', 'World J Surg', 'Int J Cardiol',
    'J Vasc Interv Radiol', 'Lancet', 'Br J Example Stud',
])
def test_the_whole_journal_name_leaves_a_run_together_title(journal):
    reference = parse_citation_string(f'Alder B Birch C Cedar D {TITLE} {journal} 2015 10 2 100 105')
    assert (reference['title'], reference['venue']) == (TITLE, journal)


@pytest.mark.parametrize('title', [
    'Guidelines of the FABLE Study Group', 'Consensus of the FABLE Group', 'The Fictional Stent Network',
    'Shunt Outcomes in the FABLE Consortium',
])
def test_a_title_that_ends_in_a_group_word_is_kept(title):
    reference = parse_citation_string(f'Alder B, Birch C. {title}.{TAIL}')
    assert (reference['title'], reference['venue']) == (title, 'J Example Radiol')
    # Before a further title, the same words are the group that wrote it.
    assert parse_citation_string(f'Alder B, Birch C. For the FABLE Study Group. {T}')['title'] == TITLE


def test_an_initiative_in_a_run_together_author_list():
    text = 'Elm E Alder DG Vander Birch JP FABLE Initiative The Strengthening of Imaginary Reporting of cohorts Lancet 2007 370 1453'
    reference = parse_citation_string(text)
    assert reference['title'] == 'The Strengthening of Imaginary Reporting of cohorts' and reference['authors'][-1] == 'FABLE Initiative'
    reference = parse_citation_string('Alder B Birch C Global Initiative for imaginary asthma in cohorts Lancet 2007 370 1453')
    assert reference['title'] == 'Global Initiative for imaginary asthma in cohorts'


@pytest.mark.parametrize('text,journal,year', [
    ('J Example Stud. 1999 Oct;34(10):1472-6', 'J Example Stud', 1999),
    ('Radiology. 1999 Jun;39(6):467-71', 'Radiology', 1999),
    ('J Example Stud. 2015;10(2):100-5. doi: 10.5555/x.1', 'J Example Stud', 2015),
])
def test_a_journal_and_place_alone_name_no_title_and_no_authors(text, journal, year):
    reference = parse_citation_string(text)
    assert (reference['title'], reference['authors'], reference['venue'], reference['year']) == ('', [], journal, year)


def _pasted(text):
    from refchecker.core.refchecker import ArxivReferenceChecker
    return ArxivReferenceChecker(llm_config={'disabled': True}).parse_references(text)


def test_a_list_of_two_numbered_references_is_split():
    for heading in ('', 'References\n'):
        references = _pasted(f'{heading}1. Alder B, Birch C. {T} doi:10.5555/e.1\n2. Roe J. Imaginary shunts, data on file, Example Medical, 2018.')
        assert [reference['authors'][0] for reference in references] == ['Alder B', 'Roe J']
        assert references[0]['title'] == TITLE and references[0]['year'] == 2015
    # A wrapped line that starts with a number is no second reference.
    wrapped = f'Alder B, Birch C. {TITLE}. J Example Radiol. 2015;10(2):100-5.\n2. Aufl.'
    assert len(_pasted(wrapped)) == 1


def test_one_pasted_citation_without_a_title_is_kept():
    for text, doi in ((f'Alder JR Birch GG J Example 1977 33 1 159 174 10.5555/2529310', '10.5555/2529310'),
                      ('Alder D Birch A Cedar J FABLE Group J Example 2010 8 1 18', '')):
        references = _pasted(text)
        assert len(references) == 1 and references[0]['title'] == '' and references[0]['doi'] == doi


@pytest.mark.parametrize('text', [
    'Alder B, Birch C.' + TAIL,
    'Alder B.' + TAIL,
    'Alder B, Birch C, FABLE Group. 2015;10(2):100-5.',
])
def test_journal_is_never_the_title(text):
    assert parse_citation_string(text)['title'] == ''


def test_given_name_first_and_year_layouts_are_left_to_the_general_parser():
    assert parse_vancouver('Ann Alder and Bob Birch. Imaginary shunts. In Example Conf, 2016.') is None
    assert parse_vancouver('Alder B, Birch C. 2016. Imaginary shunts. Example Conf.') is None
    reference = parse_citation_string('Ann Alder and Bob Birch. Imaginary shunts. In Example Conf, 2016.')
    assert (reference['title'], reference['authors']) == ('Imaginary shunts', ['Ann Alder', 'Bob Birch'])


def test_author_list_and_group_name_tests():
    assert is_author_list('Alder B, Birch C, Cedar D')
    assert not is_author_list('Vitamin D')
    assert not is_author_list('Hepatitis B, protein C and factor V in a fictional cohort')
    assert is_group_name('For the FABLE Trial Investigators')
    assert not is_group_name('Outcomes in a fictional working group')
    assert not is_group_name('Working group consensus on imaginary shunts')


@pytest.mark.parametrize('text,expected', [
    ('“Title of a work”', 'Title of a work'),
    ('“Post-close” haemostasis', '“Post-close” haemostasis'),
    ('Therapy “on demand”', 'Therapy “on demand”'),
    ('“Title without a close', 'Title without a close'),
    ('Title without an open”', 'Title without an open'),
])
def test_outer_quotes(text, expected):
    assert _strip_outer_quotes(text) == expected


@pytest.mark.parametrize('text', [
    'Alder B, ' * 160, 'Alder B ' * 180, 'A' * 1500, 'Aa' * 750, "d' " * 500, 'Alder-' * 250, 'The ' * 370 + 'Group',
    'Alder B, Birch C. ' + 'a: 7. ' * 240, '“' * 1500, 'Alder B, Birch C. [' + 'x ' * 740, 'et al ' * 250,
])
def test_untrusted_strings_parse_quickly(text):
    parse_vancouver('Alder B, Birch C. Known. J Example Radiol. 2015;1:1.')  # loads the journal catalogue
    started = time.perf_counter()
    parse_vancouver(text[:1500])
    assert time.perf_counter() - started < 0.25


def test_a_bare_doi_is_not_part_of_the_journal():
    reference = parse_citation_string(
        'Alder B. E., Birch G. (1994). Imaginary shunts in a fictional cohort. J. Example. 4, 270–363. 10.5555/ex.1380040406')
    assert (reference['venue'], reference['doi']) == ('J. Example', '10.5555/ex.1380040406')
