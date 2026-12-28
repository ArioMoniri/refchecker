"""The library of seen references is shared by every account, so it holds nothing of a manuscript."""

import asyncio
import json
import sqlite3

import pytest

from backend.database import Database

SECRET = 'We are the first to show the unpublished effect [3].'
CITED = {'title': 'An Example Study of Examples', 'authors': ['J Doe'], 'year': 2020, 'venue': 'J Example Stud',
         'doi': '10.5555/example.1', 'raw_text': 'Doe J. An Example Study of Examples. J Example Stud. 2020.'}
CONTEXT = {'citation_contexts': [{'sentence': SECRET}], 'citation_context': SECRET, 'citation_count': 4}


@pytest.fixture
def library(tmp_path):
    database = Database(str(tmp_path / 'library.db'))
    asyncio.run(database.init_db())
    return database


def test_sentences_of_a_manuscript_are_not_stored(library, tmp_path):
    result = {**CITED, **CONTEXT, 'status': 'verified', 'original_reference': {**CITED, **CONTEXT}}
    assert asyncio.run(library.upsert_verified_reference(result, check_id=1))
    with sqlite3.connect(tmp_path / 'library.db') as connection:
        stored = connection.execute('SELECT result_json FROM verified_reference_identity').fetchone()[0]
    assert SECRET not in stored
    assert result['citation_context'] == SECRET, 'the check keeps its own'


@pytest.mark.parametrize('lookup', ['lookup_verified_reference', 'find_verified_by_fuzzy'])
def test_sentences_stored_by_an_earlier_version_are_not_handed_out(library, tmp_path, lookup):
    result = {**CITED, 'status': 'verified', 'original_reference': dict(CITED)}
    asyncio.run(library.upsert_verified_reference(result, check_id=1))
    old = json.dumps({**result, **CONTEXT, 'original_reference': {**CITED, **CONTEXT}})
    with sqlite3.connect(tmp_path / 'library.db') as connection:
        connection.execute('UPDATE verified_reference_identity SET result_json = ?, authors = ?', (old, 'J Doe'))
    found = asyncio.run(getattr(library, lookup)(dict(CITED)))
    assert found and found['result']['title'] == CITED['title']
    assert SECRET not in json.dumps(found['result'])
