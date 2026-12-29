"""A check stored by version 3.4.20 (the fixture was written with that version's code) opens and exports."""

import asyncio
import io
import json
import re
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import main as backend_main
from backend.database import Database

OLD = json.loads((Path(__file__).parent.parent / 'fixtures' / 'check_3_4_20.json').read_text(encoding='utf-8'))


@pytest.fixture
def upgraded(monkeypatch, tmp_path):
    for name in ('REFCHECKER_MULTIUSER', 'REFCHECKER_CACHE_DIR'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path))
    path = tmp_path / 'old.db'
    row = OLD['check_history']
    with sqlite3.connect(path) as connection:
        connection.execute(OLD['schema'])
        connection.execute(f"INSERT INTO check_history ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    db = Database(str(path))
    asyncio.run(db.init_db())
    monkeypatch.setattr(backend_main, 'db', db)
    local = backend_main.UserInfo(id=0, name='Local User', provider='local', is_admin=True)
    backend_main.app.dependency_overrides[backend_main.require_user] = lambda: local
    yield TestClient(backend_main.app)
    backend_main.app.dependency_overrides.clear()


def text_of(fmt, response):
    if fmt == 'pdf':
        pymupdf = pytest.importorskip('pymupdf')
        with pymupdf.open(stream=response.content, filetype='pdf') as document:
            return ' '.join(' '.join(page.get_text().split()) for page in document)
    if fmt == 'docx':
        with zipfile.ZipFile(io.BytesIO(response.content)) as package:
            return re.sub(r'<[^>]+>', '', package.read('word/document.xml').decode('utf-8'))
    return response.text


@pytest.mark.parametrize('corrections', ['false', 'true'])
@pytest.mark.parametrize('fmt', ['html', 'md', 'pdf', 'docx'])
@pytest.mark.parametrize('what', ['1', 'batch/example-batch'])
def test_every_report_format_is_complete(upgraded, what, fmt, corrections):
    response = upgraded.get(f'/api/export/{what}/file', params={'fmt': fmt, 'corrections': corrections})
    assert response.status_code == 200, response.text
    text = text_of(fmt, response)
    for expected in (OLD['check_history']['paper_title'], *(f'Example study number {n}' for n in range(1, 7)),
                     '2018', 'J Other Stud', 'No trace of this work was found'):
        assert expected in text, expected
    assert 'None' not in re.findall(r'\bNone\b', text)


def test_the_page_opens_it(upgraded):
    check = upgraded.get('/api/history/1').json()
    assert [r['status'] for r in check['results']] == ['verified', 'error', 'warning', 'suggestion', 'unverified', 'hallucination']
    assert upgraded.get('/api/export/1/html').status_code == 200
    assert upgraded.get('/api/check/1/health').json()['stats']['total'] == 6
