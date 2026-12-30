"""Citation check through every entry point: CLI, bulk and web give the same result.

The verifier, the retrieval of full texts and the model are stand-ins; nothing
touches the network.
"""

import asyncio
import csv
import importlib.util
import json
import logging
import os
import sys
import textwrap

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'fixtures'))

import claims_support as cs  # noqa: E402
from refchecker.claims import runner  # noqa: E402
from refchecker.claims.evaluate import EvaluationError, evaluate, format_result  # noqa: E402
from refchecker.core import bulk_pipeline  # noqa: E402
from refchecker.core import refchecker as refchecker_module  # noqa: E402
from refchecker.core.refchecker import ArxivReferenceChecker  # noqa: E402


def manuscript_pdf(extra=''):
    lines = [piece for line in (cs.MANUSCRIPT + extra).split('\n') for piece in (textwrap.wrap(line, 85) or [' '])]
    return cs.make_pdf([lines])


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setenv('OPENAI_API_KEY', 'test-key')

    def verify(_self, _paper, reference):
        number = cs.TITLES.index(reference['title']) + 1
        reference['doi'] = f'10.5555/example.{number}'
        return None, None, {'title': reference['title'], 'externalIds': {'DOI': reference['doi']}, '_matched_database': 'Crossref'}

    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', verify)
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda *_a: None)

    def no_extractor(self):
        self.llm_enabled = False      # references are read by the deterministic parser

    monkeypatch.setattr(ArxivReferenceChecker, '_initialize_llm_extractor', no_extractor)
    monkeypatch.setattr(bulk_pipeline, '_batch_prefetch_ss_metadata', lambda *_a, **_k: None)
    monkeypatch.setattr('refchecker.utils.enrichment.backfill_enrichment', lambda data, _ref=None: data)
    fetch = cs.fetcher()
    monkeypatch.setattr('refchecker.utils.reference_fulltext.get_reference_fulltext',
                        lambda ref: (fetch(ref)['text'], fetch(ref)['label']))
    made = []

    def provider(_name, config):
        fake = cs.FakeProvider(config)
        made.append(fake)
        return fake

    monkeypatch.setattr('refchecker.llm.base.create_llm_provider', provider)
    # A bulk run turns the root logger down to errors; other tests need it as it was.
    level = logging.getLogger().level
    yield made
    logging.getLogger().setLevel(level)


def run_cli(monkeypatch, *argv):
    monkeypatch.setattr(sys, 'argv', ['academic-refchecker', *argv])
    return refchecker_module.main()


VOLATILE = ('run_id', 'started_at', 'finished_at', 'judged_at', 'second_reading_at', 'retrieved_at', 'paper', 'from_cache')


def stable(value):
    if isinstance(value, dict):
        return {key: stable(item) for key, item in value.items() if key not in VOLATILE}
    if isinstance(value, list):
        return [stable(item) for item in value]
    return value


@pytest.fixture
def web(monkeypatch, tmp_path):
    from backend import claims_api, main
    from backend.database import Database

    database = Database(str(tmp_path / 'web.db'))
    asyncio.run(database.init_db())
    monkeypatch.setattr(main, 'db', database)
    user = {'value': main.UserInfo(id=0, name='Local User', provider='local', is_admin=True)}
    main.app.dependency_overrides[main.require_user] = lambda: user['value']
    claims_api._active.clear()
    claims_api._documents.clear()

    def add_check(path, results, user_id=None):
        async def add():
            check_id = await database.create_pending_check('A synthetic manuscript', path, 'file', user_id=user_id)
            await database.update_check_results(check_id, 'A synthetic manuscript', len(results), 0, 0, 0, 0, 0, 0, len(results), results)
            return check_id
        return asyncio.run(add())

    def call(*requests):
        """Run requests in one event loop; a callable waits for the active run."""
        async def scenario():
            answers = []
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url='http://web') as client:
                for method, url, kwargs in requests:
                    answers.append(await client.request(method, url, **kwargs))
                    for active in list(claims_api._active.values()):
                        if active.task and kwargs.get('json') is not None:
                            await active.task
            return answers
        return asyncio.run(scenario())

    yield {'main': main, 'api': claims_api, 'add': add_check, 'call': call, 'user': user, 'data': tmp_path / 'data'}
    main.app.dependency_overrides.clear()
    claims_api._active.clear()


START = {'llm_provider': 'openai', 'llm_model': 'gpt-4o', 'api_key': 'test-key'}


def rows_like_the_cli():
    """The reference rows a web check stores for the synthetic paper."""
    rows = []
    for number, title in enumerate(cs.TITLES, 1):
        authors = [['Roe J', 'Doe M', 'Poe A'], ['Doe M'], ['Poe A', 'Roe J'], ['Poe K']][number - 1]
        raw = [line for line in cs.MANUSCRIPT.split('\n') if line.startswith(f'[{number}] ')][0]
        original = {'title': title, 'authors': authors, 'year': cs.YEARS[number - 1], 'doi': f'10.5555/example.{number}', 'raw_text': raw,
                    'venue': 'J Example Stud'}
        rows.append({**original, 'index': number, 'original_reference': original, 'status': 'verified', 'errors': [], 'warnings': [],
                     'suggestions': [], 'matched_database': 'Crossref', 'enrichment': {}})
    return rows


def test_cli_bulk_and_web_give_the_same_audit(stubbed, web, monkeypatch, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    (tmp_path / 'two.pdf').write_bytes(manuscript_pdf())
    (tmp_path / 'list.txt').write_text(f"{tmp_path / 'one.pdf'}\n{tmp_path / 'two.pdf'}\n")
    common = ['--llm-provider', 'openai', '--llm-model', 'gpt-4o', '--check-claims', '--claims-max', '3']
    assert run_cli(monkeypatch, '--paper', str(tmp_path / 'one.pdf'), '--claims-output', 'single', *common) == 0
    assert run_cli(monkeypatch, '--paper-list', str(tmp_path / 'list.txt'), '--claims-output', 'bulk', *common) == 0
    single = json.loads((tmp_path / 'single.claims.json').read_text())
    bulk = [json.loads(line) for line in (tmp_path / 'bulk.claims.jsonl').read_text().splitlines()]
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    started, exported = web['call'](('POST', f'{base}/start', {'json': {**START, 'max_claims': 3}}), ('GET', f'{base}/export?format=json', {}))
    assert started.status_code == 200, started.text
    online = exported.json()

    assert single['state'] == 'partial' and single['counts']['checked'] == 3 and single['counts']['not_checked'] == 1
    assert len(bulk) == 2
    for other in (*bulk, online):
        for key in ('claims', 'counts', 'style', 'unresolved', 'usage', 'limits', 'versions', 'provider', 'model', 'temperature', 'state'):
            assert stable(other[key]) == stable(single[key]), key
        assert [(row['ref_id'], row['tier']) for row in other['references']] == [(row['ref_id'], row['tier']) for row in single['references']]
    table = list(csv.DictReader((tmp_path / 'bulk.claims.csv').open(encoding='utf-8')))
    assert len(table) == 8 and {row['paper_id'] for row in table} == {'local_one', 'local_two'}


def test_the_web_command_line_reports_the_same_audit(stubbed, monkeypatch, tmp_path, capsys):
    from backend import cli
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())

    async def analyzed(_args):
        return {'paper_title': 'A synthetic manuscript', 'paper_source': str(tmp_path / 'one.pdf'), 'source_type': 'file', 'summary': {},
                'references': rows_like_the_cli()}

    monkeypatch.setattr(cli, '_analyze_paper', analyzed)
    args = cli.parse_args(['check', '--paper', 'one.pdf', '--llm-provider', 'openai', '--llm-model', 'gpt-4o', '--check-claims', '--json'])
    assert cli.run_check(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output['citation_check']['counts']['supported'] == 1 and output['citation_check']['counts']['checked'] == 4


def test_a_broken_citation_check_does_not_discard_the_reference_results(capsys, tmp_path):
    from types import SimpleNamespace

    from backend import cli
    (tmp_path / 'one.txt').write_text(cs.MANUSCRIPT)

    def check(*_args):
        raise RecursionError('deep')

    output = {'paper_source': str(tmp_path / 'one.txt'), 'source_type': 'file', 'references': rows_like_the_cli()}
    cli._run_claim_check(SimpleNamespace(check=check, close=lambda: None), SimpleNamespace(cache=None), output)
    assert 'RecursionError' in output['citation_check']['error'] and len(output['references']) == 4


@pytest.mark.parametrize('argv, message', [
    (['--check-claims'], 'needs a language model'), (['--check-claims', '--no-llm'], 'needs a language model'),
    (['--claims-output', 'x'], 'needs --check-claims'),
    (['--check-claims', '--llm-provider', 'openai', '--claims-max', '0'], 'between 1 and 1000'),
    (['--check-claims', '--llm-provider', 'openai', '--llm-model', 'gpt-99-example', '--claims-max-usd', '1'], 'price of this model'),
    (['--check-claims', '--llm-provider', 'openai', '--claims-fulltext', 'x'], 'REF=FILE'),
])
def test_unusable_options_are_refused(stubbed, monkeypatch, capsys, tmp_path, argv, message):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    assert run_cli(monkeypatch, '--paper', str(tmp_path / 'one.pdf'), *argv) == 1
    assert message in capsys.readouterr().err


def test_rows_from_the_verifier_keep_status_and_severity():
    reference = {'title': cs.TITLES[0], 'authors': ['Jane Roe'], 'year': 2020, 'url': ''}
    row = runner.reference_row(reference, 0, [{'warning_type': 'year', 'warning_details': 'Year differs', 'ref_year_correct': 2021}], None, {'title': 'x'})
    assert (row['status'], len(row['warnings']), row['errors']) == ('warning', 1, [])
    row = runner.reference_row(reference, 0, [{'error_type': 'unverified', 'error_details': 'Not found'}], None, None, {'verdict': 'LIKELY'})
    assert row['status'] == 'hallucination'
    row = runner.reference_row(reference, 0, [{'error_type': 'unverified'}], None, None, {'verdict': 'UNLIKELY', 'link': 'https://example.org/x'})
    assert row['status'] == 'verified' and row['errors'] == []


# --- web -------------------------------------------------------------------

def test_references_are_shown_without_a_run_or_a_model(stubbed, web, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    state, scan, start, export = web['call'](('GET', base, {}), ('GET', f'{base}/scan', {}), ('POST', f'{base}/start', {'json': {}}),
                                             ('GET', f'{base}/export', {}))
    assert state.json()['tier_counts']['consistent'] == 4 and state.json()['run'] is None
    assert scan.json()['sentences'] == 4 and not stubbed
    assert start.status_code == 400 and 'Settings' in start.json()['detail']
    assert export.status_code == 404


def test_sentences_carry_their_place_in_the_pdf(stubbed, web, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    _, state = web['call'](('POST', f'{base}/start', {'json': START}), ('GET', base, {}))
    assert all(sentence['page'] == 1 and sentence['rects'] for sentence in state.json()['run']['sentences'])


def test_pasted_text_is_read_from_the_text_and_located_in_the_pdf_made_from_it(stubbed, web, tmp_path):
    (tmp_path / 'one.txt').write_text(cs.MANUSCRIPT)
    check_id = web['add'](str(tmp_path / 'one.txt'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    started, state = web['call'](('POST', f'{base}/start', {'json': START}), ('GET', base, {}))
    assert started.status_code == 200, started.text
    run = state.json()['run']
    assert run['document']['read_as'] == 'text' and run['counts']['checked'] == 4
    # The viewer's PDF is made with reportlab; without it no place is claimed.
    made = importlib.util.find_spec('reportlab') is not None
    assert all(bool(sentence['rects']) is made for sentence in run['sentences'])


def test_review_marks_belong_to_a_user_and_a_result(stubbed, web, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    _, state = web['call'](('POST', f'{base}/start', {'json': START}), ('GET', base, {}))
    claim = state.json()['run']['claims'][0]
    url = f"{base}/reviews/{claim['id']}"
    saved, outdated, unknown, state = web['call'](
        ('PUT', url, {'json': {'reviewed': True, 'result_hash': claim['result_hash']}}),
        ('PUT', url, {'json': {'reviewed': True, 'result_hash': 'older'}}),
        ('PUT', f'{base}/reviews/{"0" * 16}', {'json': {'reviewed': True}}), ('GET', base, {}))
    assert (saved.status_code, outdated.status_code, unknown.status_code) == (200, 409, 404)
    assert state.json()['reviews'][claim['id']]['current'] is True
    assert state.json()['run']['claims'][0]['verdict'] == claim['verdict']
    # A result that changes afterwards no longer carries the mark.
    path = web['data'] / 'claim_checks' / str(check_id) / 'run.json'
    run = json.loads(path.read_text())
    run['claims'][0]['result_hash'] = 'changed'
    path.write_text(json.dumps(run))
    (state,) = web['call'](('GET', base, {}))
    assert state.json()['reviews'][claim['id']]['current'] is False


def test_other_users_see_neither_the_check_nor_its_files(stubbed, web, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli(), user_id=1)
    base = f'/api/check/{check_id}/citation-check'
    web['user']['value'] = web['main'].UserInfo(id=2, name='Other', provider='local')
    ref_id = runner.scan(runner.document_from_text(''), rows_like_the_cli()).references[0]['ref_id']
    answers = web['call'](('GET', base, {}), ('GET', f'{base}/scan', {}), ('GET', f'{base}/export', {}), ('POST', f'{base}/start', {'json': START}),
                          ('POST', f'{base}/stop', {}), ('POST', f'{base}/references/{ref_id}/fulltext', {'files': {'file': ('a.pdf', b'%PDF-')}}),
                          ('DELETE', f'{base}/references/{ref_id}/fulltext', {}))
    assert [answer.status_code for answer in answers] == [404] * 7


def test_an_upload_is_checked_stored_used_and_removed(stubbed, web, tmp_path, monkeypatch):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    rows = rows_like_the_cli()
    rows[0].update(status='unverified', errors=[{'error_type': 'unverified'}])
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows)
    base = f'/api/check/{check_id}/citation-check'
    _, state = web['call'](('POST', f'{base}/start', {'json': START}), ('GET', base, {}))
    first = state.json()['run']
    assert first['claims'][0]['reason'] == 'reference_not_confirmed'
    ref_id = first['references'][0]['ref_id']
    url = f'{base}/references/{ref_id}/fulltext'

    def full_text(number):
        lines = [piece for line in cs.SOURCES[number].split('\n') for piece in textwrap.wrap(line, 85)]
        return cs.make_pdf([lines[i:i + 40] for i in range(0, len(lines), 40)])

    bad, scan, other, unknown = web['call'](
        ('POST', url, {'files': {'file': ('a.pdf', b'not a pdf')}}), ('POST', url, {'files': {'file': ('a.pdf', cs.make_pdf([['x']]))}}),
        ('POST', url, {'files': {'file': ('b.pdf', full_text(2))}}),
        ('POST', f'{base}/references/{"0" * 12}/fulltext', {'files': {'file': ('b.pdf', full_text(1))}}))
    assert (bad.status_code, scan.status_code, unknown.status_code) == (400, 400, 404) and 'scan' in scan.json()['detail']
    assert other.json()['needs_confirmation'] is True and other.json()['stored'] is False
    stubbed.clear()
    good, _, state = web['call'](('POST', url, {'files': {'file': ('../a.pdf', full_text(1))}}), ('POST', f'{base}/start', {'json': START}), ('GET', base, {}))
    assert good.json()['stored'] is True and state.json()['uploads'][ref_id]['filename'] == 'a.pdf'
    second = state.json()['run']
    assert second['claims'][0]['verdict'] == 'supported' and second['claims'][0]['source']['kind'] == 'user_upload'
    asked = [cs.part(prompt, 'claim') for fake in stubbed for prompt in fake.prompts]
    assert asked == ['Alpha lowered 30-day mortality in adults with sepsis.']       # nothing else was asked again
    removed, deleted, state = web['call'](('DELETE', url, {}), ('DELETE', f'/api/history/{check_id}', {}), ('GET', base, {}))
    assert removed.json()['removed'] is True and deleted.status_code == 200 and state.status_code == 404
    assert not (web['data'] / 'claim_checks' / str(check_id)).exists()


def test_results_from_a_removed_or_replaced_file_are_reported(stubbed, web, tmp_path, monkeypatch):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    ref_id = runner.scan(runner.document_from_text(''), rows_like_the_cli()).references[0]['ref_id']
    url = f'{base}/references/{ref_id}/fulltext'
    lines = [piece for line in cs.SOURCES[1].split('\n') for piece in textwrap.wrap(line, 85)]
    data = cs.make_pdf([lines[i:i + 40] for i in range(0, len(lines), 40)])
    send = ('POST', url, {'files': {'file': ('a.pdf', data)}})
    _, _, before = web['call'](('POST', f'{base}/start', {'json': START}), send, ('GET', base, {}))
    assert before.json()['changed_uploads'] == {ref_id: 'added'}
    # The text kept at upload time is used; the PDF is not read again.
    monkeypatch.setattr(web['api'], 'source_from_upload', lambda *_a, **_k: pytest.fail('the file was read again'))
    _, used = web['call'](('POST', f'{base}/start', {'json': START}), ('GET', base, {}))
    assert used.json()['changed_uploads'] == {} and used.json()['run']['claims'][0]['source']['kind'] == 'user_upload'
    _, after = web['call'](('DELETE', url, {}), ('GET', base, {}))
    assert after.json()['changed_uploads'] == {ref_id: 'removed'} and after.json()['run']['claims'][0]['verdict'] == 'supported'


def test_an_endless_spending_limit_is_refused(stubbed, web, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    body = json.dumps({**START, 'max_usd': float('inf')})
    refused, state = web['call'](('POST', f'{base}/start', {'content': body, 'headers': {'Content-Type': 'application/json'}}), ('GET', base, {}))
    assert refused.status_code in (400, 422) and state.status_code == 200


def test_a_paper_with_too_many_pages_is_named_as_the_reason(stubbed, web, tmp_path, monkeypatch):
    from refchecker.claims import document
    (tmp_path / 'one.pdf').write_bytes(cs.make_pdf([['One line']] * 3))
    monkeypatch.setattr(document, 'MAX_PDF_PAGES', 2)
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    (answer,) = web['call'](('GET', f'/api/check/{check_id}/citation-check/scan', {}))
    assert answer.status_code == 400 and '3 pages' in answer.json()['detail']


def test_the_command_line_names_the_missing_pdf_reader(stubbed, monkeypatch, capsys, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    monkeypatch.setattr(runner, 'pdf_reader_available', lambda: False)
    assert run_cli(monkeypatch, '--paper', str(tmp_path / 'one.pdf'), '--check-claims', '--llm-provider', 'openai') == 1
    assert 'academic-refchecker[claims]' in capsys.readouterr().err


def test_a_run_cut_off_by_a_restart_is_marked_and_can_continue(stubbed, web, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    web['call'](('POST', f'{base}/start', {'json': START}))
    path = web['data'] / 'claim_checks' / str(check_id) / 'run.json'
    run = json.loads(path.read_text())
    run['state'] = 'running'
    run['claims'][3].update(verdict=None, reason=None)
    run['counts'].update(inconclusive=0, pending=1, checked=3)
    path.write_text(json.dumps(run))
    (state,) = web['call'](('GET', base, {}))
    cut = state.json()['run']
    assert cut['state'] == 'interrupted' and cut['claims'][3]['verdict'] == 'not_checked'
    assert cut['counts']['pending'] == 0 and cut['counts']['not_checked'] == 1
    _, state = web['call'](('POST', f'{base}/start', {'json': START}), ('GET', base, {}))
    assert state.json()['run']['state'] == 'complete' and state.json()['run']['counts']['checked'] == 4


def test_results_are_marked_stale_when_a_reference_changes(stubbed, web, tmp_path):
    (tmp_path / 'one.pdf').write_bytes(manuscript_pdf())
    check_id = web['add'](str(tmp_path / 'one.pdf'), rows_like_the_cli())
    base = f'/api/check/{check_id}/citation-check'
    web['call'](('POST', f'{base}/start', {'json': START}))
    rows = rows_like_the_cli()
    rows[1].update(status='error', errors=[{'error_type': 'title'}])
    asyncio.run(web['main'].db.update_check_results(check_id, None, 4, 1, 0, 0, 0, 1, 0, 3, rows))
    (state,) = web['call'](('GET', base, {}))
    assert state.json()['stale'] is True and state.json()['tier_counts']['major'] == 1


# --- evaluation ------------------------------------------------------------

def write_rows(path, rows):
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def labelled(tmp_path, pairs):
    return write_rows(tmp_path / 'labels.csv', [{'id': f'c{i}', 'label': gold, 'prediction': predicted, 'paper_id': f'p{i % 3}'}
                                                for i, (gold, predicted) in enumerate(pairs)])


def test_scores_match_hand_calculated_values(tmp_path):
    pairs = ([('supported', 'supported')] * 6 + [('supported', 'partly_supported')] + [('supported', 'not_checked')] * 2
             + [('partly_supported', 'supported')] * 2 + [('partly_supported', 'partly_supported')] * 3 + [('inconclusive', 'inconclusive')])
    result = evaluate(labelled(tmp_path, pairs))
    row = result['classes']['supported']
    assert (row['tp'], row['fp'], row['fn'], row['support']) == (6, 2, 3, 9)
    # Wilson 95% for 6/8 and 6/9, calculated by hand from the formula.
    assert row['precision']['value'] == 0.75 and row['precision']['ci95_low'] == pytest.approx(0.4093, abs=1e-3)
    assert row['precision']['ci95_high'] == pytest.approx(0.9285, abs=1e-3)
    assert row['recall']['value'] == pytest.approx(6 / 9, abs=1e-6) and row['recall']['ci95_low'] == pytest.approx(0.3542, abs=1e-3)
    assert row['recall_decided_only']['value'] == pytest.approx(6 / 7, abs=1e-6)
    assert row['f1']['value'] == pytest.approx(12 / 17, abs=1e-6) and row['f1']['method'] == 'bootstrap by paper'
    assert row['f1']['ci95_low'] <= row['f1']['value'] <= row['f1']['ci95_high']
    assert result['confusion']['supported'] == {'supported': 6, 'partly_supported': 1, 'contradicted': 0, 'inconclusive': 0, 'not_checked': 2}
    assert result['coverage']['n'] == 12 and result['coverage']['of'] == 15 and result['papers'] == 3
    empty = result['classes']['contradicted']
    assert empty['precision']['value'] is None and empty['recall']['value'] is None and empty['f1']['value'] is None
    assert any('independent' in warning for warning in result['warnings']) and any('very uncertain' in warning for warning in result['warnings'])
    assert evaluate(labelled(tmp_path, pairs))['classes'] == result['classes']           # seeded
    assert any('not defined' in line for line in format_result(result))


def test_interval_edges(tmp_path):
    result = evaluate(labelled(tmp_path, [('supported', 'supported')] * 10 + [('contradicted', 'supported')] * 0 + [('contradicted', 'inconclusive')] * 5))
    assert result['classes']['supported']['precision']['ci95_high'] == 1.0
    assert result['classes']['supported']['precision']['ci95_low'] == pytest.approx(0.7225, abs=1e-3)
    assert result['classes']['contradicted']['recall']['value'] == 0.0
    assert result['classes']['contradicted']['recall']['ci95_high'] == pytest.approx(0.4345, abs=1e-3)


@pytest.mark.parametrize('rows, message', [
    ([{'id': 'a', 'label': 'supported'}, {'id': 'a', 'label': 'supported'}], 'occurs twice'),
    ([{'id': 'a', 'label': 'yes'}], 'not one of'), ([{'id': '', 'label': 'supported'}], 'id is empty'),
    ([{'id': 'a', 'label': 'supported'}], 'predictions file'),
])
def test_bad_label_files_are_errors(tmp_path, rows, message):
    with pytest.raises(EvaluationError, match=message):
        evaluate(write_rows(tmp_path / 'labels.csv', rows))


def test_missing_and_extra_predictions_are_listed(tmp_path):
    labels = write_rows(tmp_path / 'labels.csv', [{'id': 'a', 'label': 'supported'}, {'id': 'b', 'label': 'supported'}])
    predictions = write_rows(tmp_path / 'p.csv', [{'claim_id': 'a', 'verdict': 'supported'}, {'claim_id': 'z', 'verdict': 'supported'}])
    result = evaluate(labels, predictions)
    assert result['missing_predictions'] == ['b'] and result['unlabelled_predictions'] == ['z']
    assert result['classes']['supported']['recall']['value'] == 0.5 and result['undecided_reasons'] == {'no_prediction': 1}


def test_f1_has_an_interval_only_when_every_claim_names_its_paper(tmp_path):
    rows = [{'id': f'c{i}', 'label': 'supported' if i % 2 else 'contradicted', 'prediction': 'supported' if i % 3 else 'contradicted',
             'paper_id': f'p{i % 4}'} for i in range(20)]
    for named, interval in ((20, True), (19, False), (0, False)):
        given = [{**row, 'paper_id': row['paper_id'] if index < named else ''} for index, row in enumerate(rows)]
        result = evaluate(write_rows(tmp_path / 'labels.csv', given))
        assert (result['classes']['supported']['f1']['ci95_low'] is not None) is interval
        assert any('F1 has no interval' in warning for warning in result['warnings']) is not interval


def test_a_bulk_audit_is_scored_like_a_single_one_and_keeps_its_provenance(tmp_path):
    from refchecker.claims import export
    from refchecker.claims.document import document_from_text
    from refchecker.claims.pipeline import Options, run_citation_check
    model, _ = cs.claim_model()
    run = run_citation_check(document_from_text(cs.MANUSCRIPT.replace('long ago [4]', 'long ago [4] [9]')), cs.references(), model, Options(), fetch=cs.fetcher())
    run['versions'] = {**run['versions'], 'judge_prompt': 'judge-0'}
    labels = write_rows(tmp_path / 'labels.csv', [{'id': claim['id'], 'label': 'supported', 'paper_id': 'p'} for claim in run['claims']])
    (tmp_path / 'one.json').write_text(export.to_json(run))
    earlier = {**export.audit(run, paper={'input': 'a'}), 'claims': []}
    (tmp_path / 'many.jsonl').write_text(json.dumps(earlier) + '\n' + json.dumps(export.audit(run, paper={'input': 'a'})) + '\n')
    (tmp_path / 'one.csv').write_text(export.to_csv(run))
    results = [evaluate(labels, str(tmp_path / name)) for name in ('one.json', 'many.jsonl', 'one.csv')]
    for result in results:
        assert result['coverage']['n'] == 3 and result['classes'] == results[0]['classes']
        assert (result['provider'], result['model'], result['versions']['judge_prompt']) == ('openai', 'gpt-4o', 'judge-0')
        assert result['prediction_runs'] == [run['run_id']] and result['scorer']['judge_prompt'] != 'judge-0' and result['predictions_file_sha256']
    plain = write_rows(tmp_path / 'plain.csv', [{'id': claim['id'], 'verdict': claim['verdict']} for claim in run['claims']])
    result = evaluate(labels, plain)
    assert result['model'] is None and any('do not say which model' in warning for warning in result['warnings'])


@pytest.mark.parametrize('rows, message', [
    ([{'claim_id': '', 'verdict': 'supported'}], 'id is empty'), ([{'claim_id': 'other', 'verdict': 'supported'}], 'No id in the label file')])
def test_predictions_that_cannot_be_matched_are_errors(tmp_path, rows, message):
    labels = write_rows(tmp_path / 'labels.csv', [{'id': 'a', 'label': 'supported'}])
    with pytest.raises(EvaluationError, match=message):
        evaluate(labels, write_rows(tmp_path / 'p.csv', rows))


def test_labelled_claims_can_be_judged_first(tmp_path, monkeypatch, capsys, stubbed):
    (tmp_path / 'source.txt').write_text(cs.SOURCES[3])
    labels = write_rows(tmp_path / 'labels.csv', [
        {'id': 'a', 'label': 'supported', 'claim': 'Alpha lowered 30-day mortality.', 'source_text': cs.SOURCES[1], 'source_file': ''},
        {'id': 'g', 'label': 'contradicted', 'claim': 'Gamma screening reduced admissions.', 'source_text': '', 'source_file': 'source.txt'}])
    assert run_cli(monkeypatch, '--evaluate-claims', labels, '--llm-provider', 'openai', '--llm-model', 'gpt-4o', '--claims-eval-repeat', '2',
                   '--claims-eval-output', 'scores.json') == 0
    result = json.loads((tmp_path / 'scores.json').read_text())
    assert result['classes']['supported']['tp'] == 1 and result['classes']['contradicted']['tp'] == 1
    assert result['model'] == 'gpt-4o' and result['label_file_sha256'] and result['repeat_agreement']['same_verdict_in_all_runs']['value'] == 1.0
    assert run_cli(monkeypatch, '--evaluate-claims', labels) == 1
    assert 'predictions file' in capsys.readouterr().err


def test_a_notice_reaches_the_reference_list_of_the_citation_check(stubbed, web, tmp_path, monkeypatch):
    """Web: the notice check stores its outcome. Command lines: --check-retractions runs before --check-claims."""
    from refchecker.claims.pipeline import reference_rows
    from refchecker.claims.runner import rows_from_results
    from refchecker.notices import sources
    from refchecker.notices.check import Lookups
    from refchecker.notices.job import NoticeJob
    from refchecker.utils.doi_batch import BatchResult

    results = rows_like_the_cli()
    first, second = results[0]['doi'], results[1]['doi']
    records = {doi: {'DOI': doi, 'title': [title], 'type': 'journal-article', 'updated-by': [
        {'type': kind, 'DOI': '10.5555/notice', 'source': 'publisher', 'updated': {'date-parts': [[2021]]}}]}
        for doi, title, kind in ((first, results[0]['title'], 'retraction'), (second, results[1]['title'], 'expression_of_concern'))}

    def crossref(dois):
        return BatchResult({doi: records[doi] for doi in dois if doi in records}, [doi for doi in dois if doi not in records], {})

    def nothing(ids):
        return BatchResult({}, list(ids), {})

    monkeypatch.setattr(sources, 'crossref_records', crossref)
    monkeypatch.setattr(sources, 'openalex_retractions', nothing)
    monkeypatch.setattr(sources, 'arxiv_records', nothing)
    pdf = tmp_path / 'paper.pdf'
    pdf.write_bytes(manuscript_pdf())
    check_id = web['add'](str(pdf), results)
    before, checked, after = web['call'](
        ('GET', f'/api/check/{check_id}/citation-check', {}), ('GET', f'/api/check/{check_id}/retractions', {}),
        ('GET', f'/api/check/{check_id}/citation-check', {}))
    assert [row['notice'] for row in before.json()['references']][:2] == [None, None]
    assert checked.json()['retracted'] == 1
    shown = [(row['notice'], row['retracted']) for row in after.json()['references']]
    assert shown[:3] == [('Retracted', True), ('Expression of concern', False), (None, None)]

    pairs = [({'title': row['title'], 'doi': row['doi'], 'authors': row['authors'], 'year': row['year']}, ([], None, None)) for row in results]
    NoticeJob(None, lambda _line: None, Lookups(crossref, nothing, nothing)).stage(0, None, None, pairs, {'id': 'p'})
    job = NoticeJob(None, lambda _line: None, Lookups(crossref, nothing, nothing))
    job.stage(0, None, None, pairs, {'id': 'p'})
    job.complete(0, [])
    assert [(row['notice'], row['retracted']) for row in reference_rows(rows_from_results(pairs, [], backfill=False))] == shown


def test_the_notice_check_runs_before_the_citation_check():
    import inspect
    assert 'group(notice_job_from_args(args, **printer), claim_check)' in inspect.getsource(refchecker_module)
