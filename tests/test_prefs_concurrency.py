"""Exercise preferences races with a temporary file and synthetic owners."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, BrokenBarrierError

import test_assistant_credentials  # installs synthetic import paths
from myai.api import prefs_routes


def test_concurrent_owners_are_not_lost(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    original = prefs_routes._load
    barrier = Barrier(2)

    def overlap_loads(**options):
        value = original(**options)
        try:
            barrier.wait(timeout=0.3)
        except BrokenBarrierError:
            pass  # A serialised reader cannot meet the barrier while holding the lock.
        return value

    monkeypatch.setattr(prefs_routes, '_load', overlap_loads)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(prefs_routes._save_for_user, owner, {'value': owner}) for owner in ('alice', 'bob')]
        for future in futures:
            future.result(timeout=5)
    monkeypatch.setattr(prefs_routes, '_load', original)
    assert prefs_routes._load_for_user('alice') == {'value': 'alice'}
    assert prefs_routes._load_for_user('bob') == {'value': 'bob'}


def test_atomic_partial_updates_preserve_same_and_other_owners(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    prefs_routes._save_for_user('bob', {'kept': 1})
    start = Barrier(8)

    def change(index):
        start.wait(timeout=5)
        prefs_routes._update_for_user('alice', lambda prefs: prefs.update({str(index): index}), inherit_legacy=False)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(change, index) for index in range(8)]
        for future in futures:
            future.result(timeout=5)
    assert prefs_routes._load_for_user('alice') == {str(index): index for index in range(8)}
    assert prefs_routes._load_for_user('bob') == {'kept': 1}


def test_owner_scoped_update_does_not_adopt_unowned_legacy_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    prefs_routes._save({'legacy_private': 'unknown owner'})
    prefs_routes._update_for_user('alice', lambda prefs: prefs.update({'new': 1}), inherit_legacy=False)
    assert prefs_routes._load_for_user('alice') == {'new': 1}


def test_concurrent_calendar_migration_keeps_one_identity_and_other_settings(monkeypatch, tmp_path):
    from myai.engine.caldav_sync import _load_caldav_accounts

    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    prefs_routes._save_for_user(
        'alice', {'caldav': {'url': 'https://synthetic.invalid/calendar', 'username': 'fake'}, 'memory_enabled': False}
    )
    start = Barrier(3)

    def migrate():
        start.wait(timeout=5)
        return _load_caldav_accounts('alice')

    def catalog():
        start.wait(timeout=5)
        prefs_routes._update_for_user('alice', lambda prefs: prefs.update({'synthetic_catalog': 32000}))

    with ThreadPoolExecutor(max_workers=3) as pool:
        first, second, update = pool.submit(migrate), pool.submit(migrate), pool.submit(catalog)
        a, b = first.result(timeout=5), second.result(timeout=5)
        update.result(timeout=5)
    prefs = prefs_routes._load_for_user('alice')
    assert len(a) == len(b) == 1 and a[0]['id'] == b[0]['id']
    assert prefs['synthetic_catalog'] == 32000 and prefs['memory_enabled'] is False
    assert 'caldav' not in prefs
