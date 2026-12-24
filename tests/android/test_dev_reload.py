"""Development reload of the isolated test app: only verified, listed source files run."""

import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dev_reload = _load(ROOT / 'platforms/android/dev_reload.py', 'dev_reload_under_test')
dev_sync = _load(ROOT / 'tools/android/dev_sync.py', 'dev_sync_under_test')


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _sync(source, files):
    """What dev_sync.py leaves on the device: the files, then the manifest."""
    for name, data in files.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(data)
    manifest = {'format': dev_reload.FORMAT, 'files': {name: _sha(data) for name, data in files.items()}}
    (source / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')


@pytest.fixture
def app(tmp_path):
    bundled = tmp_path / 'app'
    (bundled / 'myai').mkdir(parents=True)
    (bundled / 'myai/old.py').write_text('OLD = 1\n')
    (bundled / 'runtime-assets/memory').mkdir(parents=True)
    (bundled / 'runtime-assets/memory/model.bin').write_bytes(b'model')
    (bundled / 'licenses').mkdir(parents=True)
    (bundled / 'licenses/LICENSE').write_text('licence')
    (bundled / dev_reload.MARKER).write_text('1')
    files = tmp_path / 'files'
    source = files / 'dev-source'
    source.mkdir(parents=True)
    return bundled, files, source


FILES = {
    'myai/new.py': b'NEW = 2\n',
    'myai/app/server.py': b'app = None\n',
    'myai/web/index.html': b'<html><body>v1</body></html>',
}


def test_nothing_synced_keeps_the_apk_sources(app):
    bundled, files, source = app
    assert dev_reload.DevSource(bundled, files).prepare() is None


def test_run_root_holds_verified_copies_and_the_apk_assets(app):
    bundled, files, source = app
    _sync(source, FILES)
    root = dev_reload.DevSource(bundled, files).prepare()
    assert root == files / 'dev-root'
    assert (root / 'myai/new.py').read_bytes() == FILES['myai/new.py']
    assert not (root / 'myai/new.py').is_symlink()
    assert not (root / 'myai/old.py').exists()  # code comes only from the sync
    assert (root / 'runtime-assets/memory/model.bin').read_bytes() == b'model'
    assert not (root / 'licenses').exists()  # all code and licence files come from the sync


@pytest.mark.parametrize(
    'name',
    ['../escape.py', '/abs/x.py', 'other/x.py', 'myai/../../x.py', 'myai\\x.py', 'myai/./x.py'],
)
def test_manifest_outside_the_source_folders_is_refused(app, name):
    bundled, files, source = app
    manifest = {'format': dev_reload.FORMAT, 'files': {name: _sha(b'x')}}
    (source / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    with pytest.raises(ValueError):
        dev_reload.DevSource(bundled, files).prepare()


def test_a_file_changed_after_its_digest_is_refused(app):
    bundled, files, source = app
    _sync(source, FILES)
    (source / 'myai/new.py').write_bytes(b'import os; os.system("x")\n')
    with pytest.raises(ValueError, match='digest'):
        dev_reload.DevSource(bundled, files).prepare()
    assert not (files / 'dev-root').exists()


def test_linked_source_file_is_refused(app, tmp_path):
    bundled, files, source = app
    _sync(source, FILES)
    (tmp_path / 'elsewhere.py').write_bytes(FILES['myai/new.py'])
    (source / 'myai/new.py').unlink()
    (source / 'myai/new.py').symlink_to(tmp_path / 'elsewhere.py')
    with pytest.raises(ValueError, match='Linked'):
        dev_reload.DevSource(bundled, files).prepare()


def test_reload_never_writes_through_a_link(app, tmp_path):
    bundled, files, source = app
    _sync(source, FILES)
    dev = dev_reload.DevSource(bundled, files)
    root = dev.prepare()
    outside = tmp_path / 'apk-static'
    outside.mkdir()
    shutil.rmtree(root / 'myai/web')
    (root / 'myai/web').symlink_to(outside)
    _sync(source, {**FILES, 'myai/web/index.html': b'changed'})
    dev._mtime = None
    with pytest.raises(ValueError, match='Linked'):
        dev.refresh()
    assert list(outside.iterdir()) == []


def test_web_changes_apply_live_and_python_changes_ask_for_a_restart(app):
    bundled, files, source = app
    _sync(source, FILES)
    dev = dev_reload.DevSource(bundled, files)
    root = dev.prepare()
    first = dev.stamp
    _sync(source, {**FILES, 'myai/web/index.html': b'<html><body>v2</body></html>'})
    dev._mtime = None  # file systems with coarse timestamps
    dev.refresh()
    assert dev.stamp != first
    assert (root / 'myai/web/index.html').read_bytes().endswith(b'v2</body></html>')
    assert dev.restart_needed is False
    _sync(source, {**FILES, 'myai/new.py': b'NEW = 3\n', 'myai/web/index.html': b'v2'})
    dev._mtime = None
    dev.refresh()
    assert dev.restart_needed is True
    assert (root / 'myai/new.py').read_bytes() == FILES['myai/new.py']  # running code is not swapped


def _call(app, path, headers=()):
    sent = []

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(message):
        sent.append(message)

    scope = {'type': 'http', 'method': 'GET', 'path': path, 'headers': list(headers)}
    asyncio.run(app(scope, receive, send))
    return sent[0], b''.join(m.get('body', b'') for m in sent[1:])


def test_start_page_gets_the_reload_script_and_stamp_route(app):
    bundled, files, source = app
    _sync(source, FILES)
    dev = dev_reload.DevSource(bundled, files)
    dev.prepare()
    seen = {}

    async def inner(scope, receive, send):
        seen['headers'] = scope['headers']
        page = b'<html><body>start</body></html>'
        await send(
            {
                'type': 'http.response.start',
                'status': 200,
                'headers': [(b'content-type', b'text/html; charset=utf-8'), (b'content-length', b'31')],
            }
        )
        await send({'type': 'http.response.body', 'body': page})

    wrapped = dev_reload.wrap(inner, dev)
    start, body = _call(wrapped, '/', [(b'accept-encoding', b'gzip')])
    assert body == b'<html><body>start<script src="/myai/dev/reload.js"></script></body></html>'
    assert dict(start['headers'])[b'content-length'] == str(len(body)).encode()
    assert seen['headers'] == []
    start, body = _call(wrapped, dev_reload.STAMP_PATH)
    assert json.loads(body) == {'stamp': dev.stamp, 'restart_needed': False}
    start, body = _call(wrapped, dev_reload.SCRIPT_PATH)
    assert b'location.reload()' in body


def test_sync_stages_exactly_the_packaged_sources(tmp_path):
    manifest, changed = dev_sync.stage(tmp_path)
    names = set(manifest['files'])
    assert names == set(dev_sync.source_files())
    assert 'myai/web/index.html' in names and 'myai/app/server.py' in names
    assert all(name.startswith(dev_reload.PREFIXES) for name in names)
    for name in ('myai/web/index.html', 'myai/memory_recall.py'):
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == manifest['files'][name]
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    assert dev_sync.stage(tmp_path)[1] == []


def test_packager_offers_reload_only_for_debuggable_builds(tmp_path):
    command = [sys.executable, str(ROOT / 'tools/android/package_app.py'), '--arch', 'x86_64']
    command += ['--work', str(tmp_path / 'myai-app-package-dev-plan')]
    for release in ('--installable', '--unsigned-release'):
        refused = subprocess.run([*command, '--dev-reload', release], capture_output=True, text=True)
        assert refused.returncode == 2 and 'only for debuggable development builds' in refused.stderr
    for allowed in (['--isolated-test'], []):
        plan = subprocess.run([*command, '--dev-reload', *allowed], capture_output=True, text=True, check=True)
        assert json.loads(plan.stdout)['dev_reload'] is True


def test_emulator_acceptance_stages_a_marked_but_valid_start_page(tmp_path):
    check_app = _load(ROOT / 'tools/android/check_app.py', 'check_app_under_test')
    check_app.stage_dev_source(tmp_path / 'dev-source')
    bundled = tmp_path / 'app'
    bundled.mkdir()
    root = dev_reload.DevSource(bundled, tmp_path).prepare()
    page = (root / 'myai/web/index.html').read_text(encoding='utf-8')
    assert check_app.DEV_PROBE in page


class _FakeDevice:
    def __init__(self, digests):
        self.digests = digests

    def adb(self, *args):
        return ''.join(f'{digest}  files/dev-root/{name}\n' for name, digest in self.digests.items())


def test_sync_reports_web_files_as_applied_only_when_the_app_holds_them():
    name = 'myai/web/index.html'
    manifest = {'files': {name: 'a' * 64}}
    assert dev_sync.applied(_FakeDevice({name: 'a' * 64}), 'pkg', manifest, [name], wait=0)
    assert not dev_sync.applied(_FakeDevice({name: 'b' * 64}), 'pkg', manifest, [name], wait=0)
    assert not dev_sync.applied(_FakeDevice({}), 'pkg', manifest, [name], wait=0)
