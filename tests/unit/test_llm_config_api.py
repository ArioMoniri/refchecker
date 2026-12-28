"""Model configurations and settings through the web API, against a local server."""

import asyncio
import logging
import os

import pytest
from fastapi.testclient import TestClient

from backend import main as backend_main
from backend.database import Database
from refchecker.llm import model_compat
from tests.llm_standin import StandIn

KEY = 'sk-test-Zq81hhNotARealKey42'
OTHER_KEY = 'sk-test-Other0NotARealKey77'
AZURE_KEY = '0123456789abcdef0123456789abcdef'


@pytest.fixture
def web(monkeypatch, tmp_path):
    for name in ('OPENAI_API_KEY', 'REFCHECKER_OPENAI_API_KEY', 'OPENAI_CHAT_KEY', 'OPENAI_CHAT_ENDPOINT', 'ANTHROPIC_API_KEY',
                 'REFCHECKER_ANTHROPIC_API_KEY', 'AZURE_OPENAI_API_KEY', 'AZURE_OPENAI_ENDPOINT', 'REFCHECKER_MULTIUSER',
                 'SEMANTIC_SCHOLAR_API_KEY', 'PAPERCLIP_API_KEY', 'REFCHECKER_DB_PATH', 'REFCHECKER_DATABASE_DIRECTORY',
                 'REFCHECKER_CACHE_DIR', 'REFCHECKER_LLM_PROVIDER'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('REFCHECKER_EXTRACTION_MODE', '')
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('NO_PROXY', '127.0.0.1')
    model_compat.reset_learned_params()
    server = StandIn()
    monkeypatch.setenv('ANTHROPIC_BASE_URL', server.url)
    database = Database(str(tmp_path / 'test.db'))
    asyncio.run(database.init_db())
    monkeypatch.setattr(backend_main, 'db', database)
    monkeypatch.setattr(backend_main, 'is_multiuser_mode', lambda: False)
    admin = backend_main.UserInfo(id=0, name='Local User', provider='local', is_admin=True)
    backend_main.app.dependency_overrides[backend_main.require_user] = lambda: admin
    client = TestClient(backend_main.app)
    client.server, client.db = server, database
    yield client
    backend_main.app.dependency_overrides.clear()
    server.close()
    model_compat.reset_learned_params()


def add(web, **fields):
    body = {'name': 'm', 'provider': 'openai', 'model': 'example-model', 'api_key': KEY, 'endpoint': f'{web.server.url}/v1', **fields}
    response = web.post('/api/llm-configs', json=body)
    assert response.status_code == 200, response.text
    assert KEY not in response.text
    return response.json()['id']


def resolve(config_id, **fields):
    return asyncio.run(backend_main._resolve_llm_config_for_request(
        user_id=None, use_llm=True, llm_config_id=config_id, llm_provider=fields.get('provider'), llm_model=None,
        api_key=fields.get('api_key')))


def test_the_saved_key_is_tested_and_never_returned(web, caplog):
    with caplog.at_level(logging.DEBUG):
        config_id = add(web)
        response = web.post('/api/llm-configs/validate', json={
            'provider': 'openai', 'model': 'example-model', 'endpoint': f'{web.server.url}/v1', 'config_id': config_id})
        listed = web.get('/api/llm-configs')
    assert response.json() == {'valid': True, 'message': 'Connection successful'}
    assert web.server.calls[-1]['key'] == KEY
    assert KEY not in listed.text + response.text + caplog.text
    assert listed.json()[0]['has_key'] is True


@pytest.mark.parametrize('mode, status, text', [
    ('401', 400, 'Invalid API key'), ('404', 400, "The model 'example-model' was not found"),
    ('quota', 200, 'The API key was accepted, but'), ('500', 400, 'internal error')])
def test_connection_test_says_what_is_wrong(web, mode, status, text):
    web.server.mode = mode
    response = web.post('/api/llm-configs/validate', json={
        'provider': 'openai', 'model': 'example-model', 'api_key': KEY, 'endpoint': f'{web.server.url}/v1'})
    assert response.status_code == status
    body = response.json()
    assert text.lower() in (body.get('detail') or body.get('warning')).lower()
    assert KEY not in response.text


def test_connection_test_of_a_local_server_that_is_not_there(web):
    response = web.post('/api/llm-configs/validate', json={
        'provider': 'vllm', 'model': 'example-model', 'endpoint': 'http://127.0.0.1:9'})
    assert response.status_code == 400
    assert 'running server' in response.json()['detail']


def test_another_provider_does_not_keep_the_old_key_or_endpoint(web):
    config_id = add(web)
    before = len(web.server.calls)
    response = web.put(f'/api/llm-configs/{config_id}', json={'provider': 'anthropic', 'model': 'claude-example'})
    assert response.status_code == 200, response.text
    saved = asyncio.run(web.db.get_llm_config_by_id(config_id))
    assert (saved['provider'], saved['model'], saved['endpoint'], saved['api_key']) == ('anthropic', 'claude-example', None, None)
    assert len(web.server.calls) == before


def test_endpoint_can_be_cleared_and_is_kept_when_not_sent(web):
    config_id = add(web, provider='litellm', api_key=None)
    web.put(f'/api/llm-configs/{config_id}', json={'model': 'example-model-2'})
    assert asyncio.run(web.db.get_llm_config_by_id(config_id))['endpoint'] == f'{web.server.url}/v1'
    web.put(f'/api/llm-configs/{config_id}', json={'endpoint': None})
    assert asyncio.run(web.db.get_llm_config_by_id(config_id))['endpoint'] is None


def test_a_rejected_new_key_keeps_the_old_one(web):
    config_id = add(web)
    web.server.mode = '401'
    assert web.put(f'/api/llm-configs/{config_id}', json={'api_key': OTHER_KEY}).status_code == 400
    assert asyncio.run(web.db.get_llm_config_by_id(config_id))['api_key'] == KEY
    web.server.mode = 'ok'
    assert web.put(f'/api/llm-configs/{config_id}', json={'api_key': OTHER_KEY}).status_code == 200
    assert asyncio.run(web.db.get_llm_config_by_id(config_id))['api_key'] == OTHER_KEY


def test_unknown_default_keeps_the_previous_one(web):
    config_id = add(web)
    assert web.post(f'/api/llm-configs/{config_id}/set-default').status_code == 200
    assert web.post('/api/llm-configs/9999/set-default').status_code == 404
    assert asyncio.run(web.db.get_default_llm_config())['id'] == config_id


@pytest.mark.parametrize('config_id', [9999, 'nonsense', 'env:openai'])
def test_a_deleted_model_is_an_error_and_not_another_model(web, config_id):
    if config_id == 9999:
        config_id = add(web)
        assert web.delete(f'/api/llm-configs/{config_id}').status_code == 200
    with pytest.raises(backend_main.HTTPException) as caught:
        resolve(config_id, provider='openai')
    assert caught.value.status_code == 400 and 'no longer exists' in caught.value.detail


def test_own_openai_key_does_not_go_to_the_endpoint_of_the_environment(web, monkeypatch):
    config_id = add(web, model='own')
    web.put(f'/api/llm-configs/{config_id}', json={'endpoint': f'{web.server.url}/v1'})
    asyncio.run(web.db.update_llm_config(config_id, endpoint=''))
    monkeypatch.setenv('OPENAI_CHAT_ENDPOINT', 'http://env.example/v1')
    monkeypatch.setenv('OPENAI_API_KEY', OTHER_KEY)
    assert resolve(config_id)[2:] == (KEY, None)
    assert resolve('env:openai')[2:] == (OTHER_KEY, 'http://env.example/v1')
    assert resolve('env:openai', api_key=KEY)[2:] == (KEY, None)

    from refchecker.llm.hallucination_verifier import LLMHallucinationVerifier
    assert LLMHallucinationVerifier(provider='openai', api_key=KEY).endpoint is None
    assert LLMHallucinationVerifier(provider='openai').endpoint == 'http://env.example/v1'
    assert LLMHallucinationVerifier(provider='openai', api_key=OTHER_KEY).endpoint == 'http://env.example/v1'


def test_server_key_does_not_go_to_a_users_endpoint(web, monkeypatch):
    monkeypatch.setenv('AZURE_OPENAI_API_KEY', AZURE_KEY)
    monkeypatch.setenv('AZURE_OPENAI_ENDPOINT', 'https://server.example')
    monkeypatch.setattr(backend_main, 'is_multiuser_mode', lambda: True)
    monkeypatch.setattr('socket.getaddrinfo', lambda *_a, **_k: [(2, 1, 6, '', ('93.184.216.34', 443))])
    config_id = asyncio.run(web.db.create_llm_config(name='m', provider='azure', model='example-model', endpoint='https://user.example'))
    with pytest.raises(backend_main.HTTPException) as caught:
        resolve(config_id)
    assert 'Enter an API key' in caught.value.detail
    assert resolve(config_id, api_key=KEY)[2:] == (KEY, 'https://user.example')
    response = web.post('/api/llm-configs/validate', json={'provider': 'azure', 'model': 'example-model', 'endpoint': 'https://user.example'})
    assert response.status_code == 400 and 'Enter an API key' in response.json()['detail']
    assert web.server.calls == []


def test_extraction_mode_survives_a_restart(web, monkeypatch):
    assert web.put('/api/settings/extraction_mode', json={'value': 'llm-only'}).status_code == 200
    monkeypatch.setenv('REFCHECKER_EXTRACTION_MODE', '')
    asyncio.run(backend_main._run_startup_tasks())
    assert os.environ['REFCHECKER_EXTRACTION_MODE'] == 'llm-only'


def test_settings_are_validated_and_survive(web, tmp_path):
    settings = web.get('/api/settings').json()
    assert settings['extraction_mode']['options'] == ['cascade', 'llm-only']
    for key, bad in (('extraction_mode', 'x'), ('max_concurrent_checks', 'many'), ('update_check', 'maybe'),
                     ('db_path', '/nonexistent/x'), ('extra_sources', 'nowhere'), ('unknown', '1')):
        assert web.put(f'/api/settings/{key}', json={'value': bad}).status_code == 400, key
    assert web.put('/api/settings/max_concurrent_checks', json={'value': '400'}).json()['value'] == '50'
    assert web.put('/api/settings/cache_dir', json={'value': str(tmp_path / 'c')}).status_code == 200
    settings = web.get('/api/settings').json()
    assert settings['max_concurrent_checks']['value'] == '50'
    assert settings['cache_dir']['value'] == str(tmp_path / 'c') and (tmp_path / 'c').is_dir()


def test_database_directory_can_be_changed_after_the_default_was_used(web, tmp_path):
    assert web.post('/api/settings/auto-create-path', json={'setting': 'db_path'}).status_code == 200
    (tmp_path / 'mine').mkdir()
    assert web.put('/api/settings/db_path', json={'value': str(tmp_path / 'mine')}).status_code == 200
    assert web.get('/api/settings').json()['db_path']['value'] == str(tmp_path / 'mine')


@pytest.mark.parametrize('name, method, url, body', [
    ('REFCHECKER_CACHE_DIR', 'PUT', '/api/settings/cache_dir', {'value': '/tmp/x'}),
    ('REFCHECKER_DB_PATH', 'PUT', '/api/settings/db_path', {'value': ''}),
    ('SEMANTIC_SCHOLAR_API_KEY', 'PUT', '/api/settings/semantic-scholar', {'api_key': 'x'}),
    ('PAPERCLIP_API_KEY', 'DELETE', '/api/settings/paperclip', None)])
def test_a_value_the_environment_overrides_is_not_accepted_silently(web, monkeypatch, name, method, url, body):
    monkeypatch.setenv(name, 'from-env')
    response = web.request(method, url, json=body)
    assert response.status_code == 409 and name in response.json()['detail']


def test_paperclip_key_is_stored_applied_and_removed(web):
    assert web.get('/api/settings/paperclip').json()['has_key'] is False
    response = web.put('/api/settings/paperclip', json={'api_key': 'pc-secret-1'})
    assert 'pc-secret-1' not in response.text
    assert os.environ['PAPERCLIP_API_KEY'] == 'pc-secret-1'
    assert web.get('/api/settings/paperclip').json()['storage'] == 'database'
    assert web.put('/api/settings/paperclip', json={'api_key': 'pc-secret-2'}).status_code == 200
    assert web.delete('/api/settings/paperclip').status_code == 200
    assert 'PAPERCLIP_API_KEY' not in os.environ


def test_a_recheck_uses_the_models_of_the_check(web, monkeypatch):
    extraction = add(web, model='extract')
    add(web, model='verify')
    started = []

    async def run_check(*args, **options):
        started.append((args[4:8], options))
    monkeypatch.setattr(backend_main, 'run_check', run_check)

    async def original(**fields):
        return await web.db.create_pending_check('T', 'https://arxiv.org/abs/0000.00000', 'url', llm_provider='openai', llm_model='extract',
                                                 hallucination_provider='openai', hallucination_model='verify', **fields)
    check_id = asyncio.run(original())
    asyncio.run(original(batch_id='b1', batch_label='B'))
    endpoint = f'{web.server.url}/v1'
    for url in (f'/api/recheck/{check_id}', '/api/recheck/batch/b1'):
        assert web.post(url).status_code == 200
        models, options = started.pop()
        assert models == ('openai', 'extract', KEY, endpoint)
        assert (options['hallucination_model'], options['hallucination_api_key'], options['hallucination_endpoint']) == ('verify', KEY, endpoint)
    backend_main.active_checks.clear()


def test_a_seen_reference_is_checked_again_by_another_model():
    from types import SimpleNamespace
    from backend.refchecker_wrapper import ProgressRefChecker

    checker = ProgressRefChecker(llm_provider=None, use_llm=False)

    def choose(model):
        checker.hallucination_verifier = model and SimpleNamespace(available=True, provider='openai', model=model)
    problem = {'status': 'unverified', 'errors': [{'error_type': 'unverified'}]}
    choose('a')
    assert not checker._seen_result_applies(problem)            # no model has looked at it
    checker._mark_hallucination_checked(problem)
    assert checker._seen_result_applies(problem)
    for other in ('b', None):
        choose(other)
        assert not checker._seen_result_applies(problem)
        assert checker._seen_result_applies({'status': 'verified', 'errors': [], 'warnings': []})
    failed = {**problem, 'hallucination_assessment': {'verdict': 'UNCERTAIN', 'failed': True}}
    failed.pop('hallucination_checked_by')
    checker._mark_hallucination_checked(failed)
    assert not checker._seen_result_applies(failed)
