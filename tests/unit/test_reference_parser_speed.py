"""A crafted reference must not keep the parser busy: its time grows with the length, not with its square."""

import time

import pytest

from refchecker.utils.plaintext_reference_parser import parse_reference_text


@pytest.mark.parametrize('text', ['(visited ', 'Aa. ', 'A.&', 'A. ', 'A. Roe, ', 'A. Roe; ', 'Doe ', ', … '])
def test_a_long_crafted_reference_is_read_in_seconds(text):
    started = time.perf_counter()
    result = parse_reference_text(text * (36_000 // len(text)))
    assert time.perf_counter() - started < 4        # "(visited " took 10 s
    assert len(result['raw_text']) > 30_000, 'nothing is cut'


def test_a_comma_list_is_still_split():
    result = parse_reference_text('A. Roe, B.C. Doe, Example words in a title. J Example Stud 12, 34 (2018).')
    assert result['authors'] == ['A. Roe', 'B.C. Doe'] and result['title'] == 'Example words in a title'
