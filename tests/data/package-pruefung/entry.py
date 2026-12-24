"""Beispielpaket nur für Tests: ein Lauf, den MyAI beaufsichtigt (Vertrag ``runs``), mit Zeitplan. Er „prüft“ Adressen, ohne
etwas zu laden: jede, die auf ``/tot`` endet, gilt als toter Link."""

import asyncio

from myai import data_budget, package_job, upkeep
from myai.package_runs import day_of

TAG = {'type': 'string', 'maxLength': 10}
RHYTHMUS = {'type': 'string', 'maxLength': 5}
TEXT = {'type': 'string', 'maxLength': 300}
ANTWORT = {
    'type': 'object',
    'properties': {'warnungen': {'type': 'integer', 'minimum': 0}, 'satz': TEXT, 'an': {'type': 'boolean'},
                   'rhythmus': RHYTHMUS},
}  # fmt: skip
EINGABE = {
    'type': 'object',
    'properties': {
        'schritt': {'type': 'string', 'maxLength': 10},
        'tag': TAG,
        'an': {'type': 'boolean'},
        'rhythmus': RHYTHMUS,
        'tote': {'type': 'integer', 'minimum': 0},
    },
    'required': ['schritt'],
}
EINRICHTEN = {
    'type': 'object',
    'properties': {'adressen': {'type': 'array', 'maxItems': 10, 'items': TEXT}, 'zuletzt': TAG, 'rhythmus': RHYTHMUS},
    'required': ['adressen'],
}


def einrichten(daten, eingabe):
    daten.set('adressen', eingabe['adressen'])
    daten.set('pruefung', {'an': True, 'rhythmus': eingabe.get('rhythmus', 'woche'), 'zuletzt': eingabe.get('zuletzt')})
    return {'warnungen': 0}


def pruefen(daten, eingabe):
    stand = daten.get('pruefung') or {}
    if eingabe['schritt'] == 'plan':
        return {'warnungen': sum(1 for adresse in daten.get('adressen', []) if adresse.endswith('/tot'))}
    if eingabe['schritt'] == 'schalten':
        daten.set('pruefung', {'an': eingabe['an'], 'rhythmus': eingabe['rhythmus'], 'zuletzt': stand.get('zuletzt')})
        return {'an': eingabe['an'], 'rhythmus': eingabe['rhythmus']}
    daten.set('pruefung', {'an': stand.get('an', False), 'rhythmus': stand.get('rhythmus'), 'zuletzt': eingabe['tag']})
    daten.set('laeufe', daten.get('laeufe', 0) + 1)
    return {'warnungen': eingabe['tote'], 'satz': f'{eingabe["tote"]} tote Links'}


async def start(lauf, _eingabe):
    plan = await asyncio.to_thread(lauf.command, {'schritt': 'plan'})
    lauf.progress('pruefen', 1, 1)
    tote = plan['warnungen']
    return await asyncio.to_thread(lauf.command, {'schritt': 'fertig', 'tag': day_of(upkeep.clock()), 'tote': tote})


async def schalten(lauf, eingabe):
    return await asyncio.to_thread(
        lauf.command, {'schritt': 'schalten', 'an': eingabe['an'], 'rhythmus': eingabe['rhythmus']}
    )


async def kosten(lauf, eingabe):
    """Ein Betrag gegen die Monatsgrenze eines Dienstes, ohne ihn zu erreichen."""
    try:
        ticket = await asyncio.to_thread(data_budget.reserve, lauf.owner, 'pruefdienst', eingabe['betrag'])
    except data_budget.OverLimit as error:
        raise package_job.Failed(str(error), 409) from None
    data_budget.release(ticket)
    return {'ok': True}


async def vorschlag(_lauf, eingabe):
    return {'satz': f'Ein Vorschlag zu {eingabe["wort"]}'}


def register():
    return {
        'contract': 2,
        'area': {'name': 'Prüfung', 'icon': 'web/icon.svg'},
        'tiles': [{'id': 'stand', 'name': 'Stand'}],
        'chat_hint': 'Bei einer neuen Adresse fragen, ob sie mitgeprüft werden soll.',
        'commands': [
            {'id': 'einrichten', 'name': 'Einrichten', 'description': 'Richtet die Prüfung ein.', 'chat': False,
             'input': EINRICHTEN, 'output': ANTWORT, 'run': einrichten},
            {'id': 'pruefen', 'name': 'Prüfen', 'description': 'Prüft das Vorhaben.', 'chat': False,
             'input': EINGABE, 'output': ANTWORT, 'run': pruefen},
        ],
        'runs': [
            {
                'id': 'pruefung',
                'command': 'pruefen',
                'again': 'Die Prüfung läuft gerade schon.',
                'seconds': 60,
                'steps': {
                    'start': {'run': start, 'alone': True},
                    'tick': {'run': start, 'alone': True},
                    'schalten': {
                        'run': schalten,
                        'input': {'type': 'object', 'properties': {'an': {'type': 'boolean'}, 'rhythmus': RHYTHMUS},
                                  'required': ['an', 'rhythmus']},
                    },
                    'kosten': {
                        'run': kosten,
                        'input': {'type': 'object', 'properties': {'betrag': {'type': 'integer'}}, 'required': ['betrag']},
                    },
                    'vorschlag': {
                        'run': vorschlag,
                        'project': False,
                        'input': {'type': 'object', 'properties': {'wort': {'type': 'string', 'maxLength': 40}},
                                  'required': ['wort']},
                    },
                },
                'schedule': {
                    'key': 'pruefung',
                    'title': 'Prüfung',
                    'how': 'prüft {rhythmus}, ob eine der Adressen nicht mehr geht.',
                    'done': 'geprüft',
                    'rhythms': ['tag', 'woche'],
                    'page': 'Stand',
                    'switch': True,
                },
            }
        ],
    }  # fmt: skip
