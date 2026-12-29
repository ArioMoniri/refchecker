"""Stopping a check keeps every result that was on the screen, not only the last stored group of three."""

import asyncio

import pytest

from backend import main as backend_main
from backend.database import Database


@pytest.mark.parametrize('counted', [True, False])
@pytest.mark.parametrize('shown', [1, 2, 3, 6])
def test_results_shown_before_stopping_are_stored(monkeypatch, tmp_path, shown, counted):
    """*counted* is false when the stop comes between a result and the counts that follow it."""
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path))
    db = Database(str(tmp_path / 'stop.db'))
    monkeypatch.setattr(backend_main, 'db', db)
    reached = asyncio.Event()

    class Checker:
        def __init__(self, progress_callback=None, **_kwargs):
            self.tell = progress_callback

        async def check_paper(self, *_args):
            for index in range(1, shown + 1):
                await self.tell('reference_result', {'index': index, 'title': f'Example study {index}', 'status': 'verified'})
                if index == shown and not counted:
                    break
                await self.tell('summary_update', {'total_refs': 9, 'refs_verified': index})
            reached.set()
            await asyncio.sleep(60)
    monkeypatch.setattr(backend_main, 'ProgressRefChecker', Checker)

    async def go():
        await db.init_db()
        check_id = await db.create_pending_check(paper_title='A paper', paper_source='x', source_type='text')
        backend_main.manager.active_connections['s-stop'] = set()
        try:
            task = asyncio.create_task(backend_main.run_check(
                's-stop', check_id, 'x', 'text', None, None, None, None, False, asyncio.Event(), None))
            await asyncio.wait_for(reached.wait(), 20)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            backend_main.manager.active_connections.pop('s-stop', None)
        return await db.get_check_by_id(check_id)
    check = asyncio.run(go())
    assert check['status'] == 'cancelled'
    assert asyncio.run(db.get_history())[0]['refs_verified'] == shown
    assert [row['title'] for row in check['results']] == [f'Example study {n}' for n in range(1, shown + 1)]
