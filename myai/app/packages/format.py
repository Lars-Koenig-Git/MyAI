"""Reiner In-Memory-Prüfer für signierte MyAI-Pakete und die Liste der Erweiterungen (Format 1).

Prüft Größe, Ed25519-Signatur, strenges UTF-8-JSON-Manifest, Versionsgrenzen,
Paketkennung, lesbare Namen sowie sichere, kollisionsfreie relative Dateipfade
ohne Dateisystem-, Netz- oder Codeausführungs-E/A.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Any, Mapping
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_PACKAGE_BYTES = 12 * 1024 * 1024
_SIGNATURE_BYTES = 64
_PUBLIC_KEY_BYTES = 32
_SUPPORTED_FORMAT = 1
_MAX_NAME_LENGTH = 120
_MAX_PATH_LENGTH = 1024
_MAX_SEGMENT_BYTES = 255

PACKAGE_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,47}", re.ASCII)
_EXPECTED_KEYS = frozenset({"format", "id", "name", "version", "min_app", "max_app", "files"})
_OPTIONAL_KEYS = frozenset({"art", "braucht"})
PACKAGE_ARTS = frozenset({"erweiterung", "dienst"})
MAX_NEEDS = 8
_WINDOWS_FORBIDDEN_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
# Unsichtbare Formatzeichen (z. B. Bidi-Overrides), Steuerzeichen, Surrogate und Zeilentrenner verhindern
# irreführende Namen oder Pfadverwirrung.
_REFUSED_UNICODE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


class PackageError(ValueError):
    """Paketdaten oder Metadaten sind ungültig, beschädigt oder nicht kompatibel."""


class IncompatiblePackage(PackageError):
    """Only the signed version number is available for a replacement decision."""

    def __init__(self, message, version):
        super().__init__(message)
        self.version = version


@dataclass(frozen=True, slots=True)
class VerifiedPackage:
    """Geprüfter Paketinhalt nach erfolgreicher Signatur- und Formatprüfung."""

    id: str
    version: int
    name: str
    files: Mapping[str, bytes]
    art: str = "erweiterung"
    braucht: tuple[str, ...] = ()


def _load_public_key(public_key: bytes) -> Ed25519PublicKey:
    if not isinstance(public_key, bytes) or len(public_key) != _PUBLIC_KEY_BYTES:
        raise PackageError("Prüfschlüssel ist ungültig.")
    try:
        return Ed25519PublicKey.from_public_bytes(public_key)
    except ValueError as exc:
        raise PackageError("Prüfschlüssel ist ungültig.") from exc


def _require_positive_int(value: Any, message: str) -> int:
    if type(value) is not int or not 0 < value <= 2**53 - 1:
        raise PackageError(message)
    return value


def _validate_package_id(value: Any, message: str) -> str:
    if not isinstance(value, str) or not PACKAGE_ID_RE.fullmatch(value):
        raise PackageError(message)
    return value


def _validate_name(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_NAME_LENGTH:
        raise PackageError("Paketname ist ungültig.")
    if value != value.strip():
        raise PackageError("Paketname ist ungültig.")
    for char in value:
        category = unicodedata.category(char)
        if category in _REFUSED_UNICODE_CATEGORIES or (category == "Zs" and char != " "):
            raise PackageError("Paketname enthält unzulässige Zeichen.")
    if not any(char.isalnum() for char in value):
        raise PackageError("Paketname ist ungültig.")
    return value


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise PackageError("Paket enthält doppelte JSON-Schlüssel.")
        obj[key] = value
    return obj


def _reject_json_constant(_value: str) -> Any:
    raise PackageError("Paket enthält ungültige Zahlenwerte.")


def _parse_manifest(payload: bytes) -> dict[str, Any]:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PackageError("Paketinhalt ist kein gültiges UTF-8.") from exc
    if text.startswith("\ufeff"):
        raise PackageError("Paketinhalt ist kein gültiges JSON.")
    try:
        manifest = json.loads(
            text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except PackageError:
        raise
    except (ValueError, RecursionError) as exc:
        raise PackageError("Paketinhalt ist kein gültiges JSON.") from exc
    if type(manifest) is not dict:
        raise PackageError("Paket-Manifest muss ein JSON-Objekt sein.")
    return manifest


def _validate_relative_path(path: Any) -> tuple[str, ...]:
    if not isinstance(path, str) or not path or len(path) > _MAX_PATH_LENGTH:
        raise PackageError("Dateipfad im Paket ist ungültig.")
    if "\\" in path or "\x00" in path or path.startswith("/") or path.endswith("/"):
        raise PackageError("Dateipfad im Paket ist ungültig.")

    parts = path.split("/")
    if len(parts) > 24:
        raise PackageError("Dateipfad im Paket ist zu lang.")
    for part in parts:
        if not part or part in (".", ".."):
            raise PackageError("Dateipfad im Paket ist ungültig.")
        # Windows schneidet Punkte und Leerzeichen am Segmentende still ab; das würde Pfade verschleiern.
        if part[-1] in (".", " "):
            raise PackageError("Dateipfad im Paket ist ungültig.")
        for char in part:
            if ord(char) < 32 or ord(char) == 127 or char in _WINDOWS_FORBIDDEN_CHARS:
                raise PackageError("Dateipfad im Paket enthält unzulässige Zeichen.")
            category = unicodedata.category(char)
            if category in _REFUSED_UNICODE_CATEGORIES or (category == "Zs" and char != " "):
                raise PackageError("Dateipfad im Paket enthält unzulässige Zeichen.")
        if len(part.encode("utf-8")) > _MAX_SEGMENT_BYTES:
            raise PackageError("Dateipfad im Paket ist zu lang.")
        stem = unicodedata.normalize("NFKC", part.split(".", 1)[0].rstrip(" ")).upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise PackageError("Dateipfad im Paket verwendet einen reservierten Namen.")

    posix_path = PurePosixPath(path)
    win_path = PureWindowsPath(path)
    if posix_path.is_absolute() or posix_path.as_posix() != path:
        raise PackageError("Dateipfad im Paket ist ungültig.")
    if win_path.is_absolute() or win_path.drive or win_path.root:
        raise PackageError("Dateipfad im Paket ist ungültig.")

    return tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)


def _decode_base64_file(encoded: Any) -> bytes:
    if not isinstance(encoded, str) or not encoded.isascii():
        raise PackageError("Dateiinhalt im Paket ist ungültig kodiert.")
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PackageError("Dateiinhalt im Paket ist ungültig kodiert.") from exc
    if base64.b64encode(decoded).decode("ascii") != encoded:
        raise PackageError("Dateiinhalt im Paket ist ungültig kodiert.")
    return decoded


def _validate_files(raw_files: Any) -> Mapping[str, bytes]:
    if type(raw_files) is not dict or not 1 <= len(raw_files) <= 2048:
        raise PackageError("Dateiliste im Paket ist ungültig.")

    decoded_files: dict[str, bytes] = {}
    seen_files: set[tuple[str, ...]] = set()
    seen_dirs: set[tuple[str, ...]] = set()

    for path, encoded in raw_files.items():
        norm_parts = _validate_relative_path(path)
        if norm_parts in seen_files or norm_parts in seen_dirs:
            raise PackageError("Dateipfade im Paket kollidieren.")
        for depth in range(1, len(norm_parts)):
            prefix = norm_parts[:depth]
            if prefix in seen_files:
                raise PackageError("Dateipfade im Paket kollidieren.")
            seen_dirs.add(prefix)
        seen_files.add(norm_parts)
        decoded_files[path] = _decode_base64_file(encoded)

    return MappingProxyType(decoded_files)


def _verified_payload(raw: bytes, public_key: bytes, limit: int) -> bytes:
    """Größe und Signatur: ``raw`` ist 64 Byte Ed25519-Signatur und danach der Inhalt."""
    if not isinstance(raw, bytes):
        raise PackageError("Paketdaten sind ungültig.")
    if len(raw) > limit:
        raise PackageError("Paket ist zu groß.")
    if len(raw) <= _SIGNATURE_BYTES:
        raise PackageError("Paket ist beschädigt oder unvollständig.")
    verifier = _load_public_key(public_key)
    signature, payload = raw[:_SIGNATURE_BYTES], raw[_SIGNATURE_BYTES:]
    try:
        verifier.verify(signature, payload)
    except InvalidSignature as exc:
        raise PackageError("Paketsignatur ist ungültig.") from exc
    return payload


def verify_package(
    raw: bytes,
    *,
    public_key: bytes,
    app_version: int,
    expected_id: str,
) -> VerifiedPackage:
    """Prüft ein signiertes Paket vollständig im Speicher und liefert die entpackten Dateien."""
    payload = _verified_payload(raw, public_key, MAX_PACKAGE_BYTES)
    _require_positive_int(app_version, "App-Version ist ungültig.")
    expected_pkg_id = _validate_package_id(expected_id, "Erwartete Paketkennung ist ungültig.")
    manifest = _parse_manifest(payload)
    if not _EXPECTED_KEYS <= manifest.keys() <= _EXPECTED_KEYS | _OPTIONAL_KEYS:
        raise PackageError("Paket-Manifest hat ungültige Felder.")

    if type(manifest["format"]) is not int or manifest["format"] != _SUPPORTED_FORMAT:
        raise PackageError("Paketformat wird nicht unterstützt.")

    pkg_id = _validate_package_id(manifest["id"], "Paketkennung ist ungültig.")
    if pkg_id != expected_pkg_id:
        raise PackageError("Paketkennung stimmt nicht überein.")

    name = _validate_name(manifest["name"])
    version = _require_positive_int(manifest["version"], "Paketversion ist ungültig.")
    min_app = _require_positive_int(manifest["min_app"], "Mindest-App-Version ist ungültig.")
    max_app = _require_positive_int(manifest["max_app"], "Höchst-App-Version ist ungültig.")

    if min_app > max_app:
        raise PackageError("Versionsbereich im Paket ist ungültig.")
    files = _validate_files(manifest["files"])
    art = manifest.get("art", "erweiterung")
    if not isinstance(art, str) or art not in PACKAGE_ARTS:
        raise PackageError("Paketart ist ungültig.")
    raw_needs = manifest.get("braucht", [])
    if type(raw_needs) is not list or len(raw_needs) > MAX_NEEDS:
        raise PackageError("Abhängigkeiten im Paket sind ungültig.")
    if art == "dienst" and raw_needs:
        raise PackageError("Ein Dienst darf keine weiteren Pakete brauchen.")
    if art == "dienst" and any(path.startswith("web/") for path in files):
        raise PackageError("Ein Dienst darf keine Web-Dateien enthalten.")
    needs = tuple(_validate_package_id(item, "Abhängigkeit im Paket ist ungültig.") for item in raw_needs)
    if len(set(needs)) != len(needs) or pkg_id in needs:
        raise PackageError("Abhängigkeiten im Paket sind ungültig.")
    if app_version < min_app:
        raise IncompatiblePackage("Dieses Paket erfordert eine neuere App-Version.", version)
    if app_version > max_app:
        raise IncompatiblePackage("Dieses Paket ist für diese App-Version zu alt.", version)

    return VerifiedPackage(id=pkg_id, version=version, name=name, files=files, art=art, braucht=needs)


# Die signierte Liste der Erweiterungen: gleiche Hülle wie ein Paket, eigene feste Felder.
MAX_LIST_BYTES = 256 * 1024
MAX_LIST_ITEMS = 64
_MAX_BENEFIT_LENGTH = 200
_MAX_URL_LENGTH = 500
_LIST_TYPE = "myai-list"
_LIST_KEYS = frozenset({"format", "type", "number", "items"})
_ITEM_KEYS = frozenset({"id", "name", "nutzen", "url", "version", "min_app", "max_app", "art", "braucht", "tabellen"})


@dataclass(frozen=True, slots=True)
class ListEntry:
    id: str
    name: str
    nutzen: str
    url: str
    version: int
    min_app: int
    max_app: int
    art: str
    braucht: tuple[str, ...]
    tabellen: bool


@dataclass(frozen=True, slots=True)
class VerifiedList:
    number: int
    items: tuple[ListEntry, ...]


def _validate_url(value: Any) -> str:
    """Eine schlichte https-Adresse ohne Zugangsdaten, Abfrage und Sprungmarke."""
    message = "Adresse in der Liste ist ungültig."
    if not isinstance(value, str) or not value or len(value) > _MAX_URL_LENGTH:
        raise PackageError(message)
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in value):
        raise PackageError(message)
    try:
        parsed = urlsplit(value)
        parsed.port
    except ValueError:
        raise PackageError(message) from None
    if parsed.scheme != "https" or not parsed.hostname or "@" in parsed.netloc or "?" in value or "#" in value:
        raise PackageError(message)
    return value


def _validate_sentence(value: Any) -> str:
    message = "Beschreibung in der Liste ist ungültig."
    if not isinstance(value, str) or not value or len(value) > _MAX_BENEFIT_LENGTH or value != value.strip():
        raise PackageError(message)
    for char in value:
        category = unicodedata.category(char)
        if category in _REFUSED_UNICODE_CATEGORIES or (category == "Zs" and char != " "):
            raise PackageError(message)
    return value


def _list_entry(item: Any) -> ListEntry:
    if type(item) is not dict or item.keys() != _ITEM_KEYS:
        raise PackageError("Ein Eintrag der Liste hat ungültige Felder.")
    min_app = _require_positive_int(item["min_app"], "Mindest-App-Version ist ungültig.")
    max_app = _require_positive_int(item["max_app"], "Höchst-App-Version ist ungültig.")
    if min_app > max_app:
        raise PackageError("Versionsbereich in der Liste ist ungültig.")
    art, needs, tables = item["art"], item["braucht"], item["tabellen"]
    if not isinstance(art, str) or art not in PACKAGE_ARTS or type(tables) is not bool:
        raise PackageError("Ein Eintrag der Liste ist ungültig.")
    if type(needs) is not list or len(needs) > MAX_NEEDS:
        raise PackageError("Abhängigkeiten in der Liste sind ungültig.")
    needs = tuple(_validate_package_id(need, "Abhängigkeit in der Liste ist ungültig.") for need in needs)
    if art == "dienst" and (needs or tables):
        raise PackageError("Ein Dienst darf nichts weiter brauchen.")
    return ListEntry(
        id=_validate_package_id(item["id"], "Kennung in der Liste ist ungültig."),
        name=_validate_name(item["name"]),
        nutzen=_validate_sentence(item["nutzen"]),
        url=_validate_url(item["url"]),
        version=_require_positive_int(item["version"], "Paketversion ist ungültig."),
        min_app=min_app,
        max_app=max_app,
        art=art,
        braucht=needs,
        tabellen=tables,
    )


def verify_list(raw: bytes, *, public_key: bytes) -> VerifiedList:
    """Prüft die signierte Liste vollständig im Speicher."""
    manifest = _parse_manifest(_verified_payload(raw, public_key, MAX_LIST_BYTES))
    if (
        manifest.keys() != _LIST_KEYS
        or type(manifest["format"]) is not int
        or manifest["format"] != _SUPPORTED_FORMAT
        or manifest["type"] != _LIST_TYPE
    ):
        raise PackageError("Das ist keine Liste der Erweiterungen.")
    number = _require_positive_int(manifest["number"], "Listennummer ist ungültig.")
    if type(manifest["items"]) is not list or len(manifest["items"]) > MAX_LIST_ITEMS:
        raise PackageError("Die Liste ist zu lang oder ungültig.")
    items = tuple(_list_entry(item) for item in manifest["items"])
    arts = {item.id: item.art for item in items}
    if len(arts) != len(items):
        raise PackageError("Die Liste nennt eine Erweiterung doppelt.")
    for item in items:
        if len(set(item.braucht)) != len(item.braucht) or any(arts.get(need) != "dienst" for need in item.braucht):
            raise PackageError("Die Liste nennt einen Dienst nicht, den eine Erweiterung braucht.")
    return VerifiedList(number=number, items=items)
