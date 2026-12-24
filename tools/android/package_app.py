#!/usr/bin/env python3
"""Package MyAI from pinned local Android distributions, without network downloads."""

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
ANDROID = ROOT / 'tools/android/corebuild'
DEFAULT_BUILD_ROOT = ROOT / '.work/android/core-build'
PREPARED_PINS = Path(__file__).with_name('prepared-build-pins.json')
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ANDROID))
import importlib.util
import importlib.metadata as metadata
import brain_assets
import p4a_distribution as runtime
import voice_assets
import sdk_metadata
import runtime_docs
from source_files import source_files

LOCAL = ROOT / 'platforms/android'
WORK = None
ARCH = None
MANIFEST = None
BUILD_ROOT = DEFAULT_BUILD_ROOT
VOICE = False
BRAIN = False
BRAIN_BUILD_DRIVER = False
ISOLATED_TEST = False
DEV_RELOAD = False
INSTALLABLE = False
UNSIGNED_RELEASE = False
REQUIRE_MICROSOFT = False
NUMERIC_VERSION = None
MICROSOFT_CALENDAR_CLIENT_ID = None
MICROSOFT_MAIL_CLIENT_ID = None
GOOGLE_CALENDAR = False
GOOGLE_DRIVE = False
GOOGLE_MAIL = False
# Whose sign-in registration the built-in client IDs are, per provider: 'eigene' (the builder's own) or 'freigegeben'
# (MyAI's, approved by that provider). Without it MyAI hides „Mit Google/Microsoft anmelden“ (myai/provider_sign_in.py).
REGISTRATION = {'google': None, 'microsoft': None}
LOCAL_LLAMA_LIBRARY = None
GOOGLE_PLAY_AUTH = 'com.google.android.gms:play-services-auth:22.0.0'
KOTLIN_STDLIB = 'org.jetbrains.kotlin:kotlin-stdlib:2.1.0'
MEMORY = False
VOICE_INPUTS = {}
BRAIN_INPUTS = {}
OMITTED = [
    'youtube-transcript-api',
    'requests',
    'urllib3',
    'urllib3-future',
    'jh2',
    'greenlet',
    'lxml',
    'pillow',
    'charset-normalizer',
]
# Distributions the app needs beyond those the desktop probe saw imported.
EXTRA_SEEDS = (
    'beautifulsoup4',
    'soupsieve',
    'pydantic-settings',
    'python-dotenv',
    'uvicorn',
    'httpx',
    'certifi',
    'defusedxml',
    'icalendar',
    'mcp',
    'spake2',  # U7: signing in on a new device with the account password
    'qrcode',  # U7: „Gerät hinzufügen“ shows a QR code on this device too
    'pypdf',  # PDFs: read, fill and sign; pure Python, its licence file travels in its dist-info
    'xlsxwriter',  # 14c: Excel files for „Herunterladen“; pure Python, its licence file travels in its dist-info
)
core = product = product_package = None


def connection_provenance():
    return {
        'microsoft_calendar_client_id': MICROSOFT_CALENDAR_CLIENT_ID,
        'microsoft_mail_client_id': MICROSOFT_MAIL_CLIENT_ID,
        'google_calendar': GOOGLE_CALENDAR,
        'google_drive': GOOGLE_DRIVE,
        'google_mail': GOOGLE_MAIL,
    }


def verify_packaged_connections(build_tools, apk, provenance):
    from verify_release import verify_connections

    return verify_connections(build_tools, apk, provenance, require_microsoft=REQUIRE_MICROSOFT)


def load_build_support():
    global core, product, product_package
    if core is not None:
        return
    if not (ANDROID / 'run_product_core_build.py').is_file():
        raise ValueError('The prepared Linux Android build environment and core builders are required for packaging.')
    import product_distribution
    import run_core_build

    run_core_build.configure_packaging(BUILD_ROOT, PREPARED_PINS)
    import run_product_core_build

    core, product, product_package = run_core_build, run_product_core_build, product_distribution


def dependencies(arch):
    from packaging.markers import default_environment
    from packaging.requirements import Requirement

    load_build_support()
    seeds = product_package.required_distributions(arch, native_pins=product.PINS)
    pins = {
        product_package.norm(name): version
        for name, version in re.findall(r'^([\w_.-]+)==([^\s]+)', (ROOT / 'requirements-demo.lock').read_text(), re.M)
    }
    for name in EXTRA_SEEDS:
        seeds[name] = pins[name]
    # Validate all active Android dependencies, not merely imported names.
    env = default_environment()
    env.update(
        sys_platform='android',
        platform_system='Android',
        platform_machine='x86_64' if arch == 'x86_64' else 'aarch64',
        extra='',
    )
    pending = list(seeds)
    done = set()
    exceptions = []
    while pending:
        name = product_package.norm(pending.pop())
        if name in done:
            continue
        done.add(name)
        dist = metadata.distribution(name)
        if dist.version != pins.get(name):
            raise ValueError('Unpinned dependency: ' + name)
        for raw in dist.requires or ():
            req = Requirement(raw)
            if req.marker and not req.marker.evaluate(env):
                continue
            dep = product_package.norm(req.name)
            if name == 'sqlalchemy' and dep == 'greenlet':
                exceptions.append(
                    {'parent': name, 'requirement': raw, 'reason': 'sync-only fallback separately tested'}
                )
                continue
            if name == 'mcp' and dep == 'jsonschema':
                exceptions.append(
                    {
                        'parent': name,
                        'requirement': raw,
                        'reason': 'MyAI MCP client handles remote schemas as data and never uses the SDK schema validator or server',
                    }
                )
                continue
            if dep in OMITTED:
                raise ValueError(f'Active dependency {name} requires excluded {raw}')
            if dep not in pins or (req.specifier and pins[dep] not in req.specifier):
                raise ValueError('Dependency pin missing or mismatched: ' + raw)
            seeds[dep] = pins[dep]
            pending.append(dep)
    for name in product_package.base_pins(product.PINS):
        seeds.pop(product_package.norm(name), None)
    return seeds, exceptions


def clean_generated_sdk_metadata():
    prefix = DEFAULT_BUILD_ROOT.relative_to(ROOT)
    policy = {
        Path(name).relative_to(prefix).as_posix(): digest for name, digest in sdk_metadata.GENERATED_METADATA.items()
    }
    return sdk_metadata.clean_generated_sdk_metadata(BUILD_ROOT, policy)


def microsoft_client_id(value):
    client_id = value.strip().lower()
    if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', client_id):
        raise argparse.ArgumentTypeError('Expected the Microsoft Entra application ID (UUID)')
    return client_id


_ACTIVITY = '    <activity android:name="org.kivy.android.PythonActivity"'
_LAUNCHER = '                <category android:name="android.intent.category.LAUNCHER" />\n            </intent-filter>'
_SINGLE_TOP = '\n                  android:launchMode="singleTop"'


def _single_top(template, purpose):
    """Links reach the running MyAI (onNewIntent) instead of a second copy of it."""
    if template.count(_ACTIVITY) != 1 or template.count(_LAUNCHER) != 1:
        raise ValueError(f'Unexpected manifest context for {purpose}')
    if _ACTIVITY + _SINGLE_TOP in template:
        return template
    return template.replace(_ACTIVITY, _ACTIVITY + _SINGLE_TOP)


def add_join_link(template):
    """U7: the camera opens myai://anmelden?… from the QR code in „Gerät hinzufügen“ with MyAI.

    Any app may send such a link; it only fills in the first-start sign-in
    dialog (BrainUnlock.offerLink), which waits for the person.
    """
    template = _single_top(template, 'the QR sign-in link')
    link = '''
            <intent-filter>
                <action android:name="android.intent.action.VIEW" />
                <category android:name="android.intent.category.DEFAULT" />
                <category android:name="android.intent.category.BROWSABLE" />
                <data android:scheme="myai" android:host="anmelden" />
            </intent-filter>'''
    return template.replace(_LAUNCHER, _LAUNCHER + link)


# Kamera 1: the camera app writes one photo into MyAI's cache (CameraPhotos, not exported, one-time
# grants only), and other apps can share photos, screenshots, PDFs and text with MyAI (ShareIntake).
# No camera permission: MyAI asks the camera app to take the photo (ACTION_IMAGE_CAPTURE).
CAMERA_AND_SHARE = """        <activity android:name="org.kivy.android.ShareIntake"
                  android:exported="true"
                  android:excludeFromRecents="true"
                  android:noHistory="true"
                  android:taskAffinity=""
                  android:theme="@android:style/Theme.Translucent.NoTitleBar">
            <intent-filter>
                <action android:name="android.intent.action.SEND" />
                <category android:name="android.intent.category.DEFAULT" />
                <data android:mimeType="image/*" />
                <data android:mimeType="application/pdf" />
                <data android:mimeType="text/plain" />
            </intent-filter>
            <intent-filter>
                <action android:name="android.intent.action.SEND_MULTIPLE" />
                <category android:name="android.intent.category.DEFAULT" />
                <data android:mimeType="image/*" />
                <data android:mimeType="application/pdf" />
            </intent-filter>
        </activity>
        <provider android:name="org.kivy.android.CameraPhotos"
                  android:authorities="${applicationId}.camera"
                  android:exported="false"
                  android:grantUriPermissions="true" />
"""


def add_camera_and_share(template):
    """„Foto aufnehmen“ and „Teilen → MyAI“; shared items reach the one running MyAI (onNewIntent)."""
    template = _single_top(template, 'shared items')
    if template.count('    </application>') != 1:
        raise ValueError('Unexpected application end')
    return template.replace('    </application>', CAMERA_AND_SHARE + '    </application>', 1)


def add_microsoft_callbacks(template, *client_ids):
    client_ids = sorted({microsoft_client_id(value) for value in client_ids if value is not None})
    if not client_ids:
        return template
    template = _single_top(template, 'Microsoft account callbacks')
    launcher = _LAUNCHER
    filters = ''.join(
        f'''
            <intent-filter>
                <action android:name="android.intent.action.VIEW" />
                <category android:name="android.intent.category.DEFAULT" />
                <category android:name="android.intent.category.BROWSABLE" />
                <data android:scheme="msal{client_id}" android:host="auth" />
            </intent-filter>'''
        for client_id in client_ids
    )
    return template.replace(launcher, launcher + filters)


def development_signer():
    """Create once, or verify, the dedicated local development signer."""
    folder = DEFAULT_BUILD_ROOT / 'myai-development-signer-v1'
    marker = folder / 'marker.json'
    key = folder / 'debug.keystore'
    core.provision._no_symlink_parents(folder)
    if not os.path.lexists(folder):
        folder.mkdir(mode=0o700, parents=True)
        subprocess.run(
            [
                'keytool',
                '-genkeypair',
                '-keystore',
                str(key),
                '-storepass',
                'android',
                '-alias',
                'androiddebugkey',
                '-keypass',
                'android',
                '-keyalg',
                'RSA',
                '-keysize',
                '2048',
                '-validity',
                '10000',
                '-dname',
                'CN=Android Debug,O=Android,C=US',
                '-storetype',
                'JKS',
                '-noprompt',
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={'PATH': '/usr/bin:/bin'},
        )
        key.chmod(0o600)
        with marker.open('x') as out:
            json.dump({'format': 'myai-local-development-signer-v1', 'sha256': core._sha(key)}, out)
    if folder.is_symlink() or marker.is_symlink() or key.is_symlink() or not marker.is_file() or not key.is_file():
        raise ValueError('Unmarked or invalid development signer')
    data = json.loads(marker.read_text())
    if data != {'format': 'myai-local-development-signer-v1', 'sha256': core._sha(key)}:
        raise ValueError('Development signer marker mismatch')
    return key


def child():
    if os.environ.get('MYAI_FULLHOST_PACKAGE_CHILD') != '1':
        raise RuntimeError('internal invocation only')
    load_build_support()
    sys.addaudithook(core._audit_exec)
    import pythonforandroid.build as p4a

    p4a.get_available_apis = core._local_sdk_apis
    sys.argv = [
        'pythonforandroid.toolchain',
        'apk',
        '--dist-name=' + product.DIST,
        '--bootstrap=service_only',
        '--arch=' + ARCH,
        '--android-api=35',
        '--ndk-api=21',
        '--minsdk=26',
        '--allow-minsdk-ndkapi-mismatch',
        '--sdk-dir=' + str(core.SDK),
        '--ndk-dir=' + str(core.SDK / 'ndk/28.2.13676358'),
        '--storage-dir=' + str(WORK / 'p4a'),
        '--private=' + str(WORK / 'app'),
        '--package=' + ('org.myai.assistant.acceptance' if ISOLATED_TEST else 'org.myai.assistant'),
        '--name=' + ('MyAI Test' if ISOLATED_TEST else 'MyAI'),
        '--version=0.1',
        '--allow-backup=false',
        '--no-byte-compile-python',
        '--permission=INTERNET',
        '--permission=POST_NOTIFICATIONS',
        '--permission=RECEIVE_BOOT_COMPLETED',
        # Erinnerungen on time: exact alarms without a question to the person (calendar reminders, Android 13+);
        # Android 12 grants the older permission when declared. Without either, Android rings a little later.
        '--permission=USE_EXACT_ALARM',
        '--permission=(name=android.permission.SCHEDULE_EXACT_ALARM;maxSdkVersion=32)',
        '--permission=CHANGE_WIFI_MULTICAST_STATE',  # U7: find MyAI in the Wi-Fi while joining is open
        '--resource=' + str(LOCAL / 'shell_network_security.xml') + ':xml/myai_network_security.xml',
        '--resource=' + str(LOCAL / 'shell_data_extraction.xml') + ':xml/myai_data_extraction.xml',
    ]
    if VOICE:
        sys.argv += [
            '--permission=RECORD_AUDIO',
            '--permission=MODIFY_AUDIO_SETTINGS',
            '--permission=BLUETOOTH_CONNECT',
            '--permission=(name=android.permission.BLUETOOTH;maxSdkVersion=30)',
            '--add-jar=' + str(WORK / 'sherpa-onnx-1.12.23.jar'),
        ]
        if not (GOOGLE_CALENDAR or GOOGLE_DRIVE or GOOGLE_MAIL):
            sys.argv.append('--add-jar=' + str(WORK / voice_assets.KOTLIN.name))
    if GOOGLE_CALENDAR or GOOGLE_DRIVE or GOOGLE_MAIL:
        sys.argv += ['--depend=' + GOOGLE_PLAY_AUTH, '--depend=' + KOTLIN_STDLIB]
    if INSTALLABLE or UNSIGNED_RELEASE:
        sys.argv.append('--release')
    if INSTALLABLE:
        sys.argv.append('--sign')
    if NUMERIC_VERSION is not None:
        sys.argv.append('--numeric-version=' + str(NUMERIC_VERSION))
    runpy.run_module('pythonforandroid.toolchain', run_name='__main__')


def check_work_path(work):
    core.provision._no_symlink_parents(work)
    if not work.name.startswith('myai-app-package-') or os.path.lexists(work):
        raise ValueError('New myai-app-package-* work directory required')
    if work.parent == core.CORE:
        return
    scratch = work.parent
    if scratch.parent != Path('/dev/shm') or scratch.is_symlink():
        raise ValueError('Work must be under core-build or a private directory directly under /dev/shm')
    info = scratch.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('RAM scratch directory must be owned by the user and have mode 0700')


def numeric_version(value):
    if not re.fullmatch(r'[0-9]+', value) or not 1 <= int(value) <= 2100000000:
        raise argparse.ArgumentTypeError('numeric version must be an integer from 1 to 2100000000')
    return int(value)


def main():
    load_build_support()
    import fcntl

    if Path(sys.prefix).resolve() != (ROOT / '.venv').resolve():
        raise ValueError('Requires product venv')
    check_work_path(WORK)
    google_authorization = GOOGLE_CALENDAR or GOOGLE_DRIVE or GOOGLE_MAIL
    shared, own = core._native_for(ARCH), product.native(ARCH)
    core._check_paths(shared)
    fds = []
    try:
        for path in (shared / '.lock', own / '.lock'):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            fds.append(fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receipt_path = own / 'build-receipt.json'
        for path in (receipt_path, MANIFEST):
            core.provision._no_symlink_parents(path)
            if path.is_symlink() or not path.is_file():
                raise ValueError('Missing or linked build input: ' + str(path))
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        runtime.check_receipt(receipt, ARCH)
        if receipt.get('product_native_pins') != product.PINS:
            raise ValueError('Unexpected native pins')
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        if manifest['receipt_sha256'] != core._sha(receipt_path):
            raise ValueError('Receipt binding mismatch')
        dist = shared / 'p4a/dists' / product.DIST
        files = product_package.check_product_dist(
            dist, ARCH, manifest, native_pins=product.PINS, dist_name=product.DIST, sdk=core.SDK
        )
        ssl_modules = list((dist / ('_python_bundle__' + ARCH) / '_python_bundle/modules').glob('_ssl*.so'))
        if len(ssl_modules) != 1 or any(
            not (dist / 'libs' / ARCH / name).is_file() for name in ('libssl.so', 'libcrypto.so')
        ):
            raise ValueError('Android TLS native libraries missing')
        if len(list((ssl_modules[0].parent).glob('pyexpat*.so'))) != 1:
            raise ValueError('Android XML parser for CalDAV missing')
        sources = product_package.app_sources(source_files(ROOT), ROOT)
        requirements, exclusions = dependencies(ARCH)
        android_paths = [
            LOCAL / name
            for name in (
                'main.py',
                'shell_port.py',
                'shell_capability.py',
                'HostWebView.java',
                'ReminderAlarms.java',
                'ReminderReceiver.java',
                'AutomationNotices.java',
                'AwayNotices.java',
                'AwaySignal.java',
                'AwayState.java',
                'AppDownloads.java',
                'patch_activity.py',
                'shell_network_security.xml',
                'shell_data_extraction.xml',
            )
        ]
        if VOICE:
            android_paths.append(LOCAL / 'LocalSpeech.java')
        if BRAIN:
            android_paths.append(LOCAL / 'BrainUnlock.java')
        if DEV_RELOAD:
            android_paths.append(LOCAL / 'dev_reload.py')
        if google_authorization:
            android_paths.append(LOCAL / 'GoogleCalendarAuthorization.java')
        if any(p.is_symlink() or not p.is_file() for p in android_paths):
            raise ValueError('Android source missing or symlinked')
        # Every docs/ file the packaged code reads goes in (vad-runtime.json was missing on the S21).
        runtime_docs.check(ROOT, runtime_docs.RUNTIME_DOCS)
        android_sources = {p.name: core._sha(p) for p in android_paths}
        cleanup_before = clean_generated_sdk_metadata()
        core._check_sources()
        core._verified_inputs()
        core._local_sdk_apis(core.SDK)
        _, env = core._check_host(Path(receipt['rust_sysroot']), shared, core.ARCH_TARGETS[ARCH])
        WORK.mkdir(mode=0o700)
        copied = WORK / 'p4a/dists' / product.DIST
        copied.parent.mkdir(parents=True)
        shutil.copytree(dist, copied, ignore=shutil.ignore_patterns('__pycache__', 'obj', 'jni'))
        expected = {
            k: v for k, v in files.items() if not any(x in {'__pycache__', 'obj', 'jni'} for x in Path(k).parts)
        }
        if runtime.inventory(copied) != expected or runtime.inventory(dist) != files:
            raise ValueError('Distribution drift')
        sdk_dir_change = runtime.fix_sdk_dir(copied / 'local.properties', core.SDK)
        java_change = runtime.fix_java(copied / runtime.JAVA)
        android_helpers = runtime.fix_android_helpers(copied)
        spec = importlib.util.spec_from_file_location('myai_patch_activity', LOCAL / 'patch_activity.py')
        patch_activity = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(patch_activity)
        shell_change = patch_activity.apply(copied / runtime.JAVA, java_change['modified_sha256'])
        java_target = copied / 'src/main/java/org/kivy/android/HostWebView.java'
        shutil.copyfile(LOCAL / 'HostWebView.java', java_target)
        for name in (
            'ReminderAlarms.java',
            'ReminderReceiver.java',
            'AutomationNotices.java',
            'AwayNotices.java',
            'AwaySignal.java',
            'AwayState.java',
            'CameraPhotos.java',
            'ShareIntake.java',
            'AppDownloads.java',
        ):
            shutil.copyfile(LOCAL / name, java_target.with_name(name))
        if BRAIN:
            shutil.copyfile(LOCAL / 'BrainUnlock.java', java_target.with_name('BrainUnlock.java'))
        if google_authorization:
            shutil.copyfile(
                LOCAL / 'GoogleCalendarAuthorization.java', java_target.with_name('GoogleCalendarAuthorization.java')
            )
            properties = copied / 'templates/gradle.tmpl.properties'
            with properties.open('a', encoding='utf-8') as output:
                output.write('\nandroid.useAndroidX=true\n')
            kotlin_cache = (
                core.HOST / 'host-python/gradle/caches/modules-2/files-2.1' / 'org.jetbrains.kotlin/kotlin-stdlib/2.1.0'
            )
            jars = list(kotlin_cache.glob('*/' + voice_assets.KOTLIN.name))
            if (
                len(jars) != 1
                or jars[0].is_symlink()
                or core._sha(jars[0]) != voice_assets.PINS[voice_assets.KOTLIN.name]
            ):
                raise ValueError('Prepare the pinned Android Google authorization cache first')
        template = copied / 'templates/AndroidManifest.tmpl.xml'
        old_template = template.read_text()
        if core._sha(template) != runtime.KNOWN['templates/AndroidManifest.tmpl.xml']:
            raise ValueError('Unexpected manifest template')
        marker = '    <application android:label="@string/app_name"'
        if old_template.count(marker) != 1:
            raise ValueError('Unexpected manifest context')
        manifest_text = old_template.replace(
            marker,
            marker
            + '\n                 android:networkSecurityConfig="@xml/myai_network_security"'
            + '\n                 android:fullBackupContent="false"'
            + '\n                 android:dataExtractionRules="@xml/myai_data_extraction"'
            + '\n                 android:enableOnBackInvokedCallback="true"',
            1,
        )
        manifest_text = add_microsoft_callbacks(manifest_text, MICROSOFT_CALENDAR_CLIENT_ID, MICROSOFT_MAIL_CLIENT_ID)
        manifest_text = add_join_link(manifest_text)
        manifest_text = add_camera_and_share(manifest_text)
        receiver = '''        <receiver android:name="org.kivy.android.ReminderReceiver" android:exported="false">
            <intent-filter>
                <action android:name="android.intent.action.BOOT_COMPLETED" />
                <action android:name="android.intent.action.MY_PACKAGE_REPLACED" />
                <action android:name="android.intent.action.TIMEZONE_CHANGED" />
            </intent-filter>
        </receiver>
'''
        if manifest_text.count('    </application>') != 1:
            raise ValueError('Unexpected application end')
        manifest_text = manifest_text.replace('    </application>', receiver + '    </application>', 1)
        if INSTALLABLE:
            debug_attribute = '{% if debug %}android:debuggable="true"{% endif %}'
            if manifest_text.count(debug_attribute) != 1:
                raise ValueError('Unexpected manifest debugging attribute')
            manifest_text = manifest_text.replace(debug_attribute, 'android:debuggable="false"', 1)
        template.write_text(manifest_text)
        manifest_change = {
            'original_sha256': runtime.KNOWN['templates/AndroidManifest.tmpl.xml'],
            'modified_sha256': core._sha(template),
            'network_config_sha256': core._sha(LOCAL / 'shell_network_security.xml'),
        }
        gradle_change = None
        if INSTALLABLE:
            gradle_template = copied / 'templates/build.tmpl.gradle'
            original_hash = core._sha(gradle_template)
            original_gradle = gradle_template.read_text()
            android_block = '\nandroid {\n'
            if original_gradle.count(android_block) != 1:
                raise ValueError('Unexpected Gradle Android block')
            # Local sideload builds use the pinned offline cache, which does not
            # include AGP's separate release lint tool or its dependencies.
            gradle_template.write_text(
                original_gradle.replace(android_block, android_block + '    lint { checkReleaseBuilds = false }\n', 1)
            )
            gradle_change = {'original_sha256': original_hash, 'modified_sha256': core._sha(gradle_template)}
        build_change = runtime.fix_build(copied / 'build.py')
        wrapper = copied / 'gradlew'
        original = wrapper.read_text()
        if not original.startswith('#!/usr/bin/env bash\n'):
            raise ValueError('Unexpected gradle wrapper')
        gradle_args = 'set -- --offline "$@" lintRelease' if UNSIGNED_RELEASE else 'set -- --offline "$@"'
        wrapper.write_text(original.replace('#!/usr/bin/env bash\n', f'#!/usr/bin/env bash\n{gradle_args}\n', 1))
        offline_wrapper = {'original': runtime.KNOWN['gradlew'], 'changed': core._sha(wrapper)}
        deps = product_package.collect_pure(
            product_package.SITE, copied / ('_python_bundle__' + ARCH) / '_python_bundle/site-packages', requirements
        )
        site = copied / ('_python_bundle__' + ARCH) / '_python_bundle/site-packages'
        if not (site / 'certifi/cacert.pem').is_file():
            raise ValueError('certifi CA bundle missing')
        app = WORK / 'app'
        app.mkdir(mode=0o700)
        for name, digest in sources.items():
            source = product_package.regular(ROOT, name)
            target = app / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if core._sha(source) != digest or core._sha(target) != digest:
                raise ValueError('Source drift ' + name)
        doc_files = {}
        for name in runtime_docs.RUNTIME_DOCS:
            source = ROOT / name
            target = app / name
            target.parent.mkdir(parents=True, exist_ok=True)
            before = core._sha(source)
            shutil.copyfile(source, target)
            if core._sha(source) != before or core._sha(target) != before:
                raise ValueError('Doc file drift')
            doc_files[name] = before
        shutil.copyfile(LOCAL / 'main.py', app / 'main.py')
        # „Für Entwickler“ names the MyAI version (myai.app.background_mode reads ROOT/VERSION).
        (app / 'VERSION').write_text((ROOT / 'VERSION').read_text(encoding='ascii').strip() + '\n', encoding='ascii')
        shutil.copyfile(LOCAL / 'shell_port.py', app / 'shell_port.py')
        shutil.copyfile(LOCAL / 'shell_capability.py', app / 'shell_capability.py')
        if DEV_RELOAD:
            shutil.copyfile(LOCAL / 'dev_reload.py', app / 'dev_reload.py')
            (app / 'android_dev_reload').write_text('1', encoding='ascii')
        if MICROSOFT_CALENDAR_CLIENT_ID:
            (app / 'android_microsoft_calendar_client_id').write_text(MICROSOFT_CALENDAR_CLIENT_ID, encoding='ascii')
        if MICROSOFT_MAIL_CLIENT_ID:
            (app / 'android_microsoft_mail_client_id').write_text(MICROSOFT_MAIL_CLIENT_ID, encoding='ascii')
        if GOOGLE_CALENDAR:
            (app / 'android_google_calendar').write_text('1', encoding='ascii')
        if GOOGLE_DRIVE:
            (app / 'android_google_drive').write_text('1', encoding='ascii')
        if GOOGLE_MAIL:
            (app / 'android_google_mail').write_text('1', encoding='ascii')
        for provider, value in REGISTRATION.items():
            if value:
                (app / f'android_registration_{provider}').write_text(value, encoding='ascii')
        if REQUIRE_MICROSOFT or any(connection_provenance().values()):
            (app / 'android_promised_connections.json').write_text(
                json.dumps(
                    connection_provenance(),
                    sort_keys=True,
                ),
                encoding='ascii',
            )
        voice = (
            voice_assets.stage(
                ROOT, core.CORE / 'toolchain/extracted', ARCH, WORK, copied, app, core._sha, **VOICE_INPUTS
            )
            if VOICE
            else None
        )
        if voice is not None:
            # E3: the WebView's speaking pauses use the same pinned Silero VAD as the desktop.
            import vad_assets

            voice['vad'] = vad_assets.stage(ROOT, app, core._sha)
        brain_inputs = dict(BRAIN_INPUTS)
        if BRAIN_BUILD_DRIVER:
            from build_sqlcipher import build_driver

            pinned = brain_assets._load_inputs(ROOT, None)
            archive = brain_assets._input_path(
                brain_inputs.get('source_archive', pinned['default_source_archive']), ROOT
            )
            ndk_bin = (
                core.TOOLCHAIN
                / 'extracted/ndk-28.2.13676358/android-ndk-r28c'
                / 'toolchains/llvm/prebuilt/linux-x86_64/bin'
            )
            driver, build = build_driver(
                archive,
                WORK / 'sqlcipher-build',
                ARCH,
                native_dist=dist,
                other_builds=shared / 'p4a/build/other_builds',
                ndk_bin=ndk_bin,
                sha=core._sha,
            )
            brain_inputs.update(driver=driver, source_archive=archive, fresh_build=build)
        brain = brain_assets.stage(ROOT, ARCH, copied, app, core._sha, **brain_inputs) if BRAIN else None
        memory = None
        if MEMORY:
            import memory_assets

            memory = memory_assets.stage(
                ROOT,
                core.TOOLCHAIN
                / 'extracted/ndk-28.2.13676358/android-ndk-r28c/toolchains/llvm/prebuilt/linux-x86_64/bin',
                ARCH,
                WORK,
                copied,
                app,
                core._sha,
            )
        local_llama = None
        if LOCAL_LLAMA_LIBRARY:
            import local_model_assets

            local_llama = local_model_assets.stage(ROOT, ARCH, LOCAL_LLAMA_LIBRARY, copied, app, core._sha)
        import package_notices

        notices = package_notices.stage(
            ROOT,
            core.CORE,
            ARCH,
            copied,
            app,
            core._sha,
            google_authorization=google_authorization,
            local_llama=bool(local_llama),
            memory=bool(memory),
        )
        provenance = {
            'format': 'myai-android-app-v1',
            'arch': ARCH,
            'receipt_sha256': core._sha(receipt_path),
            'distribution_manifest_sha256': core._sha(MANIFEST),
            'distribution_files': files,
            'lock_sha256': core._sha(ROOT / 'requirements-demo.lock'),
            'source_files': sources,
            'runtime_docs': doc_files,
            'dependencies': deps,
            'dependency_exceptions': exclusions,
            'omitted_distributions': OMITTED,
            'omitted_capabilities': ['youtube', 'image generation', 'vector document RAG']
            + ([] if VOICE else ['voice'])
            + ([] if MEMORY else ['meaning search']),
            'voice': voice,
            'memory': memory,
            'protected_profile': brain,
            'isolated_test': ISOLATED_TEST,
            'dev_reload': DEV_RELOAD,
            'local_llama': local_llama,
            **connection_provenance(),
            'registration': REGISTRATION,
            'google_authorization_dependencies': [GOOGLE_PLAY_AUTH, KOTLIN_STDLIB] if google_authorization else [],
            'installable': INSTALLABLE,
            'unsigned_release': UNSIGNED_RELEASE,
            'sdk_dir_change': sdk_dir_change,
            'java_change': java_change,
            'shell_activity_change': shell_change,
            'android_helpers': android_helpers,
            'host_webview_sha256': core._sha(java_target),
            'manifest_change': manifest_change,
            'build_change': build_change,
            'gradle_change': gradle_change,
            'offline_wrapper': offline_wrapper,
            'third_party_notices': notices,
            'package_notices_sha256': core._sha(package_notices.__file__),
            'app_files': runtime.inventory(app),
            'android_sources': android_sources,
            'packager_sha256': core._sha(__file__),
            'limit': 'No Android HTTPS, provider, audio, image or vector acceptance. Installed pure package RECORDs and pins checked, not publisher wheel identity. Complete redistribution license review remains open.',
        }
        (WORK / 'provenance.json').write_text(json.dumps(provenance, indent=2) + '\n')
        env.update(
            MYAI_FULLHOST_PACKAGE_CHILD='1',
            PYTHONPYCACHEPREFIX=str(WORK / 'python-cache'),
            TMPDIR=str(WORK),
            ANDROID_SDK_DISABLE_AUTO_DOWNLOAD='true',
            PIP_NO_INDEX='1',
            JAVA_TOOL_OPTIONS='-Duser.home=' + str(WORK / 'java-home'),
            # Gradle's default heap (512 MiB) is too small to package the app (over 500 MB).
            GRADLE_OPTS=(
                '-Dorg.gradle.workers.max=2 -Dorg.gradle.parallel=false -Dorg.gradle.daemon=false'
                ' -Dorg.gradle.jvmargs=-Xmx3g -Dorg.gradle.logging.stacktrace=all'
            ),
        )
        env.pop('ANDROID_SDK_HOME', None)
        (WORK / 'java-home/.android').mkdir(mode=0o700, parents=True)
        (WORK / 'android-user').mkdir(mode=0o700)
        signer = None
        if not UNSIGNED_RELEASE:
            signer = development_signer()
            for target in (WORK / 'java-home/.android/debug.keystore', WORK / 'android-user/debug.keystore'):
                shutil.copyfile(signer, target)
                target.chmod(0o600)
        env['ANDROID_USER_HOME'] = str(WORK / 'android-user')
        if INSTALLABLE:
            env.update(
                P4A_RELEASE_KEYSTORE=str(signer),
                P4A_RELEASE_KEYALIAS='androiddebugkey',
                P4A_RELEASE_KEYSTORE_PASSWD='android',
                P4A_RELEASE_KEYALIAS_PASSWD='android',
            )
        command = [str(core.PYTHON), str(Path(__file__).resolve()), '--child', '--arch', ARCH, '--work', str(WORK)]
        if BUILD_ROOT != DEFAULT_BUILD_ROOT:
            command.extend(('--build-root', str(BUILD_ROOT)))
        if VOICE:
            command.append('--voice')
        if BRAIN:
            command.append('--brain')
        if ISOLATED_TEST:
            command.append('--isolated-test')
        if DEV_RELOAD:
            command.append('--dev-reload')
        if INSTALLABLE:
            command.append('--installable')
        if UNSIGNED_RELEASE:
            command.append('--unsigned-release')
        if REQUIRE_MICROSOFT:
            command.append('--require-microsoft')
        if NUMERIC_VERSION is not None:
            command.extend(('--numeric-version', str(NUMERIC_VERSION)))
        if MICROSOFT_CALENDAR_CLIENT_ID:
            command.extend(('--microsoft-calendar-client-id', MICROSOFT_CALENDAR_CLIENT_ID))
        if MICROSOFT_MAIL_CLIENT_ID:
            command.extend(('--microsoft-mail-client-id', MICROSOFT_MAIL_CLIENT_ID))
        if GOOGLE_CALENDAR:
            command.append('--google-calendar')
        if GOOGLE_DRIVE:
            command.append('--google-drive')
        if GOOGLE_MAIL:
            command.append('--google-mail')
        if LOCAL_LLAMA_LIBRARY:
            command.extend(('--local-llama-library', str(LOCAL_LLAMA_LIBRARY)))
        receipt_out = {
            'status': 'running',
            'command': command,
            'provenance_sha256': core._sha(WORK / 'provenance.json'),
            'gradle_offline': True,
            'sdk_auto_download_disabled': True,
            'sdk_metadata_cleaned_before': cleanup_before,
            'min_sdk': 26,
            'ndk_api': 21,
            'unsigned_release': UNSIGNED_RELEASE,
            'ndk_api_note': 'The reused core is built for API 21; the shell and the Whisper adapter require API 26.',
        }
        if INSTALLABLE:
            receipt_out['release_lint'] = (
                'Skipped for local installation; release lint is not in the pinned offline cache.'
            )
        (WORK / 'package-receipt.json').write_text(json.dumps(receipt_out, indent=2) + '\n')
        with (WORK / 'package.log').open('x') as log:
            result = subprocess.run(
                command, cwd=WORK, env=env, stdout=log, stderr=subprocess.STDOUT, pass_fds=tuple(fds)
            )
        cleanup_after = clean_generated_sdk_metadata()
        receipt_out['sdk_metadata_cleaned_after'] = cleanup_after
        core._verified_inputs()
        drift = [p.name for p in android_paths if core._sha(p) != android_sources[p.name]]
        apks = list(WORK.glob('*.apk'))
        success = result.returncode == 0 and not drift and len(apks) == 1
        certificate = None
        if success and (UNSIGNED_RELEASE or INSTALLABLE or REQUIRE_MICROSOFT):
            try:
                verify_packaged_connections(core.SDK / 'build-tools/35.0.0', apks[0], provenance)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                receipt_out['connection_validation_error'] = str(error)
                success = False
        if success and UNSIGNED_RELEASE:
            from verify_release import apk_identity, unsigned_entries

            build_tools = core.SDK / 'build-tools/35.0.0'
            try:
                unsigned_entries(apks[0])
                identity = apk_identity(build_tools, apks[0])
                release_report = copied / 'build/reports/lint-results-release.xml'
                if not release_report.is_file():
                    raise ValueError('Android release lint report missing')
                success = identity == {
                    'application_id': 'org.myai.assistant',
                    'numeric_version': NUMERIC_VERSION,
                    'min_sdk': 26,
                    'abi': ARCH,
                    'debuggable': False,
                }
                receipt_out.update(
                    identity=identity,
                    release_lint_sha256=core._sha(release_report),
                    debuggable=identity['debuggable'],
                    numeric_version=identity['numeric_version'],
                )
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                receipt_out['release_validation_error'] = str(error)
                success = False
        elif success:
            cert_der = subprocess.check_output(
                [
                    'keytool',
                    '-exportcert',
                    '-keystore',
                    str(signer),
                    '-storepass',
                    'android',
                    '-alias',
                    'androiddebugkey',
                ],
                stderr=subprocess.DEVNULL,
            )
            import hashlib

            certificate = hashlib.sha256(cert_der).hexdigest()
            verified = subprocess.run(
                [str(core.SDK / 'build-tools/35.0.0/apksigner'), 'verify', '--print-certs', str(apks[0])],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            matches = re.findall(r'Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)', verified.stdout)
            badging = subprocess.run(
                [str(core.SDK / 'build-tools/35.0.0/aapt'), 'dump', 'badging', str(apks[0])],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            debuggable = 'application-debuggable' in badging.stdout
            receipt_out['debuggable'] = debuggable
            success = matches == [certificate] and debuggable == (not INSTALLABLE)
            if NUMERIC_VERSION is not None:
                version_match = re.search(r"^package: .*?versionCode='([0-9]+)'", badging.stdout, re.M)
                receipt_out['numeric_version'] = int(version_match.group(1)) if version_match else None
                success = success and receipt_out['numeric_version'] == NUMERIC_VERSION
        receipt_out['expected_signer_certificate_sha256'] = certificate
        receipt_out.update(
            status='succeeded' if success else 'failed',
            exit_code=result.returncode or int(not success),
            source_drift=drift,
            apks={p.name: core._sha(p) for p in apks},
        )
        (WORK / 'package-receipt.json').write_text(json.dumps(receipt_out, indent=2) + '\n')
        return receipt_out['exit_code']
    finally:
        for fd in reversed(fds):
            os.close(fd)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arch', required=True, choices=('x86_64', 'arm64-v8a'))
    parser.add_argument(
        '--work',
        type=Path,
        required=True,
        help='new myai-app-package-* directory under core-build or private /dev/shm scratch',
    )
    parser.add_argument('--numeric-version', type=numeric_version, help='explicit Android version code')
    parser.add_argument(
        '--microsoft-calendar-client-id',
        type=microsoft_client_id,
        help='registered public Microsoft Entra application UUID for Android calendar reading',
    )
    parser.add_argument(
        '--microsoft-mail-client-id',
        type=microsoft_client_id,
        default=os.environ.get('MYAI_ENTRA_APP_ID') or None,
        help='public Microsoft Entra application UUID for Outlook and Calendar (default: MYAI_ENTRA_APP_ID)',
    )
    parser.add_argument(
        '--google-calendar', action='store_true', help='enable native Google Calendar authorization without Gmail'
    )
    parser.add_argument(
        '--google-mail', action='store_true', help='enable native Gmail, Google Calendar and Google Drive authorization'
    )
    for provider in ('google', 'microsoft'):
        parser.add_argument(
            f'--registrierung-{provider}',
            choices=('eigene', 'freigegeben'),
            help=(
                f'whose {provider.capitalize()} registration the built-in client IDs are: eigene (yours) or '
                'freigegeben (MyAI\'s, approved by the provider). Without it the app hides that sign-in button'
            ),
        )
    parser.add_argument(
        '--local-llama-library',
        type=Path,
        help='pinned ABI-specific local model library from platforms/android/local_llama/build.sh',
    )
    parser.add_argument('--google-drive', action='store_true', help='enable native Google Drive backup without Gmail')
    parser.add_argument('--manifest', type=Path, help='manifest for the prepared Android core distribution')
    parser.add_argument(
        '--build-root',
        type=Path,
        default=DEFAULT_BUILD_ROOT,
        help='prepared Linux Android toolchain and native distribution cache',
    )
    parser.add_argument('--package', action='store_true', help='perform offline packaging')
    parser.add_argument('--voice', action='store_true', help='bundle pinned offline Whisper and Thorsten assets')
    parser.add_argument(
        '--brain', action='store_true', help='bundle the native password dialog and pinned SQLCipher driver'
    )
    parser.add_argument(
        '--memory', action='store_true', help='bundle the pinned meaning-search model and its native bridge'
    )
    parser.add_argument(
        '--brain-build-driver', action='store_true', help='build the driver against the verified native distribution'
    )
    for flag, help_text in (
        ('voice-aar', 'Sherpa ONNX AAR'),
        ('voice-thorsten', 'Thorsten voice archive'),
        ('voice-model', 'Whisper model'),
        ('voice-kotlin', 'Kotlin stdlib JAR'),
        ('voice-whisper', 'ABI-specific Whisper library'),
        ('voice-model-card', 'Whisper model card'),
        ('voice-scratch', 'Thorsten Scratch directory'),
        ('voice-espeak-data', 'standalone eSpeak data archive'),
        ('voice-medium', 'retrained Thorsten medium directory'),
        ('voice-runtime', 'source-built Sherpa JNI and Android ONNX Runtime directory'),
        ('brain-driver', 'ABI-specific SQLCipher driver'),
        ('brain-source-archive', 'SQLCipher wrapper source archive'),
    ):
        parser.add_argument('--' + flag, type=Path, help='prepared ' + help_text + ' path')
    parser.add_argument(
        '--isolated-test',
        action='store_true',
        help='use a separate Android app ID and data directory for device acceptance',
    )
    parser.add_argument(
        '--dev-reload',
        action='store_true',
        help='debuggable builds only: run source files pushed by tools/android/dev_sync.py (platforms/android/dev_reload.py)',
    )
    variant = parser.add_mutually_exclusive_group()
    variant.add_argument(
        '--installable',
        action='store_true',
        help='disable Android debugging while retaining the local development signer for updates',
    )
    parser.add_argument(
        '--require-microsoft', action='store_true', help='require Microsoft Calendar and Mail connections'
    )
    variant.add_argument(
        '--unsigned-release',
        action='store_true',
        help='assemble a release and run release lint without loading a signing key',
    )
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.dev_reload and (args.installable or args.unsigned_release):
        # dev_sync.py writes through run-as, which only debuggable builds allow; adb can change those anyway.
        parser.error('--dev-reload is only for debuggable development builds')
    if args.unsigned_release and (args.numeric_version is None or args.isolated_test):
        parser.error('--unsigned-release requires --numeric-version and the product application ID')
    BUILD_ROOT = Path(os.path.abspath(args.build_root))
    voice_options = {
        name: getattr(args, 'voice_' + name)
        for name in (
            'aar',
            'thorsten',
            'model',
            'kotlin',
            'whisper',
            'model_card',
            'scratch',
            'medium',
            'espeak_data',
            'runtime',
        )
    }
    brain_options = {name: getattr(args, 'brain_' + name) for name in ('driver', 'source_archive')}
    if any(value is not None for value in voice_options.values()) and not args.voice:
        parser.error('prepared voice inputs require --voice')
    if sum(choice is not None for choice in (args.voice_thorsten, args.voice_scratch, args.voice_medium)) > 1:
        parser.error('Choose one of --voice-thorsten, --voice-scratch or --voice-medium')
    if args.voice_espeak_data is not None and args.voice_scratch is None and args.voice_medium is None:
        parser.error('--voice-espeak-data requires --voice-scratch or --voice-medium')
    if any(value is not None for value in brain_options.values()) and not args.brain:
        parser.error('prepared SQLCipher inputs require --brain')
    if args.brain_build_driver and (not args.brain or args.brain_driver is not None):
        parser.error('--brain-build-driver requires --brain and cannot be used with --brain-driver')
    VOICE_INPUTS = {name: Path(os.path.abspath(value)) for name, value in voice_options.items() if value is not None}
    BRAIN_INPUTS = {name: Path(os.path.abspath(value)) for name, value in brain_options.items() if value is not None}
    ARCH = args.arch
    VOICE = args.voice
    MEMORY = args.memory
    BRAIN = args.brain
    BRAIN_BUILD_DRIVER = args.brain_build_driver
    ISOLATED_TEST = args.isolated_test
    DEV_RELOAD = args.dev_reload
    INSTALLABLE = args.installable
    UNSIGNED_RELEASE = args.unsigned_release
    REQUIRE_MICROSOFT = args.require_microsoft or args.unsigned_release or (args.installable and not args.isolated_test)
    NUMERIC_VERSION = args.numeric_version
    MICROSOFT_CALENDAR_CLIENT_ID = args.microsoft_calendar_client_id or args.microsoft_mail_client_id
    MICROSOFT_MAIL_CLIENT_ID = args.microsoft_mail_client_id
    if REQUIRE_MICROSOFT and not MICROSOFT_MAIL_CLIENT_ID:
        parser.error(
            'This build requires Microsoft Calendar and Mail: Mail is missing. '
            'Set --microsoft-mail-client-id (or MYAI_ENTRA_APP_ID); '
            'Calendar uses that ID unless --microsoft-calendar-client-id is supplied.'
        )
    GOOGLE_CALENDAR = args.google_calendar or args.google_mail
    GOOGLE_DRIVE = args.google_drive or args.google_mail
    GOOGLE_MAIL = args.google_mail
    REGISTRATION = {'google': args.registrierung_google, 'microsoft': args.registrierung_microsoft}
    for provider, built_in in (
        ('google', GOOGLE_CALENDAR or GOOGLE_DRIVE or GOOGLE_MAIL),
        ('microsoft', MICROSOFT_MAIL_CLIENT_ID or MICROSOFT_CALENDAR_CLIENT_ID),
    ):
        if built_in and not REGISTRATION[provider]:
            print(
                f'Note: no --registrierung-{provider}; the app will not offer the {provider.capitalize()} sign-in '
                'until it is declared.',
                file=sys.stderr,
            )
    LOCAL_LLAMA_LIBRARY = Path(os.path.abspath(args.local_llama_library)) if args.local_llama_library else None
    WORK = Path(os.path.abspath(args.work))
    if args.manifest is not None:
        MANIFEST = Path(os.path.abspath(args.manifest))
    else:
        directory = 'r3' if ARCH == 'x86_64' else 'arm64-r3'
        MANIFEST = ROOT / 'tools/android/inputs' / directory / 'dist-manifest.json'
    try:
        if args.child:
            child()
        elif args.package:
            raise SystemExit(main())
        else:
            print(
                json.dumps(
                    {
                        'status': 'plan_only',
                        'arch': ARCH,
                        'work': str(WORK),
                        'manifest': str(MANIFEST),
                        'build_root': str(BUILD_ROOT),
                        'protected_profile': BRAIN,
                        'isolated_test': ISOLATED_TEST,
                        'dev_reload': DEV_RELOAD,
                        'brain_build_driver': BRAIN_BUILD_DRIVER,
                        'voice_inputs': {k: str(v) for k, v in VOICE_INPUTS.items()},
                        'brain_inputs': {k: str(v) for k, v in BRAIN_INPUTS.items()},
                        'installable': INSTALLABLE,
                        'unsigned_release': UNSIGNED_RELEASE,
                        'require_microsoft': REQUIRE_MICROSOFT,
                        'microsoft_calendar_client_id': MICROSOFT_CALENDAR_CLIENT_ID,
                        'microsoft_mail_client_id': MICROSOFT_MAIL_CLIENT_ID,
                        'google_calendar': GOOGLE_CALENDAR,
                        'google_drive': GOOGLE_DRIVE,
                        'google_mail': GOOGLE_MAIL,
                        'registration': REGISTRATION,
                        'local_llama_library': str(LOCAL_LLAMA_LIBRARY) if LOCAL_LLAMA_LIBRARY else None,
                        'numeric_version': NUMERIC_VERSION,
                        'no_build_started': True,
                    },
                    indent=2,
                )
            )
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print(type(exc).__name__ + ': ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
