"""Research mode and benchmark: the web UI endpoints and the CLI give the same results.

The same paper list / labelled file goes through ``refchecker.core.refchecker.main``
and through the FastAPI endpoints (``/api/research/runs``, ``/api/benchmark/runs``);
both use the shared core, so the per-reference rows, paper rows, summaries and
benchmark results must match. Lookups are stubbed, so nothing touches the network.
"""

import asyncio
import csv
import json
import sys

import httpx
import pytest

from refchecker.core import bulk_pipeline, corpus
from refchecker.core import refchecker as refchecker_module
from refchecker.core.corpus import StructuredPaper, StructuredResult
from refchecker.core.refchecker import ArxivReferenceChecker

CONTACT = 'lab@example.org'
NCBI_KEY = 'NCBI-SECRET-123'


def _reference(title):
    return {'title': title, 'authors': ['Ann Author'], 'year': 2020, 'venue': 'Journal of Tests',
            'journal': 'Journal of Tests', 'url': '', 'doi': '', 'type': 'non-arxiv', 'raw_text': title,
            'jats_publication_type': 'journal'}


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    """Stub structured-source fetches and verification; record the contact details used."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path / 'data'))
    for name in ('REFCHECKER_CONTACT_EMAIL', 'NCBI_API_KEY', 'SEMANTIC_SCHOLAR_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    seen = {'contacts': []}

    def fake_fetch(spec_type, identifier, sources=(), session=None):
        seen['contacts'].append((corpus._contact_email(), corpus._ncbi_api_key()))
        spec = corpus.canonical_spec(spec_type, identifier)
        if identifier.endswith('missing'):
            raise LookupError(f'No structured reference list available for {spec}')
        paper = StructuredPaper(spec, title=f'Paper {identifier}', year=2023, venue='Deposited Venue')
        references = [_reference(f'Real work {identifier} {i}') for i in range(3)] + [_reference(f'Invented work {identifier}')]
        return StructuredResult(paper, references, 'crossref_deposited', [])

    def fake_verify(self, source_paper, reference):
        reference['_source_trace'] = {'queried': ['crossref', 'openalex'], 'failed': []}
        title = reference.get('title') or ''
        if title.startswith('Invented') or 'fabricated' in title.lower():
            return ([{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}], None, None)
        if 'wrong year' in title.lower():
            return ([{'error_type': 'year', 'error_details': 'Year mismatch: cited 2020, actual 2019'}],
                    'https://doi.org/10.1/y', {'title': title, 'year': 2019, '_matched_database': 'CrossRef'})
        return ([], 'https://doi.org/10.1/ok', {'title': title, 'year': 2020, '_matched_database': 'CrossRef'})

    monkeypatch.setattr(corpus, 'fetch_structured_paper', fake_fetch)
    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', fake_verify)
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda self, bibliography: None)
    monkeypatch.setattr(bulk_pipeline, '_batch_prefetch_ss_metadata', lambda *args, **kwargs: None)

    def run_cli(*argv):
        monkeypatch.setattr(sys, 'argv', ['academic-refchecker', *argv])
        return refchecker_module.main()

    seen['run_cli'] = run_cli
    return seen


@pytest.fixture
def webui(monkeypatch, tmp_path):
    """The FastAPI app in single-user mode with a throwaway database; no lifespan."""
    from backend import main as backend_main
    from backend.database import Database

    temp_db = Database(str(tmp_path / 'webui.db'))
    asyncio.run(temp_db.init_db())
    monkeypatch.setattr(backend_main, 'db', temp_db)

    async def no_databases():
        return {}

    async def no_cache_dir():
        return None  # the CLI runs above use no --cache either

    monkeypatch.setattr(backend_main, '_get_configured_database_paths', no_databases)
    monkeypatch.setattr(backend_main, '_get_configured_cache_dir', no_cache_dir)
    messages = []

    async def record_message(session_id, message_type, data):
        messages.append((session_id, message_type, data))

    monkeypatch.setattr(backend_main.manager, 'send_message', record_message)
    UserInfo = backend_main.UserInfo
    user = {'u': UserInfo(id=0, name='Local User', provider='local', is_admin=True)}
    backend_main.app.dependency_overrides[backend_main.require_user] = lambda: user['u']
    backend_main.active_checks.clear()
    try:
        yield backend_main, messages, user
    finally:
        backend_main.app.dependency_overrides.clear()
        backend_main.active_checks.clear()


async def _request(app, method, url, **kwargs):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://webui') as client:
        return await client.request(method, url, **kwargs)


def _run_endpoint_and_wait(backend_main, method, url, **kwargs):
    """Call an endpoint that starts a run and wait for the run to finish (same event loop)."""
    async def scenario():
        response = await _request(backend_main.app, method, url, **kwargs)
        assert response.status_code == 200, response.text
        run = response.json()
        handle = backend_main.active_checks.get(run['run_id'])
        if handle:
            await handle['asyncio_task']
        final = await _request(backend_main.app, 'GET', f"/api/research/runs/{run['run_id']}")
        return run, final.json()
    return asyncio.run(scenario())


def _download(backend_main, run_id, name):
    response = asyncio.run(_request(backend_main.app, 'GET', f'/api/research/runs/{run_id}/files/{name}'))
    assert response.status_code == 200, response.text
    return response.content


def _strip_volatile(value):
    """Drop run-time stamps; everything else must match exactly."""
    if isinstance(value, dict):
        return {key: _strip_volatile(item) for key, item in value.items()
                if not key.endswith('_at') and key not in ('elapsed_seconds', 'duration_seconds', 'processing_time')}
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value


def _rows(jsonl_text):
    rows = [json.loads(line) for line in jsonl_text.splitlines() if line.strip()]
    return sorted((_strip_volatile(row) for row in rows),
                  key=lambda row: (str(row.get('input_spec')), int(row.get('ref_index') or 0)))


PAPER_LIST = 'doi,venue,year\n10.1000/a,VenueA,2024\n10.1000/b,VenueB,2025\n10.1000/c,VenueA,2025\n10.1000/missing,VenueB,2024\n'


def test_research_run_matches_the_cli(stubbed, webui, tmp_path):
    backend_main, messages, _user = webui
    listing = tmp_path / 'corpus.csv'
    listing.write_text(PAPER_LIST)

    cli_prefix = tmp_path / 'cli' / 'audit'
    code = stubbed['run_cli']('--paper-list', str(listing), '--no-llm', '--research-export', str(cli_prefix),
                              '--structured-sources', 'crossref', '--sample', '3', '--sample-stratify-by', 'venue',
                              '--seed', '5', '--contact-email', CONTACT, '--ncbi-api-key', NCBI_KEY)
    assert code in (0, 2)
    cli_contacts = list(stubbed['contacts'])
    stubbed['contacts'].clear()

    started, final = _run_endpoint_and_wait(
        backend_main, 'POST', '/api/research/runs',
        files={'paper_list': ('corpus.csv', PAPER_LIST.encode(), 'text/csv')},
        data={'no_llm': 'true', 'structured_sources': 'crossref', 'sample': '3', 'sample_stratify_by': 'venue',
              'seed': '5', 'contact_email': CONTACT, 'ncbi_api_key': NCBI_KEY},
    )
    run_id = started['run_id']
    assert started['total_papers'] == 3
    assert final['status'] == 'completed' and final['exit_code'] == code
    assert 'Flags are candidates for manual review' in final['note']
    # Same contact details reached the structured sources on both paths ...
    assert set(stubbed['contacts']) == set(cli_contacts) == {(CONTACT, NCBI_KEY)}
    # ... and they were neither stored nor echoed back.
    assert CONTACT not in json.dumps(final) and NCBI_KEY not in json.dumps(final)

    cli_files = {name: (cli_prefix.parent / (cli_prefix.name + '.' + name)).read_bytes()
                 for name in ('references.jsonl', 'references.csv', 'papers.csv', 'summary.json', 'summary.csv')}
    web_files = {name: _download(backend_main, run_id, name)
                 for name in ('references.jsonl', 'references.csv', 'papers.csv', 'summary.json', 'summary.csv')}

    assert _rows(web_files['references.jsonl'].decode()) == _rows(cli_files['references.jsonl'].decode())
    for name in ('references.csv', 'papers.csv', 'summary.csv'):
        web_csv = sorted(map(tuple, csv.reader(web_files[name].decode().splitlines())))
        cli_csv = sorted(map(tuple, csv.reader(cli_files[name].decode().splitlines())))
        # Timestamps and timings differ between two runs; every other column must match.
        header = next(csv.reader(cli_files[name].decode().splitlines()))
        volatile = {i for i, col in enumerate(header) if col.endswith('_at') or col == 'elapsed_seconds'}
        web_csv = sorted(tuple(v for i, v in enumerate(row) if i not in volatile) for row in web_csv)
        cli_csv = sorted(tuple(v for i, v in enumerate(row) if i not in volatile) for row in cli_csv)
        assert web_csv == cli_csv, name
    assert _strip_volatile(json.loads(web_files['summary.json'])) == _strip_volatile(json.loads(cli_files['summary.json']))
    assert final['summary']['overall'] == json.loads(cli_files['summary.json'])['overall']

    web_manifest = json.loads(_download(backend_main, run_id, 'manifest.json'))
    cli_manifest = json.loads((cli_prefix.parent / 'audit.manifest.json').read_text())
    for key in ('deterministic_no_llm', 'seed', 'input_list_sha256', 'input_count', 'structured_sources',
                'thresholds', 'counts'):
        assert web_manifest[key] == cli_manifest[key], key
    assert web_manifest['status'] == cli_manifest['status'] == 'completed'
    assert web_manifest['config']['contact_email_set'] is True
    assert web_manifest['config']['ncbi_api_key_set'] == cli_manifest['config']['ncbi_api_key_set'] == '<set>'
    assert CONTACT not in json.dumps(web_manifest) and NCBI_KEY not in json.dumps(web_manifest)
    assert '--contact-email' in web_manifest['config']['command_line']
    assert '<redacted>' in web_manifest['config']['command_line']

    kinds = [message_type for session_id, message_type, _data in messages if session_id == run_id]
    assert kinds[0] == 'run_started' and 'run_progress' in kinds and kinds[-1] == 'run_finished'


def test_validation_sheet_and_score_match_the_cli(stubbed, webui, tmp_path):
    backend_main, _messages, _user = webui
    listing = tmp_path / 'corpus.csv'
    listing.write_text(PAPER_LIST)
    cli_prefix = tmp_path / 'cli' / 'audit'
    assert stubbed['run_cli']('--paper-list', str(listing), '--no-llm', '--research-export', str(cli_prefix),
                              '--validation-sample', '4', '--seed', '3') == 2

    started, _final = _run_endpoint_and_wait(
        backend_main, 'POST', '/api/research/runs',
        data={'identifiers': '\n'.join(['doi:10.1000/a', 'doi:10.1000/b', 'doi:10.1000/c', 'doi:10.1000/missing']),
              'no_llm': 'true', 'seed': '3'},
    )
    run_id = started['run_id']
    response = asyncio.run(_request(backend_main.app, 'POST', f'/api/research/runs/{run_id}/validation-sample',
                                    json={'n': 4, 'flagged_fraction': 0.5, 'seed': 3}))
    assert response.status_code == 200, response.text
    web_key = json.loads(_download(backend_main, run_id, 'validation_key.json'))
    cli_key = json.loads((cli_prefix.parent / 'audit.validation_key.json').read_text())
    assert web_key == cli_key
    web_sheet = _download(backend_main, run_id, 'validation_sheet.csv').decode()
    assert web_sheet.encode() == (cli_prefix.parent / 'audit.validation_sheet.csv').read_bytes()

    # Two raters fill in the blinded sheet the same way on both paths.
    rows = list(csv.DictReader(web_sheet.splitlines()))
    sheets = []
    for rater in range(2):
        out = [dict(row, rater_label='fabricated' if row['ref_title'].startswith('Invented') or (rater and row is rows[0])
                    else 'exists') for row in rows]
        path = tmp_path / f'rater{rater + 1}.csv'
        with open(path, 'w', newline='', encoding='utf-8') as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(out)
        sheets.append(path)

    assert stubbed['run_cli']('--validation-score', str(cli_prefix.parent / 'audit.validation_key.json'),
                              *map(str, sheets)) == 0
    cli_result = json.loads((cli_prefix.parent / 'audit.validation_result.json').read_text())
    files = [('sheets', (p.name, p.read_bytes(), 'text/csv')) for p in sheets]
    response = asyncio.run(_request(backend_main.app, 'POST', f'/api/research/runs/{run_id}/validation-score', files=files))
    assert response.status_code == 200, response.text
    assert response.json()['result'] == cli_result
    assert 'Flags are candidates for manual review' in response.json()['note']
    assert cli_result['flag_precision']['wilson_95_low'] is not None
    assert 'cohen_kappa' in cli_result['agreement']

    # The stand-alone scorer (key uploaded) gives the same answer and keeps nothing.
    files.append(('key', ('audit.validation_key.json', (cli_prefix.parent / 'audit.validation_key.json').read_bytes(),
                          'application/json')))
    response = asyncio.run(_request(backend_main.app, 'POST', '/api/research/validation-score', files=files))
    assert response.status_code == 200, response.text
    assert response.json()['result'] == cli_result


BENCHMARK = (
    'citation_id,title,author,year,venue,label,kind\n'
    'r1,A real paper about cells,Ann Author,2020,Journal of Tests,VALID,real\n'
    'r2,Another real paper,Ann Author,2020,Journal of Tests,VALID,real\n'
    'r3,A real paper with the wrong year,Ann Author,2020,Journal of Tests,VALID,real\n'
    'f1,A fabricated paper about cells,Ann Author,2020,Journal of Tests,HALLUCINATED,invented\n'
    'f2,A fabricated survey,Ann Author,2021,Journal of Tests,HALLUCINATED,invented\n'
    'f3,A fabricated benchmark,Ann Author,2022,Journal of Tests,HALLUCINATED,invented\n'
)


def test_benchmark_matches_the_cli(stubbed, webui, tmp_path):
    backend_main, messages, _user = webui
    path = tmp_path / 'bench.csv'
    path.write_text(BENCHMARK)
    cli_prefix = tmp_path / 'cli' / 'bench'
    assert stubbed['run_cli']('--benchmark', str(path), '--no-llm', '--benchmark-group-column', 'kind',
                              '--benchmark-fabricated-values', 'HALLUCINATED', '--benchmark-sample', '4',
                              '--benchmark-seed', '2', '--benchmark-output', str(cli_prefix)) == 0

    uploaded = asyncio.run(_request(backend_main.app, 'POST', '/api/benchmark/runs',
                                    files={'file': ('bench.csv', BENCHMARK.encode(), 'text/csv')}))
    assert uploaded.status_code == 200, uploaded.text
    inspection = uploaded.json()['inspection']
    assert inspection['label_column'] == 'label' and 'kind' in inspection['columns']
    assert {item['value'] for item in inspection['label_values']} == {'VALID', 'HALLUCINATED'}
    assert inspection['detected_fabricated_values'] == ['HALLUCINATED']
    run_id = uploaded.json()['run_id']

    _started, final = _run_endpoint_and_wait(
        backend_main, 'POST', f'/api/benchmark/runs/{run_id}/start',
        json={'group_column': 'kind', 'fabricated_values': ['HALLUCINATED'], 'sample': 4, 'seed': 2,
              'max_failed_sources': 0, 'no_llm': True},
    )
    assert final['status'] == 'completed' and final['total_items'] == 4
    cli_summary = json.loads((cli_prefix.parent / 'bench.summary.json').read_text())
    assert final['summary'] == cli_summary
    assert json.loads(_download(backend_main, run_id, 'summary.json')) == cli_summary
    web_results = sorted(json.loads(line)['item_id'] for line in _download(backend_main, run_id, 'results.jsonl').decode().splitlines())
    cli_lines = (cli_prefix.parent / 'bench.results.jsonl').read_text().splitlines()
    assert sorted(_download(backend_main, run_id, 'results.jsonl').decode().splitlines()) == sorted(cli_lines)
    assert len(web_results) == 4
    strict = cli_summary['rules']['strict']
    assert strict['tp'] + strict['fn'] + strict['fp'] + strict['tn'] == cli_summary['scored']
    assert any(message_type == 'run_progress' for session_id, message_type, _ in messages if session_id == run_id)


def test_runs_and_files_are_scoped_to_their_owner(stubbed, webui, monkeypatch):
    backend_main, _messages, user = webui
    UserInfo = backend_main.UserInfo
    monkeypatch.setattr(backend_main, 'get_user_id_filter', lambda current: None if current.id == 0 else current.id)
    user['u'] = UserInfo(id=7, name='owner', provider='github', is_admin=False)
    started, _final = _run_endpoint_and_wait(
        backend_main, 'POST', '/api/research/runs', data={'identifiers': 'doi:10.1000/a', 'no_llm': 'true'},
    )
    run_id = started['run_id']
    assert asyncio.run(_request(backend_main.app, 'GET', f'/api/research/runs/{run_id}/files/references.csv')).status_code == 200

    user['u'] = UserInfo(id=8, name='other', provider='github', is_admin=False)
    for method, url in (('GET', f'/api/research/runs/{run_id}'),
                        ('GET', f'/api/research/runs/{run_id}/files/references.csv'),
                        ('POST', f'/api/research/runs/{run_id}/cancel'),
                        ('DELETE', f'/api/research/runs/{run_id}')):
        assert asyncio.run(_request(backend_main.app, method, url)).status_code == 404, url
    listing = asyncio.run(_request(backend_main.app, 'GET', '/api/research/runs')).json()
    assert listing['runs'] == []


def test_uploads_and_names_are_validated(stubbed, webui, tmp_path):
    backend_main, _messages, _user = webui
    app = backend_main.app
    # Local paths, directories and globs are never read from a paper list.
    secret = tmp_path / 'secret.pdf'
    secret.write_bytes(b'%PDF-1.4')
    response = asyncio.run(_request(app, 'POST', '/api/research/runs',
                                    data={'identifiers': f'{secret}\n{tmp_path}\n*.pdf', 'no_llm': 'true'}))
    assert response.status_code == 400 and 'Unsupported paper identifier' in response.json()['detail']
    # Wrong file types are refused.
    response = asyncio.run(_request(app, 'POST', '/api/research/runs',
                                    files={'paper_list': ('list.exe', b'doi:10.1000/a', 'application/octet-stream')}))
    assert response.status_code == 400
    response = asyncio.run(_request(app, 'POST', '/api/benchmark/runs',
                                    files={'file': ('bench.pdf', b'%PDF', 'application/pdf')}))
    assert response.status_code == 400
    # The same option checks as the CLI.
    response = asyncio.run(_request(app, 'POST', '/api/research/runs',
                                    data={'identifiers': 'doi:10.1000/a', 'sample_stratify_by': 'venue'}))
    assert response.status_code == 400 and '--sample-stratify-by requires --sample' in response.json()['detail']
    # Run ids and download names come from a fixed set.
    assert asyncio.run(_request(app, 'GET', '/api/research/runs/..%2F..%2Fetc')).status_code == 404
    started, _final = _run_endpoint_and_wait(
        backend_main, 'POST', '/api/research/runs', data={'identifiers': 'doi:10.1000/a', 'no_llm': 'true'},
    )
    for name in ('papers.txt', 'meta.json', '..%2Fmeta.json', 'run.checkpoint.jsonl'):
        url = f"/api/research/runs/{started['run_id']}/files/{name}"
        assert asyncio.run(_request(app, 'GET', url)).status_code == 404, name
    # Nothing was left in the data directory for refused requests.
    runs = asyncio.run(_request(app, 'GET', '/api/research/runs')).json()['runs']
    assert [run['run_id'] for run in runs] == [started['run_id']]


def test_stopping_a_research_run_keeps_finished_papers_and_resumes(stubbed, tmp_path):
    from types import SimpleNamespace
    from refchecker.core.research_cli import build_research_run, run_research

    specs = ['doi:10.1000/a', 'doi:10.1000/b', 'doi:10.1000/c']
    args = SimpleNamespace(research_export=str(tmp_path / 'stop' / 'run'), no_llm=True, structured_sources=None,
                           not_found_min_sources=0, retry_failed=False, seed=0, validation_sample=None,
                           paper_list='list.txt', debug=False)
    stop = {'now': True}
    research_run = build_research_run(args, specs, {}, {'disabled': True}, command_line=[],
                                      should_stop=lambda: stop['now'], embedded=True)
    checker = ArxivReferenceChecker(llm_config={'disabled': True}, enable_parallel=False)
    assert run_research(checker, args, research_run, specs) == 130
    manifest = json.loads((tmp_path / 'stop' / 'run.manifest.json').read_text())
    assert manifest['status'] == 'cancelled'
    assert research_run.export.load()[0] == []  # nothing started, nothing half-written

    stop['now'] = False
    resumed = build_research_run(args, specs, {}, {'disabled': True}, command_line=[],
                                 should_stop=lambda: stop['now'], embedded=True)
    checker = ArxivReferenceChecker(llm_config={'disabled': True}, enable_parallel=False)
    assert run_research(checker, args, resumed, specs) == 0
    papers, rows = resumed.export.load()
    assert len(papers) == 3 and len(rows) == 12


def test_stopping_a_benchmark_scores_only_finished_references(stubbed, tmp_path):
    from refchecker.core.benchmark import run_benchmark_file

    path = tmp_path / 'bench.csv'
    path.write_text(BENCHMARK)
    calls = {'n': 0}

    def should_stop():
        calls['n'] += 1
        return calls['n'] > 2

    checker = ArxivReferenceChecker(llm_config={'disabled': True}, enable_parallel=False)
    items, outcomes, summary = run_benchmark_file(
        checker, str(path), fabricated_values=['HALLUCINATED'], output_prefix=str(tmp_path / 'b'),
        should_stop=should_stop,
    )
    assert len(items) == 6 and len(outcomes) == 2
    assert summary['cancelled'] is True and summary['planned'] == 6 and summary['total'] == 2
    assert len((tmp_path / 'b.results.jsonl').read_text().splitlines()) == 2
    # Resuming finishes the rest without redoing the first two.
    _items, outcomes, summary = run_benchmark_file(
        checker, str(path), fabricated_values=['HALLUCINATED'], output_prefix=str(tmp_path / 'b'),
    )
    assert len(outcomes) == 6 and 'cancelled' not in summary


def test_server_paper_lists_never_touch_the_filesystem(tmp_path):
    (tmp_path / 'paper.pdf').write_bytes(b'%PDF')
    specs = [str(tmp_path / 'paper.pdf'), str(tmp_path), str(tmp_path / '*.pdf'), '~/.ssh/id_rsa',
             'doi:10.1/x', '10.1000/abc', 'PMC123', '12345678', 'W123456', '2401.12345',
             'https://example.org/paper.pdf', 'arxiv:2401.12345']
    assert corpus.unsupported_remote_specs(specs) == specs[:4]
    assert corpus.expand_input_specs(specs[4:], allow_local=False) == [
        'doi:10.1/x', 'doi:10.1000/abc', 'pmcid:PMC123', 'pmid:12345678', 'openalex:W123456', '2401.12345',
        'https://example.org/paper.pdf']


def test_contact_details_are_per_thread(monkeypatch):
    import threading

    monkeypatch.setenv('REFCHECKER_CONTACT_EMAIL', 'server@example.org')
    seen = {}

    def worker(name):
        with corpus.contact_credentials(f'{name}@example.org', f'key-{name}'):
            seen[name] = (corpus._contact_email(), corpus._ncbi_api_key())

    threads = [threading.Thread(target=worker, args=(name,)) for name in ('alice', 'bob')]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert seen == {'alice': ('alice@example.org', 'key-alice'), 'bob': ('bob@example.org', 'key-bob')}
    assert corpus._contact_email() == 'server@example.org'  # the server default outside a run


@pytest.mark.parametrize('stored, expected', [
    (True, 'all'), (False, ''), ('transient', 'transient'), ('all', 'all'),
])
def test_web_runs_pass_the_retry_failed_mode_to_the_shared_core(tmp_path, stored, expected):
    from pathlib import Path
    from backend import research_runs
    from backend.main import _form_retry_failed
    args = research_runs.research_args(Path(tmp_path), {'paper_list_name': 'papers.txt', 'retry_failed': stored})
    assert args.retry_failed == expected
    # The form field reads 'true' as before and 'transient' for the new mode.
    assert _form_retry_failed('true') == 'all' and _form_retry_failed('transient') == 'transient'


def test_validation_strata_split_and_masking_match_the_cli(stubbed, webui, tmp_path):
    backend_main, _messages, _user = webui
    listing = tmp_path / 'corpus.csv'
    listing.write_text(PAPER_LIST)
    cli_prefix = tmp_path / 'cli' / 'audit'
    options = ['--validation-sample', '4', '--seed', '3', '--validation-strata', 'flagged=2,unflagged_verified=2',
               '--validation-by', 'ref_year', '--validation-mask-citing-paper']
    assert stubbed['run_cli']('--paper-list', str(listing), '--no-llm', '--research-export', str(cli_prefix),
                              *options) == 2

    started, _final = _run_endpoint_and_wait(
        backend_main, 'POST', '/api/research/runs',
        data={'identifiers': '\n'.join(['doi:10.1000/a', 'doi:10.1000/b', 'doi:10.1000/c', 'doi:10.1000/missing']),
              'no_llm': 'true', 'seed': '3'},
    )
    run_id = started['run_id']
    response = asyncio.run(_request(backend_main.app, 'POST', f'/api/research/runs/{run_id}/validation-sample',
                                    json={'n': 4, 'flagged_fraction': 0.5, 'seed': 3,
                                          'strata': 'flagged=2,unflagged_verified=2', 'by': 'ref_year',
                                          'mask_citing_paper': True}))
    assert response.status_code == 200, response.text
    web_key = json.loads(_download(backend_main, run_id, 'validation_key.json'))
    cli_key = json.loads((cli_prefix.parent / 'audit.validation_key.json').read_text())
    assert web_key == cli_key
    assert web_key['frame']['by'] == 'ref_year' and web_key['frame']['citing_paper_masked'] is True
    web_sheet = _download(backend_main, run_id, 'validation_sheet.csv').decode()
    assert web_sheet.encode() == (cli_prefix.parent / 'audit.validation_sheet.csv').read_bytes()
    assert all(row['paper_title'] == '' for row in csv.DictReader(web_sheet.splitlines()))

    bad = asyncio.run(_request(backend_main.app, 'POST', f'/api/research/runs/{run_id}/validation-sample',
                               json={'n': 4, 'strata': 'flagged,bogus'}))
    assert bad.status_code == 400 and "unknown stratum 'bogus'" in bad.json()['detail']


def test_a_web_run_stopped_within_a_paper_resumes_there_and_matches_the_cli(stubbed, webui, tmp_path, monkeypatch):
    backend_main, _messages, _user = webui
    monkeypatch.setattr(bulk_pipeline, 'PAPER_WORKERS', 1)
    listing = tmp_path / 'corpus.csv'
    listing.write_text(PAPER_LIST)
    cli_prefix = tmp_path / 'cli' / 'audit'
    options = ('--no-llm', '--structured-sources', 'crossref')
    assert stubbed['run_cli']('--paper-list', str(listing), '--research-export', str(cli_prefix), *options) == 2

    verify, looked_up, stop_at = ArxivReferenceChecker.verify_reference, [], [6]
    current = {}

    def counting(self, source_paper, reference):
        looked_up.append((source_paper._input_spec, reference['title']))
        if len(looked_up) == stop_at[0]:
            current['stop'].set()
        return verify(self, source_paper, reference)

    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', counting)
    launch = backend_main._launch_run

    async def launch_and_keep_the_stop_button(**arguments):
        await launch(**arguments)
        current['stop'] = backend_main.active_checks[arguments['run_id']]['cancel_event']

    monkeypatch.setattr(backend_main, '_launch_run', launch_and_keep_the_stop_button)
    # One lookup at a time, so the stop falls inside the second paper.
    factory = backend_main._research_checker_factory

    async def one_at_a_time(key):
        make = await factory(key)

        def checker(config):
            made = make(config)
            made.enable_parallel = False
            return made
        return checker

    monkeypatch.setattr(backend_main, '_research_checker_factory', one_at_a_time)
    started, stopped = _run_endpoint_and_wait(
        backend_main, 'POST', '/api/research/runs', files={'paper_list': ('corpus.csv', PAPER_LIST.encode(), 'text/csv')},
        data={'no_llm': 'true', 'structured_sources': 'crossref', 'progress_only': 'true'})
    run_id = started['run_id']
    assert (stopped['status'], stopped['exit_code'], len(looked_up)) == ('cancelled', 130, 6)
    assert stopped['findings_hidden'] is True and stopped['summary'] is None

    stop_at[0] = 0
    _started, final = _run_endpoint_and_wait(backend_main, 'POST', f'/api/research/runs/{run_id}/resume', data={})
    assert final['status'] == 'completed' and final['exit_code'] == 2
    assert len(looked_up) == len(set(looked_up)) == 12      # nothing twice
    assert final['progress']['references'] == final['progress']['references_known'] == 12
    assert _rows(_download(backend_main, run_id, 'references.jsonl').decode()) == _rows(
        (cli_prefix.parent / 'audit.references.jsonl').read_text())

    # The counts of findings are given only when asked for; the files always hold them.
    assert final['findings_hidden'] is True and final['summary'] is None and '--progress-only' in final['command_line']
    sheet = asyncio.run(_request(backend_main.app, 'POST', f'/api/research/runs/{run_id}/validation-sample', json={'n': 2})).json()
    assert sheet['validation']['frame'].keys() == {'sampled'}
    shown = asyncio.run(_request(backend_main.app, 'GET', f'/api/research/runs/{run_id}?show_findings=true')).json()
    assert shown['findings_hidden'] is False and shown['summary']['overall']['flagged_all'] == 3
    assert json.loads(_download(backend_main, run_id, 'summary.json')) == shown['summary']
