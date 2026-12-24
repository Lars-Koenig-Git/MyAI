import asyncio

import pytest

from myai.app.backup_gate import BackupBusy, BackupGate, BackupGateMiddleware
import myai.app.backup_gate as module


def test_exclusive_access_never_overlaps_existing_requests():
    gate = BackupGate()

    async def scenario():
        with gate.request():
            with gate.request():
                with pytest.raises(BackupBusy):
                    async with gate.exclusive(grace_seconds=0):
                        pytest.fail('snapshot overlapped readers')
        async with gate.exclusive():
            with pytest.raises(BackupBusy):
                with gate.request():
                    pytest.fail('new request entered a snapshot')
        with pytest.raises(ValueError):
            async with gate.exclusive():
                raise ValueError()
        with gate.request():
            pass

    asyncio.run(scenario())


def test_streaming_lease_lasts_until_response_body_finishes(monkeypatch):
    gate = BackupGate()
    monkeypatch.setattr(module, 'gate', gate)

    async def scenario():
        streaming, finish = asyncio.Event(), asyncio.Event()

        async def app(scope, receive, send):
            streaming.set()
            await finish.wait()

        middleware = BackupGateMiddleware(app)
        task = asyncio.create_task(middleware({'type': 'http', 'path': '/api/myai/assistant/chat'}, None, None))
        await streaming.wait()
        with pytest.raises(BackupBusy):
            async with gate.exclusive(grace_seconds=0):
                pass
        asyncio.get_running_loop().call_later(0.025, finish.set)
        async with gate.exclusive():
            assert task.done()

    asyncio.run(scenario())
