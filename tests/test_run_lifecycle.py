import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from myai import run_lifecycle as lifecycle


def test_completion_duplicate_and_owner_isolation():
    async def run():
        async with lifecycle.manage_run('alice', 's') as first:
            with pytest.raises(HTTPException) as exc:
                async with lifecycle.manage_run('alice', 's'):
                    pass
            assert exc.value.status_code == 409
            async with lifecycle.manage_run('bob', 's') as second:
                assert first is not second
                assert not await lifecycle.cancel_run('eve', 's', first.token)
            assert second.finished.is_set()
        assert first.finished.is_set()
        assert not await lifecycle.cancel_run('alice', 's', first.token)
        assert not lifecycle._active

    asyncio.run(run())


def test_stop_cancels_only_owner_and_cleans_up():
    async def run():
        entered = asyncio.Event()
        handles = []

        async def worker():
            async with lifecycle.manage_run('alice', 's') as handle:
                handles.append(handle)
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(worker())
        await entered.wait()
        assert not await lifecycle.cancel_run('bob', 's', handles[0].token)
        assert not task.done()
        assert await lifecycle.cancel_run('alice', 's', handles[0].token)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert handles[0].reason == 'stopped'
        assert handles[0].finished.is_set()
        assert not lifecycle._active

    asyncio.run(run())


def test_timeout_cancels_and_drains_watchdog(monkeypatch):
    monkeypatch.setattr(lifecycle, 'IDLE_SECONDS', 0.01)

    async def run():
        handles = []

        async def worker():
            async with lifecycle.manage_run('alice', 's') as handle:
                handles.append(handle)
                await asyncio.Event().wait()

        task = asyncio.create_task(worker())
        with pytest.raises(asyncio.CancelledError):
            await task
        assert handles[0].reason == 'timeout'
        assert handles[0].finished.is_set()
        assert not lifecycle._active
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    asyncio.run(run())


def test_external_disconnect_propagates_and_cleans_up():
    async def run():
        entered = asyncio.Event()
        handles = []

        async def worker():
            async with lifecycle.manage_run('alice', 's') as handle:
                handles.append(handle)
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(worker())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert handles[0].reason is None
        assert handles[0].finished.is_set()
        assert not lifecycle._active

    asyncio.run(run())


def test_old_token_cannot_cancel_later_run():
    async def run():
        async with lifecycle.manage_run('alice', 's') as old:
            token = old.token
        started = asyncio.Event()
        handles = []

        async def worker():
            async with lifecycle.manage_run('alice', 's') as current:
                handles.append(current)
                started.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(worker())
        await started.wait()
        assert token != handles[0].token
        assert not await lifecycle.cancel_run('alice', 's', token)
        assert not await lifecycle.cancel_run('alice', 's', 'ä')
        assert not task.done()
        assert await lifecycle.cancel_run('alice', 's', handles[0].token)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not lifecycle._active

    asyncio.run(run())


def test_parent_user_activity_extends_child_beyond_its_start_time(monkeypatch):
    monkeypatch.setattr(lifecycle, 'IDLE_SECONDS', 0.12)

    async def run():
        entered = asyncio.Event()

        async def worker():
            async with lifecycle.manage_run('alice', 'child', activity_session_id='parent'):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(worker())
        await entered.wait()
        await asyncio.sleep(0.07)
        lifecycle.touch_conversation('alice', 'parent')
        await asyncio.sleep(0.07)
        assert not task.done(), 'A live conversation must extend work beyond 900s from run start'
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not lifecycle._active and not lifecycle._activity

    asyncio.run(run())
