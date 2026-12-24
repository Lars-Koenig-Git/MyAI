import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'tools/android/package_app.py'
spec = importlib.util.spec_from_file_location('android_packager', SCRIPT)
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


def test_system_backup_and_device_transfer_exclude_the_local_profile():
    rules = ElementTree.parse(ROOT / 'platforms/android/shell_data_extraction.xml').getroot()
    domains = {
        'root',
        'file',
        'database',
        'sharedpref',
        'external',
        'device_root',
        'device_file',
        'device_database',
        'device_sharedpref',
    }
    assert rules.tag == 'data-extraction-rules'
    assert [section.tag for section in rules] == ['cloud-backup', 'device-transfer']
    for section in rules:
        assert len(section) == len(domains)
        assert all(rule.tag == 'exclude' and rule.attrib.get('path') == '.' for rule in section)
        assert {rule.attrib['domain'] for rule in section} == domains


def test_plan_for_each_abi_does_not_create_work():
    for arch in ('x86_64', 'arm64-v8a'):
        work = ROOT / '.work/android/core-build/myai-app-package-test-plan'
        result = subprocess.run(
            [sys.executable, str(SCRIPT), '--arch', arch, '--work', str(work), '--brain'],
            check=True,
            capture_output=True,
            text=True,
        )
        plan = json.loads(result.stdout)
        assert plan['arch'] == arch and plan['no_build_started'] and plan['protected_profile']
        assert plan['require_microsoft'] is False
        assert not work.exists()


@pytest.mark.skipif(sys.platform != 'linux', reason='Android wheel resolution uses the Linux-only p4a build support')
def test_transport_dependencies_are_pinned_for_both_abis():
    for arch in ('x86_64', 'arm64-v8a'):
        deps, exceptions = packager.dependencies(arch)
        assert {'httpx', 'httpcore', 'httpx2', 'httpcore2', 'certifi', 'mcp'} <= deps.keys()
        assert {(row['parent'], row['requirement'].split('>=', 1)[0]) for row in exceptions} == {
            ('sqlalchemy', 'greenlet'),
            ('mcp', 'jsonschema'),
        }
        assert 'jsonschema' not in deps


@pytest.mark.skipif(sys.platform != 'linux', reason='Android wheel resolution uses the Linux-only p4a build support')
def test_the_pdf_library_is_packaged_and_the_image_library_stays_out():
    assert 'pypdf' in packager.EXTRA_SEEDS and 'pillow' in packager.OMITTED
    for arch in ('x86_64', 'arm64-v8a'):
        deps, _ = packager.dependencies(arch)
        assert deps['pypdf'] == '7.0.0'
        assert 'pillow' not in deps


def test_plan_exposes_prepared_inputs_and_rejects_unused_options(tmp_path):
    work = tmp_path / 'myai-app-package-plan'
    command = [sys.executable, str(SCRIPT), '--arch', 'x86_64', '--work', str(work)]
    result = subprocess.run(
        command
        + [
            '--voice',
            '--voice-model',
            'prepared/model',
            '--voice-scratch',
            'prepared/voice',
            '--voice-espeak-data',
            'prepared/espeak.tar.bz2',
            '--voice-runtime',
            'prepared/runtime',
            '--brain',
            '--brain-driver',
            'prepared/driver',
            '--brain-source-archive',
            'prepared/source',
        ],
        check=True,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    plan = json.loads(result.stdout)
    assert plan['voice_inputs'] == {
        'model': str(tmp_path / 'prepared/model'),
        'scratch': str(tmp_path / 'prepared/voice'),
        'espeak_data': str(tmp_path / 'prepared/espeak.tar.bz2'),
        'runtime': str(tmp_path / 'prepared/runtime'),
    }
    assert plan['brain_inputs'] == {
        'driver': str(tmp_path / 'prepared/driver'),
        'source_archive': str(tmp_path / 'prepared/source'),
    }
    assert not work.exists()
    medium = subprocess.run(
        command + ['--voice', '--voice-medium', 'prepared/medium', '--voice-espeak-data', 'prepared/espeak.tar.bz2'],
        check=True,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert json.loads(medium.stdout)['voice_inputs'] == {
        'medium': str(tmp_path / 'prepared/medium'),
        'espeak_data': str(tmp_path / 'prepared/espeak.tar.bz2'),
    }
    for option in ('--voice-model', '--voice-scratch', '--voice-medium', '--voice-runtime', '--brain-driver'):
        result = subprocess.run(command + [option, 'unused'], capture_output=True, text=True)
        assert result.returncode != 0 and 'require --' in result.stderr
    for options, message in (
        (['--voice-espeak-data', 'unused'], '--voice-espeak-data requires'),
        (['--voice-scratch', 'prepared/voice', '--voice-thorsten', 'unused'], 'Choose one'),
        (['--voice-scratch', 'prepared/voice', '--voice-medium', 'unused'], 'Choose one'),
    ):
        result = subprocess.run(command + ['--voice', *options], capture_output=True, text=True)
        assert result.returncode != 0 and message in result.stderr


def test_clean_source_plan_needs_no_experiment_checkout(tmp_path):
    tools = tmp_path / 'tools/android'
    tools.mkdir(parents=True)
    for name in ('package_app.py', 'p4a_distribution.py', 'brain_assets.py', 'voice_assets.py', 'sdk_metadata.py'):
        shutil.copyfile(SCRIPT.parent / name, tools / name)
    for name in ('source_files.py', 'runtime_docs.py'):
        shutil.copyfile(SCRIPT.parents[1] / name, tmp_path / 'tools' / name)
    work = tmp_path / 'myai-app-package-source-plan'
    command = [sys.executable, str(tools / SCRIPT.name), '--arch', 'x86_64', '--work', str(work)]
    plan = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(plan.stdout)['no_build_started'] is True
    blocked = subprocess.run([*command, '--package'], capture_output=True, text=True)
    assert blocked.returncode == 1
    assert 'prepared Linux Android build environment' in blocked.stderr
    assert not work.exists()


def test_optional_microsoft_callback_binds_one_public_client_and_browser_host(tmp_path, monkeypatch):
    monkeypatch.delenv('MYAI_ENTRA_APP_ID', raising=False)
    client_id = "12345678-1234-4234-a234-123456789abc"
    ns = "{http://schemas.android.com/apk/res/android}"
    template = '''<manifest xmlns:android="http://schemas.android.com/apk/res/android">
<application>
    <activity android:name="org.kivy.android.PythonActivity">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
    </activity>
</application>
</manifest>'''
    manifest = ElementTree.fromstring(packager.add_microsoft_callbacks(template, client_id.upper(), client_id))
    activity = manifest.find('./application/activity')
    assert activity.attrib[ns + 'launchMode'] == 'singleTop'
    callback = activity.findall('intent-filter')[1]
    assert callback.find('action').attrib[ns + 'name'] == 'android.intent.action.VIEW'
    assert callback.find('data').attrib == {ns + 'scheme': 'msal' + client_id, ns + 'host': 'auth'}
    assert len(activity.findall('intent-filter')) == 2
    mail_client = '12345678-1234-4234-a234-123456789def'
    separate = ElementTree.fromstring(packager.add_microsoft_callbacks(template, client_id, mail_client))
    assert {node.attrib[ns + 'scheme'] for node in separate.findall('./application/activity/intent-filter/data')} == {
        'msal' + client_id,
        'msal' + mail_client,
    }
    with pytest.raises(packager.argparse.ArgumentTypeError):
        packager.add_microsoft_callbacks(template, 'auth"')
    work = tmp_path / 'myai-app-package-calendar-plan'
    command = [sys.executable, str(SCRIPT), '--arch', 'x86_64', '--work', str(work)]
    for option, expected in (([], None), (['--microsoft-calendar-client-id', client_id], client_id)):
        result = subprocess.run([*command, *option], check=True, capture_output=True, text=True)
        assert json.loads(result.stdout)['microsoft_calendar_client_id'] == expected
    plan = subprocess.run(
        [*command, '--microsoft-mail-client-id', mail_client], check=True, capture_output=True, text=True
    )
    assert json.loads(plan.stdout)['microsoft_mail_client_id'] == mail_client
    assert json.loads(plan.stdout)['microsoft_calendar_client_id'] == mail_client
    plan = subprocess.run(
        [*command, '--microsoft-mail-client-id', mail_client, '--microsoft-calendar-client-id', client_id],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(plan.stdout)['microsoft_calendar_client_id'] == client_id
    monkeypatch.setenv('MYAI_ENTRA_APP_ID', mail_client)
    normal = subprocess.run(command, check=True, capture_output=True, text=True)
    assert json.loads(normal.stdout)['microsoft_mail_client_id'] == mail_client
    assert json.loads(normal.stdout)['microsoft_calendar_client_id'] == mail_client
    override = subprocess.run(
        [*command, '--microsoft-mail-client-id', client_id], check=True, capture_output=True, text=True
    )
    assert json.loads(override.stdout)['microsoft_mail_client_id'] == client_id
    assert not work.exists()


def test_microsoft_release_contract_requires_both_ids_but_development_is_optional(tmp_path, monkeypatch):
    monkeypatch.delenv('MYAI_ENTRA_APP_ID', raising=False)
    client_id = '12345678-1234-4234-a234-123456789abc'
    command = [sys.executable, str(SCRIPT), '--arch', 'x86_64', '--work', str(tmp_path / 'myai-app-package-plan')]
    assert subprocess.run(command, capture_output=True, text=True).returncode == 0
    cases = (
        (['--unsigned-release', '--numeric-version', '1'], 'Microsoft Calendar and Mail'),
        (
            ['--unsigned-release', '--numeric-version', '1', '--microsoft-calendar-client-id', client_id],
            'Mail is missing',
        ),
        (['--installable'], 'Microsoft Calendar and Mail'),
        (['--installable', '--microsoft-calendar-client-id', client_id], 'Mail is missing'),
        (['--require-microsoft'], 'Microsoft Calendar and Mail'),
        (
            ['--require-microsoft', '--microsoft-calendar-client-id', client_id],
            'Mail is missing',
        ),
    )
    for options, message in cases:
        result = subprocess.run([*command, *options], capture_output=True, text=True)
        assert result.returncode != 0 and message in result.stderr
        assert 'Calendar is missing' not in result.stderr

    isolated = subprocess.run(
        [*command, '--installable', '--isolated-test'], check=True, capture_output=True, text=True
    )
    isolated_plan = json.loads(isolated.stdout)
    assert isolated_plan['require_microsoft'] is False
    assert isolated_plan['isolated_test'] is True

    for options in (
        ['--installable', '--microsoft-mail-client-id', client_id],
        ['--unsigned-release', '--numeric-version', '1', '--microsoft-mail-client-id', client_id],
    ):
        plan = json.loads(subprocess.run([*command, *options], check=True, capture_output=True, text=True).stdout)
        assert plan['require_microsoft'] is True
        assert plan['microsoft_mail_client_id'] == client_id
        assert plan['microsoft_calendar_client_id'] == client_id


def _load_android_main():
    main_path = ROOT / 'platforms/android/main.py'
    main_spec = importlib.util.spec_from_file_location('android_host_main_contract_test', main_path)
    android_main = importlib.util.module_from_spec(main_spec)
    main_spec.loader.exec_module(android_main)
    return android_main


def test_android_start_enforces_microsoft_and_google_contract_and_reuses_result(tmp_path, monkeypatch):
    android_main = _load_android_main()
    client_id = '12345678-1234-4234-a234-123456789abc'
    mail_id = '12345678-1234-4234-a234-123456789def'
    base_contract = {
        'microsoft_calendar_client_id': client_id,
        'microsoft_mail_client_id': mail_id,
        'google_calendar': False,
        'google_drive': False,
        'google_mail': False,
    }
    (tmp_path / 'android_promised_connections.json').write_text(json.dumps(base_contract), encoding='ascii')
    (tmp_path / 'android_microsoft_calendar_client_id').write_text(client_id, encoding='ascii')
    with pytest.raises(ValueError, match='Promised Microsoft mail client ID is missing'):
        android_main.load_promised_connections(tmp_path)

    (tmp_path / 'android_microsoft_mail_client_id').write_text(mail_id, encoding='ascii')
    (tmp_path / 'android_microsoft_calendar_client_id').unlink()
    with pytest.raises(ValueError, match='Promised Microsoft calendar client ID is missing'):
        android_main.load_promised_connections(tmp_path)

    (tmp_path / 'android_microsoft_calendar_client_id').write_text(client_id, encoding='ascii')
    for feature in ('calendar', 'drive', 'mail'):
        promised = {**base_contract, f'google_{feature}': True}
        (tmp_path / 'android_promised_connections.json').write_text(json.dumps(promised), encoding='ascii')
        with pytest.raises(ValueError, match=f'Android Google {feature} differs'):
            android_main.load_promised_connections(tmp_path)

        marker = tmp_path / f'android_google_{feature}'
        marker.write_text('0', encoding='ascii')
        with pytest.raises(ValueError, match=f'Invalid Google {feature} marker'):
            android_main.load_promised_connections(tmp_path)

        marker.write_text('1', encoding='ascii')
        loaded = android_main.load_promised_connections(tmp_path)
        assert loaded[f'google_{feature}'] is True

        (tmp_path / 'android_promised_connections.json').write_text(json.dumps(base_contract), encoding='ascii')
        with pytest.raises(ValueError, match=f'Android Google {feature} differs'):
            android_main.load_promised_connections(tmp_path)
        marker.unlink()

    # Verify run() uses the validated return value directly instead of re-reading android_google_*.
    import types

    app_root = tmp_path / 'app'
    files_dir = tmp_path / 'files'
    app_root.mkdir()
    (files_dir / 'myai-data').mkdir(parents=True)
    for env_key in (
        'MYAI_RUNTIME',
        'MYAI_PORT',
        'MYAI_TICKET',
        'MYAI_ANDROID_MICROSOFT_CALENDAR_CLIENT_ID',
        'MYAI_ANDROID_MICROSOFT_MAIL_CLIENT_ID',
        'MYAI_ANDROID_GOOGLE_CALENDAR',
        'MYAI_ANDROID_GOOGLE_DRIVE',
        'MYAI_ANDROID_GOOGLE_MAIL',
        'MYAI_ANDROID_REGISTRATION_GOOGLE',
        'MYAI_ANDROID_REGISTRATION_MICROSOFT',
        'MYAI_ANDROID_LLAMA_LIB',
        'MYAI_ANDROID_MODEL_DIR',
        'MYAI_ANDROID_NATIVE_LIBS',
        'MYAI_ANDROID_VOICE',
    ):
        monkeypatch.delenv(env_key, raising=False)
        monkeypatch.setenv(env_key, '')
        monkeypatch.delenv(env_key, raising=False)
    full_contract = {**base_contract, 'google_calendar': True, 'google_drive': True, 'google_mail': True}
    (app_root / 'android_promised_connections.json').write_text(json.dumps(full_contract), encoding='ascii')
    (app_root / 'android_microsoft_calendar_client_id').write_text(client_id, encoding='ascii')
    (app_root / 'android_microsoft_mail_client_id').write_text(mail_id, encoding='ascii')
    for feature in ('calendar', 'drive', 'mail'):
        (app_root / f'android_google_{feature}').write_text('1', encoding='ascii')

    real_loader = android_main.load_promised_connections

    def loader_and_unlink(root):
        result = real_loader(root)
        for feature in ('calendar', 'drive', 'mail'):
            (Path(root) / f'android_google_{feature}').unlink()
        return result

    monkeypatch.setattr(android_main, 'load_promised_connections', loader_and_unlink)
    fake_sock = types.SimpleNamespace(close=lambda: None)
    observed = {}

    class FakeServer:
        def __init__(self, config):
            self.started = True
            self.should_exit = False
            observed['config'] = config

        async def serve(self, sockets=None):
            return None

    fake_app = types.SimpleNamespace(state=types.SimpleNamespace(redeem_profile_signin=None))
    monkeypatch.setitem(
        sys.modules,
        'myai.app.configuration',
        types.SimpleNamespace(local_environment=lambda data, port: {'MYAI_PORT': str(port)}),
    )
    monkeypatch.setitem(
        sys.modules,
        'myai.app.brain_database',
        types.SimpleNamespace(UnlockCancelled=type('UnlockCancelled', (Exception,), {})),
    )
    monkeypatch.setitem(sys.modules, 'shell_port', types.SimpleNamespace(bind_stable=lambda p: (fake_sock, 18765)))
    monkeypatch.setitem(
        sys.modules,
        'shell_capability',
        types.SimpleNamespace(
            guard=lambda app, cap, google_drive=False: observed.setdefault('guard_drive', google_drive)
        ),
    )
    monkeypatch.setitem(sys.modules, 'myai.app.profile_signin', types.SimpleNamespace(TICKET_ENV='MYAI_TICKET'))
    starts = []
    monkeypatch.setitem(
        sys.modules, 'myai.app.server', types.SimpleNamespace(create_app=lambda: starts.append(1) or fake_app)
    )
    monkeypatch.setitem(
        sys.modules,
        'uvicorn',
        types.SimpleNamespace(Config=lambda *a, **kw: None, Server=FakeServer),
    )
    captured_ready = {}
    real_write_private = android_main.write_private

    def capture_write(path, value):
        if Path(path).name == 'ready.json':
            captured_ready.update(value)
        real_write_private(path, value)

    monkeypatch.setattr(android_main, 'write_private', capture_write)
    android_main.run(app_root, files_dir)
    assert starts == [1]  # Android starts MyAI once, through the one start function
    assert observed['guard_drive'] is True
    assert captured_ready['microsoft_calendar_client_id'] == client_id
    assert captured_ready['microsoft_mail_client_id'] == mail_id
    assert captured_ready['google_calendar_client'] is True
    assert captured_ready['google_drive_backup'] is True
    assert captured_ready['google_mail_client'] is True
    assert 'connections' not in captured_ready


def test_check_app_reads_contract_from_private_tar_and_rejects_corrupt_zips(tmp_path, monkeypatch):
    from zipfile import ZipFile

    check_path = ROOT / 'tools/android/check_app.py'
    check_spec = importlib.util.spec_from_file_location('android_check_app_contract_test', check_path)
    check_app = importlib.util.module_from_spec(check_spec)
    check_spec.loader.exec_module(check_app)
    apk_path = tmp_path / 'callback.apk'
    cal_id = '12345678-1234-4234-a234-123456789abc'
    mail_id = '12345678-1234-4234-a234-123456789def'

    def write_apk(entries):
        private = io.BytesIO()
        with tarfile.open(fileobj=private, mode='w') as archive:
            for name, payload in entries.items():
                item = tarfile.TarInfo(name)
                item.size = len(payload)
                archive.addfile(item, io.BytesIO(payload))
        with ZipFile(apk_path, 'w') as apk:
            apk.writestr('AndroidManifest.xml', b'synthetic manifest')
            apk.writestr('assets/private.tar', private.getvalue())

    def build_manifest(*ids):
        filters = ''.join(
            f'''      E: intent-filter
        E: action
          A: android:name(0x01010003)="android.intent.action.VIEW"
        E: category
          A: android:name(0x01010003)="android.intent.category.DEFAULT"
        E: category
          A: android:name(0x01010003)="android.intent.category.BROWSABLE"
        E: data
          A: android:scheme(0x01010003)="msal{cid}"
          A: android:host(0x01010003)="auth"
'''
            for cid in ids
        )
        return (
            'E: manifest\n'
            '  E: application\n'
            '    E: activity\n'
            '      A: android:name(0x01010003)="org.kivy.android.PythonActivity"\n'
            '      A: android:launchMode(0x0101001d)=(type 0x10)0x1\n' + filters
        )

    verify_release_mod = sys.modules['verify_release']
    manifest = build_manifest(cal_id)
    monkeypatch.setattr(verify_release_mod, '_command', lambda *args: manifest)
    write_apk({'android_microsoft_calendar_client_id': cal_id.encode()})
    assert (
        check_app.packaged_callback_checks(Path('/sdk'), apk_path, microsoft_calendar=True)[
            'microsoft_calendar_client_id'
        ]
        == cal_id
    )
    with pytest.raises(ValueError, match='Microsoft mail callback ID is missing'):
        check_app.packaged_callback_checks(Path('/sdk'), apk_path, microsoft_mail=True)

    manifest = build_manifest(cal_id, mail_id)

    contract = {
        'microsoft_calendar_client_id': cal_id,
        'microsoft_mail_client_id': mail_id,
        'google_calendar': False,
        'google_drive': True,
        'google_mail': False,
    }
    write_apk(
        {
            'android_microsoft_calendar_client_id': cal_id.encode(),
            'android_microsoft_mail_client_id': mail_id.encode(),
            'android_google_drive': b'1',
            'android_promised_connections.json': json.dumps(contract).encode('ascii'),
        }
    )
    assert check_app.google_drive_packaged(apk_path) is True
    assert (
        check_app.packaged_callback_checks(Path('/sdk'), apk_path, google_drive=True)['microsoft_mail_client_id']
        == mail_id
    )
    with pytest.raises(ValueError, match='Google mail is not packaged'):
        check_app.packaged_callback_checks(Path('/sdk'), apk_path, google_mail=True)

    # check_app.run() automatically enables both Microsoft callbacks from private.tar.
    test_apk = tmp_path / 'test.apk'
    test_apk.write_bytes(b'test')
    work_dir = tmp_path / 'work'
    work_dir.mkdir()
    work_dir_gmail = tmp_path / 'work-gmail'
    work_dir_gmail.mkdir()
    work_dirs = iter([work_dir, work_dir_gmail])
    monkeypatch.setattr(check_app.base, 'host_resources', lambda: {})
    monkeypatch.setattr(check_app.base, 'verify_inputs', lambda: {})
    monkeypatch.setattr(check_app.base, 'prepare_work', lambda base_dir: next(work_dirs))
    monkeypatch.setattr(
        check_app.base,
        'bwrap_command',
        lambda w: [
            'bwrap',
            '--ro-bind',
            str(Path(check_app.base.__file__).resolve()),
            '/opt/controller.py',
            'a',
            'b',
            'c',
            'd',
        ],
    )
    monkeypatch.setattr(check_app, 'validate_scratch_root', lambda p: tmp_path)
    captured = {}

    def fake_run(cmd, **kwargs):
        if 'apksigner' in str(cmd[0]):
            return subprocess.CompletedProcess(
                cmd, 0, stdout='Signer #1 certificate SHA-256 digest: ' + 'a' * 64, stderr=''
            )
        captured['cmd'] = cmd
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({'runtime_probe': {'status': 'passed'}}) + '\n', stderr=''
        )

    monkeypatch.setattr(check_app.subprocess, 'run', fake_run)
    rc = check_app.run(
        apk_path,
        check_app.digest(apk_path),
        test_apk,
        check_app.digest(test_apk),
        scratch_root=tmp_path,
    )
    assert rc == 0
    assert '--microsoft-calendar-callback' in captured['cmd']
    assert '--microsoft-mail-callback' in captured['cmd']

    # When Google Mail is packaged alongside Microsoft, auto-activation leaves --microsoft-mail-callback off.
    gmail_contract = {**contract, 'google_mail': True}
    write_apk(
        {
            'android_microsoft_calendar_client_id': cal_id.encode(),
            'android_microsoft_mail_client_id': mail_id.encode(),
            'android_google_drive': b'1',
            'android_google_mail': b'1',
            'android_promised_connections.json': json.dumps(gmail_contract).encode('ascii'),
        }
    )
    rc = check_app.run(
        apk_path,
        check_app.digest(apk_path),
        test_apk,
        check_app.digest(test_apk),
        scratch_root=tmp_path,
    )
    assert rc == 0
    assert '--microsoft-calendar-callback' in captured['cmd']
    assert '--microsoft-mail-callback' not in captured['cmd']

    apk_path.write_bytes(b'corrupt zip')
    with pytest.raises(ValueError, match='Could not read assets/private.tar'):
        check_app.packaged_callback_checks(Path('/sdk'), apk_path)
    with pytest.raises(ValueError, match='Could not read assets/private.tar'):
        check_app.google_drive_packaged(apk_path)


@pytest.mark.parametrize('mode', ['unsigned_release', 'installable', 'debug'])
def test_package_app_runs_verify_connections_for_product_modes(tmp_path, monkeypatch, mode):
    import types

    build_root = tmp_path / 'core-build'
    sdk = build_root / 'sdk'
    (sdk / 'build-tools/35.0.0').mkdir(parents=True)
    shared = build_root / 'shared'
    own = build_root / 'own'
    dist = shared / 'p4a/dists/myai-product'
    (dist / '_python_bundle__x86_64/_python_bundle/modules').mkdir(parents=True)
    (dist / '_python_bundle__x86_64/_python_bundle/site-packages/certifi').mkdir(parents=True)
    (dist / '_python_bundle__x86_64/_python_bundle/site-packages/certifi/cacert.pem').write_text('pem')
    (dist / '_python_bundle__x86_64/_python_bundle/modules/_ssl.cpython-313.so').write_bytes(b'ssl')
    (dist / '_python_bundle__x86_64/_python_bundle/modules/pyexpat.cpython-313.so').write_bytes(b'xml')
    (dist / 'libs/x86_64').mkdir(parents=True)
    (dist / 'libs/x86_64/libssl.so').write_bytes(b'ssl')
    (dist / 'libs/x86_64/libcrypto.so').write_bytes(b'crypto')
    (dist / 'templates').mkdir(parents=True)
    template = dist / 'templates/AndroidManifest.tmpl.xml'
    template_text = (
        '<manifest>\n'
        '    <application android:label="@string/app_name" {% if debug %}android:debuggable="true"{% endif %}>\n'
        '    <activity android:name="org.kivy.android.PythonActivity">\n'
        '                <category android:name="android.intent.category.LAUNCHER" />\n'
        '            </intent-filter>\n'
        '    </activity>\n'
        '    </application>\n'
        '</manifest>\n'
    )
    template.write_text(template_text)
    gradle_tmpl = dist / 'templates/build.tmpl.gradle'
    gradle_tmpl.write_text('plugins {}\nandroid {\n}\n')
    gradlew = dist / 'gradlew'
    gradlew.write_text('#!/usr/bin/env bash\nexec gradle\n')
    (dist / 'local.properties').write_text('sdk.dir=/old\n')
    (dist / 'build.py').write_text('# build\n')
    java_rel = Path('src/main/java/org/kivy/android/PythonActivity.java')
    (dist / java_rel).parent.mkdir(parents=True)
    (dist / java_rel).write_text('// java\n')

    shared.mkdir(parents=True, exist_ok=True)
    own.mkdir(parents=True, exist_ok=True)
    (shared / '.lock').write_text('')
    (own / '.lock').write_text('')
    receipt_path = own / 'build-receipt.json'
    receipt_path.write_text(json.dumps({'product_native_pins': {'pin': '1'}, 'rust_sysroot': str(tmp_path)}))
    import hashlib

    def sha(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    manifest_path = tmp_path / 'dist-manifest.json'
    manifest_path.write_text(json.dumps({'receipt_sha256': sha(receipt_path)}))
    work = tmp_path / f'myai-app-package-{mode}'
    signer = tmp_path / 'debug.keystore'
    signer.write_bytes(b'keystore')

    fake_core = types.SimpleNamespace(
        CORE=build_root,
        SDK=sdk,
        HOST=build_root,
        TOOLCHAIN=build_root,
        PYTHON=sys.executable,
        ARCH_TARGETS={'x86_64': 'x86_64-linux-android'},
        _native_for=lambda arch: shared,
        _check_paths=lambda p: None,
        _sha=sha,
        _check_sources=lambda: None,
        _verified_inputs=lambda: None,
        _local_sdk_apis=lambda s: None,
        _check_host=lambda r, s, t: (None, {}),
        provision=types.SimpleNamespace(_no_symlink_parents=lambda p: None),
    )
    fake_product = types.SimpleNamespace(DIST='myai-product', PINS={'pin': '1'}, native=lambda arch: own)
    fake_product_package = types.SimpleNamespace(
        SITE=tmp_path,
        check_product_dist=lambda *a, **kw: {},
        app_sources=lambda *a, **kw: {},
        collect_pure=lambda *a, **kw: {},
    )
    fake_runtime = types.SimpleNamespace(
        JAVA=str(java_rel),
        KNOWN={'templates/AndroidManifest.tmpl.xml': sha(template), 'gradlew': sha(gradlew)},
        check_receipt=lambda r, a: None,
        inventory=lambda p: {},
        fix_sdk_dir=lambda p, s: {},
        fix_java=lambda p: {'modified_sha256': sha(p)},
        fix_android_helpers=lambda p: {},
        fix_build=lambda p: {},
    )
    fake_patch = types.SimpleNamespace(apply=lambda p, digest: {})
    fake_spec = types.SimpleNamespace(loader=types.SimpleNamespace(exec_module=lambda mod: None))
    fake_notices = types.SimpleNamespace(__file__=str(tmp_path / 'notices.py'), stage=lambda *a, **kw: {})
    Path(fake_notices.__file__).write_text('')

    monkeypatch.setattr(packager, 'load_build_support', lambda: None)
    monkeypatch.setattr(packager.sys, 'prefix', str(ROOT / '.venv'))
    monkeypatch.setattr(packager, 'core', fake_core, raising=False)
    monkeypatch.setattr(packager, 'product', fake_product, raising=False)
    monkeypatch.setattr(packager, 'product_package', fake_product_package, raising=False)
    monkeypatch.setattr(packager, 'runtime', fake_runtime, raising=False)
    monkeypatch.setattr(packager, 'check_work_path', lambda w: None)
    monkeypatch.setattr(packager, 'source_files', lambda root: [])
    monkeypatch.setattr(packager, 'dependencies', lambda arch: ({}, []))
    monkeypatch.setattr(packager, 'clean_generated_sdk_metadata', lambda: [])
    monkeypatch.setattr(packager, 'development_signer', lambda: signer)
    monkeypatch.setattr(packager.runtime_docs, 'check', lambda *a, **kw: None)
    monkeypatch.setattr(packager.importlib.util, 'spec_from_file_location', lambda *a, **kw: fake_spec)
    monkeypatch.setattr(packager.importlib.util, 'module_from_spec', lambda spec: fake_patch)
    monkeypatch.setitem(sys.modules, 'package_notices', fake_notices)

    client_id = '12345678-1234-4234-a234-123456789abc'
    is_release = mode == 'unsigned_release'
    is_installable = mode == 'installable'
    monkeypatch.setattr(packager, 'WORK', work)
    monkeypatch.setattr(packager, 'ARCH', 'x86_64')
    monkeypatch.setattr(packager, 'MANIFEST', manifest_path)
    monkeypatch.setattr(packager, 'BUILD_ROOT', build_root)
    monkeypatch.setattr(packager, 'VOICE', False)
    monkeypatch.setattr(packager, 'BRAIN', False)
    monkeypatch.setattr(packager, 'MEMORY', False)
    monkeypatch.setattr(packager, 'BRAIN_BUILD_DRIVER', False)
    monkeypatch.setattr(packager, 'ISOLATED_TEST', False)
    monkeypatch.setattr(packager, 'DEV_RELOAD', False)
    monkeypatch.setattr(packager, 'INSTALLABLE', is_installable)
    monkeypatch.setattr(packager, 'UNSIGNED_RELEASE', is_release)
    monkeypatch.setattr(packager, 'REQUIRE_MICROSOFT', is_release or is_installable)
    monkeypatch.setattr(packager, 'NUMERIC_VERSION', 123 if is_release else None)
    monkeypatch.setattr(packager, 'MICROSOFT_CALENDAR_CLIENT_ID', client_id if (is_release or is_installable) else None)
    monkeypatch.setattr(packager, 'MICROSOFT_MAIL_CLIENT_ID', client_id if (is_release or is_installable) else None)
    monkeypatch.setattr(packager, 'GOOGLE_CALENDAR', False)
    monkeypatch.setattr(packager, 'GOOGLE_DRIVE', False)
    monkeypatch.setattr(packager, 'GOOGLE_MAIL', False)
    monkeypatch.setattr(packager, 'LOCAL_LLAMA_LIBRARY', None)

    verify_calls = []

    def fake_verify_connections(build_tools, apk, provenance, *, require_microsoft=True):
        verify_calls.append((build_tools, apk, require_microsoft, provenance['microsoft_mail_client_id']))
        return {'microsoft_calendar': True, 'microsoft_mail': True}

    import tools.android.verify_release as vr

    monkeypatch.setitem(sys.modules, 'verify_release', vr)
    monkeypatch.setattr(vr, 'verify_connections', fake_verify_connections)
    monkeypatch.setattr(vr, 'unsigned_entries', lambda apk: {})
    monkeypatch.setattr(
        vr,
        'apk_identity',
        lambda bt, apk: {
            'application_id': 'org.myai.assistant',
            'numeric_version': 123,
            'min_sdk': 26,
            'abi': 'x86_64',
            'debuggable': False,
        },
    )

    def fake_subprocess_run(cmd, **kwargs):
        if Path(cmd[0]).resolve() == Path(sys.executable).resolve():
            (work / 'app.apk').write_bytes(b'fake-apk')
            if is_release:
                lint_report = work / 'p4a/dists/myai-product/build/reports/lint-results-release.xml'
                lint_report.parent.mkdir(parents=True, exist_ok=True)
                lint_report.write_text('<issues/>')
            return subprocess.CompletedProcess(cmd, 0)
        if 'apksigner' in str(cmd[0]):
            return subprocess.CompletedProcess(
                cmd, 0, stdout='Signer #1 certificate SHA-256 digest: ' + hashlib.sha256(b'cert').hexdigest(), stderr=''
            )
        if 'aapt' in str(cmd[0]):
            return subprocess.CompletedProcess(
                cmd, 0, stdout='' if is_installable else 'application-debuggable', stderr=''
            )
        raise AssertionError(f'Unexpected subprocess.run: {cmd}')

    monkeypatch.setattr(packager.subprocess, 'run', fake_subprocess_run)
    monkeypatch.setattr(packager.subprocess, 'check_output', lambda *a, **kw: b'cert')

    assert packager.main() == 0
    if is_release or is_installable:
        assert len(verify_calls) == 1
        assert verify_calls[0][2] is True
        assert verify_calls[0][3] == client_id
        promised = json.loads((work / 'app/android_promised_connections.json').read_text(encoding='ascii'))
        assert promised['microsoft_calendar_client_id'] == client_id
        assert promised['microsoft_mail_client_id'] == client_id
        assert 'promised_connections' not in json.loads((work / 'provenance.json').read_text())

        # A connection verification failure marks the build failed.
        shutil.rmtree(work)
        monkeypatch.setattr(
            vr,
            'verify_connections',
            lambda *a, **kw: (_ for _ in ()).throw(ValueError('Missing android_promised_connections.json')),
        )
        assert packager.main() == 1
        receipt = json.loads((work / 'package-receipt.json').read_text())
        assert receipt['status'] == 'failed'
        assert 'Missing android_promised_connections.json' in receipt['connection_validation_error']
    else:
        assert verify_calls == []


def test_the_qr_sign_in_link_opens_the_one_running_myai():
    ns = "{http://schemas.android.com/apk/res/android}"
    template = '''<manifest xmlns:android="http://schemas.android.com/apk/res/android">
<application>
    <activity android:name="org.kivy.android.PythonActivity">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
    </activity>
</application>
</manifest>'''
    client_id = "12345678-1234-4234-a234-123456789abc"
    for text in (template, packager.add_microsoft_callbacks(template, client_id)):
        manifest = ElementTree.fromstring(packager.add_join_link(text))
        activity = manifest.find('./application/activity')
        assert activity.attrib[ns + 'launchMode'] == 'singleTop'  # once, also with the Microsoft callbacks
        links = [f for f in activity.findall('intent-filter') if f.find('data') is not None]
        join = [f for f in links if f.find('data').attrib.get(ns + 'scheme') == 'myai']
        assert len(join) == 1
        assert join[0].find('data').attrib == {ns + 'scheme': 'myai', ns + 'host': 'anmelden'}
        assert join[0].find('action').attrib[ns + 'name'] == 'android.intent.action.VIEW'
        assert {c.attrib[ns + 'name'] for c in join[0].findall('category')} == {
            'android.intent.category.DEFAULT',
            'android.intent.category.BROWSABLE',
        }
    with pytest.raises(ValueError):
        packager.add_join_link('<manifest/>')


def test_google_mail_package_is_opt_in_and_includes_authorization_dependencies(tmp_path, monkeypatch):
    work = tmp_path / 'myai-app-package-mail-plan'
    command = [sys.executable, str(SCRIPT), '--arch', 'x86_64', '--work', str(work)]
    default = subprocess.run(command, check=True, capture_output=True, text=True)
    enabled = subprocess.run([*command, '--google-mail'], check=True, capture_output=True, text=True)
    calendar_only = subprocess.run([*command, '--google-calendar'], check=True, capture_output=True, text=True)
    assert json.loads(default.stdout)['google_mail'] is False
    assert json.loads(default.stdout)['google_calendar'] is False
    assert json.loads(default.stdout)['google_drive'] is False
    assert json.loads(enabled.stdout)['google_mail'] is True
    assert json.loads(enabled.stdout)['google_calendar'] is True
    assert json.loads(enabled.stdout)['google_drive'] is True
    assert json.loads(calendar_only.stdout)['google_calendar'] is True
    assert json.loads(calendar_only.stdout)['google_mail'] is False
    assert json.loads(calendar_only.stdout)['google_drive'] is False
    assert not work.exists()

    import types

    p4a = types.ModuleType('pythonforandroid')
    build = types.ModuleType('pythonforandroid.build')
    p4a.build = build
    monkeypatch.setitem(sys.modules, 'pythonforandroid', p4a)
    monkeypatch.setitem(sys.modules, 'pythonforandroid.build', build)
    monkeypatch.setenv('MYAI_FULLHOST_PACKAGE_CHILD', '1')
    monkeypatch.setattr(packager, 'load_build_support', lambda: None)
    monkeypatch.setattr(packager.sys, 'prefix', str(ROOT / '.venv'))
    monkeypatch.setattr(
        packager,
        'core',
        types.SimpleNamespace(_audit_exec=lambda *args: None, _local_sdk_apis=lambda: None, SDK=tmp_path),
        raising=False,
    )
    monkeypatch.setattr(packager, 'product', types.SimpleNamespace(DIST='synthetic'), raising=False)
    monkeypatch.setattr(packager, 'WORK', work)
    monkeypatch.setattr(packager, 'ARCH', 'x86_64')
    monkeypatch.setattr(packager, 'GOOGLE_MAIL', True)
    monkeypatch.setattr(packager, 'GOOGLE_CALENDAR', False)
    monkeypatch.setattr(packager, 'GOOGLE_DRIVE', False)
    monkeypatch.setattr(packager, 'VOICE', False)
    captured = []
    monkeypatch.setattr(packager.runpy, 'run_module', lambda *args, **kwargs: captured.extend(sys.argv))
    monkeypatch.setattr(sys, 'argv', [])
    monkeypatch.setattr(sys, 'addaudithook', lambda hook: None)
    packager.child()
    assert '--depend=' + packager.GOOGLE_PLAY_AUTH in captured
    assert '--depend=' + packager.KOTLIN_STDLIB in captured


def _patched_activity(tmp_path):
    """The activity adapter applied to a stand-in made of exactly the parts it replaces."""
    import ast
    import hashlib

    source = ROOT / 'platforms/android/patch_activity.py'
    olds = [
        node.args[0].value
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'replace' and len(node.args) == 2
    ]
    original = '\n'.join(olds) + '\n'
    path = tmp_path / 'PythonActivity.java'
    path.write_text(original)
    spec = importlib.util.spec_from_file_location('myai_patch_activity_probe', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.apply(path, hashlib.sha256(original.encode()).hexdigest())
    return path.read_text()


def test_a_qr_link_from_the_recent_apps_is_old_and_one_from_a_camera_task_goes_to_myai(tmp_path):
    java = _patched_activity(tmp_path)
    create = java[java.index('Intent initialIntent = getIntent();') : java.index('if (mPythonThread != null)')]
    # Reopened from „Zuletzt verwendet“ or restored: the link is dropped, nothing is offered.
    history = create.index('FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY')
    assert 'savedInstanceState != null' in create[: history + 60]
    assert create.index('initialIntent.setData(null);') < create.index('BrainUnlock.offerLink(this, initialIntent)')
    # Inside the camera's task: passed on to MyAI's own task, where an open dialog gets it.
    forward = create[create.index('!isTaskRoot()') : create.index('BrainUnlock.offerLink(this, initialIntent)')]
    for part in (
        'FLAG_ACTIVITY_NEW_TASK',
        'FLAG_ACTIVITY_CLEAR_TOP',
        'FLAG_ACTIVITY_SINGLE_TOP',
        'finish();',
        'return;',
    ):
        assert part in forward
    assert forward.index('super.onCreate(savedInstanceState);') < forward.index('startActivity(')
    assert 'BrainUnlock.offerLink' not in forward
    # The forwarding copy must not end the process that the real MyAI runs in.
    assert 'if (isFinishing() && !forwarding) android.os.Process.killProcess' in java
    # A link that reaches the running MyAI goes to the sign-in dialog before anything else.
    new_intent = java[java.index('protected void onNewIntent(Intent intent) {') :]
    assert new_intent.index('BrainUnlock.offerLink(this, intent)') < new_intent.index('shellView.onNewIntent(intent)')


def test_android_registration_marker_says_whose_client_ids_are_built_in_for_each_provider(tmp_path):
    android_main = _load_android_main()
    base = {
        'google_calendar': False,
        'google_drive': False,
        'google_mail': False,
        'microsoft_calendar_client_id': None,
        'microsoft_mail_client_id': None,
    }
    both = {**base, 'google_mail': True, 'microsoft_mail_client_id': '12345678-1234-4234-a234-123456789abc'}
    assert android_main.load_registration(tmp_path, base) == {'google': None, 'microsoft': None}
    # Client IDs without a declaration: the app hides that provider's „Mit … anmelden“, the other one is unaffected.
    assert android_main.load_registration(tmp_path, both) == {'google': 'pending', 'microsoft': 'pending'}
    (tmp_path / 'android_registration_google').write_text('eigene', encoding='ascii')
    assert android_main.load_registration(tmp_path, both) == {'google': 'eigene', 'microsoft': 'pending'}
    (tmp_path / 'android_registration_microsoft').write_text('freigegeben', encoding='ascii')
    assert android_main.load_registration(tmp_path, both) == {'google': 'eigene', 'microsoft': 'freigegeben'}
    (tmp_path / 'android_registration_google').write_text('ja', encoding='ascii')
    with pytest.raises(ValueError, match='registration marker'):
        android_main.load_registration(tmp_path, both)
