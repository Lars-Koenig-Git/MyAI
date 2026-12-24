"""Die Tabellenbefehle von MyAI: was die Seite und der Chat mit den Tabellen eines Projekts tun (14a bis 14c).

Jeder Befehl nimmt geprüfte Angaben und gibt geprüfte Antworten (``myai.app.packages.schema``); er sieht die Tabellen
nur über ``Tables`` (``myai.tables.use``): Zugriffsschlüssel statt Pfad. Dieselben Befehle laufen für jedes Projekt
(``myai.tables.lauf``); Erweiterungen mit ``tables`` rufen die Teile darunter (``tabellen``, ``auswertung``,
``ansichten``, ``herunterladen``) mit ihren eigenen Werten.
"""

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, Callable

from myai.app.packages import schema

from . import ansichten, auswertung, deutung, herunterladen, tabellen


@dataclass(frozen=True)
class Befehl:
    id: str
    name: str
    description: str
    input: dict
    output: dict
    run: Callable[[Any, Any], Any]
    undo: bool = False
    chat: bool = True
    tables: str | None = None  # 'read', 'views' or 'change'


ZUGRIFF = {'type': 'string', 'minLength': 20, 'maxLength': 64, 'description': 'Zugriffsschlüssel der Tabelle.'}
QUELLE = {'type': 'string', 'minLength': 64, 'maxLength': 64, 'description': 'Dauerhafte Kennung der Dateifassung.'}
BLATT_ID = {'type': 'string', 'maxLength': 255, 'description': 'Dauerhafte Kennung des Blatts in der Datei.'}
TABELLE_EINTRAG = {
    'type': 'object',
    'properties': {
        'tabelle': ZUGRIFF,
        'quelle': QUELLE,
        'blatt_id': BLATT_ID,
        'name': {'type': 'string', 'maxLength': 255},
        'blatt': {'type': 'string', 'maxLength': 255},
        'fassung': {'type': 'integer', 'minimum': 1},
        'fassungen': {'type': 'integer', 'minimum': 1},
        'geoeffnet': {'type': 'string', 'maxLength': 40},
        'ersetzt': {'type': 'boolean', 'description': 'Eine neuere Datei hat diese Tabelle ersetzt.'},
        'geaendert': {'type': 'boolean', 'description': 'Die Datei im MyAI-Ordner wurde außerhalb von MyAI geändert.'},
        'aehnlich': {
            'type': 'object',
            'description': 'Nur bei der neuesten Tabelle: eine ältere, die noch gilt, hat denselben Aufbau '
            '(Überschriften der Rollen); „Daten aktualisieren“ zeigt dann, was sich ändert.',
            'properties': {'tabelle': ZUGRIFF, 'name': {'type': 'string', 'maxLength': 255}},
            'required': ['tabelle', 'name'],
        },
        'frueher': {
            'type': 'object',
            'description': 'Nur bei einer ersetzten Tabelle: wie sie sich geöffnet nennt (Reiter, Zeile oben).',
            'properties': {'title': {'type': 'string', 'maxLength': 300}, 'line': {'type': 'string', 'maxLength': 80}},
            'required': ['title', 'line'],
        },
    },
    'required': [
        'tabelle',
        'quelle',
        'blatt_id',
        'name',
        'blatt',
        'fassung',
        'fassungen',
        'geoeffnet',
        'ersetzt',
        'geaendert',
    ],
}
TEXT = {'type': 'string', 'maxLength': 240}
AENDERUNG = {
    'type': 'object',
    'description': 'Eine typisierte Änderung der Lesart, wie sie eine Antwort oder ein Menü der Seite mitbringt.',
    'properties': {
        'art': {'type': 'string', 'enum': list(tabellen.AENDERUNGEN)},
        'spalte': {'type': 'integer', 'minimum': 1, 'maximum': 256},
        'zeile': {'type': 'integer', 'minimum': 0, 'maximum': 1_048_576},
        'wert': {'type': 'string', 'maxLength': 40},
        'rolle': {'type': 'string', 'maxLength': 32},
        'kennung': {'type': 'string', 'minLength': 16, 'maxLength': 16},
    },
    'required': ['art'],
}
ANTWORT = {
    'type': 'object',
    'properties': {
        'text': TEXT,
        'unter': TEXT,
        'aenderung': AENDERUNG,
        'zeigen': {'type': 'array', 'maxItems': 7, 'items': {'type': 'string', 'enum': list(tabellen.ZEILENARTEN)}},
        'einzeln': {'type': 'boolean'},
    },
    'required': ['text'],
}
FRAGE = {
    'type': 'object',
    'properties': {
        'id': {'type': 'string', 'maxLength': 40},
        'text': TEXT,
        'antworten': {'type': 'array', 'maxItems': 8, 'items': ANTWORT},
        'andere': {'type': 'array', 'maxItems': 8, 'items': ANTWORT},
        'spaeter': {'type': 'boolean'},
    },
    'required': ['id', 'text', 'antworten'],
}
SATZ = {
    'type': 'object',
    'properties': {
        'text': {'type': 'string', 'maxLength': 600},
        'art': {'type': 'string', 'enum': ['rolle', 'kopf', 'zeile']},
        'zeilen': {'type': 'string', 'enum': list(tabellen.ZEILENARTEN)},
    },
    'required': ['text', 'art'],
}
SPALTE = {
    'type': 'object',
    'properties': {
        'nr': {'type': 'integer', 'minimum': 1, 'maximum': 256},
        'name': {'type': 'string', 'maxLength': 200},
        'art': {'type': 'string', 'enum': list(tabellen.ARTEN)},
        'rolle': {'type': 'string', 'maxLength': 32},
        'unter': {'type': 'string', 'maxLength': 60},
        'schreibweise': {'type': 'string', 'enum': ['', 'de', 'en']},
    },
    'required': ['nr', 'name', 'art', 'rolle', 'unter'],
}
LESART = {'type': 'string', 'minLength': 64, 'maxLength': 64, 'description': 'Kennung einer Lesart.'}
ZAEHLUNG = {
    'type': 'object',
    'properties': {art: {'type': 'integer', 'minimum': 0} for art in tabellen.ZEILENARTEN},
    'required': list(tabellen.ZEILENARTEN),
}
DEUTUNG_FELDER = {
    'tabelle': ZUGRIFF,
    'quelle': QUELLE,
    'blatt_id': BLATT_ID,
    'name': {'type': 'string', 'maxLength': 255},
    'blatt': {'type': 'string', 'maxLength': 255},
    'fassung': {'type': 'integer', 'minimum': 1},
    'fassungen': {'type': 'integer', 'minimum': 1},
    'zeilen': {'type': 'integer', 'minimum': 0},
    'breite': {'type': 'integer', 'minimum': 0, 'maximum': 256},
    'lesart': LESART,
    'vorschlag': {'type': 'boolean'},
    'nummer': {'type': 'integer', 'minimum': 0},
    'anzahl': {'type': 'integer', 'minimum': 0},
    'kopf': {'type': 'integer', 'minimum': 0},
    'zaehlung': ZAEHLUNG,
    'lesezeile': TEXT,
    'saetze': {'type': 'array', 'maxItems': 16, 'items': SATZ},
    'details': {'type': 'array', 'maxItems': 80, 'items': {'type': 'string', 'maxLength': 300}},
    'fragen': {'type': 'array', 'maxItems': tabellen.MAX_FRAGEN, 'items': FRAGE},
    'rollen': {
        'type': 'array',
        'maxItems': 16,
        'items': {
            'type': 'object',
            'properties': {'rolle': {'type': 'string', 'maxLength': 32}, 'name': {'type': 'string', 'maxLength': 40}},
            'required': ['rolle', 'name'],
        },
    },
    'spalten': {'type': 'array', 'maxItems': 256, 'items': SPALTE},
}
DEUTUNG_AUSGABE = {
    'type': 'object',
    'properties': {**DEUTUNG_FELDER, 'hinweis': TEXT},
    'required': list(DEUTUNG_FELDER),
}
AENDERN_AUSGABE = {
    'type': 'object',
    'properties': {**DEUTUNG_FELDER, 'hinweis': TEXT, 'meldung': TEXT, 'vorher': LESART},
    'required': [*DEUTUNG_FELDER, 'meldung', 'vorher'],
}
ROLLE = {'type': 'string', 'enum': list(deutung.KERN_ROLLEN)}
ZUORDNUNG = {
    'type': 'object',
    'description': 'Antworten auf die Fragen der Vorschau: je Rolle die Spalte (ab 1), 0 für keine.',
    'properties': {rolle: {'type': 'integer', 'minimum': 0, 'maximum': 256} for rolle in deutung.KERN_ROLLEN},
}
VORSCHAU_AUSGABE = {
    'type': 'object',
    'properties': {
        'erwartet': LESART,
        'lesart': LESART,
        'zeilen': {
            'type': 'array',
            'maxItems': 16,
            'items': {
                'type': 'object',
                'properties': {'was': {'type': 'string', 'maxLength': 40}, 'text': TEXT},
                'required': ['was', 'text'],
            },
        },
        'hinweise': {'type': 'array', 'maxItems': 4, 'items': TEXT},
        'fragen': {
            'type': 'array',
            'maxItems': 16,
            'items': {
                'type': 'object',
                'properties': {
                    'rolle': ROLLE,
                    'text': TEXT,
                    'antworten': {
                        'type': 'array',
                        'maxItems': tabellen.MAX_SPALTEN_WAHL + 1,
                        'items': {
                            'type': 'object',
                            'properties': {'text': TEXT, 'spalte': {'type': 'integer', 'minimum': 0, 'maximum': 256}},
                            'required': ['text', 'spalte'],
                        },
                    },
                },
                'required': ['rolle', 'text', 'antworten'],
            },
        },
    },
    'required': ['erwartet', 'lesart', 'zeilen', 'hinweise', 'fragen'],
}
MELDUNG_AUSGABE = {'type': 'object', 'properties': {'meldung': TEXT}, 'required': ['meldung']}
ZEILE = {
    'type': 'object',
    'properties': {
        'nr': {'type': 'integer', 'minimum': 1},
        'zeile': {'type': 'integer', 'minimum': 1},
        'zellen': {'type': 'array', 'maxItems': 256, 'items': {'type': 'string', 'maxLength': tabellen.LANG}},
        'gekuerzt': {'type': 'array', 'maxItems': 256, 'items': {'type': 'integer', 'minimum': 0}},
        'art': {'type': 'string', 'enum': list(tabellen.ZEILENARTEN)},
        'grund': {'type': 'string', 'maxLength': 80},
    },
    'required': ['nr', 'zeile', 'zellen', 'art'],
}
GANZ = {'type': 'integer', 'minimum': -(2**53) + 1, 'maximum': 2**53 - 1}
SPALTE_NR = {'type': 'integer', 'minimum': 1, 'maximum': 256}
FILTER = {
    'type': 'object',
    'properties': {
        'col': SPALTE_NR,
        'teil': {'type': 'string', 'enum': list(tabellen.TEILE)},
        'op': {'type': 'string', 'enum': ['eins', 'bereich', 'enthaelt', 'leer', 'gefuellt']},
        'texte': {'type': 'array', 'maxItems': 50, 'items': {'type': 'string', 'maxLength': 255}},
        'zahlen': {'type': 'array', 'maxItems': 50, 'items': GANZ},
        'text': {'type': 'string', 'maxLength': 80},
        'von': GANZ,
        'bis': GANZ,
        'tag_von': {'type': 'string', 'maxLength': 10},
        'tag_bis': {'type': 'string', 'maxLength': 10},
    },
    'required': ['col', 'teil', 'op'],
}
GRUPPIERUNG = {
    'type': 'object',
    'properties': {'col': SPALTE_NR, 'teil': {'type': 'string', 'enum': [*tabellen.TEILE, 'monat', 'stunde']}},
    'required': ['col', 'teil'],
}
AUSWAHL = {
    'type': 'object',
    'description': 'Welche Zeilen: Zeilenarten (ohne Angabe nur Buchungen), Filter (alle zugleich), Gruppierung.',
    'properties': {
        'v': {'type': 'integer', 'minimum': 1, 'maximum': 1},
        'zeilen': {
            'type': 'array',
            'minItems': 1,
            'maxItems': 7,
            'items': {'type': 'string', 'enum': list(tabellen.ZEILENARTEN)},
        },
        'filter': {'type': 'array', 'maxItems': 12, 'items': FILTER},
        'gruppen': {'type': 'array', 'maxItems': 2, 'items': GRUPPIERUNG},
    },
    'required': ['v'],
}
ORDNUNG = {
    'type': 'array',
    'description': 'Sortierung: bis zu zwei Spalten, danach immer die Reihenfolge der Datei.',
    'maxItems': 2,
    'items': {
        'type': 'object',
        'properties': {
            'col': {'type': 'integer', 'minimum': 1, 'maximum': 256},
            'teil': {'type': 'string', 'enum': list(tabellen.TEILE)},
            'ab': {'type': 'boolean', 'description': 'Absteigend: größte, neueste oder Z zuerst.'},
        },
        'required': ['col', 'teil', 'ab'],
    },
}
ANKER = {'type': 'string', 'maxLength': tabellen.ANKER, 'description': 'Anker aus einer früheren Antwort.'}
ZEILEN_FELDER = {
    'lesart': LESART,
    'auswahl': AUSWAHL,
    'auswahl_id': {'type': 'string', 'minLength': 64, 'maxLength': 64},
    'ordnung': ORDNUNG,
    'treffer': {'type': 'integer', 'minimum': 0},
    'platz': {'type': 'integer', 'minimum': 0},
    'spalten': {'type': 'integer', 'minimum': 0, 'maximum': 256},
    'weiter': ANKER,
    'zurueck': ANKER,
    'zeilen': {'type': 'array', 'maxItems': tabellen.MAX_ZEILEN, 'items': ZEILE},
}
ZEILEN_AUSGABE = {'type': 'object', 'properties': ZEILEN_FELDER, 'required': list(ZEILEN_FELDER)}
KENNWERT = {
    'type': 'object',
    'properties': {'name': {'type': 'string', 'maxLength': 40}, 'wert': {'type': 'string', 'maxLength': 80}},
    'required': ['name', 'wert'],
}
ANTEIL = {
    'type': 'object',
    'properties': {
        'name': {'type': 'string', 'maxLength': 40},
        'anzahl': {'type': 'integer', 'minimum': 0},
        'prozent': {'type': 'string', 'maxLength': 12},
    },
    'required': ['name', 'anzahl', 'prozent'],
}
HAEUFIGKEIT = {
    'type': 'object',
    'properties': {
        'wert': {'type': 'string', 'maxLength': tabellen.WERT},
        'anzahl': {'type': 'integer', 'minimum': 0},
        'prozent': {'type': 'string', 'maxLength': 12},
        'weitere': {'type': 'boolean'},
    },
    'required': ['wert', 'anzahl', 'prozent', 'weitere'],
}
BALKEN = {
    'type': 'object',
    'properties': {'name': {'type': 'string', 'maxLength': 60}, 'anzahl': {'type': 'integer', 'minimum': 0}},
    'required': ['name', 'anzahl'],
}
VERTEILUNG = {
    'type': 'object',
    'properties': {
        'titel': {'type': 'string', 'maxLength': 40},
        'balken': {'type': 'array', 'maxItems': tabellen.MAX_BALKEN, 'items': BALKEN},
    },
    'required': ['titel', 'balken'],
}
SPALTE_FELDER = {
    'lesart': LESART,
    'spalte': {'type': 'integer', 'minimum': 1, 'maximum': 256},
    'name': {'type': 'string', 'maxLength': tabellen.UEBERSCHRIFT},
    'unter': {'type': 'string', 'maxLength': 80},
    'art': {'type': 'string', 'enum': ['zahl', 'zeit', 'kategorie', 'text']},
    'zeilen': {'type': 'integer', 'minimum': 0},
    'gueltig': {'type': 'integer', 'minimum': 0},
    'fehlend': {'type': 'array', 'maxItems': 2, 'items': ANTEIL},
    'kennwerte': {'type': 'array', 'maxItems': 6, 'items': KENNWERT},
    'haeufigkeiten': {'type': 'array', 'maxItems': 21, 'items': HAEUFIGKEIT},
    'verteilungen': {'type': 'array', 'maxItems': 2, 'items': VERTEILUNG},
}
SPALTE_AUSGABE = {'type': 'object', 'properties': SPALTE_FELDER, 'required': list(SPALTE_FELDER)}
STAND_AUSGABE = {
    'type': 'object',
    'properties': {
        'hinweis': {'type': 'string', 'maxLength': 400},
        'tabellen': {
            'type': 'array',
            'maxItems': tabellen.MAX_STAND,
            'items': {
                'type': 'object',
                'properties': {
                    'datei': {'type': 'string', 'maxLength': tabellen.UEBERSCHRIFT},
                    'blatt': {'type': 'string', 'maxLength': tabellen.UEBERSCHRIFT},
                    'zeilen': {'type': 'integer', 'minimum': 0},
                    'lesezeile': TEXT,
                    'rollen': {
                        'type': 'array',
                        'maxItems': 16,
                        'items': {
                            'type': 'object',
                            'properties': {
                                'rolle': {'type': 'string', 'maxLength': 40},
                                'ueberschrift_aus_datei': {'type': 'string', 'maxLength': tabellen.UEBERSCHRIFT},
                            },
                            'required': ['rolle', 'ueberschrift_aus_datei'],
                        },
                    },
                    'offene_fragen': {'type': 'array', 'maxItems': tabellen.MAX_FRAGEN, 'items': TEXT},
                    'fassung': {'type': 'string', 'maxLength': 60},
                    'gleicher_aufbau_wie': {'type': 'string', 'maxLength': tabellen.UEBERSCHRIFT},
                },
                'required': ['datei', 'blatt', 'zeilen', 'lesezeile', 'rollen', 'offene_fragen', 'fassung'],
            },
        },
        'anderswo': {
            'type': 'array',
            'maxItems': tabellen.MAX_STAND,
            'items': {
                'type': 'object',
                'properties': {
                    'datei': {'type': 'string', 'maxLength': tabellen.UEBERSCHRIFT},
                    'zustand': {'type': 'string', 'maxLength': 120},
                },
                'required': ['datei', 'zustand'],
            },
        },
    },
    'required': ['hinweis', 'tabellen', 'anderswo'],
}

# ---------------------------------------------------------------- Antworten aus der Tabelle (14c)

RECHNUNG = {
    'type': 'object',
    'properties': {
        'art': {'type': 'string', 'enum': list(auswertung.RECHNUNGEN)},
        'wert': {'type': 'object', 'properties': {'col': SPALTE_NR}, 'required': ['col']},
        'je': {'type': 'string', 'enum': list(auswertung.JE)},
    },
    'required': ['art'],
}
DARSTELLUNG = {
    'type': 'object',
    'properties': {
        'art': {'type': 'string', 'enum': list(auswertung.DARSTELLUNGEN)},
        'ziel': GANZ,
        'ziel_eingabe': {'type': 'string', 'maxLength': 40},
        'vergleich': {'type': 'string', 'enum': ['vorjahr']},
    },
    'required': ['art'],
}
BRUCH = {'type': 'array', 'minItems': 2, 'maxItems': 2, 'items': GANZ}
KURZTEXT = {'type': 'string', 'maxLength': 130}
WERT = {
    'type': 'object',
    'properties': {
        'wert': BRUCH,
        'grund': TEXT,
        'einheit': {'type': 'string', 'maxLength': 16},
        'stellen': {'type': 'integer', 'minimum': 0, 'maximum': 30},
        'text': TEXT,
    },
    'required': ['grund', 'einheit', 'stellen', 'text'],
}
ZAHL = {'type': 'integer', 'minimum': 0}
# Ein Vorgang, wie MyAI ihn zeigt (14c Herunterladen): wie weit er ist und, wenn fertig, Name und Größe der Datei.
VORGANG_AUSGABE = {
    'type': 'object',
    'properties': {
        'job': {'type': 'string', 'maxLength': 64},
        'kind': {'type': 'string', 'maxLength': 20},
        'state': {'type': 'string', 'maxLength': 20},
        'name': {'type': 'string', 'maxLength': 255},
        'rows': ZAHL,
        'cells': ZAHL,
        'total': ZAHL,
        'message': TEXT,
        'status': ZAHL,
        'file': {'type': 'string', 'maxLength': 255},
        'size': ZAHL,
    },
    'required': ['job', 'kind', 'state', 'name', 'rows', 'total'],
}
TAG = {'type': 'string', 'maxLength': 10}
ERGEBNIS_GRUPPE = {
    'type': 'object',
    'properties': {
        'schluessel': {'type': 'array', 'maxItems': 2, 'items': {'type': 'string', 'maxLength': 120}},
        'name': KURZTEXT,
        'kurz': KURZTEXT,
        'teil': {'type': 'boolean'},
        'aus_datei': {'type': 'boolean'},
        'anzahl': ZAHL,
        'tage': ZAHL,
        'bons': ZAHL,
        **WERT['properties'],
        'vorjahr': BRUCH,
        'vorjahr_text': TEXT,
    },
    'required': ['schluessel', 'name', 'kurz', 'teil', 'anzahl', 'text'],
}
MARKE = {
    'type': 'object',
    'properties': {
        'text': KURZTEXT,
        'col': SPALTE_NR,
        'teil': {'type': 'string', 'enum': list(tabellen.TEILE)},
        'aus_datei': {'type': 'boolean'},
    },
    'required': ['text', 'col', 'teil'],
}
ERGEBNIS = {
    'type': 'object',
    'description': 'Das Ergebnis einer Auswertung mit allen Texten fertig (Form der gespeicherten Ergebnisse).',
    'properties': {
        'v': {'type': 'integer', 'minimum': 1, 'maximum': 1},
        'rechnen': {'type': 'integer', 'minimum': 1},
        'quelle': {
            'type': 'object',
            'properties': {'revision': QUELLE, 'sheet': {'type': 'string', 'maxLength': 255}, 'name': KURZTEXT | {
                'maxLength': 255}},
            'required': ['revision', 'sheet', 'name'],
        },
        'lesart': LESART,
        'auswahl_id': {'type': 'string', 'minLength': 64, 'maxLength': 64},
        'titel': TEXT,
        'gesamt': WERT,
        'gruppen': {'type': 'array', 'maxItems': auswertung.MAX_GRUPPEN, 'items': ERGEBNIS_GRUPPE},
        'weitere': {'type': 'object', 'properties': {'gruppen': ZAHL, 'anzahl': ZAHL}, 'required': ['gruppen',
                                                                                                    'anzahl']},
        'zaehlung': {
            'type': 'object',
            'properties': {key: ZAHL for key in ('zeilen', 'von', 'bons', 'ohne_wert', 'kontrolle', 'offen')},
            'required': ['zeilen', 'von', 'ohne_wert', 'kontrolle', 'offen'],
        },
        'abdeckung': {
            'type': 'object',
            'properties': {
                'von': TAG,
                'bis': TAG,
                'tage': ZAHL,
                'luecken': {'type': 'array', 'maxItems': 31, 'items': TAG},
                'unvollstaendig': {
                    'type': 'array',
                    'maxItems': 2,
                    'items': {
                        'type': 'object',
                        'properties': {'monat': {'type': 'string', 'maxLength': 7}, 'von': TAG, 'bis': TAG},
                        'required': ['monat'],
                    },
                },
            },
            'required': ['von', 'bis', 'tage', 'luecken', 'unvollstaendig'],
        },
        'marken': {'type': 'array', 'maxItems': 12, 'items': MARKE},
        'achse': {
            'type': 'object',
            'properties': {
                'striche': {
                    'type': 'array',
                    'maxItems': 20,
                    'items': {'type': 'object', 'properties': {'wert': BRUCH, 'text': KURZTEXT}, 'required': ['wert',
                                                                                                           'text']},
                }
            },
            'required': ['striche'],
        },
        'grafik': {'type': 'string', 'enum': list(auswertung.DARSTELLUNGEN)},
        'zeile': {'type': 'string', 'maxLength': 400},
        'kurz': {'type': 'string', 'maxLength': 400},
        'rechenweg': {'type': 'array', 'maxItems': 12, 'items': {'type': 'string', 'maxLength': 1200}},
        'stand': {'type': 'integer', 'minimum': 0},
        'hinweis': TEXT,
        'ziel': {'type': 'object', 'properties': {'wert': BRUCH, 'text': TEXT}, 'required': ['wert', 'text']},
    },
    'required': ['v', 'rechnen', 'quelle', 'lesart', 'auswahl_id', 'titel', 'gesamt', 'gruppen', 'weitere',
                 'zaehlung', 'abdeckung', 'marken', 'achse', 'grafik', 'zeile', 'kurz', 'rechenweg', 'stand'],
}  # fmt: skip
AUSWERTEN_AUSGABE = {
    'type': 'object',
    'properties': {
        'ergebnis': ERGEBNIS,
        'auswahl': AUSWAHL,
        'rechnung': RECHNUNG,
        'darstellung': DARSTELLUNG,
        'moeglich': {
            'type': 'object',
            'properties': {'je_tag': {'type': 'boolean'}, 'vorjahr': {'type': 'boolean'}, 'je_tag_grund': TEXT},
            'required': ['je_tag', 'vorjahr'],
        },
        'zeilen_auswahl': AUSWAHL,
        'nur': AUSWAHL,
        'nur_text': TEXT,
    },
    'required': ['ergebnis', 'auswahl', 'rechnung', 'darstellung', 'moeglich'],
}
VORSCHLAG_AUSGABE = {
    'type': 'object',
    'properties': {
        'lesart': LESART,
        'hinweis': TEXT,
        'vorschlaege': {
            'type': 'array',
            'maxItems': 3,
            'items': {
                'type': 'object',
                'properties': {
                    'schluessel': {'type': 'string', 'enum': list(auswertung.AUSWERTUNGEN)},
                    'titel': TEXT,
                    'auswahl': AUSWAHL,
                    'rechnung': RECHNUNG,
                    'darstellung': DARSTELLUNG,
                },
                'required': ['schluessel', 'titel', 'auswahl', 'rechnung', 'darstellung'],
            },
        },
        'angebote': {
            'type': 'array',
            'maxItems': 12,
            'items': {
                'type': 'object',
                'properties': {
                    'col': SPALTE_NR,
                    'teil': {'type': 'string', 'enum': list(tabellen.TEILE)},
                    'name': KURZTEXT,
                    'wahl': {
                        'type': 'array',
                        'maxItems': 16,
                        'items': {'type': 'object', 'properties': {'text': KURZTEXT, 'filter': FILTER},
                                  'required': ['text', 'filter']},
                    },
                    'aus_datei': {'type': 'boolean'},
                    'andere': KURZTEXT,
                    'beispiel': KURZTEXT,
                },
                'required': ['col', 'teil', 'name', 'wahl', 'andere', 'beispiel'],
            },
        },
    },
    'required': ['lesart', 'vorschlaege', 'angebote'],
}  # fmt: skip
CHAT_ZAHL = {'type': 'number'}
CHAT_MARKEN = {
    'type': 'array',
    'maxItems': 12,
    'items': {
        'type': 'object',
        'properties': {'text': KURZTEXT, 'aus_datei': {'type': 'boolean'}},
        'required': ['text'],
    },
}
CHAT_GRUPPEN = {
    'type': 'array',
    'maxItems': auswertung.MAX_GRUPPEN,
    'items': {
        'type': 'object',
        'properties': {
            'name': KURZTEXT,
            'name_aus_datei': KURZTEXT,
            'text': TEXT,
            'buchungen': ZAHL,
            'bons': ZAHL,
        },
        'required': ['text', 'buchungen'],
    },
}
CHAT_RECHENWEG = {'type': 'array', 'maxItems': 12, 'items': {'type': 'string', 'maxLength': 1200}}


def tabellen_liste(daten, eingabe):
    return tabellen.liste(daten, eingabe.get('quelle'), eingabe.get('blatt_id'))


def deutung_lesen(daten, eingabe):
    return tabellen.deutung_lesen(daten, eingabe['tabelle'])


def deutung_aendern(daten, eingabe):
    return tabellen.aendern(daten, eingabe['tabelle'], eingabe['erwartet'], eingabe['aenderung'])


def deutung_setzen(daten, eingabe):
    return tabellen.setzen(daten, eingabe['tabelle'], eingabe['fassung'], eingabe['erwartet'])


def fassungen(daten, eingabe):
    return tabellen.fassungen(daten, eingabe['tabelle'])


def zeilen(daten, eingabe):
    return tabellen.zeilen(
        daten,
        eingabe['tabelle'],
        eingabe['auswahl'],
        eingabe['ordnung'],
        eingabe.get('spalten', 256),
        eingabe.get('anker'),
        eingabe.get('richtung', 'vor'),
        eingabe.get('bei'),
        eingabe.get('ende', False),
        eingabe.get('ganz', ()),
    )


def spalte(daten, eingabe):
    return tabellen.spalte(daten, eingabe['tabelle'], eingabe['spalte'])


def summenzeilen(daten, eingabe):
    return tabellen.summenzeilen(daten, eingabe['tabelle'], eingabe.get('ab', 1))


def zelle(daten, eingabe):
    return tabellen.zelle(daten, eingabe['tabelle'], eingabe['nr'], eingabe['spalte'], eingabe.get('ab', 0))


def tabelle_stand(daten, _eingabe):
    return tabellen.stand(daten)


def aktualisieren_vorschau(daten, eingabe):
    vorschau = tabellen.aktualisieren_vorschau(daten, eingabe['alt'], eingabe['neu'], eingabe.get('zuordnung'))
    return {**vorschau, 'ansichten': ansichten.der_tabelle(daten, eingabe['alt'])}


def _uebernehmen(daten, eingabe):
    if 'erwartet' not in eingabe or 'lesart' not in eingabe:
        daten.conflict('Zum Übernehmen gehört die Vorschau: erst ansehen, dann übernehmen.')
    out = tabellen.daten_aktualisieren(
        daten, eingabe['alt'], eingabe['neu'], eingabe['erwartet'], eingabe['lesart'], eingabe.get('zuordnung')
    )
    mit, stehen = ansichten.mitnehmen(daten, eingabe['neu'], eingabe.get('ansichten', []))
    meldung = out['meldung']
    if stehen:
        namen = ', '.join(f'„{titel}“' for titel in stehen[:3])
        meldung += (
            f' {namen} {"bleibt" if len(stehen) == 1 else "bleiben"} beim alten Stand: passt nicht zur neuen Datei.'
        )
    return {'meldung': meldung[:240], 'ansichten': mit}


def _verwerfen(daten, eingabe):
    blieben = ansichten.zurueckholen(daten, eingabe.get('zurueck', []))
    out = tabellen.aktualisierung_verwerfen(daten, eingabe['alt'], eingabe['neu'])
    if blieben:
        namen = ', '.join(f'„{titel}“' for titel in blieben[:3])
        out = {'meldung': f'{out["meldung"]} {namen} wurde inzwischen anderswo geändert und bleibt so.'[:240]}
    return out


AKTUALISIERUNG = {'uebernehmen': _uebernehmen, 'verwerfen': _verwerfen}


def aktualisierung(daten, eingabe):
    return AKTUALISIERUNG[eingabe['aktion']](daten, eingabe)


def aktualisieren_aus_ordner(daten, eingabe):
    return tabellen.aus_ordner(daten, eingabe['tabelle'])


def datei_stand(daten, eingabe):
    return tabellen.datei_stand(daten, eingabe['datei'])


def datei_zuordnen(daten, eingabe):
    return tabellen.zuordnen(daten, eingabe['datei'], eingabe.get('pfad'))


def vorschlag(daten, eingabe):
    return auswertung.vorschlag(daten, eingabe['tabelle'])


def auswerten(daten, eingabe):
    return auswertung.auswerten(
        daten,
        eingabe['tabelle'],
        eingabe['auswahl'],
        eingabe.get('rechnung', {'art': 'summe'}),
        eingabe.get('darstellung', {'art': 'saeule'}),
        eingabe.get('gruppe'),
    )


def export(daten, eingabe):
    return herunterladen.export(daten, eingabe)


def marke(daten, eingabe):
    return auswertung.marke(daten, eingabe['tabelle'], eingabe['col'], eingabe['teil'], eingabe['eingabe'])


def tabelle_auswerten(daten, eingabe):
    return auswertung.fuer_chat(daten, eingabe)


def rechnen(daten, eingabe):
    return auswertung.rechnen_im_chat(daten, eingabe)


ANSICHT_ID = {'type': 'string', 'minLength': 32, 'maxLength': 32, 'description': 'Kennung einer Ansicht.'}
FASSUNG = {'type': 'string', 'minLength': 64, 'maxLength': 64, 'description': 'Kennung einer Fassung der Ansicht.'}
KACHEL = {'type': 'string', 'minLength': 8, 'maxLength': 8, 'description': 'Die acht Zeichen der Kachel.'}
AUFTRAG = {'type': 'string', 'minLength': 8, 'maxLength': 64, 'description': 'Neu je Klick; doppelt zählt einmal.'}
TITEL = {'type': 'string', 'maxLength': 120}
SCHLUESSEL = {'type': 'string', 'maxLength': 40}
WAHL = {
    'type': 'object',
    'properties': {'schluessel': SCHLUESSEL, 'auswahl': AUSWAHL, 'rechnung': RECHNUNG, 'darstellung': DARSTELLUNG},
    'required': ['schluessel', 'auswahl', 'rechnung', 'darstellung'],
}
ANSICHT_AUSGABE = {
    'type': 'object',
    'properties': {
        'ansicht': {
            'type': 'object',
            'properties': {
                'id': ANSICHT_ID,
                'kachel': {'type': 'string', 'maxLength': 8},
                'current': FASSUNG,
                'revision': FASSUNG,
                'titel': TITEL,
                'wahl': WAHL,
                'quelle': {
                    'type': 'object',
                    'properties': {'revision': QUELLE, 'blatt_id': {'type': 'string', 'maxLength': 255},
                                   'name': {'type': 'string', 'maxLength': 1000}},
                    'required': ['revision', 'blatt_id', 'name'],
                },
                'vorher': {'type': 'string', 'maxLength': 64},
                'fassungen': {
                    'type': 'array',
                    'maxItems': 4,
                    'items': {'type': 'object', 'properties': {'id': FASSUNG, 'titel': TITEL},
                              'required': ['id', 'titel']},
                },
            },
            'required': ['id', 'kachel', 'current', 'revision', 'titel', 'wahl', 'quelle', 'vorher', 'fassungen'],
        },
        'ergebnis': ERGEBNIS,
        'tabelle': {'type': 'string', 'maxLength': 64},
        'frisch': {'type': 'boolean'},
        'zustand': TEXT,
        'stand': {'type': 'string', 'maxLength': 40},
        'nachziehbar': {'type': 'boolean'},
        'neu_anlegen': TEXT,
        'veraenderung': {
            'type': 'object',
            'properties': {
                'text': KURZTEXT,
                'vorher': TEXT,
                'vorher_kurz': {'type': 'string', 'maxLength': 400},
                'gruppen': {
                    'type': 'array',
                    'maxItems': 12,
                    'items': {'type': 'object', 'properties': {'name': KURZTEXT, 'vorher': TEXT, 'jetzt': TEXT},
                              'required': ['name', 'vorher', 'jetzt']},
                },
            },
            'required': ['text', 'vorher', 'gruppen'],
        },
    },
    'required': [],
}  # fmt: skip
# Die Kurzfassung für den Chat (``kurz``) kommt in derselben Form, mit den Feldern von ``tabelle-auswerten`` und dem
# Knopf „Ansicht öffnen“ (``seite``, für das Modell unsichtbar); die Seite fragt ohne ``kurz`` und braucht ``ansicht``.
ANSICHT_AUSGABE['properties'] |= {
    'hinweis': {'type': 'string', 'maxLength': 1600},
    'titel': TEXT,
    'datei': {'type': 'string', 'maxLength': 120},
    'gesamt': TEXT,
    'zeile': {'type': 'string', 'maxLength': 400},
    'marken': CHAT_MARKEN,
    'gruppen': CHAT_GRUPPEN,
    'rechenweg': CHAT_RECHENWEG,
    'weitere_gruppen': ZAHL,
    # Die Quellenzeile, die MyAI baut (``project_action``): daraus macht der Chat den fertigen Link, den das Modell
    # unverändert schreibt.
    'quelle_zeile': {
        'type': 'object',
        'properties': {'text': {'type': 'string', 'maxLength': 300}, 'kachel': {'type': 'string', 'maxLength': 9}},
        'required': ['text', 'kachel'],
    },
    'seite': {
        'type': 'object',
        'properties': {
            'knopf': {'type': 'string', 'maxLength': 40},
            'zustand': {
                'type': 'object',
                'properties': {'ansicht': ANSICHT_ID, 'kachel': {**KACHEL, 'minLength': 6, 'maxLength': 9}},
                'required': ['kachel'],
            },
        },
        'required': ['knopf', 'zustand'],
    },
}


# „Daten aktualisieren“ mit Ansichten (14c, Schritt 6): welche mitgehen, und was „Rückgängig“ zurücknimmt.
MITGENOMMEN = {
    'type': 'array',
    'maxItems': 20,
    'items': {'type': 'object', 'properties': {'view_id': ANSICHT_ID, 'revision': FASSUNG, 'vorher': FASSUNG},
              'required': ['view_id', 'revision', 'vorher']},
}  # fmt: skip
VORSCHAU_MIT_ANSICHTEN = {
    **VORSCHAU_AUSGABE,
    'properties': {
        **VORSCHAU_AUSGABE['properties'],
        'ansichten': {
            'type': 'array',
            'maxItems': 20,
            'items': {'type': 'object', 'properties': {'view_id': ANSICHT_ID, 'titel': TITEL},
                      'required': ['view_id', 'titel']},
        },
    },
    'required': [*VORSCHAU_AUSGABE['required'], 'ansichten'],
}  # fmt: skip
AKTUALISIERT_AUSGABE = {
    'type': 'object',
    'properties': {'meldung': TEXT, 'ansichten': MITGENOMMEN},  # ``ansichten`` nur beim Übernehmen
    'required': ['meldung'],
}


def ansicht_behalten(daten, eingabe):
    return ansichten.behalten(daten, eingabe)


def auf_pinnwand(daten, eingabe):
    return ansichten.im_chat(daten, eingabe)


def ansicht_aendern(daten, eingabe):
    return ansichten.aendern(daten, eingabe)


def ansicht_zurueck(daten, eingabe):
    return ansichten.zurueck(daten, eingabe)


def ansicht(daten, eingabe):
    return ansichten.lesen(daten, eingabe) if eingabe.get('kurz') else ansichten.zeigen(daten, eingabe)


def ansichten_liste(daten, eingabe):
    return ansichten.liste(daten, eingabe)


def ansicht_verwalten(daten, eingabe):
    return ansichten.verwalten(daten, eingabe)


def ansicht_nachziehen(daten, eingabe):
    return ansichten.nachziehen(daten, eingabe)


_LISTE = [
    {
        'id': 'tabellen',
        'name': 'Tabellen zeigen',
        'description': 'Listet die Tabellen (CSV, Excel), die in diesem Projekt geöffnet wurden.',
        'input': {'type': 'object', 'properties': {'quelle': QUELLE, 'blatt_id': BLATT_ID}},
        'output': {
            'type': 'object',
            'properties': {'tabellen': {'type': 'array', 'maxItems': tabellen.MAX_TABELLEN, 'items': TABELLE_EINTRAG}},
            'required': ['tabellen'],
        },
        'run': tabellen_liste,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'deutung',
        'name': 'Tabelle verstehen',
        'description': 'Wie MyAI eine geöffnete Tabelle liest: Lesezeile, Sätze, Fragen und Spalten mit Rolle.',
        'input': {'type': 'object', 'properties': {'tabelle': ZUGRIFF}, 'required': ['tabelle']},
        'output': DEUTUNG_AUSGABE,
        'run': deutung_lesen,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'deutung-aendern',
        'name': 'Lesart ändern',
        'description': 'Ändert, wie MyAI eine Tabelle liest (Antwort auf eine Frage oder ein Menü der Seite).',
        'input': {
            'type': 'object',
            'properties': {'tabelle': ZUGRIFF, 'erwartet': LESART, 'aenderung': AENDERUNG},
            'required': ['tabelle', 'erwartet', 'aenderung'],
        },
        'output': AENDERN_AUSGABE,
        'run': deutung_aendern,
        'chat': False,
        'tables': 'change',
    },
    {
        'id': 'deutung-setzen',
        'name': 'Fassung wählen',
        'description': 'Stellt eine frühere Fassung der Lesart ein oder mit leerer Fassung den Vorschlag.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'fassung': {'type': 'string', 'maxLength': 64},
                'erwartet': LESART,
            },
            'required': ['tabelle', 'fassung', 'erwartet'],
        },
        'output': {
            'type': 'object',
            'properties': {'meldung': TEXT, 'vorher': LESART},
            'required': ['meldung', 'vorher'],
        },
        'run': deutung_setzen,
        'chat': False,
        'tables': 'change',
    },
    {
        'id': 'fassungen',
        'name': 'Frühere Fassungen',
        'description': 'Die gespeicherten Fassungen der Lesart einer Tabelle.',
        'input': {'type': 'object', 'properties': {'tabelle': ZUGRIFF}, 'required': ['tabelle']},
        'output': {
            'type': 'object',
            'properties': {
                'lesart': LESART,
                'vorschlag': {'type': 'boolean'},
                'fassungen': {
                    'type': 'array',
                    'maxItems': 8,
                    'items': {
                        'type': 'object',
                        'properties': {
                            'lesart': LESART,
                            'nummer': {'type': 'integer', 'minimum': 1},
                            'zeit': {'type': 'string', 'maxLength': 40},
                            'aktuell': {'type': 'boolean'},
                        },
                        'required': ['lesart', 'nummer', 'zeit', 'aktuell'],
                    },
                },
            },
            'required': ['lesart', 'vorschlag', 'fassungen'],
        },
        'run': fassungen,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'zeilen',
        'name': 'Tabellenzeilen lesen',
        'description': 'Liest Zeilen einer geöffneten Tabelle in Fenstern (Zellen gekürzt): eine Auswahl von '
        'Zeilenarten in einer Sortierung, vom Anfang, ab einem Anker vor oder zurück, um eine Zeile oder am '
        'Ende.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'auswahl': AUSWAHL,
                'ordnung': ORDNUNG,
                'anker': ANKER,
                'richtung': {'type': 'string', 'enum': list(tabellen.RICHTUNGEN)},
                'bei': {'type': 'integer', 'minimum': 1, 'maximum': 1_048_576},
                'ende': {'type': 'boolean'},
                'spalten': {'type': 'integer', 'minimum': 1, 'maximum': 256},
                'ganz': {
                    'type': 'array',
                    'description': 'Spalten, die die Seite ganz zeigt: ihre Texte kommen länger.',
                    'maxItems': 16,
                    'items': {'type': 'integer', 'minimum': 1, 'maximum': 256},
                },
            },
            'required': ['tabelle', 'auswahl', 'ordnung'],
        },
        'output': ZEILEN_AUSGABE,
        'run': zeilen,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'spalte',
        'name': 'Spalte zusammenfassen',
        'description': 'Fasst eine Spalte einer geöffneten Tabelle über alle Buchungen zusammen: Kennwerte, '
        'Häufigkeiten oder Verteilung und fehlende Werte.',
        'input': {
            'type': 'object',
            'properties': {'tabelle': ZUGRIFF, 'spalte': {'type': 'integer', 'minimum': 1, 'maximum': 256}},
            'required': ['tabelle', 'spalte'],
        },
        'output': SPALTE_AUSGABE,
        'run': spalte,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'summenzeilen',
        'name': 'Zeilen, die wie Summen aussehen',
        'description': 'Die Zeilen einer geöffneten Tabelle, nach denen MyAI wegen Summen fragt, je 10 ab '
        'Position ab; weiter ist die Position der nächsten oder 0.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'ab': {'type': 'integer', 'minimum': 1, 'maximum': 1_048_576},
            },
            'required': ['tabelle'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'zeilen': {
                    'type': 'array',
                    'maxItems': tabellen.SUMMENZEILEN,
                    'items': {
                        'type': 'object',
                        'properties': {
                            'nr': {'type': 'integer', 'minimum': 1},
                            'zeile': {'type': 'integer', 'minimum': 1},
                            'text': TEXT,
                        },
                        'required': ['nr', 'zeile', 'text'],
                    },
                },
                'weiter': {'type': 'integer', 'minimum': 0},
            },
            'required': ['zeilen', 'weiter'],
        },
        'run': summenzeilen,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'zelle',
        'name': 'Zelle ganz lesen',
        'description': 'Der ganze Text einer Zelle einer geöffneten Tabelle (Zeile ab 1, Spalte ab 0), lange '
        'Texte ab Zeichen ab in Teilen.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'nr': {'type': 'integer', 'minimum': 1, 'maximum': 1_048_576},
                'spalte': {'type': 'integer', 'minimum': 0, 'maximum': 255},
                'ab': {'type': 'integer', 'minimum': 0, 'maximum': 1_048_576},
            },
            'required': ['tabelle', 'nr', 'spalte'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'text': {'type': 'string', 'maxLength': 4096},
                'gekuerzt': {'type': 'boolean'},
                'ab': {'type': 'integer', 'minimum': 0},
                'laenge': {'type': 'integer', 'minimum': 0},
            },
            'required': ['text', 'gekuerzt', 'ab', 'laenge'],
        },
        'run': zelle,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'aktualisieren-vorschau',
        'name': 'Daten aktualisieren: Vorschau',
        'description': 'Was sich ändern würde, wenn eine neue Datei (neu) eine Tabelle (alt) ersetzt: '
        'Zeitraum, Summe, geänderte Bons, Fragen. Nichts wird gespeichert.',
        'input': {
            'type': 'object',
            'properties': {'alt': ZUGRIFF, 'neu': ZUGRIFF, 'zuordnung': ZUORDNUNG},
            'required': ['alt', 'neu'],
        },
        'output': VORSCHAU_MIT_ANSICHTEN,
        'run': aktualisieren_vorschau,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'vorschlag',
        'name': 'Auswertung vorschlagen',
        'description': 'Bis drei Auswertungen, die ohne Einrichten zu einer geöffneten Tabelle passen, und die '
        'Marken zum Eingrenzen.',
        'input': {'type': 'object', 'properties': {'tabelle': ZUGRIFF}, 'required': ['tabelle']},
        'output': VORSCHLAG_AUSGABE,
        'run': vorschlag,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'auswerten',
        'name': 'Tabelle auswerten',
        'description': 'Rechnet eine Auswahl einer geöffneten Tabelle aus: Gesamt, Gruppen, Zeile, Achse und '
        'Rechenweg; mit gruppe nur diese Gruppe und die Auswahl ihrer Buchungen.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'auswahl': AUSWAHL,
                'rechnung': RECHNUNG,
                'darstellung': DARSTELLUNG,
                'gruppe': {'type': 'array', 'maxItems': 2, 'items': {'type': 'string', 'maxLength': 120}},
            },
            'required': ['tabelle', 'auswahl'],
        },
        'output': AUSWERTEN_AUSGABE,
        'run': auswerten,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'export',
        'name': 'Herunterladen',
        'description': 'Die Antwort als Ergebnistabelle oder ihre Buchungen als Excel- oder CSV-Datei, als '
        'Vorgang mit Fortschritt; die Datei holt die Seite, wenn er fertig ist.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'auswahl': AUSWAHL,
                'rechnung': RECHNUNG,
                'darstellung': DARSTELLUNG,
                'format': {'type': 'string', 'enum': list(herunterladen.FORMATE)},
                'umfang': {'type': 'string', 'enum': list(herunterladen.UMFAENGE)},
                'view_id': ANSICHT_ID,
                'view_revision': FASSUNG,
            },
            'required': ['tabelle', 'auswahl', 'format', 'umfang'],
        },
        'output': VORGANG_AUSGABE,
        'run': export,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'aktualisierung',
        'name': 'Daten aktualisieren',
        'description': 'Übernehmen (nach der Vorschau): die neue Datei ersetzt die Tabelle, mit der übernommenen '
        'Lesart. Verwerfen: Abbrechen vor dem Übernehmen oder Rückgängig danach, die bisherige Tabelle gilt, die '
        'neue Datei geht aus dem Projekt.',
        'input': {
            'type': 'object',
            'properties': {
                'aktion': {'type': 'string', 'enum': list(AKTUALISIERUNG)},
                'alt': ZUGRIFF,
                'neu': ZUGRIFF,
                'erwartet': LESART,  # nur beim Übernehmen
                'lesart': LESART,  # nur beim Übernehmen
                'zuordnung': ZUORDNUNG,  # nur beim Übernehmen
                'ansichten': {'type': 'array', 'maxItems': 20, 'items': ANSICHT_ID},  # nur beim Übernehmen
                'zurueck': {  # nur beim Verwerfen
                    'type': 'array',
                    'maxItems': 20,
                    'items': {
                        'type': 'object',
                        'properties': {'view_id': ANSICHT_ID, 'erwartet': FASSUNG, 'ziel': FASSUNG},
                        'required': ['view_id', 'erwartet', 'ziel'],
                    },
                },
            },
            'required': ['aktion', 'alt', 'neu'],
        },
        'output': AKTUALISIERT_AUSGABE,
        'run': aktualisierung,
        'chat': False,
        'tables': 'change',
    },
    {
        'id': 'ansicht-behalten',
        'name': 'Auf die Pinnwand',
        'description': 'Legt eine Auswertung einer geöffneten Tabelle als Ansicht mit eigener Kachel auf die Pinnwand.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'schluessel': SCHLUESSEL,
                'auswahl': AUSWAHL,
                'rechnung': RECHNUNG,
                'darstellung': DARSTELLUNG,
                'titel': TITEL,
                'auftrag': AUFTRAG,
                'pin': {'type': 'boolean'},
            },
            'required': ['tabelle', 'auswahl', 'auftrag'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'view_id': ANSICHT_ID,
                'kachel': {'type': 'string', 'maxLength': 8},
                'revision': FASSUNG,
                'titel': TITEL,
                'meldung': TEXT,
            },
            'required': ['view_id', 'kachel', 'revision', 'titel', 'meldung'],
        },  # fmt: skip
        'run': ansicht_behalten,
        'chat': False,
        'tables': 'views',
    },
    {
        'id': 'ansicht-aendern',
        'name': 'Ansicht ändern',
        'description': 'Änderung behalten (mit Tabelle und neuer Wahl) oder umbenennen (nur Titel).',
        'input': {
            'type': 'object',
            'properties': {
                'view_id': ANSICHT_ID,
                'erwartet': FASSUNG,
                'tabelle': ZUGRIFF,
                'schluessel': SCHLUESSEL,
                'auswahl': AUSWAHL,
                'rechnung': RECHNUNG,
                'darstellung': DARSTELLUNG,
                'titel': TITEL,
            },
            'required': ['view_id', 'erwartet'],
        },
        'output': {
            'type': 'object',
            'properties': {'revision': FASSUNG, 'titel': TITEL, 'meldung': TEXT},
            'required': ['revision', 'titel', 'meldung'],
        },
        'run': ansicht_aendern,
        'chat': False,
        'tables': 'views',
    },
    {
        'id': 'ansicht-zurueck',
        'name': 'Ansicht zurücknehmen',
        'description': 'Rückgängig: wieder die Fassung ziel; ohne ziel ist die Ansicht mit ihrer Kachel weg.',
        'input': {
            'type': 'object',
            'properties': {
                'view_id': ANSICHT_ID,
                'erwartet': FASSUNG,
                'ziel': {'type': 'string', 'maxLength': 64},
            },
            'required': ['view_id', 'erwartet', 'ziel'],
        },  # fmt: skip
        'output': MELDUNG_AUSGABE,
        'run': ansicht_zurueck,
        'chat': False,
        'tables': 'views',
    },
    {
        'id': 'ansicht',
        'name': 'Ansicht zeigen',
        'description': 'Behaltene Ansicht einer Tabelle (Chat: kurz=true).',
        'input': {
            'type': 'object',
            'properties': {
                'view_id': {'type': 'string', 'minLength': 32, 'maxLength': 32},
                'kachel': {'type': 'string', 'minLength': 8, 'maxLength': 8},
                'revision': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                'kurz': {'type': 'boolean'},
            },
        },
        'output': ANSICHT_AUSGABE,
        'run': ansicht,
        'tables': 'read',
    },
    {
        'id': 'ansichten',
        'name': 'Ansichten auflisten',
        'description': 'Behaltene Ansichten; suche findet Titel, Datei und Zahl.',
        'input': {
            'type': 'object',
            'properties': {
                'suche': {'type': 'string', 'maxLength': 120},
                'seite': {'type': 'integer', 'minimum': 0, 'maximum': 3},
            },
        },
        'output': {
            'type': 'object',
            'properties': {
                'hinweis': {'type': 'string', 'maxLength': 400},
                'ansichten': {
                    'type': 'array',
                    'maxItems': ansichten.SEITE,
                    'items': {
                        'type': 'object',
                        'properties': {
                            'art': {'type': 'string', 'maxLength': 20},
                            'view_id': ANSICHT_ID,
                            'kachel': {'type': 'string', 'maxLength': 20},
                            'current': FASSUNG,
                            'titel': TITEL,
                            'datei': {'type': 'string', 'maxLength': 255},
                            'zahl': {'type': 'string', 'maxLength': 60},
                            'vorher': {'type': 'string', 'maxLength': 60},
                            'marken': TEXT,
                            'stand': {'type': 'string', 'maxLength': 40},
                            'auf_pinnwand': {'type': 'boolean'},
                            'frage': {
                                'type': 'string',
                                'maxLength': 120,
                            },  # eine Zeile einer Erweiterung: was man im Chat dazu fragt
                        },
                        'required': [
                            'kachel',
                            'titel',
                            'datei',
                            'zahl',
                            'marken',
                            'stand',
                            'auf_pinnwand',
                        ],
                    },
                },
                'gesamt': {'type': 'integer', 'minimum': 0},
                'alle': {'type': 'integer', 'minimum': 0},
            },
            'required': ['hinweis', 'ansichten', 'gesamt', 'alle'],
        },  # fmt: skip
        'run': ansichten_liste,
        'tables': 'read',
    },
    {
        'id': 'ansicht-verwalten',
        'name': 'Ansicht verwalten',
        'description': 'Eine behaltene Ansicht auf die Pinnwand legen (anheften), herunternehmen (abnehmen; '
        'sie bleibt), nach abnehmen an die alte Stelle zurücklegen (zurueck) oder auf allen Geräten löschen '
        '(loeschen, mit erwartet).',
        'input': {
            'type': 'object',
            'properties': {
                'view_id': ANSICHT_ID,
                'aktion': {'type': 'string', 'enum': ['anheften', 'abnehmen', 'zurueck', 'loeschen']},
                'erwartet': FASSUNG,
            },
            'required': ['view_id', 'aktion'],
        },
        'output': MELDUNG_AUSGABE,
        'run': ansicht_verwalten,
        'chat': False,
        'tables': 'views',
    },
    {
        'id': 'ansicht-nachziehen',
        'name': 'Ansicht auf die neuen Daten bringen',
        'description': 'Eine beim Aktualisieren stehen gebliebene Ansicht rechnet mit der neuen Datei.',
        'input': {
            'type': 'object',
            'properties': {'view_id': ANSICHT_ID, 'erwartet': FASSUNG},
            'required': ['view_id', 'erwartet'],
        },
        'output': {
            'type': 'object',
            'properties': {'revision': FASSUNG, 'vorher': FASSUNG, 'meldung': TEXT},
            'required': ['revision', 'vorher', 'meldung'],
        },
        'run': ansicht_nachziehen,
        'chat': False,
        'tables': 'views',
    },
    {
        'id': 'aktualisieren-aus-ordner',
        'name': 'Geänderte Datei übernehmen',
        'description': 'Die Datei im MyAI-Ordner wurde außerhalb von MyAI geändert: ihr Inhalt wird eine '
        'neue Datei des Projekts, danach zeigt „Daten aktualisieren“ die Vorschau.',
        'input': {'type': 'object', 'properties': {'tabelle': ZUGRIFF}, 'required': ['tabelle']},
        'output': {
            'type': 'object',
            'properties': {
                'upload': {'type': 'string', 'maxLength': 80},
                'name': {'type': 'string', 'maxLength': 255},
            },
            'required': ['upload', 'name'],
        },
        'run': aktualisieren_aus_ordner,
        'chat': False,
        'tables': 'change',
    },
    {
        'id': 'datei-zuordnen',
        'name': 'Datei zuordnen',
        'description': 'Eine große Datei des Projekts fehlt hier: sucht im MyAI-Ordner nach genau demselben '
        'Inhalt; mit „pfad“ gilt die gefundene Datei wieder als diese Datei.',
        'input': {
            'type': 'object',
            'properties': {
                'datei': {'type': 'string', 'maxLength': 80},
                'pfad': {'type': 'string', 'minLength': 1, 'maxLength': 1024},
            },
            'required': ['datei'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'gefunden': {'type': 'string', 'maxLength': 1024},
                'upload': {'type': 'string', 'maxLength': 80},
                'name': {'type': 'string', 'maxLength': 255},
            },
        },
        'run': datei_zuordnen,
        'chat': False,
        'tables': 'change',
    },
    {
        'id': 'datei-stand',
        'name': 'Zustand einer Datei',
        'description': 'Wie es um eine Tabellen-Datei des Projekts auf diesem Gerät steht, wie unter „Dateien“.',
        'input': {
            'type': 'object',
            'properties': {'datei': {'type': 'string', 'maxLength': 80}},
            'required': ['datei'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'zustand': {'type': 'string', 'maxLength': 20},
                'satz': {'type': 'string', 'maxLength': 200},
            },
            'required': ['zustand', 'satz'],
        },
        'run': datei_stand,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'marke',
        'name': 'Marke lesen',
        'description': 'Liest eine getippte Eingrenzung („8 bis 12“, „ab 5,00“) für eine Spalte als Filter.',
        'input': {
            'type': 'object',
            'properties': {
                'tabelle': ZUGRIFF,
                'col': SPALTE_NR,
                'teil': {'type': 'string', 'enum': list(tabellen.TEILE)},
                'eingabe': {'type': 'string', 'maxLength': 80},
            },
            'required': ['tabelle', 'col', 'teil', 'eingabe'],
        },
        'output': {
            'type': 'object',
            'properties': {'filter': FILTER, 'text': KURZTEXT, 'satz': TEXT},
        },
        'run': marke,
        'chat': False,
        'tables': 'read',
    },
    {
        'id': 'tabelle-auswerten',
        'name': 'Tabelle auswerten',
        'description': 'Zahlen aus einer geöffneten Tabelle wie auf der Seite (marken: „vor 12 Uhr“, „Mo–Fr“). '
        'Ohne Zelltext.',
        'input': {
            'type': 'object',
            'properties': {
                'datei': {'type': 'string', 'maxLength': 255},
                'blatt': {'type': 'string', 'maxLength': 255},
                'auswertung': {'type': 'string', 'enum': list(auswertung.AUSWERTUNGEN)},
                'marken': {'type': 'array', 'maxItems': 6, 'items': {'type': 'string', 'maxLength': 40}},
                'gruppe': {'type': 'string', 'maxLength': 60},
                'je': {'type': 'string', 'enum': list(auswertung.JE)},
            },
            'required': ['datei', 'auswertung'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'hinweis': TEXT,
                'datei': {'type': 'string', 'maxLength': 120},
                'blatt': {'type': 'string', 'maxLength': 120},
                'titel': TEXT,
                'gesamt': TEXT,
                'zeile': {'type': 'string', 'maxLength': 400},
                'marken': CHAT_MARKEN,
                'gruppen': CHAT_GRUPPEN,
                'rechenweg': CHAT_RECHENWEG,
                'weitere_gruppen': ZAHL,
                'nicht_verstanden': {
                    'type': 'array',
                    'maxItems': 7,
                    'items': {'type': 'string', 'maxLength': 60},
                },
                # Nur für den Knopf unter der Antwort; das Modell sieht es nicht (Vertrag 2, ``seite``).
                'seite': {
                    'type': 'object',
                    'properties': {
                        'knopf': {'type': 'string', 'maxLength': 40},
                        'zustand': {
                            'type': 'object',
                            'properties': {
                                'quelle': QUELLE,
                                'blatt_id': BLATT_ID,
                                'name': {'type': 'string', 'maxLength': 255},
                                'schluessel': {'type': 'string', 'enum': list(auswertung.AUSWERTUNGEN)},
                                'auswahl': AUSWAHL,
                                'rechnung': RECHNUNG,
                                'darstellung': DARSTELLUNG,
                            },
                            'required': [
                                'quelle',
                                'blatt_id',
                                'name',
                                'schluessel',
                                'auswahl',
                                'rechnung',
                                'darstellung',
                            ],
                        },
                    },
                    'required': ['knopf', 'zustand'],
                },
            },
            'required': ['hinweis', 'gruppen', 'rechenweg'],
        },
        'run': tabelle_auswerten,
        'tables': 'read',
    },
    {
        'id': 'auf-pinnwand',
        'name': 'Auf die Pinnwand',
        'description': 'Legt eine Auswertung als Kachel auf die Pinnwand (Angaben wie tabelle-auswerten; '
        'titel nur auf Wunsch).',
        'input': {
            'type': 'object',
            'properties': {
                'datei': {'type': 'string', 'maxLength': 255},
                'blatt': {'type': 'string', 'maxLength': 255},
                'auswertung': {'type': 'string', 'enum': list(auswertung.AUSWERTUNGEN)},
                'marken': {'type': 'array', 'maxItems': 6, 'items': {'type': 'string', 'maxLength': 40}},
                'je': {'type': 'string', 'enum': list(auswertung.JE)},
                'titel': TITEL,
            },
            'required': ['datei', 'auswertung'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'hinweis': TEXT,
                'meldung': TEXT,
                'titel': TITEL,
                'datei': {'type': 'string', 'maxLength': 120},
                'nicht_verstanden': {
                    'type': 'array',
                    'maxItems': 6,
                    'items': {'type': 'string', 'maxLength': 40},
                },
            },
            'required': ['hinweis'],
        },  # fmt: skip
        'run': auf_pinnwand,
        'undo': True,
        'tables': 'views',
    },
    {
        'id': 'rechnen',
        'name': 'Rechnen',
        'description': 'Rechnet exakt. Reihenfolge in zahlen: differenz a, b; anteil Teil, Ganzes; veraenderung alt, neu.',
        'input': {
            'type': 'object',
            'properties': {
                'art': {
                    'type': 'string',
                    'enum': [
                        'anzahl',
                        'summe',
                        'mittel',
                        'differenz',
                        'anteil',
                        'verhaeltnis',
                        'veraenderung',
                    ],
                },
                'zahlen': {'type': 'array', 'maxItems': 200, 'items': CHAT_ZAHL},
                'nenner': {'type': 'array', 'maxItems': 200, 'items': CHAT_ZAHL},
                'einheit': {'type': 'string', 'enum': ['', 'EUR', '%']},
                'posten': {
                    'type': 'array',
                    'maxItems': 50,
                    'items': {
                        'type': 'object',
                        'properties': {'name': {'type': 'string', 'maxLength': 80}, 'betrag': CHAT_ZAHL},
                        'required': ['name', 'betrag'],
                    },
                },
                'unvollstaendig': {'type': 'string', 'maxLength': 120},
            },
            'required': ['art'],
        },
        'output': {
            'type': 'object',
            'properties': {
                'art': {'type': 'string', 'maxLength': 20},
                'ergebnis': TEXT,
                'rechenweg': {'type': 'string', 'maxLength': 600},
                'wert': BRUCH,
                'einheit': {'type': 'string', 'maxLength': 16},
                'stellen': {'type': 'integer', 'minimum': 0, 'maximum': 30},
                'hinweis': TEXT,
            },
            'required': ['art', 'ergebnis', 'rechenweg'],
        },
        'run': rechnen,
    },
    {
        'id': 'tabelle-stand',
        'name': 'Tabellen im Projekt',
        'description': 'Wie MyAI die Tabellen las.',
        'input': {'type': 'object'},
        'output': STAND_AUSGABE,
        'run': tabelle_stand,
        'tables': 'read',
    },
]

BEFEHLE = {eintrag['id']: Befehl(**eintrag) for eintrag in _LISTE}


def _ersetzt(wert, neu):
    """``wert`` with the shared parts of ``neu`` ({id of the old part: the new one}) put in their places."""
    if id(wert) in neu:
        return neu[id(wert)]
    if isinstance(wert, dict):
        return {key: _ersetzt(inner, neu) for key, inner in wert.items()}
    if isinstance(wert, list):
        return [_ersetzt(inner, neu) for inner in wert]
    return wert


_gemerkt = {}  # (Rollen, Rechenarten) -> die geprüften Befehle dazu


def alle():
    """Die Befehle, wie sie jetzt gelten, geprüft wie die eines Pakets (``schema.checked``): die Rollen und Rechenarten
    schließen ein, was Erweiterungen mitbringen (``deutung.ergaenzen``)."""
    from myai.tables import rechnen

    rollen = list(deutung.rollen_namen())
    arten, felder = list(rechnen.arten()), rechnen.felder()
    merke = (tuple(rollen), tuple(arten), tuple(felder))
    if merke in _gemerkt:
        return _gemerkt[merke]
    neu = {
        id(ROLLE): {**ROLLE, 'enum': rollen},
        id(ZUORDNUNG): {**ZUORDNUNG, 'properties': {rolle: {'type': 'integer', 'minimum': 0, 'maximum': 256}
                                                    for rolle in rollen}},
    }  # fmt: skip
    gefunden = {key: replace(eins, input=_ersetzt(eins.input, neu), output=_ersetzt(eins.output, neu))
                for key, eins in BEFEHLE.items()}  # fmt: skip
    eingabe = deepcopy(gefunden['rechnen'].input)
    eingabe['properties']['art']['enum'] = arten
    eingabe['properties'] = felder | eingabe['properties']  # die Angaben von MyAI gelten vor denen der Erweiterungen
    gefunden['rechnen'] = replace(gefunden['rechnen'], input=eingabe)
    geprueft = {key: replace(eins, input=schema.checked(eins.input), output=schema.checked(eins.output))
                for key, eins in gefunden.items()}  # fmt: skip
    _gemerkt.clear()
    _gemerkt[merke] = geprueft
    return geprueft
