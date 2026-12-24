from __future__ import annotations

import pytest

from myai.app.backup_crypto import (
    FRAME_OVERHEAD_BYTES,
    MAGIC,
    MAX_ENVELOPE_BYTES,
    MAX_FRAME_BYTES,
    MAX_PAYLOAD_BYTES,
    MAX_PASSWORD_CHARS,
    MIN_PASSWORD_CHARS,
    NONCE_BYTES,
    PASSWORD_ENVELOPE_OVERHEAD_BYTES,
    PASSWORD_MAGIC,
    PASSWORD_SALT_BYTES,
    PASSWORD_VERSION,
    VERSION,
    generate_key,
    open_frame,
    open_with_password,
    seal,
    seal_with_password,
)


def test_round_trip_empty_and_binary_payloads() -> None:
    key = generate_key()
    for payload in (b"", b"\x00\xffbinary\x00payload"):
        assert open_frame(seal(payload, key), key) == payload


def test_frame_has_versioned_header_and_fresh_nonce() -> None:
    key = generate_key()
    first = seal(b"same", key)
    second = seal(b"same", key)

    assert first[: len(MAGIC)] == MAGIC
    assert first[len(MAGIC)] == VERSION
    nonce_start = len(MAGIC) + 1
    nonce_end = nonce_start + NONCE_BYTES
    assert first[nonce_start:nonce_end] != second[nonce_start:nonce_end]
    assert first != second


def test_wrong_key_and_tampering_raise_safe_value_error() -> None:
    frame = seal(b"private payload", generate_key())

    with pytest.raises(ValueError, match="Invalid backup frame or key"):
        open_frame(frame, generate_key())


def test_tampering_with_correct_key_fails_authentication() -> None:
    key = generate_key()
    frame = bytearray(seal(b"private payload", key))
    frame[-1] ^= 1

    with pytest.raises(ValueError, match="Invalid backup frame or key"):
        open_frame(bytes(frame), key)


@pytest.mark.parametrize("cut", [0, 1, 8, 9, FRAME_OVERHEAD_BYTES - 1])
def test_truncated_frames_raise_value_error(cut: int) -> None:
    frame = seal(b"payload", generate_key())
    with pytest.raises(ValueError, match="Invalid backup frame or key"):
        open_frame(frame[:cut], generate_key())


def test_invalid_header_and_unsupported_version_raise_value_error() -> None:
    key = generate_key()
    frame = seal(b"payload", key)

    wrong_magic = b"X" + frame[1:]
    unsupported_version = frame[: len(MAGIC)] + b"\xff" + frame[len(MAGIC) + 1 :]
    for invalid in (wrong_magic, unsupported_version):
        with pytest.raises(ValueError, match="Invalid backup frame or key"):
            open_frame(invalid, key)


def test_payload_and_frame_size_bounds() -> None:
    key = generate_key()
    with pytest.raises(ValueError, match="size limit"):
        seal(b"x" * (MAX_PAYLOAD_BYTES + 1), key)
    with pytest.raises(ValueError, match="size limit"):
        open_frame(b"x" * (MAX_FRAME_BYTES + 1), key)


@pytest.mark.parametrize(
    ("payload", "key"),
    [(bytearray(b"x"), b"k" * 32), (b"x", bytearray(b"k" * 32))],
)
def test_non_bytes_input_is_rejected(payload: object, key: object) -> None:
    with pytest.raises(TypeError):
        seal(payload, key)  # type: ignore[arg-type]


@pytest.mark.parametrize("key", [b"", b"k" * 31, b"k" * 33])
def test_key_must_be_exactly_32_bytes(key: bytes) -> None:
    with pytest.raises(ValueError, match="exactly 32 bytes"):
        seal(b"payload", key)


def test_generated_keys_are_32_bytes_and_randomized() -> None:
    keys = [generate_key() for _ in range(8)]
    assert all(len(key) == 32 for key in keys)
    assert len(set(keys)) == len(keys)


def test_password_envelope_round_trip_and_header() -> None:
    password = "correct horse battery staple"
    payload = b"\x00private\xffbackup"
    envelope = seal_with_password(payload, password)

    assert envelope.startswith(PASSWORD_MAGIC + bytes((PASSWORD_VERSION,)))
    assert len(envelope) == len(payload) + PASSWORD_ENVELOPE_OVERHEAD_BYTES
    assert open_with_password(envelope, password) == payload
    assert password.encode() not in envelope


def test_password_envelopes_use_fresh_salts_and_nonces() -> None:
    password = "correct horse battery staple"
    first = seal_with_password(b"same payload", password)
    second = seal_with_password(b"same payload", password)

    salt_start = len(PASSWORD_MAGIC) + 1
    salt_end = salt_start + PASSWORD_SALT_BYTES
    nonce_end = salt_end + NONCE_BYTES
    assert first[salt_start:salt_end] != second[salt_start:salt_end]
    assert first[salt_end:nonce_end] != second[salt_end:nonce_end]
    assert first != second


def test_wrong_password_and_tampered_envelope_fail_without_plaintext() -> None:
    password = "correct horse battery staple"
    envelope = seal_with_password(b"secret", password)

    with pytest.raises(ValueError, match="Incorrect password or damaged envelope"):
        open_with_password(envelope, "wrong password is long enough")

    changed = bytearray(envelope)
    changed[-1] ^= 1
    with pytest.raises(ValueError, match="Incorrect password or damaged envelope"):
        open_with_password(bytes(changed), password)

    changed_salt = bytearray(envelope)
    changed_salt[len(PASSWORD_MAGIC) + 1] ^= 1
    with pytest.raises(ValueError, match="Incorrect password or damaged envelope"):
        open_with_password(bytes(changed_salt), password)


@pytest.mark.parametrize("password", ["short", "x" * (MAX_PASSWORD_CHARS + 1)])
def test_password_length_is_bounded(password: str) -> None:
    with pytest.raises(ValueError, match="password must be between"):
        seal_with_password(b"payload", password)


def test_password_rejects_invalid_utf8_and_non_text() -> None:
    with pytest.raises(ValueError, match="valid UTF-8"):
        seal_with_password(b"payload", "x" * 11 + "\ud800")
    with pytest.raises(TypeError, match="password must be str"):
        seal_with_password(b"payload", b"not text")  # type: ignore[arg-type]


def test_password_envelope_payload_and_frame_sizes_are_bounded() -> None:
    password = "correct horse battery staple"
    with pytest.raises(ValueError, match="size limit"):
        seal_with_password(b"x" * (MAX_PAYLOAD_BYTES + 1), password)
    with pytest.raises(ValueError, match="size limit"):
        open_with_password(b"x" * (MAX_ENVELOPE_BYTES + 1), password)


def test_malformed_password_envelopes_do_not_run_scrypt(monkeypatch) -> None:
    import myai.app.backup_crypto as backup_crypto

    def forbidden_kdf(*_args, **_kwargs):
        pytest.fail("Scrypt must not run for malformed or unbounded inputs")

    monkeypatch.setattr(backup_crypto, "_derive_password_key", forbidden_kdf)
    password = "correct horse battery staple"
    for envelope in (b"short", b"x" * (MAX_ENVELOPE_BYTES + 1)):
        with pytest.raises(ValueError):
            open_with_password(envelope, password)

    valid_header_bad_version = PASSWORD_MAGIC + b"\xff" + b"x" * 64
    with pytest.raises(ValueError, match="Invalid password envelope"):
        open_with_password(valid_header_bad_version, password)

    with pytest.raises(ValueError, match="password must be between"):
        seal_with_password(b"payload", "short")


def test_password_envelope_magic_and_version_are_checked() -> None:
    password = "correct horse battery staple"
    envelope = seal_with_password(b"payload", password)
    for invalid in (
        b"X" + envelope[1:],
        envelope[: len(PASSWORD_MAGIC)] + b"\x7f" + envelope[len(PASSWORD_MAGIC) + 1 :],
    ):
        with pytest.raises(ValueError, match="Invalid password envelope"):
            open_with_password(invalid, password)


def test_password_boundaries_are_accepted() -> None:
    for password in ("p" * MIN_PASSWORD_CHARS, "p" * MAX_PASSWORD_CHARS):
        envelope = seal_with_password(b"x", password)
        assert open_with_password(envelope, password) == b"x"
