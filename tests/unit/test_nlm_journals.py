"""NLM journal catalogue for venue matching (verification logic version 14)."""

import gzip
import os

import pytest

from refchecker.core.verification_logic_version import VERIFICATION_LOGIC_VERSION
from refchecker.utils import nlm_journals as nlm
from refchecker.utils.text_utils import are_venues_substantially_different


def test_the_catalogue_ships_with_the_package_and_names_its_source():
    assert os.path.exists(nlm.DATA_FILE)
    with gzip.open(nlm.DATA_FILE, 'rt', encoding='utf-8') as handle:
        header = handle.readline()
    assert header.startswith('# NLM J_Medline.txt') and 'journals' in header
    assert nlm.catalogue_source().startswith('NLM J_Medline.txt')
    assert len(nlm._load()) > 50000


@pytest.mark.parametrize('cited, record', [
    ('N Engl J Med', 'The New England journal of medicine'),
    ('BMJ', 'BMJ (Clinical research ed.)'),
    ('Lancet', 'The Lancet'),
    ('Lancet', 'Lancet (London, England)'),
    ('J Vasc Interv Radiol', 'Journal of vascular and interventional radiology : JVIR'),
    ('Eur Heart J', 'European Heart Journal'),
    ('Proc Natl Acad Sci U S A', 'Proceedings of the National Academy of Sciences of the United States of America'),
    ('Cardiovasc Intervent Radiol', 'CardioVascular and Interventional Radiology'),
    ('American Journal of Roentgenology', 'AJR. American journal of roentgenology'),
    ('Science', 'Science (New York, N.Y.)'),
])
def test_same_journal_by_title_abbreviation_or_qualifier(cited, record):
    assert nlm.same_nlm_journal(cited, record)
    assert nlm.same_nlm_journal(record, cited)
    assert not are_venues_substantially_different(cited, record)


@pytest.mark.parametrize('cited, record', [
    ('Nature', 'Nature Communications'),
    ('Ann Surg', 'Annals of Surgical Oncology'),
    ('JAMA', 'JAMA Surgery'),
    ('Cancer', 'Cancer Research'),
    ('Radiology', 'Radiology: Imaging Cancer'),
    ('J Vasc Interv Radiol', 'Journal of Vascular Surgery'),
])
def test_different_journals_stay_different(cited, record):
    assert not nlm.same_nlm_journal(cited, record)


def test_unknown_or_empty_names_never_match():
    assert not nlm.same_nlm_journal('', 'Lancet')
    assert not nlm.same_nlm_journal('Proceedings of the Imaginary Widget Symposium', 'Imaginary Widget Symposium')
    assert nlm.journal_ids(None) == frozenset()


def test_a_missing_catalogue_falls_back_quietly(monkeypatch, tmp_path):
    monkeypatch.setattr(nlm, 'DATA_FILE', str(tmp_path / 'missing.tsv.gz'))
    monkeypatch.setattr(nlm, '_INDEX', None)
    assert not nlm.same_nlm_journal('BMJ', 'BMJ (Clinical research ed.)')
    monkeypatch.setattr(nlm, '_INDEX', None)  # let later tests load the real file


def test_verification_logic_version_is_bumped_for_the_catalogue():
    assert VERIFICATION_LOGIC_VERSION >= 14
