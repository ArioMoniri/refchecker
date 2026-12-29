"""Runs over a list of papers that are killed, stopped or resumed (real processes, no network).

``_resumable_run_scenario.py`` runs the command line over synthetic papers and
answers the HTTP requests from memory; everything else is the product's code.
"""

import csv
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from refchecker.core import bulk_pipeline, reference_journal
from refchecker.core.reference_journal import NotStorable, PaperJournal, ReferenceJournal, decode, encode
from refchecker.core.research_export import read_jsonl
from refchecker.core.run_control import parse_duration

ROOT = Path(__file__).resolve().parents[2]
PAPERS = ''.join(f'10.5555/paper.{number}\n' for number in range(8))
SOURCES = ('--no-llm', '--structured-sources', 'crossref', '--s2-rps', '1000')
EXPORT = ('--research-export', 'out/run')
#: Columns that hold a time of day or a duration.
VOLATILE = {'checked_at', 'completed_at', 'elapsed_seconds', 'generated_at'}
#: Sources are asked in parallel and listed in the order they answered, which differs between any two runs.
ANSWER_ORDER = {'sources_queried', 'source_answers', 'source_queries', 'error_details', 'place_query'}

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='sends POSIX signals')


def comparable(record, drop):
    return {key: sorted(re.split(r'[,;|] ?', str(value).strip('[]'))) if key in ANSWER_ORDER else value
            for key, value in record.items() if key not in drop}


class Folder:
    def __init__(self, path):
        self.path = path
        path.mkdir(exist_ok=True)
        (path / 'papers.txt').write_text(PAPERS)

    def run(self, *options, papers='papers.txt', **settings):
        environment = {
            **{key: value for key, value in os.environ.items() if not key.startswith(('REFCHECKER_', 'RUN_'))},
            'PYTHONPATH': f'{ROOT / "src"}{os.pathsep}{ROOT}', 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8',
            'RUN_LOG': str(self.path / 'lookups.log'), **{f'RUN_{key.upper()}': str(value) for key, value in settings.items()},
        }
        done = subprocess.run([sys.executable, str(Path(__file__).with_name('_resumable_run_scenario.py')), '--paper-list', papers,
                               *SOURCES, *options], cwd=self.path, env=environment, capture_output=True, text=True, encoding='utf-8',
                              timeout=120)
        assert 'Traceback' not in done.stderr, done.stderr
        return done

    @property
    def lookups(self):
        log = self.path / 'lookups.log'
        return log.read_text().splitlines() if log.exists() else []

    def files(self, drop=()):
        """Every table of the export, without times."""
        drop = VOLATILE | set(drop)
        tables = {}
        for name in ('references.jsonl', 'papers.jsonl'):
            tables[name] = [comparable(json.loads(line), drop)
                            for line in (self.path / f'out/run.{name}').read_text(encoding='utf-8').splitlines()]
        for name in ('references.csv', 'papers.csv', 'summary.csv', 'journals.csv'):
            with open(self.path / f'out/run.{name}', encoding='utf-8-sig', newline='') as handle:
                tables[name] = [comparable(row, drop) for row in csv.DictReader(handle)]
        summary = json.loads((self.path / 'out/run.summary.json').read_text())
        tables['summary.json'] = {key: value for key, value in summary.items() if key not in drop}
        return tables

    def manifest(self):
        return json.loads((self.path / 'out/run.manifest.json').read_text())


@pytest.fixture(scope='module')
def whole(tmp_path_factory):
    """The run that was never stopped."""
    folder = Folder(tmp_path_factory.mktemp('whole'))
    done = folder.run(*EXPORT)
    assert done.returncode == 0, done.stderr
    outcomes = {row['outcome'] for row in folder.files()['references.jsonl']}
    assert outcomes == {'verified', 'not_found', 'not_checked'}
    assert not (folder.path / 'out/run.partial.jsonl').exists()
    return folder


@pytest.fixture
def folder(tmp_path):
    return Folder(tmp_path / 'run')


@pytest.mark.parametrize('workers, kills', [(1, [3, 9, 1, 6, 4]), (6, [3, 2, 4])])
def test_a_run_killed_several_times_gives_the_same_files(whole, folder, workers, kills):
    partial, checkpoint = folder.path / 'out/run.partial.jsonl', folder.path / 'out/run.checkpoint.jsonl'
    for number, kill_after in enumerate(kills):
        assert folder.run(*EXPORT, '--max-workers', '2', kill_after=kill_after, workers=workers).returncode == -9
        if number % 2 == 0:
            # A line half written when the machine went down, cut inside a character.
            with open(partial, 'ab') as handle:
                handle.write('{"spec": "doi:10.5555/paper.1", "list": "\u00e9'.encode()[:-1])
            with open(checkpoint, 'ab') as handle:
                handle.write('{"index": 5, "input_spec": "doi:10.5555/paper.5", "title": "\u00e9'.encode()[:-1])
    stored_at = {entry['at'] for entry in read_jsonl(str(partial)) if 'at' in entry}
    done = folder.run(*EXPORT, workers=workers)
    assert done.returncode == 0, done.stderr
    # Which of two papers checked at the same time asks for a shared work first is chance, with or without a stop.
    drop = ('from_cache',) if workers > 1 else ()
    assert folder.files(drop) == whole.files(drop)
    rows = read_jsonl(str(folder.path / 'out/run.references.jsonl'))
    assert stored_at and {row['checked_at'] for row in rows} & stored_at
    assert not partial.exists()
    assert [session['status'] for session in folder.manifest()['sessions']] == ['aborted'] * len(kills) + ['completed']


def test_one_reference_at_a_time_nothing_is_looked_up_twice(whole, folder):
    for _ in range(3):
        assert folder.run(*EXPORT, '--disable-parallel', kill_after=13).returncode == -9
    assert folder.run(*EXPORT, '--disable-parallel').returncode == 0
    # The kill comes before the third lookup's result is stored: that one is repeated.
    assert len(folder.lookups) == len(whole.lookups) + 3
    assert folder.files() == whole.files()


def test_an_export_of_an_earlier_version_is_resumed(whole, folder):
    """3.4.x had no file for single references: finished papers are kept, the rest starts again."""
    assert folder.run(*EXPORT, kill_after=30).returncode == -9
    (folder.path / 'out/run.partial.jsonl').unlink()
    before = len(folder.lookups)
    done = folder.run(*EXPORT)
    assert done.returncode == 0 and 'papers already completed' in done.stdout
    assert len(folder.lookups) - before < len(whole.lookups)
    # A citation shared with a finished paper is looked up again, as it was in those versions.
    assert folder.files(('from_cache',)) == whole.files(('from_cache',))


def test_a_changed_option_or_list_is_never_answered_from_stored_results(folder):
    def spec(line):
        return line.split('\t')[0]

    assert folder.run(*EXPORT, '--disable-parallel', kill_after=5).returncode == -9
    before = len(folder.lookups)
    done = folder.run(*EXPORT, '--disable-parallel', '--extra-sources', 'open_library', kill_after=3)
    assert 'checked again' in done.stdout and 'were already checked' not in done.stdout
    assert folder.lookups[before:before + 3] == folder.lookups[:3]
    # Speed and output options do not change a result.
    before = len(folder.lookups)
    done = folder.run(*EXPORT, '--extra-sources', 'open_library', '--max-workers', '2', '--s2-max-attempts', '2',
                      '--report-file', 'r.json', kill_after=3)
    assert 'already checked' in done.stdout
    assert not {line for line in folder.lookups[before:]} & set(folder.lookups[:2])


def _journal(tmp_path, checker=None, **run):
    run = SimpleNamespace(**{'config': {}, 'structured_sources': (), 'min_negative_sources': 0, 'not_found_sources': (),
                             'no_llm': True, **run})
    journal = ReferenceJournal(str(tmp_path / 'x.partial.jsonl'), reference_journal.settings_key(checker or SimpleNamespace(), run))
    journal.start([], lambda *_args: None)
    return journal


def test_stored_results_need_the_same_list_settings_and_logic_version(tmp_path, monkeypatch):
    references = [{'title': f'Synthetic work {number}', 'year': 2000} for number in range(3)]
    result = ([{'error_type': 'year', 'error_details': 'x'}], 'https://example.org', {'ids': (1, 2), 3: {'a'}})

    def stored(changed=None, checker=None, **run):
        journal = _journal(tmp_path, checker, **run)
        paper = PaperJournal(journal, 'doi:10.5555/a', changed or [dict(ref) for ref in references])
        journal.close()
        return [outcome for outcome, _at in paper.results.values()]

    def write():
        journal = _journal(tmp_path)
        own = [dict(ref) for ref in references]
        paper = PaperJournal(journal, 'doi:10.5555/a', own)
        own[1]['_source_trace'] = {'queried': ['crossref']}     # a lookup adds to the reference
        paper.save(own[1], result)
        journal.close()
        paper.save(own[2], result)      # too late: a resumed run may own the file by now

    write()
    assert stored() == [result]
    assert stored([references[0], dict(references[1], year=2001), references[2]]) == []
    assert stored([references[1], references[0], references[2]]) == []
    assert stored(references[:2]) == []
    for change in ({'min_negative_sources': 2}, {'not_found_sources': ('crossref',)}, {'no_llm': False},
                   {'config': {'llm': {'provider': 'openai', 'model': 'm'}}}, {'config': {'an_option_added_later': True}}):
        assert stored(**change) == []
        write()
    assert stored(config={'max_workers': 2, 'paper_list': 'other.csv', 'contact_email_set': True}) == [result]
    monkeypatch.setattr('refchecker.core.verification_logic_version.VERIFICATION_LOGIC_VERSION', 999)
    assert stored() == []
    monkeypatch.undo()
    write()
    database = tmp_path / 'crossref.db'
    database.write_text('one')
    assert stored(checker=SimpleNamespace(db_paths={'crossref': str(database)})) == []
    _journal(tmp_path, config={'llm': {'provider': 'openai', 'api_key': 'sk-secret'}}).close()
    assert 'sk-secret' not in (tmp_path / 'x.partial.jsonl').read_text()


def test_only_values_that_come_back_unchanged_are_stored():
    value = {'a': [1, 2.5, None, True, ('x', ['y'])], 'b': {1: {'s'}, '~tuple': 'z'}, 'c': 'lone \ud800'}
    assert decode(json.loads(json.dumps(encode(value)))) == value
    for bad in (object(), {'when': __import__('datetime').date(2020, 1, 1)}, frozenset({1})):
        with pytest.raises(NotStorable):
            encode(bad)


def test_a_checkpoint_line_cut_inside_a_character_is_skipped(tmp_path):
    path = tmp_path / 'r.checkpoint.jsonl'
    path.write_bytes('{"index": 0, "title": "\u00e9'.encode()[:-1])
    assert bulk_pipeline._load_checkpoint(str(path), ['a']) == {}
    assert read_jsonl(str(path)) == []


def test_retrying_failed_answers_asks_the_source_and_not_the_stored_results(whole, folder):
    assert folder.run(*EXPORT, down='dblp.org', kill_after=30).returncode == -9
    rows = read_jsonl(str(folder.path / 'out/run.references.jsonl'))
    assert any('dblp:failed' in row['source_answers'] for row in rows)
    assert (folder.path / 'out/run.partial.jsonl').exists()
    done = folder.run(*EXPORT, '--retry-indeterminate')
    assert done.returncode == 0, done.stderr
    retried = folder.manifest()['sessions'][-1]['retry_indeterminate']
    assert retried['references_retried'] > 0 and retried['still_failed'] == 0


def test_a_retry_pass_that_is_stopped_keeps_every_row_and_goes_on(whole, folder):
    assert folder.run(*EXPORT, down='dblp.org').returncode == 0
    before = folder.files()['references.jsonl']
    stopped = folder.run(*EXPORT, '--retry-indeterminate', '--disable-parallel', signal_after=4, delay=0.05)
    assert stopped.returncode == 4 and 'resume with the same command' in stopped.stderr
    assert len(folder.files()['references.jsonl']) == len(before)
    done = folder.run(*EXPORT, '--retry-indeterminate')
    assert done.returncode == 0, done.stderr
    outcomes = [[row['outcome'] for row in files['references.jsonl']] for files in (folder.files(), whole.files())]
    assert outcomes[0] == outcomes[1] != [row['outcome'] for row in before]


# -- stopping --------------------------------------------------------------------------------------

def test_sigterm_finishes_running_lookups_saves_and_resumes(whole, folder):
    done = folder.run(*EXPORT, signal_after=20, delay=0.1)
    assert done.returncode == 4
    assert 'Asked to stop' in done.stderr and 'resume with the same command' in done.stderr
    assert re.search(r'Stopped by a termination signal: \d of 8 papers finished, \d+ references checked', done.stderr)
    # The lookups under way were finished and stored; no other was started.
    assert 20 <= len(folder.lookups) <= 26
    session = folder.manifest()['sessions'][-1]
    assert (session['status'], session['stop_reason'], session['exit_code']) == ('stopped', 'sigterm', 4)
    assert (folder.path / 'out/run.references.csv').exists()
    done = folder.run(*EXPORT)
    assert done.returncode == 0 and 'were already checked' in done.stdout
    assert folder.files() == whole.files() and len(folder.lookups) == len(whole.lookups)
    assert folder.manifest()['sessions'][-1]['references_reused'] > 0


def test_a_second_signal_stops_at_once(whole, folder):
    done = folder.run(*EXPORT, signal_after=20, signals=2, delay=3)
    assert done.returncode == 130 and 'resume with the same command' in done.stderr
    assert len(folder.lookups) < 20         # the lookups under way (3 s each) were not waited for
    assert folder.run(*EXPORT).returncode == 0
    assert folder.files() == whole.files()


def test_lookups_that_take_too_long_are_not_waited_for(folder):
    started = time.monotonic()
    assert folder.run(*EXPORT, signal_after=2, delay=60).returncode == 4
    assert time.monotonic() - started < 25


def test_max_runtime_and_a_report_in_one_json_document(folder):
    done = folder.run('--max-runtime', '3s', '--json', delay=0.5)
    assert done.returncode == 4, done.stderr
    report = json.loads(done.stdout)
    assert report['summary']['interrupted'] is True
    assert 'Stopped by --max-runtime' in done.stderr and 'add --research-export PREFIX' in done.stderr


def test_a_plain_list_run_resumes_unfinished_papers_too(folder):
    report = ('--report-file', 'report.json')
    assert folder.run(*report, signal_after=20, delay=0.1).returncode == 4
    assert json.loads((folder.path / 'report.json').read_text())['summary']['interrupted'] is True
    done = folder.run(*report)
    assert done.returncode == 0 and 'were already checked' in done.stdout
    resumed = json.loads((folder.path / 'report.json').read_text())
    assert sorted(path.name for path in folder.path.iterdir()) == ['lookups.log', 'papers.txt', 'report.json']
    other = Folder(folder.path.parent / 'whole')
    assert other.run(*report).returncode == 0
    never_stopped = json.loads((other.path / 'report.json').read_text())
    for document in (resumed, never_stopped):
        for key in ('generated_at', 'elapsed_seconds'):
            document.pop(key, None)
            document['summary'].pop(key, None)
        document['records'] = [comparable(record, ('original_reference',)) for record in document['records']]
    assert resumed == never_stopped


@pytest.mark.parametrize('text, seconds', [('2h', 7200), ('90m', 5400), ('1h30m', 5400), ('45s', 45), ('20', 1200), ('1.5 h', 5400)])
def test_durations(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize('text', ['', '0', 'soon', '-5m', '2d', '30m1h'])
def test_a_wrong_duration_is_refused(text):
    with pytest.raises(ValueError):
        parse_duration(text)


def test_a_model_answer_is_not_waited_for_after_a_stop():
    from concurrent.futures import Future
    result = SimpleNamespace(errors=[], total_unverified_refs=0)
    begun = time.monotonic()
    with pytest.raises(bulk_pipeline.RunStopped):
        bulk_pipeline._finalize_hallucination_on_result(result, [(None, {}, Future())], give_up=lambda: True)
    assert time.monotonic() - begun < 5


def test_a_citation_check_ends_with_the_run(monkeypatch):
    from refchecker.claims import runner
    from refchecker.notices.job import NoticeJob, group
    job = runner.ClaimCheckJob(runner.Options(), lambda: None)
    asked = threading.Event()

    def check(*_args, should_stop, **_options):
        asked.set()
        while not should_stop():
            time.sleep(0.01)
        return {'state': 'interrupted'}

    monkeypatch.setattr(runner, 'run_citation_check', check)
    jobs = group(NoticeJob(), job)
    jobs.should_stop = asked.is_set
    assert jobs.cut_short is False
    monkeypatch.setattr(job, '_report', lambda *_args: None)
    job.check(runner.document_from_text('A claim [1].'), [], {'id': 'a'})
    assert jobs.cut_short is True


# -- progress --------------------------------------------------------------------------------------

def test_progress_only_prints_no_finding_and_keeps_the_files_complete(whole, folder):
    stopped = folder.run(*EXPORT, '--progress-only', '--output-file', 'findings.txt', '--report-file', 'r.json', signal_after=20, delay=0.05)
    done = folder.run(*EXPORT, '--progress-only', '--output-file', 'findings.txt', '--report-file', 'r.json', '--validation-sample', '4')
    assert (stopped.returncode, done.returncode) == (4, 0)
    shown = stopped.stdout + stopped.stderr + done.stdout + done.stderr
    assert 'response of' not in shown       # no title of a cited work
    assert not re.search(r'(?i)unverified|not.found|error|warning|hallucin|flagged|verified|same work|retract|\bfail=', shown), shown
    assert 'refs=' in done.stderr and 'refs=' not in done.stdout
    assert 'References processed: 96' in done.stdout and 'Findings are not shown' in done.stdout
    assert folder.files() == whole.files()
    assert json.loads((folder.path / 'r.json').read_text())['summary']['total_unverified_refs'] > 0
    assert 'Could not verify' in (folder.path / 'findings.txt').read_text() or 'response of' in (folder.path / 'findings.txt').read_text()


def test_progress_only_needs_a_place_for_the_findings(folder):
    done = folder.run('--progress-only')
    assert done.returncode == 1 and 'would be lost' in done.stderr
    assert folder.run('--progress-only', '--json').returncode == 1
    assert folder.lookups == []


def test_references_count_over_all_sessions(folder):
    assert folder.run(*EXPORT, signal_after=30, delay=0.02).returncode == 4
    done = folder.run(*EXPORT)
    counts = [tuple(map(int, match)) for match in re.findall(r'\[refchecker\] \d/8 papers .* refs=(\d+)/(\d+) ', done.stderr)]
    assert counts[0][0] > 24 and counts[-1] == (96, 96)
    assert all(done_ <= known for done_, known in counts) and counts == sorted(counts)


def test_a_line_is_written_while_a_long_list_is_checked(monkeypatch):
    import io
    from refchecker.core import research_export, run_progress
    stream, seen = io.StringIO(), []
    run = research_export.ResearchRun(progress_stream=stream, progress_callback=seen.append)
    run.begin_progress(0, 3)
    run.progress.open_paper('a', 300)
    run.heartbeat()
    assert stream.getvalue() == ''
    run._line_clock -= run_progress.LINE_SECONDS
    run._callback_clock -= run_progress.CALLBACK_SECONDS
    run.progress.add('a', 5)
    run.heartbeat()
    run.heartbeat()
    assert stream.getvalue().count('\n') == 1 and 'refs=5/300 ' in stream.getvalue()
    assert (seen[0]['references'], seen[0]['references_known'], seen[0]['eta_seconds']) == (5, 300, None)


# -- other -----------------------------------------------------------------------------------------

def test_every_local_database_reaches_the_workers_of_a_list_run(monkeypatch, tmp_path):
    """Only the Semantic Scholar database used to be handed on."""
    seen = {}

    class Checker:
        def __init__(self, **options):
            seen.update(options)

    root = Checker()
    root.db_paths, root.db_path = {'s2': 's2.db', 'crossref': 'crossref.db'}, 's2.db'
    seen.clear()
    bulk_pipeline._BulkCheckerConfig.from_checker(root).create_worker_checker()
    assert seen['db_paths'] == {'s2': 's2.db', 'crossref': 'crossref.db'}


def test_one_paper_stops_on_sigterm_like_ctrl_c_with_its_own_code(folder):
    (folder.path / 'refs.bib').write_text('\n'.join(
        f'@article{{r{n}, title={{Synthetic study number {n} on trial arms}}, author={{Roe, Ann}}, journal={{J Example Stud}}, year=2020}}'
        for n in range(12)))
    environment = {**os.environ, 'PYTHONPATH': f'{ROOT / "src"}{os.pathsep}{ROOT}', 'RUN_LOG': str(folder.path / 'lookups.log'),
                   'RUN_SIGNAL_AFTER': '5', 'RUN_DELAY': '0.3', 'PYTHONIOENCODING': 'utf-8', 'PYTHONDONTWRITEBYTECODE': '1'}
    done = subprocess.run([sys.executable, str(Path(__file__).with_name('_resumable_run_scenario.py')), '--paper', 'refs.bib', '--no-llm',
                           '--max-workers', '2', '--json'], cwd=folder.path, env=environment, capture_output=True, text=True, timeout=60)
    assert done.returncode == 4, done.stderr
    assert json.loads(done.stdout)['summary']['interrupted'] is True and 'Stopped by a termination signal' in done.stderr
