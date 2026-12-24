"""Development reload for debuggable test builds only.

tools/android/dev_sync.py copies MyAI's own source files (myai/, licenses/)
with a manifest of SHA-256 digests through `adb shell run-as`
into the app's private folder files/dev-source. Only adb on a debuggable build
can write there. At start the app copies exactly the listed, verified files
into files/dev-root and runs from that copy; the other top-level folders of the
APK (models, docs, native helpers) are linked in unchanged. Changed web files
are taken over on the next page load and the open page reloads by itself;
Python changes need an app restart, which dev_sync.py performs.

Builds without --dev-reload never contain this module or its marker file.
"""

import asyncio
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import threading

MARKER = 'android_dev_reload'
FORMAT = 'myai-dev-source-v1'
PREFIXES = ('myai/', 'licenses/')
STATIC = 'myai/web/'
CODE_DIRS = ('myai', 'licenses')
MAX_FILES = 5000
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_BYTES = 64 * 1024 * 1024
STAMP_PATH = '/myai/dev/stamp'
SCRIPT_PATH = '/myai/dev/reload.js'
_SCRIPT = b"""(() => {
  let current = null;
  const poll = async () => {
    try {
      const response = await fetch('/myai/dev/stamp', {cache: 'no-store'});
      if (response.ok) {
        const {stamp} = await response.json();
        if (current !== null && stamp !== current) location.reload();
        current = stamp;
      }
    } catch (_) {}
    setTimeout(poll, 1500);
  };
  poll();
})();
"""


def _sha(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _manifest(source):
    """(validated file list, stamp) from one read, or None when nothing has been synced."""
    path = Path(source) / 'manifest.json'
    if not path.is_file() or path.is_symlink():
        return None
    if path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError('Development source manifest too large')
    raw = path.read_bytes()
    data = json.loads(raw)
    files = data.get('files') if isinstance(data, dict) and data.get('format') == FORMAT else None
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        raise ValueError('Invalid development source manifest')
    for name, digest in files.items():
        parts = PurePosixPath(name).parts
        if (
            not isinstance(name, str)
            or not name.startswith(PREFIXES)
            or '\\' in name
            or '\x00' in name
            or '..' in parts
            or '.' in parts
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(c not in '0123456789abcdef' for c in digest)
        ):
            raise ValueError('Invalid development source entry')
    return files, hashlib.sha256(raw).hexdigest()


def _no_links(base, path):
    for parent in (path, *path.parents):
        if parent == base:
            return
        if parent.is_symlink():
            raise ValueError('Linked development source path')
    raise ValueError('Development source path outside its folder')


def _copy(source, target, name, digest, budget):
    origin, destination = Path(source) / name, Path(target) / name
    _no_links(Path(source), origin)
    if not origin.is_file():
        raise ValueError('Missing development source file')
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Never write through a link into the APK's own files.
    _no_links(Path(target), destination)
    temporary = destination.with_name(destination.name + '.part')
    shutil.copyfile(origin, temporary)
    budget[0] -= temporary.stat().st_size
    # Verify the copy that will run, not the synced original.
    if budget[0] < 0 or _sha(temporary) != digest:
        temporary.unlink()
        raise ValueError('Development source too large or not matching its digest')
    temporary.replace(destination)


class DevSource:
    """Private, verified copy of the synced sources."""

    def __init__(self, root, files):
        self.bundled = Path(root).resolve()
        self.source = Path(files) / 'dev-source'
        self.root = Path(files) / 'dev-root'
        self.stamp = None
        self.restart_needed = False
        self._mtime = None
        self._files = {}
        self._lock = threading.Lock()

    def prepare(self):
        """Build the run root from the synced files; returns None when nothing is synced."""
        manifest = _manifest(self.source)
        if manifest is None:
            return None
        files, stamp = manifest
        fresh = self.root.with_name('dev-root.new')
        shutil.rmtree(fresh, ignore_errors=True)
        fresh.mkdir(mode=0o700)
        budget = [MAX_BYTES]
        for name, digest in sorted(files.items()):
            _copy(self.source, fresh, name, digest, budget)
        for entry in self.bundled.iterdir():
            if entry.name not in CODE_DIRS:
                (fresh / entry.name).symlink_to(entry)
        shutil.rmtree(self.root, ignore_errors=True)
        fresh.replace(self.root)
        self._files, self.stamp = files, stamp
        self._mtime = self._manifest_mtime()
        return self.root

    def _manifest_mtime(self):
        try:
            return (self.source / 'manifest.json').stat().st_mtime_ns
        except OSError:
            return None

    def refresh(self):
        """Take over changed web files; report Python changes as needing a restart."""
        with self._lock:
            if self._mtime is not None and self._manifest_mtime() == self._mtime:
                return
            manifest = _manifest(self.source)
            if manifest is None or manifest[1] == self.stamp:
                self._mtime = self._manifest_mtime()
                return
            files, stamp = manifest
            budget = [MAX_BYTES]
            for name, digest in sorted(files.items()):
                if self._files.get(name) == digest:
                    continue
                if name.startswith(STATIC):
                    _copy(self.source, self.root, name, digest, budget)
                    self._files[name] = digest  # each web file is either old or new and verified
                else:
                    self.restart_needed = True
            for name in set(self._files) - set(files):
                if name.startswith(STATIC):
                    destination = self.root / name
                    _no_links(self.root, destination)
                    destination.unlink(missing_ok=True)
                    del self._files[name]
                else:
                    self.restart_needed = True
            self.stamp = stamp
            self._mtime = self._manifest_mtime()


async def _respond(send, status, content_type, body):
    await send(
        {
            'type': 'http.response.start',
            'status': status,
            'headers': [(b'content-type', content_type), (b'cache-control', b'no-store')],
        }
    )
    await send({'type': 'http.response.body', 'body': body})


def wrap(app, dev):
    """ASGI wrapper: stamp and reload script routes, script tag on the start page."""

    async def wrapped(scope, receive, send):
        if scope['type'] != 'http':
            return await app(scope, receive, send)
        path = scope.get('path', '')
        if path == STAMP_PATH:
            try:
                await asyncio.to_thread(dev.refresh)
                body = json.dumps({'stamp': dev.stamp, 'restart_needed': dev.restart_needed}).encode()
                return await _respond(send, 200, b'application/json', body)
            except Exception:
                return await _respond(send, 409, b'application/json', b'{"error":"invalid development source"}')
        if path == SCRIPT_PATH:
            return await _respond(send, 200, b'text/javascript', _SCRIPT)
        if path != '/' or scope.get('method') != 'GET':
            return await app(scope, receive, send)
        try:
            await asyncio.to_thread(dev.refresh)
        except Exception:
            pass  # serve the web files copied so far; each one matched its digest
        # Ask for an uncompressed page so the script tag can be added.
        scope = {**scope, 'headers': [(k, v) for k, v in scope['headers'] if k.lower() != b'accept-encoding']}
        start, chunks = None, []

        async def capture(message):
            nonlocal start
            if message['type'] == 'http.response.start':
                start = message
                return
            chunks.append(message.get('body', b''))
            if message.get('more_body'):
                return
            body = b''.join(chunks)
            headers = [(k, v) for k, v in start['headers'] if k.lower() != b'content-length']
            content_type = dict((k.lower(), v) for k, v in start['headers']).get(b'content-type', b'')
            if start['status'] == 200 and content_type.startswith(b'text/html') and b'</body>' in body:
                tag = f'<script src="{SCRIPT_PATH}"></script>'.encode()
                body = body.replace(b'</body>', tag + b'</body>', 1)
            headers.append((b'content-length', str(len(body)).encode()))
            await send({**start, 'headers': headers})
            await send({'type': 'http.response.body', 'body': body})

        await app(scope, receive, capture)

    return wrapped


def enabled(root):
    return (Path(root) / MARKER).is_file()
