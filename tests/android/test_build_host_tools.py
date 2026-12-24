import hashlib
import io
from pathlib import Path
import tarfile

import pytest
import build_host_tools as build


def archive(path, entries):
    with tarfile.open(path, 'w:xz') as tf:
        for name, kind, payload in entries:
            info = tarfile.TarInfo(name)
            if kind == 'file':
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            else:
                info.type = tarfile.SYMTYPE
                info.linkname = payload
                tf.addfile(info)


def test_markers_and_no_foreign_directory_reuse(tmp_path):
    work, prefix = tmp_path / 'work', tmp_path / 'env/host'
    assert build.init_dirs(work, prefix) == (work, prefix)
    assert build.init_dirs(work, prefix) == (work, prefix)
    (work / '.myai-gnu-owned').write_text('foreign')
    with pytest.raises(ValueError):
        build.init_dirs(work, prefix)


def test_parent_symlink_refused(tmp_path):
    actual = tmp_path / 'actual'
    actual.mkdir()
    (tmp_path / 'alias').symlink_to(actual, target_is_directory=True)
    with pytest.raises(ValueError):
        build.init_dirs(tmp_path / 'alias/work', tmp_path / 'prefix')
    assert not (actual / 'work').exists()


def test_pinned_size_and_hash(tmp_path):
    p = tmp_path / 'a'
    p.write_bytes(b'data')
    good = hashlib.sha256(b'data').hexdigest()
    assert build.verify_archive(p, 4, good)
    assert not build.verify_archive(p, 3, good)
    assert not build.verify_archive(p, 4, '0' * 64)
    with pytest.raises(ValueError):
        build.download('https://invalid.test/file', p, 4, '0' * 64)


def test_extract_good_and_licenses(tmp_path):
    p = tmp_path / 'a.tar.xz'
    archive(p, [('demo/COPYING', 'file', b'GNU GENERAL PUBLIC LICENSE'), ('demo/configure', 'file', b'ok')])
    build.extract_safe(p, tmp_path / 'demo', 'demo')
    assert build.license_evidence(tmp_path / 'demo')[0]['license_markers'] == ['GNU GENERAL PUBLIC LICENSE']
    with pytest.raises(ValueError):
        build.extract_safe(p, tmp_path / 'demo', 'demo')


@pytest.mark.parametrize('bad', ['../outside', '/absolute', 'demo/../../outside'])
def test_extract_rejects_traversal(tmp_path, bad):
    p = tmp_path / 'a.tar.xz'
    archive(p, [('demo/ok', 'file', b'ok'), (bad, 'file', b'x')])
    with pytest.raises((ValueError, tarfile.FilterError)):
        build.extract_safe(p, tmp_path / 'demo', 'demo')
    assert not (tmp_path / 'outside').exists() and not (tmp_path / 'demo').exists()


def test_extract_rejects_symlink_escape(tmp_path):
    p = tmp_path / 'a.tar.xz'
    archive(p, [('demo/link', 'link', '../../outside')])
    with pytest.raises((ValueError, tarfile.FilterError)):
        build.extract_safe(p, tmp_path / 'demo', 'demo')
    assert not (tmp_path / 'demo').exists()


def test_source_tree_digest_detects_edits(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    (root / 'file').write_text('original')
    before = build.source_tree_sha256(root)
    (root / 'file').write_text('modified')
    assert build.source_tree_sha256(root) != before


def test_extract_rejects_internal_symlink_that_could_retarget_after_move(tmp_path):
    p = tmp_path / 'a.tar.xz'
    archive(p, [('demo/link', 'link', '../other')])
    with pytest.raises(ValueError):
        build.extract_safe(p, tmp_path / 'demo', 'demo')
    assert not (tmp_path / 'demo').exists()
