"""Shared test setup.

U5 B: MyAI asks before the first change of a kind (myai.permission_ask). Tests of
other features run like a profile whose person already allowed those changes;
tests of the question itself carry the marker ``ask_first``.

Without a search service the model gets no web search. Tests run like a profile that has one; tests of the
profile without carry the marker ``no_search``.

No test opens a window on the screen of the person at this PC, nor does a MyAI that a test starts as its own
process: it inherits this environment.
"""

import os
import sys

import pytest

for _name in ('DISPLAY', 'WAYLAND_DISPLAY', 'BROWSER'):
    os.environ.pop(_name, None)
os.environ['MYAI_OPEN_IN_BROWSER'] = '1'  # Windows and macOS have no DISPLAY to take away.


def pytest_configure(config):
    config.addinivalue_line('markers', 'ask_first: rights start as „noch nicht gefragt“ (U5 B)')
    config.addinivalue_line('markers', 'no_search: whether a search service is set up is really looked up')


@pytest.fixture(autouse=True)
def _rights_already_answered(request, monkeypatch):
    # Only where the test module already set up MyAI's synthetic environment;
    # importing the app earlier would bind it to the wrong data directory.
    if request.node.get_closest_marker('ask_first') or 'myai.base.database' not in sys.modules:
        return
    from myai import permission_ask

    monkeypatch.setattr(permission_ask, 'state', lambda owner, area: True)


@pytest.fixture(autouse=True)
def _search_already_set_up(request, monkeypatch):
    if request.node.get_closest_marker('no_search') or 'myai.base.database' not in sys.modules:
        return
    from myai import specialists

    monkeypatch.setattr(specialists, 'can_search', lambda owner: True)


@pytest.fixture(autouse=True)
def _no_reading_from_add_ons():
    """What an add-on adds to how tables are read (``myai.tables.befehle.deutung.ergaenzen``) is global; each test starts
    and ends with MyAI's own plan."""
    yield
    if 'myai.tables.befehle.deutung' in sys.modules:
        deutung = sys.modules['myai.tables.befehle.deutung']
        for kennung in list(deutung._ergaenzungen):
            deutung.entfernen(kennung)


@pytest.fixture(autouse=True)
def _no_services_from_add_ons():
    """Registered data services are global; each test ends with MyAI's empty service list."""
    yield
    if 'myai.data_services' in sys.modules:
        data_services = sys.modules['myai.data_services']
        for service_id in list(data_services.SERVICES):
            data_services.unregister(service_id)
