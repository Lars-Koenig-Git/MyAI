import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import android_build_metadata as adapter


class FakeRecipe:
    def __init__(self, path):
        self.path = path
        self.calls = []
        self.env = {'KEEP': 'original'}

    def get_build_dir(self, arch):
        self.calls.append(('dir', arch))
        return str(self.path)

    def prebuild_arch(self, arch):
        self.calls.append(('prebuild', arch.arch))
        return 'original result'

    def get_recipe_env(self, arch, **kwargs):
        self.calls.append(('env', arch, kwargs))
        return self.env


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    setup = b'synthetic setup.py only\n'
    (source / 'setup.py').write_bytes(setup)
    monkeypatch.setattr(adapter, 'SETUP_SHA256', hashlib.sha256(setup).hexdigest())
    wheelhouse = tmp_path / 'wheelhouse'
    wheelhouse.mkdir()
    return source, wheelhouse


def test_prebuild_preserves_original_and_creates_exact_metadata(prepared):
    source, wheelhouse = prepared
    recipe = FakeRecipe(source)
    assert adapter.enhance_android_recipe(recipe, wheelhouse) is recipe
    arch = SimpleNamespace(arch='arm64-v8a')
    assert recipe.prebuild_arch(arch) == 'original result'
    assert recipe.calls[:2] == [('prebuild', 'arm64-v8a'), ('dir', 'arm64-v8a')]
    assert (source / 'pyproject.toml').read_bytes() == adapter.METADATA
    assert b'Cython==3.0.12' in adapter.METADATA and b'setuptools==84.2.1' in adapter.METADATA
    recipe.prebuild_arch(arch)
    assert not list(source.glob('.myai-pyproject-*'))
    assert adapter.enhance_android_recipe(recipe, wheelhouse) is recipe


def test_env_is_recipe_only_and_preserves_original(prepared, monkeypatch):
    source, wheelhouse = prepared
    recipe = FakeRecipe(source)
    monkeypatch.setenv('PIP_NO_INDEX', 'caller-sentinel')
    adapter.enhance_android_recipe(recipe, wheelhouse)
    env = recipe.get_recipe_env('arm', with_flags_in_cc=True)
    assert env == {'KEEP': 'original', 'PIP_NO_INDEX': '1', 'PIP_FIND_LINKS': str(wheelhouse)}
    assert recipe.env == {'KEEP': 'original'}
    assert os.environ['PIP_NO_INDEX'] == 'caller-sentinel'
    assert recipe.calls[-1] == ('env', 'arm', {'with_flags_in_cc': True})


def test_changed_or_symlinked_setup_rejected(prepared, tmp_path):
    source, wheelhouse = prepared
    recipe = adapter.enhance_android_recipe(FakeRecipe(source), wheelhouse)
    (source / 'setup.py').write_text('different')
    with pytest.raises(ValueError, match='pinned'):
        recipe.prebuild_arch(SimpleNamespace(arch='arm'))
    (source / 'setup.py').unlink()
    (source / 'setup.py').symlink_to(tmp_path / 'foreign')
    with pytest.raises(ValueError):
        recipe.prebuild_arch(SimpleNamespace(arch='arm'))
    assert not (source / 'pyproject.toml').exists()


def test_changed_or_symlinked_existing_metadata_refused(prepared, tmp_path):
    source, wheelhouse = prepared
    recipe = adapter.enhance_android_recipe(FakeRecipe(source), wheelhouse)
    target = source / 'pyproject.toml'
    target.write_text('foreign')
    with pytest.raises(ValueError, match='Unexpected'):
        recipe.prebuild_arch(SimpleNamespace(arch='arm'))
    assert target.read_text() == 'foreign'
    target.unlink()
    target.symlink_to(tmp_path / 'outside')
    with pytest.raises(ValueError):
        recipe.prebuild_arch(SimpleNamespace(arch='arm'))
    assert not (tmp_path / 'outside').exists()


def test_rebinding_and_symlinked_wheelhouse_rejected(prepared, tmp_path):
    source, wheelhouse = prepared
    recipe = adapter.enhance_android_recipe(FakeRecipe(source), wheelhouse)
    other = tmp_path / 'other'
    other.mkdir()
    with pytest.raises(ValueError, match='another'):
        adapter.enhance_android_recipe(recipe, other)
    link = tmp_path / 'link'
    link.symlink_to(wheelhouse, target_is_directory=True)
    with pytest.raises(ValueError, match='Symlink'):
        adapter.enhance_android_recipe(FakeRecipe(source), link)


def test_concurrent_foreign_metadata_is_never_overwritten(prepared, monkeypatch):
    source, wheelhouse = prepared
    recipe = adapter.enhance_android_recipe(FakeRecipe(source), wheelhouse)

    def racing_link(src, dest, **kwargs):
        Path(dest).write_text('concurrent foreign content')
        raise FileExistsError()

    monkeypatch.setattr(adapter.os, 'link', racing_link)
    with pytest.raises(ValueError, match='Unexpected'):
        recipe.prebuild_arch(SimpleNamespace(arch='arm'))
    assert (source / 'pyproject.toml').read_text() == 'concurrent foreign content'
    assert not list(source.glob('.myai-pyproject-*'))
