#!/usr/bin/env python3
"""Create a reviewable source-only snapshot, never a release or publication.

Selection is intentionally narrow: explicit root files, source extensions in
MyAI's own packages and licence texts (the Git-tracked files of myai/ and licenses/), the Android source tree
and the named synthetic tests. New tools and tests require explicit review.
Local build environments and installed runtimes are outside this snapshot.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from install_desktop_release import (
    LINUX_SPEECH_AVX2_BINARY,
    LINUX_SPEECH_BINARY,
    MANIFEST,
    release_version,
    validate_payload_paths,
)
from runtime_docs import RUNTIME_DOCS, check as check_runtime_docs
from source_closure import missing as missing_dependencies
import source_screenshots
from source_files import LISTING, PREFIXES, source_files, write_listing
from source_tests import SOURCE_TESTS

ROOT = Path(__file__).resolve().parents[1]
UNDOCUMENTED_MARKS = {'ollama-mark-crop.png', 'sglang-mark.png'}
ROOT_FILES = (
    '.gitattributes',
    '.gitignore',
    'LICENSE',
    'NOTICE.md',
    'CONTRIBUTING.md',
    'SECURITY.md',
    'VERSION',
    'pytest.ini',
    'requirements-brain-db.lock',
    'requirements-demo.in',
    'requirements-demo.lock',
    'requirements-windows.lock',
    'run_myai.py',
    'requirements-desktop-voice-linux.lock',
    'tools/build_desktop_whisper_linux.sh',
    'setup_myai_linux.sh',
    'setup_myai_windows.cmd',
    'start_myai.sh',
    'start_myai.cmd',
    'install_myai_linux.sh',
    'install_myai_windows.cmd',
    'tools/install_desktop_release.py',
    'tools/install_linux_desktop.py',
    'tools/install_windows_desktop.ps1',
    'tests/test_desktop_release_install.py',
    'tests/test_linux_desktop_install.py',
    'tests/test_desktop_background.py',
    'tests/test_runtime_instance.py',
    'tests/test_productivity.py',
    'tests/test_shared_search_service.py',
    'tools/prepare_windows_voice.py',
    'tools/prepare_photo_faces.py',
    'tools/source_files.py',
    'tools/source_closure.py',
    'tools/source_screenshots.py',
    'tools/source_tests.py',
    'tools/runtime_docs.py',
    'tools/check_source.py',
    'tools/prepare_public_source.py',
    '.github/workflows/source-verification.yml',
    'tools/android/brain_assets.py',
    'tools/android/build_sqlcipher.py',
    'tools/android/sqlcipher-build-inputs.json',
    'tools/android/package_app.py',
    'tools/android/p4a_distribution.py',
    'tools/android/prepare_gradle.py',
    'tools/android/verify_release.py',
    'tools/android/package_notices.py',
    'tools/android/local_model_assets.py',
    'tools/android/prepare_scratch_voice.py',
    'tools/android/scratch-voice-inputs.json',
    'tools/android/medium-voice-inputs.json',
    'tools/android/scratch-voice-conversion.lock',
    'tools/android/build_espeak_data.py',
    'tools/android/espeak-data-inputs.json',
    'tools/android/build_sherpa_runtime.py',
    'tools/android/sherpa-runtime-inputs.json',
    'tools/android/product_distribution.py',
    'tools/android/runtime-distributions.json',
    'tools/android/prepared-build-pins.json',
    'tools/android/build-wheel-inputs.json',
    'tools/android/product-recipe-inputs.json',
    'tools/android/licenses/PYTHON-FOR-ANDROID-LICENSE',
    'tools/android/licenses/CFFI-LICENSE',
    'tools/android/licenses/SQLCIPHER-COMMUNITY-LICENSE.md',
    'tools/android/corebuild/run_core_build.py',
    'tools/android/corebuild/run_product_core_build.py',
    'tools/android/corebuild/android_build_metadata.py',
    'tools/android/corebuild/prepare_build_env.py',
    'tools/android/corebuild/provision_toolchain.py',
    'tools/android/corebuild/build_host_tools.py',
    'tools/android/corebuild/prepare_product_build_wheels.py',
    'tools/android/corebuild/android-recipe-build.lock',
    'tools/android/corebuild/host-build-requirements.lock',
    'tools/android/corebuild/product_recipes/bcrypt/__init__.py',
    'tools/android/corebuild/product_recipes/cffi/__init__.py',
    'tools/android/corebuild/product_recipes/cffi/disable-pkg-config.patch',
    'tools/android/corebuild/product_recipes/cryptography/__init__.py',
    'tools/android/corebuild/product_recipes/pycparser/__init__.py',
    'tools/android/sdk_metadata.py',
    'tools/android/voice_assets.py',
    *RUNTIME_DOCS,
    'tools/prepare_memory_runtime.py',
    'tools/prepare_photo_runtime.py',
    'tests/test_desktop_voice_install.py',
    'tests/test_voice_runtime.py',
    'docs/voice-notices/THORSTEN-PIPER.md',
    'docs/voice-notices/MODEL_CARD.md',
    'docs/voice-notices/PIPER-COPYING',
    'docs/voice-notices/WHISPER_CPP_LICENSE',
    'tests/test_linux_setup.py',
    'tests/test_demo_guard.py',
    'tests/test_launcher.py',
    'tests/test_assistant_credentials.py',
    'tests/test_stream_completion.py',
    'tests/test_device_sync.py',
    'tests/test_composer_drafts.py',
    'tests/myai_composer_drafts.test.mjs',
    'tests/test_device_sync_store.py',
    'tests/test_device_sync_version.py',
    'tests/test_device_chat_records.py',
    'tests/test_conversation_tool.py',
    'tests/test_context_memory_flow.py',
    'tests/test_memory_recall.py',
    'tests/test_local_chat_search.py',
    'tests/test_context_sources.py',
    'tests/test_calendar_oauth.py',
    'tests/test_calendar_import_scope.py',
    'tests/test_mail_query.py',
    'tests/test_mail_workflows.py',
    'tests/test_mail_attachments.py',
    'tests/test_mail_send_approval.py',
    'tests/test_managed_mail_send.py',
    'tests/test_outbound_mail_attachments.py',
    'tests/test_mail_chat.py',
    'tests/test_android_local_model.py',
    'tests/test_android_model_install.py',
    'tests/test_android_private_helpers.py',
    'tests/test_deep_research_bridge.py',
    'tests/test_deep_research_integration.py',
    'tests/test_web_access.py',
    'tests/test_research_defaults.py',
    'tests/test_document_collaboration.py',
    'tests/test_document_revisions.py',
    'tests/myai_document_collaboration.test.mjs',
    'tests/myai_voice_flow.test.mjs',
    'tests/myai_mail_voice.test.mjs',
    'tests/myai_android_mail.test.mjs',
    'tests/myai_web_toggle.test.mjs',
    'tests/myai_agent_work.test.mjs',
    'tests/myai_organizer.test.mjs',
    'tests/test_device_attachment_sync.py',
    'tests/test_device_document_records.py',
    'tests/test_device_calendar_catalog.py',
    'tests/test_device_calendar_records.py',
    'tests/test_mcp_transport.py',
    'tests/test_mcp_routes.py',
    'tests/synthetic_service.py',
    'tests/myai_services.test.mjs',
    'tests/test_device_gallery_files.py',
    'tests/test_device_gallery_records.py',
    'tests/test_device_skill_bundle_recovery.py',
    'tests/test_device_work_records.py',
    'tests/test_backup_archive.py',
    'tests/test_backup_files.py',
    'tests/test_backup_integration.py',
    'tests/test_agent_work_backup.py',
    'tests/test_drive_backup.py',
    'tests/test_role_images.py',
    'tests/test_device_preference_records.py',
    'tests/test_device_upload_store.py',
    'tests/test_device_discovery.py',
    'tests/test_direct_note_session.py',
    'tests/test_network_guard.py',
    'tests/test_device_preview_routes.py',
    'tests/test_session_image_cleanup.py',
    'tests/test_brain_assets.py',
    'tests/android/test_sdk_metadata.py',
    'tests/android/test_p4a_distribution.py',
    'tests/android/test_voice_assets.py',
    'tests/android/test_package_app.py',
    'tests/android/test_verify_release.py',
    'tests/android/test_package_notices.py',
    'tests/android/test_product_distribution.py',
    *SOURCE_TESTS,
)
MAPPED_FILES = {'docs/public/README.md': 'README.md', 'docs/public/ANDROID.md': 'platforms/android/README.md'}
ANDROID_FILES = (
    'HostWebView.java',
    'BrainUnlock.java',
    'LocalSpeech.java',
    'GoogleCalendarAuthorization.java',
    'ReminderAlarms.java',
    'ReminderReceiver.java',
    'AutomationNotices.java',
    'AwayNotices.java',
    'AwaySignal.java',
    'AwayState.java',
    'CameraPhotos.java',
    'ShareIntake.java',
    'AppDownloads.java',
    'main.py',
    'shell_port.py',
    'shell_capability.py',
    'dev_reload.py',
    'shell_network_security.xml',
    'shell_data_extraction.xml',
    'patch_activity.py',
    'voice_whisper/whisper_bridge.cpp',
    'voice_whisper/CMakeLists.txt',
    'voice_whisper/README.md',
    'voice_whisper/build.sh',
    'voice_whisper/WHISPER-LICENSE.txt',
    'local_llama/llama_bridge.cpp',
    'local_llama/CMakeLists.txt',
    'local_llama/build.sh',
    'local_llama/README.md',
    'local_llama/LLAMA-LICENSE.txt',
    'voice_notices/ESPEAK-NG-COPYING.txt',
    'voice_notices/SHERPA-ONNX-LICENSE.txt',
    'voice_notices/ESPEAK-NG-COPYING.APACHE.txt',
    'voice_notices/ESPEAK-NG-COPYING.BSD2.txt',
    'voice_notices/ESPEAK-NG-COPYING.UCD.txt',
    'voice_notices/PIPER-PHONEMIZE-LICENSE.txt',
    'voice_notices/KOTLIN-LICENSE.txt',
    'voice_notices/SOURCES.md',
    'voice_notices/ONNXRUNTIME-LICENSE.txt',
    'voice_notices/ONNXRUNTIME-ThirdPartyNotices.txt',
)
# A complete key block requires an actual base64 body, avoiding documentation
# that merely mentions PEM markers. Never print the matching content.
PRIVATE_KEY = re.compile(
    rb'-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----\s*[A-Za-z0-9+/=\r\n]{32,}\s*-----END (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----'
)


def checked_file(root, relative):
    """Reject links in every component, even when they point back into root."""
    p = PurePosixPath(relative)
    if p.is_absolute() or not p.parts or any(x in ('..', '.') for x in p.parts):
        raise ValueError('invalid selected path')
    current = root
    for part in p.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f'symlink in selected path: {relative}')
    if not current.is_file():
        raise ValueError(f'missing selected file: {relative}')
    return current


def _pinned_web_binaries(root):
    """Checksums of pinned third-party binaries (licenses/web/SOURCES.json), keyed by source path."""
    path = root / 'licenses/web/SOURCES.json'
    if not path.is_file():
        return {}
    pinned = {}
    for entry in json.loads(path.read_text(encoding='utf-8')).get('components', []):
        for name, digest in (entry.get('assets') or {}).items():
            if name.startswith('static/lib/') and name.endswith('.wasm'):
                pinned['myai/web/' + name.removeprefix('static/')] = digest
    return pinned


def selection(root):
    files = {name: name for name in ROOT_FILES}
    for source, target in MAPPED_FILES.items():
        path = root / source
        files[source if path.exists() or path.is_symlink() else target] = target
    files.update({f'platforms/android/{name}': f'platforms/android/{name}' for name in ANDROID_FILES})
    for prefix in PREFIXES:
        tree = root / prefix.rstrip('/')
        if tree.is_symlink() or not tree.is_dir():
            raise ValueError(f'missing or linked {prefix} directory')
        for path in tree.rglob('*'):
            if path.is_symlink():
                raise ValueError(f'symlink in source tree: {path.relative_to(root).as_posix()}')
    # These unused marks have no documented source or redistribution terms.
    for name in source_files(root):
        if name.startswith('myai/web/icons/') and PurePosixPath(name).name in UNDOCUMENTED_MARKS:
            continue
        checked_file(root, name)
        files[name] = name
    if len(set(files.values())) != len(files):
        raise ValueError('duplicate export destination')
    pinned = _pinned_web_binaries(root)
    for source in sorted(files):
        content = checked_file(root, source).read_bytes()
        # Pinned decoders (WebAssembly) pass only with the checksum recorded in licenses/web/SOURCES.json.
        if source in pinned and hashlib.sha256(content).hexdigest() == pinned[source]:
            continue
        # Pinned UI images and fonts are assets, not executables or models.
        asset = source.startswith('myai/web/') and Path(source).suffix in {
            '.png',
            '.ico',
            '.ttf',
            '.woff2',
        }
        if (b'\0' in content and not asset) or PRIVATE_KEY.search(content):
            raise ValueError(f'suspicious content in selected file: {source}')
    return files


def _output_path(root, destination):
    destination = Path(os.path.abspath(destination))
    if destination == root or root in destination.parents:
        raise ValueError('output must be outside the source tree')
    # Do not traverse a pre-existing symlink in any output ancestor.
    for parent in (destination, *destination.parents):
        if parent.is_symlink():
            raise ValueError('output path contains a symlink')
    return destination


def export(root, destination, files, images=None, gallery=False):
    """Copy the selection to a new folder.

    images ({name: bytes}) go to docs/screenshots/; with gallery the README shows them (tools/source_screenshots.py).
    """
    destination = _output_path(root, destination)
    images = images or {}
    readme = None
    if gallery:
        sources = [source for source, target in files.items() if target == 'README.md']
        if not sources or not images:
            raise ValueError('Screenshots brauchen eine README und sechzehn Bilder')
        readme = source_screenshots.with_gallery(checked_file(root, sources[0]).read_text(encoding='utf-8'))
    if any(target.startswith(source_screenshots.FOLDER + '/') for target in files.values()):
        raise ValueError('docs/screenshots/ ist für die Screenshot-Beigabe reserviert')
    destination.mkdir()  # atomic refusal of existing files or directories
    for source, target in sorted(files.items(), key=lambda item: item[1]):
        src = checked_file(root, source)
        dest = destination / target
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents accidental replacement if output is modified.
        with src.open('rb') as infile, dest.open('xb') as outfile:
            if target == 'README.md' and readme is not None:
                outfile.write(readme.encode('utf-8'))
            else:
                shutil.copyfileobj(infile, outfile)
        os.chmod(dest, src.stat().st_mode & 0o777)
    for name, content in sorted(images.items()):
        dest = destination / source_screenshots.FOLDER / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as outfile:
            outfile.write(content)
    write_listing(destination, [target for target in files.values() if target.startswith(PREFIXES)])


def export_zip(root, destination, files, desktop_version=None, linux_whisper=None, linux_whisper_avx2=None):
    variants = (
        (linux_whisper, LINUX_SPEECH_BINARY, 'binary'),
        (linux_whisper_avx2, LINUX_SPEECH_AVX2_BINARY, 'avx2_binary'),
    )
    if desktop_version is not None:
        validate_payload_paths([*files.values(), *(target for binary, target, _ in variants if binary is not None)])
    destination = _output_path(root, destination)
    with destination.open('xb') as output:
        try:
            with ZipFile(output, 'w', compression=ZIP_DEFLATED, compresslevel=8) as archive:
                hashes = {}
                for source, target in sorted(files.items(), key=lambda item: item[1]):
                    path = checked_file(root, source)
                    entry = ZipInfo('MyAI/' + target)
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFREG | stat.S_IMODE(path.stat().st_mode)) << 16
                    content = path.read_bytes()
                    archive.writestr(entry, content, compress_type=ZIP_DEFLATED, compresslevel=8)
                    if desktop_version is not None:
                        hashes[target] = hashlib.sha256(content).hexdigest()
                for binary, target, key in variants:
                    if binary is None:
                        continue
                    pin = json.loads((root / 'docs/voice-linux.json').read_text(encoding='utf-8'))[key]
                    if not binary.is_file() or binary.stat().st_size != pin['bytes']:
                        raise ValueError('Linux-Whisper-Binary fehlt oder hat eine abweichende Größe')
                    content = binary.read_bytes()
                    if hashlib.sha256(content).hexdigest() != pin['sha256']:
                        raise ValueError('Linux-Whisper-Binary stimmt nicht mit dem geprüften Stand überein')
                    entry = ZipInfo('MyAI/' + target)
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFREG | 0o755) << 16
                    archive.writestr(entry, content, compress_type=ZIP_DEFLATED, compresslevel=8)
                    hashes[target] = pin['sha256']
                if desktop_version is not None:
                    entry = ZipInfo('MyAI/' + MANIFEST)
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFREG | 0o644) << 16
                    receipt = {'format': 1, 'version': desktop_version, 'files': hashes}
                    archive.writestr(entry, json.dumps(receipt, indent=2) + '\n', compress_type=ZIP_DEFLATED)
        except BaseException:
            output.close()
            destination.unlink(missing_ok=True)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--list', action='store_true', help='list selected relative paths (default)')
    group.add_argument('--output', type=Path, help='create a new directory outside this source tree')
    group.add_argument('--zip', type=Path, help='create a deterministic source ZIP outside this tree')
    group.add_argument('--desktop-zip', type=Path, help='write a desktop package with checked source files')
    parser.add_argument(
        '--screenshots',
        type=Path,
        help='with --output: folder with chat, projekt, dokument and todo as -pc.png and -mobil.png for the README',
    )
    parser.add_argument('--release-version', help='numeric version for the desktop package')
    parser.add_argument(
        '--linux-whisper-binary', type=Path, help='checked native build for a desktop package with Linux speech'
    )
    parser.add_argument(
        '--linux-whisper-avx2-binary', type=Path, help='checked accelerated build for Linux x64 CPUs with AVX2'
    )
    args = parser.parse_args(argv)
    try:
        if args.screenshots is not None and not args.output:
            raise ValueError('--screenshots needs --output')
        if bool(args.desktop_zip) != bool(args.release_version):
            raise ValueError('--desktop-zip and --release-version must be used together')
        if args.linux_whisper_binary is not None and not args.desktop_zip:
            raise ValueError('--linux-whisper-binary needs --desktop-zip')
        if args.linux_whisper_avx2_binary is not None and args.linux_whisper_binary is None:
            raise ValueError('--linux-whisper-avx2-binary needs the compatible --linux-whisper-binary fallback')
        files = selection(ROOT)
        check_runtime_docs(ROOT, files)
        # New pictures replace the README place; a public checkout otherwise keeps the pictures it carries.
        images = {}
        if args.output:
            images = source_screenshots.read(args.screenshots) if args.screenshots else source_screenshots.carried(ROOT)
        generated = [LISTING, *(f'{source_screenshots.FOLDER}/{name}' for name in images)]
        gaps = missing_dependencies(ROOT, files, generated)
        if gaps:
            raise ValueError('Auswahl unvollständig: ' + '; '.join(gaps))
        if args.output:
            export(ROOT, args.output, files, images, gallery=args.screenshots is not None)
            print(f'Created source snapshot: {len(files)} files')
        elif args.zip:
            export_zip(ROOT, args.zip, files)
            print(f'Created source ZIP: {len(files)} files')
        elif args.desktop_zip:
            version = release_version(args.release_version)
            export_zip(
                ROOT,
                args.desktop_zip,
                files,
                desktop_version=version,
                linux_whisper=args.linux_whisper_binary,
                linux_whisper_avx2=args.linux_whisper_avx2_binary,
            )
            payload_count = len(files) + bool(args.linux_whisper_binary) + bool(args.linux_whisper_avx2_binary)
            print(f'Created desktop ZIP {version}: {payload_count} package files plus manifest')
        else:
            for source, target in sorted(files.items(), key=lambda item: item[1]):
                print(target if source == target else f'{target} <- {source}')
            print(f'Total: {len(files)} files')
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f'Export refused: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
