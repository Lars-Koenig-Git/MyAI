"""Beispielpaket der Fassung 2, nur für Tests: ein Bereich, drei Kachelarten (eine mehrfach erlaubt), Befehle und
eine Seite."""

from . import rechnen

STAND = {
    'type': 'object',
    'properties': {'zaehler': {'type': 'integer'}, 'mal': {'type': 'integer'}, 'zuletzt': {'type': 'integer'}},
    'required': ['zaehler', 'mal', 'zuletzt'],
}


def stand(daten, _eingabe):
    return {'zaehler': daten.get('zaehler', 0), 'mal': daten.get('mal', 0), 'zuletzt': daten.get('zuletzt', 0)}


def zaehlen(daten, eingabe):
    schritt = eingabe.get('schritt', 1)
    daten.set('zaehler', rechnen.dazu(daten.get('zaehler', 0), schritt))
    daten.set('mal', daten.get('mal', 0) + 1)
    daten.set('zuletzt', schritt)
    return stand(daten, {})


VORHABEN = {
    'type': 'object',
    'properties': {
        'vorhaben': {
            'type': 'array',
            'maxItems': 1000,
            'items': {
                'type': 'object',
                'properties': {
                    'id': {'type': 'string', 'maxLength': 256},
                    'name': {'type': 'string', 'maxLength': 120},
                },
                'required': ['id', 'name'],
            },
        }
    },
    'required': ['vorhaben'],
}


# Ideenzettel: eine Kachelart, die man mehrfach anheften darf. Jeder Zettel hat seinen eigenen Text unter der
# Kennung, die MyAI der Kachel gibt (acht Zeichen 0-9 und a-f).
ZETTEL = {
    'type': 'object',
    'properties': {'text': {'type': 'string', 'maxLength': 200}, 'stand': {'type': 'string', 'maxLength': 40}},
    'required': ['text'],
}
KACHEL = {'type': 'string', 'minLength': 8, 'maxLength': 8, 'description': 'Die Kennung der Kachel'}


def _zettel(eingabe):
    kachel = eingabe['kachel']
    if any(zeichen not in '0123456789abcdef' for zeichen in kachel):
        raise ValueError('kachel')
    return 'zettel-' + kachel


def zettel(daten, eingabe):
    stand = daten.changed_at(_zettel(eingabe))
    return {'text': daten.get(_zettel(eingabe), ''), **({'stand': stand} if stand else {})}


def zettel_schreiben(daten, eingabe):
    daten.set(_zettel(eingabe), eingabe['text'])
    return {'text': eingabe['text'], 'stand': daten.changed_at(_zettel(eingabe))}


def vorhaben(daten, _eingabe):
    return {'vorhaben': daten.projects()}


def anlegen(daten, eingabe):
    daten.add_project(eingabe['name'])
    return {'vorhaben': daten.projects()}


def register():
    return {
        'contract': 2,
        'area': {'name': 'Ideen', 'icon': 'web/icon.svg'},
        'tiles': [
            {'id': 'zaehler', 'name': 'Ideen'},
            {'id': 'verlauf', 'name': 'Ideen-Verlauf'},
            {'id': 'zettel', 'name': 'Ideenzettel', 'multiple': True},
        ],
        'commands': [
            {
                'id': 'stand',
                'name': 'Stand zeigen',
                'description': 'Zeigt, wie viele Ideen in diesem Projekt gezählt sind.',
                'input': {'type': 'object'},
                'output': STAND,
                'run': stand,
            },
            {
                'id': 'zaehlen',
                'name': 'Ideen zählen',
                'description': 'Zählt die Ideen in diesem Projekt weiter, um 1 bis 10.',
                'input': {
                    'type': 'object',
                    'properties': {
                        'schritt': {'type': 'integer', 'minimum': 1, 'maximum': 10, 'description': 'Um wie viele'}
                    },
                },
                'output': STAND,
                'run': zaehlen,
            },
            {
                'id': 'vorhaben',
                'name': 'Vorhaben zeigen',
                'description': 'Nennt die Vorhaben im Bereich Ideen.',
                'input': {'type': 'object'},
                'output': VORHABEN,
                'run': vorhaben,
            },
            {
                'id': 'anlegen',
                'name': 'Vorhaben anlegen',
                'description': 'Legt im Bereich Ideen ein neues, leeres Vorhaben an.',
                'input': {
                    'type': 'object',
                    'properties': {'name': {'type': 'string', 'minLength': 1, 'maxLength': 120}},
                    'required': ['name'],
                },
                'output': VORHABEN,
                'run': anlegen,
            },
            {
                'id': 'zettel',
                'name': 'Ideenzettel lesen',
                'description': 'Liest den Text eines Ideenzettels.',
                'input': {'type': 'object', 'properties': {'kachel': KACHEL}, 'required': ['kachel']},
                'output': ZETTEL,
                'run': zettel,
            },
            {
                'id': 'zettel-schreiben',
                'name': 'Ideenzettel beschreiben',
                'description': 'Schreibt den Text eines Ideenzettels.',
                'input': {
                    'type': 'object',
                    'properties': {'kachel': KACHEL, 'text': {'type': 'string', 'maxLength': 200}},
                    'required': ['kachel', 'text'],
                },
                'output': ZETTEL,
                'run': zettel_schreiben,
            },
        ],
        'web': 'web/start.js',
    }
