"""Die Läufe einer Erweiterung (``myai.package_runs``) am Beispielpaket „Prüfung“: die Aufsicht von MyAI, für jeden Lauf
gleich (Freigabe, Fassung, Person, Vorhaben, ein Lauf, Abbruch, Entzug, Zeitgrenze, Zeitplan, Monatsgrenze). Nur
synthetische Daten."""

import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from myai import assistant  # noqa: F401 - first, as the server does
from myai import assistant_context, data_budget, package_job, package_runs, upkeep
from myai.app.packages import data
from myai.app.packages.extensions import ExtensionError
from myai.base import database
from myai.base.middleware import INTERNAL_TOOL_HEADER
from test_package_extensions import API, _as, client, probe, projects, world  # noqa: F401

ENTRY = (Path(__file__).parent / 'data' / 'package-pruefung' / 'entry.py').read_text(encoding='utf-8')
SLOW = ENTRY.replace(
    "    lauf.progress('pruefen', 1, 1)\n",
    "    lauf.progress('pruefen', 1, 1)\n    import package_probe\n\n    await package_probe.wait(lauf)\n",
)
MONDAY = datetime(2026, 12, 14, 8, 0).timestamp()
LAST_WEEK = '2026-12-10'
BASE = API + '/test/projects/garden/runs/pruefung'


@pytest.fixture
def run(world, probe, monkeypatch):  # noqa: F811
    clock = SimpleNamespace(now=MONDAY)
    monkeypatch.setattr(upkeep, 'clock', lambda: clock.now)
    monkeypatch.setattr(upkeep, 'turn', lambda owner: upkeep.NOW)
    monkeypatch.setattr(upkeep, '_paused', lambda owner: False)
    monkeypatch.setattr(assistant_context, 'web_enabled_for', lambda owner: True)
    monkeypatch.setattr(package_runs.kind, 'store', world.store)
    monkeypatch.setattr(package_runs, 'POLL', 0.01)
    package_runs._jobs.clear()
    state = SimpleNamespace(release=None, seen=[])

    async def wait(lauf):
        state.seen.append(lauf)
        await state.release.wait()

    probe.wait = wait
    probe.dazu = {}
    runner = upkeep.Runner()
    runner.add(package_runs.kind)

    def put(entry=ENTRY, version=1, action='install'):
        world.put(action, entry=entry, version=version)
        world.use.grant('alice', 'test', version, True)

    def set_up(zuletzt=LAST_WEEK, pages=('https://a.example/', 'https://a.example/tot'), project='garden', version=1):
        world.use.command(
            'alice', 'test', project, version, 'einrichten', {'adressen': list(pages), 'zuletzt': zuletzt}
        )

    def stored(project='garden'):
        with database.SessionLocal() as db:
            found = data.stored(db, 'alice', 'test', project)[1]
            db.commit()
        return found

    def call(step, given=None, **more):
        return package_runs.call(world.store, 'alice', 'test', 'garden', 'pruefung', step, given or {}, **more)

    async def going(task):
        """Until the slow run waits (and stays there until ``release``)."""
        while not state.seen:
            await asyncio.sleep(0.01)
            assert not task.done(), task.result()

    return SimpleNamespace(world=world, clock=clock, runner=runner, state=state, put=put, set_up=set_up, stored=stored,
                           call=call, going=going, dazu=probe.dazu)  # fmt: skip


def test_only_the_person_in_the_browser_runs_a_step_of_their_own_vorhaben(run, client):
    run.put()
    run.set_up()
    body = {'version': 1, 'input': {}}
    assert client.post(BASE + '/start', json=body).status_code == 401
    _as(client, 'alice')
    assert client.post(BASE + '/start', json=body, headers={INTERNAL_TOOL_HEADER: 'x'}).status_code == 403
    assert client.post(BASE + '/start', json={'version': 2, 'input': {}}).status_code == 409
    for foreign in ('boat', 'elsewhere', 'missing'):
        assert client.post(f'{API}/test/projects/{foreign}/runs/pruefung/start', json=body).status_code == 404
    assert client.post(BASE + '/gibtsnicht', json=body).status_code == 404
    assert client.post(BASE + '/tick', json=body).status_code == 404  # only the schedule calls it
    assert client.post(f'{API}/test/projects/garden/runs/other/start', json=body).status_code == 404
    assert client.post(f'{API}/test/runs/pruefung/start', json=body).status_code == 404
    assert client.post(BASE + '/kosten', json={'version': 1, 'input': {}}).status_code == 400
    assert client.post(BASE + '/start', json=body).json() == {'warnungen': 1, 'satz': '1 tote Links'}
    assert run.stored()['laeufe'] == 1 and run.stored()['pruefung']['zuletzt'] == '2026-12-14'
    offer = client.post(f'{API}/test/runs/pruefung/vorschlag', json={'version': 1, 'input': {'wort': 'Kurse'}})
    assert offer.json() == {'satz': 'Ein Vorschlag zu Kurse'}
    assert client.post(BASE + '/stand', json=body).json() == {'lauf': False}
    assert client.post(BASE + '/abbrechen', json=body).json() == {'abgebrochen': False}


def test_no_step_goes_without_permission_or_the_web_switch(run, client, monkeypatch):
    run.put()
    run.set_up()
    _as(client, 'alice')
    monkeypatch.setattr(assistant_context, 'web_enabled_for', lambda owner: False)
    answer = client.post(BASE + '/start', json={'version': 1, 'input': {}})
    assert (answer.status_code, answer.json()['detail']) == (409, assistant_context.WEB_DISABLED)
    monkeypatch.setattr(assistant_context, 'web_enabled_for', lambda owner: True)
    run.world.use.grant('alice', 'test', 1, False)
    assert client.post(BASE + '/start', json={'version': 1, 'input': {}}).status_code == 403
    assert client.post(BASE + '/vorschlag', json={'version': 1, 'input': {'wort': 'x'}}).status_code == 403


@pytest.mark.parametrize('how', ['abbrechen', 'disconnect', 'revoke', 'update', 'remove'])
def test_a_running_step_ends_and_stores_nothing(run, how):
    run.put(SLOW)
    run.set_up()
    gone = {'yes': False}

    async def disconnected():
        return gone['yes']

    async def scene():
        run.state.release = asyncio.Event()
        task = asyncio.ensure_future(run.call('start', version=1, disconnected=disconnected))
        await run.going(task)
        assert package_runs.stand('alice', 'test', 'garden', 'pruefung') == {
            'lauf': True, 'phase': 'pruefen', 'schritt': 1, 'von': 1,
        }  # fmt: skip
        with pytest.raises(package_job.Failed, match='gerade schon'):
            await run.call('start', version=1)
        if how == 'abbrechen':
            assert package_runs.cancel('alice', 'test', 'garden', 'pruefung') == {'abgebrochen': True}
        elif how == 'disconnect':
            gone['yes'] = True
        elif how == 'revoke':
            run.world.use.grant('alice', 'test', 1, False)
        elif how == 'update':
            run.world.put('update', entry=SLOW, version=2)
        else:
            run.world.store.change('test', 'remove')
        with pytest.raises((package_job.Failed, ExtensionError)) as stopped:
            await task
        return stopped.value

    stopped = asyncio.run(scene())
    assert stopped.status == (409 if how in ('abbrechen', 'disconnect') else 403)
    if how != 'remove':
        assert 'laeufe' not in run.stored()


def test_abbrechen_on_a_run_that_keeps_what_is_done_lets_it_finish(run):
    run.put(
        SLOW.replace("'start': {'run': start, 'alone': True}", "'start': {'run': start, 'alone': True, 'keeps': True}")
    )
    run.set_up()

    async def scene():
        run.state.release = asyncio.Event()
        task = asyncio.ensure_future(run.call('start', version=1))
        await run.going(task)
        assert package_runs.cancel('alice', 'test', 'garden', 'pruefung') == {'abgebrochen': True}
        assert run.state.seen[0].halt.is_set()
        run.state.release.set()
        return await task

    assert asyncio.run(scene())['warnungen'] == 1
    assert run.stored()['laeufe'] == 1


def test_a_run_that_takes_too_long_ends_with_its_sentence(run):
    run.put(SLOW.replace("'seconds': 60", "'seconds': 1"))
    run.set_up()

    async def scene():
        run.state.release = asyncio.Event()
        with pytest.raises(package_job.Failed, match='zu lange') as late:
            await run.call('start', version=1)
        return late.value

    assert asyncio.run(scene()).status == 504
    assert 'laeufe' not in run.stored()


def test_the_schedule_runs_once_when_due_and_the_line_under_automationen_switches_it(run, client):
    run.put()
    run.set_up()

    def round_():
        asyncio.run(run.runner.round())

    round_()
    assert run.stored()['laeufe'] == 1
    round_()
    assert run.stored()['laeufe'] == 1  # done this week
    _as(client, 'alice')
    (line,) = client.get(API + '/runs').json()['items']
    assert line == {
        'package': 'test', 'run': 'pruefung', 'project': 'garden', 'name': 'garden', 'version': 1, 'an': True,
        'rhythmus': 'woche', 'zuletzt': '2026-12-14', 'grund': '', 'title': 'Prüfung',
        'how': 'prüft {rhythmus}, ob eine der Adressen nicht mehr geht.', 'page': 'Stand', 'done': 'geprüft', 'rhythmen': ['tag', 'woche'], 'schalten': True,
        'bezahlt': False,
    }  # fmt: skip
    off = client.post(BASE + '/schalten', json={'version': 1, 'input': {'an': False, 'rhythmus': 'woche'}})
    assert off.json() == {'an': False, 'rhythmus': 'woche'}
    assert client.get(API + '/runs').json()['items'][0]['an'] is False  # it may be switched on from there
    run.clock.now += 8 * 86_400
    round_()
    assert run.stored()['laeufe'] == 1


def test_the_schedule_follows_installing_updating_and_removing(run):
    run.put()
    run.set_up()
    assert package_runs.kind.due(MONDAY) == [('alice', ('test', 'pruefung', 'garden'))]
    run.world.put('update', entry=ENTRY, version=2)  # a new version needs the permission again
    assert package_runs.kind.due(MONDAY) == []
    run.world.use.grant('alice', 'test', 2, True)
    assert package_runs.kind.due(MONDAY) == [('alice', ('test', 'pruefung', 'garden'))]
    run.world.store.change('test', 'remove')
    assert package_runs.kind.due(MONDAY) == [] and package_runs.kind.lines('alice') == []


def test_the_monthly_limit_stops_a_run_in_a_sentence(run, client):
    run.put()
    _as(client, 'alice')
    step = lambda amount: client.post(BASE + '/kosten', json={'version': 1, 'input': {'betrag': amount}})  # noqa: E731
    assert step(10).status_code == 409  # no limit set yet: nothing goes out
    data_budget.set_limit('alice', 'pruefdienst', 1_000_000)
    assert step(10).json() == {'ok': True}
    assert step(2_000_000).status_code == 409 and 'Monats' in step(2_000_000).json()['detail']


def _slow_with(flags):
    return SLOW.replace("'start': {'run': start, 'alone': True}", "'start': {'run': start, 'alone': True, %s}" % flags)


def test_a_run_that_stays_goes_on_when_the_page_is_closed_and_still_ends_with_the_permission(run):
    run.put(_slow_with("'stays': True"))
    run.set_up()

    async def gone():
        return True

    async def scene(end):
        run.state.release = asyncio.Event()
        run.state.seen.clear()
        task = asyncio.ensure_future(run.call('start', version=1, disconnected=gone))
        await run.going(task)
        await asyncio.sleep(0.1)
        assert not task.done()
        end()
        return await task

    assert asyncio.run(scene(lambda: run.state.release.set()))['warnungen'] == 1
    with pytest.raises(ExtensionError):
        asyncio.run(scene(lambda: run.world.use.grant('alice', 'test', 1, False)))


@pytest.mark.parametrize('lasting', [False, True])
def test_a_look_that_fails_does_not_end_the_supervision(run, monkeypatch, lasting):
    run.put(SLOW)
    run.set_up()
    monkeypatch.setattr(package_job, 'UNCHECKED_AFTER', 3)
    looks = []

    def check(owner, package_id, ticket):
        looks.append(1)
        if lasting or len(looks) == 2:
            raise RuntimeError('synthetic: busy')
        return 'Der Zugriff wurde entzogen.' if len(looks) == 5 else None

    monkeypatch.setattr(run.world.use, 'check_still', check)

    async def scene():
        run.state.release = asyncio.Event()
        with pytest.raises(ExtensionError) as ended:
            await run.call('start', version=1)
        return str(ended.value)

    assert asyncio.run(scene()) == (package_job.UNCHECKED if lasting else 'Der Zugriff wurde entzogen.')
    assert len(looks) == (3 if lasting else 5)


def test_runs_in_one_place_keep_their_own_way_to_end():
    """A second start in the same place is turned away and changes nothing about the run going on."""

    async def scene():
        place, key = {}, ('alice', 'test', 'garden')
        first = package_job.Job(place, seconds=60, again='', late='', keeps=True, poll=0.01)
        second = package_job.Job(place, seconds=60, again='Läuft schon.', late='', cancelled='Weg.', poll=0.01)
        release = asyncio.Event()

        async def work(state):
            await release.wait()
            return state.halt.is_set()

        task = asyncio.ensure_future(first.run(key, work, still=lambda: None))
        await asyncio.sleep(0.05)
        with pytest.raises(package_job.Failed, match='Läuft schon'):
            await second.run(key, work, still=lambda: None)
        place[key].cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        release.set()
        assert await task is True and place == {}

    asyncio.run(scene())


def test_a_run_saves_why_it_ended_and_a_second_end_does_not_interrupt_that():
    async def scene():
        place, key, saved = {}, ('alice', 'test', 'garden'), []

        async def work(state):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                state.cancel()
                await asyncio.sleep(0.05)
                saved.append(state.ended)
                raise

        job = package_job.Job(place, seconds=0.05, again='', late='Zu lange.', poll=0.01)
        with pytest.raises(package_job.Failed, match='Zu lange') as late:
            await job.run(key, work, still=lambda: None)
        return late.value.status, saved

    assert asyncio.run(scene()) == (504, ['Zu lange.'])


def test_what_costs_money_runs_by_itself_only_with_the_yes_of_this_device(run):
    run.put(
        ENTRY.replace("'switch': True,", "'switch': True, 'paid': True,").replace(
            "'zuletzt': eingabe.get('zuletzt')}", "'zuletzt': eingabe.get('zuletzt'), **DAZU}"
        ).replace('\n\ndef einrichten', '\nimport package_probe\n\nDAZU = package_probe.dazu\n\n\ndef einrichten', 1)
    )  # fmt: skip
    dazu = run.dazu
    due = [('alice', ('test', 'pruefung', 'garden'))]
    run.set_up()
    assert package_runs.kind.due(MONDAY) == []  # no yes at all
    dazu['z'] = {'g': ''}
    run.set_up()
    assert package_runs.kind.due(MONDAY) == []
    dazu['z'] = {'g': 'x' * 32}  # the yes of another device
    run.set_up()
    assert package_runs.kind.due(MONDAY) == []
    subject = package_runs.standing_subject('test', 'pruefung', 'garden')
    dazu['z'] = {'g': data_budget.allow_standing('alice', subject)}
    run.set_up()
    assert package_runs.kind.due(MONDAY) == due


def test_a_value_the_schedule_does_not_understand_never_breaks_the_list(run):
    run.put(
        ENTRY.replace("daten.set('pruefung', {'an': True,", "daten.set('pruefung', 'kaputt' if True else {'an': True,")
    )
    run.set_up()
    (line,) = package_runs.kind.lines('alice')
    assert (line['an'], line['grund']) == (False, '') and package_runs.kind.due(MONDAY) == []
