"""Erinnerungen auf dem Handy (O1): the app's own alarms ring while MyAI is closed, after a restart and on time."""

from pathlib import Path
import re

from test_phone_notices_shell import _method

ROOT = Path(__file__).resolve().parents[2]
ANDROID = ROOT / 'platforms/android'
ALARMS = (ANDROID / 'ReminderAlarms.java').read_text()
RECEIVER = (ANDROID / 'ReminderReceiver.java').read_text()
SHELL = (ANDROID / 'HostWebView.java').read_text()
NOTICES = (ANDROID / 'AutomationNotices.java').read_text()
PACKAGER = (ROOT / 'tools/android/package_app.py').read_text()


def test_alarms_come_back_after_a_restart_and_an_update_and_follow_a_new_time_zone():
    receiver = PACKAGER[PACKAGER.index('<receiver android:name="org.kivy.android.ReminderReceiver"') :]
    receiver = receiver[: receiver.index('</receiver>')]
    assert 'android:exported="false"' in receiver
    assert re.findall(r'action android:name="([^"]+)"', receiver) == [
        'android.intent.action.BOOT_COMPLETED',
        'android.intent.action.MY_PACKAGE_REPLACED',
        'android.intent.action.TIMEZONE_CHANGED',
    ]
    assert "'--permission=RECEIVE_BOOT_COMPLETED'" in PACKAGER
    restart = RECEIVER[RECEIVER.index('ACTION_BOOT_COMPLETED') :][:400]
    assert (
        'ACTION_MY_PACKAGE_REPLACED' in restart
        and 'ReminderAlarms.schedule(c, candidate, ReminderAlarms.list(c, candidate))' in restart
    )
    # Another time zone: floating times move to the same clock time; nothing is switched off.
    assert 'Intent.ACTION_TIMEZONE_CHANGED.equals(action)) { ReminderAlarms.rezone(c); return; }' in RECEIVER
    assert '.clear(' not in RECEIVER and 'ACTION_TIME_CHANGED' not in RECEIVER
    rezone = _method(ALARMS, 'static synchronized void rezone(')
    assert 'LocalDateTime.parse(wall).atZone(zone)' in rezone and 'wall.isEmpty()' in rezone
    assert rezone.index('manager.cancel(') < rezone.index('item.put("at", at)')
    assert 'schedule(c, Kind.CALENDAR, moved)' in rezone


def test_missed_reminders_ring_up_to_half_an_hour_late_as_on_the_pc():
    assert 'static final long GRACE = 30L * 60 * 1000;' in ALARMS
    assert '3600000L' not in ALARMS and '3600000L' not in SHELL and '60 * 60 * 1000L' not in RECEIVER
    assert 'age > ReminderAlarms.GRACE' in RECEIVER
    assert 'at <= now - GRACE' in _method(ALARMS, 'static synchronized void schedule(')
    assert 'now - GRACE && contains(recent, item)' in _method(ALARMS, 'static synchronized void replace(')
    reminders = (ROOT / 'myai/reminders.py').read_text()
    assert 'GRACE = timedelta(minutes=30)' in reminders


def test_alarms_are_exact_where_android_allows_it_without_a_question():
    assert "'--permission=USE_EXACT_ALARM'" in PACKAGER
    assert "'--permission=(name=android.permission.SCHEDULE_EXACT_ALARM;maxSdkVersion=32)'" in PACKAGER
    schedule = _method(ALARMS, 'static synchronized void schedule(')
    assert 'Build.VERSION.SDK_INT < 31 || manager.canScheduleExactAlarms()' in schedule
    assert schedule.index('setExactAndAllowWhileIdle') < schedule.index('catch (SecurityException')
    assert schedule.count('setAndAllowWhileIdle') == 2  # not allowed, or withdrawn meanwhile: a little later


def test_reminders_are_on_unless_switched_off_on_this_phone():
    refresh = _method(SHELL, 'private void refreshEnabledReminder(')
    assert 'kind == Kind.CALENDAR ? !ReminderAlarms.off(activity)' in refresh
    # The switch is kept apart from the alarms, which signing out clears.
    assert 'myai_reminder_choice' in ALARMS and 'CHOICE' not in _method(ALARMS, 'static synchronized void clear(')
    links = SHELL[SHELL.index('boolean calendar = REMINDER_ENABLE.equals(reminderPath)') :][:1600]
    assert 'ReminderAlarms.choose(activity, REMINDER_ENABLE.equals(reminderPath))' in links
    assert 'mainFrame && userGesture && foreground && currentPageAllowed()' in links
    assert 'notifyForeground();' in links
    # The page shows the switch as the phone has it.
    assert "window.__myaiAndroidReminders='\" + reminderState() + \"'" in SHELL
    state = _method(SHELL, 'private String reminderState(')
    assert '"off"' in state and '"blocked"' in state and '"on"' in state


def test_what_the_sync_brings_gets_its_alarm_also_in_the_background():
    loop = _method(SHELL, 'private void noticeLoop(')
    assert 'refreshReminders(Kind.CALENDAR, false, true)' in loop and '!foreground' in loop
    assert '5 * 60 * 1000L' in loop
    refresh = _method(SHELL, 'private void refreshReminders(Kind kind, boolean activate, boolean background)')
    assert '(!foreground && !background)' in refresh
    # A locked or busy MyAI in the background keeps the alarms; switched off meanwhile, nothing is set.
    assert 'e instanceof SecurityException && !background' in refresh
    assert 'kind == Kind.CALENDAR && !activate && ReminderAlarms.off(activity)' in refresh
    # Termine and To-dos ring once Android allows notices; MyAI asks once in plain words.
    assert 'kind != Kind.CALENDAR && !notificationsAllowed(kind)' in refresh
    assert 'next.length() > 0 && !notificationsAllowed(kind)) offerNotices();' in refresh
    assert 'erinnert dich an Termine und To-dos' in _method(SHELL, 'private void offerNotices(')


def test_the_phone_store_keeps_hashes_instants_a_known_place_and_a_checked_title_and_time():
    refresh = _method(SHELL, 'private void refreshReminders(Kind kind, boolean activate, boolean background)')
    assert 'alarm.length() != (kind == Kind.CALENDAR ? 6 : 2)' in refresh
    assert '!ReminderAlarms.validOpen(open)' in refresh and 'title.length() > 120' in refresh
    assert '!when.matches("|(?:1?[0-9]|2[0-3]):[0-5][0-9]")' in refresh
    assert '"key", ReminderAlarms.hash(id)' in refresh
    assert 'item.put("open", open).put("title", title).put("when", when).put("wall", wall)' in refresh
    assert 'Context.MODE_PRIVATE' in ALARMS
    assert re.search(
        r'validOpen\(String open\) \{ return "calendar"\.equals\(open\) \|\| "tasks"\.equals\(open\); \}', ALARMS
    )


def test_a_reminder_opens_the_calendar_or_the_todos_and_the_lock_screen_stays_neutral():
    assert 'alarm.optString("open", "")' in RECEIVER and 'ReminderAlarms.validOpen(open)' in RECEIVER
    assert 'AutomationNotices.build(c, kind.channel, text, AutomationNotices.tap(c, open, tag.hashCode()))' in RECEIVER
    allowed = re.search(r'place\.matches\("([^"]+)"\)', NOTICES).group(1).replace('\\\\', '\\')
    for good in ('calendar', 'tasks'):
        assert re.fullmatch(allowed, good)
    for bad in ('calendar2', 'tasks-1', 'kalender'):
        assert not re.fullmatch(allowed, bad)
    assert 'Erinnerung an einen Termin.' in ALARMS and 'Erinnerung an ein To-do.' in ALARMS
    # After unlocking: title and time; the public version stays neutral (AutomationNotices.build).
    text = _method(ALARMS, 'static String text(')
    assert '(todo ? "To-do: " : "") + title + (when.isEmpty() ? "" : " um " + when)' in text
    assert 'ReminderAlarms.text(c, alarm)' in RECEIVER
    page = (ROOT / 'myai/web/js/myaiAssistant.js').read_text()
    assert '|briefing|calendar|tasks)$/' in page
