"""The program parts of one installed add-on, run from its verified bytes and nowhere else.

An add-on may bring Python modules besides ``entry.py`` below ``python/`` (``python/charts.py``,
``python/tables/__init__.py``). They belong to the add-on's own name space: ``entry.py`` is the package itself,
``python/charts.py`` is ``.charts``, and the add-on's code reaches them only with a relative import
(``from . import charts``, ``from .tables import sums``). Every other import goes to Python as usual.

The modules are compiled once from the verified bytes when the add-on starts and run on their first import.
They are never written to disk, never entered in ``sys.modules`` and never reachable over ``sys.path``, so no
other code can import them. After an update or removal (``close``) the add-on cannot import any more of them.

This keeps the add-on's code apart; it is no sandbox. The code is official, signed and runs with MyAI's rights.
"""

import builtins
from threading import RLock
from types import ModuleType

ENTRY = 'entry.py'
FOLDER = 'python/'


class CodeError(ValueError):
    """The program files of an add-on cannot be used."""


def module_name(package_id):
    return 'myai_addon_' + package_id.replace('-', '_')


def _modules(package_id, files):
    """``{module name: (compiled code, is a package)}`` for the files below python/."""
    root = module_name(package_id)
    found = {}
    for path, source in files.items():
        if not path.startswith(FOLDER):
            continue
        parts = path[len(FOLDER) :].split('/')
        if not parts[-1].endswith('.py'):
            raise CodeError(path)
        parts[-1] = parts[-1][:-3]
        package = parts[-1] == '__init__'
        if package:
            parts.pop()
        if not parts or not all(part.isidentifier() and part.isascii() and part != '__init__' for part in parts):
            raise CodeError(path)
        name = '.'.join((root, *parts))
        if name in found:
            raise CodeError(path)
        found[name] = compile(source, f'<{package_id}/{path}>', 'exec', dont_inherit=True), package
    return found


class Code:
    """The add-on's own modules. ``run_entry`` executes ``entry.py`` as the add-on's package."""

    def __init__(self, package_id, files):
        self.root = module_name(package_id)
        self._entry = compile(files[ENTRY], f'<{package_id}/{ENTRY}>', 'exec', dont_inherit=True)
        self._compiled = _modules(package_id, files)
        self._loaded = {}
        self._lock = RLock()
        self._closed = False
        self._builtins = dict(builtins.__dict__, __import__=self._import)

    def close(self):
        """After an update or removal: no further module of this add-on can be imported.

        Never waits: a module that is being imported right now (holding ``_lock``) may finish, nothing after it.
        """
        self._closed = True

    def _module(self, name, package):
        module = ModuleType(name)
        module.__dict__.update(__builtins__=self._builtins, __package__=name if package else name.rpartition('.')[0])
        if package:
            module.__path__ = []
        return module

    def run_entry(self):
        with self._lock:
            root = self._module(self.root, True)
            self._loaded[self.root] = root
            exec(self._entry, root.__dict__)
            return root

    def _load(self, name):
        with self._lock:
            if self._closed:
                raise ImportError('Dieses Paket wurde geändert.', name=name)
            if name in self._loaded:
                return self._loaded[name]
            parent, _, child = name.rpartition('.')
            if name not in self._compiled or (parent != self.root and not self._compiled.get(parent, (0, False))[1]):
                raise ModuleNotFoundError(f'No module named {name!r}', name=name)
            owner = self._load(parent)
            compiled, package = self._compiled[name]
            module = self._module(name, package)
            self._loaded[name] = module
            try:
                exec(compiled, module.__dict__)
            except BaseException:
                del self._loaded[name]
                raise
            setattr(owner, child, module)
            return module

    def _import(self, name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0 and name != self.root and not name.startswith(self.root + '.'):
            return builtins.__import__(name, globals, locals, fromlist, level)
        if level:
            # The root name has no dot: keeping at least one part keeps the import inside the add-on.
            parts = ((globals or {}).get('__package__') or '').split('.')
            if parts[0] != self.root or level > len(parts):
                raise ImportError('Relativer Import außerhalb des Pakets.', name=name)
            base = '.'.join(parts[: len(parts) - level + 1])
            name = base + '.' + name if name else base
        module = self._load_path(name)
        if not fromlist:
            return self._loaded[self.root] if level == 0 else module
        for item in fromlist:
            if item != '*' and not hasattr(module, item) and name + '.' + item in self._compiled:
                self._load(name + '.' + item)
        return module

    def _load_path(self, name):
        if name == self.root:
            with self._lock:
                if self._closed:
                    raise ImportError('Dieses Paket wurde geändert.', name=name)
                return self._loaded[self.root]
        return self._load(name)
