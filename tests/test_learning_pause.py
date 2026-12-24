"""„Alle anhalten“ and „Automatisch lernen“: a look going on ends without writing; after „Alle fortsetzen“ MyAI
does not look right away. Only synthetic data and an artificial model (the fixture of test_about_me)."""

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_about_me import T0, _alice, _page, _round, me  # noqa: F401
from test_assistant_credentials import database  # noqa: F401
import myai.base.database as core_database
from myai import about_me, action_log, automation_pause, mail_workflows, schedules, upkeep  # noqa: F401  (tables)
from myai.app import briefing_schedule


@pytest.fixture(autouse=True)
def planners(monkeypatch, tmp_path):
    """The pause and the planners it touches on „Alle fortsetzen“, in a database of this test only."""
    engine = create_engine(f'sqlite:///{tmp_path / "planners.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    for module in (core_database, action_log, mail_workflows, briefing_schedule):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr('myai.app.desktop_notice.notify_desktop', lambda **kwargs: None)
    yield
    engine.dispose()


def _learned():
    learned = about_me.stored('alice')['learned']
    return learned['lines'], learned['done'], learned['basis']


def test_alle_anhalten_ends_a_look_going_on_and_nothing_is_written(me):  # noqa: F811
    me.clock['now'] = T0 + 11 * 60
    before = _learned()

    def pause_while_the_model_answers():
        automation_pause.pause('alice')
        me.runner.stop('alice')  # what the route does on the event loop
        return {'lines': {'beruf': 'Lehrerin in Köln'}}

    me.answers.append(pause_while_the_model_answers)
    _round(me)
    assert len(me.seen) == 1  # the model was asked ...
    assert _learned() == before  # ... but nothing was written: lines, done and basis stay
    assert _page(me)['lines'] == []
    assert not me.runner._running and not me.runner._failed  # ended, not counted as a failure


def test_a_pause_while_the_answer_comes_in_still_writes_nothing(me):  # noqa: F811
    me.clock['now'] = T0 + 11 * 60
    before = _learned()

    def pause_only():
        automation_pause.pause('alice')  # the look is not cancelled (e.g. it was just finishing)
        return {'lines': {'beruf': 'Lehrerin in Köln'}}

    me.answers.append(pause_only)
    _round(me)
    assert len(me.seen) == 1 and _learned() == before


def test_while_paused_no_look_and_after_resuming_only_at_the_usual_pace(me):  # noqa: F811
    me.clock['now'] = T0 + 11 * 60
    automation_pause.pause('alice')
    me.answers.append({'lines': {'beruf': 'Lehrerin in Köln'}})
    # As the app runs it (server.py: paused people are left out) and without that filter: no look either way.
    asyncio.run(me.runner.round(None, lambda owner: _alice(owner) and not automation_pause.paused(owner)))
    _round(me)
    assert me.seen == []
    automation_pause.resume('alice')
    _round(me)
    assert me.seen == []  # not right away
    me.clock['now'] += upkeep.HOUR - 60
    _round(me)
    assert me.seen == []
    me.clock['now'] += 120  # the usual hour has passed
    _round(me)
    assert len(me.seen) == 1
    assert ('beruf', ('Lehrerin in Köln', 'myai')) in {
        (item['key'], (item['text'], item['by'])) for item in _page(me)['lines']
    }


def test_jetzt_aktualisieren_still_works_while_paused(me):  # noqa: F811
    me.clock['now'] = T0 + 11 * 60
    automation_pause.pause('alice')
    me.answers.append({'lines': {'beruf': 'Lehrerin in Köln'}})
    result = asyncio.run(me.runner.look(about_me.NAME, 'alice', about_me.SUBJECT, forced=True))
    assert result['model'] and result['changed'] == 1


def test_stop_ends_a_look_waiting_for_the_model_and_only_that_persons():
    written = []

    class Slow:
        name = 'langsam'

        def due(self, now, owner_exists=None):
            return []

        async def look(self, owner, subject, app, forced):
            await asyncio.Event().wait()  # the model takes its time
            written.append(owner)

    async def scenario():
        runner = upkeep.Runner()
        runner.add(Slow())
        alice = asyncio.create_task(runner.look('langsam', 'alice', 'me'))
        mine = asyncio.create_task(runner.look('langsam', 'alice', 'other', forced=True))
        await asyncio.sleep(0.05)
        runner.stop('alice')
        try:
            await alice
        except upkeep.Stopped:
            stopped = True
        else:
            stopped = False
        # „Jetzt aktualisieren“ (forced) is the person's own wish: it goes on.
        assert not mine.done()
        mine.cancel()
        return stopped, runner

    stopped, runner = asyncio.run(scenario())
    assert stopped and written == [] and not runner._failed


def test_no_request_goes_out_once_all_is_paused(me):  # noqa: F811
    automation_pause.pause('alice')

    async def ask():
        token = upkeep.by_itself.set(True)
        try:
            await upkeep.ask('alice', me.model['record'], 'Regeln', 'Material', {'x': 1})
        finally:
            upkeep.by_itself.reset(token)

    me.answers.append({'lines': {}})
    try:
        asyncio.run(ask())
    except upkeep.Stopped:
        stopped = True
    else:
        stopped = False
    assert stopped and me.seen == []  # the model was never asked
