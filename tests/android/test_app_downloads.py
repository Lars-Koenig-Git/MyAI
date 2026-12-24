"""N1 b: „Herunterladen“ in the Android app puts the file into „Downloads“ (AppDownloads.java).

Without a device: the shell's wiring is read from the source, and the pure Java parts (the name the
file gets, the message) run on this computer against the Android SDK's classes.
"""

from pathlib import Path
from urllib.parse import quote
import shutil
import subprocess

import pytest

from test_phone_notices_shell import _android_jar, _method

ROOT = Path(__file__).resolve().parents[2]
# 20 emoji and 120 letters: 140 characters, 160 UTF-16 halves, 200 bytes; MyAI keeps it, so the app must too.
MIXED_NAME = '😀' * 20 + 'x' * 120 + '.pdf'
MIXED = quote(MIXED_NAME, safe='')
TOO_BIG = quote('😀' * 100 + '.pdf', safe='')
LOCAL = ROOT / 'platforms/android'
SHELL = (LOCAL / 'HostWebView.java').read_text()
DOWNLOADS = (LOCAL / 'AppDownloads.java').read_text()


def test_the_app_carries_the_download_way():
    package = (ROOT / 'tools/android/package_app.py').read_text()
    assert package.count("'AppDownloads.java',") == 2  # hashed with the sources and copied into the app
    assert "'AppDownloads.java'," in (ROOT / 'tools/prepare_public_source.py').read_text()


def test_only_the_own_page_in_front_hands_over_files():
    navigate = _method(SHELL, '    private boolean navigate(Uri uri, boolean userGesture, boolean mainFrame) {')
    block = navigate[navigate.index('AppDownloads.PREFIX') : navigate.index('String savePrefix')]
    assert 'return true;' in block and 'downloads.start' not in block  # never loaded as a page
    # The page asks with a request the app answers itself: no navigation, so no beforeunload.
    request = _method(SHELL, '    private WebResourceResponse downloadRequest(WebResourceRequest r) {')
    for condition in (
        '"GET".equals(r.getMethod())',
        '!r.isForMainFrame()',
        'path.matches(AppDownloads.PATH)',
        'url.getQuery() == null',
        'url.getFragment() == null',
        'allowed(from) && "/".equals(from.getPath())',
        'asked ? 202 : 404',
    ):
        assert condition in request, condition
    assert 'return downloadRequest(r);' in SHELL
    take = _method(SHELL, '    private void takeDownloads(String path) {')
    for condition in (
        'if (closed) return;',
        '!foreground || !currentPageAllowed()',
        'since > DOWNLOAD_AFTER_TOUCH_MS',
        'touchFiles + files > DOWNLOADS_PER_TOUCH',
        'touchFiles += files;',
    ):
        assert condition in take, condition
    # Said, not silent, when a hand-over is refused.
    assert take.count('saveMessage(') == 3
    assert 'DOWNLOAD_AFTER_TOUCH_MS = 2 * 60 * 1000' in SHELL and 'DOWNLOADS_PER_TOUCH = 30' in SHELL
    assert 'view.setOnTouchListener(' in SHELL and 'touchFiles = 0;' in SHELL
    assert 'request == AppDownloads.SAVE_REQUEST' in _method(
        SHELL, '    boolean onActivityResult(int request, int result, Intent intent) {'
    )
    assert 'downloads.close();' in _method(SHELL, '    void destroy() {')
    # Sign-out or a crashed page stop a running download (the same generation as the gallery copy).
    assert 'return saveValid(cookie, generation);' in SHELL


def test_android_8_and_9_hold_one_file_and_say_when_it_is_lost():
    take = _method(DOWNLOADS, '    private void take(String id, String cookie, int generation) {')
    assert 'holding.compareAndSet(false, true)' in take and 'note = ONE_AT_A_TIME' in take
    chosen = _method(DOWNLOADS, '    void chosen(int result, Intent intent) {')
    assert 'Bitte noch einmal herunterladen.' in chosen


def test_files_go_into_downloads_without_a_storage_permission():
    assert 'MediaStore.Downloads.EXTERNAL_CONTENT_URI' in DOWNLOADS
    assert 'Environment.DIRECTORY_DOWNLOADS' in DOWNLOADS and 'IS_PENDING' in DOWNLOADS
    assert 'Build.VERSION.SDK_INT >= 29' in DOWNLOADS and 'Intent.ACTION_CREATE_DOCUMENT' in DOWNLOADS
    assert 'WRITE_EXTERNAL_STORAGE' not in DOWNLOADS
    assert '"/api/myai/assistant/downloads/" + id' in DOWNLOADS and 'Proxy.NO_PROXY' in DOWNLOADS
    assert 'MAX_BYTES = 64L * 1024 * 1024' in DOWNLOADS
    # A failed write leaves no half file behind.
    assert 'resolver.delete(item, null, null)' in DOWNLOADS


def test_names_and_messages(tmp_path):
    jar = _android_jar()
    if jar is None or shutil.which('javac') is None or shutil.which('java') is None:
        pytest.skip('no Android SDK platform or Java on this computer')
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src/Probe.java').write_text(
        'package org.kivy.android;\nimport java.util.Arrays;\nimport java.util.Collections;\n'
        'public class Probe { public static void main(String[] a) {\n'
        '  String[] cases = {"attachment; filename*=UTF-8\'\'Chat%20%E2%80%9ESommerfest%E2%80%9C%20%E2%80%93%20K%C3%A4se%2B%C3%96l.pdf",\n'
        '    "attachment; filename*=UTF-8\'\'..%2F..%2Fetc%2Fpasswd", "attachment; filename*=UTF-8\'\'a%00b.txt",\n'
        '    "attachment; filename*=UTF-8\'\'.versteckt", "inline", null,\n'
        f'    "attachment; filename*=UTF-8\'\'{MIXED}", "attachment; filename*=UTF-8\'\'{TOO_BIG}"}};\n'
        '  for (String c : cases) { String n = AppDownloads.name(c); System.out.println(n == null ? "null" : n.length() > 40 ? "lang:" + n.codePointCount(0, n.length()) : n); }\n'
        '  for (String n : new String[] {"Brief.PDF", "Seite.html", "skript.js", "app.apk", "Literatur.ris", "ohne"}) System.out.println(n + "=" + AppDownloads.allowedEnding(n));\n'
        '  java.util.List<String> none = Collections.emptyList();\n'
        '  System.out.println(AppDownloads.message(Arrays.asList("Brief.docx"), false, false, none));\n'
        '  System.out.println(AppDownloads.message(Arrays.asList("a.txt", "b.txt"), true, false, none));\n'
        '  System.out.println(AppDownloads.message(Arrays.asList("Brief.docx"), false, true, none));\n'
        '  System.out.println(AppDownloads.message(Arrays.asList(), true, false, none));\n'
        '  System.out.println(AppDownloads.message(Arrays.asList(), false, false, none));\n'
        '  System.out.println(AppDownloads.message(Arrays.asList("a.pdf"), false, false, Arrays.asList(AppDownloads.refused("Seite.html"))));\n'
        '  System.out.println(AppDownloads.message(Arrays.asList(), false, false, Arrays.asList(AppDownloads.ONE_AT_A_TIME)));\n} }\n'
    )
    out = tmp_path / 'out'
    built = subprocess.run(
        [
            'javac',
            '-nowarn',
            '-encoding',
            'UTF-8',
            '-d',
            str(out),
            '-cp',
            str(jar),
            str(LOCAL / 'AppDownloads.java'),
            str(tmp_path / 'src/Probe.java'),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert built.returncode == 0, built.stderr
    ran = subprocess.run(
        ['java', '-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-cp', f'{out}:{jar}', 'org.kivy.android.Probe'],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.splitlines() == [
        'Chat „Sommerfest“ – Käse+Öl.pdf',
        'null',
        'null',
        'null',
        'null',
        'null',
        'lang:144',  # as MyAI counts: characters, not UTF-16 halves
        'null',  # more than Android's 255 bytes
        'Brief.PDF=true',
        'Seite.html=false',
        'skript.js=false',
        'app.apk=false',
        'Literatur.ris=true',
        'ohne=false',
        '„Brief.docx“ liegt in deinem Download-Ordner.',  # the same words as on the PC (savedText)
        '2 Dateien liegen in deinem Download-Ordner. Nicht alle Dateien ließen sich herunterladen.',
        '„Brief.docx“ ist gespeichert.',
        'Die Datei ließ sich nicht herunterladen.',
        'null',
        '„a.pdf“ liegt in deinem Download-Ordner. „Seite.html“ lädt MyAI am Handy nicht herunter.',
        'Mit Android 8 und 9 geht nur eine Datei auf einmal. Bitte die nächste danach herunterladen.',
    ]


def test_the_app_and_myai_count_a_name_alike():
    from myai.android_downloads import file_name

    assert file_name(MIXED_NAME) == MIXED_NAME
    assert len(file_name('😀' * 100 + '.pdf').encode()) <= 255
