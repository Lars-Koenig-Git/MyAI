import json
from io import BytesIO
from pathlib import Path
import subprocess
import tarfile
from zipfile import ZipFile

import pytest

from tools.android import verify_release


IDENTITY = {
    'application_id': 'org.myai.assistant',
    'numeric_version': 10292,
    'min_sdk': 26,
    'abi': 'x86_64',
    'debuggable': False,
}
CALENDAR_ID = '12345678-1234-4234-a234-123456789abc'
MAIL_ID = '12345678-1234-4234-a234-123456789def'
PROVENANCE = {
    'microsoft_calendar_client_id': CALENDAR_ID,
    'microsoft_mail_client_id': MAIL_ID,
    'google_calendar': False,
    'google_drive': False,
    'google_mail': False,
}


REAL_APPROVAL = verify_release._require_approved


@pytest.fixture(autouse=True)
def _registrations_are_approved(monkeypatch):
    """These tests are about the package itself; the approval of the registrations has its own tests below."""
    monkeypatch.setattr(verify_release, '_require_approved', lambda provenance: None)


def manifest_tree(
    *,
    calendar_scheme=None,
    calendar_host='auth',
    mail_scheme=None,
    mail_host='auth',
    launch_mode='(type 0x10)0x1',
    extra_data_attrs='',
    extra_component='',
    duplicate_python_activity=False,
    include_python_activity=True,
):
    calendar_scheme = calendar_scheme or 'msal' + CALENDAR_ID
    mail_scheme = mail_scheme or 'msal' + MAIL_ID
    launch_line = f'      A: android:launchMode(0x0101001d)={launch_mode}\n' if launch_mode is not None else ''
    activity_block = (
        f'''    E: activity
      A: android:name(0x01010003)="org.kivy.android.PythonActivity"
{launch_line}      E: intent-filter
        E: action
          A: android:name(0x01010003)="android.intent.action.VIEW"
        E: category
          A: android:name(0x01010003)="android.intent.category.DEFAULT"
        E: category
          A: android:name(0x01010003)="android.intent.category.BROWSABLE"
        E: data
          A: android:scheme(0x01010003)="{calendar_scheme}"
          A: android:host(0x01010003)="{calendar_host}"
{extra_data_attrs}      E: intent-filter
        E: action
          A: android:name(0x01010003)="android.intent.action.VIEW"
        E: category
          A: android:name(0x01010003)="android.intent.category.DEFAULT"
        E: category
          A: android:name(0x01010003)="android.intent.category.BROWSABLE"
        E: data
          A: android:scheme(0x01010003)="{mail_scheme}"
          A: android:host(0x01010003)="{mail_host}"
'''
        if include_python_activity
        else ''
    )
    second_python = (
        '    E: activity\n      A: android:name(0x01010003)="org.kivy.android.PythonActivity"\n'
        if duplicate_python_activity
        else ''
    )
    return f'''E: manifest
  E: application
{activity_block}{second_python}{extra_component}'''


def fake_apk(path, *, payload=b'original', signed=False, private_entries=None, contract=PROVENANCE):
    if private_entries is None:
        entries = {
            'android_microsoft_calendar_client_id': CALENDAR_ID.encode(),
            'android_microsoft_mail_client_id': MAIL_ID.encode(),
        }
    else:
        entries = dict(private_entries)
    if contract is not None and 'android_promised_connections.json' not in entries:
        entries['android_promised_connections.json'] = (
            contract if isinstance(contract, bytes) else json.dumps(contract, sort_keys=True).encode('ascii')
        )
    archive = BytesIO()
    with tarfile.open(fileobj=archive, mode='w') as private:
        for name, value in entries.items():
            item = tarfile.TarInfo(name)
            item.size = len(value)
            private.addfile(item, BytesIO(value))
    with ZipFile(path, 'w') as apk:
        apk.writestr('AndroidManifest.xml', b'synthetic manifest')
        apk.writestr('classes.dex', payload)
        apk.writestr('assets/private.tar', archive.getvalue())
        if signed:
            apk.writestr('META-INF/MYAI.SF', b'synthetic signature for inventory test')


def test_external_signature_must_cover_the_built_apk(tmp_path, monkeypatch):
    original = tmp_path / 'unsigned.apk'
    signed = tmp_path / 'signed.apk'
    receipt = tmp_path / 'receipt.json'
    lint = tmp_path / 'lint.xml'
    provenance = tmp_path / 'provenance.json'
    fake_apk(original)
    fake_apk(signed, signed=True)
    lint.write_text('<issues format="6"/>', encoding='utf-8')
    provenance.write_text(json.dumps(PROVENANCE), encoding='utf-8')
    certificate = 'c' * 64
    lint_hash = verify_release.file_sha256(lint)
    build = {
        'status': 'succeeded',
        'unsigned_release': True,
        'identity': IDENTITY,
        'release_lint_sha256': lint_hash,
        'provenance_sha256': verify_release.file_sha256(provenance),
        'apks': {original.name: verify_release.file_sha256(original)},
    }
    receipt.write_text(json.dumps(build), encoding='utf-8')
    monkeypatch.setattr(verify_release, 'apk_identity', lambda *args: IDENTITY)
    commands = []

    def run(_sdk, tool, *args):
        commands.append(tool)
        if tool == 'aapt':
            return manifest_tree()
        return (
            (
                'Verified using v2 scheme (APK Signature Scheme v2): true\n'
                f'Signer #1 certificate SHA-256 digest: {certificate}\n'
            )
            if tool == 'apksigner'
            else ''
        )

    monkeypatch.setattr(verify_release, '_command', run)
    args = (Path('/sdk'), original, signed, receipt, lint, provenance)
    assert verify_release.verify(*args, certificate)['status'] == 'verified'
    assert commands == ['aapt', 'apksigner', 'zipalign']
    # A release built with the builder's own registration is for the builder only: verification refuses it.
    monkeypatch.setattr(verify_release, '_require_approved', REAL_APPROVAL)
    own = {**PROVENANCE, 'registration': {'google': None, 'microsoft': 'eigene'}}
    provenance.write_text(json.dumps(own), encoding='utf-8')
    entries = {
        'android_microsoft_calendar_client_id': CALENDAR_ID.encode(),
        'android_microsoft_mail_client_id': MAIL_ID.encode(),
        'android_registration_microsoft': b'eigene',
    }
    fake_apk(original, private_entries=entries)
    fake_apk(signed, private_entries=entries, signed=True)
    receipt.write_text(
        json.dumps(
            {
                **build,
                'provenance_sha256': verify_release.file_sha256(provenance),
                'apks': {original.name: verify_release.file_sha256(original)},
            }
        ),
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='approved Microsoft registration'):
        verify_release.verify(*args, certificate)
    monkeypatch.setattr(verify_release, '_require_approved', lambda provenance: None)
    provenance.write_text(json.dumps(PROVENANCE), encoding='utf-8')
    receipt.write_text(json.dumps(build), encoding='utf-8')
    fake_apk(original)
    fake_apk(signed, signed=True)
    lint.write_text('<issues><issue severity="Error"/></issues>', encoding='utf-8')
    with pytest.raises(ValueError, match='Lint report or provenance'):
        verify_release.verify(*args, certificate)
    receipt.write_text(json.dumps({**build, 'release_lint_sha256': verify_release.file_sha256(lint)}), encoding='utf-8')
    with pytest.raises(ValueError, match='lint report did not pass'):
        verify_release.verify(*args, certificate)
    lint.write_text('<issues format="6"/>', encoding='utf-8')
    receipt.write_text(json.dumps(build), encoding='utf-8')
    provenance.write_text('{"modified": true}', encoding='utf-8')
    with pytest.raises(ValueError, match='Lint report or provenance'):
        verify_release.verify(*args, certificate)
    provenance.write_text('{"dev_reload": true}', encoding='utf-8')
    receipt.write_text(
        json.dumps({**build, 'provenance_sha256': verify_release.file_sha256(provenance)}), encoding='utf-8'
    )
    with pytest.raises(ValueError, match='development reload'):
        verify_release.verify(*args, certificate)
    receipt.write_text(json.dumps(build), encoding='utf-8')
    provenance.write_text(json.dumps(PROVENANCE), encoding='utf-8')
    with pytest.raises(ValueError, match='signing certificate'):
        verify_release.verify(*args, 'b' * 64)
    fake_apk(signed, payload=b'changed bytecode', signed=True)
    with pytest.raises(ValueError, match='contents differ'):
        verify_release.verify(*args, certificate)
    fake_apk(original, payload=b'changed unsigned bytecode')
    with pytest.raises(ValueError, match='build receipt'):
        verify_release.verify(*args, certificate)


def test_unsigned_rejects_signature_files(tmp_path):
    path = tmp_path / 'misnamed-unsigned.apk'
    fake_apk(path, signed=True)
    with pytest.raises(ValueError, match='Expected an unsigned APK'):
        verify_release.unsigned_entries(path)


def test_release_verification_checks_connection_ids_archive_and_manifest(tmp_path, monkeypatch):
    original = tmp_path / 'unsigned.apk'
    signed = tmp_path / 'signed.apk'
    receipt = tmp_path / 'receipt.json'
    lint = tmp_path / 'lint.xml'
    provenance = tmp_path / 'provenance.json'
    lint.write_text('<issues/>', encoding='utf-8')
    fake_apk(original)
    fake_apk(signed, signed=True)
    monkeypatch.setattr(verify_release, 'apk_identity', lambda *args: IDENTITY)
    certificate = 'c' * 64
    current_manifest = [manifest_tree()]

    def command(_, tool, *args):
        if tool == 'aapt':
            return current_manifest[0]
        if tool == 'zipalign':
            return ''
        return 'Verified using v2 scheme (APK Signature Scheme v2): true\n' + (
            f'Signer #1 certificate SHA-256 digest: {certificate}\n'
        )

    monkeypatch.setattr(verify_release, '_command', command)

    def prove(data):
        provenance.write_text(json.dumps(data), encoding='utf-8')
        receipt.write_text(
            json.dumps(
                {
                    'status': 'succeeded',
                    'unsigned_release': True,
                    'identity': IDENTITY,
                    'release_lint_sha256': verify_release.file_sha256(lint),
                    'provenance_sha256': verify_release.file_sha256(provenance),
                    'apks': {original.name: verify_release.file_sha256(original)},
                }
            ),
            encoding='utf-8',
        )

    prove(PROVENANCE)
    assert verify_release.verify(Path('/sdk'), original, signed, receipt, lint, provenance, certificate)['connections'][
        'microsoft_mail'
    ]
    for key, message in (
        ('microsoft_mail_client_id', 'Missing Microsoft Mail'),
        ('microsoft_calendar_client_id', 'Missing Microsoft Calendar'),
    ):
        missing = dict(PROVENANCE)
        missing[key] = None
        prove(missing)
        with pytest.raises(ValueError, match=message):
            verify_release.verify(Path('/sdk'), original, signed, receipt, lint, provenance, certificate)
    prove(PROVENANCE)
    broken = {
        'android_microsoft_calendar_client_id': CALENDAR_ID.encode(),
        'android_microsoft_mail_client_id': b'changed-client-id',
    }
    fake_apk(original, private_entries=broken)
    fake_apk(signed, private_entries=broken, signed=True)
    prove(PROVENANCE)
    with pytest.raises(ValueError, match='mismatched microsoft mail client id entry in assets/private.tar'):
        verify_release.verify(Path('/sdk'), original, signed, receipt, lint, provenance, certificate)
    fake_apk(original)
    fake_apk(signed, signed=True)
    prove(PROVENANCE)
    for tree in (
        manifest_tree(calendar_host='wrong'),
        manifest_tree(mail_scheme='msal12345678-0000-0000-0000-000000000000'),
    ):
        current_manifest[0] = tree
        with pytest.raises(ValueError, match='callback in AndroidManifest.xml'):
            verify_release.verify(Path('/sdk'), original, signed, receipt, lint, provenance, certificate)


def test_verify_connections_checks_google_markers_and_promised_contract(tmp_path, monkeypatch):
    apk = tmp_path / 'connections.apk'
    monkeypatch.setattr(verify_release, '_command', lambda *args: manifest_tree())
    google_true = {
        **PROVENANCE,
        'google_calendar': True,
        'google_drive': True,
        'google_mail': True,
    }
    google_entries = {
        'android_microsoft_calendar_client_id': CALENDAR_ID.encode(),
        'android_microsoft_mail_client_id': MAIL_ID.encode(),
        'android_google_calendar': b'1',
        'android_google_drive': b'1',
        'android_google_mail': b'1',
    }
    fake_apk(apk, private_entries=google_entries, contract=google_true)
    result = verify_release.verify_connections(Path('/sdk'), apk, google_true, require_microsoft=True)
    assert result['google_calendar'] is True
    assert result['google_drive'] is True
    assert result['google_mail'] is True

    # Missing or unexpected Google marker fails.
    without_drive = {k: v for k, v in google_entries.items() if k != 'android_google_drive'}
    fake_apk(apk, private_entries=without_drive, contract=google_true)
    with pytest.raises(ValueError, match='Missing or mismatched google drive entry'):
        verify_release.verify_connections(Path('/sdk'), apk, google_true, require_microsoft=True)

    fake_apk(apk, private_entries=google_entries, contract=PROVENANCE)
    with pytest.raises(ValueError, match='Missing or mismatched google calendar entry'):
        verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)

    # Missing android_promised_connections.json is rejected when required, allowed when optional.
    fake_apk(apk, contract=None)
    with pytest.raises(ValueError, match='Missing android_promised_connections.json'):
        verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)
    assert verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=False)[
        'microsoft_calendar'
    ]

    # Present android_promised_connections.json must match provenance even when require_microsoft=False.
    fake_apk(apk, contract={**PROVENANCE, 'google_drive': True})
    for required in (True, False):
        with pytest.raises(ValueError, match='differs from connection provenance'):
            verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=required)

    fake_apk(apk, contract=b'{not-json')
    with pytest.raises(ValueError, match='Invalid android_promised_connections.json'):
        verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=False)


def test_manifest_connections_rejects_extra_attributes_foreign_components_and_non_singletop(tmp_path, monkeypatch):
    apk = tmp_path / 'manifest.apk'
    fake_apk(apk)
    current = [manifest_tree()]
    monkeypatch.setattr(verify_release, '_command', lambda *args: current[0])

    for valid_launch in ('"singleTop" (Raw: "singleTop")', '0x1', '(type 0x10)0x1'):
        current[0] = manifest_tree(launch_mode=valid_launch)
        verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)

    for bad_launch in (None, 'standard', '0x0', '(type 0x10)0x2'):
        current[0] = manifest_tree(launch_mode=bad_launch)
        with pytest.raises(ValueError, match='must use singleTop'):
            verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)

    current[0] = manifest_tree(include_python_activity=False)
    with pytest.raises(ValueError, match='PythonActivity is missing or duplicated'):
        verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)

    current[0] = manifest_tree(duplicate_python_activity=True)
    with pytest.raises(ValueError, match='PythonActivity is missing or duplicated'):
        verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)

    for extra_attr in (
        '          A: android:pathPrefix(0x0101002b)="/callback"\n',
        '          A: android:mimeType(0x01010026)="text/plain"\n',
        '          A: customAttr="unexpected"\n',
        '        E: data\n          A: android:scheme="myai"\n          A: android:host="anmelden"\n',
    ):
        current[0] = manifest_tree(extra_data_attrs=extra_attr)
        with pytest.raises(ValueError, match='Unexpected Microsoft callback attributes'):
            verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)

    for component in ('activity', 'activity-alias', 'receiver', 'service'):
        extra_component = f'''    E: {component}
      A: android:name(0x01010003)="org.kivy.android.Other"
      E: intent-filter
        E: data
          A: android:scheme(0x01010003)="msal{CALENDAR_ID}"
          A: android:host(0x01010003)="auth"
'''
        current[0] = manifest_tree(extra_component=extra_component)
        with pytest.raises(ValueError, match='AndroidManifest.xml component'):
            verify_release.verify_connections(Path('/sdk'), apk, PROVENANCE, require_microsoft=True)


def test_read_private_entries_rejects_corrupt_zip_and_unsafe_tar_members(tmp_path):
    bad_zip = tmp_path / 'corrupt.apk'
    bad_zip.write_bytes(b'not a zip archive')
    with pytest.raises(ValueError, match='Could not read assets/private.tar'):
        verify_release.read_packaged_connections(bad_zip)

    missing_private = tmp_path / 'missing-private.apk'
    with ZipFile(missing_private, 'w') as apk:
        apk.writestr('AndroidManifest.xml', b'manifest')
    with pytest.raises(ValueError, match='Missing, duplicate or encrypted assets/private.tar'):
        verify_release.read_private_entries(missing_private, {'android_google_drive'})

    for unsafe_name, tar_type in (
        ('../escape', tarfile.REGTYPE),
        ('/abs/path', tarfile.REGTYPE),
        ('sub\\file', tarfile.REGTYPE),
        ('link_entry', tarfile.SYMTYPE),
        ('hard_entry', tarfile.LNKTYPE),
    ):
        archive = BytesIO()
        with tarfile.open(fileobj=archive, mode='w') as private:
            info = tarfile.TarInfo(unsafe_name)
            info.type = tar_type
            if tar_type == tarfile.REGTYPE:
                info.size = 1
                private.addfile(info, BytesIO(b'1'))
            else:
                info.linkname = 'target'
                private.addfile(info)
        unsafe_apk = tmp_path / 'unsafe.apk'
        with ZipFile(unsafe_apk, 'w') as apk:
            apk.writestr('assets/private.tar', archive.getvalue())
        with pytest.raises(ValueError, match='Unsafe path or link'):
            verify_release.read_private_entries(unsafe_apk, {'android_google_drive'})


@pytest.mark.parametrize(
    ('prior_changes', 'certificate', 'error'),
    [
        ({}, 'c', None),
        ({}, 'b', 'different signing certificate'),
        ({}, None, 'Could not verify previous APK signature'),
        ({'numeric_version': IDENTITY['numeric_version']}, 'c', 'version code must exceed'),
        ({'numeric_version': IDENTITY['numeric_version'] + 1}, 'c', 'version code must exceed'),
        ({'application_id': 'org.example.other'}, 'c', 'different package ID'),
        ({'abi': 'arm64-v8a'}, 'c', 'same architecture'),
    ],
)
def test_update_check_compares_the_chosen_signed_apk(tmp_path, monkeypatch, prior_changes, certificate, error):
    unsigned = tmp_path / 'unsigned.apk'
    signed = tmp_path / 'signed.apk'
    previous = tmp_path / 'previous.apk'
    receipt = tmp_path / 'receipt.json'
    lint = tmp_path / 'lint.xml'
    provenance = tmp_path / 'provenance.json'
    fake_apk(unsigned)
    fake_apk(signed, signed=True)
    fake_apk(previous, payload=b'previous release', signed=True)
    lint.write_text('<issues/>', encoding='utf-8')
    provenance.write_text(json.dumps(PROVENANCE), encoding='utf-8')
    receipt.write_text(
        json.dumps(
            {
                'status': 'succeeded',
                'unsigned_release': True,
                'identity': IDENTITY,
                'release_lint_sha256': verify_release.file_sha256(lint),
                'provenance_sha256': verify_release.file_sha256(provenance),
                'apks': {unsigned.name: verify_release.file_sha256(unsigned)},
            }
        ),
        encoding='utf-8',
    )
    prior_identity = {**IDENTITY, 'numeric_version': IDENTITY['numeric_version'] - 1, **prior_changes}
    monkeypatch.setattr(verify_release, 'apk_identity', lambda _, apk: prior_identity if apk == previous else IDENTITY)
    operations = []

    def run(_, tool, *args):
        if tool == 'zipalign':
            return ''
        if tool == 'aapt':
            return manifest_tree()
        apk = args[-1]
        operations.append(apk)
        assert tool == 'apksigner' and args[:3] == ('verify', '--verbose', '--print-certs')
        signer = certificate if apk == previous else 'c'
        if signer is None:
            raise subprocess.CalledProcessError(1, tool)
        return (
            'Verified using v2 scheme (APK Signature Scheme v2): true\n'
            f'Signer #1 certificate SHA-256 digest: {signer * 64}\n'
        )

    monkeypatch.setattr(verify_release, '_command', run)
    args = (Path('/sdk'), unsigned, signed, receipt, lint, provenance, 'c' * 64)
    if error:
        with pytest.raises(ValueError, match=error):
            verify_release.verify(*args, previous_apk=previous)
    else:
        report = verify_release.verify(*args, previous_apk=previous)
        assert report['upgrade_from'] == {
            **prior_identity,
            'apk_sha256': verify_release.file_sha256(previous),
            'signer_sha256': 'c' * 64,
        }
    assert operations == [signed, previous]


def test_registration_marker_must_be_known_and_match_what_the_build_recorded():
    check = verify_release._check_registration
    check({})
    check({'android_registration_google': 'eigene'})
    check({'android_registration_microsoft': 'freigegeben'}, declared={'microsoft': 'freigegeben'})
    check({}, declared={})
    with pytest.raises(ValueError, match='Invalid android_registration_google'):
        check({'android_registration_google': 'ja'})
    with pytest.raises(ValueError, match='mismatched registration'):
        check({'android_registration_google': 'eigene'}, declared={'google': 'freigegeben'})
    with pytest.raises(ValueError, match='mismatched registration'):
        check({'android_registration_microsoft': 'freigegeben'}, declared={})


@pytest.mark.parametrize(
    'declared,message',
    [
        ({'google': 'freigegeben', 'microsoft': 'freigegeben'}, None),
        ({'google': 'eigene', 'microsoft': 'freigegeben'}, 'approved Google registration'),
        ({'google': 'freigegeben', 'microsoft': 'eigene'}, 'approved Microsoft registration'),
        ({'google': 'freigegeben'}, 'approved Microsoft registration'),
        (None, 'approved Google registration'),
    ],
)
def test_a_release_with_a_registration_that_is_not_approved_is_refused(declared, message):
    provenance = {
        'google_mail': True,
        'microsoft_mail_client_id': '12345678-1234-4234-a234-123456789abc',
        'registration': declared,
    }
    if message is None:
        REAL_APPROVAL(provenance)
    else:
        with pytest.raises(ValueError, match=message):
            REAL_APPROVAL(provenance)
