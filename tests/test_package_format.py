"""Gezielte Tests für den reinen Paket-Prüfer ``myai.app.packages.format``."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from myai.app.packages.format import (
    MAX_PACKAGE_BYTES,
    PackageError,
    VerifiedPackage,
    verify_package,
)


def _ephemeral_keypair() -> tuple[Ed25519PrivateKey, bytes]:
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes_raw()
    return private_key, public_key


def _manifest(
    *,
    fmt: Any = 1,
    pkg_id: Any = "werkzeug-demo",
    name: Any = "Werkzeug-Demo 1",
    version: Any = 3,
    min_app: Any = 2,
    max_app: Any = 5,
    files: Any = None,
) -> dict[str, Any]:
    if files is None:
        files = {
            "manifest.txt": base64.b64encode(b"hallo\n").decode("ascii"),
            "assets/icon.bin": base64.b64encode(b"\x00\x01\xfe\xff").decode("ascii"),
        }
    return {
        "format": fmt,
        "id": pkg_id,
        "name": name,
        "version": version,
        "min_app": min_app,
        "max_app": max_app,
        "files": files,
    }


def _sign_bytes(private_key: Ed25519PrivateKey, payload: bytes) -> bytes:
    return private_key.sign(payload) + payload


def _sign_manifest(private_key: Ed25519PrivateKey, data: dict[str, Any]) -> bytes:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _sign_bytes(private_key, payload)


def test_verify_package_valid_and_immutable():
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(
        private_key,
        _manifest(
            pkg_id="a",
            name="Übersicht für Alltag & Büro (v2)",
            version=1,
            min_app=1,
            max_app=1,
            files={
                "leer.txt": "",
                "unterordner/daten.bin": base64.b64encode(b"\x10\x20\x30").decode("ascii"),
            },
        ),
    )

    result = verify_package(raw, public_key=public_key, app_version=1, expected_id="a")

    assert isinstance(result, VerifiedPackage)
    assert issubclass(PackageError, ValueError)
    assert result.id == "a"
    assert result.version == 1
    assert result.name == "Übersicht für Alltag & Büro (v2)"
    assert result.files == {
        "leer.txt": b"",
        "unterordner/daten.bin": b"\x10\x20\x30",
    }
    with pytest.raises(TypeError):
        result.files["leer.txt"] = b"geaendert"  # type: ignore[index]


def test_verify_package_accepts_max_id_length_and_version_bounds():
    private_key, public_key = _ephemeral_keypair()
    long_id = "a" + "b0-" * 15 + "xy"
    assert len(long_id) == 48
    raw = _sign_manifest(
        private_key,
        _manifest(pkg_id=long_id, min_app=4, max_app=10, files={'a.txt': ''}),
    )

    min_ok = verify_package(raw, public_key=public_key, app_version=4, expected_id=long_id)
    max_ok = verify_package(raw, public_key=public_key, app_version=10, expected_id=long_id)
    assert min_ok.files == {'a.txt': b''}
    assert max_ok.id == long_id


def test_verify_package_rejects_tampered_signature_payload_and_wrong_key():
    private_key, public_key = _ephemeral_keypair()
    _, other_public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest())

    bad_sig = bytes([raw[0] ^ 0x01]) + raw[1:]
    with pytest.raises(PackageError, match="Signatur|Paketsignatur"):
        verify_package(bad_sig, public_key=public_key, app_version=3, expected_id="werkzeug-demo")

    bad_payload = raw[:-1] + bytes([raw[-1] ^ 0x01])
    with pytest.raises(PackageError, match="Signatur|Paketsignatur"):
        verify_package(bad_payload, public_key=public_key, app_version=3, expected_id="werkzeug-demo")

    with pytest.raises(PackageError, match="Signatur|Paketsignatur"):
        verify_package(raw, public_key=other_public_key, app_version=3, expected_id="werkzeug-demo")


@pytest.mark.parametrize(
    "bad_raw",
    [
        b"",
        b"x" * 64,
        "kein-bytes",  # type: ignore[list-item]
        b"\x00" * (MAX_PACKAGE_BYTES + 1),
    ],
)
def test_verify_package_rejects_bad_raw_boundaries(bad_raw):
    _, public_key = _ephemeral_keypair()
    with pytest.raises(PackageError):
        verify_package(bad_raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


@pytest.mark.parametrize("bad_key", [b"", b"\x00" * 31, b"\x00" * 33, "abc"])
def test_verify_package_rejects_bad_public_key(bad_key):
    private_key, _ = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest())
    with pytest.raises(PackageError, match="Prüfschlüssel"):
        verify_package(raw, public_key=bad_key, app_version=3, expected_id="werkzeug-demo")  # type: ignore[arg-type]


def test_verify_package_version_checks():
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest(min_app=3, max_app=5))

    with pytest.raises(PackageError, match="neuere App-Version"):
        verify_package(raw, public_key=public_key, app_version=2, expected_id="werkzeug-demo")

    with pytest.raises(PackageError, match="zu alt"):
        verify_package(raw, public_key=public_key, app_version=6, expected_id="werkzeug-demo")

    inverted = _sign_manifest(private_key, _manifest(min_app=6, max_app=5))
    with pytest.raises(PackageError, match="Versionsbereich"):
        verify_package(inverted, public_key=public_key, app_version=5, expected_id="werkzeug-demo")

    for bad_app_version in (0, -1, True, 3.0, "3"):
        with pytest.raises(PackageError, match="App-Version"):
            verify_package(
                raw,
                public_key=public_key,
                app_version=bad_app_version,  # type: ignore[arg-type]
                expected_id="werkzeug-demo",
            )


@pytest.mark.parametrize("field", ["version", "min_app", "max_app"])
@pytest.mark.parametrize("bad_value", [0, -2, True, False, 1.5, "1", None])
def test_verify_package_rejects_non_positive_int_fields(field, bad_value):
    private_key, public_key = _ephemeral_keypair()
    data = _manifest()
    data[field] = bad_value
    raw = _sign_manifest(private_key, data)
    with pytest.raises(PackageError):
        verify_package(raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


@pytest.mark.parametrize("bad_id", ["", "A", "1a", "-a", "a_b", "a.b", "a/b", "äbc", "a" * 49, "abc\n"])
def test_verify_package_rejects_invalid_ids(bad_id):
    private_key, public_key = _ephemeral_keypair()
    valid_raw = _sign_manifest(private_key, _manifest())
    with pytest.raises(PackageError, match="Paketkennung"):
        verify_package(valid_raw, public_key=public_key, app_version=3, expected_id=bad_id)

    bad_manifest_raw = _sign_manifest(private_key, _manifest(pkg_id=bad_id))
    with pytest.raises(PackageError, match="Paketkennung"):
        verify_package(bad_manifest_raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


def test_verify_package_rejects_mismatched_expected_id():
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest(pkg_id="paket-a"))
    with pytest.raises(PackageError, match="stimmt nicht überein"):
        verify_package(raw, public_key=public_key, app_version=3, expected_id="paket-b")


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        " Paket",
        "Paket ",
        "Paket\nNeu",
        "Paket\x00",
        "Paket\u200bName",
        "Paket\u202eName",
        "Paket\u00a0Name",
        "...",
        "---",
        "A" * 121,
        123,
    ],
)
def test_verify_package_rejects_unsafe_or_unreadable_names(bad_name):
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest(name=bad_name))
    with pytest.raises(PackageError, match="Paketname"):
        verify_package(raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


@pytest.mark.parametrize("bad_format", [0, 2, -1, True, 1.0, "1", None])
def test_verify_package_rejects_unsupported_format(bad_format):
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest(fmt=bad_format))
    with pytest.raises(PackageError, match="Paketformat"):
        verify_package(raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


def test_verify_package_rejects_invalid_json_variants():
    private_key, public_key = _ephemeral_keypair()

    invalid_payloads = [
        b"\xff\xfe",
        "\ufeff{}".encode("utf-8"),
        b"nicht-json",
        b"[]",
        b'{"format":1,"id":"werkzeug-demo","name":"Test","version":1,"min_app":1,"max_app":1,"files":{},"format":1}',
        (
            b'{"format":1,"id":"werkzeug-demo","name":"Test","version":1,"min_app":1,"max_app":1,'
            b'"files":{"a.txt":"YQ==","a.txt":"Yg=="}}'
        ),
        b'{"format":1,"id":"werkzeug-demo","name":"Test","version":1,"min_app":1,"max_app":NaN,"files":{}}',
        b'{"format":1,"id":"werkzeug-demo","name":"Test","version":1,"min_app":1,"max_app":1}',
        b'{"format":1,"id":"werkzeug-demo","name":"Test","version":1,"min_app":1,"max_app":1,"files":{},"extra":1}',
    ]
    for payload in invalid_payloads:
        with pytest.raises(PackageError):
            verify_package(
                _sign_bytes(private_key, payload),
                public_key=public_key,
                app_version=1,
                expected_id="werkzeug-demo",
            )


@pytest.mark.parametrize(
    "bad_files",
    [
        [],
        "a.txt",
        {"a.txt": 123},
        {"a.txt": "nicht base64!"},
        {"a.txt": "YWJj\n"},
        {"a.txt": "YWJj "},
        {"a.txt": "YWJ="},  # nicht-kanonische Füllbits
        {"a.txt": "ä==="},
    ],
)
def test_verify_package_rejects_invalid_files_and_base64(bad_files):
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest(files=bad_files))
    with pytest.raises(PackageError):
        verify_package(raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "/",
        "/etc/passwd",
        "dir/",
        "dir//file.txt",
        "dir\\file.txt",
        "\\\\server\\share\\file.txt",
        ".",
        "..",
        "./a.txt",
        "../a.txt",
        "a/./b.txt",
        "a/../b.txt",
        "a/..",
        "a\x00b.txt",
        "a\nb.txt",
        "a\u202eb.txt",
        "a\u00a0b.txt",
        "C:a.txt",
        "C:/a.txt",
        "a.txt:stream",
        "a<b.txt",
        "a>b.txt",
        'a"b.txt',
        "a|b.txt",
        "a?b.txt",
        "a*b.txt",
        "a.",
        "a ",
        "dir./a.txt",
        "dir /a.txt",
        "CON",
        "con.txt",
        "nul.tar.gz",
        "aux/file.txt",
        "COM1",
        "lpt9.json",
        "com\u00b9.txt",
        "a" * 256,
        "/".join(["d"] * 513),
    ],
)
def test_verify_package_rejects_unsafe_paths(bad_path):
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest(files={bad_path: ""}))
    with pytest.raises(PackageError, match="Dateipfad"):
        verify_package(raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


@pytest.mark.parametrize(
    "colliding_files",
    [
        {"README.md": "YQ==", "readme.md": "Yg=="},
        {"Assets/Icon.png": "YQ==", "assets/icon.png": "Yg=="},
        {"caf\u00e9.txt": "YQ==", "cafe\u0301.txt": "Yg=="},
        {"tools": "YQ==", "tools/run.json": "Yg=="},
        {"tools/run.json": "Yg==", "tools": "YQ=="},
        {"Tools": "YQ==", "tools/run.json": "Yg=="},
    ],
)
def test_verify_package_rejects_colliding_paths(colliding_files):
    private_key, public_key = _ephemeral_keypair()
    raw = _sign_manifest(private_key, _manifest(files=colliding_files))
    with pytest.raises(PackageError, match="kollidieren"):
        verify_package(raw, public_key=public_key, app_version=3, expected_id="werkzeug-demo")


@pytest.mark.parametrize('files', [{}, {f'f{i}': '' for i in range(2049)}, {'x/' * 24 + 'a': ''}, {'CON .txt': ''}])
def test_package_file_limits(files):
    signer, public = _ephemeral_keypair()
    with pytest.raises(PackageError):
        verify_package(
            _sign_manifest(signer, _manifest(files=files)),
            public_key=public,
            app_version=3,
            expected_id='werkzeug-demo',
        )


def test_escaped_surrogate_is_a_package_error():
    signer, public = _ephemeral_keypair()
    raw = _sign_bytes(signer, json.dumps(_manifest(files={chr(0xD800): ''})).encode())
    with pytest.raises(PackageError, match='Dateipfad'):
        verify_package(raw, public_key=public, app_version=3, expected_id='werkzeug-demo')
