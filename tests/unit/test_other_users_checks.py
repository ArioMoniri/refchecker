"""With real sign-in cookies: one user can neither follow nor stop another user's check."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import auth, database, main as backend_main
from backend.database import Database


class Task:
    cancelled = False

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv('REFCHECKER_MULTIUSER', 'true')
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(auth, 'MULTIUSER_MODE', True)
    monkeypatch.setattr(auth, 'GITHUB_CLIENT_ID', 'id')
    monkeypatch.setattr(auth, 'GITHUB_CLIENT_SECRET', 'secret')
    db = Database(str(tmp_path / 'users.db'))
    asyncio.run(db.init_db())
    monkeypatch.setattr(database, 'db', db)
    monkeypatch.setattr(backend_main, 'db', db)

    def sign_in(name):
        user_id = asyncio.run(db.create_or_update_user('github', name, f'{name}@example.com', name, None))
        client = TestClient(backend_main.app)
        client.cookies.set(auth.COOKIE_NAME, auth.create_access_token(user_id, f'{name}@example.com', name))
        client.user_id = user_id
        return client
    sign_in('first')            # the first account is the administrator
    owner, other = sign_in('owner'), sign_in('other')
    owner.check_id = asyncio.run(db.create_pending_check(
        paper_title='A paper', paper_source='x', source_type='text', user_id=owner.user_id, batch_id='b1', batch_label='B'))
    task, event = Task(), asyncio.Event()
    backend_main.active_checks['s1'] = {'task': task, 'cancel_event': event, 'check_id': owner.check_id, 'batch_id': 'b1',
                                        'user_id': owner.user_id}
    yield owner, other, task, event
    backend_main.active_checks.pop('s1', None)


def closed(client, path):
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(path) as socket:
            socket.receive_text()
    return refused.value.code


def test_only_the_owner_follows_a_check(server):
    owner, other, _task, _event = server
    asyncio.run(backend_main.manager.send_message('s1', 'reference_result', {'title': 'An unpublished reference'}))
    assert closed(other, '/api/ws/s1') == 4001
    assert closed(TestClient(backend_main.app), '/api/ws/s1') == 4001
    forged = TestClient(backend_main.app)
    forged.cookies.set(auth.COOKIE_NAME, 'not.a.token')
    assert closed(forged, '/api/ws/s1') == 4001
    assert closed(other, '/api/ws/no-such-session') == 4003
    # What came before the owner connected is still there: nobody else took it.
    with owner.websocket_connect('/api/ws/s1') as socket:
        assert socket.receive_json()['title'] == 'An unpublished reference'


def test_only_members_enter_a_presence_room(server):
    owner, other, _task, _event = server
    for room in ('batch-b1', f'check-{owner.check_id}', 'batch-', 'anything'):
        assert closed(other, f'/api/ws/presence/{room}') == 4003
    assert closed(TestClient(backend_main.app), '/api/ws/presence/batch-b1') == 4001
    with owner.websocket_connect('/api/ws/presence/batch-b1') as socket:
        assert [user['name'] for user in socket.receive_json()['users']] == ['owner']


def test_only_the_owner_stops_a_check(server):
    owner, other, task, event = server
    path = f'/api/history/{owner.check_id}'
    for method, url in (('post', '/api/cancel/s1'), ('post', '/api/cancel/batch/b1'), ('delete', '/api/batch/b1'), ('delete', path),
                        ('get', path), ('post', f'/api/recheck/{owner.check_id}'), ('post', '/api/recheck/batch/b1')):
        assert getattr(other, method)(url).status_code == 404, url
    assert TestClient(backend_main.app).post('/api/cancel/s1').status_code == 401
    assert not task.cancelled and not event.is_set() and owner.get(path).status_code == 200
    assert owner.post('/api/cancel/s1').status_code == 200
    assert task.cancelled and event.is_set()
