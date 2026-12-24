"""Version/source adaptation of p4a 2026.05.09 cryptography recipe."""

from os.path import join
from pythonforandroid.recipe import RustCompiledComponentsRecipe


class CryptographyRecipe(RustCompiledComponentsRecipe):
    name = 'cryptography'
    version = '50.0.2'
    url = 'https://files.pythonhosted.org/packages/9d/af/182eb91b0df3fe75c4d9f26fe70684569566745f6ba7e5c9c73a862c5252/cryptography-50.0.2.tar.gz'
    sha256sum = '7b46165bb56eb4704e2eaaf86f3c940d19154535d9b0ca7d6d590b04060e00d5'
    depends = ['openssl', 'cffi']

    def get_recipe_env(self, arch, **kwargs):
        env = super().get_recipe_env(arch, **kwargs)
        openssl_dir = self.get_recipe('openssl', self.ctx).get_build_dir(arch.arch)
        target = self.RUST_ARCH_CODES[arch.arch].upper().replace('-', '_')
        env[target + '_OPENSSL_INCLUDE_DIR'] = join(openssl_dir, 'include')
        env[target + '_OPENSSL_LIB_DIR'] = openssl_dir
        # PEP 738: Android extension modules require an explicit libpython
        # dependency. ABI3/maturin otherwise leaves the Python symbols open.
        env['RUSTFLAGS'] += ' -Clink-arg=-lpython' + self.ctx.python_recipe.link_version
        env['RUSTFLAGS'] += ' -Clink-arg=-Wl,--no-undefined'
        return env


recipe = CryptographyRecipe()
