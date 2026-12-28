"""The year at the end of a venue is left out; the end of an arXiv id is not a year."""

import pytest

from refchecker.utils.text_utils import normalize_venue_for_display


@pytest.mark.parametrize('venue, shown', [
    ('CoRR, abs/1409.0473', 'CoRR, abs/1409.0473'),
    ('CoRR, abs/1703.03906', 'CoRR, abs/1703.03906'),
    ('J Example Stud, 2020', 'J Example Stud'),
    ('J Example Stud 2020b', 'J Example Stud'),
])
def test_venue_display(venue, shown):
    assert normalize_venue_for_display(venue) == shown
