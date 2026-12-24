import hashlib
import io
import json
from pathlib import Path
import stat
import zipfile

import pytest

import provision_toolchain as p


class Response:
    def __init__(self, data, url):
        self.data, self.url, self.pos = data, url, 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def geturl(self):
        return self.url

    def read(self, size):
        chunk = self.data[self.pos : self.pos + size]
        self.pos += len(chunk)
        return chunk


class Opener:
    def __init__(self, data, *, url=None, broken=False):
        self.data, self.url, self.broken, self.calls = data, url, broken, 0

    def open(self, request, timeout):
        self.calls += 1
        if self.broken:
            raise OSError('simulated interruption')
        return Response(self.data, self.url or request.full_url)


def fake_item(monkeypatch, data):
    item = {'url': p.BASE + 'synthetic.zip', 'bytes': len(data), 'sha1_publisher': hashlib.sha1(data).hexdigest()}
    monkeypatch.setattr(p, 'ALLOWLIST', {'synthetic': ('synthetic.zip', len(data), item['sha1_publisher'])})
    return item


def archive(*entries):
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, 'w') as zf:
        for name, value in entries:
            zf.writestr(name, value)
    return bio.getvalue()


def test_plan_only_has_no_side_effects(tmp_path, monkeypatch, capsys):
    data = archive(('bin/tool', b'test'))
    item = fake_item(monkeypatch, data)
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps({'android_archives': {'synthetic': item}}))
    monkeypatch.setattr(p, 'load_plan', lambda: {'synthetic': item})
    monkeypatch.setattr(p, 'DEST', tmp_path / 'must-not-exist')
    monkeypatch.setattr(p, 'prepare', lambda *_: pytest.fail('plan initiated download'))
    monkeypatch.setattr('sys.argv', ['provision_toolchain.py'])
    assert p.main() == 0
    assert not p.DEST.exists()
    assert json.loads(capsys.readouterr().out)['action'] == 'plan_only'


def test_verified_download_reuse_and_interruption(tmp_path, monkeypatch):
    body = archive(('bin/tool', b'hello'))
    item = fake_item(monkeypatch, body)
    opener = Opener(body)
    path, digest, reused = p.download(item, tmp_path, opener=opener)
    assert not reused and digest == hashlib.sha256(body).hexdigest() and path.read_bytes() == body
    assert p.download(item, tmp_path, opener=opener)[2] and opener.calls == 1
    path.write_bytes(b'corrupt sentinel')
    with pytest.raises(OSError):
        p.download(item, tmp_path, opener=Opener(body, broken=True))
    assert path.read_bytes() == b'corrupt sentinel'
    assert not list(tmp_path.glob('.download-*'))
    with pytest.raises(ValueError):
        p.download(item, tmp_path, opener=Opener(body + b'x'))
    assert path.read_bytes() == b'corrupt sentinel'
    with pytest.raises(ValueError):
        p.download(item, tmp_path, opener=Opener(b'X' * len(body)))
    assert path.read_bytes() == b'corrupt sentinel'
    with pytest.raises(ValueError):
        p.download(item, tmp_path, opener=Opener(body, url='https://example.invalid/steal'))
    assert path.read_bytes() == b'corrupt sentinel'


def test_cache_marker_lock_and_foreign_paths(tmp_path):
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    (foreign / 'do-not-touch').write_text('sentinel')
    with pytest.raises(ValueError):
        with p.owned_cache(foreign):
            pass
    assert (foreign / 'do-not-touch').read_text() == 'sentinel'
    assert {x.name for x in foreign.iterdir()} == {'do-not-touch'}
    own = tmp_path / 'owned'
    with p.owned_cache(own):
        assert (own / p.MARKER).is_file()
    with p.owned_cache(own):
        pass
    link = tmp_path / 'link'
    link.symlink_to(own, target_is_directory=True)
    with pytest.raises(ValueError):
        with p.owned_cache(link):
            pass


def test_interrupted_staging_is_not_reused_or_removed(tmp_path, monkeypatch):
    body = archive(('file', b'value'))
    item = fake_item(monkeypatch, body)
    target = tmp_path / 'cache'
    with p.owned_cache(target):
        (target / 'archives').mkdir()
        (target / 'archives' / '.download-interrupted.part').write_bytes(b'sentinel')
    monkeypatch.setattr(p, 'DEST', target)
    with pytest.raises(ValueError, match='unterbrochener'):
        p.prepare({'synthetic': item})
    assert (target / 'archives' / '.download-interrupted.part').read_bytes() == b'sentinel'


@pytest.mark.parametrize(
    'entries',
    [
        (('../escape', b'x'),),
        (('/absolute', b'x'),),
        (('a/../../escape', b'x'),),
        (('a\\b', b'x'),),
        (('a', b'x'), ('a/b', b'y')),
        (('same', b'x'), ('same', b'y')),
    ],
)
def test_archive_path_and_collision_rejected(tmp_path, entries):
    raw = archive(*entries)
    src = tmp_path / 'test.zip'
    src.write_bytes(raw)
    out = tmp_path / 'out'
    with pytest.raises(ValueError):
        p.extract(src, hashlib.sha256(raw).hexdigest(), out, 'test')
    assert not (out / 'test').exists()
    assert not list(out.glob('.extract-*'))
    assert not (tmp_path / 'escape').exists()


def test_zip_symlink_rejected_and_execution_mode_preserved(tmp_path):
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, 'w') as zf:
        sym = zipfile.ZipInfo('bad')
        sym.create_system = 3
        sym.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(sym, 'target')
    raw = bio.getvalue()
    src = tmp_path / 'bad.zip'
    src.write_bytes(raw)
    with pytest.raises(ValueError):
        p.extract(src, hashlib.sha256(raw).hexdigest(), tmp_path / 'out', 'bad')
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, 'w') as zf:
        exe = zipfile.ZipInfo('bin/tool')
        exe.create_system = 3
        exe.external_attr = (stat.S_IFREG | 0o755) << 16
        zf.writestr(exe, 'program')
    raw = bio.getvalue()
    src = tmp_path / 'good.zip'
    src.write_bytes(raw)
    target, reused = p.extract(src, hashlib.sha256(raw).hexdigest(), tmp_path / 'out', 'good')
    assert not reused and stat.S_IMODE((target / 'bin/tool').stat().st_mode) == 0o755
    assert p.extract(src, hashlib.sha256(raw).hexdigest(), tmp_path / 'out', 'good')[1]
    (target / 'bin/tool').write_text('modified')
    # A matching forged manifest must not replace validation against the ZIP.
    marker = target / p.EXTRACT_MARKER
    data = json.loads(marker.read_text())
    data['files']['bin/tool']['bytes'] = len(b'modified')
    data['files']['bin/tool']['sha256'] = hashlib.sha256(b'modified').hexdigest()
    marker.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        p.extract(src, hashlib.sha256(raw).hexdigest(), tmp_path / 'out', 'good')


def _link_zip(entries):
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, 'w') as zf:
        for name, value, is_link in entries:
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = ((stat.S_IFLNK if is_link else stat.S_IFREG) | 0o755) << 16
            zf.writestr(info, value)
    return bio.getvalue()


def test_safe_relative_symlink_chain_and_case_pairs(tmp_path):
    raw = _link_zip(
        [
            ('root/bin/Clang', 'first', False),
            ('root/bin/clang', 'second', False),
            ('root/bin/clang-19', 'binary', False),
            ('root/bin/clang++', 'clang-alias', True),
            ('root/bin/clang-alias', 'clang-19', True),
            ('root/sub/link', '../bin/clang++', True),
        ]
    )
    src = tmp_path / 'good.zip'
    src.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    result, _ = p.extract(src, sha, tmp_path / 'out', 'test')
    assert (result / 'root/sub/link').read_text() == 'binary'
    assert (result / 'root/bin/Clang').read_text() == 'first'
    assert (result / 'root/bin/clang').read_text() == 'second'
    assert p.extract(src, sha, tmp_path / 'out', 'test')[1]
    (result / 'root/bin/clang++').unlink()
    (result / 'root/bin/clang++').symlink_to('clang')
    with pytest.raises(ValueError):
        p.extract(src, sha, tmp_path / 'out', 'test')


@pytest.mark.parametrize(
    'entries',
    [
        [('root/a', '../../escape', True)],
        [('root/a', '/absolute', True)],
        [('root/a', 'missing', True)],
        [('root/a', 'missing/../good', True), ('root/good', 'x', False)],
        [('root/a', 'b', True), ('root/b', 'a', True)],
        [('root/a', 'dir', True), ('root/dir/file', 'x', False)],
        [('root/a', 'good', True), ('root/good', 'x', False), ('root/a/nested', 'x', False)],
    ],
)
def test_unsafe_link_targets_are_rejected(tmp_path, entries):
    raw = _link_zip(entries)
    src = tmp_path / 'bad.zip'
    src.write_bytes(raw)
    with pytest.raises(ValueError):
        p.extract(src, hashlib.sha256(raw).hexdigest(), tmp_path / 'out', 'bad')
    assert not (tmp_path / 'out/bad').exists()


def test_non_case_sensitive_target_is_rejected(tmp_path, monkeypatch):
    raw = archive(('root/a', 'a'))
    src = tmp_path / 'safe.zip'
    src.write_bytes(raw)
    monkeypatch.setattr(p, '_case_sensitive', lambda directory: False)
    with pytest.raises(ValueError, match='Groß-/Kleinschreibung'):
        p.extract(src, hashlib.sha256(raw).hexdigest(), tmp_path / 'out', 'test')
