"""Herunterladen in der Android-App (N1 b): the page leaves a finished file; the app takes it once."""

from collections import defaultdict
from urllib.parse import quote, unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from myai import android_downloads


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setattr(android_downloads, '_files', {})
    monkeypatch.setattr(android_downloads, '_arriving', defaultdict(int))
    monkeypatch.setattr(
        android_downloads, 'require_user', lambda request: unquote(request.headers.get('x-test-user', '')) or None
    )
    app = FastAPI()
    app.include_router(android_downloads.router)
    return TestClient(app)


def put(client, body, name, kind='application/pdf', user='alice'):
    return client.post(
        '/api/myai/assistant/downloads',
        content=body,
        headers={'X-File-Name': quote(name), 'Content-Type': kind, 'X-Test-User': quote(user)},
    )


def test_the_app_takes_the_file_once_with_its_name_and_type(client):
    stored = put(client, b'%PDF-1.7 synthetic', 'Chat „Sommerfest“ – Käse & Öl.pdf')
    assert stored.status_code == 200
    file_id = stored.json()['id']
    assert stored.json()['name'] == 'Chat „Sommerfest“ – Käse & Öl.pdf'
    taken = client.get(f'/api/myai/assistant/downloads/{file_id}', headers={'X-Test-User': 'alice'})
    assert taken.status_code == 200 and taken.content == b'%PDF-1.7 synthetic'
    assert taken.headers['content-type'] == 'application/pdf'
    assert taken.headers['content-disposition'] == "attachment; filename*=UTF-8''" + quote(
        'Chat „Sommerfest“ – Käse & Öl.pdf', safe=''
    )
    assert taken.headers['cache-control'] == 'no-store'
    again = client.get(f'/api/myai/assistant/downloads/{file_id}', headers={'X-Test-User': 'alice'})
    assert again.status_code == 404


def test_only_the_person_who_left_it_takes_it(client):
    file_id = put(client, b'text', 'Notiz.txt', 'text/plain').json()['id']
    assert client.get(f'/api/myai/assistant/downloads/{file_id}', headers={'X-Test-User': 'bob'}).status_code == 404
    assert client.get(f'/api/myai/assistant/downloads/{file_id}').status_code == 401
    assert client.get(f'/api/myai/assistant/downloads/{file_id}', headers={'X-Test-User': 'alice'}).content == b'text'


def test_a_name_cannot_leave_downloads_or_hide_its_ending(client):
    assert android_downloads.file_name('../../etc/passwd') == 'etc_passwd'
    assert android_downloads.file_name('  ..‮gpj.exe  ') == 'gpj.exe'
    assert android_downloads.file_name('Rechnung: 3/2026?') == 'Rechnung_ 3_2026'
    assert android_downloads.file_name('') == 'Datei'
    # A replaced sign at the end or twice in a row leaves no „_“ (as myaiDownload.js).
    assert android_downloads.file_name('Und in Berlin?.pdf') == 'Und in Berlin.pdf'
    assert android_downloads.file_name('A // B?.txt') == 'A _ B.txt'
    assert android_downloads.file_name('?.pdf') == 'Datei.pdf'


def test_a_long_name_keeps_its_ending_and_fits_android():
    long = android_downloads.file_name('x' * 200 + '.docx')
    assert len(long) == 150 and long.endswith('x.docx')
    umlauts = android_downloads.file_name('Ä' * 200 + '.docx')
    assert umlauts.endswith('Ä.docx') and 230 < len(umlauts.encode()) <= 240
    # Counted in characters as Java's codePointCount; Android's 255 bytes are kept as well.
    smiles = android_downloads.file_name('😀' * 200 + '.pdf')
    assert smiles.endswith('😀.pdf') and len(smiles.encode()) <= 240 and len(smiles) == 59 + 4


def test_an_owner_with_umlauts_takes_the_file(client):
    file_id = put(client, b'x', 'Notiz.txt', 'text/plain', user='jürgen').json()['id']
    assert client.get(f'/api/myai/assistant/downloads/{file_id}', headers={'X-Test-User': 'max'}).status_code == 404
    taken = client.get(f'/api/myai/assistant/downloads/{file_id}', headers={'X-Test-User': quote('jürgen')})
    assert taken.status_code == 200 and taken.content == b'x'


def test_one_person_cannot_fill_the_memory(client, monkeypatch):
    monkeypatch.setattr(android_downloads, 'OWNER_BYTES', 10)
    assert put(client, b'x' * 6, 'a.txt').status_code == 200
    full = put(client, b'x' * 6, 'b.txt')
    assert full.status_code == 429 and 'noch einmal' in full.json()['detail']
    assert put(client, b'x' * 6, 'c.txt', user='bob').status_code == 200
    # Uploads still arriving count as well.
    android_downloads._arriving['carla'] = 8
    assert put(client, b'x' * 3, 'd.txt', user='carla').status_code == 429
    assert android_downloads._arriving['carla'] == 8
    stored = put(client, b'x', 'a\x00b.txt', 'Text/Plain; charset=utf-8')
    assert stored.json()['name'] == 'a b.txt'
    taken = client.get(f"/api/myai/assistant/downloads/{stored.json()['id']}", headers={'X-Test-User': 'alice'})
    assert taken.headers['content-type'].startswith('text/plain')
    odd = put(client, b'x', 'a.bin', 'nonsense')
    taken = client.get(f"/api/myai/assistant/downloads/{odd.json()['id']}", headers={'X-Test-User': 'alice'})
    assert taken.headers['content-type'] == 'application/octet-stream'
    broken = client.post(
        '/api/myai/assistant/downloads', content=b'x', headers={'X-File-Name': '%FF', 'X-Test-User': 'alice'}
    )
    assert broken.status_code == 422


def test_files_are_small_few_and_short_lived(client, monkeypatch):
    monkeypatch.setattr(android_downloads, 'MAX_BYTES', 10)
    assert put(client, b'x' * 11, 'gross.bin').status_code == 413
    monkeypatch.setattr(android_downloads, 'MAX_BYTES', 64 * 1024 * 1024)
    ids = [put(client, b'x', f'{index}.txt').json()['id'] for index in range(android_downloads.PER_OWNER + 2)]
    assert put(client, b'y', 'bob.txt', user='bob').status_code == 200
    mine = [key for key, item in android_downloads._files.items() if item.owner == 'alice']
    assert mine == ids[2:]  # the oldest two made room
    clock = [1000.0]
    monkeypatch.setattr(android_downloads.time, 'monotonic', lambda: clock[0])
    late = put(client, b'z', 'spät.txt').json()['id']
    clock[0] += android_downloads.TTL + 1
    android_downloads._drop_old()  # what the timer does after five minutes, without anyone asking
    assert late not in android_downloads._files
    assert client.get(f'/api/myai/assistant/downloads/{late}', headers={'X-Test-User': 'alice'}).status_code == 404


def test_only_in_the_android_app(client, monkeypatch):
    monkeypatch.setenv('MYAI_RUNTIME', 'desktop')
    assert put(client, b'x', 'a.txt').status_code == 404
