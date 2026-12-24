"""Der Katalog „Datenquellen“ im Vertrag (``sources``): streng geprüfte reine Daten, die Liste für die Seite und das, was ein Paket
über einen Zugang erfährt (nur „verbunden“ oder „fehlt“, nie den Schlüssel). Nur synthetische Daten."""

import asyncio
import copy
import json
import sys

import pytest
from test_assistant_credentials import database, request  # noqa: F401
from test_package_extensions import API, _as, client, probe, projects, world  # noqa: F401
from myai import assistant, data_services, search_settings
from myai.app.packages import extensions, sources
from myai.app.packages.contract import registration


KEY = 'synthetic-service-key'


@pytest.fixture(autouse=True)
def _service():
    """Ein künstlicher Datendienst, wie ihn ein Dienst-Paket anmeldet."""
    ok = {'ok': True, 'kind': 'ok', 'message': 'Verbunden.'}
    data_services.register(data_services.Service(
        id='messdienst', name='Messdienst', check=lambda key, authorize: ok, base_url='https://messdienst.example',
        package_id='probe'))  # fmt: skip
    yield
    data_services.unregister('messdienst', package_id='probe')


def _save(owner, key):
    return asyncio.run(data_services.save_service_key('messdienst', request(owner, {'api_key': key})))


DATEI = {
    'id': 'analytics', 'thema': 'Deine Website', 'name': 'Analytics', 'liefert': 'Besucher', 'woerter': 'traffic',
    'kosten': 'Kostenlos', 'art': 'datei', 'braucht': 'Ein Konto', 'schritte': ['Bericht öffnen', 'Herunterladen'],
    'link': {'text': 'Analytics öffnen', 'url': 'https://analytics.example/'},
}  # fmt: skip
SCHLUESSEL = {
    'id': 'messdienst', 'thema': 'Deine Website', 'name': 'Messdienst', 'liefert': 'Ladezeit', 'woerter': 'schnell',
    'kosten': 'Kostenlos', 'art': 'schluessel', 'dienst': 'messdienst', 'erfaehrt': 'die Adresse der Seite',
    'hilfe': {'text': 'So bekommst du den Schlüssel', 'url': 'https://messdienst.example/schluessel'},
}  # fmt: skip
EINSTELLUNG = {
    'id': 'websuche', 'thema': 'Nachbarschaft', 'name': 'Websuche', 'liefert': 'Betriebe finden', 'woerter': '',
    'kosten': 'Je nach Dienst', 'art': 'einstellung', 'dienst': 'suche', 'erfaehrt': 'deine Suchwörter',
    'text': 'Den Suchdienst wählst du in den Einstellungen.',
}  # fmt: skip


def _raw(*entries, **more):
    command = {'name': 'Lesen', 'description': 'Liest.', 'input': {'type': 'object'}, 'output': {'type': 'object'},
               'run': lambda _d, _i: {}}  # fmt: skip
    return {'contract': 2, 'area': {'name': 'Test', 'icon': 'web/icon.svg'}, 'tiles': [{'id': 'eins', 'name': 'Eins'}],
            'commands': [{'id': 'lesen', **command}], 'sources': list(entries) or [DATEI], **more}  # fmt: skip


FILES = {'web/icon.svg': b'<svg/>'}


def _changed(entry, **fields):
    out = copy.deepcopy(entry)
    for name, value in fields.items():
        if value is KeyError:
            out.pop(name)
        else:
            out[name] = value
    return out


def test_the_three_kinds_of_entry_are_read_as_pure_data_and_listed_as_a_copy():
    found = registration(_raw(DATEI, SCHLUESSEL, EINSTELLUNG), FILES)
    assert [entry['id'] for entry in found.sources] == ['analytics', 'messdienst', 'websuche']
    assert (
        found.sources[0]['link'] == DATEI['link']
        and 'link' not in registration(_raw(_changed(DATEI, link=KeyError)), FILES).sources[0]
    )
    listed = sources.listing(found.sources)
    listed[0]['name'] = 'verändert'
    assert found.sources[0]['name'] == 'Analytics', 'die Liste für die Seite ist eine Kopie'
    assert registration({k: v for k, v in _raw().items() if k != 'sources'}, FILES).sources == ()


def test_a_key_entry_can_name_its_price_in_one_line_and_a_file_entry_cannot():
    teuer = _changed(SCHLUESSEL, preis='etwa 0,02 $ für 100 Begriffe')
    (eintrag,) = registration(_raw(teuer), FILES).sources
    assert eintrag['preis'] == 'etwa 0,02 $ für 100 Begriffe'
    assert 'preis' not in registration(_raw(SCHLUESSEL), FILES).sources[0]


def test_a_key_entry_can_link_the_page_that_names_its_price_and_an_open_entry_needs_no_access():
    mit = _changed(
        SCHLUESSEL,
        preis='1 $ zum Testen',
        preis_hilfe={'text': 'So funktioniert das Testguthaben', 'url': 'https://messdienst.com/help-center/x'},
    )
    (eintrag,) = registration(_raw(mit), FILES).sources
    assert eintrag['preis_hilfe'] == {
        'text': 'So funktioniert das Testguthaben',
        'url': 'https://messdienst.com/help-center/x',
    }
    offen = {**{k: v for k, v in DATEI.items() if k != 'link'}, 'id': 'eurostat', 'art': 'offen', 'braucht': 'Nichts'}
    (frei,) = registration(_raw(offen), FILES).sources
    assert frei['art'] == 'offen' and frei['schritte'] == DATEI['schritte'] and 'dienst' not in frei


def test_a_key_entry_can_say_the_steps_to_its_access():
    (eintrag,) = registration(
        _raw(_changed(SCHLUESSEL, schritte=('Konto anlegen', 'Schlüssel kopieren'))), FILES
    ).sources
    assert eintrag['schritte'] == ['Konto anlegen', 'Schlüssel kopieren']


@pytest.mark.parametrize(
    'wrong',
    [
        [],
        'text',
        [DATEI] * 2,  # derselbe Eintrag zweimal
        [DATEI] * 25,
        [{**DATEI, 'art': 'strom'}],
        [{**DATEI, 'extra': 1}],  # kein Feld, das es nicht gibt
        [_changed(DATEI, braucht=KeyError)],
        [_changed(DATEI, schritte=['nur einer'])],
        [_changed(DATEI, schritte=['a', 'b', 'c', 'd'])],
        [_changed(DATEI, kosten='Gratis')],
        [_changed(DATEI, id='Analytics')],
        [_changed(DATEI, name='')],
        [_changed(DATEI, name=' Analytics')],
        [_changed(DATEI, name='<b>Analytics</b>')],
        [_changed(DATEI, liefert='x' * 161)],
        [_changed(DATEI, name='Ana‮lytics')],  # Steuerzeichen für die Schreibrichtung
        [_changed(DATEI, link={'text': 'x', 'url': 'http://analytics.example/'})],  # kein https
        [_changed(DATEI, link={'text': 'x', 'url': 'https://user:pw@analytics.example/'})],
        [_changed(DATEI, link={'text': 'x', 'url': 'https://127.0.0.1/'})],
        [_changed(DATEI, link={'text': 'x', 'url': 'https://analytics.example:8443/'})],
        [_changed(DATEI, link={'text': 'x', 'url': 'javascript:alert(1)'})],
        [_changed(DATEI, link={'text': 'x', 'url': 'https://analytics.example/', 'mehr': 1})],
        [{**SCHLUESSEL, 'dienst': 'unbekannt'}],  # ein Dienst, den MyAI nicht kennt
        [_changed(SCHLUESSEL, hilfe=KeyError)],
        [_changed(SCHLUESSEL, braucht='Ein Konto')],  # Felder einer anderen Art
        [_changed(SCHLUESSEL, schritte=['nur einer'])],
        [_changed(SCHLUESSEL, preis='x' * 201)],
        [_changed(SCHLUESSEL, preis='<b>teuer</b>')],
        [_changed(DATEI, preis='gratis')],  # der Preis gehört nur zu einem Schlüssel
        [
            _changed(DATEI, preis_hilfe={'text': 'x', 'url': 'https://messdienst.com/'})
        ],  # der Link zum Preis gehört nur zu einem Schlüssel
        [_changed(SCHLUESSEL, preis_hilfe={'text': 'x', 'url': 'http://messdienst.com/'})],  # kein https
        [_changed(DATEI, art='offen', dienst='messdienst')],  # eine offene Quelle hat keinen Zugang
        [SCHLUESSEL, {**SCHLUESSEL, 'id': 'zweiter'}],  # ein Schlüssel wird an einer Stelle eingetragen
        [{**EINSTELLUNG, 'dienst': 'messdienst'}],  # nur Zugänge, die schon in den Einstellungen leben
        [_changed(EINSTELLUNG, text=KeyError)],
        [42],
        [None],
    ],
)
def test_a_wrong_catalog_is_refused_whole(wrong):
    with pytest.raises(ValueError, match='sources'):
        registration(_raw(**{}) | {'sources': wrong}, FILES)


def test_a_package_learns_only_whether_there_is_an_access_for_a_service_it_names():
    keys = []

    def access(service):
        keys.append(service)
        return data_services.state('alice', service)

    assert extensions.Values({}).zugang('messdienst') == 'fehlt', 'ohne die Brücke des Kerns gibt es nichts'
    assert extensions.Values({}, access=lambda service: 'verbunden').zugang('messdienst') == 'verbunden'
    assert sources.keyed(registration(_raw(DATEI, SCHLUESSEL, EINSTELLUNG), FILES).sources) == {'messdienst'}
    assert extensions.Values({}, access=access).zugang('messdienst') in ('verbunden', 'fehlt') and keys == [
        'messdienst'
    ]


ENTRY = """
def lesen(data, given):
    return {'messdienst': data.zugang(given['dienst'])}

def register():
    plain = {'type': 'object', 'properties': {'dienst': {'type': 'string', 'maxLength': 20}}, 'required': ['dienst']}
    return {
        'contract': 2,
        'area': {'name': 'Beispielbereich', 'icon': 'web/icon.svg'},
        'tiles': [{'id': 'stand', 'name': 'Stand'}],
        'commands': [{'id': 'lesen', 'name': 'Lesen', 'description': 'Liest den Zugang.', 'input': plain,
                      'output': {'type': 'object', 'properties': {'messdienst': {'type': 'string', 'maxLength': 10}},
                                 'required': ['messdienst']}, 'run': lesen}],
        'sources': %s,
    }
""" % repr([SCHLUESSEL])


def test_the_listing_carries_the_catalog_and_a_command_reads_the_state_never_the_key(
    world, client, probe, database, monkeypatch
):  # noqa: F811
    monkeypatch.setattr(search_settings, 'SessionLocal', assistant.SessionLocal)
    world.put(entry=ENTRY)
    path = API + '/test/projects/garden/commands/lesen'
    ask = lambda dienst: client.post(path, json={'version': 1, 'input': {'dienst': dienst}})  # noqa: E731
    _as(client, 'alice')
    assert ask('messdienst').status_code == 403, 'ohne Freigabe liest ein Paket nichts'
    assert client.post(API + '/test/grant', json={'version': 1, 'granted': True}).is_success
    (item,) = client.get(API).json()['items']
    assert item['sources'] == [SCHLUESSEL] and KEY not in json.dumps(item)
    assert ask('messdienst').json()['output'] == {'messdienst': 'fehlt'}
    _save('alice', KEY)
    answer = ask('messdienst')
    assert answer.json()['output'] == {'messdienst': 'verbunden'} and KEY not in answer.text
    assert ask('suche').status_code in (400, 409, 500, 502), (
        'ein Dienst, den das Paket nicht nennt, bleibt verschlossen'
    )
    _as(client, 'bob')
    assert client.post(API + '/test/grant', json={'version': 1, 'granted': True}).is_success
    assert data_services.state('bob', 'messdienst') == 'fehlt'
