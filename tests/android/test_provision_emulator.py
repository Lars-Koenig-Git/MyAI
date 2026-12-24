import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest

import provision_emulator as p


class Response:
    def __init__(self, data, url):
        self.stream, self.url = io.BytesIO(data), url

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, n):
        return self.stream.read(n)

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, data, url=None, broken=False):
        self.data, self.url, self.broken, self.calls = data, url, broken, 0

    def open(self, req, timeout):
        self.calls += 1
        if self.broken:
            raise OSError('simulated failure')
        return Response(self.data, self.url or req.full_url)


def data_zip(path='root/file'):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as zf:
        zf.writestr(path, b'synthetic')
    return out.getvalue()


def fake_package(monkeypatch, data):
    pin = {
        'package_path': 'emulator',
        'revision': 'test',
        'path': 'sys-img/android/test.zip',
        'bytes': len(data),
        'sha1': hashlib.sha1(data).hexdigest(),
    }
    monkeypatch.setattr(p, 'PACKAGES', {'synthetic': pin})
    item = {
        'url': p.BASE + pin['path'],
        'bytes': pin['bytes'],
        'sha1_publisher': pin['sha1'],
        'license_reference': 'android-sdk-license',
    }
    return pin, item


def test_plan_only_and_exact_evidence(monkeypatch, tmp_path, capsys):
    data = data_zip()
    pin, item = fake_package(monkeypatch, data)
    candidate = {
        'format': 'myai-android-emulator-candidate-v1',
        'packages': {
            'synthetic': {
                'package_path': pin['package_path'],
                'revision': pin['revision'],
                'url': item['url'],
                'bytes': pin['bytes'],
                'publisher_checksum': {'algorithm': 'SHA-1', 'value': pin['sha1']},
                'license_reference': 'android-sdk-license',
            }
        },
    }
    evidence = tmp_path / 'candidate.json'
    evidence.write_text(json.dumps(candidate))
    assert p.read_plan(evidence) == {'synthetic': item}
    actual_reader = p.read_plan
    monkeypatch.setattr(p, 'read_plan', lambda: {'synthetic': item})
    monkeypatch.setattr(p, 'DEST', tmp_path / 'must-not-exist')
    monkeypatch.setattr(p, 'prepare', lambda _: pytest.fail('unexpected download'))
    monkeypatch.setattr('sys.argv', ['provision_emulator.py'])
    assert p.main() == 0 and not p.DEST.exists()
    assert json.loads(capsys.readouterr().out)['action'] == 'plan_only'
    candidate['packages']['synthetic']['url'] = 'https://evil.example/test.zip'
    evidence.write_text(json.dumps(candidate))
    with pytest.raises(ValueError):
        actual_reader(evidence)


def test_download_verifies_and_reuses_only_exact_bytes(tmp_path, monkeypatch):
    data = data_zip()
    _, item = fake_package(monkeypatch, data)
    opener = Opener(data)
    archive, sha, reused = p.download('synthetic', item, tmp_path, opener=opener)
    assert not reused and archive.name == 'test.zip'
    assert sha == hashlib.sha256(data).hexdigest()
    assert p.download('synthetic', item, tmp_path, opener=opener)[2] and opener.calls == 1
    archive.write_bytes(b'old corrupt sentinel')
    for bad in (
        Opener(data, broken=True),
        Opener(data + b'x'),
        Opener(b'x' * len(data)),
        Opener(data, url='https://evil.example/test.zip'),
    ):
        with pytest.raises((OSError, ValueError)):
            p.download('synthetic', item, tmp_path, opener=bad)
        assert archive.read_bytes() == b'old corrupt sentinel'
        assert not list(tmp_path.glob('.download-*'))
    with pytest.raises(ValueError):
        p.download('synthetic', {**item, 'url': 'https://evil.example/'}, tmp_path, opener=opener)


def test_foreign_cache_and_interrupted_data_refused(tmp_path, monkeypatch):
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    (foreign / 'keep').write_bytes(b'keep')
    with pytest.raises(ValueError):
        with p.owned_cache(foreign):
            pass
    assert {x.name for x in foreign.iterdir()} == {'keep'}
    own = tmp_path / 'own'
    with p.owned_cache(own):
        (own / 'archives').mkdir()
        (own / 'archives' / '.download-interrupted.part').write_bytes(b'keep')
    monkeypatch.setattr(p, 'DEST', own)
    with pytest.raises(ValueError, match='unterbrochener'):
        p.prepare({})
    assert (own / 'archives' / '.download-interrupted.part').read_bytes() == b'keep'


def test_checked_extractor_rejects_traversal(tmp_path, monkeypatch):
    data = data_zip('../escape')
    _, item = fake_package(monkeypatch, data)
    archive, sha, _ = p.download('synthetic', item, tmp_path / 'archives', opener=Opener(data))
    with pytest.raises(ValueError):
        p.checked_zip.extract(archive, sha, tmp_path / 'out', 'synthetic')
    assert not (tmp_path / 'escape').exists() and not (tmp_path / 'out/synthetic').exists()


def test_actual_pins_select_only_aosp_and_stable_emulator():
    plan = p.read_plan()
    assert set(plan) == {'emulator_linux_x64', 'api35_default_x86_64'}
    assert plan['emulator_linux_x64']['bytes'] == 350070672
    assert plan['api35_default_x86_64']['bytes'] == 782404023
    assert all(x['url'].startswith(p.BASE) for x in plan.values())
