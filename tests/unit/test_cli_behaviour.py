"""How ``academic-refchecker`` behaves on a command line: streams, exit codes, inputs, files, Ctrl-C."""

import io
import json
import logging
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from refchecker.core import refchecker as refchecker_module
from refchecker.core.hallucination_policy import check_author_hallucination
from refchecker.core.refchecker import ArxivReferenceChecker, resolve_input_spec
from refchecker.utils.cache_utils import cache_key_for_spec
from refchecker.utils.text_files import decode_text, read_text_file

BIB = '\n'.join(
    '@article{ref%d, title={Synthetic study number %d of examples}, author={Roe, Zoë and Doe, Sam}, '
    'journal={J Example Stud}, year={2020}}' % (n, n) for n in range(1, 7))


@pytest.fixture
def cli(monkeypatch, tmp_path):
    """Run ``main()`` with lookups stubbed: number 1 is not found, the rest are verified."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REFCHECKER_NO_UPDATE_CHECK', '1')
    for name in ('OPENAI_API_KEY', 'REFCHECKER_OPENAI_API_KEY', 'OPENAI_CHAT_KEY'):
        monkeypatch.delenv(name, raising=False)

    def verify(self, source_paper, reference):
        if 'number 1 ' in reference['title']:
            return [{'error_type': 'unverified', 'error_details': 'Paper not found'}], None, None
        return [], 'https://doi.org/10.5555/x', {'title': reference['title'], 'year': 2020}

    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', verify)
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda self, bibliography: None)
    monkeypatch.setattr(ArxivReferenceChecker, 'get_paper_metadata', lambda self, paper_id: None)
    monkeypatch.setattr('refchecker.checkers.enhanced_hybrid_checker.EnhancedHybridReferenceChecker.prefetch_dois',
                        lambda self, bibliography: None)
    (tmp_path / 'refs.bib').write_text(BIB, encoding='utf-8')

    def run(*argv, stdin=b''):
        monkeypatch.setattr(sys, 'argv', ['academic-refchecker', *argv])
        monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(stdin)))
        try:
            return refchecker_module.main()
        except SystemExit as exc:
            return exc.code

    return run


def test_json_is_one_document_on_stdout_and_the_rest_goes_to_stderr(cli, capsys):
    assert cli('--paper', 'refs.bib', '--no-llm', '--json') == 0
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert report['summary']['total_references_processed'] == 6
    assert report['summary']['total_unverified_refs'] == 1
    assert 'SUMMARY' in err


def test_a_report_format_without_a_file_prints_the_report(cli, capsys):
    assert cli('--paper', 'refs.bib', '--no-llm', '--report-format', 'csv') == 0
    assert capsys.readouterr().out.startswith('source_paper_id,')


@pytest.mark.parametrize('argv, message', [
    (['--paper', 'nope.pdf'], 'File not found: nope.pdf'),
    (['--paper', './folder/nope.bib'], 'File not found'),
    (['--paper-list', 'nope.txt'], 'cannot read nope.txt'),
    (['--paper', 'https://example.org/page'], 'not an arXiv, DOI, OpenReview or PDF link'),
    (['--paper', 'refs.bib', '--openreview-list-only'], 'no effect without --openreview'),
    (['--update-databases', '--openalex-since', 'May'], 'use YYYY-MM-DD'),
    (['--paper', 'refs.bib', '--report-file', '.'], 'is a folder'),
    (['--paper', 'refs.bib', '--llm-provider', 'openai'], 'API key is required'),
    (['--paper', 'refs.bib', '--check-hallucinations', '--no-llm'], '--check-hallucinations needs'),
    (['--paper', 'refs.bib', '--max-workers', '0'], 'whole number of 1 or more'),
    (['--paper', 'refs.bib', '--no-such-option'], 'unrecognized arguments'),
    ([], 'nothing to check'),
])
def test_wrong_use_exits_1_with_a_message_on_stderr(cli, capsys, argv, message):
    assert cli(*argv) == 1
    out, err = capsys.readouterr()
    assert out == '' and message in err and 'Traceback' not in err


def test_a_failed_json_run_still_prints_a_document(cli, capsys):
    assert cli('--paper', 'nope.pdf', '--json') == 1
    assert json.loads(capsys.readouterr().out) == {'error': 'File not found: nope.pdf', 'exit_code': 1}


@pytest.mark.parametrize('paper', ['2999.99999', 'empty.bib'])
def test_a_paper_without_references_exits_3_and_never_looks_verified(cli, capsys, tmp_path, paper):
    (tmp_path / 'empty.bib').write_text('')
    assert cli('--paper', paper, '--no-llm', '--report-file', 'report.json') == 3
    assert 'verified successfully' not in capsys.readouterr().out
    record = json.loads((tmp_path / 'report.json').read_text())['records'][0]
    assert record['error_type'] == 'extraction_failed'


def test_the_document_can_be_piped_in(cli, capsys):
    assert cli('--paper', '-', '--no-llm', '--json', stdin=BIB.encode()) == 0
    assert json.loads(capsys.readouterr().out)['summary']['total_references_processed'] == 6
    assert cli('--paper', '-', '--no-llm') == 1
    assert 'nothing was piped' in capsys.readouterr().err


def test_output_files_are_replaced_only_when_complete(cli, capsys, tmp_path):
    errors = tmp_path / 'new' / 'errors.txt'
    assert cli('--paper', 'refs.bib', '--no-llm', '--output-file', str(errors)) == 0
    assert 'Synthetic study number 1' in errors.read_text()
    assert f'saved to: {errors}' in capsys.readouterr().out
    # A later clean run must not leave the old findings in place.
    (tmp_path / 'clean.bib').write_text(BIB.split('\n', 1)[1])
    assert cli('--paper', 'clean.bib', '--no-llm', '--output-file', str(errors)) == 0
    assert 'No discrepancies found' in errors.read_text()
    assert [path.name for path in errors.parent.iterdir()] == ['errors.txt']


def test_every_listed_reference_is_counted_and_a_repeat_is_named(cli, capsys, tmp_path):
    (tmp_path / 'twice.bib').write_text(BIB + '\n' + BIB.split('\n')[0].replace('ref1', 'again'))
    assert cli('--paper', 'twice.bib', '--no-llm') == 0
    out = capsys.readouterr().out
    assert 'Total references processed: 7' in out and '1 of 7 entries repeat a work listed earlier' in out


@pytest.mark.parametrize('extra', [[], ['--disable-parallel']])
def test_ctrl_c_saves_what_was_checked(cli, capsys, tmp_path, monkeypatch, request, extra):
    stopped = threading.Event()
    checked = ArxivReferenceChecker.verify_reference

    def verify(self, source_paper, reference):
        if 'number 4 ' in reference['title']:
            stopped.set()
            if extra:
                raise KeyboardInterrupt
            threading.Event().wait(30)
        return checked(self, source_paper, reference)

    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', verify)
    if not extra:
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        request.addfinalizer(lambda: signal.signal(signal.SIGINT, previous))
        threading.Thread(target=lambda: (stopped.wait(20), os.kill(os.getpid(), signal.SIGINT)), daemon=True).start()
    assert cli('--paper', 'refs.bib', '--no-llm', '--max-workers', '1', '--report-file', 'r.json', *extra) == 130
    summary = json.loads((tmp_path / 'r.json').read_text())['summary']
    assert summary['interrupted'] is True and summary['total_references_processed'] == 3
    assert 'INTERRUPTED' in capsys.readouterr().out


def test_ctrl_c_while_the_workers_start_keeps_what_was_checked():
    from refchecker.core import parallel_processor

    class Checker:
        def verify_reference(self, _paper, _reference):
            return [], None, {}

    class Interrupted(threading.Thread):
        def start(self):
            super().start()
            if self.name.startswith('RefWorker'):
                self.join(10)
                raise KeyboardInterrupt

    results = []
    processor = parallel_processor.ParallelReferenceProcessor(Checker(), max_workers=1)
    processor._finish_result = lambda result, _callback: (time.sleep(0.05), results.append(result.index))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(parallel_processor, 'Thread', Interrupted)
        with pytest.raises(KeyboardInterrupt):
            processor.verify_references_parallel(None, [{'title': 'a'}, {'title': 'b'}, {'title': 'c'}])
    assert results == [0, 1, 2]


def test_ctrl_c_in_a_list_run_keeps_the_finished_papers_and_resumes(cli, capsys, tmp_path, monkeypatch, request):
    (tmp_path / 'slow.bib').write_text(BIB.replace('Synthetic', 'Slow synthetic'))
    (tmp_path / 'papers.txt').write_text('refs.bib\nslow.bib\n')
    checked, release = ArxivReferenceChecker.verify_reference, threading.Event()
    stopped = threading.Event()
    request.addfinalizer(release.set)

    def verify(self, source_paper, reference):
        if reference['title'].startswith('Slow') and not release.is_set():
            stopped.set()
            release.wait(20)
        return checked(self, source_paper, reference)

    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', verify)
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    request.addfinalizer(lambda: signal.signal(signal.SIGINT, previous))
    argv = ('--paper-list', 'papers.txt', '--no-llm', '--max-workers', '1', '--report-file', 'r.json')

    checkpoint = tmp_path / 'r.checkpoint.jsonl'

    def interrupt():
        stopped.wait(20)
        deadline = time.monotonic() + 20
        while not (checkpoint.exists() and checkpoint.read_text().endswith('\n')) and time.monotonic() < deadline:
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=interrupt, daemon=True).start()
    assert cli(*argv) == 130
    out = capsys.readouterr().out
    assert out.count('SUMMARY') == 1 and 'Interrupted after 1 of 2 papers. Run the same command again' in out
    summary = json.loads((tmp_path / 'r.json').read_text())['summary']
    assert summary['interrupted'] is True and summary['total_references_processed'] == 6
    release.set()
    assert cli(*argv) == 0
    assert 'Resuming: 1/2' in capsys.readouterr().out
    summary = json.loads((tmp_path / 'r.json').read_text())['summary']
    assert 'interrupted' not in summary and summary['total_references_processed'] == 12


def test_version_and_help_print_no_banner(cli, capsys):
    assert cli('--version') == 0
    out, err = capsys.readouterr()
    assert out.startswith('academic-refchecker 3') and err == ''


def test_log_lines_go_to_stderr():
    refchecker_module.setup_logging()
    streams = [handler.stream for handler in logging.getLogger().handlers
               if type(handler) is logging.StreamHandler]
    assert streams and sys.stdout not in streams


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-8-sig', 'utf-16', 'utf-16-le', 'utf-32', 'latin-1', 'cp1252'])
def test_text_files_are_read_in_any_common_encoding(tmp_path, encoding):
    path = tmp_path / 'refs.txt'
    path.write_bytes('Zoë Roé. Naïve example.\r\nSecond line'.encode(encoding))
    assert read_text_file(str(path)) == 'Zoë Roé. Naïve example.\nSecond line'


def test_binary_files_are_refused():
    with pytest.raises(ValueError, match='not a text file'):
        decode_text(b'PK\x03\x04\x00\x00\x00\x08' + bytes(range(256)))


def test_bbl_files_are_accepted_directly(tmp_path):
    path = tmp_path / 'paper.bbl'
    path.write_text('')
    assert resolve_input_spec(str(path)) == (None, str(path))


def test_an_edited_file_is_not_answered_from_the_cache(tmp_path):
    path = tmp_path / 'refs.bib'
    path.write_text('one')
    before = cache_key_for_spec(str(path))
    path.write_text('two')
    assert cache_key_for_spec(str(path)) != before


def test_bibtex_author_order_is_not_a_fabricated_author_list():
    entry = {'error_type': 'author', 'ref_title': 'Synthetic gait analysis', 'ref_authors_cited': 'Smithe, Zed, Doe, Finn',
             'ref_authors_correct': 'Eve Roe, Finn Doe', 'ref_verified_url': '',
             'original_reference': {'authors': ['Zed Smithe', 'Finn Doe']}}
    as_text = dict(entry, original_reference={})
    assert check_author_hallucination(entry) == check_author_hallucination(
        dict(as_text, ref_authors_cited='Zed Smithe, Finn Doe'))


@pytest.mark.parametrize('argv, message', [
    (('--curate-max-calls', '3', '--paper', 'refs.bib'), '--curate-max-calls has no effect without --curate'),
    (('--claims-max', '5', '--paper', 'refs.bib'), '--claims-max needs --check-claims'),
    (('--validation-by', 'reference', '--paper', 'refs.bib'), '--validation-by has no effect without --validation-sample'),
    (('--s2-db', 'none.db', '--paper', 'refs.bib'), '--s2-db none.db: no such file'),
    (('--database-dir', 'none', '--paper', 'refs.bib'), '--database-dir none: no such folder'),
    (('--update-databases',), 'add --database-dir FOLDER'),
    (('--evaluate-claims', 'none.csv'), 'none.csv: No such file or directory'),
    (('--validation-score', 'refs.bib', 'refs.bib'), 'refs.bib is not a validation key'),
    (('--curate', 'none.json', '--paper', 'refs.bib'), 'none.json: No such file or directory'),
    (('--find-full-text', '--paper', 'none.pdf'), 'File not found: none.pdf'),
    (('--find-full-text', '--paper', 'refs.bib'), 'refs.bib cannot be read here: use .pdf'),
])
def test_mistakes_are_one_line_on_stderr(cli, capsys, argv, message):
    assert cli(*argv) == 1
    out, err = capsys.readouterr()
    assert message in err and 'Traceback' not in err and out == ''


def test_a_doi_whose_sources_are_down_is_a_failed_check(cli, capsys, monkeypatch):
    from refchecker.core import corpus

    def down(*_args, **_kwargs):
        raise corpus.SourceUnavailable('Crossref did not answer')
    monkeypatch.setattr(corpus, 'fetch_structured_paper', down)
    assert cli('--paper', '10.5555/example.1', '--no-llm', '--json') == 3
    report = json.loads(capsys.readouterr().out)
    assert report['records'][0]['error_type'] == 'extraction_failed'
    assert 'Crossref did not answer' in report['records'][0]['error_details']


def test_a_provider_without_its_package_stops_with_the_install_command(cli, capsys, monkeypatch):
    from refchecker.utils import cli_support
    monkeypatch.setitem(cli_support._PROVIDER_PACKAGES, 'openai', ('not_installed_anywhere', 'llm'))
    assert cli('--paper', 'refs.bib', '--llm-provider', 'openai', '--llm-api-key', 'k') == 1
    assert "pip install 'academic-refchecker[llm]'" in capsys.readouterr().err


def test_documented_options_exist_and_every_option_is_documented(cli, capsys, monkeypatch):
    import backend.cli
    from refchecker.core import refchecker as core

    def options(main, *argv):
        monkeypatch.setattr(sys, 'argv', ['command', *argv, '--help'])
        with pytest.raises(SystemExit):
            main()
        return set(re.findall(r'(?m)^  (?:-h, )?(--[a-z0-9-]+)', capsys.readouterr().out))

    single, check = options(core.main), options(backend.cli.main, 'check')
    serve = options(backend.cli.main, 'serve')
    root = Path(__file__).resolve().parents[2]
    docs = '\n'.join(path.read_text(encoding='utf-8') for path in [root / 'README.md', *(root / 'docs').glob('*.md')]
                     if path.name != 'RELEASE-NOTES.md')
    documented = set(re.findall(r'(?<![\w-])--[a-z][a-z0-9-]+', docs))
    assert sorted((single | check | serve) - documented) == []
    commands = re.findall(r'(?m)^(?:.*\| )?(academic-refchecker|refchecker-webui check)((?: .*\\\n)*.*)$', docs)
    for command, rest in commands:
        used = set(re.findall(r'(?<![\w-])--[a-z][a-z0-9-]+', rest.split('#')[0].split('`')[0]))
        assert used <= (check if command.endswith('check') else single), (command, rest)


@pytest.mark.parametrize('path', ['cli', 'web'])
def test_the_hallucination_check_uses_only_the_chosen_provider_and_key(monkeypatch, path):
    """The model searches the web itself; nothing else is asked, with a custom server either."""
    monkeypatch.setenv('OPENAI_API_KEY', 'other-key')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'other-key')
    if path == 'cli':
        verifier = ArxivReferenceChecker(llm_config={
            'provider': 'openai', 'model': 'm', 'api_key': 'own-key', 'endpoint': 'http://127.0.0.1:9/v1',
        }).report_builder.llm_verifier
    else:
        from backend.refchecker_wrapper import ProgressRefChecker
        verifier = ProgressRefChecker(use_llm=False, hallucination_provider='openai', hallucination_model='m',
                                      hallucination_api_key='own-key', hallucination_endpoint='http://127.0.0.1:9/v1').hallucination_verifier
    assert (verifier.provider, verifier.api_key, verifier.model) == ('openai', 'own-key', 'm')
    assert str(verifier.client.base_url).startswith('http://127.0.0.1:9/')
