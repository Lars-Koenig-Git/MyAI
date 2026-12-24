#!/usr/bin/env python3
"""Verify a separately signed MyAI release against its unsigned build."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
import zlib


SIGNATURE_ENTRY = re.compile(r'META-INF/(?:MANIFEST\.MF|[^/]+\.(?:SF|RSA|DSA|EC)|SIG-[^/]+)', re.I)


def file_sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _apk_entries(apk, *, unsigned=False):
    entries = {}
    names = set()
    try:
        with apk.open('rb') as stream, ZipFile(stream) as archive:
            if unsigned and archive.start_dir >= 16:
                stream.seek(archive.start_dir - 16)
                if stream.read(16) == b'APK Sig Block 42':
                    raise ValueError('Expected an unsigned APK')
            for entry in archive.infolist():
                name = entry.filename
                path = PurePosixPath(name)
                if (
                    name in names
                    or path.is_absolute()
                    or '..' in path.parts
                    or '\\' in name
                    or entry.orig_filename != name
                    or entry.flag_bits & 1
                ):
                    raise ValueError('Invalid or duplicate APK entry: ' + name)
                names.add(name)
                if SIGNATURE_ENTRY.fullmatch(name):
                    if unsigned:
                        raise ValueError('Expected an unsigned APK')
                elif not entry.is_dir():
                    with archive.open(entry) as content:
                        entries[name] = (entry.compress_type, hashlib.file_digest(content, 'sha256').hexdigest())
    except BadZipFile as error:
        raise ValueError('Invalid APK archive') from error
    if 'AndroidManifest.xml' not in entries:
        raise ValueError('Android manifest missing from APK')
    return entries


def unsigned_entries(apk):
    return _apk_entries(apk, unsigned=True)


def _command(build_tools, tool, *args):
    return subprocess.run(
        [str(build_tools / tool), *map(str, args)], capture_output=True, text=True, check=True, timeout=90
    ).stdout


def apk_identity(build_tools, apk):
    badging = _command(build_tools, 'aapt', 'dump', 'badging', apk)
    package = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)'", badging, re.M)
    min_sdk = re.search(r"^sdkVersion:'([0-9]+)'$", badging, re.M)
    abi = re.search(r"^native-code: '(arm64-v8a|x86_64)'\s*$", badging, re.M)
    if not package or not min_sdk or not abi:
        raise ValueError('APK identity or ABI could not be verified')
    return {
        'application_id': package[1],
        'numeric_version': int(package[2]),
        'min_sdk': int(min_sdk[1]),
        'abi': abi[1],
        'debuggable': 'application-debuggable' in badging,
    }


MICROSOFT_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
_AAPT_ELEMENT = re.compile(r'^(\s*)E: ([^ ]+)')
_AAPT_ATTRIBUTE = re.compile(r'^\s*A: (?:(android):)?([^ (]+)(?:\([^)]*\))?=(.*)$')


def _aapt_value(value):
    value = value.strip()
    match = re.match(r'^"(.*)"(?:\s+\(Raw: "(.*)"\))?$', value)
    return match.group(2) if match and match.group(2) is not None else match.group(1) if match else value


def _manifest_tree(text):
    """Read the small indented element/attribute tree emitted by aapt xmltree."""
    root = {'name': '#root', 'attrs': {}, 'children': [], 'indent': -1}
    stack = [root]
    for line in text.splitlines():
        element = _AAPT_ELEMENT.match(line)
        if element:
            indent, name = len(element.group(1)), element.group(2)
            while len(stack) > 1 and stack[-1]['indent'] >= indent:
                stack.pop()
            node = {'name': name, 'attrs': {}, 'children': [], 'indent': indent}
            stack[-1]['children'].append(node)
            stack.append(node)
            continue
        attribute = _AAPT_ATTRIBUTE.match(line)
        if attribute:
            key = attribute.group(2) if attribute.group(1) else '#' + attribute.group(2)
            stack[-1]['attrs'][key] = _aapt_value(attribute.group(3))
    return root


def _descendants(node, name):
    for child in node['children']:
        if child['name'] == name:
            yield child
        yield from _descendants(child, name)


def _manifest_connections(build_tools, apk, client_ids):
    tree = _manifest_tree(_command(build_tools, 'aapt', 'dump', 'xmltree', apk, 'AndroidManifest.xml'))
    activities = [
        item
        for item in _descendants(tree, 'activity')
        if item['attrs'].get('name') == 'org.kivy.android.PythonActivity'
    ]
    if len(activities) != 1:
        raise ValueError('PythonActivity is missing or duplicated in AndroidManifest.xml')
    activity = activities[0]
    if activity['attrs'].get('launchMode') not in {'singleTop', '0x1', '(type 0x10)0x1'}:
        raise ValueError('PythonActivity must use singleTop in AndroidManifest.xml')
    for component_type in ('activity', 'activity-alias', 'receiver', 'service'):
        for component in _descendants(tree, component_type):
            if component is activity:
                continue
            if any(
                node['attrs'].get('scheme', '').lower().startswith('msal') for node in _descendants(component, 'data')
            ):
                raise ValueError('Unexpected Microsoft callback in AndroidManifest.xml component')
    filters = list(_descendants(activity, 'intent-filter'))
    expected = {'msal' + value: key for key, value in client_ids.items() if value is not None}
    seen = []
    for intent_filter in filters:
        actions = {node['attrs'].get('name') for node in _descendants(intent_filter, 'action')}
        categories = {node['attrs'].get('name') for node in _descendants(intent_filter, 'category')}
        data = [node['attrs'] for node in _descendants(intent_filter, 'data')]
        for item in data:
            scheme = item.get('scheme', '')
            if scheme.lower().startswith('msal'):
                if set(item) != {'scheme', 'host'} or len(data) != 1:
                    raise ValueError('Unexpected Microsoft callback attributes in AndroidManifest.xml')
                seen.append((scheme, item.get('host'), actions, categories))
    for scheme, key in sorted(expected.items()):
        matches = [
            (host, actions, categories)
            for found, host, actions, categories in seen
            if found == scheme
            and host == 'auth'
            and 'android.intent.action.VIEW' in actions
            and 'android.intent.category.DEFAULT' in categories
            and 'android.intent.category.BROWSABLE' in categories
        ]
        if len(matches) != 1 or sum(found == scheme for found, *_ in seen) != 1:
            label = 'Mail' if key == 'microsoft_mail_client_id' else 'Calendar'
            raise ValueError(f'Invalid or missing Microsoft {label} callback in AndroidManifest.xml')
    if any(scheme not in expected for scheme, *_ in seen):
        raise ValueError('Unexpected Microsoft callback in AndroidManifest.xml')
    return {key.removesuffix('_client_id'): value for key, value in client_ids.items()}


CONNECTION_KEYS = (
    'microsoft_calendar_client_id',
    'microsoft_mail_client_id',
    'google_calendar',
    'google_drive',
    'google_mail',
)
CONTRACT_FILE = 'android_promised_connections.json'
REGISTRATION_FILES = {'google': 'android_registration_google', 'microsoft': 'android_registration_microsoft'}
REGISTRATIONS = ('eigene', 'freigegeben')


def read_private_entries(apk, wanted, *, max_size=4096):
    """Read selected APK assets without extraction, rejecting ambiguous or unsafe entries."""
    found = {}
    try:
        with ZipFile(apk) as package:
            matches = [item for item in package.infolist() if item.filename == 'assets/private.tar']
            if len(matches) != 1 or matches[0].flag_bits & 1:
                raise ValueError('Missing, duplicate or encrypted assets/private.tar')
            with package.open('assets/private.tar') as stream, tarfile.open(fileobj=stream, mode='r|*') as archive:
                for member in archive:
                    name = PurePosixPath(member.name.removeprefix('./'))
                    if (
                        name.is_absolute()
                        or '..' in name.parts
                        or '\\' in member.name
                        or member.issym()
                        or member.islnk()
                    ):
                        raise ValueError('Unsafe path or link in assets/private.tar')
                    key = name.as_posix()
                    if key not in wanted and name.name not in wanted:
                        continue
                    if key not in wanted or key in found or not member.isfile():
                        raise ValueError('Invalid or duplicate selected entry in assets/private.tar')
                    if not 0 <= member.size <= max_size:
                        raise ValueError(f'Selected entry exceeds {max_size} bytes in assets/private.tar')
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        raise ValueError('Invalid selected entry in assets/private.tar')
                    content = extracted.read(max_size + 1)
                    if len(content) != member.size:
                        raise ValueError('Invalid selected entry in assets/private.tar')
                    found[key] = content
    except (KeyError, OSError, EOFError, BadZipFile, tarfile.TarError, zlib.error) as error:
        raise ValueError('Could not read assets/private.tar entries') from error
    return found


def _private_flags(apk):
    entries = read_private_entries(
        apk, {CONTRACT_FILE, *REGISTRATION_FILES.values(), *('android_' + key for key in CONNECTION_KEYS)}
    )
    try:
        return {key: value.decode('ascii') for key, value in entries.items()}
    except UnicodeDecodeError as error:
        raise ValueError('Invalid connection entry in assets/private.tar') from error


def _check_contract(flags, expected, *, required=False):
    raw = flags.get(CONTRACT_FILE)
    if raw is None:
        if required:
            raise ValueError('Missing android_promised_connections.json in assets/private.tar')
        return
    try:
        contract = json.loads(raw)
    except ValueError as error:
        raise ValueError('Invalid android_promised_connections.json') from error
    if (
        not isinstance(contract, dict)
        or set(contract) != set(CONNECTION_KEYS)
        or any(
            type(contract[key]) is not type(expected[key]) or contract[key] != expected[key] for key in CONNECTION_KEYS
        )
    ):
        raise ValueError('android_promised_connections.json differs from connection provenance')


def read_packaged_connections(apk):
    """Read and validate the package's connection contract, also for older marker-only APKs."""
    flags = _private_flags(apk)
    result = {}
    for key in CONNECTION_KEYS:
        value = flags.get('android_' + key)
        if key.startswith('microsoft_'):
            if value is not None and not MICROSOFT_ID.fullmatch(value):
                raise ValueError(f'Invalid {key} in assets/private.tar')
            result[key] = value
        else:
            if value not in (None, '1'):
                raise ValueError(f'Invalid {key} in assets/private.tar')
            result[key] = value == '1'
    _check_contract(flags, result)
    _check_registration(flags)
    return result


def _check_registration(flags, *, declared=None):
    """The markers that say whose registration the client IDs of each provider are; `declared`: what the build recorded
    ({provider: value}, or None where the provenance does not say)."""
    for provider, name in REGISTRATION_FILES.items():
        marker = flags.get(name)
        if marker is not None and marker not in REGISTRATIONS:
            raise ValueError(f'Invalid {name} in assets/private.tar')
        if declared is not None and marker != declared.get(provider):
            raise ValueError('Missing or mismatched registration entry in assets/private.tar')


def _require_approved(provenance):
    """A release goes to people outside the builder: every built-in sign-in must be a registration the provider has
    approved, else their sign-in would refuse them."""
    declared = provenance.get('registration') or {}
    built_in = {
        'google': any(provenance.get(key) is True for key in ('google_calendar', 'google_drive', 'google_mail')),
        'microsoft': bool(provenance.get('microsoft_calendar_client_id') or provenance.get('microsoft_mail_client_id')),
    }
    for provider, present in built_in.items():
        if present and declared.get(provider) != 'freigegeben':
            raise ValueError(
                f'A release needs an approved {provider.capitalize()} registration (--registrierung-{provider} freigegeben)'
            )


def verify_connections(build_tools, apk, provenance, *, require_microsoft=True):
    if isinstance(provenance, Path):
        provenance = json.loads(provenance.read_text(encoding='utf-8'))
    if not isinstance(provenance, dict):
        raise ValueError('Invalid Android connection provenance')
    client_ids = {}
    for key, label in (
        ('microsoft_calendar_client_id', 'Calendar'),
        ('microsoft_mail_client_id', 'Mail'),
    ):
        value = provenance.get(key)
        if value is not None and (not isinstance(value, str) or not MICROSOFT_ID.fullmatch(value)):
            raise ValueError(f'Invalid Microsoft {label} client ID in provenance')
        if require_microsoft and not value:
            raise ValueError(f'Missing Microsoft {label} client ID in provenance')
        client_ids[key] = value
    google_connections = {}
    for key in ('google_calendar', 'google_drive', 'google_mail'):
        value = provenance.get(key)
        if value is not None and not isinstance(value, bool):
            raise ValueError(f'Invalid {key.replace("_", " ")} value in provenance')
        google_connections[key] = value is True
    flags = _private_flags(apk)
    expected = {
        'android_microsoft_calendar_client_id': client_ids['microsoft_calendar_client_id'],
        'android_microsoft_mail_client_id': client_ids['microsoft_mail_client_id'],
        'android_google_calendar': '1' if google_connections['google_calendar'] else None,
        'android_google_drive': '1' if google_connections['google_drive'] else None,
        'android_google_mail': '1' if google_connections['google_mail'] else None,
    }
    for name, value in expected.items():
        actual = flags.get(name)
        if value is None and actual is None:
            continue
        if actual != value:
            label = name.removeprefix('android_').replace('_', ' ')
            raise ValueError(f'Missing or mismatched {label} entry in assets/private.tar')
    _check_contract(flags, {**client_ids, **google_connections}, required=require_microsoft)
    _check_registration(flags, declared=provenance.get('registration'))
    callbacks = _manifest_connections(build_tools, apk, client_ids)
    return {
        'microsoft_calendar': bool(client_ids['microsoft_calendar_client_id']),
        'microsoft_mail': bool(client_ids['microsoft_mail_client_id']),
        'google_calendar': expected['android_google_calendar'] is not None,
        'google_drive': expected['android_google_drive'] is not None,
        'google_mail': expected['android_google_mail'] is not None,
        'microsoft_callbacks': callbacks,
    }


def _signing_certificate(build_tools, apk, *, require_v2=False):
    result = _command(build_tools, 'apksigner', 'verify', '--verbose', '--print-certs', apk)
    certificates = re.findall(r'^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]{64})$', result, re.M)
    if len(certificates) != 1 or (require_v2 and not re.search(r'^Verified using v2 scheme .*: true$', result, re.M)):
        raise ValueError('Unexpected signing certificate or APK Signature Scheme')
    return certificates[0]


def _verify_previous(build_tools, previous_apk, identity, fingerprint):
    try:
        previous_signer = _signing_certificate(build_tools, previous_apk)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise ValueError('Could not verify previous APK signature') from error
    previous = apk_identity(build_tools, previous_apk)
    if previous['application_id'] != identity['application_id']:
        raise ValueError('Previous APK has a different package ID')
    if previous['abi'] != identity['abi']:
        raise ValueError('Choose the previous APK for the same architecture')
    if previous_signer != fingerprint:
        raise ValueError('Previous APK has a different signing certificate')
    if previous['numeric_version'] >= identity['numeric_version']:
        raise ValueError('The release version code must exceed the previous APK')
    return {**previous, 'apk_sha256': file_sha256(previous_apk), 'signer_sha256': previous_signer}


def verify(
    build_tools, unsigned_apk, signed_apk, receipt, lint_report, provenance, signer_sha256, *, previous_apk=None
):
    fingerprint = signer_sha256.replace(':', '').lower()
    if not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
        raise ValueError('Expected a SHA-256 certificate fingerprint')
    proof = json.loads(receipt.read_text(encoding='utf-8'))
    if not isinstance(proof, dict) or proof.get('status') != 'succeeded' or proof.get('unsigned_release') is not True:
        raise ValueError('Expected a successful unsigned release build receipt with lint evidence')
    lint_hash = file_sha256(lint_report)
    provenance_hash = file_sha256(provenance)
    if proof.get('release_lint_sha256') != lint_hash or proof.get('provenance_sha256') != provenance_hash:
        raise ValueError('Lint report or provenance differs from the build receipt')
    provenance_data = json.loads(provenance.read_text(encoding='utf-8'))
    if provenance_data.get('dev_reload'):
        raise ValueError('A release must not contain the development reload')
    try:
        issues = ElementTree.parse(lint_report).getroot()
    except ElementTree.ParseError as error:
        raise ValueError('Invalid Android lint report') from error
    if issues.tag != 'issues' or any(issue.get('severity') in ('Error', 'Fatal') for issue in issues.iter('issue')):
        raise ValueError('Android lint report did not pass')
    input_hash = file_sha256(unsigned_apk)
    if proof.get('apks') != {unsigned_apk.name: input_hash}:
        raise ValueError('Unsigned APK differs from its build receipt')
    identity = apk_identity(build_tools, unsigned_apk)
    if (
        identity != proof.get('identity')
        or identity['application_id'] != 'org.myai.assistant'
        or identity['debuggable']
        or identity['min_sdk'] != 26
    ):
        raise ValueError('Unexpected APK identity')
    if unsigned_entries(unsigned_apk) != _apk_entries(signed_apk):
        raise ValueError('Signed APK contents differ from the unsigned release')
    connections = verify_connections(build_tools, signed_apk, provenance_data, require_microsoft=True)
    _require_approved(provenance_data)
    if _signing_certificate(build_tools, signed_apk, require_v2=True) != fingerprint:
        raise ValueError('Unexpected signing certificate')
    _command(build_tools, 'zipalign', '-c', '-P', '16', '4', signed_apk)
    result = {
        'status': 'verified',
        **identity,
        'signer_sha256': fingerprint,
        'unsigned_apk_sha256': input_hash,
        'signed_apk_sha256': file_sha256(signed_apk),
        'release_lint_sha256': lint_hash,
        'provenance_sha256': provenance_hash,
        'connections': connections,
    }
    if previous_apk is not None:
        result['upgrade_from'] = _verify_previous(build_tools, previous_apk, identity, fingerprint)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-tools', type=Path, required=True)
    parser.add_argument('--unsigned-apk', type=Path, required=True)
    parser.add_argument('--signed-apk', type=Path, required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--lint-report', type=Path, required=True)
    parser.add_argument('--provenance', type=Path, required=True)
    parser.add_argument('--signer-sha256', required=True)
    parser.add_argument(
        '--previous-apk', type=Path, help='Verify a direct update from this signed APK for the same architecture'
    )
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                verify(
                    args.build_tools,
                    args.unsigned_apk,
                    args.signed_apk,
                    args.receipt,
                    args.lint_report,
                    args.provenance,
                    args.signer_sha256,
                    previous_apk=args.previous_apk,
                ),
                indent=2,
            )
        )
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
