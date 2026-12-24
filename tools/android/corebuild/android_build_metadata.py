"""Narrow p4a Android-recipe build-metadata adapter for the local experiment.

The runner must verify the wheelhouse and the pinned recipe before installing
this adapter. It never alters the installed p4a package or global recipe class.
"""

import hashlib
import os
from pathlib import Path
import tempfile

SETUP_SHA256 = '1a08e9533415fb23bef8f4f7c19cf434782ec65a4e3af51a56cfe404b4e10f85'
METADATA = (
    b'[build-system]\nrequires = ["setuptools==84.2.1", "Cython==3.0.12"]\nbuild-backend = "setuptools.build_meta"\n'
)
_TAG = '_myai_android_metadata_adapter'


def _no_symlink_components(path):
    path = Path(os.path.abspath(path))
    for part in (*reversed(path.parents), path):
        if part.is_symlink():
            raise ValueError('Symlink in Android build path')
    return path


def _metadata_matches(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Android build metadata is not a regular file')
    if path.read_bytes() != METADATA:
        raise ValueError('Unexpected Android build metadata')


def _write_metadata(build_dir):
    build_dir = _no_symlink_components(build_dir)
    if not build_dir.is_dir():
        raise ValueError('Android build directory missing')
    setup = build_dir / 'setup.py'
    if setup.is_symlink() or not setup.is_file() or setup.stat().st_size > 65536:
        raise ValueError('Invalid Android setup.py')
    if hashlib.sha256(setup.read_bytes()).hexdigest() != SETUP_SHA256:
        raise ValueError('Android setup.py differs from pinned source')
    destination = build_dir / 'pyproject.toml'
    if destination.exists() or destination.is_symlink():
        _metadata_matches(destination)
        return
    descriptor, tmp_name = tempfile.mkstemp(prefix='.myai-pyproject-', dir=build_dir)
    try:
        with os.fdopen(descriptor, 'wb') as out:
            out.write(METADATA)
            out.flush()
            os.fsync(out.fileno())
        try:
            # Hard-link creation is atomic and fails if any path already exists.
            os.link(tmp_name, destination, follow_symlinks=False)
        except FileExistsError:
            _metadata_matches(destination)
    finally:
        os.unlink(tmp_name)


def enhance_android_recipe(recipe, wheelhouse):
    """Add metadata after the existing prebuild and scope pip to verified wheels.

    This mutates only this recipe instance; validation of wheel contents and
    hashes belongs to the runner, before the recipe is used.
    """
    wheelhouse = _no_symlink_components(wheelhouse)
    if not wheelhouse.is_dir():
        raise ValueError('Verified Android wheelhouse missing')
    old = getattr(recipe, _TAG, None)
    if old is not None:
        if old != str(wheelhouse):
            raise ValueError('Android recipe already bound to another wheelhouse')
        return recipe
    original_prebuild = recipe.prebuild_arch
    original_env = recipe.get_recipe_env
    if not callable(original_prebuild) or not callable(original_env) or not callable(recipe.get_build_dir):
        raise ValueError('Invalid Android recipe')

    def prebuild(arch):
        result = original_prebuild(arch)
        _write_metadata(recipe.get_build_dir(arch.arch))
        return result

    def recipe_env(*args, **kwargs):
        env = dict(original_env(*args, **kwargs))
        env['PIP_NO_INDEX'] = '1'
        env['PIP_FIND_LINKS'] = str(wheelhouse)
        return env

    recipe.prebuild_arch = prebuild
    recipe.get_recipe_env = recipe_env
    setattr(recipe, _TAG, str(wheelhouse))
    return recipe
