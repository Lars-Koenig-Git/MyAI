"""Synthetic checks for the standalone p4a distribution helpers."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.android import p4a_distribution as p4a


def put(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class DistributionTest(unittest.TestCase):
    def test_receipt(self):
        receipt = dict(
            status='succeeded',
            exit_code=0,
            source_drift=[],
            arch='x86_64',
            p4a_args=['--arch=x86_64'],
            python_core='3.13.4',
            pydantic_core='2.50.4',
            pydantic='2.14.3',
            finished_utc='done',
            pid=1,
        )
        p4a.check_receipt(receipt, 'x86_64')
        for change in (
            {'status': 'running'},
            {'exit_code': 1},
            {'arch': 'arm64-v8a'},
            {'p4a_args': []},
            {'pydantic': 'wrong'},
            {'source_drift': ['x']},
            {'finished_utc': None},
            {'pid': None},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                p4a.check_receipt(receipt | change, 'x86_64')

    def test_complete_distribution_and_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for arch, machine in (('x86_64', 62), ('arm64-v8a', 183)):
                with self.subTest(arch=arch):
                    dist = root / arch
                    info = dict(
                        dist_name='product', bootstrap='service_only', archs=[arch], python_version='3.13', ndk_api=21
                    )
                    put(dist, 'dist_info.json', json.dumps(info).encode())
                    template = put(dist, 'templates/example', b'template')
                    bundle = f'_python_bundle__{arch}/_python_bundle'
                    for name, version in [
                        ('pydantic', '2.14.3'),
                        ('pydantic_core', '2.50.4'),
                        ('annotated_types', '0.8.0'),
                        ('typing_extensions', '4.16.0'),
                        ('typing_inspection', '0.4.5'),
                        ('six', '1.17.0'),
                    ]:
                        put(
                            dist,
                            f'{bundle}/site-packages/{name}-{version}.dist-info/METADATA',
                            f'Version: {version}\n'.encode(),
                        )
                    put(dist, f'{bundle}/stdlib.zip', b'synthetic')
                    elf = b'\x7fELF\x02\x01' + bytes(12) + machine.to_bytes(2, 'little')
                    native = put(dist, f'libs/{arch}/libpython3.13.so', elf)
                    put(dist, f'{bundle}/site-packages/pydantic_core/_pydantic_core.so', elf)
                    known = {'templates/example': hashlib.sha256(template.read_bytes()).hexdigest()}
                    with patch.dict(p4a.KNOWN, known, clear=True):
                        manifest = {'arch': arch, 'files': p4a.inventory(dist)}
                        self.assertEqual(p4a.check_dist(dist, arch, manifest, 'product'), manifest['files'])
                        native.write_bytes(elf[:18] + (1).to_bytes(2, 'little'))
                        manifest['files'] = p4a.inventory(dist)
                        with self.assertRaisesRegex(ValueError, 'ELF/ABI'):
                            p4a.check_dist(dist, arch, manifest, 'product')
                        native.write_bytes(elf)
                        put(dist, 'templates/extra', b'extra')
                        manifest['files'] = p4a.inventory(dist)
                        with self.assertRaisesRegex(ValueError, 'Vorlage'):
                            p4a.check_dist(dist, arch, manifest, 'product')

    def test_inventory_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'link').symlink_to(tmp, target_is_directory=True)
            with self.assertRaises(ValueError):
                p4a.inventory(tmp)

    def test_both_extraction_errors_abort_before_their_version_write(self):
        error = '''                String msg = "Could not extract " + resource + " data.";
                if (ctx instanceof Activity) {
                    toastError((Activity) ctx, msg);
                } else {
                    Log.v(TAG, msg);
                }'''
        version_write = '                os.write(dataVersion.getBytes());'
        source = '\n'.join(
            ('    private static final String TAG = "pythonutil";', error, version_write, error, version_write)
        )
        patched = p4a._retryable_asset_install(source)
        expected = '                throw new AssetInstallException(resource);\n' + version_write
        self.assertEqual(patched.count(expected), 2)
        self.assertNotIn('toastError((Activity) ctx, msg);', patched)
        with self.assertRaisesRegex(ValueError, 'asset installation context'):
            p4a._retryable_asset_install(source.replace(error, '', 1))

    def test_patches_check_hash_and_context_and_record_diff(self):
        cases = [
            (
                p4a.JAVA,
                p4a.fix_java,
                'PythonUtil.unpackAsset(mActivity, "private", app_root_file, true);\n'
                '        PythonUtil.unpackPyBundle(\n                mActivity,',
                '+                this,',
            ),
            (
                'build.py',
                p4a.fix_build,
                '        args.orientation, args.manifest_orientation\n',
                '+        getattr(args, "orientation", []),',
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for name, fix, original, expected in cases:
                with self.subTest(name=name):
                    path = Path(tmp) / 'input'
                    path.write_bytes(original.replace('\n', '\r\n').encode('utf-8'))
                    raw = original.encode('utf-8')
                    digest = hashlib.sha256(raw).hexdigest()
                    with patch.dict(p4a.KNOWN, {name: digest}):
                        with self.assertRaises(ValueError):
                            fix(path)
                        path.write_bytes(raw)
                        record = fix(path)
                        self.assertEqual(record['original_sha256'], digest)
                        self.assertEqual(record['modified_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
                        self.assertIn(expected, record['diff'])
                        with self.assertRaises(ValueError):
                            fix(path)


if __name__ == '__main__':
    unittest.main()


def test_sdk_dir_is_pointed_at_the_current_sdk(tmp_path):
    properties = tmp_path / 'local.properties'
    properties.write_text('sdk.dir=/old/build/root/sdk')
    change = p4a.fix_sdk_dir(properties, tmp_path / 'sdk')
    assert properties.read_text() == 'sdk.dir=' + str(tmp_path / 'sdk')
    assert change['original_sha256'] != change['modified_sha256']
    properties.write_text('sdk.dir=/a\nndk.dir=/b\n')
    try:
        p4a.fix_sdk_dir(properties, tmp_path / 'sdk')
    except ValueError:
        pass
    else:
        raise AssertionError('unexpected local.properties accepted')
