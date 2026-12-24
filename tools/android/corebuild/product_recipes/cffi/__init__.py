"""Version/source adaptation of p4a 2026.05.09 CFFI recipe."""

import os
from pythonforandroid.recipe import PyProjectRecipe


class CffiRecipe(PyProjectRecipe):
    name = 'cffi'
    version = '2.1.1'
    url = 'https://files.pythonhosted.org/packages/9e/ef/008a1939e372c06329a3fce4279c02f328488f3526744906eeec3da7ad5f/cffi-2.1.1.tar.gz'
    sha256sum = 'dd31f52ea1086513bb9df30f8fcee9b8918323ae067a3d5b78bc826a000712be'
    depends = ['pycparser', 'libffi']
    patches = ['disable-pkg-config.patch']

    def get_hostrecipe_env(self, arch=None):
        env = super().get_hostrecipe_env(arch)
        env['FFI_INC'] = ','.join(self.get_recipe('libffi', self.ctx).get_include_dirs(arch))
        return env

    def get_recipe_env(self, arch=None, **kwargs):
        env = super().get_recipe_env(arch, **kwargs)
        includes = self.get_recipe('libffi', self.ctx).get_include_dirs(arch)
        env['CFLAGS'] = ' -I'.join([env.get('CFLAGS', '')] + includes)
        env['CFLAGS'] += ' -I{}'.format(self.ctx.python_recipe.include_root(arch.arch))
        env['LDFLAGS'] = env.get('CFLAGS', '') + ' -L' + self.ctx.get_libs_dir(arch.arch)
        env['LDFLAGS'] += ' -L{}'.format(os.path.join(self.ctx.bootstrap.build_dir, 'libs', arch.arch))
        env['LDFLAGS'] += ' -L{}'.format(arch.ndk_lib_dir_versioned)
        env['LDFLAGS'] += ' -L{}'.format(self.ctx.python_recipe.link_root(arch.arch))
        env['LDFLAGS'] += ' -lpython{}'.format(self.ctx.python_recipe.link_version)
        return env


recipe = CffiRecipe()
