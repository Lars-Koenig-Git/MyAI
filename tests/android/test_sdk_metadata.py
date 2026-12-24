"""Exercise cleanup in an isolated SDK-like tree with synthetic data."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from tools.android import sdk_metadata


class MetadataCleanupTest(unittest.TestCase):
    def test_missing_and_known_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = b'synthetic generated metadata'
            digest = hashlib.sha256(content).hexdigest()
            policy = {'sdk/platform/package.xml': digest}
            self.assertEqual(sdk_metadata.clean_generated_sdk_metadata(root, policy), [])
            path = root / 'sdk/platform/package.xml'
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
            self.assertEqual(
                sdk_metadata.clean_generated_sdk_metadata(root, policy),
                [{'path': 'sdk/platform/package.xml', 'sha256': digest}],
            )
            self.assertFalse(path.exists())

    def test_mismatch_does_not_partially_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'known').write_bytes(b'known')
            (root / 'changed').write_bytes(b'changed')
            policy = {'known': hashlib.sha256(b'known').hexdigest(), 'changed': hashlib.sha256(b'original').hexdigest()}
            with self.assertRaises(ValueError):
                sdk_metadata.clean_generated_sdk_metadata(root, policy)
            self.assertEqual((root / 'known').read_bytes(), b'known')
            self.assertEqual((root / 'changed').read_bytes(), b'changed')

    def test_symlink_parent_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'actual').mkdir()
            (root / 'link').symlink_to(root / 'actual', target_is_directory=True)
            with self.assertRaises(ValueError):
                sdk_metadata.clean_generated_sdk_metadata(root, {'link/package.xml': 'unused'})

    def test_ndk_import_cache_is_removed_only_if_all_entries_match_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / 'android-ndk-r28c/toolchains/llvm/prebuilt/linux-x86_64/python3/lib/python3.11'
            cache = lib / '__pycache__'
            cache.mkdir(parents=True)
            source = lib / 'hello.py'
            source.write_text('answer = 42\n', encoding='utf-8')
            pyc = cache / 'hello.cpython-311.pyc'
            pyc.write_bytes(b'synthetic binary')
            unknown = cache / 'unknown.cpython-311.pyc'
            unknown.write_bytes(b'not generated from a known source')
            with self.assertRaises(ValueError):
                sdk_metadata.clean_ndk_python_bytecode(root)
            self.assertTrue(pyc.is_file())
            unknown.unlink()
            sdk_metadata.clean_ndk_python_bytecode(root)
            self.assertFalse(cache.exists())
            self.assertEqual(source.read_text(encoding='utf-8'), 'answer = 42\n')


if __name__ == '__main__':
    unittest.main()
