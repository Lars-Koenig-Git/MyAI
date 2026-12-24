"""Load and validate the facts shown for every AI provider and search service.

One data file (``app/service_info.json``) holds, per service: group, cost, open source, what it
delivers, privacy, links and the date the pages were last read. Whatever the official pages do not
state clearly reads "Keine klare Angabe"; nothing is guessed. The file holds no user data.
"""

from __future__ import annotations

import copy
import datetime
import json
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(__file__).resolve().parent / "app" / "service_info.json"

COST_KINDS = ("kostenlos", "kostenlos_bis", "kostenlos_teils", "verbrauch", "abo", "keine_angabe")
PRIVACY_LEVELS = ("geraet", "kein_training", "training", "haengt_ab", "unklar")
DEPENDS_ON = ("modell", "tarif", "server")
OPT_OUT = ("ja", "nicht_noetig", "keine_angabe")
OPEN_VALUES = ("ja", "keine_angabe")
OPEN_MODEL_VALUES = ("ja", "teils", "keine_angabe")


class ServiceInfoError(ValueError):
    """Raised when the service facts violate their contract."""


def _text(value: Any, field: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ServiceInfoError(f"{field} must be a non-empty string")
    return value


def _https(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.startswith("https://"):
        raise ServiceInfoError(f"{field} must be an https address")
    return value


def _choice(value: Any, field: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ServiceInfoError(f"{field} must be one of {list(allowed)}")
    return value


def _validate_service(service: Any, groups: set[str]) -> str:
    if not isinstance(service, dict):
        raise ServiceInfoError("every service must be an object")
    sid = _text(service.get("id"), "service id")
    where = f"service {sid}"
    if service.get("gruppe") not in groups:
        raise ServiceInfoError(f"{where}: unknown group")
    _text(service.get("liefert"), f"{where}.liefert")

    costs = service.get("kosten")
    if not isinstance(costs, list) or not costs:
        raise ServiceInfoError(f"{where}.kosten must be a non-empty array")
    for cost in costs:
        kind = _choice(cost.get("art") if isinstance(cost, dict) else None, f"{where}.kosten.art", COST_KINDS)
        detail = cost.get("detail")
        if kind != "keine_angabe":
            _text(detail, f"{where}.kosten.{kind}.detail")
        else:
            _text(detail, f"{where}.kosten.detail", empty=True)

    for key, values in (("open_source", OPEN_VALUES), ("offene_modelle", OPEN_MODEL_VALUES)):
        entry = service.get(key)
        if not isinstance(entry, dict):
            raise ServiceInfoError(f"{where}.{key} must be an object")
        _choice(entry.get("wert"), f"{where}.{key}.wert", values)
        _text(entry.get("zusatz"), f"{where}.{key}.zusatz", empty=True)
        if entry["wert"] != "keine_angabe" and key == "offene_modelle":
            _text(entry.get("zusatz"), f"{where}.{key}.zusatz")

    privacy = service.get("datenschutz")
    if not isinstance(privacy, dict):
        raise ServiceInfoError(f"{where}.datenschutz must be an object")
    level = _choice(privacy.get("stufe"), f"{where}.datenschutz.stufe", PRIVACY_LEVELS)
    if level == "haengt_ab":
        _choice(privacy.get("haengt_ab_von"), f"{where}.datenschutz.haengt_ab_von", DEPENDS_ON)
    elif "haengt_ab_von" in privacy:
        raise ServiceInfoError(f"{where}: haengt_ab_von only belongs to the level haengt_ab")
    for field in ("training", "gesendet", "speicherdauer", "land"):
        _text(privacy.get(field), f"{where}.datenschutz.{field}")
    off = privacy.get("abschalten")
    if not isinstance(off, dict):
        raise ServiceInfoError(f"{where}.datenschutz.abschalten must be an object")
    possible = _choice(off.get("moeglich"), f"{where}.datenschutz.abschalten.moeglich", OPT_OUT)
    _text(off.get("wo"), f"{where}.datenschutz.abschalten.wo", empty=possible == "keine_angabe")

    own = service.get("eigener_betrieb", False)
    if not isinstance(own, bool):
        raise ServiceInfoError(f"{where}.eigener_betrieb must be true or false")
    links = service.get("links")
    if not isinstance(links, dict):
        raise ServiceInfoError(f"{where}.links must be an object")
    for name, address in links.items():
        _choice(name, f"{where}.links", ("datenschutz", "preise", "bedingungen"))
        _https(address, f"{where}.links.{name}")
    sources = service.get("quellen")
    if not isinstance(sources, list):
        raise ServiceInfoError(f"{where}.quellen must be an array")
    for address in sources:
        _https(address, f"{where}.quellen")
    if not own:
        # A service run by someone else needs its official pages and at least one page it was read from.
        if not links.get("datenschutz") or not links.get("preise"):
            raise ServiceInfoError(f"{where}: links need datenschutz and preise")
        if not sources:
            raise ServiceInfoError(f"{where}: quellen must not be empty")
    try:
        datetime.date.fromisoformat(_text(service.get("geprueft"), f"{where}.geprueft"))
    except ValueError as exc:
        raise ServiceInfoError(f"{where}.geprueft must be an ISO date") from exc
    return sid


def _validate(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ServiceInfoError("schema_version must be 1")
    areas = raw.get("bereiche")
    if not isinstance(areas, list) or not areas:
        raise ServiceInfoError("bereiche must be a non-empty array")
    groups: set[str] = set()
    for area in areas:
        _text(area.get("id"), "bereich id")
        _text(area.get("titel"), "bereich titel")
        _text(area.get("satz"), "bereich satz")
        for group in area.get("gruppen") or []:
            gid = _text(group.get("id"), "gruppe id")
            if gid in groups:
                raise ServiceInfoError("duplicate group id")
            groups.add(gid)
            _text(group.get("titel"), "gruppe titel", empty=True)
            _text(group.get("satz"), "gruppe satz", empty=True)
    services = raw.get("dienste")
    if not isinstance(services, list) or not services:
        raise ServiceInfoError("dienste must be a non-empty array")
    ids = [_validate_service(service, groups) for service in services]
    if len(ids) != len(set(ids)):
        raise ServiceInfoError("dienste contains duplicate ids")
    for service in services:
        if "konto_von" in service and service["konto_von"] not in ids:
            raise ServiceInfoError("konto_von names an unknown service")
    return raw


def load_service_info(path: Path | None = None) -> dict[str, Any]:
    """Return a validated copy of the service facts."""

    try:
        raw = json.loads((path or DEFAULT_PATH).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ServiceInfoError(f"cannot load MyAI service info: {exc}") from exc
    return copy.deepcopy(_validate(raw))
