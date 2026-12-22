"""``--retry-indeterminate``: re-verify only the references a source failed on.

On resume of a research export, the references whose ``source_answers`` hold a
``failed(...)`` answer are verified again with the current settings and their
rows replaced; every other row stays byte-identical, and the paper table,
summaries and manifest are rewritten to match. The same through the CLI and
the web UI's resume endpoint. Lookups are stubbed: no network.
"""

import asyncio
import csv
import io
import json
import sys
from types import SimpleNamespace

import pytest

from refchecker.core import bulk_pipeline, corpus
from refchecker.core import refchecker as refchecker_module
from refchecker.core import research_export as rx
from refchecker.core.bulk_pipeline import run_bulk_paper_check
from refchecker.core.corpus import StructuredPaper, StructuredResult
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.core.research_cli import research_command_line, validate_research_args
from refchecker.core.research_export import ResearchRun

ANSWERED = {'queried': ['crossref', 'openalex', 'semantic_scholar'], 'failed': []}
RATE_LIMITED = {'queried': ['crossref', 'openalex', 'semantic_scholar'],
                'failed': [{'name': 'semantic_scholar', 'failure_type': 'rate_limited'}]}
UNVERIFIED = [{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}]


def _reference(title, **extra):
    reference = {'title': title, 'authors': ['Ann Author', 'Bob Writer'], 'year': 2020, 'venue': 'Journal of Tests',
                 'journal': 'Journal of Tests', 'url': '', 'doi': '', 'type': 'non-arxiv',
                 'raw_text': f'Author A, Writer B. {title}. Journal of Tests. 2020.'}
    reference.update(extra)
    return reference


PAPERS = {
    'doi:10.1000/one': [
        _reference('A real paper about cells'),
        _reference('A flaky lookup that exists after all', pmid='12345678'),
        _reference('A fabricated paper nobody wrote'),
    ],
    'doi:10.1000/two': [
        _reference('A flaky lookup that nobody has'),
        _reference('A real paper about genes'),
    ],
    'doi:10.1000/three': [_reference('A real paper about proteins')],
}
SPECS = list(PAPERS)


def _match(title):
    return {'title': title, 'year': 2020, 'venue': 'Journal of Tests',
            'authors': [{'name': 'Ann Author'}, {'name': 'Bob Writer'}],
            'externalIds': {'DOI': '10.1000/' + title.split()[-1]}, '_matched_database': 'CrossRef'}


@pytest.fixture
def stub(monkeypatch, tmp_path):
    """Structured papers and a lookup whose rate limit can be lifted (state.recovered)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path / 'data'))
    for name in ('REFCHECKER_CONTACT_EMAIL', 'NCBI_API_KEY', 'SEMANTIC_SCHOLAR_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    state = SimpleNamespace(recovered=False, verified=[], references=[])

    def fake_fetch(spec_type, identifier, sources=(), session=None):
        spec = corpus.canonical_spec(spec_type, identifier)
        paper = StructuredPaper(spec, title=f'Paper {identifier}', year=2024, venue='Citing Journal')
        return StructuredResult(paper, [dict(ref) for ref in PAPERS[spec]], 'crossref_deposited', [])

    def fake_verify(self, source_paper, reference):
        title = reference['title']
        state.verified.append(title)
        state.references.append(dict(reference))
        if 'flaky' in title and not state.recovered:
            reference['_source_trace'] = RATE_LIMITED
            return (list(UNVERIFIED), None, None)
        reference['_source_trace'] = ANSWERED
        if 'fabricated' in title or 'nobody has' in title:
            return (list(UNVERIFIED), None, None)
        return ([], 'https://doi.org/10.1000/' + title.split()[-1], _match(title))

    monkeypatch.setattr(corpus, 'fetch_structured_paper', fake_fetch)
    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', fake_verify)
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda self, bibliography: None)
    monkeypatch.setattr(bulk_pipeline, '_batch_prefetch_ss_metadata', lambda *args, **kwargs: None)

    def run(prefix, **options):
        root = ArxivReferenceChecker(llm_config={'disabled': True}, enable_parallel=False)
        root.research_run = ResearchRun(export_prefix=str(prefix), structured_sources=('crossref',), no_llm=True,
                                        **options)
        run_bulk_paper_check(root, SPECS)
        return root.research_run

    def run_cli(*argv):
        monkeypatch.setattr(sys, 'argv', ['academic-refchecker', *argv])
        return refchecker_module.main()

    state.run = run
    state.run_cli = run_cli
    return state


def _lines(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read().splitlines()


def _by_key(lines):
    return {(row['input_spec'], row['ref_index']): line for line, row in ((line, json.loads(line)) for line in lines)}


def _csv_rows(path):
    with open(path, encoding='utf-8', newline='') as handle:
        return list(csv.DictReader(handle))


def test_resume_requeries_only_failed_references_and_keeps_the_rest(stub, tmp_path):
    prefix = tmp_path / 'audit'
    first = stub.run(prefix)
    export = first.export
    before = _by_key(_lines(export.references_jsonl))
    before_rows = {key: json.loads(line) for key, line in before.items()}
    flaky = {key for key, row in before_rows.items() if 'flaky' in row['ref_title']}
    assert len(flaky) == 2
    assert all(before_rows[key]['outcome'] == 'indeterminate' for key in flaky)
    assert all('semantic_scholar:failed(rate_limited)' in before_rows[key]['source_answers'] for key in flaky)
    before_csv = {(row['input_spec'], row['ref_index']): row for row in _csv_rows(export.references_csv)}
    before_papers = {paper['input_spec']: paper for paper in rx.read_jsonl(export.papers_jsonl)}

    # The rate limit has lifted; resume with --retry-indeterminate.
    stub.recovered = True
    stub.verified.clear()
    stub.references.clear()
    second = stub.run(prefix, retry_indeterminate=True)

    # Only the two references with a failed answer were looked up again,
    # from their stored inputs (the PMID survives the round trip).
    assert sorted(stub.verified) == ['A flaky lookup that exists after all', 'A flaky lookup that nobody has']
    assert any(ref.get('pmid') == '12345678' for ref in stub.references)

    after = _by_key(_lines(export.references_jsonl))
    assert set(after) == set(before)
    for key in set(before) - flaky:
        assert after[key] == before[key], key  # byte-identical
    after_rows = {key: json.loads(line) for key, line in after.items()}
    recovered = after_rows[('doi:10.1000/one', 2)]
    assert recovered['outcome'] == 'verified' and recovered['verdict'] == 'verified'
    assert 'failed' not in recovered['source_answers'] and recovered['sources_failed'] == []
    assert recovered['matched_source'] == 'CrossRef'
    negative = after_rows[('doi:10.1000/two', 1)]
    assert negative['outcome'] == 'not_found' and negative['flagged'] is True
    assert negative['source_answers'] == 'crossref:negative; openalex:negative; semantic_scholar:negative'
    # The parsed reference and paper context are kept as they were.
    for key in flaky:
        for column in rx.REFERENCE_COLUMNS[:rx.REFERENCE_COLUMNS.index('outcome')]:
            assert after_rows[key][column] == before_rows[key][column], (key, column)

    # CSV: the other rows are unchanged; the retried ones match their JSONL.
    after_csv = {(row['input_spec'], row['ref_index']): row for row in _csv_rows(export.references_csv)}
    for key in before_csv:
        if (key[0], int(key[1])) not in flaky:
            assert after_csv[key] == before_csv[key]
    assert after_csv[('doi:10.1000/one', '2')]['outcome'] == 'verified'

    # Paper rows and summaries match the rows.
    papers = {paper['input_spec']: paper for paper in rx.read_jsonl(export.papers_jsonl)}
    assert papers['doi:10.1000/three'] == before_papers['doi:10.1000/three']
    assert (before_papers['doi:10.1000/one']['n_indeterminate'], papers['doi:10.1000/one']['n_indeterminate']) == (1, 0)
    assert papers['doi:10.1000/one']['n_verified'] == before_papers['doi:10.1000/one']['n_verified'] + 1
    assert papers['doi:10.1000/two']['n_not_found'] == 1 and papers['doi:10.1000/two']['n_flagged'] == 1
    summary = json.load(open(export.summary_json))
    rows = list(after_rows.values())
    assert summary['overall']['references_all'] == len(rows)
    assert summary['overall']['indeterminate'] == sum(row['outcome'] == 'indeterminate' for row in rows) == 0
    assert summary['overall']['verified'] == sum(row['outcome'] == 'verified' for row in rows)
    assert summary['overall']['flagged_all'] == sum(bool(row['flagged']) for row in rows)
    papers_csv = {row['input_spec']: row for row in _csv_rows(export.papers_csv)}
    assert papers_csv['doi:10.1000/one']['n_indeterminate'] == '0'

    manifest = json.load(open(export.manifest_json))
    assert len(manifest['sessions']) == 2
    assert manifest['sessions'][-1]['retry_indeterminate'] == {
        'references_retried': 2, 'papers_affected': 2, 'recovered': 2, 'still_failed': 0, 'outcome_changed': 2,
        'skipped_source_refusing': 0, 'refusing_sources': [],
    }
    assert 'retry_indeterminate' not in manifest['sessions'][0]
    assert manifest['counts']['indeterminate'] == 0
    assert second.retry_indeterminate_stats['recovered'] == 2


def test_a_reference_that_still_fails_keeps_its_failed_answer(stub, tmp_path):
    prefix = tmp_path / 'audit'
    stub.run(prefix)
    stub.verified.clear()
    run = stub.run(prefix, retry_indeterminate=True)  # still rate limited
    assert sorted(stub.verified) == ['A flaky lookup that exists after all', 'A flaky lookup that nobody has']
    assert run.retry_indeterminate_stats['still_failed'] == 2
    rows = rx.read_jsonl(run.export.references_jsonl)
    assert sum(row['outcome'] == 'indeterminate' for row in rows) == 2


def test_without_the_option_a_resume_changes_nothing(stub, tmp_path):
    prefix = tmp_path / 'audit'
    run = stub.run(prefix)
    before = _lines(run.export.references_jsonl)
    stub.recovered = True
    stub.verified.clear()
    stub.run(prefix)
    assert stub.verified == []
    assert _lines(run.export.references_jsonl) == before


def test_sessions_record_tool_version_and_git_sha(stub, tmp_path, monkeypatch):
    from refchecker.__version__ import __version__
    monkeypatch.setattr(rx, 'git_revision', lambda: 'abc1234')
    prefix = tmp_path / 'audit'
    stub.run(prefix)
    monkeypatch.setattr(rx, 'git_revision', lambda: 'def5678')
    run = stub.run(prefix, retry_indeterminate=True)
    manifest = json.load(open(run.export.manifest_json))
    assert [session['git_sha'] for session in manifest['sessions']] == ['abc1234', 'def5678']
    assert all(session['tool_version'] == __version__ for session in manifest['sessions'])
    assert manifest['git_sha'] == 'def5678'


def test_rows_from_older_exports_are_rebuilt_from_their_columns():
    row = {'ref_title': 'A title', 'ref_authors': ['Ann Author', 'et al.'], 'ref_year': 2019,
           'ref_venue': 'Journal of Tests', 'ref_doi': '10.1000/x', 'ref_url': 'https://pubmed.ncbi.nlm.nih.gov/1234567/',
           'raw_text': 'Author A. A title. 2019.', 'extraction_confidence': 'low', 'ref_arxiv_id': ''}
    reference = rx.reference_from_row(row)
    assert reference['title'] == 'A title' and reference['authors'] == ['Ann Author', 'et al.']
    assert reference['doi'] == '10.1000/x' and reference['pmid'] == '1234567'
    assert reference['type'] == 'non-arxiv' and reference['extraction_confidence'] == 'low'
    assert rx.row_has_failed_answer({'source_answers': 'crossref:negative; semantic_scholar:failed(rate_limited)'})
    assert not rx.row_has_failed_answer({'source_answers': 'crossref:negative; dblp:not_applicable(non_cs_venue)'})


def test_option_validation_and_command_line():
    args = SimpleNamespace(retry_indeterminate=True, research_export=None)
    assert validate_research_args(args) == '--retry-indeterminate requires --research-export PREFIX'
    assert validate_research_args(SimpleNamespace(s2_rps=0)) == '--s2-rps must be greater than 0'
    assert validate_research_args(SimpleNamespace(s2_max_attempts=0)) == '--s2-max-attempts must be at least 1'
    argv = research_command_line(SimpleNamespace(research_export='x', retry_indeterminate=True, s2_rps=0.5,
                                                 s2_max_attempts=8))
    assert '--retry-indeterminate' in argv
    assert argv[argv.index('--s2-rps') + 1] == '0.5' and argv[argv.index('--s2-max-attempts') + 1] == '8'


# ---------------------------------------------------------------------------
# CLI and web UI give the same result
# ---------------------------------------------------------------------------

def _strip_volatile(value):
    if isinstance(value, dict):
        return {key: _strip_volatile(item) for key, item in value.items()
                if not key.endswith('_at') and key not in ('elapsed_seconds',)}
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value


def _sorted_rows(text):
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return sorted((_strip_volatile(row) for row in rows), key=lambda row: (row['input_spec'], row['ref_index']))


@pytest.fixture
def webui(monkeypatch, tmp_path):
    from backend import main as backend_main
    from backend.database import Database

    temp_db = Database(str(tmp_path / 'webui.db'))
    asyncio.run(temp_db.init_db())
    monkeypatch.setattr(backend_main, 'db', temp_db)

    async def nothing():
        return {}

    async def no_cache_dir():
        return None

    async def record_message(*_args):
        return None

    monkeypatch.setattr(backend_main, '_get_configured_database_paths', nothing)
    monkeypatch.setattr(backend_main, '_get_configured_cache_dir', no_cache_dir)
    monkeypatch.setattr(backend_main.manager, 'send_message', record_message)
    user = backend_main.UserInfo(id=0, name='Local User', provider='local', is_admin=True)
    backend_main.app.dependency_overrides[backend_main.require_user] = lambda: user
    backend_main.active_checks.clear()
    try:
        yield backend_main
    finally:
        backend_main.app.dependency_overrides.clear()
        backend_main.active_checks.clear()


def _call(backend_main, method, url, **kwargs):
    import httpx

    async def scenario():
        transport = httpx.ASGITransport(app=backend_main.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://webui') as client:
            response = await client.request(method, url, **kwargs)
            assert response.status_code == 200, response.text
            run = response.json()
            handle = backend_main.active_checks.get(run.get('run_id'))
            if handle:
                await handle['asyncio_task']
            final = await client.get(f"/api/research/runs/{run['run_id']}")
            files = {}
            for name in ('references.jsonl', 'summary.json', 'manifest.json'):
                files[name] = (await client.get(f"/api/research/runs/{run['run_id']}/files/{name}")).content
            return final.json(), files
    return asyncio.run(scenario())


def test_cli_and_webui_resume_with_retry_indeterminate_match(stub, webui, tmp_path):
    listing = tmp_path / 'papers.txt'
    listing.write_text('\n'.join(SPECS) + '\n')
    cli_prefix = tmp_path / 'cli' / 'audit'
    base = ['--paper-list', str(listing), '--no-llm', '--research-export', str(cli_prefix),
            '--structured-sources', 'crossref', '--s2-rps', '0.5']
    stub.recovered = False
    stub.run_cli(*base)
    web_run, _files = _call(webui, 'POST', '/api/research/runs',
                            data={'identifiers': '\n'.join(SPECS), 'no_llm': 'true',
                                  'structured_sources': 'crossref', 's2_rps': '0.5'})
    assert web_run['options']['s2_rps'] == 0.5

    stub.recovered = True
    stub.verified.clear()
    stub.run_cli(*base, '--retry-indeterminate')
    cli_verified = sorted(stub.verified)
    stub.verified.clear()
    final, files = _call(webui, 'POST', f"/api/research/runs/{web_run['run_id']}/resume",
                         data={'retry_indeterminate': 'true'})
    assert sorted(stub.verified) == cli_verified == ['A flaky lookup that exists after all',
                                                     'A flaky lookup that nobody has']
    assert final['status'] == 'completed' and final['options']['retry_indeterminate'] is True

    cli_rows = _sorted_rows((tmp_path / 'cli' / 'audit.references.jsonl').read_text())
    web_rows = _sorted_rows(files['references.jsonl'].decode())
    for rows in (cli_rows, web_rows):
        for row in rows:
            row.pop('paper_url', None)
    assert web_rows == cli_rows
    cli_summary = json.loads((tmp_path / 'cli' / 'audit.summary.json').read_text())
    assert json.loads(files['summary.json'])['overall'] == cli_summary['overall']
    web_manifest = json.loads(files['manifest.json'])
    cli_manifest = json.loads((tmp_path / 'cli' / 'audit.manifest.json').read_text())
    assert web_manifest['sessions'][-1]['retry_indeterminate'] == cli_manifest['sessions'][-1]['retry_indeterminate']
    assert '--retry-indeterminate' in web_manifest['config']['command_line']
    assert web_manifest['config']['semantic_scholar_rate']['rps'] == 0.5 == cli_manifest['config']['semantic_scholar_rate']['rps']


def test_retry_pass_reports_progress_and_saves_partial_results(stub, tmp_path, monkeypatch):
    prefix = tmp_path / 'audit'
    stub.run(prefix)
    stub.recovered = True

    # Save after every paper, and record what each save held.
    monkeypatch.setattr(rx, 'RETRY_CHECKPOINT_SECONDS', 0.0)
    saves = []
    original = rx.ResearchExport.replace_all

    def spy(self, papers, rows):
        saves.append([dict(row) for row in rows])
        return original(self, papers, rows)

    monkeypatch.setattr(rx.ResearchExport, 'replace_all', spy)
    payloads, stream = [], io.StringIO()
    second = stub.run(prefix, retry_indeterminate=True, progress_callback=payloads.append, progress_stream=stream)

    retry = [payload for payload in payloads if payload.get('phase') == 'retry_indeterminate']
    assert retry[0]['retry_done'] == 0 and retry[0]['retry_total'] == 2
    assert retry[-1]['retry_done'] == 2 and retry[-1]['retry_recovered'] >= 1
    assert retry[-1]['retry_papers_done'] == retry[-1]['retry_papers_total'] == 2
    # The paper counters ride along, since the web UI replaces the whole payload.
    assert retry[-1]['total'] == len(second.input_specs) and 'references' in retry[-1]
    assert '[refchecker] retry-indeterminate 2/2 refs' in stream.getvalue()

    # A save happened between the two papers, holding the first paper's
    # re-verified row: a pass stopped there would keep it.
    assert len(saves) >= 2
    between = {(row['input_spec'], row['ref_index']): row for row in saves[0]}
    first_paper = next(spec for spec in ('doi:10.1000/one', 'doi:10.1000/two')
                       if any('failed' not in row['source_answers'] and 'flaky' in row['ref_title']
                              for key, row in between.items() if key[0] == spec))
    assert first_paper


DBLP_REFUSED = {'queried': ['crossref', 'openalex', 'semantic_scholar', 'dblp'],
                'failed': [{'name': 'dblp', 'failure_type': 'non_json_response'}]}


@pytest.mark.parametrize('dblp_answers, requeried, skipped', [(False, 0, 2), (True, 2, 0)])
def test_references_failed_only_by_a_refusing_source_are_not_requeried(
        stub, tmp_path, monkeypatch, dblp_answers, requeried, skipped):
    # The first run records DBLP's bot-check page as the only failed answer.
    monkeypatch.setattr(sys.modules[__name__], 'RATE_LIMITED', DBLP_REFUSED)
    prefix = tmp_path / 'audit'
    stub.run(prefix)
    before = _lines(rx.ResearchExport(str(prefix)).references_jsonl)
    probed = []

    def fake_probe(hybrid, name):
        probed.append(name)
        return dblp_answers

    monkeypatch.setattr(bulk_pipeline, '_source_answers_now', fake_probe)
    stub.verified.clear()
    run = stub.run(prefix, retry_indeterminate=True)
    assert probed == ['dblp']
    assert len(stub.verified) == requeried
    stats = run.retry_indeterminate_stats
    assert stats['skipped_source_refusing'] == skipped
    assert stats['refusing_sources'] == ([] if dblp_answers else ['dblp'])
    if not dblp_answers:
        assert _lines(run.export.references_jsonl) == before


def test_a_rate_limited_answer_is_retried_even_when_dblp_refuses(stub, tmp_path, monkeypatch):
    both = {'queried': ['crossref', 'openalex', 'semantic_scholar', 'dblp'],
            'failed': [{'name': 'dblp', 'failure_type': 'non_json_response'},
                       {'name': 'semantic_scholar', 'failure_type': 'rate_limited'}]}
    monkeypatch.setattr(sys.modules[__name__], 'RATE_LIMITED', both)
    prefix = tmp_path / 'audit'
    stub.run(prefix)
    monkeypatch.setattr(bulk_pipeline, '_source_answers_now', lambda hybrid, name: False)
    monkeypatch.setattr(sys.modules[__name__], 'RATE_LIMITED', DBLP_REFUSED)
    stub.verified.clear()
    run = stub.run(prefix, retry_indeterminate=True)
    assert len(stub.verified) == 2
    stats = run.retry_indeterminate_stats
    # Semantic Scholar answered this time; only the refusing DBLP is left.
    assert stats['recovered'] == 2 and stats['still_failed'] == 0 and stats['skipped_source_refusing'] == 0


def test_row_failed_answers_and_ignored_sources():
    row = {'source_answers': 'crossref:negative; dblp:failed(non_json_response); semantic_scholar:failed(rate_limited)'}
    assert rx.row_failed_answers(row) == {'dblp': 'non_json_response', 'semantic_scholar': 'rate_limited'}
    assert rx.row_has_failed_answer(row, ignore_sources=['dblp'])
    assert not rx.row_has_failed_answer({'source_answers': 'crossref:negative; dblp:failed(non_json_response)'},
                                        ignore_sources=['dblp'])


def test_source_probe_only_skips_on_a_confirmed_refusal():
    class Refusing:
        def probe_available(self):
            return False

    class Broken:
        def probe_available(self):
            raise RuntimeError('boom')

    hybrid = SimpleNamespace(dblp=Refusing(), openalex=object(), pubmed=Broken())
    assert bulk_pipeline._source_answers_now(hybrid, 'dblp') is False
    assert bulk_pipeline._source_answers_now(hybrid, 'openalex') is True  # no probe
    assert bulk_pipeline._source_answers_now(hybrid, 'pubmed') is True    # probe error
    assert bulk_pipeline._source_answers_now(None, 'dblp') is True


# ---------------------------------------------------------------------------
# --retry-sources: only references where one of the named sources failed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('sources, requeried', [(('semantic_scholar',), 2), (('dblp',), 0)])
def test_retry_sources_limits_the_pass_to_those_sources(stub, tmp_path, sources, requeried):
    prefix = tmp_path / 'audit'
    stub.run(prefix)
    before = _lines(rx.ResearchExport(str(prefix)).references_jsonl)
    stub.recovered = True
    stub.verified.clear()
    run = stub.run(prefix, retry_sources=sources)
    assert run.retry_indeterminate is True  # implied
    assert len(stub.verified) == requeried
    if not requeried:
        assert _lines(run.export.references_jsonl) == before
    manifest = json.load(open(run.export.manifest_json))
    assert manifest['sessions'][-1]['retry_indeterminate']['retry_sources'] == list(sources)


def test_retry_sources_validation_and_command_line():
    assert validate_research_args(SimpleNamespace(retry_sources='s2', research_export=None)) == \
        '--retry-sources requires --research-export PREFIX'
    message = validate_research_args(SimpleNamespace(retry_sources='nosuchsource', research_export='x'))
    assert message and '--retry-sources' in message and 'nosuchsource' in message
    assert validate_research_args(SimpleNamespace(retry_sources=' , ', research_export='x')) == \
        '--retry-sources needs at least one source name'
    argv = research_command_line(SimpleNamespace(research_export='x', retry_sources='s2,dblp'))
    assert '--retry-indeterminate' in argv
    assert argv[argv.index('--retry-sources') + 1] == 'semantic_scholar,dblp'


def test_cli_and_webui_resume_with_retry_sources_match(stub, webui, tmp_path):
    listing = tmp_path / 'papers.txt'
    listing.write_text('\n'.join(SPECS) + '\n')
    cli_prefix = tmp_path / 'cli' / 'audit'
    base = ['--paper-list', str(listing), '--no-llm', '--research-export', str(cli_prefix),
            '--structured-sources', 'crossref']
    stub.recovered = False
    stub.run_cli(*base)
    web_run, _files = _call(webui, 'POST', '/api/research/runs',
                            data={'identifiers': '\n'.join(SPECS), 'no_llm': 'true', 'structured_sources': 'crossref'})

    stub.recovered = True
    stub.verified.clear()
    stub.run_cli(*base, '--retry-sources', 's2')
    cli_verified = sorted(stub.verified)
    stub.verified.clear()
    final, files = _call(webui, 'POST', f"/api/research/runs/{web_run['run_id']}/resume",
                         data={'retry_indeterminate': 'true', 'retry_sources': 's2'})
    assert sorted(stub.verified) == cli_verified and len(cli_verified) == 2
    assert final['options']['retry_sources'] == 's2'
    cli_rows = _sorted_rows((tmp_path / 'cli' / 'audit.references.jsonl').read_text())
    web_rows = _sorted_rows(files['references.jsonl'].decode())
    for rows in (cli_rows, web_rows):
        for row in rows:
            row.pop('paper_url', None)
    assert web_rows == cli_rows
    web_manifest = json.loads(files['manifest.json'])
    cli_manifest = json.loads((tmp_path / 'cli' / 'audit.manifest.json').read_text())
    assert web_manifest['sessions'][-1]['retry_indeterminate'] == cli_manifest['sessions'][-1]['retry_indeterminate']
    assert web_manifest['sessions'][-1]['retry_indeterminate']['retry_sources'] == ['semantic_scholar']
    assert '--retry-sources' in web_manifest['config']['command_line']
