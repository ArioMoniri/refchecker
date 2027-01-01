"""Citations whose fields run together, as some deposited reference lists hold them. All citations are invented."""

import pytest

from refchecker.core.bulk_pipeline import _parse_citation_string
from refchecker.core.place_check import cited_place
from refchecker.utils.plaintext_reference_parser import parse_citation_string

TITLE = 'Outcomes of an imaginary graft in adults'


@pytest.mark.parametrize('text,journal,year', [
    (f'Alder B C, Birch D E.{TITLE} J Example Med 201525(3):123–130.', 'J Example Med', 2015),
    (f'Alder B C, Birch D E.{TITLE}.J Example Med 201525(3):123–130.', 'J Example Med', 2015),
    (f'Alder B C Birch D E {TITLE} J Example Med 201525(3):123–130.', 'J Example Med', 2015),
    (f'Alder B C, Birch D E, Cedar Fet al. {TITLE} Radiology 2012263(2, Suppl):401–408., discussion 408–409', 'Radiology', 2012),
    (f'Alder B C, Birch D E; FABLE Investigators.{TITLE} N Engl J Med 2010362(6):494–503.', 'N Engl J Med', 2010),
    (f'Alder B C.{TITLE} J Example Med 199918304401–408.', 'J Example Med', 1999),
    (f'Alder BC, Birch DE, Jr.{TITLE} Blood 1361217–12182020', 'Blood', 2020),
    (f'Example Foundation.{TITLE} Am J Kidney Dis 200648(Suppl 1):S176–S247.', 'Am J Kidney Dis', 2006),
])
def test_the_fields_are_told_apart(text, journal, year):
    found = parse_citation_string(text)
    assert (found['title'], found['journal'], found['year']) == (TITLE, journal, year)
    assert found['authors'] and found['raw_text'] == text


def test_the_place_is_kept_when_it_can_be_told():
    original = {'title': '', 'raw_text': f'Alder B C, Birch D E.{TITLE} J Example Med 201525(3):123–130.'}
    place = cited_place(_parse_citation_string(original))
    assert (place.volume, place.issue, place.page.text, place.year) == ('25', '3', '123', 2015)
    # Where volume and page begin is not guessed.
    original['raw_text'] = f'Alder B C, Birch D E.{TITLE} J Example Med 199918304401–408.'
    assert not cited_place(_parse_citation_string(original)).volume


def test_no_title_when_the_journal_cannot_be_told():
    found = parse_citation_string('Alder B C, Birch D E.Outcomes of widgets Unknownium Zzz 201525(3):123–130.')
    assert not (found or {}).get('title')


@pytest.mark.parametrize('text,title', [
    ('Alder B C, Birch D E.Trials of type A B C grafts. J Example Med. 2015;25(3):123-130.', 'Trials of type A B C grafts'),
    ('Alder HJ, Birch AH, FABLE Study Group : Outcome of samples. J Example Nephrol 19: 307–315, 2008', 'Outcome of samples'),
    ('Alder SH, Cedar JE, Jr: Assessing invented effects. Med Care 27:S110-S127, 1989', 'Assessing invented effects'),
    ('Alder E, Birch C (2001) An invented factor of nothing. J Biol Chem 276: 32008–32015.', 'An invented factor of nothing'),
    ('Alder V, Birch C: Invented insights into nothing. Biosci Rep 38: BSR20171492, 2018', 'Invented insights into nothing'),
    ('Alder J, Birch B. Outcomes of 201525 invented widgets. J Example Med. 2015;25:1-9.', 'Outcomes of 201525 invented widgets'),
])
def test_ordinary_citations_are_not_taken_apart(text, title):
    assert parse_citation_string(text)['title'].rstrip('.') == title
