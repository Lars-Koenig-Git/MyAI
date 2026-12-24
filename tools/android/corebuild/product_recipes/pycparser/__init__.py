"""Version/source adaptation of p4a 2026.05.09 pycparser recipe."""

from pythonforandroid.recipe import PythonRecipe


class PycparserRecipe(PythonRecipe):
    name = 'pycparser'
    version = '3.12'
    url = 'https://files.pythonhosted.org/packages/cb/27/eeb9f307bf07060f3d9f9aa0fb8c15b01bdfded0a941e4b2719c7f94cacd/pycparser-3.12.tar.gz'
    sha256sum = 'f03387877eab82ce01bbdfd0ba7252ee55a90b1c708d5129e2ce915475cf1db6'
    depends = ['setuptools']
    call_hostpython_via_targetpython = False
    install_in_hostpython = True


recipe = PycparserRecipe()
