"""Was eine Erweiterung zum Lesen und Rechnen von Tabellen beisteuern darf (``deutung.ergaenzen``, ``rechnen.ergaenzen``):
eigene Formate und Regeln gelten, bis sie entfernt werden, und die Angaben des Kerns kann sie nicht überschreiben. Der
Beitrag hier ist erfunden; das echte Beispiel-Paket prüft ``test_beispiel_lesen.py``. Nur erfundene Daten."""

import pytest
import table_formats
from test_table_formats import lesen  # noqa: F401
from test_table_reading import META  # noqa: F401

from myai.tables import reading, rechnen
from myai.tables.befehle import deutung

BEISPIEL = 'Beispielexport, Pakete'
ZUSATZ = {
    'formats': [{'name': BEISPIEL, 'words': ['sorte', 'gewicht', 'farbe'], 'pins': {'betrag': 'gewicht'}}],
    'summierbar': [{'woerter': ('rabattquote',), 'ganz': True, 'grund': 'Eine Quote lässt sich nicht zusammenzählen.'}],
    'rechnen': {
        'fracht': {
            'braucht': 'Gewicht (zahlen), preis',
            'run': lambda **_: None,
            'felder': {'preis': {'type': 'number'}},
        }
    },
}


@pytest.fixture
def beitrag():
    deutung.ergaenzen('beispiel', ZUSATZ)
    with deutung.in_bereich('beispiel'):
        try:
            yield ZUSATZ
        finally:
            deutung.entfernen('beispiel')


def _datei():
    zeilen = ''.join(f'Sorte{tag};{tag * 10};rot\n' for tag in range(1, 6))
    return table_formats.Sample('x', 'x.csv', 'csv', ('Sorte;Gewicht;Farbe\n' + zeilen).encode('utf-8'), {})


def test_a_format_an_add_on_brings_is_read_by_name_only_inside_its_own_projects(lesen):  # noqa: F811
    assert lesen(_datei()).body['format'] != BEISPIEL
    deutung.ergaenzen('beispiel', ZUSATZ)
    try:
        # Outside the add-on's own projects, the core reading plan is unchanged.
        assert lesen(_datei()).body['format'] != BEISPIEL
        assert BEISPIEL not in [eins['name'] for eins in deutung.plan()['formats']]
        with deutung.in_bereich('anderes'):
            assert lesen(_datei()).body['format'] != BEISPIEL
        with deutung.in_bereich('beispiel'):
            assert lesen(_datei()).body['format'] == BEISPIEL
    finally:
        deutung.entfernen('beispiel')
    with deutung.in_bereich('beispiel'):
        assert lesen(_datei()).body['format'] != BEISPIEL
        assert BEISPIEL not in [eins['name'] for eins in deutung.plan()['formats']]


def test_a_rule_of_an_add_on_about_columns_that_are_never_added_up_applies_only_in_its_projects():
    assert rechnen.summierbar('Rabattquote')
    deutung.ergaenzen('beispiel', ZUSATZ)
    try:
        assert rechnen.summierbar('Rabattquote')
        assert rechnen.summe(100, '', 0, name='Rabattquote')['wert'] == [100, 1]
        with deutung.in_bereich('beispiel'):
            assert not rechnen.summierbar('Rabattquote')
            assert rechnen.summe(100, '', 0, name='Rabattquote')['wert'] is None
            assert rechnen.summierbar('Gewicht')
    finally:
        deutung.entfernen('beispiel')
    with deutung.in_bereich('beispiel'):
        assert rechnen.summierbar('Rabattquote')


def test_a_way_to_calculate_an_add_on_brings_has_its_own_numbers_only_inside_its_projects(beitrag):
    assert rechnen.art_von('fracht')['braucht'].startswith('Gewicht')
    assert rechnen.felder() == {'preis': {'type': 'number'}}
    with deutung.in_bereich(None):
        assert rechnen.art_von('fracht') is None and rechnen.felder() == {}
        assert 'fracht' not in rechnen.arten()
    deutung.entfernen('beispiel')
    assert rechnen.art_von('fracht') is None and rechnen.felder() == {}


@pytest.mark.parametrize('name', ['art', 'zahlen', 'nenner', 'einheit', 'posten', 'unvollstaendig'])
def test_an_add_on_cannot_take_a_number_by_a_name_the_core_already_takes(name):
    zusatz = {'rechnen': {'fracht': {'braucht': 'x', 'run': lambda **_: None, 'felder': {name: {'type': 'number'}}}}}
    with pytest.raises(ValueError):
        deutung.ergaenzen('beispiel', zusatz)
    assert rechnen.art_von('fracht') is None


def test_an_add_on_cannot_replace_a_way_of_the_core():
    zusatz = {'rechnen': {'summe': {'braucht': 'x', 'run': lambda **_: None}}}
    with pytest.raises(ValueError):
        deutung.ergaenzen('beispiel', zusatz)


@pytest.mark.parametrize(
    'zusatz',
    [
        {'unbekannt': []},
        {'formats': [{'name': 'Leer', 'words': [], 'pins': {}}]},
        {'summierbar': [{'woerter': ('Quote',), 'ganz': True, 'grund': 'x'}]},
        {'rechnen': {'x': {'braucht': 'y', 'run': 'kein Aufruf'}}},
    ],
)
def test_a_contribution_that_does_not_fit_is_refused_and_changes_nothing(zusatz):
    before = deutung.plan()
    with pytest.raises(ValueError):
        deutung.ergaenzen('beispiel', zusatz)
    assert deutung.plan() == before and 'beispiel' not in deutung.beitraege()


def test_a_format_of_free_terms_names_its_first_heading_and_the_shape_of_the_others_and_nothing_else():
    """Ein Export mit freien Begriffen (Suchtrends) hat keine festen Kopfwörter: ``terms`` nennt die erste Überschrift und die
    Form der übrigen; ``words`` bleibt dann leer. Alles andere weist ``checked_plan`` ab."""
    gut = {'name': 'Beispieltrends', 'words': [], 'pins': {}, 'terms': {'first': ['woche'], 'like': r'.+'}}
    plan = deutung.plan()
    reading.checked_plan({**plan, 'formats': [*plan['formats'], gut]})
    for falsch in (
        {'first': [], 'like': r'.+'},
        {'first': ['Woche'], 'like': r'.+'},  # Groß/klein: die Wörter stehen klein da
        {'first': ['woche'], 'like': '('},  # kein Muster
        {'first': ['woche']},
        {'first': ['woche'], 'like': r'.+', 'mehr': 1},
    ):
        with pytest.raises(ValueError):
            reading.checked_plan({**plan, 'formats': [{**gut, 'terms': falsch}]})
    with pytest.raises(ValueError):  # Wörter und Muster zugleich
        reading.checked_plan({**plan, 'formats': [{**gut, 'words': ['woche']}]})
    with pytest.raises(ValueError):
        deutung.ergaenzen('beispiel', {'formats': [{**gut, 'terms': {'first': ['Woche'], 'like': r'.+'}}]})
