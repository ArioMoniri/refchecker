"""The AI-text and AI-mark checks give the same stored result in single, list and web-check runs."""

import json
import sys

import pytest

import backend.cli as web_cli
from backend import database
from refchecker import ai_detection
from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.core import ai_checks, refchecker as core
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.utils import cli_support
from tests.fixtures.curator_fakes import make_pdf

BODY = ('We enrolled 42 participants in this synthetic study. As an AI language model, I cannot access the data. '
        'The rates fell in every arm of the study during the ten weeks of follow-up. ')
LIST = 'References\n[1] A. Roe, B. Doe. Synthetic study of examples. J Example Stud. 2020;1:1-5.\n'
OPTIONS = ('--no-llm', '--ai-detection', 'api', '--ai-detection-consent', '--ai-detection-key', 'k', '--provenance-metadata')


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(database.db, 'db_path', str(tmp_path / 'history.db'))
    (tmp_path / 'paper.txt').write_text(BODY * 5 + '\n\n' + LIST)
    (tmp_path / 'paper.pdf').write_bytes(make_pdf([BODY, LIST]))
    (tmp_path / 'refs.bib').write_text('@article{a, title={Synthetic study of examples}, author={Roe, Ann}, year={2020}}')
    found = {'title': 'Synthetic study of examples', 'year': 2020, 'authors': [{'name': 'Ann Roe'}, {'name': 'Ben Doe'}]}
    monkeypatch.setattr(EnhancedHybridReferenceChecker, 'verify_reference', lambda self, ref: (found, [], 'https://doi.org/10.5555/x'))
    monkeypatch.setattr(EnhancedHybridReferenceChecker, 'prefetch_dois', lambda self, references: None)
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda self, references: None)
    seen = []

    def score(text, *, title=None, backend, check_id=None, **options):
        seen.append((text, backend, options))
        return ai_detection.make_unavailable('no_text' if not text else 'too_short', backend)
    monkeypatch.setattr(ai_detection, 'run_detection', score)

    def command(main, *argv):
        cli_support.last_error = ''
        monkeypatch.setattr(sys, 'argv', ['command', *argv])
        try:
            return main()
        except SystemExit as exc:
            return exc.code
    command.seen = seen
    command.core = lambda *argv: command(core.main, *argv)
    command.web = lambda *argv: command(web_cli.main, 'check', *argv, *(['--no-enrich'] if '--paper' in argv else []))
    return command


@pytest.mark.parametrize('name', ['paper.txt', 'paper.pdf', 'refs.bib'])
def test_the_stored_result_is_the_same_in_every_path(run, capsys, tmp_path, name):
    assert run.web('--paper', name, '--json', *OPTIONS) == 0
    web = json.loads(capsys.readouterr().out)
    assert run.core('--paper', name, '--json', *OPTIONS) == 0
    single = json.loads(capsys.readouterr().out)['papers'][0]
    (tmp_path / 'list.txt').write_text(name + '\nrefs.bib\n')
    assert run.core('--paper-list', 'list.txt', '--json', *OPTIONS) == 0
    papers = {paper['source_url'].rsplit('/', 1)[-1]: paper for paper in json.loads(capsys.readouterr().out)['papers']}
    for key in ('ai_detection', 'watermark'):
        assert web[key] == single[key] == papers[name][key]
    traces = web['watermark']['chatbot_traces']
    assert bool(traces['items']) == (name != 'refs.bib')
    assert run.seen[0] == run.seen[1]
    assert run.seen[0][2] == {'service': 'pangram', 'api_key': 'k', 'consent': True}


def test_the_text_and_jsonl_reports_and_the_terminal_hold_the_result(run, capsys, tmp_path):
    assert run.core('--paper', 'paper.txt', '--no-llm', '--chatbot-traces', '--report-file', 'r.txt', '--report-format', 'text') == 0
    out = capsys.readouterr().out
    report = (tmp_path / 'r.txt').read_text()
    for text in (out, report):
        assert 'AI marks and chatbot traces (advisory)' in text and 'As an AI language model' in text
    assert run.core('--paper', 'paper.txt', '--no-llm', '--chatbot-traces', '--report-format', 'jsonl') == 0
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line['record_type'] == 'ai_checks' and line['watermark']['chatbot_traces']['items']
    assert run.core('--paper', 'paper.txt', '--no-llm', '--chatbot-traces', '--report-format', 'csv') == 0
    assert 'a CSV report holds references only' in capsys.readouterr().err


def test_a_research_export_keeps_the_result_with_the_paper(run, tmp_path):
    (tmp_path / 'list.txt').write_text('paper.txt\nrefs.bib\n')
    argv = ('--paper-list', 'list.txt', '--no-llm', '--chatbot-traces', '--research-export', 'out/audit')
    assert run.core(*argv) == 0
    papers = {p['input_spec']: p for p in map(json.loads, (tmp_path / 'out/audit.papers.jsonl').read_text().splitlines())}
    assert len(papers) == 2 and all('watermark' in paper for paper in papers.values())


@pytest.mark.parametrize('argv, message', [
    (('--ai-detection', 'local'), 'requires the explicit --ai-detection-consent flag'),
    (('--ai-detection', 'llm-judge', '--ai-detection-consent', '--no-llm'), 'cannot be combined with --no-llm'),
    (('--ai-detection', 'local', '--ai-detection-consent', '--detectors', 'nope'), 'unknown detector(s): nope'),
    (('--watermark-profile', 'none.json'), 'Watermark profile not found'),
    (('--openai-provenance-key', 'k'), 'has no effect without --openai-provenance'),
])
def test_consent_and_mistakes_stop_both_commands_before_any_work(run, capsys, argv, message):
    for command in (run.core, run.web):
        assert command('--paper', 'paper.txt', *argv) == 1
        assert message in capsys.readouterr().err
    assert run.seen == []


def test_nothing_runs_without_an_option(run, capsys):
    assert run.core('--paper', 'paper.txt', '--no-llm', '--json') == 0
    assert 'watermark' not in capsys.readouterr().out and run.seen == []


def test_the_registry_commands_are_the_same(run, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv('REFCHECKER_WATERMARK_PROFILE_DIR', str(tmp_path / 'profiles'))
    (tmp_path / 'broken.json').write_text('[broken')
    for argv, code in ((('--list-detectors', '--json'), 0), (('--list-watermark-providers', '--json'), 0),
                       (('--save-watermark-profile', 'broken.json'), 1), (('--remove-detector', 'nope'), 1)):
        results = []
        for command in (run.core, run.web):
            assert command(*argv) == code
            results.append(capsys.readouterr())
        assert results[0] == results[1]
        if 'broken.json' in argv:
            assert 'broken.json is not valid JSON (line 1, column 2)' in results[0].err


def test_a_paper_known_by_its_doi_is_read_from_its_open_pdf(run, capsys, monkeypatch, tmp_path):
    from refchecker.core import corpus
    paper = corpus.StructuredPaper(paper_id='10.5555/example.1', title='Synthetic', canonical_url='https://doi.org/10.5555/example.1')
    result = corpus.StructuredResult(paper=paper, references=[{'title': 'Synthetic study of examples', 'authors': ['A Roe']}],
                                     extraction_method='crossref')
    monkeypatch.setattr(corpus, 'fetch_structured_paper', lambda *a, **k: result)
    monkeypatch.setattr(ai_checks, 'fetch_manuscript', lambda source, cache: str(tmp_path / 'paper.pdf'))
    monkeypatch.setattr(ai_checks.os, 'unlink', lambda path: None)
    options = ('--paper', '10.5555/example.1', '--no-llm', '--provenance-metadata', '--json')
    assert run.core(*options) == 0
    single = json.loads(capsys.readouterr().out)['papers'][0]
    assert run.web(*options) == 0
    web = json.loads(capsys.readouterr().out)
    assert web['watermark'] == single['watermark'] and single['watermark']['chatbot_traces']['items']


def test_a_missing_score_says_what_to_do():
    lines = ai_checks.report_lines({'ai_detection': ai_detection.make_unavailable('api_key_missing', 'api').to_dict()})
    assert any('--ai-detection-key KEY' in line for line in lines)


def test_files_with_the_same_name_keep_their_own_entry(run, capsys, tmp_path):
    for folder, text in (('a', BODY * 5), ('b', 'The rates fell in every arm of the study. ' * 20)):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / 'paper.txt').write_text(text + '\n\n' + LIST)
    (tmp_path / 'list.txt').write_text('a/paper.txt\nb/paper.txt\n')
    assert run.core('--paper-list', 'list.txt', '--no-llm', '--chatbot-traces', '--json') == 0
    papers = {paper['source_url'].rsplit('/', 2)[-2]: paper for paper in json.loads(capsys.readouterr().out)['papers']}
    assert {name: paper['watermark']['chatbot_traces']['status'] for name, paper in papers.items()} == {'a': 'found', 'b': 'none'}
