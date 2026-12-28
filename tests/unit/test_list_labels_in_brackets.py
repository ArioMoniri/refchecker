"""Labels "(1)" split a bibliography only when it is a numbered list (synthetic citations)."""

import pytest

from refchecker.checkers.locator_match import same_first_author
from refchecker.utils.plaintext_reference_parser import split_reference_entries

NAMES = 'Alder Birch Cedar Dogwood Elm Fir Gum Hazel'.split()


@pytest.mark.parametrize('issues', [[4, 1, 4, 2, 4, 3, 4, 4], [4, 1, 4, 2, 4, 4, 4, 4], [2, 4, 3, 4, 4, 4, 4, 4]])
def test_wrapped_issue_numbers_are_not_list_labels(issues):
    text = '\n'.join(
        f'{name}, B. ({2010 + i}) Outcomes of imaginary shunts number {name}. Journal of Example Studies, 1{i}\n({issues[i]}) pp. 10-20.'
        for i, name in enumerate(NAMES))
    entries, style = split_reference_entries(text)
    assert style == 'author-year' and [entry.split(',')[0] for entry in entries] == NAMES


@pytest.mark.parametrize('text', [
    '1. Alder B. Two aims:\n(1) shunts and\n(2) stents and\n(3) drains. J Ex. 2015;1:2.',
    'Alder B. Three aims:\n(1) shunts,\n(2) stents,\n(3) drains. J Ex. 2015;1:2.',
])
def test_an_enumeration_inside_a_citation_does_not_split_it(text):
    assert split_reference_entries(text)[0] == [text]


@pytest.mark.parametrize('label', ['({})', '{})'])
@pytest.mark.parametrize('count', [2, 5])
def test_a_list_with_bracket_labels_is_split(label, count):
    text = '\n'.join(f'{label.format(i + 1)} {NAMES[i]} B. Imaginary study {i}. J Example Stud. 201{i};1:2.' for i in range(count))
    entries, style = split_reference_entries(text)
    assert (len(entries), style) == (count, 'numeric-paren')


@pytest.mark.parametrize('cited,found,expected', [
    ('Alder Z', 'Alder B', False), ('Alder B', 'Bert Alder', True), ('Alder', 'Alder B', True),
    ('van der Alder B', 'Bert van der Alder', True), ('Alder B', 'Birch B', False),
])
def test_the_first_author_needs_the_same_initial_when_both_give_one(cited, found, expected):
    assert same_first_author([cited], [found]) is expected
