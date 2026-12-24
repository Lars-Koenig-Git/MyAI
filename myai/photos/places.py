"""Offline place names for photo locations (GeoNames, CC BY 4.0; licenses/geonames).

The nearest place with at least 15 000 inhabitants within MAX_KM; its country stands in for the
country of the photo (near a border it can be the neighbour). Nothing leaves the computer.
"""

import math
from pathlib import Path
import threading
import unicodedata

TABLE = Path(__file__).with_name('places.tsv')
MAX_KM = 60
_lock = threading.Lock()
_table = None


def _load():
    global _table
    with _lock:
        if _table is None:
            import numpy as np

            countries, lats, lngs, names, codes = {}, [], [], [], []
            for line in TABLE.read_text(encoding='utf-8').splitlines():
                parts = line.split('\t')
                if parts[0] == 'C' and len(parts) == 3:
                    countries[parts[1]] = parts[2]
                elif parts[0] == 'P' and len(parts) == 5:
                    lats.append(float(parts[1]))
                    lngs.append(float(parts[2]))
                    names.append(parts[3])
                    codes.append(parts[4])
            _table = (np.radians(lats), np.radians(lngs), names, codes, countries)
        return _table


def country_name(code):
    return _load()[4].get(code or '', code or '')


def nearest(lat, lng):
    """(place, country code) or (None, None) when no place is within MAX_KM."""
    if lat is None or lng is None:
        return None, None
    import numpy as np

    lats, lngs, names, codes, _ = _load()
    phi, lam = math.radians(lat), math.radians(lng)
    # Equirectangular distance is exact enough at these distances.
    x = (lngs - lam) * np.cos((lats + phi) / 2)
    y = lats - phi
    index = int(np.argmin(x * x + y * y))
    distance = math.sqrt(float(x[index] ** 2 + y[index] ** 2)) * 6371
    if distance > MAX_KM:
        return None, None
    return names[index], codes[index]


def _plain(name):
    """Der Name zum Vergleichen: klein, ohne Akzente, ``ä``/``ö``/``ü`` wie ``ae``/``oe``/``ue``, ``ß`` wie ``ss``."""
    low = unicodedata.normalize('NFC', str(name or '')).casefold().replace('ß', 'ss')
    low = low.translate(str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue'}))
    stripped = ''.join(c for c in unicodedata.normalize('NFKD', low) if not unicodedata.category(c).startswith('M'))
    return ' '.join(stripped.replace('-', ' ').split())


def find(name, country):
    """``(Breite, Länge)`` des ersten Ortes dieses Namens im Land (Kürzel ``de``, ``at``, ``ch``), oder None. Die Liste kennt Orte ab 15 000
    Einwohnern; was darunter liegt, muss die Person durch die nächste größere Stadt ersetzen."""
    wanted, code = _plain(name), str(country or '').upper()
    if not wanted:
        return None
    lats, lngs, names, codes, _ = _load()
    for index, found in enumerate(names):
        if codes[index] == code and _plain(found) == wanted:
            return round(math.degrees(float(lats[index])), 4), round(math.degrees(float(lngs[index])), 4)
    return None
