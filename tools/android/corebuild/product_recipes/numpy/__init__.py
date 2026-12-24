"""Version/source adaptation of p4a 2026.05.09 numpy recipe for meaning search."""

from os.path import join
import shutil

from pythonforandroid.recipe import MesonRecipe, Recipe


class NumpyRecipe(MesonRecipe):
    name = 'numpy'
    version = '2.5.4'
    url = 'https://files.pythonhosted.org/packages/95/b0/c7453d0b6e2073c3264468b106ee1563750cecc910965e67357e3698c83e/numpy-2.5.4.tar.gz'
    sha256sum = '9a94cf751c9ad8ebaa835bcd3d40dacf8534ad086b88c38029b65123c7999d2a'
    # The pinned host wheelhouse holds meson 1.12.1, not p4a's default 1.4.0.
    meson_version = '1.12.1'
    extra_build_args = ['-Csetup-args=-Dblas=none', '-Csetup-args=-Dlapack=none']
    need_stl_shared = True
    # numpy needs the complex math of bionic API 24 (csin and others). The core
    # stays at API 21; only numpy's compiler target is raised, so numpy loads on
    # Android 7.0 and later (the S21 runs Android 14).
    min_ndk_api_support = 21
    target_api = 24

    def get_include(self, arch):
        return join(self.ctx.get_python_install_dir(arch.arch), 'numpy/_core/include')

    def get_recipe_meson_options(self, arch):
        options = super().get_recipe_meson_options(arch)
        options['properties']['longdouble_format'] = 'IEEE_QUAD_LE'
        core = 'linux-android' + str(self.ctx.ndk_api)
        target = 'linux-android' + str(self.target_api)

        def raised(value):
            if isinstance(value, list):
                return [raised(item) for item in value]
            return value.replace(core, target) if isinstance(value, str) else value

        for section in ('binaries', 'built-in options'):
            options[section] = {key: raised(value) for key, value in options[section].items()}
        return options

    def get_recipe_env(self, arch, **kwargs):
        env = super().get_recipe_env(arch, **kwargs)
        env['_PYTHON_HOST_PLATFORM'] = arch.command_prefix
        env['NPY_DISABLE_SVML'] = '1'
        env['TARGET_PYTHON_EXE'] = join(
            Recipe.get_recipe('python3', self.ctx).get_build_dir(arch.arch), 'android-build', 'python'
        )
        return env

    def get_hostrecipe_env(self, arch=None):
        env = super().get_hostrecipe_env(arch=arch)
        env['RANLIB'] = shutil.which('ranlib')
        return env


recipe = NumpyRecipe()
