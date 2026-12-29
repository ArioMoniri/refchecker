"""On a server with several accounts, only an administrator may use a model server inside the network."""

import asyncio

import pytest

from backend import main as backend_main
from refchecker.llm.clients import openai_client
from refchecker.llm.model_catalog import list_available_models
from refchecker.utils import url_utils
from tests.unit.test_llm_config_api import KEY, web  # noqa: F401 - fixture

METADATA = 'http://169.254.169.254/latest'


@pytest.fixture
def shared(web, monkeypatch):  # noqa: F811
    """The app with accounts, and sign-in as an administrator or as somebody else."""
    monkeypatch.setenv('REFCHECKER_MULTIUSER', 'true')
    monkeypatch.setattr(backend_main, 'is_multiuser_mode', lambda: True)

    async def add_user(admin):
        user_id = await web.db.create_or_update_user('github', f'user-{admin}', None, 'Roe', None)
        import aiosqlite
        async with aiosqlite.connect(web.db.db_path) as connection:
            await connection.execute('UPDATE users SET is_admin = ? WHERE id = ?', (int(admin), user_id))
            await connection.commit()
        return user_id

    def sign_in(admin):
        user = backend_main.UserInfo(id=asyncio.run(add_user(admin)), name='Roe', provider='github', is_admin=admin)
        backend_main.app.dependency_overrides[backend_main.require_user] = lambda: user
        return user
    web.sign_in = sign_in
    return web


def body(endpoint, provider='openai'):
    return {'name': 'm', 'provider': provider, 'model': 'example-model', 'api_key': KEY, 'endpoint': endpoint}


@pytest.mark.parametrize('path', ['', '/validate', '/models'])
def test_an_ordinary_user_cannot_name_an_internal_endpoint(shared, path):
    shared.sign_in(admin=False)
    for endpoint in (f'{shared.server.url}/v1', METADATA, 'https://localhost/v1', 'https://10.0.0.8/v1'):
        response = shared.post(f'/api/llm-configs{path}', json=body(endpoint))
        assert response.status_code == 400, response.text
        assert 'administrator' in response.json()['detail']
    assert shared.server.calls == []


def test_the_answer_does_not_tell_internal_names_apart(shared, monkeypatch):
    shared.sign_in(admin=False)
    answers = {'known.example': [(2, 1, 6, '', ('10.0.0.8', 443))]}

    def lookup(host, *_args, **_kwargs):
        if host in answers:
            return answers[host]
        raise url_utils.socket.gaierror('no such host')
    monkeypatch.setattr(url_utils.socket, 'getaddrinfo', lookup)
    known, unknown = (shared.post('/api/llm-configs/validate', json=body(f'https://{host}/v1')).json()
                      for host in ('known.example', 'unknown.example'))
    assert known == unknown


def test_an_endpoint_saved_before_is_checked_when_it_is_used(shared):
    user = shared.sign_in(admin=False)
    config_id = asyncio.run(shared.db.create_llm_config(
        name='old', provider='openai', model='example-model', endpoint=METADATA, api_key=None, user_id=user.id))
    with pytest.raises(backend_main.HTTPException) as refused:
        asyncio.run(backend_main._resolve_llm_config_for_request(
            user_id=user.id, use_llm=True, llm_config_id=config_id, llm_provider=None, llm_model=None, api_key=KEY))
    assert refused.value.status_code == 400
    assert shared.put(f'/api/llm-configs/{config_id}', json={'name': 'new name'}).status_code == 200
    assert shared.put(f'/api/llm-configs/{config_id}', json={'endpoint': 'http://10.0.0.8/v1'}).status_code == 400


def test_an_ordinary_user_may_use_a_public_https_endpoint(shared, monkeypatch):
    user = shared.sign_in(admin=False)
    monkeypatch.setattr(url_utils.socket, 'getaddrinfo', lambda *_a, **_k: [(2, 1, 6, '', ('93.184.216.34', 443))])
    assert shared.post('/api/llm-configs', json=body('https://models.example/v1')).status_code == 200
    assert shared.post('/api/llm-configs', json=body('http://models.example/v1')).status_code == 400
    asyncio.run(backend_main._ensure_allowed_endpoint('openai', 'https://models.example/v1', user.id))


def test_an_administrator_may_use_an_internal_endpoint(shared):
    shared.sign_in(admin=True)
    response = shared.post('/api/llm-configs/validate', json=body(f'{shared.server.url}/v1'))
    assert response.status_code == 200, response.text
    assert shared.server.calls[-1]['key'] == KEY


def test_the_endpoint_of_the_server_itself_is_for_everyone(shared, monkeypatch):
    user = shared.sign_in(admin=False)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test-Server0NotARealKey')
    monkeypatch.setenv('OPENAI_CHAT_ENDPOINT', f'{shared.server.url}/v1')
    resolved = asyncio.run(backend_main._resolve_llm_config_for_request(
        user_id=user.id, use_llm=True, llm_config_id='env:openai', llm_provider=None, llm_model=None, api_key=None))
    assert resolved[3] == f'{shared.server.url}/v1'


def test_a_shared_server_follows_no_redirect_of_an_endpoint(monkeypatch):
    monkeypatch.setenv('REFCHECKER_MULTIUSER', 'true')
    for provider in ('openai', 'azure'):
        for endpoint in ('https://models.example', 'https://models.example/openai/v1'):
            assert openai_client(provider, KEY, endpoint)._client.follow_redirects is False
    seen = {}

    def get(url, **kwargs):
        seen.update(kwargs)
        raise RuntimeError('stop')
    monkeypatch.setattr('requests.get', get)
    list_available_models('openai', KEY, 'https://models.example/v1', refresh=True)
    assert seen['allow_redirects'] is False
    monkeypatch.delenv('REFCHECKER_MULTIUSER')
    assert openai_client('openai', KEY, 'http://127.0.0.1:1234/v1')._client.follow_redirects is True
