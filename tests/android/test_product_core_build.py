import os
from pathlib import Path
import signal
import sys

import pytest
import run_product_core_build as build


def test_plan_reuses_cache_with_separate_dist_and_pinned_recipes():
    args = build.args_for('x86_64')
    assert '--dist-name=myai-product-probe-r3' in args
    assert '--storage-dir=' + str(build.core._native_for('x86_64') / 'p4a') in args
    assert '--skip-prebuilt' in args
    assert '--local-recipes=' + str(build.RECIPES) in args
    assert build.checked_recipes()


def test_inventory_rejects_missing_root_and_detects_structure(tmp_path):
    root = tmp_path / 'dist'
    with pytest.raises(ValueError):
        build.inventory(root)
    root.mkdir()
    target = root / 'file'
    target.write_text('same')
    before = build.inventory(root)
    (root / 'empty').mkdir()
    assert before != build.inventory(root)
    (root / 'empty').rmdir()
    target.chmod(0o600)
    before = build.inventory(root)
    target.chmod(0o644)
    assert before != build.inventory(root)
    target.unlink()
    target.symlink_to(tmp_path / 'not-followed')
    row = build.inventory(root)['file']
    assert row['type'] == 'symlink' and 'sha256' not in row


def test_start_receipt_failure_closes_own_child(tmp_path):
    pids = []
    old_handler = signal.getsignal(signal.SIGTERM)

    def fail(pid):
        pids.append(pid)
        raise OSError('synthetic receipt failure')

    with (tmp_path / 'log').open('w') as log:
        with pytest.raises(OSError, match='receipt failure'):
            build.run_child(
                [sys.executable, '-c', 'import time;time.sleep(120)'], {'PATH': os.defpath}, tmp_path, log, (), fail
            )
    assert signal.getsignal(signal.SIGTERM) == old_handler
    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], 0)


def test_generated_helper_reset_refuses_foreign_and_preserves_source(tmp_path):
    shared = tmp_path / 'native'
    work = tmp_path / 'receipt'
    work.mkdir()
    helper = shared / 'p4a/build/venv'
    helper.mkdir(parents=True)
    (helper / 'sentinel').write_text('generated')
    (helper / 'pyvenv.cfg').write_text('home = /unrelated\nversion = 3.13.4\n')
    with pytest.raises(ValueError):
        build.reset_generated_helper(shared, work)
    assert (helper / 'sentinel').exists()
    home = shared / 'p4a/build/other_builds/hostpython3/desktop/hostpython3/native-build/root/usr/local/bin'
    home.mkdir(parents=True)
    (home / 'python').write_text('retain')
    (helper / 'pyvenv.cfg').write_text('home = ' + str(home) + '\nversion = 3.13.4\n')
    proof = build.reset_generated_helper(shared, work)
    assert not helper.exists() and Path(proof['proof']).exists()
    assert (home / 'python').read_text() == 'retain'
