"""The signed list of add-ons: what is accepted, when it is fetched, and installing, updating and removing from it.

Keys are made for each test and never stored; every address is answered by the test itself. No network.
"""

from contextlib import nullcontext
import json
from pathlib import Path
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
import pytest

from myai import assistant  # noqa: F401 - first, as the server does
from myai.app.packages import official, store
from myai.app.packages.format import PackageError, verify_list

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))

from packages import build_list, build_package  # noqa: E402

LIST_URL = 'https://example.invalid/offers.myai'
BASE = 'https://example.invalid/'


class World:
    """A publisher with its own key, the addresses it serves and the stores of one profile."""

    def __init__(self, directory):
        self.directory = directory / 'profile'
        self.directory.mkdir()
        self.signer = Ed25519PrivateKey.generate()
        self.served = {}
        self.asked = []
        self.offline = False

    def package(self, key='ideen', version=1, art='erweiterung', braucht=(), name=None, **extra):
        data = dict(
            format=1, id=key, name=name or key.title(), version=version, min_app=1, max_app=9, files={'a.txt': 'YQ=='}
        )
        if art != 'erweiterung':
            data['art'] = art
        if braucht:
            data['braucht'] = list(braucht)
        payload = json.dumps({**data, **extra}).encode()
        raw = self.signer.sign(payload) + payload
        self.served[f'{BASE}{key}-{version}.myai'] = raw
        return raw

    def item(self, key='ideen', version=1, **fields):
        item = dict(
            id=key,
            name=key.title(),
            nutzen=f'Ein Satz zu {key}.',
            url=f'{BASE}{key}-{version}.myai',
            version=version,
            min_app=1,
            max_app=9,
            art='erweiterung',
            braucht=[],
            tabellen=False,
        )
        return {**item, **fields}

    def list(self, number, *items, signer=None, **manifest):
        data = dict(format=1, type='myai-list', number=number, items=list(items))
        payload = json.dumps({**data, **manifest}).encode()
        raw = (signer or self.signer).sign(payload) + payload
        self.served[LIST_URL] = raw
        return raw

    def fetch(self, url, limit=None):
        self.asked.append(url)
        if self.offline:
            raise OSError('no network')
        return self.served[url]

    def open(self, version=5):
        return store.PackageStore(
            self.directory,
            version,
            fetch=self.fetch,
            list_url=LIST_URL,
            public_key=self.signer.public_key().public_bytes_raw(),
        )


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def rows(packages):
    return {item['id']: item for item in packages.listings()}


def test_the_release_values_name_a_raw_file_and_a_whole_key():
    Ed25519PublicKey.from_public_bytes(official.PUBLIC_KEY)
    # MyAI follows no redirect: the address of the raw file itself.
    assert official.LIST_URL.startswith('https://raw.githubusercontent.com/') and official.LIST_URL.endswith(
        '/offers.myai'
    )


def test_without_a_list_address_nothing_is_fetched_or_offered(world):
    packages = store.PackageStore(world.directory, 5, fetch=world.fetch, list_url='', public_key=b'')
    assert packages.refresh() is None
    assert packages.listings() == [] and world.asked == []


def test_the_list_is_fetched_only_on_request_and_checked_at_every_read(world):
    packages = world.open()
    assert packages.listings() == [] and world.asked == []
    world.list(1, world.item())
    assert packages.refresh() is None
    assert world.asked == [LIST_URL]
    row = rows(world.open())['ideen']
    assert (row['name'], row['nutzen'], row['installed']) == ('Ideen', 'Ein Satz zu ideen.', False)
    assert world.asked == [LIST_URL]
    stored = world.directory / 'offers.myai'
    stored.write_bytes(stored.read_bytes()[:-2] + b' }')
    assert packages.listings() == []


@pytest.mark.parametrize(
    'change',
    [
        {'signer': Ed25519PrivateKey.generate()},
        {'type': 'other'},
        {'format': 2},
        {'number': 0},
        {'items': 'none'},
        {'extra': 1},
    ],
    ids=['wrong-key', 'wrong-type', 'wrong-format', 'no-number', 'no-items', 'extra-field'],
)
def test_a_wrong_list_never_replaces_the_stored_one(world, change):
    packages = world.open()
    world.list(1, world.item())
    packages.refresh()
    kept = (world.directory / 'offers.myai').read_bytes()
    signer = change.pop('signer', None)
    number = change.pop('number', 2)
    world.list(number, world.item('other'), signer=signer, **change)
    assert packages.refresh() == store.LIST_REFUSED
    assert (world.directory / 'offers.myai').read_bytes() == kept
    assert list(rows(packages)) == ['ideen']


def test_a_manipulated_or_older_list_is_refused(world):
    packages = world.open()
    newest = world.list(5, world.item(version=2))
    assert packages.refresh() is None
    world.served[LIST_URL] = newest[:-1] + b' '
    assert packages.refresh() == store.LIST_REFUSED
    world.list(4, world.item('old'))
    assert packages.refresh() == store.LIST_REFUSED
    world.list(5, world.item('same-number'))
    assert packages.refresh() is None
    assert list(rows(packages)) == ['ideen']
    world.list(6, world.item('newer'))
    assert packages.refresh() is None
    assert list(rows(packages)) == ['newer']


@pytest.mark.parametrize(
    'fields',
    [
        {'url': 'http://example.invalid/a'},
        {'url': 'https://user@example.invalid/a'},
        {'url': 'https://example.invalid/a?x=1'},
        {'url': 'https://example.invalid/a#x'},
        {'url': 'file:///etc/passwd'},
        {'url': 'https:///a'},
        {'url': 'https://example.invalid/a b'},
        {'braucht': ['missing']},
        {'braucht': ['ideen']},
        {'art': 'dienst', 'tabellen': True},
        {'id': '../x'},
        {'name': '\u202eIdeen'},
        {'nutzen': 'a' * 201},
        {'nutzen': 'two\nlines'},
        {'version': 0},
        {'min_app': 9, 'max_app': 1},
        {'tabellen': 'yes'},
    ],
)
def test_entries_are_checked_strictly(world, fields):
    public = world.signer.public_key().public_bytes_raw()
    verify_list(world.list(1, world.item()), public_key=public)
    with pytest.raises(PackageError):
        verify_list(world.list(1, world.item(**fields)), public_key=public)
    with pytest.raises(PackageError):
        verify_list(world.list(1, world.item(), world.item()), public_key=public)


def test_a_package_is_no_list_and_a_list_is_no_package(world):
    public = world.signer.public_key().public_bytes_raw()
    with pytest.raises(PackageError):
        verify_list(world.package(), public_key=public)
    with pytest.raises(PackageError):
        store.verify_package(world.list(1, world.item()), public_key=public, app_version=5, expected_id='ideen')


def test_without_a_network_the_last_list_and_installed_add_ons_stay(world):
    packages = world.open()
    world.package()
    world.list(1, world.item())
    packages.refresh()
    assert packages.change('ideen', 'install') == 'Erweiterung installiert.'
    world.offline = True
    restarted = world.open()
    assert restarted.refresh() == store.OFFLINE
    assert restarted.load('ideen').version == 1
    assert rows(restarted)['ideen']['installed']


def test_update_shows_on_the_row_and_replaces_the_installed_package(world):
    packages = world.open()
    world.package(version=1)
    world.list(1, world.item(version=1))
    packages.refresh()
    packages.change('ideen', 'install')
    assert not rows(packages)['ideen']['update']
    world.package(version=2, name='Ideen neu')
    world.list(2, world.item(version=2, name='Ideen neu'))
    packages.refresh()
    row = rows(packages)['ideen']
    # The installed version keeps its own name and runs until the person updates.
    assert (row['version'], row['update'], row['name']) == (1, True, 'Ideen')
    assert packages.load('ideen').version == 1
    assert packages.change('ideen', 'update') == 'Erweiterung aktualisiert.'
    assert packages.load('ideen').version == 2
    assert not rows(packages)['ideen']['update']
    asked = len(world.asked)
    assert packages.change('ideen', 'update') == 'Die Erweiterung ist bereits aktuell.'
    assert len(world.asked) == asked


@pytest.mark.parametrize(
    'delivered',
    [{'version': 3}, {'name': 'Anders'}, {'art': 'dienst'}, {'braucht': ('dienst',)}],
    ids=['version', 'name', 'art', 'needs'],
)
def test_a_download_that_does_not_fit_the_list_is_refused(world, delivered):
    packages = world.open()
    raw = world.package(**{'version': 2, **delivered})
    world.served[f'{BASE}ideen-2.myai'] = raw
    world.list(1, world.item(version=2))
    packages.refresh()
    with pytest.raises(PackageError, match='Angebot'):
        packages.change('ideen', 'install')
    assert packages.load('ideen') is None


def test_a_version_of_myai_that_does_not_fit_is_said_before_anything_is_loaded(world):
    packages = world.open(version=5)
    world.list(1, world.item(min_app=6), world.item('alt', max_app=4))
    packages.refresh()
    errors = {key: row['error'] for key, row in rows(packages).items()}
    assert 'neuere Version von MyAI' in errors['ideen'] and errors['alt']
    with pytest.raises(PackageError, match='neuere Version'):
        packages.change('ideen', 'install')
    assert world.asked == [LIST_URL]


def test_services_come_along_update_along_and_leave_along(world):
    packages = world.open()
    service = world.item('dienst', art='dienst')
    world.package('dienst', art='dienst')
    world.package(braucht=('dienst',))
    world.list(1, service, world.item(braucht=['dienst']))
    packages.refresh()
    assert packages.change('ideen', 'install') == 'Erweiterung installiert (mit: Dienst).'
    with pytest.raises(PackageError, match='Ideen'):
        packages.change('dienst', 'remove')
    world.package('dienst', version=2, art='dienst')
    world.list(2, world.item('dienst', version=2, art='dienst'), world.item(braucht=['dienst']))
    packages.refresh()
    assert rows(packages)['ideen']['update']
    assert packages.change('ideen', 'update') == 'Erweiterung aktualisiert.'
    assert packages.load('dienst').version == 2
    assert 'Dienst' in packages.change('ideen', 'remove')
    assert packages.load('dienst') is None


@pytest.mark.parametrize(
    'change',
    [
        lambda w: (w.item('dienst', version=2, art='dienst'), w.item(version=2, braucht=['dienst'], min_app=6)),
        lambda w: (
            w.item('dienst', art='dienst'),
            w.item('neu', art='dienst', min_app=6),
            w.item(version=2, braucht=['dienst', 'neu']),
        ),
    ],
    ids=['the-add-on-needs-a-newer-myai', 'a-new-service-needs-a-newer-myai'],
)
def test_no_update_is_offered_that_would_fail(world, change):
    packages = world.open()
    world.package('dienst', art='dienst')
    world.package(braucht=('dienst',))
    world.list(1, world.item('dienst', art='dienst'), world.item(braucht=['dienst']))
    packages.refresh()
    packages.change('ideen', 'install')
    world.package('dienst', version=2, art='dienst')
    world.list(2, *change(world))
    packages.refresh()
    assert not rows(packages)['ideen']['update']
    with pytest.raises(PackageError):
        packages.change('ideen', 'update')
    assert packages.load('ideen').version == packages.load('dienst').version == 1


def test_a_failed_update_puts_the_updated_service_and_the_old_add_on_back(world):
    packages = world.open()
    world.package('dienst', art='dienst')
    world.package(braucht=('dienst',))
    world.list(1, world.item('dienst', art='dienst'), world.item(braucht=['dienst']))
    packages.refresh()
    packages.change('ideen', 'install')
    world.package('dienst', version=2, art='dienst')
    world.served[f'{BASE}ideen-2.myai'] = world.package(version=2, braucht=('dienst',))[:-1]
    world.list(2, world.item('dienst', version=2, art='dienst'), world.item(version=2, braucht=['dienst']))
    packages.refresh()
    with pytest.raises(PackageError):
        packages.change('ideen', 'update')
    assert (packages.load('dienst').version, packages.load('ideen').version) == (1, 1)


def test_a_failed_install_leaves_nothing_behind(world):
    packages = world.open()
    world.package('dienst', art='dienst')
    world.served[f'{BASE}ideen-1.myai'] = b'x' * 100
    world.list(1, world.item('dienst', art='dienst'), world.item(braucht=['dienst']))
    packages.refresh()
    with pytest.raises(PackageError):
        packages.change('ideen', 'install')
    assert sorted(path.name for path in world.directory.glob('addon-*')) == []
    assert not (world.directory / 'auto-services.json').exists()


def test_an_installed_add_on_that_left_the_list_still_runs_and_can_be_removed(world):
    packages = world.open()
    world.package()
    world.list(1, world.item())
    packages.refresh()
    packages.change('ideen', 'install')
    world.list(2)
    packages.refresh()
    restarted = world.open()
    row = rows(restarted)['ideen']
    assert (row['name'], row['version'], row['nutzen'], row['update']) == ('Ideen', 1, '', False)
    assert restarted.load('ideen').version == 1
    with pytest.raises(PackageError, match='nicht angeboten'):
        restarted.change('ideen', 'update')
    restarted.change('ideen', 'remove')
    assert restarted.listings() == []


def test_a_redirect_or_a_foreign_answer_gives_no_list(world, monkeypatch):
    import httpx

    client = httpx.Client
    replies = [httpx.Response(302, headers={'location': 'https://other.invalid/offers.myai'}), httpx.Response(404)]

    def factory(**kwargs):
        assert not kwargs['trust_env'] and not kwargs['follow_redirects']
        return client(transport=httpx.MockTransport(lambda request: replies.pop(0)), **kwargs)

    monkeypatch.setattr(store.httpx, 'Client', factory)
    monkeypatch.setattr(store, 'network_access', lambda url, public_only: nullcontext())
    packages = store.PackageStore(
        world.directory, 5, list_url=LIST_URL, public_key=world.signer.public_key().public_bytes_raw()
    )
    assert packages.refresh() == store.OFFLINE
    assert packages.refresh() == store.OFFLINE
    assert packages.listings() == []


def test_the_list_tool_reads_the_signed_packages(tmp_path, world):
    folder = tmp_path / 'publish'
    folder.mkdir()
    (folder / 'ideen.myai').write_bytes(build_package.build(ROOT / 'tests/data/package-ideen', world.signer, version=3))
    spec = folder / 'list.json'
    entry = {'package': 'ideen.myai', 'url': f'{BASE}ideen-3.myai', 'nutzen': 'Sammelt Ideen.', 'tabellen': False}
    spec.write_text(json.dumps({'number': 2, 'items': [entry]}), encoding='utf-8')
    raw = build_list.build(spec, world.signer)
    found = verify_list(raw, public_key=world.signer.public_key().public_bytes_raw())
    assert found.number == 2
    assert [(item.id, item.version, item.name, item.nutzen) for item in found.items] == [
        ('ideen', 3, 'Ideenzähler', 'Sammelt Ideen.')
    ]
    with pytest.raises(PackageError):
        build_list.build(spec, Ed25519PrivateKey.generate())


def test_no_delivered_selection_holds_an_add_on():
    import prepare_public_source as exporter
    from android import product_distribution
    from source_files import source_files

    desktop = set(exporter.selection(ROOT))
    android = set(product_distribution.app_sources(source_files(ROOT), ROOT))
    for names in (desktop, android, set(source_files(ROOT))):
        assert names and not [name for name in names if name.startswith(('packages/', 'erweiterungen/'))]
