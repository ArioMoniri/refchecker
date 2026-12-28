"""A remark after a finding ("but not significantly") counts as part of what the sentence says."""

import pytest

from refchecker.claims.negation import leaves_out_negation

FINDING = 'Alpha reduced mortality'


@pytest.mark.parametrize('rest', [
    ', but not significantly.', ', but the effect was not significant.', ', although this was not confirmed.',
    ' (in none of the trials).', ' (not significant).', ' (NS).', ', but only in children.',
    ', but the effect disappeared at one year.', ', but not significantly, and it was costly.',
])
def test_a_remark_that_takes_the_finding_back(rest):
    assert leaves_out_negation(FINDING + rest, 0, len(FINDING))


@pytest.mark.parametrize('rest', [
    '.', ' in adults (24 trials).', ' (p = 0.01).', ', but it did not change harm.', ', but not in children.',
    ', although it did not significantly change costs.', ' with no increase in harm.',
])
def test_a_second_finding_leaves_the_first_alone(rest):
    assert not leaves_out_negation(FINDING + rest, 0, len(FINDING))
