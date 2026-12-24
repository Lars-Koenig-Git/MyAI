"""Checks for product distribution inputs independent of the build probes."""

from pathlib import Path
import hashlib
import json
from unittest.mock import patch

import pytest

from tools.android import product_distribution as distribution


def test_distribution_validation_uses_explicit_build_inputs(tmp_path):
    pins = {'bcrypt': '5.0.0'}
    site = tmp_path / '_python_bundle__x86_64/_python_bundle/site-packages'
    for name in (
        'bcrypt/_bcrypt-test.so',
        '_cffi_backend-test.so',
        'cryptography/hazmat/bindings/_rust-test.so',
        'numpy/_core/_multiarray_umath-test.so',
        'pydantic_core/_pydantic_core.so',
    ):
        path = site / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    versions = {distribution.norm(k): v for k, v in distribution.base_pins(pins).items()}
    with (
        patch.object(distribution.runtime, 'check_dist', return_value={'file': 'hash'}) as check,
        patch.object(distribution, 'installed_versions', return_value=versions),
        patch.object(distribution.subprocess, 'check_output', return_value='(NEEDED) [libpython3.13.so]') as readelf,
    ):
        assert distribution.check_product_dist(
            tmp_path, 'x86_64', {}, native_pins=pins, dist_name='example', sdk=Path('/sdk')
        ) == {'file': 'hash'}
    check.assert_called_once_with(tmp_path, 'x86_64', {}, expected_name='example')
    assert readelf.call_count == 5
    assert all(Path(call.args[0][0]).is_relative_to(Path('/sdk')) for call in readelf.call_args_list)


def test_manifest_uses_exact_successful_receipt_and_checks_its_distribution(tmp_path):
    pins = {'bcrypt': '5.0.0'}
    receipt = {
        'status': 'succeeded',
        'exit_code': 0,
        'arch': 'x86_64',
        'pid': 5,
        'finished_utc': '2026-01-01T00:00:00Z',
        'p4a_args': ['--arch=x86_64', '--dist-name=example'],
        'python_core': '3.13.4',
        'pydantic_core': '2.50.4',
        'pydantic': '2.14.3',
        'product_native_pins': pins,
    }
    receipt_bytes = json.dumps(receipt, indent=2).encode('utf-8') + b'\n'
    target = tmp_path / 'distribution'
    target.mkdir()
    (target / 'template').write_bytes(b'synthetic native input')
    options = {'dist_name': 'example', 'native_pins': pins, 'sdk': tmp_path / 'sdk'}
    with patch.object(distribution, 'check_product_dist') as validate:
        manifest = distribution.make_product_manifest(target, 'x86_64', receipt_bytes, **options)
    assert manifest == {
        'arch': 'x86_64',
        'receipt_sha256': hashlib.sha256(receipt_bytes).hexdigest(),
        'files': {'template': hashlib.sha256(b'synthetic native input').hexdigest()},
    }
    validate.assert_called_once_with(target, 'x86_64', manifest, **options)
    with pytest.raises(ValueError, match='Architektur'):
        distribution.make_product_manifest(target, 'arm64-v8a', receipt_bytes, **options)
    with pytest.raises(ValueError, match='anderen Produktdistribution'):
        distribution.make_product_manifest(target, 'x86_64', receipt_bytes, **{**options, 'dist_name': 'different'})
