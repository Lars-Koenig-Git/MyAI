"""Kamera 1 on Android: „Foto aufnehmen“ through the camera app and „Teilen → MyAI“ (source and manifest checks).

The Java compiles against the Android SDK in test_phone_notices_shell.py; without a device the
behaviour is checked by its text here.
"""

from pathlib import Path
import re
import shutil
import subprocess
from xml.etree import ElementTree

import pytest

from tools.android import package_app as packager

from test_phone_notices_shell import _android_jar

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / 'platforms/android'
SHELL = (LOCAL / 'HostWebView.java').read_text()
CAMERA = (LOCAL / 'CameraPhotos.java').read_text()
SHARE = (LOCAL / 'ShareIntake.java').read_text()
NS = '{http://schemas.android.com/apk/res/android}'
TEMPLATE = '''<manifest xmlns:android="http://schemas.android.com/apk/res/android">
<application>
    <activity android:name="org.kivy.android.PythonActivity">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
    </activity>
    </application>
</manifest>'''


def _method(source, signature):
    start = source.index(signature)
    depth, index = 0, source.index('{', start)
    for end in range(index, len(source)):
        depth += {'{': 1, '}': -1}.get(source[end], 0)
        if depth == 0:
            return source[start : end + 1]
    raise AssertionError(signature)


def test_the_manifest_offers_sharing_and_a_private_camera_file_without_camera_permission():
    manifest = ElementTree.fromstring(packager.add_camera_and_share(packager.add_join_link(TEMPLATE)))
    main = manifest.find("./application/activity[@{0}name='org.kivy.android.PythonActivity']".format(NS))
    assert main.attrib[NS + 'launchMode'] == 'singleTop'  # a share reaches the running MyAI
    share = manifest.find("./application/activity[@{0}name='org.kivy.android.ShareIntake']".format(NS))
    assert share.attrib[NS + 'exported'] == 'true' and share.attrib[NS + 'noHistory'] == 'true'
    assert share.attrib[NS + 'excludeFromRecents'] == 'true' and share.attrib[NS + 'taskAffinity'] == ''
    filters = {
        f.find('action').attrib[NS + 'name']: {d.attrib[NS + 'mimeType'] for d in f.findall('data')}
        for f in share.findall('intent-filter')
    }
    assert filters == {
        'android.intent.action.SEND': {'image/*', 'application/pdf', 'text/plain'},
        'android.intent.action.SEND_MULTIPLE': {'image/*', 'application/pdf'},
    }
    provider = manifest.find('./application/provider')
    assert provider.attrib == {
        NS + 'name': 'org.kivy.android.CameraPhotos',
        NS + 'authorities': '${applicationId}.camera',
        NS + 'exported': 'false',
        NS + 'grantUriPermissions': 'true',
    }
    with pytest.raises(ValueError):
        packager.add_camera_and_share('<manifest/>')


def test_the_package_carries_both_classes_and_never_asks_for_the_camera():
    source = (ROOT / 'tools/android/package_app.py').read_text()
    assert "'CameraPhotos.java'" in source and "'ShareIntake.java'" in source
    assert 'manifest_text = add_camera_and_share(manifest_text)' in source
    assert 'CAMERA' not in re.sub(r'CAMERA_AND_SHARE', '', source)
    # Declaring the camera permission would make the camera app's photo need it (ACTION_IMAGE_CAPTURE).
    assert 'permission.CAMERA' not in SHELL + CAMERA + SHARE


def test_a_photo_goes_through_the_camera_app_into_the_private_cache_and_nothing_keeps_a_right():
    chooser = _method(SHELL, '@Override public boolean onShowFileChooser(')
    assert 'params.isCaptureEnabled() && images && !types.isEmpty()) return takePhoto();' in chooser
    take = _method(SHELL, 'private boolean takePhoto()')
    assert 'MediaStore.ACTION_IMAGE_CAPTURE' in take and 'MediaStore.EXTRA_OUTPUT, output' in take
    assert 'CameraPhotos.newPhoto(activity)' in take and 'ActivityNotFoundException | SecurityException' in take
    result = _method(SHELL, 'boolean onActivityResult(int request, int result, Intent intent)')
    assert 'activity.revokeUriPermission(photo' in result and 'CameraPhotos.taken(activity, photo) != null' in result
    assert 'if (!taken) CameraPhotos.clear(activity);' in result
    # Old photos go at a fresh start and at sign-out.
    assert 'if (previous == null) CameraPhotos.clear(activity);' in SHELL
    assert 'CameraPhotos.clear(activity);' in SHELL[SHELL.index('"/api/auth/logout"') :][:800]
    # The provider serves one random name in its own folder: no paths, no other files, size bounded.
    assert 'private static final String NAME = "[A-Za-z0-9_-]{43}\\\\.jpg";' in CAMERA
    assert 'new SecureRandom().nextBytes(random)' in CAMERA and 'clear(context);' in _method(
        CAMERA, 'static Uri newPhoto('
    )
    open_file = _method(CAMERA, 'public ParcelFileDescriptor openFile(')
    assert 'file.length() > MAX_BYTES' in open_file and 'throw new FileNotFoundException();' in open_file
    assert 'getContext().getCacheDir' not in CAMERA and 'context.getCacheDir(), FOLDER' in CAMERA


def test_shared_items_are_foreign_read_once_bounded_and_fetched_once_by_the_own_page():
    receive = _method(SHARE, 'static Batch receive(')
    assert '"content".equals(uri.getScheme())' in _method(SHARE, 'static boolean foreign(')  # never file:// paths
    assert 'MAX_FILES' in receive and 'MAX_BYTES = 10L * 1024 * 1024' in SHARE and 'MAX_FILES = 10' in SHARE
    copy = _method(SHARE, 'private static String copy(')
    assert 'if (total > MAX_BYTES) return null;' in copy and 'sniff(head, headLength)' in copy
    assert 'LIFETIME_MS = 10L * 60 * 1000' in SHARE and 'new SecureRandom().nextBytes(random)' in receive
    take = _method(SHARE, 'static synchronized byte[] take(')
    assert 'if (item.served) return null;' in take and 'item.file.delete();' in take
    plain = _method(SHARE, 'static String plainName(')
    assert "lastIndexOf('/')" in plain and '\\\\p{Cntrl}\\\\p{Cf}' in plain
    # The page fetches each file once; only the share delivered to MyAI's own main page is served.
    served = _method(SHELL, 'private WebResourceResponse shared(WebResourceRequest r)')
    assert 'token.equals(url.getPathSegments().get(3))' in served and 'r.isForMainFrame()' in served
    assert '!"/".equals(from.getPath())' in served and 'X-Content-Type-Options' in served
    assert 'SHARED_PATH = "/myai/android/shared/[A-Za-z0-9_-]{43}/[0-9]"' in SHELL
    deliver = _method(SHELL, 'private void deliverShare()')
    assert 'ShareIntake.describe(token)' in deliver and '"/".equals(Uri.parse(view.getUrl()).getPath())' in deliver
    assert 'ShareIntake.known(share)' in _method(SHELL, 'boolean onNewIntent(Intent intent)')
    assert 'ShareIntake.clear(activity);' in SHELL[SHELL.index('"/api/auth/logout"') :][:800]
    # Restored or reopened from the recent apps, a share is old: its read grant is gone.
    assert 'FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY' in _method(SHARE, 'protected void onCreate(')


def test_a_share_never_reaches_mymais_own_files_even_with_a_user_part_in_the_address():
    foreign = _method(SHARE, 'static boolean foreign(Context context, Uri uri)')
    # content://0@<paket>.camera/… reaches MyAI's own provider: Android drops "0@" when it looks it up.
    assert "authority.indexOf('@') >= 0 || uri.getUserInfo() != null) return false;" in foreign
    assert 'resolveContentProvider(authority, 0)' in foreign and '!own.equals(provider.packageName)' in foreign
    assert (
        'authority.startsWith(own + ".")' in foreign
        and 'catch (RuntimeException unknown) {\n            return false;' in foreign
    )
    assert 'if (!foreign(context, uri)) { refused++; continue; }' in _method(SHARE, 'static Batch receive(')


def test_only_one_share_waits_and_a_reading_is_reserved_and_bounded_in_time():
    keep = _method(SHARE, 'private static boolean keep(')
    assert 'pending.clear();' in keep and 'deleteFolder(new File(folder(context), older))' in keep
    assert 'if (read.cancelled()) {' in keep  # too late: the reading is dropped, not kept
    receive = _method(SHARE, 'static Batch receive(')
    assert receive.index('reserve(read, batch.token);') < receive.index('dir.mkdirs()')
    assert '!reading.contains(dir.getName())' in _method(SHARE, 'static synchronized void sweep(')
    assert 'READ_LIMIT_MS = 60L * 1000' in SHARE
    create = _method(SHARE, 'protected void onCreate(')
    assert 'main.postDelayed(tooSlow, READ_LIMIT_MS);' in create and 'abandon(app, read);' in create
    assert 'main.removeCallbacks(tooSlow);' in create and 'if (over[0]) return;' in create
    copy = _method(SHARE, 'private static String copy(')
    assert 'reading.hold(in);' in copy and 'SystemClock.elapsedRealtime() > deadline' in copy
    abandon = _method(SHARE, 'static void abandon(')
    assert abandon.index('read.cancel();') < abandon.index('synchronized')  # closes a hanging stream first
    assert 'pending.remove(read.token);' in abandon and 'reading.remove(read.token);' in abandon


def test_shared_names_lose_folders_control_and_writing_direction_characters(tmp_path):
    jar = _android_jar()
    if jar is None or shutil.which('javac') is None or shutil.which('java') is None:
        pytest.skip('no Android SDK platform or Java on this computer')
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src/PythonActivity.java').write_text(
        'package org.kivy.android;\npublic class PythonActivity extends android.app.Activity {}\n'
    )
    (tmp_path / 'src/Names.java').write_text(
        'package org.kivy.android;\npublic class Names { public static void main(String[] a) {\n'
        '  String[][] cases = {{"Rechnung\\u202Efdp.exe", "application/pdf"}, {"\\u2066Foto\\u2069\\u200F 1.jpg", "image/jpeg"},\n'
        '    {"/sdcard/DCIM/a\\u0007b\\u200B.png", "image/png"}, {"\\u202E\\u2067", "image/gif"}};\n'
        '  for (String[] c : cases) System.out.println(ShareIntake.plainName(c[0], c[1], 3));\n} }\n'
    )
    sources = [LOCAL / 'ShareIntake.java', tmp_path / 'src/PythonActivity.java', tmp_path / 'src/Names.java']
    out = tmp_path / 'out'
    built = subprocess.run(
        ['javac', '-nowarn', '-d', str(out), '-cp', str(jar), *map(str, sources)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert built.returncode == 0, built.stderr
    ran = subprocess.run(
        ['java', '-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-cp', f'{out}:{jar}', 'org.kivy.android.Names'],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.splitlines() == ['Rechnungfdp.pdf', 'Foto 1.jpg', 'ab.png', 'Geteiltes Bild 3.gif']
