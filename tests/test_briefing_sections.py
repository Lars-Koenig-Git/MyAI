"""Assistants review no. 7: the briefing names open answers, awaited replies and overlapping appointments."""

from datetime import date, datetime, timedelta, timezone
import uuid

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai.base.database import CalendarCal, CalendarEvent, EmailAccount  # noqa: E402
from myai import briefing, run_states, schedule_runs, schedules  # noqa: E402
from myai.schedule_runs import ScheduleRun  # noqa: E402
from myai.schedules import Schedule  # noqa: E402
from myai.engine.user_time import resolve_user_timezone  # noqa: E402

BERLIN = resolve_user_timezone('Europe/Berlin')
NOW = datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)  # 07:00 in Berlin
TODAY = date(2026, 12, 3)
MAILBOX = 'mail-' + 'a' * 64


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "briefing.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    monkeypatch.setattr(briefing, 'SessionLocal', sessions)
    with sessions() as db:
        db.add_all([CalendarCal(id='a', owner='alice', name='Alice'), CalendarCal(id='b', owner='bob', name='Bob')])
        db.commit()
    yield sessions
    engine.dispose()


def build(**kwargs):
    return briefing.build_briefing('alice', TODAY, 'Europe/Berlin', BERLIN, now=NOW, **kwargs)


def event(db, uid, day, start, end, summary, calendar='a', all_day=False):
    """A local (naive) appointment on a day; times are Berlin wall times."""
    db.add(
        CalendarEvent(
            uid=uid,
            calendar_id=calendar,
            summary=summary,
            dtstart=datetime.combine(day, datetime.strptime(start, '%H:%M').time()),
            dtend=datetime.combine(day, datetime.strptime(end, '%H:%M').time()),
            all_day=all_day,
        )
    )


def test_overlapping_appointments_today_and_tomorrow(database):
    tomorrow = TODAY + timedelta(days=1)
    with database() as db:
        event(db, 'a', TODAY, '10:00', '11:00', 'Zahnarzt')
        event(db, 'b', TODAY, '10:30', '11:30', 'Telefonat Bank')
        event(db, 'c', TODAY, '11:30', '12:00', 'Direkt danach')
        event(db, 'd', tomorrow, '09:00', '10:00', 'Elternabend')
        event(db, 'e', tomorrow, '09:30', '09:45', 'Paket abholen')
        event(db, 'f', TODAY, '00:00', '00:00', 'Ganztägig', all_day=True)
        event(db, 'g', TODAY, '10:15', '10:45', 'Fremder Termin', calendar='b')
        db.commit()
    result = build()
    lines = result['text'].split('\n')
    start = lines.index('Termine, die sich überschneiden:')
    assert lines[start + 1 : start + 3] == [
        '- Heute von 10:00 bis 11:00 „Zahnarzt“ und von 10:30 bis 11:30 „Telefonat Bank“',
        '- Morgen von 09:00 bis 10:00 „Elternabend“ und von 09:30 bis 09:45 „Paket abholen“',
    ]
    assert 'Direkt danach“ und' not in result['text'] and 'Fremder Termin' not in result['text']
    assert [item['day'] for item in result['overlaps']] == ['2026-12-03', '2026-12-04']


def test_no_overlap_no_section_and_no_mailbox_no_mail_section(database):
    with database() as db:
        event(db, 'a', TODAY, '10:00', '11:00', 'Zahnarzt')
        db.commit()
    result = build()
    assert 'überschneiden' not in result['text'] and 'Darauf solltest du antworten' not in result['text']
    assert result['replies'] == {'state': 'none', 'items': [], 'failed': 0}
    assert result['text'].startswith(
        'Guten Morgen! Dein Überblick für den 03.12.2026:\nTermine:\n- 10:00 Uhr – Zahnarzt\n'
    )


def mailbox(database, monkeypatch, rows=None, error=None):
    with database() as db:
        db.add(EmailAccount(id=MAILBOX, owner='alice', name='Privat', enabled=True))
        db.commit()
    read = []

    async def page(owner, account_id, filters, limit, continuation=None):
        read.append((owner, account_id, filters.folder, filters.unread, filters.start))
        if error:
            raise error
        return rows or [], None

    monkeypatch.setattr('myai.mail_accounts.message_page', page)
    return read


def test_mails_to_answer_only_while_reading_is_allowed(database, monkeypatch):
    rows = [
        {'id': '1', 'from': 'Anna Beispiel <anna@example.org>', 'subject': 'Angebot für Januar',
         'received': '2026-12-02T15:00:00+00:00', 'unread': True},
        {'id': '2', 'from': 'Shop <no-reply@shop.example>', 'subject': 'Ihre Bestellung',
         'received': '2026-12-03T05:00:00+00:00', 'unread': True},
        {'id': '3', 'from': 'news@example.org', 'subject': '', 'received': '2026-12-03T05:30:00+00:00', 'unread': True},
    ]  # fmt: skip
    read = mailbox(database, monkeypatch, rows)
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: True)
    text = build()['text']
    lines = text.split('\n')
    start = lines.index('Darauf solltest du antworten (ungelesene Mails der letzten 3 Tage):')
    assert lines[start + 1 : start + 3] == ['- news@example.org: „(ohne Betreff)“, heute',
                                            '- Anna Beispiel: „Angebot für Januar“, gestern']  # fmt: skip
    assert 'Bestellung' not in text  # automatic senders do not wait for an answer
    [(owner, account, folder, unread, since)] = read
    assert (owner, account, folder, unread) == ('alice', MAILBOX, 'inbox', True) and since == NOW - timedelta(days=3)

    # U5 E: with "Lesen" off the section says why it is missing, and nothing is read.
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: False)
    result = build()
    assert (
        'Darauf solltest du antworten (ungelesene Mails der letzten 3 Tage):\n- Entfällt: MyAI darf deine Mails nicht '
        'lesen. Einschalten im Mailbereich unter ⋯ → „Was darf MyAI?“.' in result['text']
    )
    assert result['replies'] == {'state': 'off', 'items': [], 'failed': 0} and len(read) == 1


def test_a_mailbox_that_does_not_answer_is_named(database, monkeypatch):
    mailbox(database, monkeypatch, error=OSError('kaputt'))
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: True)
    assert '- Das Postfach ließ sich gerade nicht prüfen.' in build()['text']


def ended(database, schedule_id, outcome):
    """A finished run of the follow-up's current revision, as the run itself records how it ended."""
    with database() as db:
        revision = db.get(schedule_runs.ScheduleVersion, schedule_id).revision
        db.add(
            ScheduleRun(
                id=str(uuid.uuid4()),
                schedule_id=schedule_id,
                owner='alice',
                revision=revision,
                trigger='due',
                state=run_states.SUCCEEDED,
                outcome=outcome,
                created_at=datetime(2026, 12, 2, 8, 0),
            )
        )
        db.commit()


def test_a_missing_answer_is_read_from_the_typed_outcome_not_from_the_sentence(database, monkeypatch):
    monkeypatch.setattr(schedules, '_now', lambda: NOW)
    plan = {'kind': 'reply_check', 'title': 'Anna', 'sender': 'anna@example.org', 'date': '2026-12-04', 'time': '09:00'}
    sentences = {
        'a@example.org': (run_states.NO_REPLY, 'Etwas ganz anderes.'),
        'b@example.org': (run_states.UNCHECKED, 'Von b kam seit 03.12. keine Antwort.'),
        'c@example.org': (run_states.MAIL_FOUND, 'Eine andere Mail, aber keine Antwort.'),
    }
    for sender, (outcome, sentence) in sentences.items():
        item, _ = schedules.create('alice', schedules.definition({**plan, 'sender': sender}, 'Europe/Berlin'))
        with database() as db:
            row = db.get(Schedule, item['id'])
            row.active, row.next_run = False, None
            row.last_run, row.last_result = datetime(2026, 12, 2, 8, 0), sentence
            db.commit()
        ended(database, item['id'], outcome)
    missing = {item['sender'] for item in briefing.waiting_for('alice', NOW, BERLIN) if item['missing']}
    assert missing == {'a@example.org'}


def test_replies_still_awaited_come_from_follow_ups(database, monkeypatch):
    monkeypatch.setattr(schedules, '_now', lambda: NOW)
    plan = {'kind': 'reply_check', 'title': 'Anna', 'sender': 'anna@example.org', 'date': '2026-12-05', 'time': '09:00'}
    schedules.create('alice', schedules.definition(plan, 'Europe/Berlin'))
    schedules.create('bob', schedules.definition({**plan, 'sender': 'geheim@example.org'}, 'Europe/Berlin'))
    late = schedules.definition({**plan, 'sender': 'bank@example.org', 'date': '2026-12-04'}, 'Europe/Berlin')
    item, _ = schedules.create('alice', late)
    with database() as db:
        row = db.get(Schedule, item['id'])
        row.active, row.next_run = False, None
        row.last_run = datetime(2026, 12, 2, 8, 0)
        row.last_result = 'Nachfassen „Anna“: Von bank@example.org kam seit 03.12. keine Antwort.'
        db.commit()
    ended(database, item['id'], run_states.NO_REPLY)
    text = build()['text']
    lines = text.split('\n')
    start = lines.index('Darauf wartest du noch:')
    assert lines[start + 1 : start + 3] == [
        '- Antwort von anna@example.org seit dem 03.12., Prüfung übermorgen um 09:00',
        '- Keine Antwort von bank@example.org, geprüft am 02.12.',
    ]
    assert 'geheim@' not in text
    # Without follow-ups the section is not there at all.
    with database() as db:
        db.query(Schedule).delete()
        db.commit()
    assert 'Darauf wartest du noch' not in build()['text']


def test_the_evening_briefing_is_about_tomorrow(database):
    assert build(evening_before=True)['text'].startswith('Guten Abend! Dein Überblick für morgen, den 03.12.2026:')
    assert briefing.evening('17:00') and briefing.evening('21:30') and not briefing.evening('08:00')


def test_one_mailbox_that_fails_is_named_instead_of_nothing_open(database, monkeypatch):
    # With two mailboxes and one failing, "Nichts offen" would be wrong.
    with database() as db:
        db.add(EmailAccount(id='mail-' + 'b' * 64, owner='alice', name='Arbeit', enabled=True))
        db.commit()
    mailbox(database, monkeypatch)
    page = __import__('myai.mail_accounts', fromlist=['message_page']).message_page

    async def one_fails(owner, account_id, filters, limit, continuation=None):
        if account_id == MAILBOX:
            raise OSError('kaputt')
        return await page(owner, account_id, filters, limit)

    monkeypatch.setattr('myai.mail_accounts.message_page', one_fails)
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: True)
    result = build()
    assert '- Ein Postfach ließ sich gerade nicht prüfen.' in result['text'] and 'Nichts offen' not in result['text']
    assert result['replies']['failed'] == 1


def test_mail_is_read_on_the_servers_loop(database, monkeypatch):
    """The mailbox token locks belong to one event loop; a worker thread uses the server's."""
    import asyncio
    import threading

    loops = []

    async def page(owner, account_id, filters, limit, continuation=None):
        loops.append(asyncio.get_running_loop())
        return [], None

    mailbox(database, monkeypatch)
    monkeypatch.setattr('myai.mail_accounts.message_page', page)
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: True)
    server = asyncio.new_event_loop()
    thread = threading.Thread(target=server.run_forever, daemon=True)
    thread.start()
    try:
        briefing.use_loop(server)
        build()
        assert loops == [server]
    finally:
        briefing.use_loop(None)
        server.call_soon_threadsafe(server.stop)
        thread.join()
        server.close()


def test_switching_reading_off_forgets_the_prepared_mails(monkeypatch):
    from myai import permission_ask

    forgotten = []
    monkeypatch.setattr('myai.app.briefing_schedule.forget_mail', forgotten.append)
    monkeypatch.setattr('myai.api.prefs_routes._update_for_user', lambda owner, change, **kwargs: change({}))
    permission_ask.save_right('alice', 'myai_allow_mail', True)
    permission_ask.save_right('alice', 'myai_allow_mail', 'read')
    assert forgotten == []
    permission_ask.save_right('alice', 'myai_allow_mail', False)
    assert forgotten == ['alice']


def test_a_failing_briefing_cleanup_does_not_undo_saving_the_right(monkeypatch):
    from myai import permission_ask

    def broken(owner):
        raise RuntimeError('Datenbank gesperrt')

    saved = []
    monkeypatch.setattr('myai.app.briefing_schedule.forget_mail', broken)
    monkeypatch.setattr(
        'myai.api.prefs_routes._update_for_user', lambda owner, change, **kwargs: saved.append(change({}))
    )
    permission_ask.save_right('alice', 'myai_allow_mail', False)
    assert len(saved) == 1
