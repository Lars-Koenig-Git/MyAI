"""Install only signed bytes. No network, real accounts or persistent signing keys."""

import json
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from myai.app.boundary import DemoBoundary
from myai.app.packages import store
from myai.app.packages.format import PackageError
from myai.app.packages.routes import router
from myai.base.middleware import INTERNAL_TOOL_HEADER

URL = 'https://example.invalid/test.myai'
API = '/api/myai/packages'


@pytest.fixture
def catalog(tmp_path):
    signer = Ed25519PrivateKey.generate()
    offer = store.Offer('test', 'Beispiel', URL, signer.public_key().public_bytes_raw())

    def signed(version=1, **fields):
        data = dict(
            format=1, id='test', name='Beispiel', version=version, min_app=5, max_app=7, files={'demo.py': 'MA=='}
        )
        payload = json.dumps({**data, **fields}).encode()
        return signer.sign(payload) + payload

    def opened(fetch):
        return store.PackageStore(tmp_path, 6, (offer,), fetch)

    return opened, signed


def test_installed_envelope_is_rechecked_after_every_restart_and_read(catalog, tmp_path):
    opened, signed = catalog
    first = signed()
    manager = opened(lambda url: first)
    manager.change('test', 'install')
    for _ in range(3):
        manager = opened(lambda url: pytest.fail('offline restart'))
        assert manager.load('test').files == {'demo.py': b'0'}
        assert manager.listings()[0]['version'] == 1
    file = tmp_path / 'addon-test.myai'
    assert file.read_bytes() == first
    file.write_bytes(first[:-1] + b' ')
    with pytest.raises(PackageError):
        manager.load('test')
    assert manager.listings()[0]['error']
    manager.change('test', 'remove')
    assert manager.load('test') is None


def test_failed_updates_keep_the_good_version(catalog, tmp_path, monkeypatch):
    opened, signed = catalog
    opened(lambda url: signed(2)).change('test', 'install')
    for bad in [
        signed(3)[:-1],
        signed(3, min_app=7),
        signed(3, name='Falsch'),
        signed(1),
        signed(4, files={'../file': 'YQ=='}),
    ]:
        manager = opened(lambda url: bad)
        with pytest.raises(PackageError):
            manager.change('test', 'update')
        assert manager.load('test').version == 2
    manager = opened(lambda url: signed(3))

    replace = type(tmp_path).replace

    def interrupted(source, dest):
        if dest.name == 'addon-test.myai':
            assert source.is_relative_to(tmp_path / 'tmp')
            raise OSError('synthetic interruption')
        return replace(source, dest)

    with monkeypatch.context() as patch:
        patch.setattr(type(tmp_path), 'replace', interrupted)
        with pytest.raises(OSError):
            manager.change('test', 'update')
    assert manager.load('test').version == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ['addon-test.myai', 'tmp']
    assert not list((tmp_path / 'tmp').iterdir())
    manager.change('test', 'update')
    assert manager.load('test').version == 3
    assert 'aktuell' in manager.change('test', 'update')
    data = tmp_path / 'separate-data'
    data.write_bytes(b'kept')
    manager.change('test', 'remove')
    assert data.read_bytes() == b'kept'


def test_untrusted_destination_never_downloads(catalog, tmp_path):
    opened, _ = catalog
    manager = opened(lambda url: pytest.fail('unexpected download'))
    target = tmp_path / 'outside'
    target.write_bytes(b'keep')
    (tmp_path / 'addon-test.myai').symlink_to(target)
    for action in ['install', 'remove', 'update']:
        for name in ['test', '../outside', 'unknown']:
            with pytest.raises(PackageError):
                manager.change(name, action)
    assert target.read_bytes() == b'keep'


def test_only_local_admin_can_install_from_the_fixed_address(catalog, monkeypatch):
    opened, signed = catalog
    called = []
    app = FastAPI()
    app.state.packages = opened(lambda url: called.append(url) or signed())
    app.state.auth_manager = SimpleNamespace(
        is_admin=lambda owner: owner == 'admin', get_username_for_token=lambda token: token
    )

    @app.middleware('http')
    async def session(request, call_next):
        request.state.current_user = request.cookies.get('odysseus_session')
        return await call_next(request)

    monkeypatch.setenv('APP_PORT', '9011')
    app.add_middleware(DemoBoundary)
    app.include_router(router)
    with TestClient(app, base_url='http://localhost:9011') as client:
        path = API + '/test/install'
        assert client.post(path).status_code in (401, 403)
        client.cookies.set('odysseus_session', 'other')
        assert client.post(path).status_code == 403
        client.cookies.set('odysseus_session', 'admin')
        assert client.post(path, headers={'origin': 'https://example.invalid'}).status_code == 403
        assert client.post(path, headers={INTERNAL_TOOL_HEADER: 'test'}).status_code == 403
        assert client.get(API, headers={'sec-fetch-site': 'cross-site'}).status_code == 403
        assert client.post(API + '/test/run').status_code == 503
        assert client.post(API + '/foreign/install').status_code == 400
        assert client.get(API).json()['items'][0]['version'] is None
        assert not called
        assert client.post(path, json={'url': 'http://localhost:1'}).is_success
        assert called == [URL]
        assert client.get(API).json()['items'][0]['version'] == 1


def test_stream_has_no_redirects_no_proxies_and_no_decompression(monkeypatch):
    from contextlib import nullcontext

    client = httpx.Client
    seen = []

    def handler(request):
        seen.append(str(request.url))
        assert request.headers['accept-encoding'] == 'identity'
        return reply

    def factory(**kwargs):
        assert not kwargs['trust_env'] and not kwargs['follow_redirects']
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(store.httpx, 'Client', factory)
    monkeypatch.setattr(
        store, 'network_access', lambda url, public_only: nullcontext() if public_only and url == URL else pytest.fail()
    )
    monkeypatch.setattr(store, 'MAX_PACKAGE_BYTES', 4)
    for reply in [
        httpx.Response(302, headers={'location': 'https://other.invalid'}),
        httpx.Response(200, headers={'content-encoding': 'gzip'}),
        httpx.Response(200, stream=httpx.ByteStream(b'12345')),
    ]:
        with pytest.raises(PackageError):
            store.download(URL)
    reply = httpx.Response(200, stream=httpx.ByteStream(b'1234'))
    assert store.download(URL) == b'1234'
    assert seen == [URL] * 4


def test_app_upgrade_can_replace_an_incompatible_package_without_deleting_it(catalog, tmp_path):
    opened, signed = catalog
    old = signed(3)
    opened(lambda url: old).change('test', 'install')
    for candidate in [signed(2, max_app=10), signed(3, max_app=10), signed(4), signed(4, max_app=10)[:-1]]:
        manager = opened(lambda url: candidate)
        manager.version = 8
        assert manager.listings()[0]['version'] == 3 and manager.listings()[0]['error']
        with pytest.raises(PackageError):
            manager.load('test')
        with pytest.raises(PackageError):
            manager.change('test', 'update')
        assert (tmp_path / 'addon-test.myai').read_bytes() == old
    manager = opened(lambda url: signed(4, max_app=10))
    manager.version = 8
    manager.change('test', 'update')
    assert manager.load('test').version == 4


def test_stalled_download_never_installs_late_or_blocks_removal(catalog, monkeypatch):
    from threading import Event

    opened, signed = catalog
    opened(lambda url: signed()).change('test', 'install')
    release = Event()

    def stalled(url):
        release.wait(5)
        return signed(2)

    manager = opened(stalled)
    monkeypatch.setattr(store, 'DOWNLOAD_SECONDS', 0.05)
    try:
        with pytest.raises(PackageError, match='lange'):
            manager.change('test', 'update')
        assert manager.load('test').version == 1
        manager.change('test', 'remove')
    finally:
        release.set()
    manager._pending.result(timeout=2)
    assert manager.load('test') is None
