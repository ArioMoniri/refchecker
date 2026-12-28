"""Command line, bulk list and web UI give the same dataset and the same full-text manifest.

A local HTTP server stands in for the language model, so the real provider
code runs on every path. Nothing here was tried against a real model.
"""

import asyncio
import csv
import io
import json
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import openpyxl
import pytest

from refchecker.core import refchecker as refchecker_module
from tests.fixtures.curator_fakes import cell, make_jats, make_pdf, make_xlsx, rows_reply, schema_dict

pytest.importorskip('pymupdf')
pytest.importorskip('openai')

TABLE = [['Arm', 'n', 'Dose (mg)'], ['A', '24', '1.50'], ['B', '26', '<3.0']]
PAPER = make_pdf(['Two arms were treated.'], table=TABLE)
BOOK = make_xlsx({'Doses': [['Arm', 'n', 'Dose (mg)'], ['C', 30, 4.5]]})
REPLY = rows_reply(
    {'arm': cell('T1.r1.c0', 'A'), 'n': cell('T1.r1.c1', '24'), 'dose': cell('T1.r1.c2', '1.50', unit_printed='mg')},
    {'arm': cell('T1.r2.c0', 'B'), 'n': cell('T1.r2.c1', '62'), 'dose': cell('T1.r2.c2', '<3.0', unit_printed='mg')},
    {'arm': cell('U1.S1.A2', 'C'), 'n': cell('U1.S1.B2', '30'), 'dose': cell('U1.S1.C2', '4.5', unit_printed='mg')})


@pytest.fixture
def model(monkeypatch):
    """An OpenAI-compatible endpoint that answers from ``state['reply']``."""
    state = {'reply': REPLY, 'requests': []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['requests'].append((self.headers.get('Authorization'), body))
            answer = json.dumps({
                'id': 'x', 'object': 'chat.completion', 'created': 0, 'model': 'stub-model-0001',
                'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': state['reply']}}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state['endpoint'] = f'http://127.0.0.1:{server.server_port}/v1'
    monkeypatch.setenv('OPENAI_API_KEY', 'stub-secret-key')
    monkeypatch.setenv('REFCHECKER_OPENAI_API_KEY', 'stub-secret-key')
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.delenv('REFCHECKER_CONTACT_EMAIL', raising=False)
    (tmp_path / 'paper.pdf').write_bytes(PAPER)
    (tmp_path / 'doses.xlsx').write_bytes(BOOK)
    (tmp_path / 'schema.json').write_text(json.dumps(schema_dict()))
    (tmp_path / 'list.csv').write_text('path,files\npaper.pdf,doses.xlsx\n')
    return tmp_path


def cli(monkeypatch, *argv):
    monkeypatch.setattr(sys, 'argv', ['academic-refchecker', *argv])
    return refchecker_module.main()


@pytest.fixture
def app(monkeypatch, files):
    from backend import main as backend_main

    async def ignore(*_args, **_kwargs):
        return None

    monkeypatch.setattr(backend_main.manager, 'send_message', ignore)
    user = {'value': backend_main.UserInfo(id=0, name='Local User', provider='local', is_admin=True)}
    backend_main.app.dependency_overrides[backend_main.require_user] = lambda: user['value']
    backend_main.active_checks.clear()
    yield backend_main, user
    backend_main.app.dependency_overrides.clear()
    backend_main.active_checks.clear()


def request(app, method, url, *, wait=False, **kwargs):
    backend_main, _user = app

    async def scenario():
        transport = httpx.ASGITransport(app=backend_main.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://webui') as client:
            response = await client.request(method, f'/api/curation{url}', **kwargs)
            if wait and response.status_code == 200:
                handle = backend_main.active_checks.get(response.json()['run_id'])
                if handle:
                    await handle['asyncio_task']
            return response

    return asyncio.run(scenario())


def start_dataset(app, model, monkeypatch, **data):
    from backend import main as backend_main

    async def resolved(**_kwargs):
        return 'openai', 'stub-model', 'stub-secret-key', model['endpoint']

    monkeypatch.setattr(backend_main, '_resolve_llm_config_for_request', resolved)
    form = {'table': json.dumps(schema_dict()), 'papers': json.dumps([{'spec': '', 'files': [0, 1]}]),
            'llm_provider': 'openai', 'title': 'Synthetic doses', **data}
    return request(app, 'POST', '/datasets', wait=True, data=form,
                   files=[('files', ('paper.pdf', PAPER)), ('files', ('doses.xlsx', BOOK))])


def comparable(manifest):
    """The manifest without times and host details."""
    def strip(value):
        if isinstance(value, dict):
            return {key: strip(item) for key, item in value.items()
                    if not key.endswith('_utc') and key not in ('seconds', 'identity_check')}
        if isinstance(value, list):
            return [strip(item) for item in value]
        return value
    return strip(manifest)


def export_of(directory):
    return {name: (directory / name).read_bytes() for name in ('values.csv', 'provenance.csv', 'manifest.json')}


CLI_MODEL = ('--llm-provider', 'openai', '--llm-model', 'stub-model')


def test_cli_bulk_and_web_ui_give_the_same_dataset(model, files, app, monkeypatch):
    endpoint = ('--llm-endpoint', model['endpoint'])
    assert cli(monkeypatch, '--paper-list', 'list.csv', '--curate', 'schema.json', '--curate-output', 'bulk', *CLI_MODEL, *endpoint) == 0
    bulk = export_of(files / 'bulk' / 'export')

    response = start_dataset(app, model, monkeypatch)
    assert response.status_code == 200, response.text
    run_id = response.json()['run_id']
    detail = request(app, 'GET', f'/datasets/{run_id}').json()
    assert detail['status'] == 'completed', detail
    archive = zipfile.ZipFile(io.BytesIO(request(app, 'GET', f'/datasets/{run_id}/export?format=csv').content))
    web = {name: archive.read(name) for name in archive.namelist()}

    assert bulk['values.csv'] == web['values.csv'] and bulk['provenance.csv'] == web['provenance.csv']
    assert comparable(json.loads(bulk['manifest.json'])) == comparable(json.loads(web['manifest.json']))
    lines = web['values.csv'].decode('utf-8-sig').splitlines()
    assert len(lines) == 4 and '<3.0' in lines[2] and '62' not in lines[2]

    # A single paper through --paper: the PDF alone gives the same rows for its own table.
    model['reply'] = rows_reply(*[row['cells'] for row in json.loads(REPLY)['rows'][:2]])
    assert cli(monkeypatch, '--paper', 'paper.pdf', '--curate', 'schema.json', '--curate-output', 'single', *CLI_MODEL, *endpoint) == 0
    single = export_of(files / 'single' / 'export')['values.csv'].decode('utf-8-sig')

    def without_label(text):
        return [{**row, 'paper': ''} for row in csv.DictReader(io.StringIO(text))]

    assert without_label(single) == without_label(web['values.csv'].decode('utf-8-sig'))[:2]

    everything = b''.join([*bulk.values(), *web.values()])
    assert b'stub-secret-key' not in everything and str(files).encode() not in everything
    stored = b''.join(path.read_bytes() for path in (files / 'data').rglob('*') if path.is_file())
    assert b'stub-secret-key' not in stored


def test_running_the_command_again_resumes_without_new_calls(model, files, monkeypatch, capsys):
    argv = ('--paper-list', 'list.csv', '--curate', 'schema.json', *CLI_MODEL, '--llm-endpoint', model['endpoint'])
    assert cli(monkeypatch, *argv) == 0
    calls = len(model['requests'])
    assert cli(monkeypatch, *argv) == 0
    assert len(model['requests']) == calls == 1
    output = capsys.readouterr().out
    assert 'Resuming the run' in output and 'Found in source means' in output and 'Cost not known' in output
    (files / 'other.json').write_text(json.dumps(schema_dict(row_definition='one row per dose')))
    assert cli(monkeypatch, *argv[:2], '--curate', 'other.json', *argv[4:]) == 1
    assert cli(monkeypatch, '--curate-export-only', '--curate-include-unverified') == 0
    assert b'n__status' in (files / 'dataset' / 'export' / 'values.csv').read_bytes()


def other_papers(count):
    return [make_pdf(['Two arms.'], table=TABLE, title=f'Synthetic dose study number {index} of compound X') for index in range(count)]


def test_the_command_resumes_with_a_higher_limit(model, files, monkeypatch, capsys):
    # More papers than workers: calls already under way finish when the limit is reached.
    for index, data in enumerate(other_papers(8)):
        (files / f'{index}.pdf').write_bytes(data)
    (files / 'eight.txt').write_text(''.join(f'{index}.pdf\n' for index in range(8)))
    argv = ('--paper-list', 'eight.txt', '--curate', 'schema.json', *CLI_MODEL, '--llm-endpoint', model['endpoint'])
    assert cli(monkeypatch, *argv, '--curate-max-tokens', '100') == 1
    asked = len(model['requests'])
    assert 'with a higher --curate-max-tokens' in capsys.readouterr().out
    assert cli(monkeypatch, *argv) == 1
    assert 'Set a higher limit' in capsys.readouterr().err and len(model['requests']) == asked
    assert cli(monkeypatch, *argv, '--curate-max-tokens', '100000') == 0
    assert 'New limit, max tokens per run: 100000' in capsys.readouterr().out


def test_another_local_file_is_another_run(model, files, monkeypatch, capsys):
    (files / 'other.pdf').write_bytes(make_pdf(['Two other arms.'], table=TABLE))
    argv = ('--curate', 'schema.json', *CLI_MODEL, '--llm-endpoint', model['endpoint'])
    assert cli(monkeypatch, '--paper', 'paper.pdf', *argv) == 0
    assert cli(monkeypatch, '--paper', 'other.pdf', *argv) == 1
    assert 'other papers or files' in capsys.readouterr().err


def test_files_with_the_same_name_stay_with_their_paper(files, monkeypatch, app):
    papers = {name: make_jats('<p>Text of the paper.</p>', title=f'Synthetic paper {name}', doi=f'10.5555/{name}') for name in 'ab'}
    for name, data in papers.items():
        (files / name).mkdir()
        (files / name / 'paper.xml').write_bytes(data)
    (files / 'same.txt').write_text('a/paper.xml\nb/paper.xml\n')
    assert cli(monkeypatch, '--find-full-text', '--paper-list', 'same.txt') == 0
    from_cli = json.loads((files / 'fulltext' / 'manifest.json').read_text())
    assert [paper['ids']['doi'] for paper in from_cli['papers']] == ['10.5555/a', '10.5555/b']
    response = request(app, 'POST', '/fulltext', wait=True, files=[('files', ('paper.xml', data)) for data in papers.values()])
    from_web = request(app, 'GET', f"/fulltext/{response.json()['run_id']}").json()['manifest']
    assert comparable(from_web) == comparable(from_cli)


def test_a_run_is_started_once_and_resumes_with_a_new_limit(model, app, monkeypatch):
    backend_main, _user = app
    papers = json.dumps([{'spec': '', 'files': [index]} for index in range(8)])

    async def resolved(**_kwargs):
        return 'openai', 'stub-model', 'stub-secret-key', model['endpoint']

    monkeypatch.setattr(backend_main, '_resolve_llm_config_for_request', resolved)
    form = {'table': json.dumps(schema_dict()), 'papers': papers, 'llm_provider': 'openai', 'max_tokens_per_run': '100'}
    started = request(app, 'POST', '/datasets', wait=True, data=form, files=[
        ('files', (f'{i}.pdf', data)) for i, data in enumerate(other_papers(8))])
    run_id = started.json()['run_id']
    assert request(app, 'GET', f'/datasets/{run_id}').json()['outcome'] == 'budget_reached'
    used = request(app, 'GET', f'/datasets/{run_id}').json()['summary']
    total = used['usage']['input_tokens'] + used['usage']['output_tokens']
    assert f'has used {total:,} tokens' in used['reason']
    for limit in (None, total):
        refused = request(app, 'POST', f'/datasets/{run_id}/resume', json={'llm_provider': 'openai', 'max_tokens_per_run': limit})
        assert refused.status_code == 409 and 'higher limit' in refused.json()['detail']
    assert request(app, 'GET', f'/datasets/{run_id}').json()['options']['max_tokens_per_run'] == 100

    async def three_at_once():
        transport = httpx.ASGITransport(app=backend_main.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://webui') as client:
            body = {'llm_provider': 'openai', 'max_tokens_per_run': 100_000}
            answers = await asyncio.gather(*(client.post(f'/api/curation/datasets/{run_id}/resume', json=body) for _ in range(3)))
            handle = backend_main.active_checks.get(run_id)
            if handle:
                await handle['asyncio_task']
            return sorted(answer.status_code for answer in answers)

    assert asyncio.run(three_at_once()) == [200, 409, 409]
    detail = request(app, 'GET', f'/datasets/{run_id}').json()
    assert detail['status'] == 'completed' and len(model['requests']) == detail['summary']['usage']['calls'] == 8


def test_a_run_being_prepared_is_reserved_and_released_after_a_refusal(model, app, monkeypatch):
    from backend import curation_api
    from refchecker.curation import run as runner
    backend_main, _user = app

    async def resolved(**_kwargs):
        return 'openai', 'stub-model', 'stub-secret-key', model['endpoint']

    monkeypatch.setattr(backend_main, '_resolve_llm_config_for_request', resolved)
    form = {'table': json.dumps(schema_dict()), 'papers': json.dumps([{'spec': '', 'files': [0]}]), 'llm_provider': 'openai'}
    run_id = request(app, 'POST', '/datasets', wait=True, data=form,
                     files=[('files', ('0.pdf', other_papers(1)[0]))]).json()['run_id']
    entered, release, failure = threading.Event(), threading.Event(), [runner.RunError('Refused here.')]

    def prepare(*_args, **_kwargs):
        entered.set()
        assert release.wait(10)
        raise failure[0]

    monkeypatch.setattr(runner, 'prepare_resume', prepare)

    async def while_it_is_prepared():
        transport = httpx.ASGITransport(app=backend_main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url='http://webui') as client:
            url = f'/api/curation/datasets/{run_id}/resume'
            first = asyncio.create_task(client.post(url, json={'llm_provider': 'openai'}))
            assert await asyncio.to_thread(entered.wait, 10)
            second = await client.post(url, json={'llm_provider': 'openai'})
            deleted = await client.delete(f'/api/curation/runs/{run_id}')
            release.set()
            return (await first).status_code, second.status_code, deleted.status_code

    assert asyncio.run(while_it_is_prepared()) == (409, 409, 409) and not curation_api._preparing
    for failure[0], status in ((OSError('disk'), 500), (runner.RunError('Refused here.'), 409)):
        entered.clear()
        release.clear()
        assert asyncio.run(while_it_is_prepared()) == (status, 409, 409) and not curation_api._preparing


def test_a_full_text_result_is_replaced_in_its_place(app, files, monkeypatch):
    from refchecker.retrieval import cascade, manifest, models

    def finder(spec, uploads=(), **values):
        if spec == 'doi:10.5555/c':
            return cascade.find_full_text('', uploads=[cascade.UploadedFile('c.pdf', PAPER)])
        if spec == 'A title':
            return models.FullTextResult(models.RESULT_NEEDS_CONFIRMATION, 'Candidates found.', models.PaperIds(spec=spec), candidates=[
                {'spec': 'doi:10.5555/c', 'title': 'A title', 'authors': [], 'year': 2021},
                {'spec': 'doi:10.5555/d', 'title': 'A title', 'authors': [], 'year': 2020}])
        if spec == 'doi:10.5555/d':
            return models.FullTextResult(models.RESULT_NOT_FOUND, 'No open copy found.', models.PaperIds(spec=spec))
        raise RuntimeError('a malformed answer')

    for name in ('find_many', 'search_again'):
        monkeypatch.setitem(getattr(manifest, name).__kwdefaults__, 'finder', finder)
    run_id = request(app, 'POST', '/fulltext', wait=True, data={'identifiers': 'A title\n10.5555/x'}).json()['run_id']
    url = f'/fulltext/{run_id}'
    first, second = request(app, 'GET', url).json()['manifest']['papers']
    assert (first['status'], second['status']) == ('needs_confirmation', 'could_not_check') and 'RuntimeError' in second['message']
    assert request(app, 'POST', f'{url}/papers/1/search', json={'spec': 'doi:10.5555/other'}).status_code == 400
    # A wrong choice can be replaced: the candidates stay with the paper.
    assert request(app, 'POST', f'{url}/papers/1/search', wait=True, json={'spec': 'doi:10.5555/d'}).status_code == 200
    wrong = request(app, 'GET', url).json()['manifest']['papers'][0]
    assert wrong['status'] == 'not_found' and [item['spec'] for item in wrong['choices']] == ['doi:10.5555/c', 'doi:10.5555/d']
    assert request(app, 'POST', f'{url}/papers/1/search', wait=True, json={'spec': 'doi:10.5555/c'}).status_code == 200
    after = request(app, 'GET', url).json()['manifest']
    assert [paper['status'] for paper in after['papers']] == ['found', 'could_not_check']
    assert (after['papers'][0]['requested'], after['papers'][0]['searched_as']) == ('A title', 'doi:10.5555/c')
    assert after['counts'] == {'found': 1, 'could_not_check': 1} and after['requested'] == 2


def test_a_limit_that_is_not_a_number_is_refused(model, app, monkeypatch):
    assert start_dataset(app, model, monkeypatch, max_usd_per_run='nan').status_code == 400


def test_a_proposed_schema_must_be_confirmed_in_the_file(model, files, monkeypatch, capsys):
    model['reply'] = json.dumps({**schema_dict(), 'confirmed': True})
    argv = (*CLI_MODEL, '--llm-endpoint', model['endpoint'])
    assert cli(monkeypatch, '--propose-schema', 'One row per arm', '--schema-output', 'draft.json', *argv) == 0
    draft = json.loads((files / 'draft.json').read_text())
    assert draft['confirmed'] is False
    assert cli(monkeypatch, '--paper', 'paper.pdf', '--curate', 'draft.json', *argv) == 1
    assert 'draft proposed by a model' in capsys.readouterr().err


def test_evidence_points_at_the_quoted_characters(model, app, monkeypatch):
    run_id = start_dataset(app, model, monkeypatch).json()['run_id']
    base = f'/datasets/{run_id}/papers/p0001'

    def evidence(row, field):
        return request(app, 'GET', f'{base}/evidence', params={'row_id': f'p0001-r000{row}', 'field': field}).json()

    found = evidence(1, 'dose')
    assert found['page'] == 1 and len(found['rects']) == 1 and found['note'] == ''
    rect = found['rects'][0]
    import pymupdf
    page = pymupdf.open(stream=PAPER, filetype='pdf')[0]
    box = pymupdf.Rect(rect['x'] * page.rect.width, rect['y'] * page.rect.height,
                       (rect['x'] + rect['w']) * page.rect.width, (rect['y'] + rect['h']) * page.rect.height)
    assert page.get_textbox(box).strip() == '1.50'
    source = request(app, 'GET', f"{base}/files/{found['file']['file_id']}")
    assert source.content == PAPER and source.headers['content-type'] == 'application/pdf'

    wrong = evidence(2, 'n')
    assert wrong['rects'] == [] and 'not found in the source' in wrong['note'] and wrong['can_show_pdf']
    sheet = evidence(3, 'dose')
    target = [item for row in sheet['excerpt']['rows'] for item in row['cells'] if item['target']]
    assert sheet['excerpt']['sheet'] == 'Doses' and [item['text'] for item in target] == ['4.5']


def test_runs_belong_to_their_user_and_can_be_deleted(model, app, files, monkeypatch):
    backend_main, user = app
    run_id = start_dataset(app, model, monkeypatch).json()['run_id']
    assert [run['run_id'] for run in request(app, 'GET', '/runs?kind=dataset').json()['runs']] == [run_id]
    book = openpyxl.load_workbook(io.BytesIO(request(app, 'GET', f'/datasets/{run_id}/export').content))
    assert book.sheetnames == ['values', 'provenance', 'run_manifest']

    owner = user['value']
    monkeypatch.setattr('backend.curation_api.get_user_id_filter', lambda current: None if current is owner else 7)
    user['value'] = backend_main.UserInfo(id=7, name='Other', provider='x', is_admin=False)
    for path in (f'/datasets/{run_id}', f'/datasets/{run_id}/rows', f'/datasets/{run_id}/export'):
        assert request(app, 'GET', path).status_code == 404
    assert request(app, 'DELETE', f'/runs/{run_id}').status_code == 404
    user['value'] = owner
    assert request(app, 'GET', '/datasets/../../etc').status_code == 404
    assert request(app, 'GET', f'/datasets/{run_id}/papers/p0001/files/..%2Frun.json').status_code == 404
    assert request(app, 'DELETE', f'/runs/{run_id}').status_code == 200
    assert request(app, 'GET', f'/datasets/{run_id}').status_code == 404


def test_requests_that_cannot_start_say_why(model, app, monkeypatch):
    draft = json.dumps(schema_dict(confirmed=False))
    refused = start_dataset(app, model, monkeypatch, table=draft)
    assert refused.status_code == 400 and 'confirm' in refused.json()['detail']
    refused = start_dataset(app, model, monkeypatch, papers=json.dumps([{'spec': '', 'files': [9]}]))
    assert refused.status_code == 400
    refused = start_dataset(app, model, monkeypatch, llm_provider='')
    assert refused.status_code == 400 and 'Settings' in refused.json()['detail']
    checked = request(app, 'POST', '/schema/validate', json={'table': schema_dict(fields=[])}).json()
    assert checked['valid'] is False and checked['errors'][0]['message'] == 'Add at least one field.'
    assert request(app, 'GET', '/runs').json()['runs'] == []


def test_cli_and_web_ui_give_the_same_full_text_manifest(files, app, monkeypatch):
    # Offline: every source is unreachable, so the outcomes are the same on both paths.
    from refchecker.retrieval import fetch, models

    def unreachable(self, url, params=None, **_kwargs):
        raise fetch.FetchError(models.UNAVAILABLE, 'network error', url=fetch.public_url(url))

    monkeypatch.setattr(fetch.Fetcher, 'get', unreachable)
    (files / 'papers.txt').write_text('paper.pdf\n10.5555/example.1\n')
    assert cli(monkeypatch, '--find-full-text', '--paper-list', 'papers.txt', '--contact-email', 'someone@example.org') == 0
    from_cli = json.loads((files / 'fulltext' / 'manifest.json').read_text())

    response = request(app, 'POST', '/fulltext', wait=True, files=[('files', ('paper.pdf', PAPER))],
                       data={'identifiers': '10.5555/example.1', 'contact_email': 'someone@example.org'})
    run_id = response.json()['run_id']
    detail = request(app, 'GET', f'/fulltext/{run_id}').json()
    assert detail['status'] == 'completed'
    assert comparable(detail['manifest']) == comparable(from_cli)
    first, second = detail['manifest']['papers']
    assert first['status'] == 'found' and second['status'] == 'could_not_check'
    assert 'someone' not in json.dumps(detail)
    path = f"/fulltext/{run_id}/papers/1/files/{first['files'][0]['file_id']}"
    assert request(app, 'GET', path).content == PAPER
    names = zipfile.ZipFile(io.BytesIO(request(app, 'GET', f'/fulltext/{run_id}/download').content)).namelist()
    assert 'manifest.json' in names and any(name.endswith('fulltext.txt') for name in names)
