"""``refchecker-webui check``: the web pipeline from a terminal, with the results of the CLI."""

import asyncio
import json
import os
import signal
import socket
import sys
import threading

import pytest

import backend.cli as cli
from backend import database, refchecker_wrapper
from backend.refchecker_wrapper import ProgressRefChecker
from refchecker.core import corpus
from refchecker.core import refchecker as refchecker_module
from refchecker.core.corpus import StructuredPaper, StructuredResult
from refchecker.core.refchecker import ArxivReferenceChecker

ENTRIES = [('1', 'Roe, Zoë and Doe, Sam'), ('2', 'Doe, Sam and Roe, Zoë'), ('3', 'Roe, Kit and Doe, Lee')]
BIB = '\n'.join('@article{ref%s, title={Synthetic study number %s of examples}, author={%s}, '
                'journal={J Example Stud}, year={2020}}' % (n, n, authors) for n, authors in ENTRIES)
BBL = '\\begin{thebibliography}{9}\n' + '\n'.join(
    '\\bibitem{ref%s} Z.~Roe and S.~Doe. \\newblock Synthetic study number %s of examples. '
    '\\newblock {\\em J Example Stud}, 2020.' % (n, n) for n, _ in ENTRIES) + '\n\\end{thebibliography}\n'
TEX = '\\documentclass{article}\\begin{document}Text \\cite{ref1}.\n' + BBL + '\\end{document}\n'


def web_verdict(reference):
    errors, url, data = verdict(reference)
    return data, errors, url  # the wrapper's order


def verdict(reference):
    if 'number 1 ' in reference['title']:
        return [{'error_type': 'unverified', 'error_details': 'Paper not found'}], None, None
    if 'number 2 ' in reference['title']:
        return [{'warning_type': 'year', 'warning_details': 'Year mismatch'}], 'https://doi.org/10.5555/x', {
            'title': reference['title'], 'year': 2021}
    return [], 'https://doi.org/10.5555/x', {'title': reference['title'], 'year': 2020}


@pytest.fixture
def check(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REFCHECKER_NO_UPDATE_CHECK', '1')
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path / 'data'))
    # What an earlier check saw would add "cited differently before" warnings.
    monkeypatch.setattr(database.db, 'db_path', str(tmp_path / 'history.db'))
    for name in list(os.environ):
        if name.endswith('_API_KEY'):
            monkeypatch.delenv(name)
    monkeypatch.setattr(ProgressRefChecker, '_verify_reference', lambda self, reference: web_verdict(reference))

    def run(*argv):
        monkeypatch.setattr(sys, 'argv', ['refchecker-webui', 'check', *argv, '--no-enrich'])
        try:
            return cli.main()
        except SystemExit as exc:
            return exc.code or 0

    return run


@pytest.mark.parametrize('name, text, encoding', [
    ('refs.bib', BIB, 'utf-8'), ('refs.bib', BIB, 'latin-1'), ('paper.tex', TEX, 'utf-8'), ('paper.bbl', BBL, 'utf-8'),
])
def test_every_text_input_gives_the_references_the_cli_reads(check, capsys, monkeypatch, tmp_path, name, text, encoding):
    (tmp_path / name).write_bytes(text.encode(encoding))
    assert check('--paper', name, '--no-llm', '--json') == 0
    web = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', lambda self, paper, reference: verdict(reference))
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda self, bibliography: None)
    monkeypatch.setattr(sys, 'argv', ['academic-refchecker', '--paper', name, '--no-llm', '--json'])
    assert refchecker_module.main() == 0
    report = json.loads(capsys.readouterr().out)

    assert web['summary']['total_refs'] == report['summary']['total_references_processed'] == 3
    assert web['summary']['unverified_count'] == report['summary']['total_unverified_refs'] == 1
    assert web['summary']['warnings_count'] == report['summary']['total_warnings_found'] == 1
    assert {r['title'] for r in web['references'] if r['status'] != 'verified'} == {
        r['ref_title'] for r in report['records']}


def test_a_doi_uses_the_deposited_reference_list(check, capsys, monkeypatch):
    def fetch(spec_type, identifier, sources=(), session=None):
        assert (spec_type, identifier) == ('doi', '10.5555/citing')
        references = [{'title': 'Synthetic study number 3 of examples', 'authors': ['Kit Roe'], 'year': 2020,
                       'journal': 'J Example Stud', 'url': '', 'doi': '', 'raw_text': '', 'type': 'non-arxiv'}]
        return StructuredResult(StructuredPaper('doi:10.5555/citing', title='A citing paper', year=2024, venue=''),
                                references, 'crossref_deposited', [])

    monkeypatch.setattr(corpus, 'fetch_structured_paper', fetch)
    monkeypatch.setattr(ProgressRefChecker, '_fetch_body_text_for_ai_detection', _no_body)
    for paper in ('10.5555/citing', 'https://journal.example/doi/full/10.5555/citing?x=1'):
        assert check('--paper', paper, '--no-llm', '--json') == 0
        result = json.loads(capsys.readouterr().out)
        assert (result['paper_title'], result['extraction_method']) == ('A citing paper', 'crossref')
        assert result['summary']['verified_count'] == 1


async def _no_body(self, source):
    return '', None


def test_a_doi_without_a_deposited_list_says_so_and_exits_3(check, capsys, monkeypatch):
    def fetch(*args, **kwargs):
        raise LookupError('No structured reference list available for doi:10.5555/none')

    monkeypatch.setattr(corpus, 'fetch_structured_paper', fetch)
    monkeypatch.setattr(ProgressRefChecker, '_fetch_body_text_for_ai_detection', _no_body)
    assert check('--paper', '10.5555/none', '--no-llm', '--json') == 3
    out, err = capsys.readouterr()
    assert json.loads(out)['extraction_failure_reason'].startswith('No structured reference list')
    assert 'No structured reference list' in err


@pytest.mark.parametrize('argv, message, code', [
    (['--paper', 'nope.pdf'], 'File not found: nope.pdf', 1),
    (['--paper', 'fake.pdf'], 'is not a PDF file', 1),
    (['--paper', 'x.docx'], 'Unsupported file type', 1),
    (['--paper', '*.bib'], 'use academic-refchecker', 1),
    ([], 'nothing to check', 1),
    (['--paper', 'refs.bib', '--export', 'report.xyz'], 'the name must end in', 1),
    (['--paper', 'refs.bib', '--corrections'], 'no effect without --export', 1),
    (['--paper', 'refs.bib', '--check-hallucinations'], 'needs an API key for anthropic', 1),
    (['--paper', 'refs.bib', '--check-hallucinations', '--no-llm'], 'needs --hallucination-provider', 1),
    (['--paper', '2999.99999', '--no-llm'], 'Could not find a paper with the arXiv ID 2999.99999', 3),
    (['--paper', 'empty.bib', '--no-llm'], 'No references could be extracted', 3),
])
def test_what_cannot_be_checked_is_said_plainly(check, capsys, monkeypatch, tmp_path, argv, message, code):
    monkeypatch.setattr(refchecker_wrapper, 'get_arxiv_paper_by_id', lambda arxiv_id: None)
    (tmp_path / 'refs.bib').write_text(BIB, encoding='utf-8')
    (tmp_path / 'other.bib').write_text(BIB, encoding='utf-8')
    (tmp_path / 'empty.bib').write_text('')
    (tmp_path / 'fake.pdf').write_text('not a PDF')
    (tmp_path / 'x.docx').write_text('PK')
    assert check(*argv, '--json') == code
    out, err = capsys.readouterr()
    assert isinstance(json.loads(out), dict)
    assert message in err and 'Traceback' not in err and 'crash' not in err


def test_the_report_lists_what_to_look_at_and_can_be_exported(check, capsys, tmp_path):
    (tmp_path / 'refs.bib').write_text(BIB, encoding='utf-8')
    assert check('--paper', 'refs.bib', '--no-llm', '--export', 'out/r.md', '--export', 'out/r.docx',
                 '--export', 'out/r.bib', '--export', 'out/r.json', '--corrections') == 0
    out = capsys.readouterr().out
    assert out.index('Warnings\n  [2]') < out.index('Unverified\n  [1]')
    assert 'Synthetic study number 3' not in out  # nothing to do there
    assert '| References | 3 |' in (tmp_path / 'out' / 'r.md').read_text(encoding='utf-8')
    assert (tmp_path / 'out' / 'r.docx').read_bytes()[:2] == b'PK'
    assert (tmp_path / 'out' / 'r.bib').read_text(encoding='utf-8').count('@article') == 3
    assert json.loads((tmp_path / 'out' / 'r.json').read_text(encoding='utf-8'))['summary']['total_refs'] == 3


def test_a_bibliography_file_is_not_quoted_as_its_own_citing_text(check, capsys, tmp_path):
    (tmp_path / 'refs.bib').write_text(BIB, encoding='utf-8')
    assert check('--paper', 'refs.bib', '--no-llm', '--json') == 0
    assert not any(r.get('citation_contexts') for r in json.loads(capsys.readouterr().out)['references'])


def test_ctrl_c_reports_the_finished_references(check, capsys, monkeypatch, tmp_path, request):
    (tmp_path / 'refs.bib').write_text(BIB, encoding='utf-8')
    release = threading.Event()
    request.addfinalizer(release.set)

    def verify(self, reference):
        if 'number 3 ' in reference['title']:
            release.wait(10)
        return web_verdict(reference)

    reported = []
    emit = ProgressRefChecker.emit_progress

    async def emit_and_stop(self, event, data):
        await emit(self, event, data)
        if event == 'reference_result':
            reported.append(data)
            if len({d.get('index') for d in reported}) == 2:
                os.kill(os.getpid(), signal.SIGINT)
                threading.Timer(0.5, release.set).start()
                await asyncio.sleep(0)

    monkeypatch.setattr(ProgressRefChecker, '_verify_reference', verify)
    monkeypatch.setattr(ProgressRefChecker, 'emit_progress', emit_and_stop)
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    request.addfinalizer(lambda: signal.signal(signal.SIGINT, previous))
    assert check('--paper', 'refs.bib', '--no-llm', '--json') == 130
    result = json.loads(capsys.readouterr().out)
    assert result['interrupted'] is True
    assert (result['summary']['processed_refs'], result['summary']['total_refs']) == (2, 3)


def test_the_server_command_refuses_a_bad_port_and_ignores_a_bad_variable(monkeypatch, capsys):
    monkeypatch.setenv('PORT', 'abc')
    assert cli.parse_args([]).port == 8000
    assert 'ignoring PORT' in capsys.readouterr().err
    assert cli.run_serve(cli.parse_args(['--port', '70000'])) == 1
    assert '1 to 65535' in capsys.readouterr().err
    with pytest.raises(SystemExit) as stop:
        cli.parse_args(['--version'])
    assert stop.value.code == 0


def test_requests_carry_no_built_in_contact_address(monkeypatch):
    monkeypatch.delenv('REFCHECKER_CONTACT_EMAIL', raising=False)
    assert '@' not in corpus.client_identity()
    monkeypatch.setenv('REFCHECKER_CONTACT_EMAIL', 'someone@example.org')
    assert 'mailto:someone@example.org' in corpus.client_identity()


def test_serve_says_what_to_do_when_the_port_is_taken(monkeypatch, capsys):
    with socket.socket() as taken:
        taken.bind(('127.0.0.1', 0))
        taken.listen()
        monkeypatch.setattr(sys, 'argv', ['refchecker-webui', '--host', '127.0.0.1', '--port', str(taken.getsockname()[1])])
        assert cli.main() == 1
    assert 'already in use' in capsys.readouterr().err


@pytest.mark.parametrize('command', [['serve'], ['check', '--paper', 'refs.bib']])
def test_a_missing_database_is_reported_before_any_work(monkeypatch, capsys, command):
    monkeypatch.setattr(sys, 'argv', ['refchecker-webui', *command, '--s2-db', 'none.db'])
    assert cli.main() == 1
    assert '--s2-db none.db: no such file' in capsys.readouterr().err
