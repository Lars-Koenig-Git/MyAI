"""Hinweis aufs Handy in the Android shell: packaged, private on the lock screen, opened only by MyAI's own taps."""

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
ANDROID = ROOT / 'platforms/android'
NOTICES = (ANDROID / 'AutomationNotices.java').read_text()
SHELL = (ANDROID / 'HostWebView.java').read_text()
RECEIVER = (ANDROID / 'ReminderReceiver.java').read_text()


def _method(source, signature):
    start = source.index(signature)
    depth, index = 0, source.index('{', start)
    for end in range(index, len(source)):
        depth += {'{': 1, '}': -1}.get(source[end], 0)
        if depth == 0:
            return source[start : end + 1]
    raise AssertionError(signature)


def test_the_notice_class_is_packaged_and_published():
    packager = (ROOT / 'tools/android/package_app.py').read_text()
    assert packager.count("'AutomationNotices.java'") == 2  # source hash list and copy into the app
    assert "'AutomationNotices.java'," in (ROOT / 'tools/prepare_public_source.py').read_text()
    assert "'--permission=POST_NOTIFICATIONS'" in packager


def test_the_lock_screen_shows_only_the_public_version():
    build = _method(NOTICES, 'private static Notification build(')
    assert 'setVisibility(Notification.VISIBILITY_PRIVATE)' in build and 'setPublicVersion(shown)' in build
    shown = build[build.index('Notification shown') : build.index('Notification.Builder b')]
    assert 'setContentText(publicText(c))' in shown and 'text)' not in shown  # never the private text
    assert 'hat etwas für dich.' in NOTICES
    # The briefing and calendar alarms take the same builder: private with the public version.
    assert 'AutomationNotices.build(c, kind.channel, text,' in RECEIVER
    assert '"briefing"' in RECEIVER and 'setContentTitle("MyAI")' not in RECEIVER


def test_only_mymais_own_taps_open_a_place():
    place = _method(NOTICES, 'static String place(')
    # Checked against a secret of this installation, compared in constant time, removed from the intent.
    assert (
        'MessageDigest.isEqual' in place and 'removeExtra(EXTRA_KEY)' in place and 'removeExtra(EXTRA_PLACE)' in place
    )
    assert place.index('removeExtra') < place.index('validPlace(place)')
    assert 'SecureRandom' in NOTICES and 'Context.MODE_PRIVATE' in NOTICES
    allowed = re.search(r'place\.matches\("([^"]+)"\)', NOTICES).group(1).replace('\\\\', '\\')
    for good in ('chat-3f2a-b_1', 'document-abc', 'briefing'):
        assert re.fullmatch(allowed, good)
    for bad in ('chat-../api', 'chat-', 'document-a/b', 'http://x', 'briefing2', 'chat-' + 'a' * 101):
        assert not re.fullmatch(allowed, bad)
    tap = _method(NOTICES, 'static PendingIntent tap(')
    assert 'FLAG_IMMUTABLE' in tap and 'setComponent' in tap
    # A cold start from an old intent (recent apps, restored state) opens nothing.
    assert 'FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY' in SHELL[SHELL.index('HostWebView(Activity activity') :][:900]


def test_the_shell_confirms_only_shown_notices_and_asks_once_in_plain_words():
    show = _method(SHELL, 'private void showNotices(')
    allowed = show.index('if (!noticesAllowed())')
    assert show.index('offerNotices()') > allowed and show.index('return;', allowed) < show.index(
        'AutomationNotices.show('
    )
    assert show.index('AutomationNotices.show(') < show.index('NOTICES + "/delivered"')
    offer = _method(SHELL, 'private void offerNotices(')
    assert 'Build.VERSION.SDK_INT < 33' in offer and 'foreground' in offer and 'resumed' in offer
    assert 'putBoolean("offered", true)' in offer
    assert 'Mitteilungen aufs Handy?' in offer and 'Gleich fragt Android' in offer and '"Nicht jetzt"' in offer
    ask = _method(SHELL, 'private void askNotices(')
    assert 'Manifest.permission.POST_NOTIFICATIONS' in ask and 'NOTICE_REQUEST' in ask
    # Signing out removes the previous person's notices; an answer read for them arrives too late to show.
    assert SHELL.count('clearNotices();') == 2
    clear = _method(SHELL, 'private void clearNotices(')
    assert (
        'noticeGeneration++' in clear and 'noticePlace = null' in clear and 'AutomationNotices.clear(activity)' in clear
    )
    loop = _method(SHELL, 'private void noticeLoop(')
    assert 'final int generation = noticeGeneration;' in loop and 'generation != noticeGeneration' in loop
    # A lost confirmation does not ring again: shown ids are remembered, updates alert once.
    assert 'if (!AutomationNotices.wasShown(activity, id))' in show
    assert 'setOnlyAlertOnce(true)' in NOTICES and 'remember(c, id)' in NOTICES
    # Read in MyAI meanwhile: taken back before new ones show, and confirmed.
    assert show.index('AutomationNotices.withdraw(') < show.index('AutomationNotices.show(')
    assert '.put("withdrawn", withdrawn)' in show
    # The place opens only in the signed-in app, through the web app's own parameter.
    opened = _method(SHELL, 'private void openNoticePlace(')
    assert '"/".equals(' in opened and '"/?myai_open=" + place' in opened
    # Open in the running page first (a draft and a running answer stay); reload only without the page's opener.
    assert opened.index('window.__myaiOpenPlace') < opened.index('loadUrl(') and '"true".equals(result)' in opened
    assert 'AutomationNotices.validPlace(noticePlace)' in opened


def test_settings_links_need_a_real_tap():
    links = SHELL[SHELL.index('if (NOTICES_ENABLE.equals(decodedPath)') :][:900]
    assert 'mainFrame && userGesture && foreground && resumed && currentPageAllowed()' in links
    assert 'uri.getQuery() == null && uri.getFragment() == null' in links


def test_back_closes_open_menus_and_windows_first():
    back = _method(SHELL, 'void goBack(Runnable fallback)')
    # The page closes its topmost menu, window or sheet; only "false" lets the app go back or into the background.
    assert 'window.__myaiBack()===true' in back and '"true".equals(result)' in back
    assert back.index('__myaiBack') < back.index('current.goBack()')


def test_page_dialogs_are_german_without_the_address():
    for name in ('onJsAlert', 'onJsConfirm'):
        assert f'@Override public boolean {name}(' in SHELL
    dialog = _method(SHELL, 'private boolean pageDialog(')
    assert '"Abbrechen"' in dialog and '"OK"' in dialog and 'setTitle' not in dialog and 'url' not in dialog


def test_the_webview_starts_in_german():
    start = _method(SHELL, '    void start() {')
    assert start.index('useGerman();') < start.index('new WebView(activity)')
    assert 'java.util.Locale.GERMANY' in _method(SHELL, 'private void useGerman()')


def _android_jar():
    candidates = [Path(os.environ[key]) for key in ('ANDROID_SDK_ROOT', 'ANDROID_HOME') if os.environ.get(key)]
    candidates.append(Path.home() / '.local/share/android-sdk')
    for sdk in candidates:
        jars = sorted((sdk / 'platforms').glob('android-*/android.jar'))
        if jars:
            return jars[-1]
    return None


def test_the_shell_compiles_against_the_android_sdk(tmp_path):
    jar = _android_jar()
    if jar is None or shutil.which('javac') is None:
        pytest.skip('no Android SDK platform or javac on this computer')
    stub = tmp_path / 'stub/PythonActivity.java'
    stub.parent.mkdir()
    # The p4a activity exists only in the packaged app; the shell reads its Python thread.
    stub.write_text(
        'package org.kivy.android;\npublic class PythonActivity extends android.app.Activity {\n'
        '    public static Thread mPythonThread;\n}\n'
    )
    sources = [
        ANDROID / name
        for name in (
            'HostWebView.java',
            'ReminderAlarms.java',
            'ReminderReceiver.java',
            'AutomationNotices.java',
            'AwayNotices.java',
            'AwaySignal.java',
            'AwayState.java',
            'BrainUnlock.java',
            'CameraPhotos.java',
            'ShareIntake.java',
            'AppDownloads.java',
        )
    ]
    result = subprocess.run(
        ['javac', '-nowarn', '-d', str(tmp_path / 'out'), '-cp', str(jar), *map(str, sources), str(stub)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
