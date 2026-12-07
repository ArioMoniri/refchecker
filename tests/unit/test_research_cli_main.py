"""The research options end to end through ``main()`` (lookup stubbed, no network)."""

import csv
import json
import sys

import pytest

from refchecker.core import bulk_pipeline, corpus
from refchecker.core import refchecker as refchecker_module
from refchecker.core.corpus import StructuredPaper, StructuredResult
from refchecker.core.refchecker import ArxivReferenceChecker


def _reference(title):
    return {'title': title, 'authors': ['Ann Author'], 'year': 2020, 'venue': 'Journal of Tests',
            'journal': 'Journal of Tests', 'url': '', 'doi': '', 'type': 'non-arxiv', 'raw_text': title,
            'jats_publication_type': 'journal'}


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ('REFCHECKER_CONTACT_EMAIL', 'NCBI_API_KEY'):
        monkeypatch.delenv(name, raising=False)

    def fake_fetch(spec_type, identifier, sources=(), session=None):
        spec = corpus.canonical_spec(spec_type, identifier)
        if identifier.endswith('missing'):
            raise LookupError(f'No structured reference list available for {spec}')
        paper = StructuredPaper(spec, title=f'Paper {identifier}', year=2023, venue='Deposited Venue')
        references = [_reference(f'Real work {identifier} {i}') for i in range(3)] + [_reference(f'Invented work {identifier}')]
        return StructuredResult(paper, references, 'crossref_deposited', [])

    def fake_verify(self, source_paper, reference):
        reference['_source_trace'] = {'queried': ['crossref', 'openalex'], 'failed': []}
        if reference['title'].startswith('Invented'):
            return ([{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}], None, None)
        return ([], 'https://doi.org/10.1/ok', {'title': reference['title'], 'year': 2020, '_matched_database': 'CrossRef'})

    monkeypatch.setattr(corpus, 'fetch_structured_paper', fake_fetch)
    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', fake_verify)
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda self, bibliography: None)
    monkeypatch.setattr(bulk_pipeline, '_batch_prefetch_ss_metadata', lambda *args, **kwargs: None)

    def run(*argv):
        monkeypatch.setattr(sys, 'argv', ['academic-refchecker', *argv])
        return refchecker_module.main()

    return run


def _write_list(tmp_path, rows):
    path = tmp_path / 'corpus.csv'
    path.write_text('doi,venue,year\n' + ''.join(f'{doi},{venue},{year}\n' for doi, venue, year in rows))
    return str(path)


def test_main_runs_a_research_audit_and_returns_zero(stubbed, tmp_path, capsys):
    listing = _write_list(tmp_path, [('10.1000/a', 'VenueA', 2024), ('10.1000/b', 'VenueB', 2025)])
    prefix = str(tmp_path / 'out' / 'audit')
    code = stubbed('--paper-list', listing, '--no-llm', '--research-export', prefix,
                   '--validation-sample', '4', '--seed', '3', '--contact-email', 'lab@example.org')
    captured = capsys.readouterr()
    assert code == 0
    assert '[refchecker] 2/2 papers' in captured.err  # progress goes to stderr
    assert 'Research export: 8 references from 2 papers' in captured.out

    with open(prefix + '.references.csv', newline='', encoding='utf-8') as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 8
    assert sorted({row['paper_venue'] for row in rows}) == ['VenueA', 'VenueB']  # strata from the list win
    assert sum(1 for row in rows if row['flagged'] == 'true') == 2
    summary = json.load(open(prefix + '.summary.json'))
    assert [(entry['venue'], entry['year'], entry['papers_with_ge1_flag']) for entry in summary['by_venue_year']] == [
        ('VenueA', '2024', 1), ('VenueB', '2025', 1)]
    manifest = json.load(open(prefix + '.manifest.json'))
    assert manifest['deterministic_no_llm'] is True and manifest['seed'] == 3
    assert manifest['config']['contact_email_set'] is True and 'lab@example.org' not in json.dumps(manifest)
    assert manifest['config']['command_line'][-2:] == ['--contact-email', '<redacted>']
    assert manifest['config']['llm'] == {'disabled': True}
    key = json.load(open(prefix + '.validation_key.json'))
    assert key['frame']['sampled'] == {'flagged': 2, 'unflagged_verified': 2}


def test_main_returns_two_when_a_paper_fails(stubbed, tmp_path, capsys):
    listing = _write_list(tmp_path, [('10.1000/a', 'V', 2024), ('10.1000/missing', 'V', 2024)])
    prefix = str(tmp_path / 'audit')
    assert stubbed('--paper-list', listing, '--no-llm', '--research-export', prefix) == 2
    assert 'Exit code 2' in capsys.readouterr().out
    papers = {row['input_spec']: row for row in csv.DictReader(open(prefix + '.papers.csv', newline='', encoding='utf-8'))}
    assert papers['doi:10.1000/missing']['status'] == 'extraction_failed'
    assert papers['doi:10.1000/a']['n_references'] == '4'


def test_main_returns_three_when_no_paper_yields_references(stubbed, tmp_path, capsys):
    listing = _write_list(tmp_path, [('10.1000/x-missing', 'V', 2024), ('10.1000/y-missing', 'V', 2024)])
    assert stubbed('--paper-list', listing, '--no-llm', '--research-export', str(tmp_path / 'audit')) == 3
    assert 'Exit code 3' in capsys.readouterr().out
    # the same rule without an export: a single paper with no reference list
    assert stubbed('--paper', 'doi:10.1000/z-missing', '--no-llm') == 3
    # ...and a partial failure without an export stays 0 (recorded in the report instead)
    assert stubbed('--paper-list', _write_list(tmp_path, [('10.1000/a', 'V', 2024), ('10.1000/missing', 'V', 2024)]),
                   '--no-llm') == 0


def test_main_accepts_a_single_doi_without_an_export(stubbed, tmp_path, capsys):
    code = stubbed('--paper', 'doi:10.1000/a', '--no-llm')
    assert code == 0
    assert 'Total references processed: 4' in capsys.readouterr().out
    assert not list(tmp_path.glob('*.jsonl'))


def test_command_line_is_redacted_before_it_reaches_the_manifest():
    from refchecker.core.research_cli import redact_command_line
    argv = ['--paper-list', 'l.txt', '--semantic-scholar-api-key', 'S2KEY', '--ncbi-api-key=NCBI', '--no-llm',
            '--contact-email', 'me@example.org', '--seed', '4']
    assert redact_command_line(argv) == [
        '--paper-list', 'l.txt', '--semantic-scholar-api-key', '<redacted>', '--ncbi-api-key=<redacted>', '--no-llm',
        '--contact-email', '<redacted>', '--seed', '4']


def test_main_rejects_inconsistent_research_options(stubbed, capsys):
    assert stubbed('--paper', '2301.00001', '--no-llm', '--llm-provider', 'openai') == 1
    assert '--no-llm cannot be combined' in capsys.readouterr().out
    assert stubbed('--paper', '2301.00001', '--validation-sample', '5') == 1
    assert stubbed('--paper', '2301.00001', '--sample', '5') == 1
