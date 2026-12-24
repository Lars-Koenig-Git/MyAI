"""Validate and patch the pinned python-for-android distribution templates.

Extracted from the runtime probe packager; this module has no build-host
or experiment dependencies.
"""

import difflib
import hashlib
import json
from pathlib import Path
import re

JAVA = 'src/main/java/org/kivy/android/PythonActivity.java'
HARDWARE = 'src/main/java/org/renpy/android/Hardware.java'
SERVICE = 'src/main/java/org/kivy/android/PythonService.java'
PYTHON_UTIL = 'src/main/java/org/kivy/android/PythonUtil.java'
KNOWN = {
    'build.py': 'c7f8bb3d0c26cc23032a12ca9b8dd0cf8baf7725b1dddcd1f863af759a12544c',
    JAVA: '384cfd5b7f8af08f99c96e0a54102e6614479b44679e06d385b795ad50fa8caf',
    HARDWARE: 'e64827561d53ced4d58ba779cfaa0fad0dd83851d073f2311df355e458c2c6bb',
    SERVICE: '38515775fef16ad86aab0914c528d8d1562b5cf7a238812a4d2d259ec02c2a00',
    PYTHON_UTIL: 'bcfd6114be262da41cd04aefe7af4a9b5a2a99f20b61af3bbc0bcdef270b1458',
    'gradlew': '874d75d37bf38c810a8314e0b2f78a3c77fce9437963ae33cec8543d92662b61',
    'gradle/wrapper/gradle-wrapper.jar': '5e27c39c2336c25748f279d8b105162d14b1a39eb7839d0b658432282d0ce79f',
    'gradle/wrapper/gradle-wrapper.properties': 'f0e316b5e07d77bcd3a5818c3ff40afd3107cb8dfe2881d2b41f163c78214298',
    'templates/AndroidManifest.tmpl.xml': 'dcfb3ac461e47948362e844a2be749957d42894b1e2d8679aedba0c742f92b7b',
    'templates/Service.tmpl.java': '3cbe3dad58b7264ad1c55ce3cc2158c3a6aab3875b9e22f2c3f5fd0cc73624e0',
    'templates/build.properties': 'fb35bbfe1d6a78411696a24f5e7439057eaa2d5c2a89663ea41b1801fb67d965',
    'templates/build.tmpl.gradle': 'fcd054139788d8b20ebbae700cc560d125ae93f65015ae2896ae92b9b1a75b22',
    'templates/build.tmpl.xml': '284e4f097d02c1f01f0b3326fd0f28fa774acf4f7731790bbc39fd084e66c698',
    'templates/custom_rules.tmpl.xml': '21167ae24f300861e488d0be7f4ac6a2753f5e82d49bfe3fb6c186461954ab01',
    'templates/gradle.tmpl.properties': '192f06896f9b98f4e6a8ecfc8997af6ada0998a3fca2f168196dfb2426e3053d',
    'templates/kivy-icon.png': '15edd4ad4ac8926999b8dbf8558d6ca9ef8ff8f7ac660a85c4c2e5e90903586f',
    'templates/kivy-presplash.jpg': '4ed4fca8a96de01234373b34d421b4118c57ee96a3f1d976dca8e7c1798ea024',
    'templates/lottie.xml': '4d1fab2dd0d6109a6bfa6e31fea24d4508519fb1d13522e61cee5bc930d6fa33',
    'templates/strings.tmpl.xml': 'd23f7702ffa92dc6b9623796849305724adf2a1222a7567288c85fc3904f2be7',
}


def fix_android_helpers(dist):
    """Patch Android helpers in the staged distribution."""
    hardware = dist / HARDWARE
    service = dist / SERVICE
    python_util = dist / PYTHON_UTIL
    helpers = ((HARDWARE, hardware), (SERVICE, service), (PYTHON_UTIL, python_util))
    for name, path in helpers:
        if _sha(path) != KNOWN[name]:
            raise ValueError('Unknown p4a Android helper: ' + name)
    java = hardware.read_text(encoding='utf-8')
    start = java.index('    /** Vibrate for s seconds. */')
    end = java.index('    /** Get an Overview', start)
    java = java[:start] + '    public static void vibrate(double s) {}\n\n' + java[end:]
    start = java.index('    /** Scan WiFi networks */')
    java = (
        java[:start]
        + '''    // MyAI's shell has no callers or permissions for these JNI helpers.
    public static void enableWifiScanner() {}
    public static String scanWifi() { return ""; }
    public static boolean network_state = false;
    public static boolean checkNetwork() { return false; }
    public static void registerNetworkCheck() {}
}
'''
    )
    java = re.sub(
        r'^import android\.(?:content\.(?:BroadcastReceiver|Intent|IntentFilter)|net\..*|os\.Vibrator);\n',
        '',
        java,
        flags=re.M,
    )
    original_service = service.read_text(encoding='utf-8')
    original_service = original_service.replace(
        '''        // intent is null if OS restarts a STICKY service
        if (intent == null) {
            Context context = getApplicationContext();
            intent = getThisDefaultIntent(context, "");
        }

        startIntent = intent;
        Bundle extras = intent.getExtras();''',
        '''        // The OS can restart a sticky service without an Intent.
        Intent request = intent == null ? getThisDefaultIntent(getApplicationContext(), "") : intent;
        if (request == null) return START_NOT_STICKY;
        startIntent = request;
        Bundle extras = request.getExtras();''',
    )
    restart = 'return startType();'
    if original_service.count(restart) != 2:
        raise ValueError('Unexpected p4a service restart context')
    block = '''switch (startType()) {
    case START_STICKY_COMPATIBILITY: return START_STICKY_COMPATIBILITY;
    case START_STICKY: return START_STICKY;
    case START_REDELIVER_INTENT: return START_REDELIVER_INTENT;
    default: return START_NOT_STICKY;
}'''
    adjusted = re.sub(
        r'^( +)' + re.escape(restart),
        lambda match: '\n'.join(match[1] + line for line in block.splitlines()),
        original_service,
        flags=re.M,
    )
    unpacking = _retryable_asset_install(python_util.read_text(encoding='utf-8'))
    hardware.write_text(java, encoding='utf-8')
    service.write_text(adjusted, encoding='utf-8')
    python_util.write_text(unpacking, encoding='utf-8')
    return {name: {'before': KNOWN[name], 'after': _sha(path)} for name, path in helpers}


def _retryable_asset_install(java):
    # Both p4a extractors currently write the version marker after an error.
    # Stop before that write so a later launch retries the incomplete payload.
    error = '''                String msg = "Could not extract " + resource + " data.";
                if (ctx instanceof Activity) {
                    toastError((Activity) ctx, msg);
                } else {
                    Log.v(TAG, msg);
                }'''
    declaration = '    private static final String TAG = "pythonutil";'
    if java.count(error) != 2 or java.count(declaration) != 1:
        raise ValueError('Unexpected p4a asset installation context')
    java = java.replace(error, '                throw new AssetInstallException(resource);')
    return java.replace(
        declaration,
        declaration
        + '''

    static final class AssetInstallException extends RuntimeException {
        AssetInstallException(String resource) {
            super("Could not extract " + resource + " data.");
        }
    }''',
    )


def _sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def inventory(root):
    root = Path(root)
    result = {}
    for p in sorted(root.rglob('*')):
        if p.is_symlink():
            raise ValueError('Distribution enthält Symlink: ' + str(p))
        if p.is_file():
            result[p.relative_to(root).as_posix()] = _sha(p)
        elif not p.is_dir():
            raise ValueError('Ungültiger Distributionseintrag')
    return result


def check_receipt(receipt, arch):
    if receipt.get('status') != 'succeeded' or receipt.get('exit_code') != 0 or receipt.get('source_drift', []) != []:
        raise ValueError('Build-Receipt nicht erfolgreich oder Quellen verändert')
    if receipt.get('arch', arch) != arch or '--arch=' + arch not in receipt.get('p4a_args', []):
        raise ValueError('Receipt-Architektur stimmt nicht')
    if any(
        receipt.get(k) != v
        for k, v in {'python_core': '3.13.4', 'pydantic_core': '2.50.4', 'pydantic': '2.14.3'}.items()
    ):
        raise ValueError('Receipt-Versionen stimmen nicht')
    if not receipt.get('finished_utc') or not isinstance(receipt.get('pid'), int):
        raise ValueError('Receipt unvollständig')


def check_dist(dist, arch, manifest, expected_name='myai-core-probe'):
    info = json.loads((dist / 'dist_info.json').read_text())
    if (
        info.get('dist_name') != expected_name
        or info.get('bootstrap') != 'service_only'
        or info.get('archs') != [arch]
        or info.get('python_version') != '3.13'
        or info.get('ndk_api') != 21
    ):
        raise ValueError('Distribution oder ABI stimmt nicht')
    files = inventory(dist)
    if manifest.get('arch') != arch or manifest.get('files') != files:
        raise ValueError('Distribution stimmt nicht mit Hashmanifest überein')
    for name, digest in KNOWN.items():
        if files.get(name) != digest:
            raise ValueError('Unbekannte p4a-Vorlage: ' + name)
    if {k for k in files if k.startswith('templates/')} != {k for k in KNOWN if k.startswith('templates/')}:
        raise ValueError('Unbekannte p4a-Vorlage')
    bundle = dist / ('_python_bundle__' + arch) / '_python_bundle'
    for name, version in [
        ('pydantic', '2.14.3'),
        ('pydantic_core', '2.50.4'),
        ('annotated_types', '0.8.0'),
        ('typing_extensions', '4.16.0'),
        ('typing_inspection', '0.4.5'),
        ('six', '1.17.0'),
    ]:
        meta = bundle / 'site-packages' / f'{name}-{version}.dist-info' / 'METADATA'
        if not meta.is_file() or f'Version: {version}\n' not in meta.read_text():
            raise ValueError('Paketversion fehlt: ' + name)
    if not (bundle / 'stdlib.zip').is_file():
        raise ValueError('Python-Bundle fehlt')
    machine = {'arm64-v8a': 183, 'x86_64': 62}[arch]
    native = list((dist / 'libs' / arch).glob('*.so')) + list(bundle.rglob('*.so'))
    if (
        not native
        or not (dist / 'libs' / arch / 'libpython3.13.so').is_file()
        or not (bundle / 'site-packages/pydantic_core/_pydantic_core.so').is_file()
    ):
        raise ValueError('Native Bundle-Dateien fehlen')
    for p in native:
        with p.open('rb') as f:
            h = f.read(20)
        if h[:5] != b'\x7fELF\x02' or h[5] != 1 or int.from_bytes(h[18:20], 'little') != machine:
            raise ValueError('Falsches ELF/ABI: ' + str(p))
    return files


def fix_sdk_dir(path, sdk):
    """Point the copied distribution at the current SDK; it records the build-time location."""
    raw = path.read_bytes()
    lines = raw.decode('utf-8').splitlines()
    if len(lines) != 1 or not lines[0].startswith('sdk.dir=/'):
        raise ValueError('Unerwartete local.properties')
    result = ('sdk.dir=' + str(sdk)).encode('utf-8')
    path.write_bytes(result)
    return {
        'original_sha256': hashlib.sha256(raw).hexdigest(),
        'modified_sha256': hashlib.sha256(result).hexdigest(),
    }


def fix_java(path):
    raw = path.read_bytes()
    original = raw.decode('utf-8')
    original_hash = hashlib.sha256(raw).hexdigest()
    if original_hash != KNOWN[JAVA]:
        raise ValueError('Unbekannte PythonActivity')
    old = 'PythonUtil.unpackAsset(mActivity, "private", app_root_file, true);\n        PythonUtil.unpackPyBundle(\n                mActivity,'
    new = 'PythonUtil.unpackAsset(this, "private", app_root_file, true);\n        PythonUtil.unpackPyBundle(\n                this,'
    if original.count(old) != 1:
        raise ValueError('Unerwarteter Java-Kontext')
    changed = original.replace(old, new)
    result = changed.encode('utf-8')
    path.write_bytes(result)
    return {
        'original_sha256': original_hash,
        'modified_sha256': hashlib.sha256(result).hexdigest(),
        'diff': ''.join(
            difflib.unified_diff(
                original.splitlines(True), changed.splitlines(True), fromfile='original/' + JAVA, tofile='copy/' + JAVA
            )
        ),
    }


def fix_build(path):
    """The service-only parser omits SDL orientation fields used later."""
    raw = path.read_bytes()
    original = raw.decode('utf-8')
    original_hash = hashlib.sha256(raw).hexdigest()
    if original_hash != KNOWN['build.py']:
        raise ValueError('Unbekanntes p4a-Packagingskript')
    old = '        args.orientation, args.manifest_orientation\n'
    new = '        getattr(args, "orientation", []), getattr(args, "manifest_orientation", None)\n'
    if original.count(old) != 1:
        raise ValueError('Unerwarteter Orientierungspfad')
    changed = original.replace(old, new)
    result = changed.encode('utf-8')
    path.write_bytes(result)
    return {
        'original_sha256': original_hash,
        'modified_sha256': hashlib.sha256(result).hexdigest(),
        'diff': ''.join(
            difflib.unified_diff(
                original.splitlines(True),
                changed.splitlines(True),
                fromfile='original/build.py',
                tofile='copy/build.py',
            )
        ),
    }
