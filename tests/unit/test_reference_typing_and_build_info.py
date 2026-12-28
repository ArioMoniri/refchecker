"""Grey-literature reference typing and build provenance in the research export."""

import importlib.util
import sys
import types
from pathlib import Path

import pytest

from refchecker.core import research_export as rx

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('reference, expected', [
    # Meeting abstracts
    ({'title': 'Early outcomes of a new suture technique', 'venue': 'Surg Endosc',
      'raw_text': 'Smith J. Early outcomes of a new suture technique [abstract]. Surg Endosc 2019;33(Suppl 1):S112.'},
     'meeting_abstract'),
    ({'title': 'Renal function after contrast imaging', 'venue': 'Kidney Int', 'issue': 'Suppl 2', 'pages': 'S45',
      'raw_text': 'Lee K. Renal function after contrast imaging. Kidney Int 2018;94(Suppl 2):S45.'},
     'meeting_abstract'),
    # Guidelines, standards and consensus statements
    ({'title': 'Clinical practice guideline for the management of chronic cough', 'venue': 'Chest'},
     'guideline'),
    ({'title': 'Consensus statement on reporting standards for wound healing trials',
      'venue': 'Wound Repair Regen', 'raw_text': 'International Wound Society Working Group. Consensus statement.'},
     'guideline'),
    # Books and chapters
    ({'title': 'Principles of internal medicine', 'raw_text': 'Doe A. Principles of internal medicine. 19th ed. New York: McGraw-Hill; 2015.'},
     'book'),
    ({'title': 'Wound closure', 'raw_text': 'Roe B. Wound closure. In: Doe A, ed. Textbook of Surgery. Philadelphia: Saunders; 2012. p. 100-20.'},
     'book'),
    # Manufacturer instructions for use
    ({'title': 'Example infusion pump instructions for use', 'raw_text': 'Example Medical Inc. Instructions for use. 2020.'},
     'instructions_for_use'),
    # Regulatory documents
    ({'title': '510(k) premarket notification K123456', 'url': 'https://www.accessdata.fda.gov/cdrh_docs/pdf12/K123456.pdf'},
     'regulatory'),
    # Trial registrations
    ({'title': 'A randomized trial of early mobilisation', 'url': 'https://clinicaltrials.gov/ct2/show/NCT01234567'},
     'trial_registration'),
    ({'title': 'Early mobilisation after surgery', 'raw_text': 'Early mobilisation after surgery. ClinicalTrials.gov identifier: NCT01234567.'},
     'trial_registration'),
    # Web pages with an access date
    ({'title': 'Cancer statistics overview', 'url': 'https://www.example.org/stats',
      'raw_text': 'Cancer statistics overview. https://www.example.org/stats. Accessed March 3, 2021.'},
     'web'),
    # Journal articles stay papers
    ({'title': 'Outcomes after hip replacement in older adults', 'venue': 'Journal of Bone and Joint Surgery',
      'doi': '10.1000/jbjs.2019.1', 'raw_text': 'Outcomes after hip replacement. J Bone Joint Surg 2019;101:1201-9.'},
     'paper'),
    ({'title': 'Attention is all you need', 'venue': 'Advances in Neural Information Processing Systems', 'year': 2017},
     'paper'),
])
def test_grey_literature_types(reference, expected):
    assert expected in rx.REFERENCE_TYPES
    assert rx.classify_reference_type(reference) == expected


def test_a_definite_source_type_is_not_overridden():
    reference = {'title': 'Clinical practice guideline for chronic cough', 'bibtex_type': 'techreport'}
    assert rx.classify_reference_type(reference) == 'report'


@pytest.mark.parametrize('reference', [
    {'title': 'Clinical practice guideline for the management of chronic cough', 'venue': 'Chest',
     'authors': ['A. Author'], 'year': 2018},
    {'title': 'Principles of internal medicine', 'authors': ['A. Doe'], 'year': 2015,
     'raw_text': 'Doe A. Principles of internal medicine. 19th ed. New York: McGraw-Hill; 2015.'},
])
@pytest.mark.parametrize('verified', [True, False])
def test_typing_does_not_change_the_outcome(reference, verified, monkeypatch):
    """The type is descriptive: the same verdict gives the same outcome as a paper."""
    trace = {'queried': ['crossref'], 'failed': [],
             'answers': {'crossref': {'state': 'matched' if verified else 'negative'}}}
    errors = [] if verified else [{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}]
    data = {'title': reference['title'], 'authors': [{'name': 'A. Author'}], 'year': reference['year'],
            '_matched_database': 'Crossref'} if verified else None
    # Both rows get the same timestamp: with the wall clock, checked_at
    # differed whenever the two rows were built on either side of a second.
    monkeypatch.setattr(rx, 'utc_now', lambda: '2026-01-01T00:00:00Z')
    typed = rx.build_reference_row({}, 1, dict(reference), errors, None, data, trace)
    monkeypatch.setattr(rx, 'classify_reference_type', lambda _reference: 'paper')
    as_paper = rx.build_reference_row({}, 1, dict(reference), errors, None, data, trace)
    assert typed['reference_type'] != 'paper' and as_paper['reference_type'] == 'paper'
    # The second citation names a publisher and city, which books do.
    unmatched = 'not_indexed_expected' if 'McGraw-Hill' in reference.get('raw_text', '') else 'not_found'
    assert typed['outcome'] == ('verified' if verified else unmatched)
    differing = {column for column in typed if typed[column] != as_paper[column]}
    assert differing <= {'reference_type', 'academic_like'}


# ---------------------------------------------------------------------------
# Build provenance
# ---------------------------------------------------------------------------

def test_git_revision_prefers_the_embedded_build_sha(monkeypatch):
    module = types.ModuleType('refchecker._build_info')
    module.GIT_SHA = 'abc1234def5678'
    monkeypatch.setitem(sys.modules, 'refchecker._build_info', module)
    monkeypatch.setattr(rx.subprocess, 'run', lambda *a, **k: pytest.fail('git must not be asked'))
    assert rx.git_revision() == 'abc1234def5678'


def test_git_revision_falls_back_to_git(monkeypatch):
    module = types.ModuleType('refchecker._build_info')
    module.GIT_SHA = ''
    monkeypatch.setitem(sys.modules, 'refchecker._build_info', module)

    class Result:
        returncode = 0
        stdout = 'feedface\n'

    monkeypatch.setattr(rx.subprocess, 'run', lambda *a, **k: Result())
    assert rx.git_revision() == 'feedface'


def _load_writer():
    spec = importlib.util.spec_from_file_location('write_build_info', ROOT / 'scripts' / 'write_build_info.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_write_build_info_script(tmp_path, monkeypatch):
    writer = _load_writer()
    target = writer.write_build_info('0123abcd', tmp_path / '_build_info.py')
    namespace = {}
    exec(target.read_text(encoding='utf-8'), namespace)
    assert namespace['GIT_SHA'] == '0123abcd' and namespace['BUILT_AT'].endswith('Z')
    assert writer.resolve_sha('DEADBEEF') == 'deadbeef'
    monkeypatch.setattr(writer.subprocess, 'run', lambda *a, **k: (_ for _ in ()).throw(OSError()))
    monkeypatch.setenv('GITHUB_SHA', 'cafe1234')
    assert writer.resolve_sha() == 'cafe1234'
    monkeypatch.delenv('GITHUB_SHA')
    assert writer.resolve_sha('not-a-sha') == ''


def test_build_info_is_gitignored_and_written_before_release_builds():
    assert 'src/refchecker/_build_info.py' in (ROOT / '.gitignore').read_text(encoding='utf-8')
    workflow = (ROOT / '.github' / 'workflows' / 'release.yml').read_text(encoding='utf-8')
    assert workflow.count('write_build_info.py') >= 1
    assert workflow.index('write_build_info.py') < workflow.index('Run build script')


# Patterns from a medical-literature audit where existing, unindexed works were
# typed as papers and so entered the academic-like denominator.
@pytest.mark.parametrize('reference, expected', [
    # Chapters and books without "(eds)" or a "Press" imprint
    ({'title': 'Abdominal angiography', 'authors': ['H Abrams'],
      'raw_text': 'Abrams HL. Abdominal angiography. Boston: Little, Brown; 1983.'}, 'book'),
    ({'title': 'Portal hypertension', 'authors': ['J Roe'],
      'raw_text': 'Roe J. Portal hypertension. Chapter 12. Interventional radiology, 1997.'}, 'book'),
    # Meeting abstracts: a meeting as venue, the RSNA programme issue, A-pages,
    # numbered abstract locators and a trailing "Abstract." label
    ({'title': 'Outcomes of shunt revision', 'authors': ['E Lee'], 'venue': 'RSNA Scientific Assembly and Annual Meeting',
      'raw_text': 'Lee E. Outcomes of shunt revision. RSNA Scientific Assembly and Annual Meeting; 2015; Chicago.'},
     'meeting_abstract'),
    ({'title': 'Radioembolization outcomes', 'venue': 'Radiology',
      'raw_text': 'Doe J. Radioembolization outcomes. Radiology. 2001;221(P):512.'}, 'meeting_abstract'),
    ({'title': 'Chemoembolization response', 'venue': 'Hepatology', 'pages': '1234A',
      'raw_text': 'Doe J. Chemoembolization response. Hepatology 2015;62(Suppl 1):1234A.'}, 'meeting_abstract'),
    ({'title': 'Renal denervation', 'venue': 'Eur Heart J',
      'raw_text': 'Doe J. Renal denervation. Eur Heart J. 2019;40(Suppl 1):ehz745.0123.'}, 'meeting_abstract'),
    ({'title': 'Fibroid embolization', 'venue': 'J Vasc Interv Radiol',
      'raw_text': 'Doe J. Fibroid embolization. J Vasc Interv Radiol. 2003;14(2 Pt 2):312. Abstract.'}, 'meeting_abstract'),
    # Reports of official public-health bodies
    ({'title': 'Antibiotic resistance threats', 'authors': ['Centers for Disease Control and Prevention'],
      'raw_text': 'Centers for Disease Control and Prevention. Antibiotic resistance threats. Atlanta: CDC; 2019.'}, 'report'),
    ({'title': 'Irreversible electroporation for treating pancreatic cancer', 'authors': ['NICE'],
      'raw_text': 'NICE. Irreversible electroporation for treating pancreatic cancer. Interventional procedures guidance [IPG579]. 2017.'},
     'report'),
    ({'title': 'Global tuberculosis report 2020', 'authors': ['World Health Organization'],
      'url': 'https://apps.who.int/iris/handle/10665/336069',
      'raw_text': 'World Health Organization. Global tuberculosis report 2020. Geneva; 2020.'}, 'report'),
    # Court opinions and statistical software
    ({'title': 'Daubert v. Merrell Dow Pharmaceuticals, Inc.',
      'raw_text': 'Daubert v. Merrell Dow Pharmaceuticals, Inc., 509 U.S. 579 (1993).'}, 'other'),
    ({'title': 'Smith v. Jones', 'raw_text': 'Smith v. Jones, 123 F.3d 456 (9th Cir. 1997).'}, 'other'),
    ({'title': 'R: A language and environment for statistical computing', 'authors': ['R Core Team'],
      'raw_text': 'R Core Team. R: A language and environment for statistical computing. Vienna; 2020.'}, 'software'),
])
def test_unindexed_work_kinds_are_not_academic_like(reference, expected):
    assert rx.classify_reference_type(reference) == expected
    assert expected not in rx.ACADEMIC_TYPES


@pytest.mark.parametrize('reference', [
    {'title': 'Shunt outcomes in cirrhosis', 'venue': 'J Vasc Interv Radiol', 'authors': ['J Doe'],
     'raw_text': 'Doe J. Shunt outcomes in cirrhosis. J Vasc Interv Radiol. 2015;26(2):123-130.'},
    # A journal whose title contains "Suppl", with A-pages, is still a journal
    {'title': 'Oxygen during sedation', 'venue': 'Eur Heart J Suppl', 'authors': ['J Doe'],
     'raw_text': 'Doe J. Oxygen during sedation. Eur Heart J Suppl. 2018;20:A1-A10.'},
    # A public body publishing in an indexed journal
    {'title': 'Vital signs: central line-associated blood stream infections', 'venue': 'MMWR Morb Mortal Wkly Rep',
     'authors': ['Centers for Disease Control and Prevention'],
     'raw_text': 'Centers for Disease Control and Prevention. Vital signs. MMWR Morb Mortal Wkly Rep. 2011;60(8):243-248.'},
    # Acronyms and meeting names that also name methods and conferences
    {'title': 'NICE: Non-linear independent components estimation', 'authors': ['L Dinh', 'D Krueger'],
     'raw_text': 'Dinh L, Krueger D, Bengio Y. NICE: Non-linear independent components estimation. 2014.'},
    {'title': 'Grounded language', 'authors': ['J Smith'],
     'venue': 'Annual Meeting of the Association for Computational Linguistics',
     'raw_text': 'Smith J. Grounded language. In Annual Meeting of the Association for Computational Linguistics, 2019.'},
    {'title': "Users' guides to the medical literature", 'venue': 'JAMA', 'authors': ['G Guyatt'],
     'raw_text': "Guyatt GH. Users' guides to the medical literature. JAMA. 1993;270:2093-5."},
    {'title': 'Attention is all you need', 'venue': 'Advances in Neural Information Processing Systems', 'authors': ['A Vaswani'],
     'raw_text': 'Vaswani A. Attention is all you need. In: Advances in Neural Information Processing Systems 30; 2017. p. 5998-6008.'},
])
def test_journal_and_conference_papers_stay_papers(reference):
    assert rx.classify_reference_type(reference) == 'paper'
